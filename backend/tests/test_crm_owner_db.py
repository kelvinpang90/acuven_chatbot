"""The CRM's owner written on the conversations, against a database (CHAT-TASK-100).

DESIGN_CRM_LINK.md 0.3 L-3 and 6.1 point 4: on every channel linked to the CRM,
the rows whose customer_ref is the customer's number or BSUID get the owner
when their `crm_owner_set_at` is empty or not later than the CRM's moment;
`updated_at` moves on only when the owner is another one; no row is made. And
point 1: the owner in the CRM's answer to an event is written that way.

Every test here is marked `integration` and starts from an empty database
migrated to head as the demo instance, read and written through the app's
runtime engine, with one tenant written straight in and three WhatsApp
channels of it: `linked` and `also_linked`, linked to the CRM, and `plain`,
not linked. The CRM is a stand-in transport and its queue a stand-in Redis;
nothing reaches the CRM. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import pymysql
import pytest

from app.config import settings
from app.conversations import store as conversation_store
from app.services import crm_events
from app.tenancy import db as tenancy_db
from tests.test_migrations import at_head, channel_row, conversation_row, insert, meta_app_row, raw, tenant_row

pytestmark = pytest.mark.integration

PHONE = "60123450100"
BSUID = "MY.7c1e0100"
OWNER = "crm-user-0042"
OTHER = "crm-user-0077"
MORNING = datetime(2026, 12, 19, 8, 0, 0)
NOW = datetime(2026, 12, 19, 16, 0, 0, 456789)
# The CRM's moments, in UTC.
SET_AT = datetime(2026, 12, 10, 8, 0, 0, 123000, timezone.utc)
EARLIER = SET_AT - timedelta(minutes=5)
LATER = SET_AT + timedelta(minutes=5)


def _naive(at: datetime) -> datetime:
    return at.astimezone(timezone.utc).replace(tzinfo=None)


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
    linked: int
    also_linked: int
    plain: int

    def row(self, channel: int, customer_ref: str = PHONE, **values) -> int:
        """A conversation's row, with the AI, `updated_at` the morning unless given."""
        return _insert(
            self.url,
            "customer_conversation",
            conversation_row(self.tenant, channel, customer_ref, **{"updated_at": MORNING, **values}),
        )

    def read(self, row_id: int) -> dict:
        (found,) = _rows(self.url, "SELECT * FROM customer_conversation WHERE id = %s", (row_id,))
        return found

    def owner(self, row_id: int) -> tuple:
        found = self.read(row_id)
        return found["crm_owner_ref"], found["crm_owner_set_at"], found["updated_at"]

    def count(self) -> int:
        return _rows(self.url, "SELECT COUNT(*) AS n FROM customer_conversation")[0]["n"]


@pytest.fixture
def world(mysql_url, monkeypatch) -> World:
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    url = mysql_url
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="crm_inbox"))
    app_id = _insert(url, "meta_app", meta_app_row())

    def channel(number, display, **values):
        return _insert(url, "channel", channel_row(tenant, app_id, number, display_number=display, **values))

    linked = channel("111", "60111000111", handover="workbench", crm_linked=1)
    also_linked = channel("222", "60111000222", handover="workbench", crm_linked=1)
    plain = channel("333", "60111000333", handover="workbench")
    with patch.object(settings, "mysql_url", url):
        yield World(url, tenant, linked, also_linked, plain)
    tenancy_db.drop_runtime_engine()


def _set(identifiers, owner_ref, set_at, now=NOW) -> bool:
    return conversation_store.set_crm_owner(identifiers, owner_ref, set_at, now)


# --- the condition --------------------------------------------------------------


def test_a_row_with_no_moment_is_written_and_moves_on(world):
    row = world.row(world.linked)

    assert _set([PHONE], OWNER, SET_AT) is True

    assert world.owner(row) == (OWNER, _naive(SET_AT), NOW.replace(microsecond=456000))


def test_a_row_with_an_older_moment_is_written(world):
    row = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(EARLIER))

    assert _set([PHONE], OWNER, SET_AT) is True

    assert world.owner(row) == (OWNER, _naive(SET_AT), NOW.replace(microsecond=456000))


def test_of_two_in_the_same_millisecond_the_later_to_arrive_stands(world):
    row = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(SET_AT))

    assert _set([PHONE], OWNER, SET_AT + timedelta(microseconds=600)) is True

    assert world.owner(row)[:2] == (OWNER, _naive(SET_AT))


