"""The CRM's owner notice and its old requests, through the HTTP door against a database (CHAT-TASK-103).

DESIGN_CRM_LINK.md 0.3 section 6.1, section 7 and section 15 rule 6:
`POST /internal/crm/owner` writes the owner as the answer to an event does
(CHAT-TASK-100's `set_crm_owner`) and says `stored` when a row was written,
`ignored` when none was, 503 when the database cannot be written; and while
any channel of the instance is linked to the CRM -- a disabled one too --
`/send` and `/handback` are a 422 `moved_to_workbench`, as before once none is.

Every test here is marked `integration` and starts from an empty database
migrated to head as the demo instance, read and written through the app's
runtime engine, with one tenant written straight in and three WhatsApp
channels of it: `linked` and `also_linked`, linked to the CRM, and `plain`,
not linked. The CRM send's keys are in a stand-in Redis and Meta is stubbed
to fail the test if it is called; nothing reaches Meta or the CRM. Numbers and
owners are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pymysql
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.routers import internal_crm
from app.services import crm_send, whatsapp
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_migrations import at_head, channel_row, conversation_row, insert, meta_app_row, raw, tenant_row

pytestmark = pytest.mark.integration

client = TestClient(app)

SECRET = "test-send-secret"
NOW = 1_760_000_000
PHONE = "60123450113"
BSUID = "MY.7c1e0113"
OWNER = "crm-user-0113"
OTHER = "crm-user-0177"
REQUEST_ID = "3f2b8c1e-5d4a-4e6f-9a7b-1c2d3e4f5113"
MORNING = datetime(2026, 12, 19, 8, 0, 0)
# The CRM's moments, in UTC.
SET_AT = datetime(2026, 12, 10, 8, 0, 0, 123000, timezone.utc)
EARLIER = SET_AT - timedelta(minutes=5)
LATER = SET_AT + timedelta(minutes=5)
MOVED = {"result": "rejected", "error_code": "moved_to_workbench"}


def _naive(at: datetime) -> datetime:
    return at.astimezone(timezone.utc).replace(tzinfo=None)


def _iso(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        id_ = insert(conn, table, values)
        conn.commit()
        return id_
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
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

    def owner(self, row_id: int) -> tuple:
        (found,) = _rows(self.url, "SELECT * FROM customer_conversation WHERE id = %s", (row_id,))
        return found["crm_owner_ref"], found["crm_owner_set_at"]

    def count(self) -> int:
        return _rows(self.url, "SELECT COUNT(*) AS n FROM customer_conversation")[0]["n"]

    def unlink(self, *channels: int) -> None:
        for channel in channels:
            _execute(self.url, "UPDATE channel SET crm_linked = 0 WHERE id = %s", (channel,))
        resolve.clear_cache()


class FakeRedis:
    """The CRM send's keys."""

    def __init__(self):
        self.keys: dict[str, str] = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        return True

    def get(self, key):
        return self.keys.get(key)

    def delete(self, key):
        return 1 if self.keys.pop(key, None) is not None else 0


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
    resolve.clear_cache()
    with patch.object(settings, "mysql_url", url), \
            patch.object(settings, "crm_send_secret", SECRET), \
            patch.object(settings, "crm_send_secret_previous", ""), \
            patch.object(internal_crm, "_now", lambda: NOW), \
            patch.object(whatsapp, "send_raw", side_effect=AssertionError("nothing is sent to Meta here")):
        yield World(url, tenant, linked, also_linked, plain)
    resolve.clear_cache()
    tenancy_db.drop_runtime_engine()


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    crm_send.reset()
    monkeypatch.setattr(crm_send, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield fake
    crm_send.reset()


def _post(url: str, request: dict):
    body = json.dumps(request).encode()
    signature = "sha256=" + hmac.new(SECRET.encode(), f"{NOW}.".encode() + body, hashlib.sha256).hexdigest()
    return client.post(url, content=body, headers={
        "Content-Type": "application/json", "X-Acuven-Timestamp": str(NOW), "X-Acuven-Signature": signature,
    })


def _notice(visitor=None, owner_ref=OWNER, set_at=SET_AT):
    return _post("/internal/crm/owner", {
        "type": "owner_changed",
        "visitor": {"phone": PHONE} if visitor is None else visitor,
        "owner_ref": owner_ref,
        "owner_set_at": _iso(set_at),
    })


def _send():
    return _post("/internal/crm/send", {
        "request_id": REQUEST_ID,
        "visitor": {"phone": PHONE, "bsuid": None},
        "text": "Hello from the CRM",
        "agent": {"id": "user-7", "name": "Mei"},
    })


def _handback():
    return _post("/internal/crm/handback", {
        "request_id": REQUEST_ID,
        "visitor": {"phone": PHONE, "bsuid": None},
        "agent": {"id": "user-9", "name": "Manager Lim"},
    })


# --- the owner notice -------------------------------------------------------------


def test_a_notice_that_writes_a_row_is_stored(world):
    row = world.row(world.linked)

    response = _notice()

    assert (response.status_code, response.json()) == (200, {"result": "stored"})
    assert world.owner(row) == (OWNER, _naive(SET_AT))


def test_a_notice_by_the_bsuid_alone_finds_its_row(world):
    row = world.row(world.linked, BSUID)

    assert _notice({"bsuid": BSUID}).json() == {"result": "stored"}
    assert world.owner(row) == (OWNER, _naive(SET_AT))


def test_no_owner_is_stored_as_null(world):
    row = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(EARLIER))

    assert _notice(owner_ref=None).json() == {"result": "stored"}
    assert world.owner(row) == (None, _naive(SET_AT))


