"""A message's original in the workbench, against a database (CHAT-TASK-148, DESIGN_FULL_RECORD.md 4.2).

Every test here is marked `integration`, logs in and uses the endpoints
against an empty database migrated to head as the demo instance, with the rows
written straight in: Alice's tenant on the workbench, with a channel that
takes the tenant's handover, one linked to the CRM and one handed to the phone
app; her customer's messages, with originals in each status and one without;
another customer's on the same channel; another tenant's. Alice is a
colleague, not a supervisor, bound to no CRM user. The files are written where
`message_media.path_of` puts them, under MEDIA_DIR in the test's temporary
directory. Numbers and names are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import create_app
from app.routers import workbench_desk
from app.services import message_media
from app.tenancy import db as tenancy_db
from app.workbench import auth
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
from tests.test_workbench_api import BASE_URL, COOKIE, JSON

pytestmark = pytest.mark.integration

API = "/api/workbench"
SLUG = "first-example"
USERNAME = "alice"
PASSWORD = "correct horse battery"
PHONE = "60123450148"
OTHER_PHONE = "60123450149"
AUDIT_ID = "00000000-0000-4000-8000-000000000148"
CREATED = datetime(2026, 12, 25, 10, 0, 0)
OLD = datetime(2026, 1, 1, 0, 0, 0)
META_ID = "8817264501148"
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 8
HTML = b"<html><body><script>alert(document.cookie)</script></body></html>"


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def client():
    with patch.object(settings, "workbench_enabled", True):
        return TestClient(create_app(), base_url=BASE_URL)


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


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    main: int
    crm: int
    phone: int
    alice: int
    conversation: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(mysql_url, monkeypatch, tmp_path, digest) -> World:
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    url = mysql_url
    monkeypatch.setattr(settings, "mysql_url", url)
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    recent = datetime.now() - timedelta(minutes=1)
    app = _insert(url, "meta_app", meta_app_row())
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="workbench"))
    main = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    crm = _insert(url, "channel", channel_row(tenant, app, "222", crm_linked=1))
    phone = _insert(url, "channel", channel_row(tenant, app, "333", handover="phone_app"))
    _insert(url, "assignment_settings", settings_row(tenant))
    alice = _insert(url, "workbench_account", account_row(tenant, USERNAME, password_hash=digest))
    conversation = _insert(url, "customer_conversation", conversation_row(tenant, main, PHONE, updated_at=recent))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "777"))
    _insert(url, "assignment_settings", settings_row(other_tenant))
    yield World(url, tenant, main, crm, phone, alice, conversation, other_tenant, other_channel)
    tenancy_db.drop_runtime_engine()


def _message(world: World, *, channel=None, ref=PHONE, tenant=None, content="[photo]") -> int:
    return _insert(
        world.url,
        "chat_messages",
        {"conversation_id": AUDIT_ID, "key_id": f"whatsapp:{ref}", "tenant_id": tenant or world.tenant,
         "channel_id": channel or world.main, "customer_ref": ref, "channel": "whatsapp", "bot_id": "retail",
         "role": "user", "content": content, "source": "image", "created_at": CREATED},
    )


def _original(world: World, message: int, *, kind="image", status="stored", mime_type="image/jpeg",
              filename=None, size=None, content: bytes | None = JPEG, channel=None, tenant=None) -> str:
    """A `message_media` row for `message`, and, when stored and `content` is given, its file; its storage name."""
    channel = channel or world.main
    storage = f"2026-12/{secrets.token_hex(16)}"
    stored = status == "stored"
    _insert(
        world.url,
        "message_media",
        {"tenant_id": tenant or world.tenant, "channel_id": channel, "chat_message_id": message, "kind": kind,
         "mime_type": mime_type, "filename": filename,
         "bytes": (len(content) if content is not None else size) if stored else size,
         "storage_name": storage, "meta_media_id": META_ID, "status": status, "attempts": 2,
         "next_try_at": None if stored else CREATED, "created_at": CREATED, "stored_at": CREATED if stored else None},
    )
    if stored and content is not None:
        path = message_media.path_of(channel, storage)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return storage


def _logged_in(client) -> str:
    client.cookies.clear()
    response = client.post(
        f"{API}/session",
        content=json.dumps({"tenant": SLUG, "username": USERNAME, "password": PASSWORD}),
        headers={"Content-Type": JSON},
    )
    assert response.status_code == 200
    return response.headers["set-cookie"][len(f"{COOKIE}="):].split(";", 1)[0]


def _get(client, token, path, **kwargs):
    client.cookies.clear()
    headers = {"Cookie": f"{COOKIE}={token}"} if token else {}
    headers.update(kwargs.pop("headers", {}))
    return client.get(path, headers=headers, **kwargs)


def _media_path(conversation: int, message: int) -> str:
    return f"{API}/conversations/{conversation}/messages/{message}/media"


def _idle_due_at(world: World):
    [row] = _rows(world.url, "SELECT idle_due_at FROM workbench_account WHERE id = %s", (world.alice,))
    return row["idle_due_at"]


# -- the detail ----------------------------------------------------------------------------


def test_each_message_of_the_detail_has_its_original_and_a_page_further_back_too(world, client):
    plain = _message(world, content="Hello")
    stored = _message(world)
    statuses = {}
    for status in ("pending", "failed", "too_large", "expired"):
        statuses[status] = _message(world)
        _original(world, statuses[status], kind="document", status=status, mime_type="application/pdf",
                  filename="invoice.pdf", size=2048 if status == "too_large" else None)
    storage = _original(world, stored, filename="receipt.jpg")
    page = _message(world)
    _original(world, page, kind="document", mime_type=message_media.OCTET_STREAM, filename="page.html", content=HTML)
    said_a_photo = _message(world)
    _original(world, said_a_photo, mime_type=message_media.OCTET_STREAM, filename="look.jpg", content=HTML)
    photo_as_file = _message(world)
    _original(world, photo_as_file, kind="document", filename="IMG_0001.jpg")
    token = _logged_in(client)

    detail = _get(client, token, f"{API}/conversations/{world.conversation}")
    assert detail.status_code == 200
    media = {message["id"]: message["media"] for message in detail.json()["messages"]}
    assert media[plain] is None
    assert media[stored] == {"kind": "image", "filename": "receipt.jpg", "bytes": len(JPEG), "status": "stored",
                             "inline": True}
    for status, message in statuses.items():
        assert media[message] == {"kind": "document", "filename": "invoice.pdf",
                                  "bytes": 2048 if status == "too_large" else None, "status": status,
                                  "inline": False}
    assert media[page]["inline"] is False
    assert media[said_a_photo] == {"kind": "image", "filename": "look.jpg", "bytes": len(HTML), "status": "stored",
                                   "inline": False}
    assert media[photo_as_file]["inline"] is False
    for hidden in (storage, storage.split("/")[1], META_ID, "image/jpeg", "application/pdf", "octet-stream",
                   "storage_name", "meta_media_id", "mime_type", "attempts"):
        assert hidden not in detail.text

    older = _get(client, token, f"{API}/conversations/{world.conversation}", params={"before": str(page)})
    assert older.status_code == 200
    older_media = {message["id"]: message["media"] for message in older.json()["messages"]}
    assert older_media[stored] == media[stored] and older_media[plain] is None
    assert page not in older_media


# -- the original --------------------------------------------------------------------------


def test_an_original_is_given_byte_for_byte_and_by_range_and_counts_no_operation(world, client):
    stored = _message(world)
    _original(world, stored, filename="receipt.jpg")
    token = _logged_in(client)
    _execute(world.url, "UPDATE workbench_account SET idle_due_at = %s WHERE id = %s", (OLD, world.alice))

    whole = _get(client, token, _media_path(world.conversation, stored))
    assert whole.status_code == 200
    assert whole.content == JPEG
    assert (whole.headers["content-type"], whole.headers["content-disposition"]) == (
        "image/jpeg", 'inline; filename="receipt.jpg"'
    )
    part = _get(client, token, _media_path(world.conversation, stored), headers={"Range": "bytes=100-1099"})
    assert part.status_code == 206 and part.content == JPEG[100:1100]
    past = _get(client, token, _media_path(world.conversation, stored), headers={"Range": f"bytes={len(JPEG)}-"})
    assert past.status_code == 416
    for response in (whole, part, past):
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert response.headers["cache-control"] == "private, no-store"
    assert _idle_due_at(world) == OLD


def test_a_web_page_and_a_pdf_are_only_downloaded(world, client):
    page = _message(world)
    _original(world, page, kind="document", mime_type=message_media.OCTET_STREAM, filename="page.html", content=HTML)
    pdf = _message(world)
    _original(world, pdf, kind="document", mime_type=message_media.OCTET_STREAM, filename="invoice.pdf",
              content=b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    photo = _message(world)
    _original(world, photo)
    token = _logged_in(client)

    for message, name in ((page, "page.html"), (pdf, "invoice.pdf")):
        response = _get(client, token, _media_path(world.conversation, message))
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["content-disposition"] == f'attachment; filename="{name}"'
    downloaded = _get(client, token, _media_path(world.conversation, photo), params={"download": "1"})
    assert downloaded.status_code == 200
    assert downloaded.headers["content-disposition"] == f'attachment; filename="image-{photo}.jpg"'


def test_the_switch_off_still_gives_what_was_stored(world, client, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", False)
    stored = _message(world)
    _original(world, stored)
    token = _logged_in(client)
    response = _get(client, token, _media_path(world.conversation, stored))
    assert response.status_code == 200 and response.content == JPEG


def test_every_original_not_seen_is_one_404_byte_for_byte(world, client):
    other_tenant_conversation = _insert(
        world.url, "customer_conversation", conversation_row(world.other_tenant, world.other_channel, PHONE)
    )
    other_tenant_message = _message(world, channel=world.other_channel, tenant=world.other_tenant)
    _original(world, other_tenant_message, channel=world.other_channel, tenant=world.other_tenant)
    crm_conversation = _insert(
        world.url, "customer_conversation", conversation_row(world.tenant, world.crm, PHONE, crm_owner_ref="user-9")
    )
    crm_message = _message(world, channel=world.crm)
    _original(world, crm_message, channel=world.crm)
    phone_conversation = _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.phone, PHONE))
    phone_message = _message(world, channel=world.phone)
    _original(world, phone_message, channel=world.phone)
    _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.main, OTHER_PHONE))
    someone_elses = _message(world, ref=OTHER_PHONE)
    _original(world, someone_elses)
    without = _message(world)
    pending = _message(world)
    _original(world, pending, status="pending")
    token = _logged_in(client)

    answers = [
        _get(client, token, _media_path(other_tenant_conversation, other_tenant_message)),
        _get(client, token, _media_path(crm_conversation, crm_message)),
        _get(client, token, _media_path(phone_conversation, phone_message)),
        _get(client, token, _media_path(world.conversation, someone_elses)),
        _get(client, token, _media_path(world.conversation, crm_message)),
        _get(client, token, _media_path(world.conversation, without)),
        _get(client, token, _media_path(world.conversation, pending)),
        _get(client, token, _media_path(world.conversation, 2**63 - 1)),
        _get(client, token, _media_path(world.conversation, "x1")),
    ]
    for response in answers:
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert len({(response.content, tuple(response.headers.items())) for response in answers}) == 1

    unsigned = _get(client, None, _media_path(world.conversation, someone_elses))
    assert (unsigned.status_code, unsigned.json()) == (401, {"detail": "not_authenticated"})


def test_a_file_not_on_disk_is_404_and_an_error_naming_the_row_alone(world, client, caplog):
    stored = _message(world)
    storage = _original(world, stored, filename="receipt-60123450148.jpg")
    message_media.path_of(world.main, storage).unlink()
    [row] = _rows(world.url, "SELECT id FROM message_media WHERE chat_message_id = %s", (stored,))
    token = _logged_in(client)

    with caplog.at_level(logging.ERROR, logger=workbench_desk.__name__):
        response = _get(client, token, _media_path(world.conversation, stored))

    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    [line] = [record for record in caplog.records if record.name == workbench_desk.__name__]
    assert line.levelno == logging.ERROR
    assert line.getMessage() == f"workbench: the original {row['id']} is stored but its file is not there"
    assert PHONE not in caplog.text and "receipt" not in caplog.text and storage.split("/")[1] not in caplog.text
