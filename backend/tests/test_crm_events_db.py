"""What the CRM's events name and mark, against a database (CHAT-TASK-098).

DESIGN_CRM_LINK.md 0.3 section 6.4's first two points, section 14's
`conversation_ref` and section 15 points 3 and 4: an event is pushed from a
channel linked to the CRM or one handing over to the CRM inbox; every one but
`delivery_status` carries the id of its conversation's row, made with the AI
where there was none, and the row is marked `crm_pushed` before the event is
queued.

Every test here is marked `integration` and starts from an empty database
migrated to head as the demo instance, read and written through the app's
runtime engine, with one tenant written straight in -- its default handover
the CRM inbox -- and four WhatsApp channels of it: `linked`, handed over to the
workbench and linked to the CRM; `plain`, handed over to the workbench and not
linked; `phone`, handed over to the phone app; `inbox`, the demo number's,
handing over to the CRM inbox by the tenant's default. The channels are handed
to the code as the cache would have them; the customer records are in memory,
the CRM's queue and the CRM send's keys in a stand-in Redis, and Meta answers
every send with an id. Nothing reaches Meta or the CRM. Numbers are plainly
examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import itertools
import json
import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from unittest.mock import patch

import httpx
import pymysql
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.config import settings
from app.conversations import rules
from app.conversations import store as conversation_store
from app.main import app
from app.routers import whatsapp_webhook
from app.services import crm_events, crm_send, handover, whatsapp, whatsapp_media
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import desk, views
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    raw,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

client = TestClient(app)

PHONE = "60123450098"
BSUID = "MY.7c1e09a8"
CONSOLE_TOKEN = "console-token-for-tests"
MORNING = datetime(2026, 12, 19, 8, 0, 0)
# Far enough back that the changes give everything.
LONG_AGO = datetime(1000, 1, 2)


class FakeRedis:
    """What the queue and the CRM send's keys use: a list to push to, and keys."""

    def __init__(self):
        self.lists: dict[str, list[str]] = {}
        self.keys: dict[str, str] = {}

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True

    def get(self, key):
        return self.keys.get(key)

    def delete(self, key):
        return 1 if self.keys.pop(key, None) is not None else 0


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        id_ = insert(conn, table, values)
        conn.commit()
        return id_
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    supervisor: int
    linked: resolve.ResolvedChannel
    plain: resolve.ResolvedChannel
    phone: resolve.ResolvedChannel
    inbox: resolve.ResolvedChannel


def _resolved(channel_id: int, number: str, tenant: int, handover: str, crm_linked: bool = False):
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id=number,
        status="active",
        tenant_id=tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
        handover=handover,
        reply_scope="everyone",
        crm_linked=crm_linked,
    )


@pytest.fixture
def world(mysql_url, monkeypatch) -> World:
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    url = mysql_url
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="crm_inbox"))
    app_id = _insert(url, "meta_app", meta_app_row())
    _insert(url, "assignment_settings", settings_row(tenant))
    supervisor = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))

    def channel(number, display, **values):
        return _insert(url, "channel", channel_row(tenant, app_id, number, display_number=display, **values))

    linked = channel("111", "60111000111", handover="workbench", crm_linked=1)
    plain = channel("222", "60111000222", handover="workbench")
    phone = channel("333", "60111000333", handover="phone_app")
    inbox = channel("444", "60111000444")
    with patch.object(settings, "mysql_url", url):
        yield World(
            url,
            tenant,
            supervisor,
            _resolved(linked, "111", tenant, "workbench", crm_linked=True),
            _resolved(plain, "222", tenant, "workbench"),
            _resolved(phone, "333", tenant, "phone_app"),
            _resolved(inbox, "444", tenant, "crm_inbox"),
        )
    tenancy_db.drop_runtime_engine()


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    crm_events.reset()
    crm_send.reset()
    monkeypatch.setattr(crm_events, "_client_factory", lambda url: fake)
    monkeypatch.setattr(crm_send, "_client_factory", lambda url: fake)
    yield fake
    crm_events.reset()
    crm_send.reset()


@pytest.fixture
def queue(redis):
    """The CRM queue, switched on and read back as events."""
    with patch.object(settings, "crm_events_enabled", True), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "crm_events_secret", "test-secret"):
        yield lambda: [json.loads(raw_event) for raw_event in redis.lists.get(crm_events.QUEUE_KEY, [])]


_sent_ids = itertools.count(1)


def _meta_accepts(payload, channel=None) -> httpx.Response:
    return httpx.Response(200, json={"messages": [{"id": f"wamid.out.{next(_sent_ids)}"}]})


@contextmanager
def _meta():
    with patch.object(whatsapp, "send_raw", side_effect=_meta_accepts), \
            patch.object(whatsapp_media, "send_message", side_effect=_meta_accepts):
        yield


@contextmanager
def _conversation_statements():
    """Every statement the runtime engine sends inside that names the conversations' table."""
    engine = tenancy_db.runtime_engine()
    sent = []

    def collect(conn, cursor, statement, parameters, context, executemany):
        if "customer_conversation" in statement:
            sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", collect)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", collect)


