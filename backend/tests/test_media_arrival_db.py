"""A customer's photo, from its arrival to its original on disk, on a real MySQL (CHAT-TASK-147).

Marked `integration`: an empty database migrated to head as the demo instance,
one tenant whose default handover is the workbench and one WhatsApp channel of
it with none of its own, read back through `resolve` as the webhook reads it
-- its credentials stood in for, since the rows hold no real ciphertext. The
audit log is the app's `AuditStore` on that database; Meta is an
httpx.MockTransport; MEDIA_DIR is in the test's temporary directory. The AI's
own download of the photo fails, so the model is never asked. Numbers are
plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
from datetime import datetime, timedelta
from unittest.mock import patch

import httpx
import pytest

from app.config import settings
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, llm, message_media, whatsapp_media
from app.services.audit import AuditStore
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_media_arrival import PHONE
from tests.test_message_media import JPEG, TOKEN, Meta
from tests.test_message_media_db import _insert, _rows
from tests.test_migrations import at_head, channel_row, meta_app_row, tenant_row

pytestmark = pytest.mark.integration

NUMBER = "111000147"


@pytest.fixture
def channel(mysql_url, monkeypatch, tmp_path):
    """The channel as the webhook resolves it, MEDIA_STORE_ENABLED on, the audit log on the database."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    tenant = _insert(mysql_url, "tenant", tenant_row("acuven", default_handover="workbench"))
    app = _insert(mysql_url, "meta_app", meta_app_row())
    _insert(mysql_url, "channel", channel_row(tenant, app, NUMBER))
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr(settings, "mysql_url", mysql_url)
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    monkeypatch.setattr(settings, "media_dir", str(root))
    monkeypatch.setattr(settings, "media_store_enabled", True)
    monkeypatch.setattr(
        resolve, "_opened", lambda data, table, column, owner: TOKEN if table == "channel" else "not-a-real-secret"
    )
    found = resolve.read_channel(NUMBER)
    monkeypatch.setattr(resolve, "channel_by_id", lambda id_: found if id_ == found.id else None)
    monkeypatch.setattr(message_media, "free_bytes", lambda path: 50 * 1024**3)
    monkeypatch.setattr(message_media, "_last_said", {})
    monkeypatch.setattr(message_media, "transport", httpx.MockTransport(Meta()))
    with patch.object(audit, "audit_store", AuditStore(mysql_url)):
        yield found
    audit.forget_arrival()
    audit.close()
    tenancy_db.drop_runtime_engine()


def test_a_photo_is_registered_on_arrival_and_its_original_stored(channel):
    # The tenant's default, as the channel has no handover of its own.
    assert channel.handover == "workbench"
    photo = {"id": "wamid.media.147", "from": PHONE, "type": "image",
             "image": {"id": "1234567890", "mime_type": "image/jpeg"}}

    with resolve.serving(channel), \
            patch.object(whatsapp_media, "fetch_media", side_effect=whatsapp_media.MediaError("not in a test")), \
            patch.object(llm, "get_reply") as get_reply:
        dispatch_message(photo)

    get_reply.assert_not_called()
    url = settings.mysql_url
    [message] = _rows(url, "SELECT id, content, source FROM chat_messages WHERE role = 'user'")
    assert (message["content"], message["source"]) == ("[photo]", "image")
    [media] = _rows(url, "SELECT * FROM message_media")
    assert (media["chat_message_id"], media["tenant_id"], media["channel_id"]) == (
        message["id"], channel.tenant_id, channel.id
    )
    assert (media["kind"], media["meta_media_id"], media["status"]) == ("image", "1234567890", "pending")

    assert message_media.fetch_due(datetime.now() + timedelta(seconds=1)) == message_media.STORED

    [media] = _rows(url, "SELECT * FROM message_media")
    assert (media["status"], media["bytes"], media["mime_type"]) == ("stored", len(JPEG), "image/jpeg")
    assert message_media.path_of(channel.id, media["storage_name"]).read_bytes() == JPEG
