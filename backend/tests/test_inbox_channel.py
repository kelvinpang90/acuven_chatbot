"""The console's two sends, and what reaches the CRM from a channel linked to it (CHAT-TASK-029, CHAT-TASK-158).

The CRM's requests that sent on the one channel handing over to the CRM inbox
are gone (DESIGN_CRM_LINK section 9 step 5, L-T8), and with them the lookup of
that channel. What is left: the console's two sends, which left that channel
for the industry demo channel in CHAT-TASK-015 and are asserted here on that
one; and the push, which only a channel linked to the CRM gets, whatever its
handover (L-T9).

All unit tests, with the channels standing in for the database. Every
credential is a short example value.
"""
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.routers import console
from app.services import crm_events, handover, whatsapp
from app.services.user_store import user_store
from app.tenancy import resolve
from tests.test_seed_demo import PNID

client = TestClient(app)

PHONE = "60123450029"
CONSOLE_TOKEN = "console-token-for-tests"


def _channel(
    phone_number_id: str, token: str, handover_: str | None, crm_linked: bool = False
) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-2:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=int(phone_number_id[-2:]),
        tenant_slug=f"tenant-{phone_number_id[-2:]}",
        tenant_status="active",
        app_id=f"10000000{phone_number_id[-2:]}",
        business_token=token,
        app_secret=f"demo-secret-{phone_number_id[-2:]}",
        handover=handover_,
        crm_linked=crm_linked,
    )


# Not the demo number every unit test is otherwise served on.
LINKED = _channel("3000000077", "demo-token-linked", "workbench", crm_linked=True)
PHONE_APP = _channel("3000000088", "demo-token-phone-app", "phone_app")


def _accepted(url, **kwargs):
    return httpx.Response(200, json={"messages": [{"id": "wamid.SENT29"}]}, request=httpx.Request("POST", url))


def _meta():
    return patch.object(whatsapp.httpx, "post", side_effect=_accepted)


# --- the channel


def test_the_channel_built_without_a_handover_has_none():
    built = resolve.ResolvedChannel(
        id=1,
        phone_number_id=PNID,
        status="active",
        tenant_id=1,
        tenant_slug="acme",
        tenant_status="active",
        app_id="1000000001",
        business_token="demo-token",
        app_secret="demo-secret",
    )

    assert built.handover is None


# --- the console's two sends: from the industry demo channel (CHAT-TASK-015)


def _held():
    profile = user_store.get_or_create(PHONE)
    user_store.save(profile)
    handover.begin(user_store.get(PHONE), reason="taken over in the test")
    assert handover.active(user_store.get(PHONE))


# The industry demo channel, neither LINKED nor the demo number every unit test
# is otherwise served on.
DEMO = _channel("3000000066", "demo-token-demo", "phone_app")

NO_DEMO = {
    "none": lambda: Mock(
        side_effect=resolve.ChannelUnavailable("the tenant 'demo' has no active WhatsApp channel, or is not active")
    ),
    "more than one": lambda: Mock(
        side_effect=resolve.ChannelUnavailable(
            "the tenant 'demo' has more than one active WhatsApp channel ('3000000066', '3000000099'); none is chosen"
        )
    ),
    "cannot be read": lambda: Mock(
        side_effect=resolve.ChannelUnavailable(
            "cannot read the industry demo channel from the database (OperationalError)"
        )
    ),
}


@pytest.fixture
def console_token():
    with patch.object(console.settings, "console_token", CONSOLE_TOKEN):
        yield {"X-Console-Token": CONSOLE_TOKEN}


@pytest.fixture
def demo():
    """DEMO as this instance's industry demo channel."""
    with patch.object(resolve, "read_demo_channel", Mock(return_value=DEMO)):
        yield DEMO


@pytest.fixture
def summary_ready():
    """A conversation to close with PHONE, its summary already worked out; PHONE on file on DEMO."""
    with resolve.serving(DEMO):
        user_store.save(user_store.get_or_create(PHONE))
    with patch.object(console, "_conversation_to_close", return_value=(PHONE, "conv-29")), \
            patch.object(console.summary, "tally", return_value=SimpleNamespace(minutes=3, counted=2)), \
            patch.object(console.summary, "compose", return_value="Thanks for trying the demo."):
        yield


def _summary(headers):
    return client.post("/console/demo-summary", json={"key_id": PHONE}, headers=headers)


def _reply(headers, key_id=PHONE):
    return client.post("/console/reply", json={"key_id": key_id, "text": "A person here."}, headers=headers)