def test_a_row_with_a_newer_moment_is_left_as_it_was(world):
    row = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(LATER))
    before = world.read(row)

    assert _set([PHONE], OWNER, SET_AT) is False

    assert world.read(row) == before


def test_no_owner_is_written_too(world):
    row = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(EARLIER))

    assert _set([PHONE], None, SET_AT) is True

    assert world.owner(row) == (None, _naive(SET_AT), NOW.replace(microsecond=456000))


@pytest.mark.parametrize("owner_ref", [OWNER, None], ids=["an-owner", "no-owner"])
def test_the_same_owner_again_moves_the_moment_and_not_updated_at(world, owner_ref):
    row = world.row(world.linked, crm_owner_ref=owner_ref, crm_owner_set_at=_naive(EARLIER))
    before = world.read(row)

    assert _set([PHONE], owner_ref, SET_AT) is True

    after = world.read(row)
    assert after == {**before, "crm_owner_set_at": _naive(SET_AT)}
    assert after["updated_at"] == MORNING


def test_an_owner_that_differs_only_in_case_is_another_one(world):
    row = world.row(world.linked, crm_owner_ref=OWNER.upper(), crm_owner_set_at=_naive(EARLIER))

    _set([PHONE], OWNER, SET_AT)

    assert world.owner(row) == (OWNER, _naive(SET_AT), NOW.replace(microsecond=456000))


def test_updated_at_never_moves_back(world):
    later_than_now = NOW + timedelta(hours=1)
    row = world.row(world.linked, updated_at=later_than_now.replace(microsecond=0))

    _set([PHONE], OWNER, SET_AT)

    assert world.owner(row) == (OWNER, _naive(SET_AT), later_than_now.replace(microsecond=0))


def test_nothing_but_the_two_columns_and_updated_at_is_written(world):
    row = world.row(world.linked, crm_pushed=1, last_message_at=MORNING)
    before = world.read(row)

    _set([PHONE], OWNER, SET_AT)

    assert world.read(row) == {
        **before,
        "crm_owner_ref": OWNER,
        "crm_owner_set_at": _naive(SET_AT),
        "updated_at": NOW.replace(microsecond=456000),
    }


# --- later than now, and at once --------------------------------------------------


def test_two_moments_later_than_now_the_older_arriving_after_does_not_overwrite(world):
    row = world.row(world.linked)
    newer = datetime.now(timezone.utc) + timedelta(days=2)
    older = newer - timedelta(hours=1)

    assert _set([PHONE], OWNER, newer) is True
    assert _set([PHONE], OTHER, older) is False

    assert world.owner(row)[:2] == (OWNER, conversation_store._crm_moment(newer))


@pytest.mark.parametrize("older_first", [True, False], ids=["older-started-first", "newer-started-first"])
def test_two_writes_at_once_leave_the_later_moment(world, older_first):
    rows = [world.row(world.linked), world.row(world.also_linked, BSUID)]
    writes = [(OTHER, EARLIER), (OWNER, LATER)]
    if not older_first:
        writes.reverse()
    answered = {}

    # Both are held at the rows' lock until it is let go, then go in whatever order MySQL gives.
    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT id FROM customer_conversation WHERE id IN (%s, %s) FOR UPDATE", tuple(rows))

        def write(owner_ref, set_at):
            answered[owner_ref] = _set([PHONE, BSUID], owner_ref, set_at)

        threads = [threading.Thread(target=write, args=args) for args in writes]
        for thread in threads:
            thread.start()
            time.sleep(0.2)
        time.sleep(0.3)
        holder.commit()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()

    assert not any(thread.is_alive() for thread in threads)
    assert answered[OWNER] is True
    for row in rows:
        assert world.owner(row)[:2] == (OWNER, _naive(LATER))


# --- which rows --------------------------------------------------------------------


@pytest.mark.parametrize(
    "identifiers, written",
    [
        (["+60 12-345 0100", None], "phone"),
        ([None, BSUID], "bsuid"),
        (["012-345 0100", f" {BSUID} "], "both"),
    ],
    ids=["only-the-number", "only-the-bsuid", "both"],
)
def test_the_number_the_bsuid_or_both_find_their_rows(world, identifiers, written):
    by_phone = world.row(world.linked, PHONE)
    by_bsuid = world.row(world.also_linked, BSUID)

    assert _set(identifiers, OWNER, SET_AT) is True

    assert (world.owner(by_phone)[0] == OWNER) == (written in ("phone", "both"))
    assert (world.owner(by_bsuid)[0] == OWNER) == (written in ("bsuid", "both"))