def _row(world: World, channel: resolve.ResolvedChannel, customer_ref: str = PHONE) -> dict | None:
    found = _rows(
        world.url,
        "SELECT * FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
        (channel.id, customer_ref),
    )
    return found[0] if found else None


def _count(world: World) -> int:
    return _rows(world.url, "SELECT COUNT(*) AS n FROM customer_conversation")[0]["n"]


def _push(channel, event_type="customer_message", who=None, **fields):
    with resolve.serving(channel):
        crm_events.enqueue(
            event_type,
            who or crm_events.visitor(PHONE, None, None),
            message={"wa_message_id": f"wamid.in.{next(_sent_ids)}", "body": "hi"},
            **fields,
        )


def _text(text: str, seq: int) -> dict:
    return {"id": f"wamid.in.{PHONE}.{seq}", "from": PHONE, "timestamp": "1760000000", "type": "text",
            "text": {"body": text}}


def _on_file(channel, key: str):
    with resolve.serving(channel):
        profile = user_store.get_or_create(key)
        user_store.save(profile)
        return profile


def _crm_replies_not_moved():
    """The CRM's replies sent as before the switch (CHAT-TASK-103).

    `linked` makes this instance one with a channel linked to the CRM, which
    refuses the CRM's replies; these tests are about the events of one sent on
    the CRM inbox channel, as before the switch.
    """
    return patch.object(resolve, "read_crm_linked", return_value=False)


def _crm_reply(phone=PHONE, bsuid=None):
    return crm_send.send(
        request_id=str(uuid.uuid4()), phone=phone, bsuid=bsuid, text="Hi, Mei from sales here.",
        agent_id="user-7", agent_name="Mei",
    )


# --- which channels -----------------------------------------------------------


def test_of_the_four_channels_only_the_linked_one_and_the_crm_inbox_are_pushed(world, queue):
    for channel in (world.linked, world.plain, world.phone, world.inbox):
        with _conversation_statements() as sent:
            _push(channel, key_id=PHONE)
        if channel in (world.plain, world.phone):
            assert sent == [], channel.phone_number_id

    events = queue()
    assert len(events) == 2
    linked, inbox = _row(world, world.linked), _row(world, world.inbox)
    assert [event["conversation_ref"] for event in events] == [str(linked["id"]), str(inbox["id"])]
    for row in (linked, inbox):
        assert (row["state"], row["round_no"], row["crm_pushed"]) == ("ai", 0, 1)
    assert _row(world, world.plain) is None and _row(world, world.phone) is None
    assert _count(world) == 2


def test_with_no_turn_channel_the_event_is_queued_and_names_no_conversation(world, queue):
    with _conversation_statements() as sent:
        _push(None, key_id=PHONE)

    (event,) = queue()
    assert "conversation_ref" not in event
    assert sent == []
    assert _count(world) == 0


def test_switched_off_the_conversations_are_neither_read_nor_written(world, redis):
    with _conversation_statements() as sent:
        _push(world.linked, key_id=PHONE)
        _push(world.inbox, key_id=PHONE)

    assert sent == []
    assert _count(world) == 0
    assert redis.lists == {}


# --- every event of a conversation names its row ---------------------------------


def test_every_event_of_a_conversation_names_its_row_and_the_receipt_reads_nothing(world, queue):
    with _meta(), \
            patch.object(session_store, "check_and_increment_daily_count", return_value=False), \
            patch("app.routers.console.settings.console_token", CONSOLE_TOKEN), \
            patch.object(resolve, "read_demo_channel", return_value=world.inbox), \
            patch.object(resolve, "read_inbox_channel", return_value=world.inbox), \
            _crm_replies_not_moved():
        # The customer writes and the bot answers (the day's cap: no model asked).
        whatsapp_webhook._handle_incoming_message(_text("hi", 1), {"wa_id": PHONE}, world.inbox)
        _on_file(world.inbox, PHONE)
        headers = {"X-Console-Token": CONSOLE_TOKEN}
        # The director takes over, replies and gives it back.
        assert client.post("/console/handover", json={"key_id": PHONE, "active": True}, headers=headers).status_code == 200
        assert client.post("/console/reply", json={"key_id": PHONE, "text": "Kelvin here."}, headers=headers).status_code == 200
        assert client.post("/console/handover", json={"key_id": PHONE, "active": False}, headers=headers).status_code == 200
        # The CRM replies, which takes it over again.
        assert _crm_reply()[0] == 200
        with _conversation_statements() as receipt:
            whatsapp_webhook._forward_status(
                {"id": "wamid.out.1", "status": "read", "timestamp": "1760000100", "recipient_id": PHONE}, world.inbox
            )

    row = _row(world, world.inbox)
    assert row["crm_pushed"] == 1
    assert _count(world) == 1
    events = queue()
    kinds = [event["type"] for event in events]
    for kind in ("customer_message", "ai_reply", "handover_changed", "console_reply", "agent_reply", "delivery_status"):
        assert kind in kinds
    for event in events:
        if event["type"] == "delivery_status":
            assert "conversation_ref" not in event
        else:
            assert event["conversation_ref"] == str(row["id"]), event["type"]
    assert receipt == []


