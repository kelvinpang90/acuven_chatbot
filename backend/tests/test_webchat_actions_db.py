"""Cancelling a card, "seen" and the window's list against a database (CHAT-TASK-196).

DESIGN_INTEGRATION.md 15.6, 15.13 and 15.14. Every test here is marked
`integration` and starts from test_integrations_actions_db.py's world: a
database migrated to head as the demo instance, a tenant with its web chat
channel and bot, and a shop connected, enabled and its two writes opened.
The flow runs on that database at `NOW`; the visitors' records, until when a
member's conversation is theirs, the limits and the audit log are the
stand-ins test_webchat_actions.py uses. Cards are written straight in, in the
conversation the window has.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import service as integrations
from app.services import audit
from app.services import webchat_action_text as text
from app.services import webchat_actions as flow
from app.services import webchat_identity as identity
from app.services import webchat_limits as wl
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_integrations_actions_db import MEMBER, OTHER_MEMBER, _put, _row
from tests.test_integrations_capabilities_db import CANCEL, REFUND, _ready
from tests.test_integrations_service_db import NOW, _world, keys
from tests.test_user_store import FakeRedis as StoreRedis
from tests.test_webchat_identity import FakeRedis as IdentityRedis

pytestmark = pytest.mark.integration

UNIX = NOW.timestamp()
COLUMNS = ("updated_at", "status", "finished_at", "seen_at", "error_code", "input")


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), patch.object(flow, "_clock", return_value=UNIX), \
            keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


@pytest.fixture
def shop(world):
    return _ready(world, REFUND, CANCEL)


@pytest.fixture
def window(world, shop, monkeypatch):
    """The flow on the world's database, and the stand-ins around it."""
    store_redis = StoreRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: store_redis)
    member_redis = IdentityRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: member_redis)
    limits = wl.WebchatLimits()
    limits._url = ""
    conn = FakeConnection()
    channel = resolve.ResolvedChannel(
        id=world.channel, phone_number_id="", status="active", tenant_id=world.tenant, tenant_slug="acuven",
        tenant_status="active", app_id="", business_token="", app_secret="", bot_selection="single",
        bot_key="web-bot", kind=resolve.WEBCHAT, site_key="ws_0123456789abcdef01234567",
    )
    with patch.multiple(settings, redis_url="redis://stand-in:6379/16", chatbot_env="demo"), \
            patch.object(visitor, "user_store", store), patch.object(flow, "user_store", store), \
            patch.object(flow, "webchat_limits", limits), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(flow, "_engine", return_value=world.engine), \
            resolve.serving(None):
        yield SimpleNamespace(
            world=world, shop=shop, channel=channel, store=store, member_redis=member_redis, limits=limits, conn=conn
        )
    identity.reset()


def _open(window, *, member=MEMBER, spoke=True, valid=True) -> tuple[str, str]:
    """A conversation's credential and id: a member's unless `member` is None, one word said unless `spoke` is false."""
    with resolve.serving(window.channel):
        credential = visitor.start(language="en", bot_id="web-bot", member=member)
        profile = visitor.find(credential)
        if spoke:
            profile.add_message("user", "I want a refund")
            window.store.save(profile)
    if member is not None and valid:
        window.member_redis.values[identity.valid_key(window.channel.id, profile.key_id)] = json.dumps(
            {"exp": int(UNIX) + 300, "verified_at": UNIX - 10}
        )
    return credential, profile.conversation_id


def _card(window, status, conversation, *, subject=MEMBER, **options) -> str:
    return _put(window.world, window.shop, status, conversation=conversation, subject=subject, **options)


def _draft(window, conversation, **options) -> str:
    """A card waiting at NOW: asked for a minute before, so nine minutes are left."""
    return _card(window, "draft", conversation, created_at=NOW - timedelta(minutes=1), **options)


def _result(window, status, conversation, **options) -> str:
    """A card with a result, sent an hour before NOW and finished half an hour before."""
    return _card(
        window, status, conversation, sent_at=NOW - timedelta(hours=1),
        finished_at=integrations._sql(NOW - timedelta(minutes=30)), **options
    )