def test_the_demo_summary_goes_out_on_the_industry_demo_channel(console_token, summary_ready, demo):
    with resolve.serving(None), _meta() as post:
        response = _summary(console_token)

    assert response.status_code == 200
    post.assert_called_once()
    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{DEMO.phone_number_id}/messages"
    assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {DEMO.business_token}"


def test_a_console_reply_goes_out_on_the_industry_demo_channel(console_token, demo):
    with resolve.serving(DEMO):
        _held()
    with resolve.serving(None), _meta() as post:
        response = _reply(console_token)

    assert response.status_code == 200
    post.assert_called_once()
    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{DEMO.phone_number_id}/messages"
    assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {DEMO.business_token}"


@pytest.mark.parametrize("missing", list(NO_DEMO))
def test_without_the_industry_demo_channel_the_demo_summary_is_a_503_and_nothing_is_sent(
    console_token, summary_ready, missing
):
    with resolve.serving(None), patch.object(resolve, "read_demo_channel", NO_DEMO[missing]()), \
            _meta() as post:
        response = _summary(console_token)

    assert response.status_code == 503
    assert "No industry demo channel" in response.json()["detail"]
    post.assert_not_called()


@pytest.mark.parametrize("missing", list(NO_DEMO))
def test_without_the_industry_demo_channel_a_console_reply_is_a_503_and_nothing_is_sent(console_token, missing):
    with resolve.serving(DEMO):
        _held()
    with resolve.serving(None), patch.object(resolve, "read_demo_channel", NO_DEMO[missing]()), \
            _meta() as post:
        response = _reply(console_token)

    assert response.status_code == 503
    assert "No industry demo channel" in response.json()["detail"]
    post.assert_not_called()


def test_the_more_than_one_answer_names_the_numbers(console_token):
    with resolve.serving(None), patch.object(resolve, "read_demo_channel", NO_DEMO["more than one"]()), _meta():
        response = _reply(console_token)

    assert "3000000066" in response.json()["detail"]
    assert "3000000099" in response.json()["detail"]


def test_an_unusable_number_is_a_400_before_the_channel_is_looked_for(console_token):
    with resolve.serving(None), patch.object(resolve, "read_demo_channel") as read, _meta() as post:
        response = _reply(console_token, key_id="not a number")

    assert response.status_code == 400
    read.assert_not_called()
    post.assert_not_called()


# --- what reaches the CRM: only a linked channel's conversations


@pytest.fixture
def queue(monkeypatch):
    """The CRM event queue switched on; what it was given, in order."""
    pushed = []
    events_redis = MagicMock()
    events_redis.rpush.side_effect = lambda key, value: pushed.append(json.loads(value))
    crm_events.reset()
    monkeypatch.setattr(crm_events, "_client_factory", lambda url: events_redis)
    with patch.object(settings, "crm_events_enabled", True), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "crm_events_secret", "test-events-secret"):
        yield pushed
    crm_events.reset()


def _receipt(channel: resolve.ResolvedChannel) -> httpx.Response:
    """A signed delivery receipt for a message sent on `channel`, posted to the webhook."""
    status = {"id": "wamid.out.29", "status": "read", "timestamp": "1760000100", "recipient_id": PHONE}
    metadata = {"display_phone_number": "60123456789", "phone_number_id": channel.phone_number_id}
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{"id": "2000000001", "changes": [
            {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": metadata, "statuses": [status]}}
        ]}],
    }
    body = json.dumps(payload).encode()
    digest = hmac.new(channel.app_secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhook/whatsapp",
        content=body,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={digest}"},
    )


@pytest.fixture
def channels():
    known = {LINKED.phone_number_id: LINKED, PHONE_APP.phone_number_id: PHONE_APP}
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))):
        yield known


def test_a_conversation_on_a_channel_not_linked_is_not_pushed_to_the_crm(queue, channels):
    assert _receipt(PHONE_APP).status_code == 200

    assert queue == []


def test_a_conversation_on_a_linked_channel_is_pushed_to_the_crm(queue, channels):
    assert _receipt(LINKED).status_code == 200

    assert [event["type"] for event in queue] == ["delivery_status"]


def test_a_send_on_a_channel_not_linked_is_not_pushed_to_the_crm(queue):
    with resolve.serving(PHONE_APP), _meta():
        crm_events.outbound("ai_reply", whatsapp.build_text_message(PHONE, "hi"), whatsapp.send_text_message(PHONE, "hi"))
        crm_events.enqueue("handover_changed", crm_events.visitor(PHONE, None, None), handover={"active": True})

    assert queue == []
