"""The webhook answers only the customers its channel answers (CHAT-TASK-018).

DESIGN.md section 3, the allowlist: a channel's reply scope is nobody, listed or
everyone. A message from a customer the channel does not answer is left whole
to a colleague -- no reply, no read mark or typing indicator, no record, no
duplicate mark or daily count, nothing to the CRM -- and the call is still a
200. Delivery receipts go to the CRM whatever the scope.

Every call goes through the app, signed as Meta signs. The channels are of one
Meta App, so one call can carry several; every credential and number is a
short example value.
"""
import hashlib
import hmac
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import whatsapp_webhook
from app.services import crm_events, llm, whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve

client = TestClient(app)

APP_ID = "1000000301"
SECRET = "demo-secret-allow"
PHONE = "60123450001"
STRANGER = "60123450002"
BSUID = "MY.1000000001"


def _channel(phone_number_id: str, reply_scope: str, reply_numbers=()) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-3:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=301,
        tenant_slug="tenant-301",
        tenant_status="active",
        app_id=APP_ID,
        business_token=f"demo-token-{phone_number_id[-3:]}",
        app_secret=SECRET,
        reply_scope=reply_scope,
        reply_numbers=tuple(reply_numbers),
    )


NOBODY = _channel("3000000311", "nobody", [PHONE])
LISTED = _channel("3000000322", "listed", [PHONE])
EVERYONE = _channel("3000000333", "everyone")


@pytest.fixture
def channels():
    known = {channel.phone_number_id: channel for channel in (NOBODY, LISTED, EVERYONE)}
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))):
        yield known


@pytest.fixture
def seen():
    """Everything that would leave a trace: sends, the CRM, the duplicate mark and the daily count."""
    accepted = httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
    with patch.object(whatsapp.httpx, "post", return_value=accepted) as post, \
            patch.object(whatsapp, "send_typing_indicator", wraps=whatsapp.send_typing_indicator) as typing, \
            patch.object(crm_events, "enqueue") as enqueued, \
            patch.object(session_store, "is_duplicate_message", wraps=session_store.is_duplicate_message) as marked, \
            patch.object(
                session_store, "check_and_increment_daily_count", wraps=session_store.check_and_increment_daily_count
            ) as counted, \
            patch.object(llm, "get_reply", return_value="We have three.") as replied:
        yield SimpleNamespace(
            post=post, typing=typing, enqueued=enqueued, marked=marked, counted=counted, replied=replied
        )


def _addressed(post: Mock) -> list[str]:
    """Whom each message sent was for; a read mark or typing indicator is addressed by message id and left out."""
    payloads = [call.kwargs["json"] for call in post.call_args_list]
    return [payload.get("to") or payload.get("recipient") for payload in payloads if "status" not in payload]


def _message(seq: int, sender: str | None = PHONE, user_id: str | None = None) -> dict:
    message = {"id": f"wamid.in.{seq}", "timestamp": "1760000000", "type": "text", "text": {"body": "hi"}}
    if sender is not None:
        message["from"] = sender
    if user_id is not None:
        message["from_user_id"] = user_id
    return message


def _status(seq: int = 1) -> dict:
    return {"id": f"wamid.out.{seq}", "status": "delivered", "timestamp": "1760000100", "recipient_id": PHONE}


def _change(channel: resolve.ResolvedChannel, **value) -> dict:
    metadata = {"display_phone_number": "60100000000", "phone_number_id": channel.phone_number_id}
    return {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": metadata, **value}}


def _post(*changes: dict) -> httpx.Response:
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "2000000001", "changes": list(changes)}]}
    body = json.dumps(payload).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={digest}"}
    return client.post("/webhook/whatsapp", content=body, headers=headers)


def _on_file(channel: resolve.ResolvedChannel, key: str):
    with resolve.serving(channel):
        return user_store.get(key)


# --- nobody


