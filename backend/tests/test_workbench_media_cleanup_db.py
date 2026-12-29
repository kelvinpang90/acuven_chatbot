"""The originals' part of the daily cleanup against a database (CHAT-TASK-149, DESIGN_FULL_RECORD.md 4.4).

Every test here is marked `integration` and starts from an empty database
migrated to head, with one tenant written straight in, keeping its records 12
months, one WhatsApp channel of it, and two customers' conversations. The
instance record says the demo's unless a test writes `production` there, and
CHATBOT_ENV says the same, so the originals are under MEDIA_DIR/{that}/ in the
test's temporary directory, through services/message_media.py's own paths.
The cleanup runs on 2028-02-10 at 04:00: the messages of 12 months go before
2027-02-10 on production. MEDIA_STORE_ENABLED is off throughout. The moment a
conversation is moved on to is TOUCHED, a few seconds after the cleanup began.
Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pymysql
import pytest

from app.config import settings
from app.services import message_media
from app.tenancy import db as tenancy_db
from app.workbench import media_cleanup, retention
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

NOW = datetime(2028, 2, 10, 4, 0, 0)
TOUCHED = NOW + timedelta(seconds=7)
DAY = timedelta(days=1)
MS = timedelta(milliseconds=1)
CUTOFF = datetime(2027, 2, 10)
LONG_AGO = datetime(2026, 1, 5, 9, 0, 0)
EARLIER = datetime(2028, 2, 1, 12, 0, 0)
# 90 days and 6 days before NOW.
EXPIRY_LINE = NOW - timedelta(days=90)
GIVE_UP_LINE = NOW - timedelta(days=6)
PHONE = "60123450149"
OTHER_PHONE = "60123450150"
FILENAME = "my identity card.jpg"
CONVERSATION_ID = "00000000-0000-4000-8000-000000000149"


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


def _ids(url, table) -> list[int]:
    return [row["id"] for row in _rows(url, f"SELECT id FROM {table} ORDER BY id")]


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    root: Path


@pytest.fixture
def world(mysql_url, monkeypatch, tmp_path) -> World:
    at_head(monkeypatch, mysql_url, "demo")
    url = mysql_url
    tenant = _insert(url, "tenant", tenant_row("acuven", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111000149"))
    for phone in (PHONE, OTHER_PHONE):
        _insert(
            url,
            "customer_conversation",
            conversation_row(tenant, channel, phone, updated_at=EARLIER, last_message_at=EARLIER),
        )
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr(settings, "media_dir", str(root))
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    monkeypatch.setattr(settings, "media_store_enabled", False)
    monkeypatch.setattr(settings, "coexistence_dir", str(tmp_path / "coexistence"))
    monkeypatch.setattr(media_cleanup, "clock", lambda: TOUCHED)
    return World(url, tenant, channel, root)


@pytest.fixture
def engine(world):
    engine = tenancy_db.engine_from_url(world.url, feature="the originals' cleanup tests")
    yield engine
    engine.dispose()


def _production(world: World, monkeypatch) -> None:
    _execute(world.url, "UPDATE chatbot_instance SET env = 'production'")
    monkeypatch.setattr(settings, "chatbot_env", "production")


@pytest.fixture
def production(world, monkeypatch) -> World:
    _production(world, monkeypatch)
    return world


def _message(world: World, created_at: datetime, phone: str = PHONE) -> int:
    return _insert(
        world.url,
        "chat_messages",
        {"conversation_id": CONVERSATION_ID, "key_id": f"whatsapp:{phone}", "tenant_id": world.tenant,
         "channel_id": world.channel, "customer_ref": phone, "channel": "whatsapp", "bot_id": "retail",
         "role": "user", "content": "[photo]", "source": "image", "created_at": created_at},
    )


_names = iter(range(1, 1_000_000))


def _original(world: World, message: int, status: str, created_at: datetime, *, file: bool = True) -> tuple[int, Path]:
    """The message's `message_media` row, and its file on disk unless told not."""
    storage_name = f"{created_at:%Y-%m}/{next(_names):032x}"
    media_id = _insert(
        world.url,
        "message_media",
        {"tenant_id": world.tenant, "channel_id": world.channel, "chat_message_id": message, "kind": "image",
         "mime_type": "image/jpeg", "filename": FILENAME, "bytes": 21 if status == "stored" else None,
         "storage_name": storage_name, "meta_media_id": "1234567890", "status": status, "attempts": 0,
         "next_try_at": created_at if status == "pending" else None, "created_at": created_at,
         "stored_at": created_at if status == "stored" else None},
    )
    path = message_media.path_of(world.channel, storage_name)
    if file:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xff\xd8\xff an original")
    return media_id, path