# --- which row, when no key is handed over ---------------------------------------


def test_a_visitor_with_only_a_bsuid_row_is_named_by_it_and_no_row_is_made(world, queue):
    with resolve.serving(world.inbox):
        handover.begin(_on_file(world.inbox, BSUID))
    theirs = _row(world, world.inbox, BSUID)

    _push(world.inbox, "agent_reply", crm_events.visitor(PHONE, BSUID, None))

    assert queue()[-1]["conversation_ref"] == str(theirs["id"])
    assert _count(world) == 1
    assert _row(world, world.inbox, BSUID)["crm_pushed"] == 1


def test_a_crm_reply_to_a_visitor_filed_by_their_bsuid_and_the_takeover_after_it_name_one_row(world, queue):
    _on_file(world.inbox, BSUID)

    with _meta(), patch.object(resolve, "read_inbox_channel", return_value=world.inbox), _crm_replies_not_moved():
        assert _crm_reply(PHONE, BSUID)[0] == 200

    reply, = [event for event in queue() if event["type"] == "agent_reply"]
    taken, = [event for event in queue() if event["type"] == "handover_changed"]
    row = _row(world, world.inbox, BSUID)
    assert reply["conversation_ref"] == taken["conversation_ref"] == str(row["id"])
    assert row["state"] == rules.HUMAN
    assert _count(world) == 1


def test_a_row_deleted_after_it_was_read_is_made_again_and_the_event_names_the_new_one(world, queue):
    with resolve.serving(world.inbox):
        handover.begin(_on_file(world.inbox, PHONE))
    old = _row(world, world.inbox)["id"]
    _execute(world.url, "UPDATE customer_conversation SET crm_pushed = 0 WHERE id = %s", (old,))
    marked = conversation_store._mark_pushed

    def cleaned_up_first(row_id):
        _execute(world.url, "DELETE FROM customer_conversation WHERE id = %s", (row_id,))
        return marked(row_id)

    with patch.object(conversation_store, "_mark_pushed", side_effect=cleaned_up_first):
        _push(world.inbox, key_id=PHONE)

    row = _row(world, world.inbox)
    assert row["id"] != old
    assert (row["state"], row["crm_pushed"]) == ("ai", 1)
    assert queue()[-1]["conversation_ref"] == str(row["id"])


# --- the mark -----------------------------------------------------------------------


def test_the_mark_moves_nothing_else_and_a_second_push_writes_nothing(world, queue):
    with resolve.serving(world.inbox):
        handover.begin(_on_file(world.inbox, PHONE))
    _execute(world.url, "UPDATE customer_conversation SET crm_pushed = 0, updated_at = %s", (MORNING,))
    before = _row(world, world.inbox)

    _push(world.inbox, key_id=PHONE)
    assert _row(world, world.inbox) == {**before, "crm_pushed": 1}

    with _conversation_statements() as sent:
        _push(world.inbox, key_id=PHONE)
    assert [statement.lstrip().split()[0].upper() for statement in sent] == ["SELECT"]
    assert _row(world, world.inbox) == {**before, "crm_pushed": 1}
    assert [event["conversation_ref"] for event in queue()][-2:] == [str(before["id"])] * 2


def test_the_workbench_lists_and_changes_show_nothing_more_for_a_push_on_the_demo_channel(world, queue):
    _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.plain.id, "60950000001",
                                                                 updated_at=MORNING))
    viewer = views.Viewer(world.tenant, world.supervisor, "supervisor")
    now = datetime.now()

    def seen():
        listed = views.conversations(viewer, now=now).conversations
        changed = desk.changes(viewer, since=LONG_AGO, now=now).conversations
        return listed, changed

    before = seen()
    assert [summary.id for summary in before[0]] != []
    _push(world.inbox, key_id=PHONE)
    _push(world.phone, key_id=PHONE)

    assert _row(world, world.inbox)["crm_pushed"] == 1
    assert seen() == before


# --- failures -----------------------------------------------------------------------


def test_a_database_that_cannot_be_reached_queues_the_event_without_a_conversation(world, queue, caplog):
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"), \
            caplog.at_level(logging.WARNING):
        _push(world.inbox, "agent_reply", crm_events.visitor(PHONE, BSUID, None))
    tenancy_db.drop_runtime_engine()

    (event,) = queue()
    assert "conversation_ref" not in event
    assert event["visitor"]["phone"] == PHONE
    errors = [record for record in caplog.records if record.name == crm_events.__name__]
    assert [record.levelname for record in errors] == ["ERROR"]
    for identifier in (PHONE, BSUID, "pw"):
        assert identifier not in caplog.text
