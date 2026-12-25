"""The CRM inbox channel (CHAT-TASK-029): what the CRM sends on, and what reaches the CRM.

The CRM's requests name no channel, so its replies and hand-backs use the one
channel of this instance whose effective handover -- its own, else its
tenant's default -- is crm_inbox. None, or more than one, is a 503 with
nothing sent. Events reach the CRM only from such a channel's conversations.
The console's two sends left it for the industry demo channel in
CHAT-TASK-015, and are asserted here on that one.

The cache and the senders are unit tests, with the channel standing in for the
database; the query itself runs against the migrated database, marked
integration, on the channel the demo seed writes. Every credential is a short
example value.
"""
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import CrmTemplate, CrmTemplateParam, settings
from app.main import app
from app.routers import console
from app.services import crm_events, crm_send, handover, whatsapp
from app.services.user_store import user_store
from app.tenancy import resolve, seed_demo
from tests import test_tenancy_resolve
from tests.test_seed_demo import PNID, TOKEN
from tests.test_tenancy_resolve import _execute

# The demo seed's database, as the resolve tests build it. Bound by assignment,
# not imported, so the tests that take it as an argument do not shadow an import.
seeded = test_tenancy_resolve.seeded

client = TestClient(app)

PHONE = "60123450029"
OTHER_PNID = "3000000099"
REQUEST_ID = "6a1f0c2e-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
CONSOLE_TOKEN = "console-token-for-tests"


def _channel(phone_number_id: str, token: str, handover_: str | None) -> resolve.ResolvedChannel:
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
    )


# Not the demo number every unit test is otherwise served on.
INBOX = _channel("3000000077", "demo-token-inbox", "crm_inbox")
PHONE_APP = _channel("3000000088", "demo-token-phone-app", "phone_app")

NO_INBOX = {
    "none": lambda: Mock(return_value=None),
    "more than one": lambda: Mock(
        side_effect=resolve.ChannelUnavailable(
            "more than one active channel hands over to the CRM inbox ('3000000077', '3000000099')"
        )
    ),
    "cannot be read": lambda: Mock(
        side_effect=resolve.ChannelUnavailable("cannot read the CRM inbox channel from the database (OperationalError)")
    ),
}


def _accepted(url, **kwargs):
    return httpx.Response(200, json={"messages": [{"id": "wamid.SENT29"}]}, request=httpx.Request("POST", url))


def _meta():
    return patch.object(whatsapp.httpx, "post", side_effect=_accepted)


# --- the cache, without a database


@pytest.fixture
def clock():
    clock = SimpleNamespace(now=1000.0)
    with patch.object(resolve, "time", SimpleNamespace(monotonic=lambda: clock.now)):
        yield clock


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


def test_the_inbox_channel_is_read_again_after_five_seconds(clock):
    with patch.object(resolve, "read_inbox_channel", Mock(return_value=INBOX)) as read:
        assert resolve.inbox_channel() is INBOX
        clock.now += resolve.CACHE_SECONDS - 0.1
        assert resolve.inbox_channel() is INBOX
        assert read.call_count == 1
        clock.now += 0.1
        resolve.inbox_channel()
        assert read.call_count == 2


def test_no_inbox_channel_is_remembered_too(clock):
    with patch.object(resolve, "read_inbox_channel", Mock(return_value=None)) as read:
        assert resolve.inbox_channel() is None
        assert resolve.inbox_channel() is None
        assert read.call_count == 1


@pytest.mark.parametrize("failing", ["more than one", "cannot be read"])
def test_more_than_one_or_a_failed_read_is_raised_and_not_remembered(clock, failing):
    with patch.object(resolve, "read_inbox_channel", NO_INBOX[failing]()) as read:
        for _ in range(2):
            with pytest.raises(resolve.ChannelUnavailable):
                resolve.inbox_channel()
    assert read.call_count == 2

    with patch.object(resolve, "read_inbox_channel", Mock(return_value=INBOX)):
        assert resolve.inbox_channel() is INBOX


def test_clearing_the_cache_forgets_the_inbox_channel(clock):
    with patch.object(resolve, "read_inbox_channel", Mock(return_value=INBOX)) as read:
        resolve.inbox_channel()
        resolve.clear_cache()
        resolve.inbox_channel()

    assert read.call_count == 2


# --- the CRM's sends and hand-backs