def _status(world: World, media_id: int) -> str | None:
    rows = _rows(world.url, "SELECT status FROM message_media WHERE id = %s", (media_id,))
    return rows[0]["status"] if rows else None


def _conversation(world: World, phone: str = PHONE) -> tuple:
    [row] = _rows(
        world.url,
        "SELECT updated_at, last_message_at FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
        (world.channel, phone),
    )
    return row["updated_at"], row["last_message_at"]


def _stuck(monkeypatch, path: Path) -> None:
    real_unlink = os.unlink

    def unlink(target, *args, **kwargs):
        if os.fspath(target) == str(path):
            raise PermissionError(13, "Permission denied")
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)


def _no_customer(caplog, *names: str) -> None:
    messages = [record.getMessage() for record in caplog.records]
    for text in (PHONE, OTHER_PHONE, FILENAME, *names):
        assert all(text not in message for message in messages), text


# -- 9: the messages' originals on production -------------------------------------------------------


def test_due_messages_go_with_their_originals_and_those_not_due_or_pushed_stay(production, engine, caplog):
    world = production
    stored = _message(world, CUTOFF - MS)
    _, stored_file = _original(world, stored, "stored", CUTOFF - MS)
    # Its file never written, or gone already: the message goes all the same.
    pending = _message(world, LONG_AGO)
    _original(world, pending, "pending", LONG_AGO, file=False)
    plain = _message(world, LONG_AGO)
    kept = _message(world, CUTOFF)
    _, kept_file = _original(world, kept, "stored", CUTOFF)
    _execute(world.url, "UPDATE customer_conversation SET crm_pushed = 1 WHERE customer_ref = %s", (OTHER_PHONE,))
    pushed = _message(world, LONG_AGO, OTHER_PHONE)
    _, pushed_file = _original(world, pushed, "stored", LONG_AGO)

    with caplog.at_level(logging.INFO):
        report = retention.run_daily(engine, now=NOW)

    assert _ids(world.url, "chat_messages") == [kept, pushed]
    assert [row["chat_message_id"] for row in _rows(world.url, "SELECT chat_message_id FROM message_media"
                                                               " ORDER BY chat_message_id")] == [kept, pushed]
    assert not stored_file.exists() and kept_file.exists() and pushed_file.exists()
    assert pending not in _ids(world.url, "chat_messages") and plain not in _ids(world.url, "chat_messages")
    assert report.deleted[retention.MESSAGES] == 3 and report.message_files == 2
    assert report.failed == {} and report.unfinished == []
    assert "and 0 records with the conversations and 2 originals with the messages;" in report.line()
    _no_customer(caplog, stored_file.name)


def test_a_file_not_deleted_keeps_its_message_holds_up_none_and_goes_the_next_day(
    production, engine, monkeypatch, caplog
):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    # The earliest, so the first of every read that does not leave it out.
    stuck = _message(world, LONG_AGO)
    stuck_media, stuck_file = _original(world, stuck, "stored", LONG_AGO)
    others = [_message(world, LONG_AGO + index * MS) for index in range(1, 6)]
    files = [_original(world, message, "stored", LONG_AGO)[1] for message in others]
    # One pushed, so the CRM's count is written as well.
    _execute(world.url, "UPDATE customer_conversation SET crm_pushed = 1 WHERE customer_ref = %s", (OTHER_PHONE,))
    pushed = _message(world, LONG_AGO, OTHER_PHONE)
    real_files = media_cleanup.message_files
    asked = []

    def message_files(engine, ids):
        asked.append(list(ids))
        return real_files(engine, ids)

    monkeypatch.setattr(media_cleanup, "message_files", message_files)

    with caplog.at_level(logging.INFO), monkeypatch.context() as patched:
        _stuck(patched, stuck_file)
        report = retention.run_daily(engine, now=NOW)

    assert _ids(world.url, "chat_messages") == [stuck, pushed]
    assert _status(world, stuck_media) == "stored" and stuck_file.exists()
    assert not any(path.exists() for path in files)
    # Read once, and left out of every read after.
    assert [stuck in ids for ids in asked] == [True] + [False] * (len(asked) - 1) and len(asked) == 3
    assert report.deleted[retention.MESSAGES] == 5 and report.message_files == 5
    assert report.failed == {retention.MESSAGES: "1 originals not deleted"} and report.unfinished == []
    retention_lines = [(record.levelno, record.getMessage()) for record in caplog.records
                       if record.name == retention.__name__]
    assert [level for level, _ in retention_lines] == [logging.ERROR, logging.WARNING]
    assert "kept 1 due messages of conversations pushed to the CRM" in retention_lines[0][1]
    assert "failed: messages (1 originals not deleted)" in retention_lines[1][1]
    [cleanup_line] = [record.getMessage() for record in caplog.records if record.name == media_cleanup.__name__]
    assert f"message {stuck} (PermissionError)" in cleanup_line
    _no_customer(caplog, stuck_file.name)

    report = retention.run_daily(engine, now=NOW + DAY)

    assert _ids(world.url, "chat_messages") == [pushed] and not stuck_file.exists()
    assert report.deleted[retention.MESSAGES] == 1 and report.failed == {}