def test_a_channel_that_answers_nobody_leaves_no_trace_and_is_a_200(channels, seen, caplog):
    caplog.set_level(logging.INFO, logger=whatsapp_webhook.logger.name)

    # On the channel's list, which counts only while it is listed (SCHEMA_PHASE0.md section 4.2, example 8).
    assert _post(_change(NOBODY, messages=[_message(1)], contacts=[{"wa_id": PHONE}])).status_code == 200

    seen.post.assert_not_called()
    seen.typing.assert_not_called()
    seen.enqueued.assert_not_called()
    seen.marked.assert_not_called()
    seen.counted.assert_not_called()
    seen.replied.assert_not_called()
    assert _on_file(NOBODY, PHONE) is None
    # Nothing held in memory either: REDIS_URL is unset under pytest.
    assert not session_store._daily_counts
    assert not session_store._seen_message_ids

    assert NOBODY.phone_number_id in caplog.text
    assert PHONE not in caplog.text
    assert "wamid.in.1" not in caplog.text


def test_a_channel_that_answers_nobody_still_forwards_its_receipts(channels, seen):
    assert _post(_change(NOBODY, messages=[_message(1)], statuses=[_status()])).status_code == 200

    assert [call.args[0] for call in seen.enqueued.call_args_list] == ["delivery_status"]
    assert seen.enqueued.call_args.kwargs["status"]["wa_message_id"] == "wamid.out.1"
    seen.post.assert_not_called()


# --- listed


def test_a_listed_channel_answers_the_list_and_nobody_else(channels, seen):
    response = _post(_change(LISTED, messages=[_message(1, PHONE), _message(2, STRANGER)]))

    assert response.status_code == 200
    assert _addressed(seen.post) == [PHONE]
    assert [call.args[0] for call in seen.typing.call_args_list] == ["wamid.in.1"]
    assert [call.args[0] for call in seen.marked.call_args_list] == ["wamid.in.1"]
    assert [call.args[0] for call in seen.counted.call_args_list] == [PHONE]
    customers = [call.args[1] for call in seen.enqueued.call_args_list if call.args[0] == "customer_message"]
    assert [customer for customer in customers if STRANGER in str(customer)] == []
    assert len(customers) == 1
    assert _on_file(LISTED, STRANGER) is None


def test_a_listed_number_is_answered_however_meta_spells_it(channels, seen):
    assert _post(_change(LISTED, messages=[_message(1, f"+{PHONE}")])).status_code == 200

    assert len(_addressed(seen.post)) == 1


# --- a customer who hid their number


def test_a_customer_known_only_by_their_bsuid_is_not_answered_on_a_listed_channel(channels, seen):
    contact = {"user_id": BSUID, "profile": {"name": "Ana"}}
    assert _post(_change(LISTED, messages=[_message(1, None, BSUID)], contacts=[contact])).status_code == 200

    seen.post.assert_not_called()
    seen.enqueued.assert_not_called()
    seen.counted.assert_not_called()
    assert _on_file(LISTED, BSUID) is None


def test_a_customer_known_only_by_their_bsuid_is_answered_on_a_channel_that_answers_everyone(channels, seen):
    contact = {"user_id": BSUID, "profile": {"name": "Ana"}}
    assert _post(_change(EVERYONE, messages=[_message(1, None, BSUID)], contacts=[contact])).status_code == 200

    assert _addressed(seen.post) == [BSUID]
    assert [call.args[0] for call in seen.counted.call_args_list] == [BSUID]


# --- one call, several channels


def test_each_channel_in_one_call_keeps_its_own_rule(channels, seen):
    response = _post(
        _change(NOBODY, messages=[_message(1, PHONE)]),
        _change(EVERYONE, messages=[_message(2, STRANGER)]),
        _change(LISTED, messages=[_message(3, STRANGER), _message(4, PHONE)]),
    )

    assert response.status_code == 200
    assert sorted(_addressed(seen.post)) == sorted([STRANGER, PHONE])
    assert [call.args[0] for call in seen.marked.call_args_list] == ["wamid.in.2", "wamid.in.4"]
    assert _on_file(NOBODY, PHONE) is None
    assert _on_file(LISTED, STRANGER) is None
