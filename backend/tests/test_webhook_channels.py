"""The webhook finds each change's channel by its number (CHAT-TASK-013).

DESIGN.md section 5.2 point 1: an inbound call is routed by
`entry[].changes[].value.metadata.phone_number_id`, its signature is checked
with the secret of that channel's Meta App, and a number with no channel is a
200 with nothing done (N-5). Each message is then answered as a turn on its
channel (`resolve.serving`), so a reply, and a file a tool uploads, go out on
the number the message came in on without anyone passing the channel along.

Two channels of two Meta Apps stand in for the database; every credential is a
short example value.
"""
import dataclasses
import hashlib
import hmac
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fastapi
import httpx
import pytest
import starlette.background
from fastapi.testclient import TestClient

from app.console import events
from app.main import app
from app.routers import whatsapp_webhook
from app.services import crm_events, llm, whatsapp, whatsapp_media
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve

client = TestClient(app)


def _channel(phone_number_id: str, app_id: str, token: str, secret: str) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-3:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=int(app_id[-3:]),
        tenant_slug=f"tenant-{app_id[-3:]}",
        tenant_status="active",
        app_id=app_id,
        business_token=token,
        app_secret=secret,
        # Who is answered is CHAT-TASK-018's, in test_webhook_allowlist.py.
        reply_scope="everyone",
    )


ACME = _channel("3000000101", "1000000101", "demo-token-acme", "demo-secret-acme")
BETA = _channel("3000000202", "1000000202", "demo-token-beta", "demo-secret-beta")
VERIFY_TOKENS = ("demo-verify-acme", "demo-verify-beta")
UNKNOWN = "3000000909"
PHONE = "60123450001"


@pytest.fixture
def channels():
    """ACME's and BETA's channels, as the database would have them; no other number has one.

    The dictionary is the database: a test changes a channel by replacing it there.
    """
    known = {ACME.phone_number_id: ACME, BETA.phone_number_id: BETA}
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))), \
            patch.object(resolve, "read_verify_tokens", Mock(return_value=VERIFY_TOKENS)):
        yield known


@pytest.fixture
def handled():
    """What the webhook hands on, with nothing behind it."""
    with patch.object(whatsapp_webhook, "_handle_incoming_message") as message, \
            patch.object(whatsapp_webhook, "_forward_status") as status:
        yield SimpleNamespace(message=message, status=status)


def _message(seq: int = 1, text: str = "do you have earbuds") -> dict:
    return {"id": f"wamid.in.{seq}", "from": PHONE, "timestamp": "1760000000", "type": "text", "text": {"body": text}}


def _status(seq: int = 1) -> dict:
    return {"id": f"wamid.out.{seq}", "status": "read", "timestamp": "1760000100", "recipient_id": PHONE}


def _change(phone_number_id, **value) -> dict:
    metadata = {"display_phone_number": "60123456789", "phone_number_id": phone_number_id}
    return {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": metadata, **value}}


def _body(*changes: dict) -> bytes:
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "2000000001", "changes": list(changes)}]}
    return json.dumps(payload).encode()


def _post(body: bytes, secret: str | None = None) -> httpx.Response:
    """POST `body` to the webhook, signed with `secret` the way Meta signs; unsigned for None."""
    headers = {"Content-Type": "application/json"}
    if secret is not None:
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers["X-Hub-Signature-256"] = f"sha256={digest}"
    return client.post("/webhook/whatsapp", content=body, headers=headers)


# --- the signature, by the App of the channel


def test_each_apps_signature_passes_only_on_its_own_channels(channels, handled):
    for channel, other in ((ACME, BETA), (BETA, ACME)):
        body = _body(_change(channel.phone_number_id, messages=[_message()]))

        assert _post(body, other.app_secret).status_code == 401
        assert _post(body, channel.app_secret).status_code == 200

    assert [call.args[2] for call in handled.message.call_args_list] == [ACME, BETA]


