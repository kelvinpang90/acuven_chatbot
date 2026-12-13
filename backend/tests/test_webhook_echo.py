"""The webhook carries out a colleague's replies from the phone (CHAT-TASK-038).

DESIGN.md section 3, taking over by echo, section 8.3 and Q-27: each object in
`value.message_echoes` of an `smb_message_echoes` change, on a channel in
coexistence, for a customer the channel answers and not one of its admin
numbers, is handed to `echo.handle` -- after the sync is written and before
anything is queued. One that fails is a 500 with nothing queued, so Meta sends
the whole call again.

Every call goes through the app, signed as Meta signs, as
test_webhook_coexistence.py does; the channels are of one Meta App and stand in
for the database. The handover state is conftest's in-memory stand-in.
"""
import hashlib
import hmac
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fastapi
import httpx
import pytest
import starlette.background
from fastapi.testclient import TestClient

from app.channels import coexistence, echo
from app.main import app
from app.routers import whatsapp_webhook
from app.services import crm_events, handover, llm, whatsapp
from app.services.user_store import user_store
from app.tenancy import resolve

client = TestClient(app)

APP_ID = "1000000438"
SECRET = "demo-secret-echo"
PHONE = "60123450001"
OTHER = "60123450002"
ADMIN = "60100000777"
BUSINESS = "60100000000"


def _channel(phone_number_id: str, reply_scope: str, coexistence: bool, **more) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-3:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=438,
        tenant_slug="tenant-438",
        tenant_status="active",
        app_id=APP_ID,
        business_token=f"demo-token-{phone_number_id[-3:]}",
        app_secret=SECRET,
        reply_scope=reply_scope,
        coexistence=coexistence,
        **more,
    )


# In coexistence and answering everyone, with an admin number.
OPEN = _channel("3000000441", "everyone", True, admin_numbers=(ADMIN,))
# In coexistence and answering PHONE only.
LISTED = _channel("3000000442", "listed", True, reply_numbers=(PHONE,))
# Not in coexistence.
PLAIN = _channel("3000000443", "everyone", False)


@pytest.fixture
def channels():
    known = {channel.phone_number_id: channel for channel in (OPEN, LISTED, PLAIN)}
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))):
        yield known


@pytest.fixture
def told():
    with patch.object(crm_events, "enqueue") as enqueue:
        yield enqueue


@pytest.fixture
def handled():
    """What the webhook hands on, with nothing behind it."""
    with patch.object(echo, "handle") as handle, \
            patch.object(whatsapp_webhook, "_handle_incoming_message") as message, \
            patch.object(whatsapp_webhook, "_forward_status") as status:
        yield SimpleNamespace(echo=handle, message=message, status=status)


def _metadata(phone_number_id: str) -> dict:
    return {"display_phone_number": BUSINESS, "phone_number_id": phone_number_id}


_seq = iter(range(1, 1_000_000))


def _echo(to: str = PHONE, body: str = "Mei here, one moment", message_id: str | None = None) -> dict:
    return {
        "from": BUSINESS,
        "to": to,
        "id": message_id or f"wamid.echo.{next(_seq)}",
        "timestamp": "1760000200",
        "type": "text",
        "text": {"body": body},
    }


def _echoes(phone_number_id: str, *echoes, field: str = "smb_message_echoes") -> dict:
    return {
        "field": field,
        "value": {
            "messaging_product": "whatsapp",
            "metadata": _metadata(phone_number_id),
            "message_echoes": list(echoes),
        },
    }


def _messages(phone_number_id: str, **value) -> dict:
    return {
        "field": "messages",
        "value": {"messaging_product": "whatsapp", "metadata": _metadata(phone_number_id), **value},
    }


def _message(seq: int = 1, sender: str = PHONE) -> dict:
    return {"id": f"wamid.in.{seq}", "from": sender, "timestamp": "1760000300", "type": "text", "text": {"body": "hi"}}


def _status(seq: int = 1) -> dict:
    return {"id": f"wamid.out.{seq}", "status": "read", "timestamp": "1760000100", "recipient_id": PHONE}