def test_of_two_rows_one_written_is_stored(world):
    newer = world.row(world.linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(LATER))
    behind = world.row(world.also_linked, crm_owner_ref=OTHER, crm_owner_set_at=_naive(EARLIER))

    assert _notice().json() == {"result": "stored"}
    assert world.owner(newer) == (OTHER, _naive(LATER))
    assert world.owner(behind) == (OWNER, _naive(SET_AT))


def test_no_conversation_is_ignored_and_no_row_is_made(world):
    response = _notice()

    assert (response.status_code, response.json()) == (200, {"result": "ignored"})
    assert world.count() == 0


def test_rows_all_newer_are_ignored_and_left_as_they_were(world):
    rows = [world.row(channel, crm_owner_ref=OTHER, crm_owner_set_at=_naive(LATER))
            for channel in (world.linked, world.also_linked)]

    assert _notice().json() == {"result": "ignored"}
    for row in rows:
        assert world.owner(row) == (OTHER, _naive(LATER))


def test_a_row_on_a_channel_not_linked_is_ignored_and_not_written(world):
    plain = world.row(world.plain)

    assert _notice().json() == {"result": "ignored"}
    assert world.owner(plain) == (None, None)


def test_with_no_channel_linked_a_notice_is_ignored(world):
    world.unlink(world.linked, world.also_linked)
    rows = [world.row(channel) for channel in (world.linked, world.plain)]

    assert _notice().json() == {"result": "ignored"}
    for row in rows:
        assert world.owner(row) == (None, None)


def test_a_database_that_cannot_be_written_is_503_and_names_nobody(world, caplog):
    caplog.set_level(logging.DEBUG)
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        response = _notice({"phone": PHONE, "bsuid": BSUID})
    tenancy_db.drop_runtime_engine()

    assert (response.status_code, response.json()) == (503, {"result": "unavailable"})
    logged = "\n".join(record.getMessage() for record in caplog.records)
    for said in (PHONE, BSUID, OWNER):
        assert said not in logged
        assert said not in response.text


# --- the old requests, moved to the workbench ------------------------------------------


def test_with_a_linked_channel_a_send_is_422_and_its_key_is_freed(world, redis):
    response = _send()

    assert (response.status_code, response.json()) == (422, MOVED)
    assert redis.keys == {}


def test_with_a_linked_channel_a_hand_back_is_422(world):
    response = _handback()
    assert (response.status_code, response.json()) == (422, MOVED)


def test_a_disabled_linked_channel_counts(world, redis):
    world.unlink(world.also_linked)
    _execute(world.url, "UPDATE channel SET status = 'disabled' WHERE id = %s", (world.linked,))
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.tenant,))
    resolve.clear_cache()

    sent, handed_back = _send(), _handback()
    assert (sent.status_code, sent.json()) == (422, MOVED)
    assert (handed_back.status_code, handed_back.json()) == (422, MOVED)
    assert redis.keys == {}


def test_unlinked_the_old_requests_are_as_before(world, redis):
    world.unlink(world.linked, world.also_linked)
    inbox = resolve.ResolvedChannel(
        id=world.plain, phone_number_id="333", status="active", tenant_id=world.tenant,
        tenant_slug="first-example", tenant_status="active", app_id="1000000001",
        business_token="not-a-real-token", app_secret="not-a-real-secret", handover="crm_inbox",
        reply_scope="everyone",
    )

    with patch.object(resolve, "read_inbox_channel", return_value=inbox):
        response = _handback()
    assert (response.status_code, response.json()) == (200, {"result": "not_active", "handover": None})

    # No inbox channel is "not sent", the answer of before. The hand-back's is still cached.
    resolve.clear_cache()
    with patch.object(resolve, "read_inbox_channel", return_value=None):
        response = _send()
    assert (response.status_code, response.json()) == (503, {"result": "unavailable"})
    assert redis.keys == {}


def test_a_database_that_cannot_be_read_makes_the_old_requests_503(world, redis):
    tenancy_db.drop_runtime_engine()
    resolve.clear_cache()
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        sent, handed_back = _send(), _handback()
    tenancy_db.drop_runtime_engine()

    assert (sent.status_code, sent.json()) == (503, {"result": "unavailable"})
    assert (handed_back.status_code, handed_back.json()) == (503, {"result": "unavailable"})
    assert redis.keys == {}