# -- 12: the demo's originals past 90 days -----------------------------------------------------------


def test_on_the_demo_an_original_90_days_old_goes_its_row_is_expired_and_its_message_stays(world, engine, caplog):
    gone_message = _message(world, EXPIRY_LINE - MS)
    gone, gone_file = _original(world, gone_message, "stored", EXPIRY_LINE - MS)
    missing, _ = _original(world, _message(world, LONG_AGO), "stored", LONG_AGO, file=False)
    at_line, at_line_file = _original(world, _message(world, EXPIRY_LINE), "stored", EXPIRY_LINE)
    failed, _ = _original(world, _message(world, LONG_AGO), "failed", LONG_AGO, file=False)
    before = _conversation(world)

    with caplog.at_level(logging.INFO):
        report = retention.run_daily(engine, now=NOW)

    assert (_status(world, gone), _status(world, missing), _status(world, at_line), _status(world, failed)) == (
        "expired", "expired", "stored", "failed"
    )
    assert not gone_file.exists() and at_line_file.exists()
    assert gone_message in _ids(world.url, "chat_messages") and len(_ids(world.url, "chat_messages")) == 4
    assert _conversation(world) == before
    assert report.deleted[retention.MEDIA_EXPIRED] == 2 and report.failed == {} and report.unfinished == []
    _no_customer(caplog, gone_file.name)


@pytest.mark.parametrize("instance", ["production", "unreadable"])
def test_on_production_or_with_the_record_not_read_no_original_expires(world, engine, monkeypatch, instance):
    _production(world, monkeypatch)
    if instance == "unreadable":
        monkeypatch.setattr(settings, "chatbot_env", "demo")

        def broken(connection):
            raise RuntimeError("the instance record broke")

        monkeypatch.setattr(tenancy_db, "recorded_env", broken)
    # Within the 12 months, so the message stays on production too.
    old = EXPIRY_LINE - DAY
    media_id, path = _original(world, _message(world, old), "stored", old)

    report = retention.clean(engine, now=NOW)

    assert _status(world, media_id) == "stored" and path.exists()
    assert retention.MEDIA_EXPIRED not in report.deleted
    if instance == "unreadable":
        assert report.failed[retention.MEDIA_EXPIRED] == "RuntimeError"
    else:
        assert retention.MEDIA_EXPIRED not in report.failed


def test_on_the_demo_a_file_not_deleted_stays_stored_holds_up_none_and_goes_the_next_day(
    world, engine, monkeypatch
):
    monkeypatch.setattr(retention, "BATCH", 2)
    stuck, stuck_file = _original(world, _message(world, LONG_AGO), "stored", LONG_AGO)
    others = [_original(world, _message(world, LONG_AGO), "stored", LONG_AGO)[0] for _ in range(4)]

    with monkeypatch.context() as patched:
        _stuck(patched, stuck_file)
        report = retention.clean(engine, now=NOW)

    assert _status(world, stuck) == "stored" and stuck_file.exists()
    assert all(_status(world, media_id) == "expired" for media_id in others)
    assert report.deleted[retention.MEDIA_EXPIRED] == 4
    assert report.failed == {retention.MEDIA_EXPIRED: "1 originals not deleted"}

    report = retention.clean(engine, now=NOW + DAY)

    assert _status(world, stuck) == "expired" and not stuck_file.exists()
    assert report.deleted[retention.MEDIA_EXPIRED] == 1 and report.failed == {}


# -- 13: the originals never fetched in 6 days --------------------------------------------------------