def _history(phone_number_id: str) -> dict:
    return {
        "field": "history",
        "value": {"messaging_product": "whatsapp", "metadata": _metadata(phone_number_id), "history": []},
    }


def _post(*changes: dict, secret: str = SECRET) -> httpx.Response:
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "2000000001", "changes": list(changes)}]}
    body = json.dumps(payload).encode()
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={digest}"}
    return client.post("/webhook/whatsapp", content=body, headers=headers)


def _handed(handled) -> list[str]:
    return [call.args[0]["id"] for call in handled.echo.call_args_list]


# --- carried out


def test_a_colleagues_text_takes_over_and_is_filed(channels, conversations, told):
    assert _post(_echoes(OPEN.phone_number_id, _echo(body="  Mei here, one moment \n"))).status_code == 200

    row = conversations.row(OPEN.id, PHONE)
    assert row.state == handover.MODE_HUMAN
    assert row.via == "phone_app"
    with resolve.serving(OPEN):
        assert [(m.role, m.content) for m in user_store.get(PHONE).history] == [
            ("assistant", "Mei here, one moment")
        ]


def test_the_bot_does_not_answer_the_customer_afterwards(channels, conversations, told):
    _post(_echoes(OPEN.phone_number_id, _echo()))

    with patch.object(whatsapp, "send_typing_indicator"), \
            patch.object(whatsapp, "send_raw") as sent, \
            patch.object(llm, "get_reply", return_value="(the bot should not answer)") as reply:
        assert _post(_messages(OPEN.phone_number_id, messages=[_message()])).status_code == 200

    reply.assert_not_called()
    sent.assert_not_called()


def test_bot_from_the_phone_gives_it_back(channels, conversations, told):
    _post(_echoes(OPEN.phone_number_id, _echo()))

    assert _post(_echoes(OPEN.phone_number_id, _echo(body="#BOT"))).status_code == 200

    assert conversations.row(OPEN.id, PHONE).state == handover.MODE_AI


def test_each_echo_object_is_handed_on_in_order(channels, handled):
    first, second = _echo(message_id="wamid.echo.a"), _echo(OTHER, message_id="wamid.echo.b")

    response = _post(_echoes(OPEN.phone_number_id, first, "not an object", ["nor this"], second))

    assert response.status_code == 200
    assert _handed(handled) == ["wamid.echo.a", "wamid.echo.b"]
    assert all(call.args[1] is not None and call.args[1].id == OPEN.id for call in handled.echo.call_args_list)


@pytest.mark.parametrize("echoes", [None, "wamid.echo.a", {"id": "wamid.echo.a"}], ids=["none", "string", "object"])
def test_message_echoes_that_are_not_a_list_are_none(channels, handled, echoes):
    change = _echoes(OPEN.phone_number_id)
    change["value"]["message_echoes"] = echoes

    assert _post(change).status_code == 200

    handled.echo.assert_not_called()


def test_echoes_under_another_field_are_not_handed_on(channels, handled):
    assert _post(_echoes(OPEN.phone_number_id, _echo(), field="messages")).status_code == 200

    handled.echo.assert_not_called()


# --- left alone


def test_a_customer_outside_the_reply_scope_is_left_to_the_colleagues(channels, handled, caplog):
    caplog.set_level(logging.INFO, logger=whatsapp_webhook.logger.name)

    response = _post(
        _echoes(LISTED.phone_number_id, _echo(OTHER, message_id="wamid.echo.out"), _echo(message_id="wamid.echo.in"))
    )

    assert response.status_code == 200
    assert _handed(handled) == ["wamid.echo.in"]
    assert LISTED.phone_number_id in caplog.text
    assert OTHER not in caplog.text
    assert "wamid.echo.out" not in caplog.text


def test_an_echo_outside_the_scope_changes_no_state_and_writes_no_history(channels, conversations, told):
    assert _post(_echoes(LISTED.phone_number_id, _echo(OTHER))).status_code == 200

    assert conversations.rows == {}
    with resolve.serving(LISTED):
        assert user_store.get(OTHER) is None


