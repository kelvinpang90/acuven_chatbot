"""The webhook writes a coexistence number's sync down as Meta sent it (CHAT-TASK-023).

DESIGN.md section 3, history on disk, and section 13, CHAT-023: a change whose
field is one of `coexistence.SYNC_FIELDS`, on an active channel in
coexistence, is written by `coexistence.record` before anything of the call is
queued, whoever the channel answers. A write that fails is a 500 with nothing
queued, so Meta sends the whole call again. An echo is never written down: it
is handed to `echo.handle` on a channel in coexistence and to nothing on one
that is not (CHAT-TASK-038, test_webhook_echo.py).

Every call goes through the app, signed as Meta signs; the channels are of one
Meta App and stand in for the database. Written under a temporary
COEXISTENCE_DIR, at a fixed moment, as test_coexistence.py does.
"""
import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fastapi
import httpx
import pytest
import starlette.background
from fastapi.testclient import TestClient

from app.channels import coexistence
from app.config import settings
from app.main import app
from app.routers import whatsapp_webhook
from app.tenancy import resolve

client = TestClient(app)

APP_ID = "1000000401"
SECRET = "demo-secret-coex"
PHONE = "60123450001"
UNKNOWN = "3000000499"
NOW = datetime(2026, 12, 11, 9, 30, tzinfo=timezone(timedelta(hours=8)))


def _channel(phone_number_id: str, reply_scope: str, coexistence: bool) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-3:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=401,
        tenant_slug="tenant-401",
        tenant_status="active",
        app_id=APP_ID,
        business_token=f"demo-token-{phone_number_id[-3:]}",
        app_secret=SECRET,
        reply_scope=reply_scope,
        coexistence=coexistence,
    )


# In coexistence and answering nobody, as a newly connected number is.
QUIET = _channel("3000000411", "nobody", True)
# In coexistence and answering everyone.
OPEN = _channel("3000000422", "everyone", True)
# Not in coexistence.
PLAIN = _channel("3000000433", "everyone", False)


@pytest.fixture
def channels():
    known = {channel.phone_number_id: channel for channel in (QUIET, OPEN, PLAIN)}
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))):
        yield known


@pytest.fixture
def root(tmp_path):
    with patch.object(settings, "coexistence_dir", str(tmp_path)), \
            patch.object(settings, "chatbot_env", "demo"), \
            patch.object(coexistence, "_now", lambda: NOW):
        yield tmp_path


@pytest.fixture
def handled():
    """What the webhook hands on, with nothing behind it."""
    with patch.object(whatsapp_webhook, "_handle_incoming_message") as message, \
            patch.object(whatsapp_webhook, "_forward_status") as status:
        yield SimpleNamespace(message=message, status=status)


def _metadata(phone_number_id: str) -> dict:
    return {"display_phone_number": "60100000000", "phone_number_id": phone_number_id}


def _history(phone_number_id: str) -> dict:
    """A history push, one item of a callback entry's `changes`."""
    return {
        "field": "history",
        "value": {
            "messaging_product": "whatsapp",
            "metadata": _metadata(phone_number_id),
            "history": [
                {
                    "metadata": {"phase": 0, "chunk_order": 1, "progress": 100},
                    "threads": [{"id": PHONE, "messages": [{"from": PHONE, "text": {"body": "陈先生，明天见"}}]}],
                }
            ],
        },
    }


def _contacts(phone_number_id: str) -> dict:
    """A contacts sync, one item of a callback entry's `changes`."""
    return {
        "field": "smb_app_state_sync",
        "value": {
            "messaging_product": "whatsapp",
            "metadata": _metadata(phone_number_id),
            "state_sync": [{"type": "contact", "contact": {"full_name": "Tan", "phone_number": PHONE}}],
        },
    }


def _messages(phone_number_id: str, **value) -> dict:
    return {
        "field": "messages",
        "value": {"messaging_product": "whatsapp", "metadata": _metadata(phone_number_id), **value},
    }


def _message(seq: int = 1) -> dict:
    return {"id": f"wamid.in.{seq}", "from": PHONE, "timestamp": "1760000000", "type": "text", "text": {"body": "hi"}}


def _status(seq: int = 1) -> dict:
    return {"id": f"wamid.out.{seq}", "status": "read", "timestamp": "1760000100", "recipient_id": PHONE}


def _post(*changes: dict, secret: str = SECRET) -> httpx.Response:
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "2000000001", "changes": list(changes)}]}
    body = json.dumps(payload).encode()
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={digest}"}
    return client.post("/webhook/whatsapp", content=body, headers=headers)


def _written(field: str, channel: resolve.ResolvedChannel) -> list[dict]:
    """The changes in `channel`'s file for `field` today, in order."""
    path = coexistence.path_for(field, channel.id, NOW)
    return [json.loads(line)["change"] for line in path.read_text(encoding="utf-8").splitlines()]


def _files(root) -> list:
    return [path for path in root.rglob("*") if path.is_file()]


# --- written


@pytest.mark.parametrize("sync", [_history, _contacts], ids=["history", "contacts"])
def test_each_sync_is_written_whole_to_its_channels_file(channels, root, handled, sync):
    change = sync(OPEN.phone_number_id)

    assert _post(change).status_code == 200

    assert _written(change["field"], OPEN) == [change]
    assert _files(root) == [coexistence.path_for(change["field"], OPEN.id, NOW)]


