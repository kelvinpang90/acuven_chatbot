"""A customer's photo, from its arrival to its original stored, against a database (CHAT-TASK-147).

Marked `integration`: an empty database migrated to head as the demo instance,
one tenant whose default handover is the workbench, one WhatsApp channel of it
with no handover of its own, read back the way the webhook reads it. The audit
log writes to that database; Meta is an httpx.MockTransport; MEDIA_DIR is in
the test's temporary directory. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pymysql
import pytest

from app.config import settings
from app.routers import whatsapp_webhook
from app.services import audit, crm_events, media_arrival, message_media
from app.services.audit import AuditStore
from app.services.user_store import user_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_message_media import JPEG, Meta, _files
from tests.test_migrations import at_head, channel_row, conversation_row, insert, meta_app_row, raw, tenant_row

pytestmark = pytest.mark.integration

PHONE = "60123450147"
NUMBER = "111000147"
TOKEN = "EAAG-token-for-the-tests"
NOW = datetime(2026, 12, 26, 10, 0, 0)
DONE = NOW + timedelta(seconds=3)
EARLIER = datetime(2026, 12, 26, 9, 0, 0)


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


@pytest.fixture
def channel(mysql_url, monkeypatch, tmp_path):
    """The channel as the webhook reads it, its handover its tenant's default; switched on, MEDIA_DIR made."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    tenant = _insert(mysql_url, "tenant", tenant_row("acuven", default_handover="workbench"))
    app = _insert(mysql_url, "meta_app", meta_app_row())
    channel_id = _insert(mysql_url, "channel", channel_row(tenant, app, NUMBER, handover=None))
    _insert(mysql_url, "customer_conversation", conversation_row(tenant, channel_id, PHONE, updated_at=EARLIER))
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr(settings, "mysql_url", mysql_url)
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    monkeypatch.setattr(settings, "media_dir", str(root))
    monkeypatch.setattr(settings, "media_store_enabled", True)
    # The stand-in ciphertexts of test_migrations' rows open to the token.
    monkeypatch.setattr(resolve, "_opened", lambda data, table, column, owner: TOKEN)
    found = resolve.read_channel(NUMBER)
    monkeypatch.setattr(resolve, "channel_by_id", lambda id_: found if id_ == found.id else None)
    monkeypatch.setattr(audit, "audit_store", AuditStore(mysql_url))
    monkeypatch.setattr(media_arrival, "clock", lambda: NOW)
    monkeypatch.setattr(message_media, "clock", lambda: DONE)
    monkeypatch.setattr(message_media, "free_bytes", lambda path: 50 * 1024**3)
    monkeypatch.setattr(message_media, "_last_said", {})
    monkeypatch.setattr(message_media, "transport", httpx.MockTransport(Meta()))
    user_store.reset()
    yield found
    audit.forget_arrival()
    user_store.reset()
    tenancy_db.drop_runtime_engine()


def test_the_tenants_default_handover_is_the_channels(channel):
    assert channel.handover == "workbench"


def test_a_photo_is_filed_registered_and_stored(channel, mysql_url):
    photo = {"id": "wamid.media.db.1", "from": PHONE, "type": "image",
             "image": {"id": "1000000000000001", "mime_type": "image/png", "caption": "this one"}}

    # What comes after the arrival is not this test's: the reply, the CRM.
    with resolve.serving(channel), patch.object(whatsapp_webhook, "_dispatch_by_type", return_value=[]), \
            patch.object(crm_events, "enqueue"):
        whatsapp_webhook.dispatch_message(photo)

    [filed] = _rows(mysql_url, "SELECT id, content, source FROM chat_messages")
    assert (filed["content"], filed["source"]) == ("[photo] this one", "image")
    [registered] = _rows(mysql_url, "SELECT * FROM message_media")
    assert (registered["chat_message_id"], registered["channel_id"], registered["tenant_id"]) == (
        filed["id"],
        channel.id,
        channel.tenant_id,
    )
    assert (registered["kind"], registered["meta_media_id"], registered["status"]) == (
        "image",
        "1000000000000001",
        "pending",
    )
    assert registered["next_try_at"] == registered["created_at"] == NOW

    assert message_media.fetch_due(NOW) == message_media.STORED

    [stored] = _rows(mysql_url, "SELECT * FROM message_media")
    assert (stored["status"], stored["bytes"], stored["mime_type"], stored["stored_at"]) == (
        "stored",
        len(JPEG),
        "image/jpeg",
        DONE,
    )
    final = message_media.path_of(channel.id, stored["storage_name"])
    assert final.read_bytes() == JPEG
    assert _files(Path(settings.media_dir)) == [f"demo/{channel.id}/{stored['storage_name']}"]


def test_switched_off_the_photo_is_filed_and_nothing_registered(channel, mysql_url, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", False)
    photo = {"id": "wamid.media.db.2", "from": PHONE, "type": "image", "image": {"id": "1000000000000001"}}

    with resolve.serving(channel), patch.object(whatsapp_webhook, "_dispatch_by_type", return_value=[]), \
            patch.object(crm_events, "enqueue"):
        whatsapp_webhook.dispatch_message(photo)

    assert len(_rows(mysql_url, "SELECT id FROM chat_messages")) == 1
    assert _rows(mysql_url, "SELECT id FROM message_media") == []