def test_a_call_for_the_channels_of_two_apps_is_refused(channels, handled):
    body = _body(
        _change(ACME.phone_number_id, messages=[_message(1)]),
        _change(BETA.phone_number_id, messages=[_message(2)]),
    )

    assert _post(body, ACME.app_secret).status_code == 401
    assert _post(body, BETA.app_secret).status_code == 401
    handled.message.assert_not_called()
    handled.status.assert_not_called()


def test_an_empty_app_secret_refuses_even_a_signature_made_with_it(channels, handled):
    channels[ACME.phone_number_id] = dataclasses.replace(ACME, app_secret="")
    body = _body(_change(ACME.phone_number_id, messages=[_message()]))

    assert _post(body, "").status_code == 401
    assert _post(body).status_code == 401
    handled.message.assert_not_called()


def test_a_bad_signature_queues_writes_and_emits_nothing(channels):
    body = _body(_change(ACME.phone_number_id, messages=[_message()], statuses=[_status()]))
    events.clear()

    with patch.object(fastapi.BackgroundTasks, "add_task") as queued, \
            patch.object(starlette.background.BackgroundTasks, "add_task") as queued_too, \
            patch.object(whatsapp_webhook, "_handle_incoming_message") as message, \
            patch.object(whatsapp_webhook, "_forward_status") as status, \
            patch.object(crm_events, "enqueue") as enqueued, \
            patch.object(session_store, "is_duplicate_message") as seen, \
            patch.object(session_store, "check_and_increment_daily_count") as counted:
        assert _post(body, BETA.app_secret).status_code == 401
        assert _post(body).status_code == 401

    for untouched in (queued, queued_too, message, status, enqueued, seen, counted):
        untouched.assert_not_called()
    assert list(events.since(0)) == []
    events.clear()


# --- numbers with no channel


def test_a_number_with_no_channel_is_a_200_and_nothing_is_done(channels, handled, caplog):
    caplog.set_level(logging.WARNING, logger=whatsapp_webhook.logger.name)
    body = _body(_change(UNKNOWN, messages=[_message(text="a secret only the body has")], statuses=[_status()]))

    assert _post(body).status_code == 200
    assert _post(body, ACME.app_secret).status_code == 200

    handled.message.assert_not_called()
    handled.status.assert_not_called()
    assert UNKNOWN in caplog.text
    assert "a secret only the body has" not in caplog.text


@pytest.mark.parametrize(
    "override",
    [{"status": "disabled"}, {"tenant_status": "suspended"}, {"tenant_status": "closed"}],
    ids=["disabled channel", "suspended tenant", "closed tenant"],
)
def test_a_channel_that_is_not_active_or_whose_tenant_is_not_is_no_channel(channels, handled, override):
    channels[ACME.phone_number_id] = dataclasses.replace(ACME, **override)
    body = _body(_change(ACME.phone_number_id, messages=[_message()], statuses=[_status()]))

    assert _post(body, ACME.app_secret).status_code == 200

    handled.message.assert_not_called()
    handled.status.assert_not_called()


@pytest.mark.parametrize(
    "value",
    [
        {"messages": [_message()]},
        {"metadata": {}, "messages": [_message()]},
        {"metadata": None, "messages": [_message()]},
        {"metadata": "3000000101", "messages": [_message()]},
        {"metadata": {"phone_number_id": ""}, "messages": [_message()]},
        {"metadata": {"phone_number_id": 3000000101}, "messages": [_message()]},
    ],
    ids=["no metadata", "empty metadata", "null metadata", "metadata not an object", "empty number", "number not a string"],
)
def test_a_change_without_a_number_is_one_no_channel_has(channels, handled, value):
    body = json.dumps({"entry": [{"changes": [{"value": value}]}]}).encode()

    assert _post(body, ACME.app_secret).status_code == 200
    handled.message.assert_not_called()