class FakeRedis:
    """`get`, `set` with `nx`, `delete`: what crm_send's key needs."""

    def __init__(self):
        self.values: dict[str, str] = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def delete(self, key):
        return 1 if self.values.pop(key, None) is not None else 0


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    crm_send.reset()
    monkeypatch.setattr(crm_send, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield fake
    crm_send.reset()


@pytest.fixture
def inbox():
    """INBOX as this instance's one CRM inbox channel."""
    with patch.object(resolve, "read_inbox_channel", Mock(return_value=INBOX)):
        yield INBOX


def _send():
    return crm_send.send(
        request_id=REQUEST_ID, phone=PHONE, bsuid=None, text="Hello from the CRM", agent_id="user-7", agent_name="Mei"
    )


TEMPLATE = CrmTemplate(
    name="order_ready",
    language="en",
    category="UTILITY",
    params=[CrmTemplateParam(label="Order", max_len=20)],
    body="Your order {{1}} is ready.",
)


def _send_template():
    return crm_send.send_template(
        request_id=REQUEST_ID,
        phone=PHONE,
        bsuid=None,
        template=TEMPLATE,
        values=["ORD-1"],
        agent_id="user-7",
        agent_name="Mei",
    )


SENDS = {"text": _send, "template": _send_template}


@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
def test_a_crm_reply_goes_out_on_the_crm_inbox_channel(redis, inbox, send):
    with resolve.serving(None), _meta() as post:
        status, answer = send()
        assert resolve.turn_channel() is None

    assert (status, answer["result"]) == (200, "sent")
    post.assert_called_once()
    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{INBOX.phone_number_id}/messages"
    assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {INBOX.business_token}"


def test_a_crm_reply_over_the_http_door_goes_out_on_the_crm_inbox_channel(redis, inbox):
    secret = "test-send-secret"
    now = 1_760_000_000
    body = json.dumps({
        "request_id": REQUEST_ID,
        "visitor": {"phone": PHONE, "bsuid": None},
        "text": "Hello from the CRM",
        "agent": {"id": "user-7", "name": "Mei"},
    }).encode()
    signature = "sha256=" + hmac.new(secret.encode(), f"{now}.".encode() + body, hashlib.sha256).hexdigest()
    from app.routers import internal_crm

    with patch.object(settings, "crm_send_secret", secret), \
            patch.object(settings, "crm_send_secret_previous", ""), \
            patch.object(internal_crm, "_now", lambda: now), \
            _meta() as post:
        response = client.post("/internal/crm/send", content=body, headers={
            "Content-Type": "application/json", "X-Acuven-Timestamp": str(now), "X-Acuven-Signature": signature,
        })

    assert response.status_code == 200
    assert response.json()["result"] == "sent"
    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{INBOX.phone_number_id}/messages"
    assert post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {INBOX.business_token}"


@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
@pytest.mark.parametrize("missing", list(NO_INBOX))
def test_without_exactly_one_crm_inbox_channel_nothing_is_sent_and_the_key_is_freed(redis, send, missing, caplog):
    with patch.object(resolve, "read_inbox_channel", NO_INBOX[missing]()), _meta() as post:
        status, answer = send()

    assert (status, answer) == (503, {"result": "unavailable"})
    post.assert_not_called()
    assert redis.values == {}
    assert REQUEST_ID in caplog.text
    assert "CRM inbox" in caplog.text


def test_a_request_already_sent_is_answered_without_looking_for_the_channel(redis):
    redis.values[f"{crm_send.KEY_PREFIX}{REQUEST_ID}"] = json.dumps({"wa_message_id": "wamid.EARLIER"})
    with patch.object(resolve, "read_inbox_channel", NO_INBOX["none"]()) as read, _meta() as post:
        status, answer = _send()

    assert (status, answer["result"], answer["wa_message_id"]) == (200, "duplicate", "wamid.EARLIER")
    read.assert_not_called()
    post.assert_not_called()


def test_the_events_of_a_crm_reply_are_queued_in_a_turn_on_the_crm_inbox_channel(redis, inbox):
    seen = []
    with resolve.serving(PHONE_APP), _meta(), \
            patch.object(crm_events, "enqueue", side_effect=lambda *args, **kwargs: seen.append(resolve.turn_channel())):
        assert _send()[0] == 200

    assert seen and all(channel is INBOX for channel in seen)


def _held():
    profile = user_store.get_or_create(PHONE)
    user_store.save(profile)
    handover.begin(user_store.get(PHONE), reason="taken over in the test")
    assert handover.active(user_store.get(PHONE))


def test_a_hand_back_is_done_in_a_turn_on_the_crm_inbox_channel(inbox):
    # Held on the CRM inbox channel, where the hand-back looks (CHAT-TASK-014).
    with resolve.serving(INBOX):
        _held()
    seen = []
    with resolve.serving(None), \
            patch.object(crm_events, "enqueue", side_effect=lambda *args, **kwargs: seen.append(resolve.turn_channel())):
        status, answer = crm_send.hand_back(
            request_id=REQUEST_ID, phone=PHONE, bsuid=None, agent_id="user-7", agent_name="Mei"
        )

    assert (status, answer["result"]) == (200, "ended")
    with resolve.serving(INBOX):
        assert not handover.active(user_store.get(PHONE))
    assert seen and all(channel is INBOX for channel in seen)


@pytest.mark.parametrize("missing", list(NO_INBOX))
def test_without_exactly_one_crm_inbox_channel_nothing_is_handed_back(missing):
    _held()
    with patch.object(resolve, "read_inbox_channel", NO_INBOX[missing]()):
        status, answer = crm_send.hand_back(
            request_id=REQUEST_ID, phone=PHONE, bsuid=None, agent_id="user-7", agent_name="Mei"
        )

    assert (status, answer) == (503, {"result": "unavailable"})
    assert handover.active(user_store.get(PHONE))


# --- the console's two sends: from the industry demo channel (CHAT-TASK-015)


# The industry demo channel, neither the CRM inbox channel nor the demo number
# every unit test is otherwise served on.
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
    """DEMO as this instance's industry demo channel; INBOX as its CRM inbox channel, to be passed over."""
    with patch.object(resolve, "read_demo_channel", Mock(return_value=DEMO)), \
            patch.object(resolve, "read_inbox_channel", Mock(return_value=INBOX)):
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


# --- what reaches the CRM: only a CRM inbox channel's conversations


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
    known = {INBOX.phone_number_id: INBOX, PHONE_APP.phone_number_id: PHONE_APP}
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))):
        yield known