def _lines(window) -> list[str]:
    return [params[5] for _, params in window.conn.writes("chat_messages")]


def _context(window, credential) -> list[str]:
    with resolve.serving(window.channel):
        return [m.content for m in visitor.find(credential).history if m.role == "assistant"]


def _state(window, invocation_id) -> tuple:
    row = _row(window.world, invocation_id)
    return tuple(row[column] for column in COLUMNS)


def _cancel(window, credential, invocation_id) -> flow.Pressed:
    return flow.cancel(window.channel, credential, invocation_id)


def _seen(window, credential, invocation_id) -> flow.Pressed:
    return flow.seen(window.channel, credential, invocation_id)


# --- cancelling


def test_a_draft_cancelled_files_one_line_and_a_second_cancel_none(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)

    first = _cancel(window, credential, card)
    again = _cancel(window, credential, card)

    assert (first.outcome, first.card.status, again.outcome, again.card.status) == (
        flow.OK, "cancelled", flow.OK, "cancelled"
    )
    row = _row(window.world, card)
    assert (row["status"], row["finished_at"], row["input"], row["seen_at"]) == ("cancelled", NOW, None, None)
    assert _lines(window) == [text.LINES["cancelled"].en]
    assert _context(window, credential) == [text.LINES["cancelled"].en]


def test_an_anonymous_visitors_draft_is_cancelled_in_their_conversation(window):
    credential, conversation = _open(window, member=None)
    card = _draft(window, conversation, subject=None)

    assert _cancel(window, credential, card).card.status == "cancelled"
    assert _lines(window) == [text.LINES["cancelled"].en]


@pytest.mark.parametrize("status", ["sending", "unknown", "pending", "done"])
def test_a_card_sent_is_answered_as_it_is_and_left(window, status):
    credential, conversation = _open(window)
    card = _result(window, status, conversation) if status == "done" else _card(
        window, status, conversation, sent_at=NOW - timedelta(seconds=5)
    )
    before = _state(window, card)

    pressed = _cancel(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, status, None)
    assert _state(window, card) == before
    assert _lines(window) == []


def test_a_draft_at_its_expiry_is_expired_on_cancelling_and_files_nothing(window):
    credential, conversation = _open(window)
    card = _card(window, "draft", conversation, created_at=NOW - timedelta(minutes=10))

    assert _cancel(window, credential, card).card.status == "expired"
    assert _row(window.world, card)["status"] == "expired"
    assert _lines(window) == []


# --- seen


@pytest.mark.parametrize(("status", "keys"), [
    ("approved", ("approved",)), ("rejected", ("rejected",)), ("lapsed", ("lapsed", "again")),
])
def test_a_result_seen_files_its_words_once(window, status, keys):
    credential, conversation = _open(window)
    card = _result(window, status, conversation)

    first = _seen(window, credential, card)
    again = _seen(window, credential, card)

    assert (first.outcome, first.card.seen, again.outcome) == (flow.OK, True, flow.OK)
    assert _row(window.world, card)["seen_at"] == NOW
    assert _lines(window) == [text.words(keys, "en")]
    assert _context(window, credential) == [text.words(keys, "en")]


@pytest.mark.parametrize("status", ["done", "failed"])
def test_done_and_failed_seen_have_seen_at_and_no_words(window, status):
    credential, conversation = _open(window)
    card = _result(window, status, conversation)

    assert _seen(window, credential, card).card.seen is True
    assert _row(window.world, card)["seen_at"] == NOW
    assert _lines(window) == []


def test_a_draft_expired_but_not_yet_written_so_is_expired_seen_and_told_once(window):
    credential, conversation = _open(window)
    card = _card(window, "draft", conversation, created_at=NOW - timedelta(minutes=11))

    pressed = _seen(window, credential, card)
    _seen(window, credential, card)

    row = _row(window.world, card)
    assert (pressed.card.status, row["status"], row["seen_at"]) == ("expired", "expired", NOW)
    assert row["finished_at"] == NOW - timedelta(minutes=1)
    assert _lines(window) == [text.words(("expired", "again"), "en")]