def test_only_the_changes_on_a_known_channel_are_handled(channels, handled):
    body = _body(
        _change(ACME.phone_number_id, messages=[_message(1)], statuses=[_status(1)]),
        _change(UNKNOWN, messages=[_message(2)], statuses=[_status(2)]),
    )

    assert _post(body, ACME.app_secret).status_code == 200

    assert [(call.args[0]["id"], call.args[2]) for call in handled.message.call_args_list] == [("wamid.in.1", ACME)]
    assert [(call.args[0]["id"], call.args[1]) for call in handled.status.call_args_list] == [("wamid.out.1", ACME)]


def test_more_than_ten_numbers_are_refused_before_any_is_looked_up(channels, handled):
    many = _body(*[_change(f"30000005{n:02d}") for n in range(11)])
    ten = _body(*[_change(f"30000005{n:02d}") for n in range(10)])

    assert _post(many).status_code == 401
    resolve.read_channel.assert_not_called()
    assert _post(ten).status_code == 200
    assert resolve.read_channel.call_count == 10


# --- bodies that are not Meta's


def test_a_body_that_is_not_json_is_a_400(channels, handled):
    assert _post(b"not json at all", ACME.app_secret).status_code == 400
    resolve.read_channel.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [[], "entry", 7, {"entry": "x"}, {"entry": [1]}, {"entry": [{"changes": {}}]}, {"entry": [{"changes": [1]}]}],
    ids=["array", "string", "number", "entry not a list", "entry not objects", "changes not a list", "change not an object"],
)
def test_json_of_the_wrong_shape_has_no_known_channel(channels, handled, payload):
    body = json.dumps(payload).encode()

    assert _post(body, ACME.app_secret).status_code == 200
    resolve.read_channel.assert_not_called()
    handled.message.assert_not_called()
    handled.status.assert_not_called()


def test_channels_that_cannot_be_read_are_a_503(channels, handled):
    body = _body(_change(ACME.phone_number_id, messages=[_message()]))

    with patch.object(resolve, "read_channel", Mock(side_effect=resolve.ChannelUnavailable("cannot read"))):
        assert _post(body, ACME.app_secret).status_code == 503

    handled.message.assert_not_called()


# --- each message, and each receipt, on its own channel


def test_a_receipt_is_handed_to_the_crm_as_a_turn_on_its_channel(channels):
    """Which of them reach the CRM is CHAT-TASK-029's to decide, by the turn's channel."""
    seen = []
    with resolve.serving(None), \
            patch.object(crm_events, "enqueue", side_effect=lambda *args, **kwargs: seen.append(resolve.turn_channel())):
        assert _post(_body(_change(BETA.phone_number_id, statuses=[_status()])), BETA.app_secret).status_code == 200
        assert resolve.turn_channel() is None

    assert seen == [BETA]


def test_the_reply_goes_out_on_the_channel_the_message_came_in_on(channels):
    # Filed on BETA: a customer is the channel's own (CHAT-TASK-014).
    with resolve.serving(BETA):
        profile = user_store.get_or_create(PHONE)
        profile.bot_id = "retail"
        user_store.save(profile)
    accepted = httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})

    with patch.object(llm, "get_reply", return_value="We have three."), \
            patch.object(whatsapp.httpx, "post", return_value=accepted) as post:
        assert _post(_body(_change(BETA.phone_number_id, messages=[_message()])), BETA.app_secret).status_code == 200

    texts = [call.kwargs["json"] for call in post.call_args_list if call.kwargs["json"].get("type") == "text"]
    assert [(text["to"], text["text"]["body"]) for text in texts] == [(PHONE, "We have three.")]
    for call in post.call_args_list:
        assert call.args[0] == f"{whatsapp.GRAPH_API_BASE}/{BETA.phone_number_id}/messages"
        assert call.kwargs["headers"]["Authorization"] == f"Bearer {BETA.business_token}"
        assert ACME.business_token not in str(call)


# --- the turn's channel, for a send given none


