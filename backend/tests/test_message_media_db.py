"""The originals' rows against a database (CHAT-TASK-146, DESIGN_FULL_RECORD.md 4.1 M-1 to M-6).

Every test here is marked `integration` and starts from an empty database
migrated to head as the demo instance, read and written through the app's
runtime engine, with one tenant written straight in, one WhatsApp channel of
it, one customer's message and conversation. The channel is handed to the code
as the cache would have it; Meta is an httpx.MockTransport; MEDIA_DIR is in the
test's temporary directory. The row is registered at NOW, and the clock the
module reads after a download says DONE. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import os
import stat
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.services import message_media
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_message_media import DOWNLOAD, FILENAME, JPEG, PHONE, TOKEN, Chunks, Meta, _files
from tests.test_migrations import (
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    raw,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 25, 10, 0, 0)
DONE = NOW + timedelta(seconds=3)
EARLIER = datetime(2026, 12, 25, 9, 0, 0)
TOMORROW = datetime(2026, 12, 26, 0, 5, 0)
MS = timedelta(milliseconds=1)
OTHER_PHONE = "60123450999"
CONVERSATION_ID = "00000000-0000-4000-8000-000000000146"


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


def _message(url, tenant: int, channel: int, customer_ref: str | None = PHONE) -> int:
    return _insert(
        url,
        "chat_messages",
        {"conversation_id": CONVERSATION_ID, "key_id": f"whatsapp:{customer_ref or PHONE}", "tenant_id": tenant,
         "channel_id": channel, "customer_ref": customer_ref, "channel": "whatsapp", "bot_id": "retail",
         "role": "user", "content": "[photo]", "source": "image", "created_at": "2026-12-25 10:00:00.000"},
    )


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel_id: int
    message: int
    channel: resolve.ResolvedChannel
    root: Path


@pytest.fixture
def world(mysql_url, monkeypatch, tmp_path):
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    url = mysql_url
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    app = _insert(url, "meta_app", meta_app_row())
    channel_id = _insert(url, "channel", channel_row(tenant, app, "111000146"))
    message = _message(url, tenant, channel_id)
    _insert(
        url,
        "customer_conversation",
        conversation_row(tenant, channel_id, PHONE, updated_at=EARLIER, last_message_at=EARLIER),
    )
    channel = resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id="111000146",
        status="active",
        tenant_id=tenant,
        tenant_slug="acuven",
        tenant_status="active",
        app_id="1000000001",
        business_token=TOKEN,
        app_secret="not-a-real-secret",
        handover="workbench",
    )
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr(resolve, "channel_by_id", lambda id_: channel if id_ == channel_id else None)
    monkeypatch.setattr(settings, "mysql_url", url)
    monkeypatch.setattr(settings, "media_dir", str(root))
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    monkeypatch.setattr(message_media, "clock", lambda: DONE)
    monkeypatch.setattr(message_media, "free_bytes", lambda path: 50 * 1024**3)
    monkeypatch.setattr(message_media, "_last_said", {})
    yield World(url, tenant, channel_id, message, channel, root)
    tenancy_db.drop_runtime_engine()


@pytest.fixture
def meta(monkeypatch):
    def install(**kwargs) -> Meta:
        fake = Meta(**kwargs)
        monkeypatch.setattr(message_media, "transport", httpx.MockTransport(fake))
        return fake

    return install


def _register(world, message=None, media=None) -> None:
    media = media or message_media.Media("image", "1234567890", "image/png", None)
    assert message_media.register(world.message if message is None else message, world.channel, media, NOW)


def _media(world, message=None) -> dict:
    [row] = _rows(world.url, "SELECT * FROM message_media WHERE chat_message_id = %s", (message or world.message,))
    return row


def _conversation(world) -> tuple:
    [row] = _rows(
        world.url,
        "SELECT updated_at, last_message_at FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
        (world.channel_id, PHONE),
    )
    return row["updated_at"], row["last_message_at"]


def _set(world, sql, params=()) -> None:
    _execute(world.url, f"UPDATE message_media SET {sql} WHERE chat_message_id = %s", (*params, world.message))


# --- registering ----------------------------------------------------------------------------


def test_registering_writes_one_pending_row_due_now(world):
    media = message_media.Media("document", "1234567890", "application/pdf", FILENAME)

    assert message_media.register(world.message, world.channel, media, NOW + timedelta(microseconds=1500))

    row = _media(world)
    assert {key: row[key] for key in ("tenant_id", "channel_id", "kind", "mime_type", "filename", "meta_media_id")} == {
        "tenant_id": world.tenant,
        "channel_id": world.channel_id,
        "kind": "document",
        "mime_type": "application/pdf",
        "filename": FILENAME,
        "meta_media_id": "1234567890",
    }
    assert (row["status"], row["attempts"], row["bytes"], row["stored_at"]) == ("pending", 0, None, None)
    assert row["next_try_at"] == row["created_at"] == NOW + timedelta(milliseconds=1)
    assert message_media.is_stored_name(row["storage_name"]) and row["storage_name"].startswith("2026-12/")


@pytest.mark.parametrize("mime_type", [None, "", "x/" + "y" * 126])
def test_no_type_or_one_too_long_is_registered_as_an_octet_stream(world, mime_type):
    _register(world, media=message_media.Media("video", "1234567890", mime_type, None))

    assert _media(world)["mime_type"] == message_media.OCTET_STREAM


def test_registering_twice_logs_and_does_not_raise(world, caplog):
    media = message_media.Media("document", "1234567890", None, FILENAME)
    _register(world, media=media)

    with caplog.at_level(logging.INFO):
        assert message_media.register(world.message, world.channel, media, NOW) is False

    assert "IntegrityError" in caplog.text
    assert FILENAME not in caplog.text and PHONE not in caplog.text
    assert len(_rows(world.url, "SELECT id FROM message_media")) == 1


# --- fetching -------------------------------------------------------------------------------


def test_registered_then_fetched_the_original_is_stored_where_it_belongs(world, meta):
    meta()
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.STORED

    row = _media(world)
    # Sent as a PNG; the first bytes say JPEG.
    assert (row["status"], row["bytes"], row["mime_type"], row["stored_at"], row["next_try_at"]) == (
        "stored",
        len(JPEG),
        "image/jpeg",
        DONE,
        None,
    )
    final = message_media.path_of(world.channel_id, row["storage_name"])
    assert final == world.root / "demo" / str(world.channel_id) / Path(row["storage_name"])
    assert final.read_bytes() == JPEG
    assert _files(world.root) == [f"demo/{world.channel_id}/{row['storage_name']}"]
    if os.name == "posix":
        for directory in (final.parent.parent.parent, final.parent.parent, final.parent):
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(final.stat().st_mode) == 0o600
    assert _conversation(world) == (DONE, EARLIER)
    assert message_media.fetch_due(NOW) is None


def test_nothing_due_is_nothing_done(world, meta):
    fake = meta()
    _register(world)

    assert message_media.fetch_due(NOW - MS) is None

    assert fake.requests == []
    assert _media(world)["next_try_at"] == NOW


def test_the_earliest_due_goes_first(world, meta):
    meta()
    later = _message(world.url, world.tenant, world.channel_id)
    _register(world, message=later)
    _register(world)
    _execute(world.url, "UPDATE message_media SET next_try_at = %s WHERE chat_message_id = %s", (EARLIER, world.message))

    assert message_media.fetch_due(NOW) == message_media.STORED

    assert (_media(world)["status"], _media(world, later)["status"]) == ("stored", "pending")


def test_two_at_once_one_downloads(world, meta):
    fake = meta()
    _register(world)
    tenancy_db.runtime_engine()
    together = threading.Barrier(2)
    due = message_media._due

    def both_read_it(engine, now):
        row = due(engine, now)
        together.wait(10)
        return row

    message_media._due = both_read_it
    results = []
    try:
        threads = [threading.Thread(target=lambda: results.append(message_media.fetch_due(NOW))) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
    finally:
        message_media._due = due

    assert sorted(results) == sorted([message_media.STORED, message_media.TAKEN])
    assert fake.hosts().count("lookaside.fbsbx.com") == 1
    assert _media(world)["status"] == "stored"


def test_a_message_deleted_during_the_download_takes_its_file_with_it(world, meta):
    def deleted_meanwhile(request):
        _execute(world.url, "DELETE FROM chat_messages WHERE id = %s", (world.message,))
        return httpx.Response(200, content=JPEG)

    meta(download=deleted_meanwhile)
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.GONE

    assert _rows(world.url, "SELECT id FROM message_media") == []
    assert _files(world.root) == []
    assert _conversation(world) == (EARLIER, EARLIER)


@pytest.mark.parametrize(("status", "outcome", "kept"), [
    ("failed", message_media.STORED, True),
    ("expired", message_media.GONE, False),
])
def test_a_row_moved_on_during_the_download(world, meta, status, outcome, kept):
    def moved_meanwhile(request):
        _set(world, "status = %s", (status,))
        return httpx.Response(200, content=JPEG)

    meta(download=moved_meanwhile)
    _register(world)

    assert message_media.fetch_due(NOW) == outcome

    row = _media(world)
    assert row["status"] == ("stored" if kept else status)
    assert message_media.path_of(world.channel_id, row["storage_name"]).exists() is kept
    assert len(_files(world.root)) == (1 if kept else 0)


def test_a_stop_in_the_middle_is_no_attempt_and_the_claim_lapses(world, meta, monkeypatch):
    meta(download=lambda request: httpx.Response(200, stream=Chunks([JPEG[:3000], JPEG[3000:]])))
    _register(world)
    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(message_media._local, "stopping", stopping, raising=False)

    assert message_media.fetch_due(NOW) == message_media.STOPPED

    row = _media(world)
    assert (row["status"], row["attempts"], row["next_try_at"]) == ("pending", 0, NOW + timedelta(minutes=10))
    assert _files(world.root) == []


def test_a_database_failing_at_the_mark_keeps_the_file_and_the_next_round_writes_over_it(world, meta, monkeypatch):
    meta()
    _register(world)
    real = message_media.operations.transaction
    calls = []

    def failing_second(engine, work):
        calls.append(1)
        if len(calls) == 2:
            raise sa.exc.OperationalError("UPDATE", {}, Exception("gone away"))
        return real(engine, work)

    monkeypatch.setattr(message_media.operations, "transaction", failing_second)

    assert message_media.fetch_due(NOW) == message_media.UNMARKED

    row = _media(world)
    assert row["status"] == "pending"
    assert message_media.path_of(world.channel_id, row["storage_name"]).read_bytes() == JPEG

    assert message_media.fetch_due(NOW + timedelta(minutes=10)) == message_media.STORED

    assert _media(world)["status"] == "stored"
    assert _files(world.root) == [f"demo/{world.channel_id}/{row['storage_name']}"]


# --- not this time --------------------------------------------------------------------------


@pytest.mark.parametrize(("before", "minutes"), [(0, 1), (1, 5), (2, 15), (3, 60), (4, 360), (9, 360)])
def test_not_fetched_it_is_tried_again_later(world, meta, before, minutes):
    meta(meta=httpx.Response(500, json={"error": {}}))
    _register(world)
    _set(world, "attempts = %s", (before,))

    assert message_media.fetch_due(NOW) == message_media.RETRY

    row = _media(world)
    assert (row["status"], row["attempts"]) == ("pending", before + 1)
    assert row["next_try_at"] == DONE + timedelta(minutes=minutes)
    assert _files(world.root) == []
    assert _conversation(world) == (EARLIER, EARLIER)


@pytest.mark.parametrize("unavailable", [None, resolve.ChannelUnavailable("cannot open")])
def test_no_channel_to_fetch_with_is_tried_again(world, meta, monkeypatch, unavailable):
    fake = meta()

    def gone(channel_id):
        if unavailable is not None:
            raise unavailable
        return None

    monkeypatch.setattr(resolve, "channel_by_id", gone)
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.RETRY

    assert _media(world)["attempts"] == 1
    assert fake.requests == []


def test_six_days_on_it_is_failed_and_the_conversation_moves_on(world, meta):
    meta(meta=httpx.Response(404, json={}))
    _register(world)
    _set(world, "created_at = %s", (DONE - timedelta(days=6),))

    assert message_media.fetch_due(NOW) == message_media.FAILED

    row = _media(world)
    assert (row["status"], row["attempts"], row["next_try_at"]) == ("failed", 1, None)
    assert _conversation(world) == (DONE, EARLIER)


def test_a_millisecond_short_of_six_days_it_is_tried_again(world, meta):
    meta(meta=httpx.Response(404, json={}))
    _register(world)
    _set(world, "created_at = %s", (DONE - timedelta(days=6) + MS,))

    assert message_media.fetch_due(NOW) == message_media.RETRY

    assert _media(world)["status"] == "pending"


# --- too large ------------------------------------------------------------------------------


def test_meta_saying_more_than_100_mb_is_too_large_with_its_size(world, meta):
    fake = meta(meta={"url": DOWNLOAD, "file_size": message_media.MAX_BYTES + 1})
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.TOO_LARGE

    row = _media(world)
    assert (row["status"], row["bytes"], row["next_try_at"]) == ("too_large", message_media.MAX_BYTES + 1, None)
    assert fake.hosts() == ["graph.facebook.com"]
    assert _files(world.root) == []
    assert _conversation(world) == (DONE, EARLIER)


def test_more_than_meta_said_is_too_large_without_a_size(world, meta, monkeypatch):
    monkeypatch.setattr(message_media, "MAX_BYTES", 5000)
    meta(meta={"url": DOWNLOAD, "file_size": 100})
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.TOO_LARGE

    row = _media(world)
    assert (row["status"], row["bytes"]) == ("too_large", None)
    assert _files(world.root) == []
    assert _conversation(world) == (DONE, EARLIER)


# --- the guards -----------------------------------------------------------------------------


def test_less_than_5_gb_left_nothing_is_claimed(world, meta, monkeypatch, caplog):
    fake = meta()
    _register(world)
    monkeypatch.setattr(message_media, "free_bytes", lambda path: 1024**3)

    with caplog.at_level(logging.INFO):
        assert message_media.fetch_due(NOW) is None

    row = _media(world)
    assert (row["status"], row["attempts"], row["next_try_at"]) == ("pending", 0, NOW)
    assert fake.requests == []
    assert "5 GB" in caplog.text


def _stored_today(world, size: int, customer_ref=PHONE, stored_at=EARLIER) -> None:
    message = _message(world.url, world.tenant, world.channel_id, customer_ref)
    _insert(
        world.url,
        "message_media",
        {"tenant_id": world.tenant, "channel_id": world.channel_id, "chat_message_id": message, "kind": "video",
         "mime_type": "video/mp4", "bytes": size, "storage_name": "2026-12/" + "b" * 32, "meta_media_id": "55",
         "status": "stored", "created_at": stored_at, "stored_at": stored_at},
    )


@pytest.mark.parametrize("reported", [True, False])
def test_past_the_customers_300_mb_today_it_waits_for_tomorrow_and_is_no_attempt(world, meta, monkeypatch, reported):
    monkeypatch.setattr(message_media, "DAILY_BYTES", 20000)
    _stored_today(world, 20000 - len(JPEG) + 1)
    meta(meta={"url": DOWNLOAD, "file_size": len(JPEG)} if reported else {"url": DOWNLOAD})
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.POSTPONED

    row = _media(world)
    assert (row["status"], row["attempts"], row["next_try_at"]) == ("pending", 0, TOMORROW)
    assert _files(world.root) == []
    assert _conversation(world) == (EARLIER, EARLIER)


@pytest.mark.parametrize(
    ("customer_ref", "stored_at"),
    [(PHONE, NOW - timedelta(days=1)), (OTHER_PHONE, EARLIER)],
)
def test_yesterdays_and_another_customers_do_not_count(world, meta, monkeypatch, customer_ref, stored_at):
    monkeypatch.setattr(message_media, "DAILY_BYTES", 20000)
    _stored_today(world, 20000, customer_ref, stored_at)
    meta()
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.STORED


def test_a_message_with_no_customer_has_no_daily_limit_and_no_conversation(world, meta, monkeypatch):
    monkeypatch.setattr(message_media, "DAILY_BYTES", 0)
    meta()
    nobody = _message(world.url, world.tenant, world.channel_id, None)
    _register(world, message=nobody)

    assert message_media.fetch_due(NOW) == message_media.STORED

    assert _media(world, nobody)["status"] == "stored"
    assert _conversation(world) == (EARLIER, EARLIER)


def test_waiting_for_tomorrow_six_days_on_it_is_failed_and_no_attempt(world, meta, monkeypatch):
    monkeypatch.setattr(message_media, "DAILY_BYTES", 0)
    meta()
    _register(world)
    _set(world, "created_at = %s", (DONE - timedelta(days=6),))

    assert message_media.fetch_due(NOW) == message_media.FAILED

    assert (_media(world)["status"], _media(world)["attempts"]) == ("failed", 0)


# --- the conversation -----------------------------------------------------------------------


def test_a_conversation_moved_during_the_download_is_moved_past_it(world, meta):
    meanwhile = DONE - timedelta(seconds=1)

    def moved_meanwhile(request):
        _execute(world.url, "UPDATE customer_conversation SET updated_at = %s", (meanwhile,))
        return httpx.Response(200, content=JPEG)

    meta(download=moved_meanwhile)
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.STORED

    assert _conversation(world) == (DONE, EARLIER)


def test_a_conversation_already_later_is_not_moved_back(world, meta):
    ahead = DONE + timedelta(hours=1)
    _execute(world.url, "UPDATE customer_conversation SET updated_at = %s", (ahead,))
    meta()
    _register(world)

    assert message_media.fetch_due(NOW) == message_media.STORED

    assert _conversation(world) == (ahead, EARLIER)


# --- what is logged -------------------------------------------------------------------------


def test_nothing_logged_names_the_customer_the_file_the_address_or_the_token(world, meta, caplog):
    media = message_media.Media("document", "1234567890", "application/pdf", FILENAME)
    with caplog.at_level(logging.INFO):
        meta()
        _register(world, media=media)
        assert message_media.fetch_due(NOW) == message_media.STORED
        other = _message(world.url, world.tenant, world.channel_id)
        meta(meta=httpx.Response(500))
        _register(world, message=other, media=media)
        assert message_media.fetch_due(NOW) == message_media.RETRY

    assert caplog.records, "something should have been logged"
    for secret in (PHONE, FILENAME, DOWNLOAD, "lookaside", "secretish", TOKEN):
        assert secret not in caplog.text