@pytest.mark.parametrize("admin", [ADMIN, "+60 10-000 0777"])
def test_an_echo_to_an_admin_number_is_skipped(channels, handled, caplog, admin):
    caplog.set_level(logging.INFO, logger=whatsapp_webhook.logger.name)

    assert _post(_echoes(OPEN.phone_number_id, _echo(admin))).status_code == 200

    handled.echo.assert_not_called()
    assert OPEN.phone_number_id in caplog.text
    assert ADMIN not in caplog.text


def test_a_channel_not_in_coexistence_hands_on_nothing_and_warns(channels, handled, caplog):
    caplog.set_level(logging.WARNING, logger=whatsapp_webhook.logger.name)

    assert _post(_echoes(PLAIN.phone_number_id, _echo())).status_code == 200

    handled.echo.assert_not_called()
    assert PLAIN.phone_number_id in caplog.text
    assert "smb_message_echoes" in caplog.text
    assert PHONE not in caplog.text


def test_a_bad_signature_hands_on_nothing(channels, handled):
    response = _post(_echoes(OPEN.phone_number_id, _echo()), secret="demo-secret-other")

    assert response.status_code == 401
    handled.echo.assert_not_called()


# --- the order, and an echo that fails


def test_the_echo_comes_after_the_sync_and_before_anything_is_queued(channels):
    order = []

    def queued(*args, **kwargs):
        order.append("queued")

    with patch.object(coexistence, "record", Mock(side_effect=lambda *args: order.append("written"))), \
            patch.object(echo, "handle", Mock(side_effect=lambda *args: order.append("echo"))), \
            patch.object(fastapi.BackgroundTasks, "add_task", side_effect=queued), \
            patch.object(starlette.background.BackgroundTasks, "add_task", side_effect=queued):
        response = _post(
            _messages(OPEN.phone_number_id, messages=[_message()], statuses=[_status()]),
            _echoes(OPEN.phone_number_id, _echo()),
            _history(OPEN.phone_number_id),
        )

    assert response.status_code == 200
    assert order[:2] == ["written", "echo"]
    assert order[2:] and set(order[2:]) == {"queued"}


def test_an_echo_that_fails_is_a_500_with_nothing_queued(channels, caplog):
    caplog.set_level(logging.DEBUG, logger=whatsapp_webhook.logger.name)
    failing = Mock(side_effect=[None, echo.EchoNotHandled("the takeover was not written")])

    with patch.object(echo, "handle", failing), \
            patch.object(fastapi.BackgroundTasks, "add_task") as queued, \
            patch.object(starlette.background.BackgroundTasks, "add_task") as queued_too, \
            patch.object(whatsapp_webhook, "_handle_incoming_message") as message, \
            patch.object(whatsapp_webhook, "_forward_status") as status:
        response = _post(
            _messages(OPEN.phone_number_id, messages=[_message()], statuses=[_status()]),
            _echoes(OPEN.phone_number_id, _echo(message_id="wamid.echo.ok"), _echo(message_id="wamid.echo.bad")),
        )

    assert response.status_code == 500
    assert failing.call_count == 2
    queued.assert_not_called()
    queued_too.assert_not_called()
    message.assert_not_called()
    status.assert_not_called()
    assert OPEN.phone_number_id in caplog.text
    assert "EchoNotHandled" in caplog.text
    assert PHONE not in caplog.text
    assert "wamid.echo" not in caplog.text
    assert "Mei here" not in caplog.text


def test_an_echo_retried_after_it_failed_is_carried_out(channels, conversations, told):
    failed = _echo(message_id="wamid.echo.again")
    conversations.fail_writes = True
    assert _post(_echoes(OPEN.phone_number_id, failed)).status_code == 500

    conversations.fail_writes = False
    assert _post(_echoes(OPEN.phone_number_id, failed)).status_code == 200

    assert conversations.row(OPEN.id, PHONE).state == handover.MODE_HUMAN
    with resolve.serving(OPEN):
        assert [m.content for m in user_store.get(PHONE).history] == ["Mei here, one moment"]