def test_a_conversation_on_a_channel_that_hands_over_elsewhere_is_not_pushed_to_the_crm(queue, channels):
    assert _receipt(PHONE_APP).status_code == 200

    assert queue == []


def test_a_conversation_on_the_crm_inbox_channel_is_pushed_to_the_crm(queue, channels):
    assert _receipt(INBOX).status_code == 200

    assert [event["type"] for event in queue] == ["delivery_status"]


def test_a_send_on_a_channel_that_hands_over_elsewhere_is_not_pushed_to_the_crm(queue):
    with resolve.serving(PHONE_APP), _meta():
        crm_events.outbound("ai_reply", whatsapp.build_text_message(PHONE, "hi"), whatsapp.send_text_message(PHONE, "hi"))
        crm_events.enqueue("handover_changed", crm_events.visitor(PHONE, None, None), handover={"active": True})

    assert queue == []


# --- the query, against the migrated database


def _copy_channel(url: str, phone_number_id: str) -> None:
    """A second channel like the seeded one, of the same tenant and Meta App, on `phone_number_id`."""
    columns = (
        "tenant_id, kind, meta_app_id, waba_id, business_token_enc, coexistence, reply_scope, "
        "reply_numbers, admin_numbers, daily_limit, handover, verification, bot_selection, bot_id, "
        "status, created_at, updated_at"
    )
    _execute(
        url,
        f"INSERT INTO channel (phone_number_id, display_number, {columns})"
        f" SELECT %s, %s, {columns} FROM channel WHERE phone_number_id = %s",
        (phone_number_id, "60100000099", PNID),
    )


def _inbox_by_default(url: str) -> None:
    """The seeded tenant's default handover written as crm_inbox, as one seeded before CHAT-TASK-152 has it."""
    _execute(url, "UPDATE tenant SET default_handover = 'crm_inbox' WHERE slug = %s", (seed_demo.SLUG,))


@pytest.mark.integration
def test_the_seeded_channel_is_the_one_crm_inbox_channel(seeded):
    _inbox_by_default(seeded)
    channel = resolve.inbox_channel()

    assert channel.phone_number_id == PNID
    assert channel.business_token == TOKEN
    assert channel.handover == "crm_inbox"
    assert resolve.find_channel(PNID).handover == "crm_inbox"


@pytest.mark.integration
def test_the_channels_own_handover_outranks_its_tenants(seeded):
    _inbox_by_default(seeded)
    _execute(seeded, "UPDATE channel SET handover = 'workbench' WHERE phone_number_id = %s", (PNID,))

    assert resolve.inbox_channel() is None
    assert resolve.find_channel(PNID).handover == "workbench"

    resolve.clear_cache()
    _execute(seeded, "UPDATE tenant SET default_handover = 'phone_app' WHERE slug = %s", (seed_demo.SLUG,))
    _execute(seeded, "UPDATE channel SET handover = 'crm_inbox' WHERE phone_number_id = %s", (PNID,))

    assert resolve.inbox_channel().phone_number_id == PNID


@pytest.mark.integration
def test_a_tenant_that_hands_over_elsewhere_has_no_crm_inbox_channel(seeded):
    _execute(seeded, "UPDATE channel SET handover = NULL WHERE phone_number_id = %s", (PNID,))
    _execute(seeded, "UPDATE tenant SET default_handover = 'phone_app' WHERE slug = %s", (seed_demo.SLUG,))

    assert resolve.inbox_channel() is None


@pytest.mark.integration
def test_two_crm_inbox_channels_are_refused_naming_both(seeded):
    _inbox_by_default(seeded)
    _copy_channel(seeded, OTHER_PNID)

    with pytest.raises(resolve.ChannelUnavailable) as refused:
        resolve.inbox_channel()

    assert PNID in str(refused.value)
    assert OTHER_PNID in str(refused.value)
    assert TOKEN not in str(refused.value)


@pytest.mark.integration
def test_a_disabled_channel_does_not_count(seeded):
    _inbox_by_default(seeded)
    _copy_channel(seeded, OTHER_PNID)
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (OTHER_PNID,))

    assert resolve.inbox_channel().phone_number_id == PNID

    resolve.clear_cache()
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (PNID,))

    assert resolve.inbox_channel() is None


@pytest.mark.integration
def test_a_suspended_tenants_channel_does_not_count(seeded):
    _inbox_by_default(seeded)
    _execute(seeded, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (seed_demo.SLUG,))

    assert resolve.inbox_channel() is None