def test_a_channel_that_answers_nobody_still_has_its_sync_written(channels, root, handled):
    history, contacts = _history(QUIET.phone_number_id), _contacts(QUIET.phone_number_id)

    assert _post(history, contacts).status_code == 200

    assert _written("history", QUIET) == [history]
    assert _written("smb_app_state_sync", QUIET) == [contacts]


def test_a_call_with_messages_and_a_sync_handles_both(channels, root, handled):
    history = _history(OPEN.phone_number_id)

    response = _post(_messages(OPEN.phone_number_id, messages=[_message()], statuses=[_status()]), history)

    assert response.status_code == 200
    assert _written("history", OPEN) == [history]
    assert [call.args[0]["id"] for call in handled.message.call_args_list] == ["wamid.in.1"]
    assert [call.args[0]["id"] for call in handled.status.call_args_list] == ["wamid.out.1"]


def test_the_sync_is_written_before_anything_is_queued(channels, root):
    order = []

    def recorded(*args):
        order.append("written")

    def queued(*args, **kwargs):
        order.append("queued")

    with patch.object(coexistence, "record", Mock(side_effect=recorded)), \
            patch.object(fastapi.BackgroundTasks, "add_task", side_effect=queued), \
            patch.object(starlette.background.BackgroundTasks, "add_task", side_effect=queued):
        response = _post(
            _messages(OPEN.phone_number_id, messages=[_message()]),
            _history(OPEN.phone_number_id),
        )

    assert response.status_code == 200
    assert order[0] == "written"
    assert "queued" in order


# --- not written


def test_a_channel_not_in_coexistence_writes_nothing_and_says_so(channels, root, handled, caplog):
    caplog.set_level(logging.WARNING, logger=whatsapp_webhook.logger.name)

    assert _post(_history(PLAIN.phone_number_id), _contacts(PLAIN.phone_number_id)).status_code == 200

    assert _files(root) == []
    assert PLAIN.phone_number_id in caplog.text
    assert "history" in caplog.text
    assert "smb_app_state_sync" in caplog.text
    assert PHONE not in caplog.text
    assert "陈先生" not in caplog.text


def test_a_number_with_no_channel_writes_nothing_and_is_warned_about(channels, root, handled, caplog):
    caplog.set_level(logging.WARNING, logger=whatsapp_webhook.logger.name)

    assert _post(_history(UNKNOWN)).status_code == 200

    assert _files(root) == []
    assert UNKNOWN in caplog.text


def test_a_bad_signature_writes_nothing(channels, root, handled):
    response = _post(_history(QUIET.phone_number_id), secret="demo-secret-other")

    assert response.status_code == 401
    assert _files(root) == []


def _echoes(phone_number_id: str) -> dict:
    """A colleague's reply from the phone, one item of a callback entry's `changes`."""
    return {
        "field": "smb_message_echoes",
        "value": {
            "messaging_product": "whatsapp",
            "metadata": _metadata(phone_number_id),
            "message_echoes": [
                {
                    "from": "60100000000",
                    "to": PHONE,
                    "id": "wamid.echo.1",
                    "timestamp": "1760000200",
                    "type": "text",
                    "text": {"body": "陈先生，明天见"},
                }
            ],
        },
    }


def test_another_field_is_not_written(channels, root, handled):
    with patch.object(whatsapp_webhook.echo, "handle") as handle:
        assert _post(_echoes(OPEN.phone_number_id)).status_code == 200

    assert _files(root) == []
    handle.assert_called_once()


def test_a_channel_not_in_coexistence_does_not_handle_its_echoes(channels, root, handled, caplog):
    caplog.set_level(logging.WARNING, logger=whatsapp_webhook.logger.name)

    with patch.object(whatsapp_webhook.echo, "handle") as handle:
        assert _post(_echoes(PLAIN.phone_number_id)).status_code == 200

    handle.assert_not_called()
    assert _files(root) == []
    assert PLAIN.phone_number_id in caplog.text
    assert "smb_message_echoes" in caplog.text
    assert PHONE not in caplog.text
    assert "wamid.echo.1" not in caplog.text
    assert "陈先生" not in caplog.text


# --- a write that fails


def test_a_write_that_fails_is_a_500_with_nothing_queued(channels, root, caplog):
    caplog.set_level(logging.DEBUG, logger=whatsapp_webhook.logger.name)
    failing = Mock(side_effect=OSError("disk full"))

    with patch.object(coexistence, "record", failing), \
            patch.object(fastapi.BackgroundTasks, "add_task") as queued, \
            patch.object(starlette.background.BackgroundTasks, "add_task") as queued_too, \
            patch.object(whatsapp_webhook, "_handle_incoming_message") as message, \
            patch.object(whatsapp_webhook, "_forward_status") as status:
        # The message comes first in the call, and is still not queued.
        response = _post(
            _messages(OPEN.phone_number_id, messages=[_message()], statuses=[_status()]),
            _history(OPEN.phone_number_id),
        )

    assert response.status_code == 500
    failing.assert_called_once()
    queued.assert_not_called()
    queued_too.assert_not_called()
    message.assert_not_called()
    status.assert_not_called()
    assert OPEN.phone_number_id in caplog.text
    assert "OSError" in caplog.text
    assert "disk full" not in caplog.text
    assert "陈先生" not in caplog.text
    assert PHONE not in caplog.text