@pytest.mark.parametrize("instance", ["demo", "production"])
def test_a_pending_original_6_days_old_is_failed_and_its_conversation_moves_on(world, engine, monkeypatch, instance):
    if instance == "production":
        _production(world, monkeypatch)
    given_up, _ = _original(world, _message(world, GIVE_UP_LINE - MS), "pending", GIVE_UP_LINE - MS, file=False)
    at_line, _ = _original(world, _message(world, GIVE_UP_LINE, OTHER_PHONE), "pending", GIVE_UP_LINE, file=False)

    report = retention.clean(engine, now=NOW)

    [row] = _rows(world.url, "SELECT status, next_try_at, attempts FROM message_media WHERE id = %s", (given_up,))
    assert (row["status"], row["next_try_at"], row["attempts"]) == ("failed", None, 0)
    assert _status(world, at_line) == "pending"
    # Moved on to the moment it was done, not the cleanup's; the last message's moment as it was.
    assert _conversation(world) == (TOUCHED, EARLIER)
    assert _conversation(world, OTHER_PHONE) == (EARLIER, EARLIER)
    assert report.deleted[retention.MEDIA_GIVEN_UP] == 1 and report.failed == {}


def test_a_conversation_moved_past_the_moment_keeps_its_own(world, engine):
    later = TOUCHED + timedelta(hours=1)
    _execute(world.url, "UPDATE customer_conversation SET updated_at = %s WHERE customer_ref = %s", (later, PHONE))
    given_up, _ = _original(world, _message(world, LONG_AGO), "pending", LONG_AGO, file=False)

    retention.clean(engine, now=NOW)

    assert _status(world, given_up) == "failed"
    assert _conversation(world) == (later, EARLIER)


# -- 14: the files nobody claims ----------------------------------------------------------------------


def _aged(path: Path, at: datetime) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(b"\xff\xd8\xff an original")
    os.utime(path, (at.timestamp(), at.timestamp()))
    return path


def test_old_files_whose_row_is_gone_or_done_go_and_those_pending_or_stored_stay(world, engine, caplog):
    old = NOW - DAY - timedelta(seconds=1)
    young = NOW - DAY + timedelta(seconds=1)
    # Rows made two days ago: neither 12 nor 13 changes them.
    recent = NOW - 2 * DAY
    kept, gone = [], []
    for status in ("pending", "stored"):
        kept.append(_aged(_original(world, _message(world, recent), status, recent)[1], old))
    for status in ("expired", "failed", "too_large"):
        gone.append(_aged(_original(world, _message(world, recent), status, recent)[1], old))
    # No row at all, as a conversation deleted by hand leaves it.
    instance = world.root / "demo" / str(world.channel)
    gone.append(_aged(instance / "2028-01" / f"{999:032x}", old))
    kept.append(_aged(instance / "2028-01" / f"{998:032x}", young))
    # A download's temporary file, row or none.
    gone.append(_aged(instance / "2028-01" / f"{997:032x}.0badc0de.part", old))
    # Not ours: left, and counted.
    kept.append(_aged(instance / "2028-01" / "notes.txt", old))
    kept.append(_aged(world.root / "demo" / "notes" / "2028-01" / f"{996:032x}", old))

    with caplog.at_level(logging.INFO):
        report = retention.run_daily(engine, now=NOW)

    assert all(path.exists() for path in kept) and not any(path.exists() for path in gone)
    assert report.deleted[retention.MEDIA_FILES] == 5
    assert report.failed == {} and report.unfinished == []
    [warning] = [record.getMessage() for record in caplog.records
                 if record.name == media_cleanup.__name__ and record.levelno == logging.WARNING]
    assert warning.startswith("the daily cleanup left 2 entries under the originals' directory untouched")
    _no_customer(caplog, *(path.name for path in kept + gone))


def test_the_rows_not_read_delete_no_file_and_fail(world, engine):
    old = NOW - DAY - timedelta(seconds=1)
    unclaimed = _aged(world.root / "demo" / str(world.channel) / "2028-01" / f"{999:032x}", old)
    _execute(world.url, "RENAME TABLE message_media TO message_media_away")
    try:
        report = retention.clean(engine, now=NOW)
    finally:
        _execute(world.url, "RENAME TABLE message_media_away TO message_media")

    assert unclaimed.exists()
    assert report.failed[retention.MEDIA_FILES] == "ProgrammingError"
    assert report.deleted[retention.MEDIA_FILES] == 0