def test_both_linked_channels_are_written_and_the_unlinked_one_is_not(world):
    linked = world.row(world.linked)
    also_linked = world.row(world.also_linked)
    plain = world.row(world.plain)
    someone_else = world.row(world.linked, "60123450999")
    untouched = {row: world.read(row) for row in (plain, someone_else)}

    assert _set([PHONE], OWNER, SET_AT) is True

    for row in (linked, also_linked):
        assert world.owner(row)[:2] == (OWNER, _naive(SET_AT))
    for row, before in untouched.items():
        assert world.read(row) == before


def test_one_row_written_of_several_is_written(world):
    world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(LATER))
    behind = world.row(world.also_linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(EARLIER))

    assert _set([PHONE], OWNER, SET_AT) is True

    assert world.owner(behind)[:2] == (OWNER, _naive(SET_AT))


def test_no_row_is_made(world):
    plain = world.row(world.plain)

    assert _set([PHONE, BSUID], OWNER, SET_AT) is False

    assert world.count() == 1
    assert world.read(plain)["crm_owner_ref"] is None


def test_a_database_that_cannot_be_reached_names_neither_the_customer_nor_the_owner(world):
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        with pytest.raises(conversation_store.ConversationUnavailable) as failed:
            _set([PHONE, BSUID], OWNER, SET_AT)
    tenancy_db.drop_runtime_engine()

    for said in (PHONE, BSUID, OWNER, "pw"):
        assert said not in str(failed.value)


# --- the CRM's answer to an event ---------------------------------------------------


class FakeRedis:
    def __init__(self, *events):
        self.queue = [json.dumps(event) for event in events]

    def lindex(self, key, index):
        assert key == crm_events.QUEUE_KEY
        return self.queue[index] if self.queue else None

    def lpop(self, key):
        return self.queue.pop(0) if self.queue else None


def _event(phone=PHONE, bsuid=None) -> dict:
    return {
        "event_id": "00000000-0000-4000-8000-000000000100",
        "type": "customer_message",
        "occurred_at": "2026-12-19T08:00:00Z",
        "visitor": {"phone": phone, "bsuid": bsuid, "profile_name": None},
        "message": {"wa_message_id": "wamid.in.100", "body": "hi"},
    }


def _crm(answer: dict) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answer)))


@pytest.fixture
def secret():
    crm_events.reset()
    with patch.object(settings, "crm_events_secret", "test-secret"):
        yield
    crm_events.reset()


def test_the_owner_in_the_crms_answer_is_written_on_the_visitors_rows(world, secret):
    linked = world.row(world.linked, BSUID)
    plain = world.row(world.plain, BSUID)
    redis = FakeRedis(_event(None, BSUID))
    answer = {"result": "stored", "owner_ref": OWNER, "owner_set_at": "2026-12-10T16:00:00.123+08:00"}

    assert crm_events.deliver_one(redis, _crm(answer)) == crm_events.DELIVERED

    assert redis.queue == []
    assert world.owner(linked)[:2] == (OWNER, datetime(2026, 12, 10, 8, 0, 0, 123000))
    assert world.read(plain)["crm_owner_ref"] is None


def test_a_null_moment_in_the_crms_answer_changes_nothing(world, secret):
    row = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(EARLIER))
    before = world.read(row)
    redis = FakeRedis(_event())

    crm_events.deliver_one(redis, _crm({"result": "stored", "owner_ref": None, "owner_set_at": None}))

    assert redis.queue == []
    assert world.read(row) == before


def test_a_database_that_fails_under_the_answer_still_delivers_the_event(world, secret, caplog):
    redis = FakeRedis(_event(PHONE, BSUID), _event())
    answer = {"result": "stored", "owner_ref": OWNER, "owner_set_at": "2026-12-10T08:00:00.123Z"}
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"), caplog.at_level(logging.WARNING):
        assert crm_events.deliver_one(redis, _crm(answer)) == crm_events.DELIVERED
    tenancy_db.drop_runtime_engine()

    assert len(redis.queue) == 1
    errors = [record for record in caplog.records if record.name == crm_events.__name__]
    assert [record.levelname for record in errors] == ["ERROR"]
    for said in (PHONE, BSUID, OWNER, "pw"):
        assert said not in caplog.text