def test_a_result_seen_before_the_first_word_has_seen_at_and_no_words(window):
    credential, conversation = _open(window, spoke=False)
    card = _result(window, "approved", conversation)

    assert _seen(window, credential, card).outcome == flow.OK
    assert _row(window.world, card)["seen_at"] == NOW
    assert _lines(window) == [] and _context(window, credential) == []


def test_a_members_result_from_another_conversation_is_told_in_this_one(window):
    credential, conversation = _open(window)
    card = _result(window, "approved", "c0ffee00-0000-4000-8000-0000000000aa")

    assert _seen(window, credential, card).outcome == flow.OK
    assert _context(window, credential) == [text.LINES["approved"].en]
    [(_, params)] = window.conn.writes("chat_messages")
    assert params[0] == conversation


# --- not this person, and identity


def test_another_members_card_is_no_such_action_and_left(window):
    credential, conversation = _open(window)
    theirs = _result(window, "approved", conversation, subject=OTHER_MEMBER)
    draft = _draft(window, conversation, subject=OTHER_MEMBER)
    before = (_state(window, theirs), _state(window, draft))

    assert _seen(window, credential, theirs) == flow.Pressed(flow.NO_SUCH_ACTION)
    assert _cancel(window, credential, draft) == flow.Pressed(flow.NO_SUCH_ACTION)
    assert [card.invocation_id for card in flow.window_cards(window.channel, credential).cards] == []
    assert (_state(window, theirs), _state(window, draft)) == before
    assert _lines(window) == []


def test_an_identity_expired_changes_nothing_and_is_told_apart(window):
    credential, conversation = _open(window, valid=False)
    draft = _draft(window, conversation)
    result = _result(window, "approved", conversation)
    before = (_state(window, draft), _state(window, result))

    assert _cancel(window, credential, draft) == flow.Pressed(flow.IDENTITY_EXPIRED)
    assert _seen(window, credential, result) == flow.Pressed(flow.IDENTITY_EXPIRED)
    assert flow.window_cards(window.channel, credential) == flow.Listed(flow.IDENTITY_EXPIRED)
    assert (_state(window, draft), _state(window, result)) == before


def test_an_identity_redis_cannot_say_of_changes_nothing(window):
    credential, conversation = _open(window)
    draft = _draft(window, conversation)
    before = _state(window, draft)
    window.member_redis.broken = True

    assert _cancel(window, credential, draft) == flow.Pressed(flow.UNAVAILABLE)
    assert _state(window, draft) == before


# --- the lock held


def test_a_draft_the_lock_keeps_from_cancelling_is_busy_and_left(window):
    credential, conversation = _open(window)
    draft = _draft(window, conversation)
    before = _state(window, draft)

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), draft):
        pressed = _cancel(window, credential, draft)

    assert (pressed.outcome, pressed.card.status) == (flow.ANSWERING_ANOTHER, "draft")
    assert _state(window, draft) == before


def test_a_card_sent_the_lock_keeps_from_cancelling_is_answered_as_it_is(window):
    credential, conversation = _open(window)
    card = _card(window, "sending", conversation, sent_at=NOW - timedelta(seconds=5))

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), card):
        pressed = _cancel(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "sending", flow.ANSWERING_ANOTHER)


def test_seen_the_lock_keeps_out_is_reported_again_later(window):
    credential, conversation = _open(window)
    card = _result(window, "approved", conversation)

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), "m-1"):
        assert _seen(window, credential, card) == flow.Pressed(flow.ANSWERING_ANOTHER)
    assert _row(window.world, card)["seen_at"] is None

    assert _seen(window, credential, card).card.seen is True
    assert _lines(window) == [text.LINES["approved"].en]


# --- the window's list


def test_the_window_lists_the_askers_cards(window):
    credential, conversation = _open(window)
    draft = _draft(window, conversation)
    result = _result(window, "approved", conversation)
    _draft(window, conversation, subject=OTHER_MEMBER)

    listed = flow.window_cards(window.channel, credential)

    assert listed.outcome == flow.OK
    assert [(card.invocation_id, card.status, card.member) for card in listed.cards] == [
        (draft, "draft", True), (result, "approved", True),
    ]
    assert listed.cards[0].expires_in == 9 * 60