def test_in_a_turn_a_send_given_no_channel_uses_its_number_and_token():
    accepted = httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
    with resolve.serving(ACME), patch.object(whatsapp.httpx, "post", return_value=accepted) as post:
        whatsapp.send_text_message(PHONE, "hi")
        whatsapp_media.send_message(whatsapp.build_text_message(PHONE, "hi"))

    for call in post.call_args_list:
        assert call.args[0] == f"{whatsapp.GRAPH_API_BASE}/{ACME.phone_number_id}/messages"
        assert call.kwargs["headers"]["Authorization"] == f"Bearer {ACME.business_token}"
    assert post.call_count == 2


def test_in_a_turn_media_given_no_channel_moves_on_its_number_and_token():
    meta = httpx.Response(
        200,
        json={"url": "https://lookaside.example/media-1", "mime_type": "image/jpeg", "file_size": 4},
        request=httpx.Request("GET", f"{whatsapp.GRAPH_API_BASE}/media-1"),
    )
    binary = httpx.Response(
        200, content=b"jpeg", request=httpx.Request("GET", "https://lookaside.example/media-1")
    )
    uploaded = httpx.Response(
        200, json={"id": "uploaded-1"}, request=httpx.Request("POST", f"{whatsapp.GRAPH_API_BASE}/x/media")
    )
    with resolve.serving(ACME), \
            patch.object(whatsapp_media.httpx, "get", side_effect=[meta, binary]) as get, \
            patch.object(whatsapp_media.httpx, "post", return_value=uploaded) as post:
        whatsapp_media.fetch_media("media-1")
        whatsapp_media.upload_media(b"%PDF-1.7", "application/pdf", "invoice.pdf")

    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{ACME.phone_number_id}/media"
    for call in [*get.call_args_list, post.call_args]:
        assert call.kwargs["headers"]["Authorization"] == f"Bearer {ACME.business_token}"


def test_a_channel_given_outranks_the_turns():
    accepted = httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
    with resolve.serving(ACME), patch.object(whatsapp.httpx, "post", return_value=accepted) as post:
        whatsapp.send_text_message(PHONE, "hi", channel=BETA)

    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{BETA.phone_number_id}/messages"
    assert ACME.business_token not in str(post.call_args)


def test_the_turn_channel_is_back_to_what_it_was_on_the_way_out():
    with resolve.serving(None):
        with resolve.serving(ACME):
            assert resolve.turn_channel() is ACME
        assert resolve.turn_channel() is None


# --- the subscription check


def _subscribe(token: str, mode: str = "subscribe") -> httpx.Response:
    return client.get(
        "/webhook/whatsapp", params={"hub.mode": mode, "hub.verify_token": token, "hub.challenge": "abc123"}
    )


def test_either_apps_verify_token_subscribes(channels):
    for token in VERIFY_TOKENS:
        response = _subscribe(token)
        assert response.status_code == 200
        assert response.text == "abc123"


@pytest.mark.parametrize("token", ["demo-verify-other", "", "demo-verify-acme-and-more", "demo-verify"])
def test_any_other_verify_token_is_a_403(channels, token):
    assert _subscribe(token).status_code == 403


def test_a_mode_other_than_subscribe_is_a_403(channels):
    assert _subscribe(VERIFY_TOKENS[0], mode="unsubscribe").status_code == 403


def test_an_empty_verify_token_matches_nothing():
    with patch.object(resolve, "read_verify_tokens", Mock(return_value=("",))):
        assert _subscribe("").status_code == 403


def test_verify_tokens_that_cannot_be_read_are_a_503():
    with patch.object(resolve, "read_verify_tokens", Mock(side_effect=resolve.ChannelUnavailable("cannot read"))):
        assert _subscribe(VERIFY_TOKENS[0]).status_code == 503


def test_the_webhook_no_longer_reads_the_settings_secret_or_verify_token():
    source = Path(whatsapp_webhook.__file__).read_text(encoding="utf-8")

    assert "whatsapp_app_secret" not in source
    assert "whatsapp_verify_token" not in source
