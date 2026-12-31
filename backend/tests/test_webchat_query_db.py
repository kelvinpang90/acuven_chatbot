"""What a web chat conversation may look up, and one lookup, against a database (CHAT-TASK-214).

DESIGN_INTEGRATION.md 15.15. Every test here is marked `integration` and starts
from test_integrations_capabilities_db.py's world: a database migrated to head
as the demo instance, a tenant with its web chat channel and bot, and a shop
connected, enabled and two reads opened, one needing a member. The visitors'
records, until when a member's conversation is theirs and the audit log are
the stand-ins test_webchat_query.py uses; the business system is
test_webchat_actions_db.py's `Business`, a transport the contract's client
sends through, so nothing goes on the network.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from app.config import settings
from app.console import events
from app.integrations import service as integrations
from app.services import audit
from app.services import webchat_identity as identity
from app.services import webchat_query as query
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_integrations_capabilities_db import ORDERS, ORDERS_NAME, SEARCH, SEARCH_NAME, _close, _ready
from tests.test_integrations_service_db import NOW, _execute, _world, keys
from tests.test_user_store import FakeRedis as StoreRedis
from tests.test_webchat_actions_db import Business
from tests.test_webchat_identity import FakeRedis as IdentityRedis

pytestmark = pytest.mark.integration

UNIX = NOW.timestamp()
MEMBER = "member-green-tree"
FOUND = {"status": "ok", "data": {"items": ["蓝色 T 恤"], "address": "Jalan Ampang 7"}}


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), patch.object(query, "_clock", return_value=UNIX), \
            keys():
        yield


@pytest.fixture
def window(mysql_url, monkeypatch):
    world = _world(mysql_url, monkeypatch, "demo")
    shop = _ready(world, SEARCH, ORDERS)
    store_redis = StoreRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: store_redis)
    member_redis = IdentityRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: member_redis)
    conn = FakeConnection()
    channel = resolve.ResolvedChannel(
        id=world.channel, phone_number_id="", status="active", tenant_id=world.tenant, tenant_slug="acuven",
        tenant_status="active", app_id="", business_token="", app_secret="", bot_selection="single",
        bot_key="web-bot", kind=resolve.WEBCHAT, site_key="ws_0123456789abcdef01234567",
    )
    business = Business()
    with patch.multiple(settings, redis_url="redis://stand-in:6379/16", chatbot_env="demo"), \
            patch.object(visitor, "user_store", store), patch.object(query, "user_store", store), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(query, "_engine", return_value=world.engine), \
            patch.object(query, "_transport_factory", business), \
            patch.object(events, "emit", side_effect=AssertionError("a console event")), \
            resolve.serving(None):
        yield SimpleNamespace(world=world, shop=shop, channel=channel, store=store, member_redis=member_redis,
                              conn=conn, business=business)
    identity.reset()
    world.engine.dispose()


def _open(window, *, member=MEMBER):
    with resolve.serving(window.channel):
        credential = visitor.start(language="en", bot_id="web-bot", member=member)
        profile = visitor.find(credential)
    if member is not None:
        window.member_redis.values[identity.valid_key(window.channel.id, profile.key_id)] = json.dumps(
            {"exp": int(UNIX) + 300, "verified_at": UNIX - 10}
        )
    return profile


def _offer(window, profile) -> query.Offer:
    with resolve.serving(window.channel):
        return query.offer(window.channel, profile)


def _look(window, profile, offered, name, *answers) -> query.Looked:
    window.business.answers.extend(answers)
    with resolve.serving(window.channel):
        audit.begin_for(profile, audit.WEBCHAT)
        try:
            return query.look_up(window.channel, profile, offered, name, {}, tool_use_id="toolu_1",
                                 seconds_left=40.0)
        finally:
            audit.close()


def _rows(window) -> list[tuple]:
    return [params for _, params in window.conn.writes("tool_calls")]


def test_what_a_member_and_an_anonymous_visitor_may_use_is_read_from_the_database(window):
    member = _offer(window, _open(window))
    anonymous = _offer(window, _open(window, member=None))

    assert [tool.name for tool in member.tools] == [SEARCH_NAME, ORDERS_NAME]
    assert ([tool.name for tool in anonymous.tools], anonymous.signed_in_only) == ([SEARCH_NAME], ())
    [search] = anonymous.tools
    assert search.for_model() == {
        "name": SEARCH_NAME, "description": f"{SEARCH_NAME}\n{SEARCH['description']}",
        "input_schema": SEARCH["input_schema"],
    }

    # Stored is enough: nothing is opened, so even bytes no key opens to count.
    _execute(window.world.url, "UPDATE channel SET identity_key_enc = %s WHERE id = %s",
             (b"\x01" + b"\x00" * 40, window.channel.id))
    assert _offer(window, _open(window, member=None)).signed_in_only == (ORDERS_NAME,)


def test_a_lookup_sends_one_request_files_its_size_only_and_the_member_goes_to_the_one_sent_who(window, caplog):
    profile = _open(window)
    offered = _offer(window, profile)

    with caplog.at_level(logging.DEBUG):
        looked = _look(window, profile, offered, SEARCH_NAME, FOUND)

    assert json.loads(looked.text) == {"ok": True, "data": FOUND["data"]}
    assert "蓝色 T 恤" in looked.text
    assert (looked.bytes, looked.sent) == (len(looked.text.encode("utf-8")), True)
    [body] = window.business.bodies("invoke")
    assert (body["risk"], body["input"], body["conversation"]) == (
        "read", {}, {"id": profile.conversation_id, "channel": "webchat", "locale": "en"}
    )
    assert (body["customer"]["subject"], body["customer"]["verified_via"]) == (MEMBER, "webchat_token")
    [row] = _rows(window)
    assert (row[3], json.loads(row[5]), json.loads(row[6]), row[8]) == (
        SEARCH_NAME, {}, {"bytes": looked.bytes}, "ok"
    )
    with window.world.engine.connect() as connection:
        secret = integrations.outbound_key(connection, window.shop.id).endpoint.secret
    for hidden in ("Jalan Ampang", "蓝色", MEMBER, secret):
        assert hidden not in str(window.conn.statements)
        assert hidden not in caplog.text
        assert hidden not in repr(looked)


def test_a_capability_closed_after_the_sentence_began_sends_nothing(window):
    profile = _open(window, member=None)
    offered = _offer(window, profile)
    _close(window.world, SEARCH_NAME)

    looked = _look(window, profile, offered, SEARCH_NAME)

    assert (looked.text, looked.sent) == (query.said(query.UNAVAILABLE), False)
    assert window.business.requests == [] and _rows(window) == []


def test_a_signature_refused_is_unavailable_counted_as_sent_and_filed(window):
    profile = _open(window, member=None)

    looked = _look(window, profile, _offer(window, profile), SEARCH_NAME, lambda request: httpx.Response(401))

    assert (looked.text, looked.bytes, looked.sent) == (query.said(query.UNAVAILABLE), 0, True)
    [body] = window.business.bodies("invoke")
    assert body["customer"] is None
    [row] = _rows(window)
    assert (json.loads(row[6]), row[8]) == ({"bytes": len(looked.text.encode("utf-8"))}, "error")
