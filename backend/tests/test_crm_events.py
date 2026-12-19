"""The CRM event queue (task 40.1): switch, shape, signature, order, failures.

A stand-in Redis and httpx.MockTransport throughout -- nothing here reaches a
real Redis or a real CRM. The signature is recomputed in the test from the
contract's own words rather than by calling the module's signer, so a signer
that signs the wrong bytes cannot agree with itself.
"""
import hashlib
import hmac
import json
import threading
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.services import crm_events
from app.tenancy import resolve

SECRET = "test-secret-not-a-real-one"


class FakeRedis:
    """Just enough Redis for two lists, with a call log and a fail switch."""

    def __init__(self):
        self.lists: dict[str, list[str]] = {}
        self.calls: list[str] = []
        self.fail = False

    def _check(self, name):
        self.calls.append(name)
        if self.fail:
            raise ConnectionError("redis is down")

    def rpush(self, key, value):
        self._check("rpush")
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def lindex(self, key, index):
        self._check("lindex")
        items = self.lists.get(key, [])
        return items[index] if -len(items) <= index < len(items) else None

    def lpop(self, key):
        self._check("lpop")
        items = self.lists.get(key, [])
        return items.pop(0) if items else None

    def queue(self) -> list[str]:
        return self.lists.get(crm_events.QUEUE_KEY, [])

    def dead(self) -> list[str]:
        return self.lists.get(crm_events.DEAD_KEY, [])


class Clock:
    def __init__(self, at: float = 1_760_000_000.0):
        self.at = at

    def __call__(self) -> float:
        return self.at


@pytest.fixture(autouse=True)
def _fresh_module():
    crm_events.reset()
    yield
    crm_events.reset()


@pytest.fixture
def fake(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(crm_events, "_client_factory", lambda url: redis)
    return redis


@pytest.fixture
def clock(monkeypatch):
    now = Clock()
    monkeypatch.setattr(crm_events, "_now", now)
    return now


@pytest.fixture
def switched_on():
    with patch.object(settings, "crm_events_enabled", True), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "crm_events_secret", SECRET):
        yield


class Crm:
    """A CRM that answers from a script, and remembers every request it saw."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        if answer == 200:
            return httpx.Response(200, json={"result": "stored"})
        return httpx.Response(answer, text=f"status {answer}")

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))

    def event_ids(self) -> list[str]:
        return [json.loads(r.content)["event_id"] for r in self.requests]


def _someone():
    return crm_events.visitor("60123456789", "MY.abc123", "Aisha")


def _queued(fake) -> list[dict]:
    return [json.loads(raw) for raw in fake.queue()]


# --- the switch --------------------------------------------------------------


def test_switched_off_enqueue_never_touches_redis(fake):
    made = []
    with patch.object(crm_events, "_client_factory", lambda url: made.append(url) or fake):
        crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": "w1", "body": "hi"})
    assert made == []
    assert fake.calls == []


def test_switched_off_start_starts_no_thread(caplog):
    with caplog.at_level("INFO"):
        assert crm_events.start() is None
    assert not [t for t in threading.enumerate() if t.name == "crm-events"]
    assert "crm events off" in caplog.text


@pytest.mark.parametrize(
    "missing, value",
    [("crm_events_secret", ""), ("redis_url", "")],
)
def test_switched_on_without_what_it_needs_counts_as_off(switched_on, fake, caplog, missing, value):
    with patch.object(settings, missing, value):
        with caplog.at_level("ERROR"):
            assert crm_events.start() is None
        crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": "w1", "body": "hi"})
    assert missing.upper() in caplog.text
    assert [r.levelname for r in caplog.records if r.name == crm_events.__name__] == ["ERROR"]
    assert fake.calls == []
    assert not [t for t in threading.enumerate() if t.name == "crm-events"]


def test_switched_on_start_runs_the_consumer_on_a_daemon_thread(switched_on):
    ran = threading.Event()
    with patch.object(crm_events, "run_forever", ran.set):
        thread = crm_events.start()
        assert ran.wait(2)
    assert thread is not None and thread.daemon and thread.name == "crm-events"


def test_the_app_starts_the_queue_on_startup():
    from app.main import app

    with patch.object(crm_events, "start") as start:
        with TestClient(app):
            pass
    start.assert_called_once()


# --- the event ---------------------------------------------------------------


def test_an_event_has_the_contracts_common_shape(switched_on, fake, clock):
    crm_events.enqueue(
        "customer_message", _someone(), message={"wa_message_id": "wamid.1", "body": "Hello 你好"}
    )

    (event,) = _queued(fake)
    assert uuid.UUID(event["event_id"]).version == 4
    assert event["type"] == "customer_message"
    assert event["occurred_at"] == "2025-10-09T08:53:20Z"
    assert event["visitor"] == {"phone": "60123456789", "bsuid": "MY.abc123", "profile_name": "Aisha"}
    assert event["message"] == {"wa_message_id": "wamid.1", "body": "Hello 你好"}


def test_occurred_at_can_be_when_it_happened_rather_than_now(switched_on, fake, clock):
    crm_events.enqueue("customer_message", _someone(), occurred_at=1_700_000_000, message={})
    assert _queued(fake)[0]["occurred_at"] == "2023-11-14T22:13:20Z"


def test_a_visitor_with_only_a_bsuid_has_no_phone(switched_on, fake):
    crm_events.enqueue("customer_message", crm_events.visitor(None, "MY.abc123", None), message={})
    assert _queued(fake)[0]["visitor"] == {"phone": None, "bsuid": "MY.abc123", "profile_name": None}


def test_a_bsuid_given_as_the_number_is_filed_as_a_bsuid():
    assert crm_events.visitor("US.13491208655302741918", None, "") == {
        "phone": None,
        "bsuid": "US.13491208655302741918",
        "profile_name": None,
    }


def test_a_visitor_with_neither_is_not_queued(switched_on, fake, caplog):
    with caplog.at_level("ERROR"):
        crm_events.enqueue("customer_message", crm_events.visitor("", None, "Aisha"), message={})
    assert fake.queue() == []
    assert "neither a phone nor a bsuid" in caplog.text


def test_a_redis_that_fails_on_write_does_not_raise(switched_on, fake, caplog):
    fake.fail = True
    with caplog.at_level("ERROR"):
        crm_events.enqueue("customer_message", _someone(), message={})
    assert "could not queue" in caplog.text


def test_after_a_failed_write_redis_is_left_alone_for_a_while(switched_on, fake, clock, caplog):
    """A Redis that is down costs its timeout once, not once per event: one reply
    queues an event between each of its messages (task 40.2 cold review)."""
    fake.fail = True
    crm_events.enqueue("customer_message", _someone(), message={})
    assert fake.calls == ["rpush"]

    clock.at += crm_events.REDIS_RETRY_AFTER_SECONDS - 1
    with caplog.at_level("ERROR"):
        crm_events.enqueue("ai_reply", _someone(), message={})
    assert fake.calls == ["rpush"]
    assert "dropped a ai_reply event" in caplog.text

    fake.fail = False
    clock.at += 1
    crm_events.enqueue("ai_reply", _someone(), message={"body": "back"})
    assert fake.calls == ["rpush", "rpush"]
    assert [json.loads(raw)["message"] for raw in fake.queue()] == [{"body": "back"}]


def test_a_redis_that_cannot_even_be_created_does_not_raise(switched_on, monkeypatch):
    def explode(url):
        raise ValueError("bad url")

    monkeypatch.setattr(crm_events, "_client_factory", explode)
    crm_events.enqueue("customer_message", _someone(), message={})


# --- the signature -----------------------------------------------------------


def test_the_signature_is_over_the_send_time_and_the_exact_stored_bytes(switched_on, fake, clock):
    crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": "w1", "body": "Saya nak beli 手机"})
    stored = fake.queue()[0]
    # Queued, then the CRM is unreachable for a while: past the CRM's 300-second
    # window measured from the moment it was queued.
    clock.at += 400
    crm = Crm(200)

    assert crm_events.deliver_one(fake, crm.client()) == crm_events.DELIVERED

    (request,) = crm.requests
    assert request.content == stored.encode("utf-8")
    timestamp = request.headers["X-Acuven-Timestamp"]
    assert timestamp == str(int(clock.at))
    expected = hmac.new(SECRET.encode(), f"{timestamp}.".encode() + stored.encode("utf-8"), hashlib.sha256)
    assert request.headers["X-Acuven-Signature"] == "sha256=" + expected.hexdigest()
    assert request.headers["Content-Type"] == "application/json"
    assert str(request.url) == settings.crm_events_url


# --- order -------------------------------------------------------------------


def test_nothing_behind_the_head_is_sent_until_the_head_gets_through(switched_on, fake):
    for body in ("A", "B", "C"):
        crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": body, "body": body})
    a, b, c = (event["event_id"] for event in _queued(fake))
    crm = Crm(503, 503, 200, 200, 200)
    http = crm.client()

    assert crm_events.deliver_one(fake, http) == crm_events.RETRY
    assert crm_events.deliver_one(fake, http) == crm_events.RETRY
    assert crm.event_ids() == [a, a]
    while crm_events.deliver_one(fake, http) != crm_events.EMPTY:
        pass

    assert crm.event_ids() == [a, a, a, b, c]
    assert fake.queue() == []


# --- what the CRM says -------------------------------------------------------


def test_a_200_takes_the_event_off_the_queue(switched_on, fake):
    crm_events.enqueue("customer_message", _someone(), message={})
    assert crm_events.deliver_one(fake, Crm(200).client()) == crm_events.DELIVERED
    assert fake.queue() == []


def test_a_200_with_a_result_nobody_agreed_on_still_dequeues_but_warns(switched_on, fake, caplog):
    crm_events.enqueue("customer_message", _someone(), message={})
    odd = httpx.Response(200, json={"result": "filed-somewhere"})
    with caplog.at_level("WARNING"):
        assert crm_events.deliver_one(fake, Crm(odd).client()) == crm_events.DELIVERED
    assert fake.queue() == []
    assert "filed-somewhere" in caplog.text


def test_a_422_goes_to_the_dead_letters_and_the_next_event_carries_on(switched_on, fake, clock, caplog):
    crm_events.enqueue("customer_message", _someone(), message={"body": "bad"})
    crm_events.enqueue("customer_message", _someone(), message={"body": "good"})
    bad, good = fake.queue()
    crm = Crm(httpx.Response(422, text="x" * 1000), 200)
    http = crm.client()

    with caplog.at_level("ERROR"):
        assert crm_events.deliver_one(fake, http) == crm_events.DEAD
    assert crm_events.deliver_one(fake, http) == crm_events.DELIVERED

    assert fake.queue() == []
    assert [r.content.decode() for r in crm.requests] == [bad, good]
    (dead,) = [json.loads(raw) for raw in fake.dead()]
    assert dead["event"] == bad
    assert dead["status"] == 422
    assert dead["response"] == "x" * 500
    assert dead["failed_at"] == "2025-10-09T08:53:20Z"
    assert "malformed" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        401,
        503,
        500,
        404,
        httpx.ConnectError("connection refused"),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["401", "503", "500", "404", "connect-error", "timeout"],
)
def test_anything_else_leaves_the_event_at_the_head(switched_on, fake, answer):
    crm_events.enqueue("customer_message", _someone(), message={})
    before = list(fake.queue())

    assert crm_events.deliver_one(fake, Crm(answer).client()) == crm_events.RETRY

    assert fake.queue() == before
    assert fake.dead() == []


def test_a_401_says_to_check_the_secret(switched_on, fake, caplog):
    crm_events.enqueue("customer_message", _someone(), message={})
    with caplog.at_level("ERROR"):
        crm_events.deliver_one(fake, Crm(401).client())
    assert "CRM_EVENTS_SECRET" in caplog.text


def test_failures_alert_at_once_then_every_ten_minutes_then_say_when_they_stop(switched_on, fake, clock, caplog):
    crm_events.enqueue("customer_message", _someone(), message={})
    crm = Crm(503, 503, 503, 200)
    http = crm.client()

    def errors():
        return [r for r in caplog.records if r.name == crm_events.__name__ and r.levelname == "ERROR"]

    with caplog.at_level("INFO"):
        crm_events.deliver_one(fake, http)
        assert len(errors()) == 1
        clock.at += crm_events.ALERT_EVERY_SECONDS - 1
        crm_events.deliver_one(fake, http)
        assert len(errors()) == 1
        clock.at += 1
        crm_events.deliver_one(fake, http)
        assert len(errors()) == 2
        crm_events.deliver_one(fake, http)
    assert "delivering again after 3 failed attempts" in caplog.text


# --- backoff and the loop ----------------------------------------------------


def test_backoff_doubles_from_two_caps_at_three_hundred_and_resets():
    backoff = crm_events.Backoff()
    assert [backoff.failed() for _ in range(10)] == [2, 4, 8, 16, 32, 64, 128, 256, 300, 300]
    backoff.reset()
    assert backoff.failed() == 2


class Stop(BaseException):
    """Ends `run_forever` from inside its sleep. Not an Exception, so the loop's own catch-all lets it out."""


def _sleeper(limit):
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) >= limit:
            raise Stop

    return slept, sleep


def test_the_loop_backs_off_on_failure_resets_on_success_and_idles_when_empty(switched_on, fake):
    crm_events.enqueue("customer_message", _someone(), message={"body": "A"})
    crm_events.enqueue("customer_message", _someone(), message={"body": "B"})
    crm = Crm(503, 503, 200, 503, 200)
    slept, sleep = _sleeper(limit=4)

    with pytest.raises(Stop):
        crm_events.run_forever(fake, crm.client(), sleep)

    assert slept == [2, 4, 2, crm_events.IDLE_POLL_SECONDS]
    assert fake.queue() == []


def test_the_loop_survives_a_redis_that_breaks(switched_on, fake):
    fake.fail = True
    slept, sleep = _sleeper(limit=3)

    with pytest.raises(Stop):
        crm_events.run_forever(fake, Crm().client(), sleep)

    assert slept == [2, 4, 8]


# --- only the CRM inbox channel's conversations (CHAT-TASK-029) ----------------
#
# Example credentials only.


def _turn_channel(handover, crm_linked=False, channel_id=11):
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id="3000000011",
        status="active",
        tenant_id=1,
        tenant_slug="acme",
        tenant_status="active",
        app_id="1000000001",
        business_token="demo-token-acme",
        app_secret="demo-app-secret",
        handover=handover,
        crm_linked=crm_linked,
    )


def _accepted(to="60123456789"):
    payload = {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": "hi"}}
    return payload, httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})


@pytest.mark.parametrize("handover", ["phone_app", "workbench"])
def test_in_a_turn_on_a_channel_that_hands_over_elsewhere_nothing_is_queued(switched_on, fake, handover):
    payload, response = _accepted()
    with resolve.serving(_turn_channel(handover)), \
            patch.object(crm_events.user_store, "get") as read:
        crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": "w1", "body": "hi"})
        crm_events.outbound("ai_reply", payload, response)

    assert fake.calls == []
    # Not even the visitor's record is read for it.
    read.assert_not_called()


def test_in_a_turn_on_the_crm_inbox_channel_events_are_queued(switched_on, fake):
    payload, response = _accepted()
    with resolve.serving(_turn_channel("crm_inbox")):
        crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": "w1", "body": "hi"})
        crm_events.outbound("ai_reply", payload, response)

    assert [event["type"] for event in _queued(fake)] == ["customer_message", "ai_reply"]


def test_in_a_turn_on_a_channel_that_does_not_say_events_are_queued(switched_on, fake):
    payload, response = _accepted()
    with resolve.serving(_turn_channel(None)):
        crm_events.enqueue("customer_message", _someone(), message={"wa_message_id": "w1", "body": "hi"})
        crm_events.outbound("ai_reply", payload, response)

    assert [event["type"] for event in _queued(fake)] == ["customer_message", "ai_reply"]


def test_with_no_turn_channel_an_event_is_queued(switched_on, fake):
    with resolve.serving(None):
        crm_events.enqueue("handover_changed", _someone(), handover={"active": False})

    assert [event["type"] for event in _queued(fake)] == ["handover_changed"]


# --- linked channels and the conversation's row (CHAT-TASK-098) ---------------
#
# conftest's stand-in store answers `mark_pushed` with `pushed_id`, None unless set.

LINKED = _turn_channel("workbench", crm_linked=True, channel_id=21)
PLAIN_WORKBENCH = _turn_channel("workbench", channel_id=22)
PHONE_APP = _turn_channel("phone_app", channel_id=23)
CRM_INBOX = _turn_channel("crm_inbox", channel_id=24)
PHONE = "60123456789"
BSUID = "MY.abc123"


def _push_once(channel):
    with resolve.serving(channel):
        crm_events.enqueue("customer_message", _someone(), key_id=PHONE, message={"wa_message_id": "w1", "body": "hi"})


def test_of_the_four_kinds_of_channel_the_linked_one_and_the_crm_inbox_are_pushed(switched_on, fake, conversations):
    conversations.pushed_id = 501
    for channel in (LINKED, PLAIN_WORKBENCH, PHONE_APP, CRM_INBOX):
        _push_once(channel)

    assert [event["conversation_ref"] for event in _queued(fake)] == ["501", "501"]
    # The two not pushed asked the store nothing.
    assert [channel_id for channel_id, _, _ in conversations.pushed] == [LINKED.id, CRM_INBOX.id]


def test_a_linked_channel_is_pushed_whatever_it_hands_over_to(switched_on, fake):
    """The moment of switching: either half of the one command says "push"."""
    for handover in ("crm_inbox", "phone_app", None):
        _push_once(_turn_channel(handover, crm_linked=True))

    assert len(_queued(fake)) == 3


def test_with_no_turn_channel_the_event_names_no_conversation_and_reads_nothing(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(None):
        crm_events.enqueue("customer_message", _someone(), key_id=PHONE, message={})

    (event,) = _queued(fake)
    assert "conversation_ref" not in event
    assert conversations.pushed == []


def test_the_conversation_ref_is_the_rows_id_as_a_string_at_the_top_of_the_event(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(CRM_INBOX):
        crm_events.enqueue("handover_changed", _someone(), key_id=PHONE, handover={"active": True, "expires_at": None})

    (event,) = _queued(fake)
    assert event["conversation_ref"] == "501"
    assert event["handover"] == {"active": True, "expires_at": None}
    assert set(event) == {"event_id", "type", "occurred_at", "visitor", "handover", "conversation_ref"}


def test_a_store_that_has_no_conversation_leaves_the_key_out(switched_on, fake):
    with resolve.serving(CRM_INBOX):
        crm_events.enqueue("customer_message", _someone(), key_id=PHONE, message={})

    assert "conversation_ref" not in _queued(fake)[0]


def test_a_delivery_status_names_no_conversation_and_reads_nothing(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(CRM_INBOX):
        crm_events.enqueue("delivery_status", crm_events.visitor(PHONE, None, None), status={"wa_message_id": "w1"})

    (event,) = _queued(fake)
    assert "conversation_ref" not in event
    assert conversations.pushed == []


def test_the_key_id_given_is_the_row_and_nothing_else_is_looked_for(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(CRM_INBOX), patch.object(crm_events.user_store, "get") as read:
        crm_events.enqueue("customer_message", _someone(), key_id=PHONE, message={})

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE], None)]
    read.assert_not_called()


def test_without_a_key_id_the_row_is_looked_for_by_number_then_bsuid(switched_on, fake, conversations):
    with resolve.serving(CRM_INBOX):
        crm_events.enqueue("agent_reply", crm_events.visitor("+60 12-345 6789", BSUID, None), message={})

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE, BSUID], None)]


def test_without_a_row_one_is_made_under_the_record_filed_by_the_bsuid(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(CRM_INBOX):
        on_file = crm_events.user_store.get_or_create(BSUID)
        crm_events.user_store.save(on_file)
        crm_events.enqueue("agent_reply", _someone(), message={})

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE, BSUID], BSUID)]


def test_without_a_row_or_a_record_one_is_made_under_the_number(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(CRM_INBOX):
        crm_events.enqueue("agent_reply", _someone(), message={})

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE, BSUID], PHONE)]


def test_records_that_cannot_be_read_make_the_row_under_the_number(switched_on, fake, conversations):
    conversations.pushed_id = 501
    with resolve.serving(CRM_INBOX), patch.object(crm_events.user_store, "get", side_effect=RuntimeError("down")):
        crm_events.enqueue("agent_reply", _someone(), message={})

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE, BSUID], PHONE)]
    assert _queued(fake)[0]["conversation_ref"] == "501"


def test_a_number_that_files_under_nothing_leaves_the_bsuid(switched_on, fake, conversations):
    who = {"phone": "not a number", "bsuid": BSUID, "profile_name": None}
    with resolve.serving(CRM_INBOX):
        crm_events.enqueue("agent_reply", who, message={})

    assert conversations.pushed == [(CRM_INBOX.id, [BSUID], None)]


def test_a_visitor_who_files_under_nothing_is_queued_without_a_conversation(switched_on, fake, conversations, caplog):
    who = {"phone": "not a number", "bsuid": "--", "profile_name": None}
    with resolve.serving(CRM_INBOX), caplog.at_level("WARNING", logger=crm_events.__name__):
        crm_events.enqueue("agent_reply", who, message={"wa_message_id": "w1", "body": "hi"})

    (event,) = _queued(fake)
    assert "conversation_ref" not in event
    assert conversations.pushed == []
    assert [record.levelname for record in caplog.records if record.name == crm_events.__name__] == ["WARNING"]
    assert "not a number" not in caplog.text


def test_a_database_that_fails_is_one_error_line_and_the_event_goes_without_it(switched_on, fake, conversations, caplog):
    conversations.fail_writes = True
    with resolve.serving(CRM_INBOX), caplog.at_level("ERROR", logger=crm_events.__name__):
        crm_events.enqueue("customer_message", _someone(), key_id=PHONE, message={"wa_message_id": "w1", "body": "hi"})

    (event,) = _queued(fake)
    assert "conversation_ref" not in event
    assert event["message"] == {"wa_message_id": "w1", "body": "hi"}
    [line] = [record for record in caplog.records if record.name == crm_events.__name__]
    assert line.levelname == "ERROR"
    assert "ConversationUnavailable" in line.getMessage()
    for identifier in (PHONE, BSUID, "MySQL"):
        assert identifier not in caplog.text


def test_an_event_redis_is_about_to_drop_reads_and_writes_no_row(switched_on, fake, clock, conversations):
    fake.fail = True
    _push_once(CRM_INBOX)
    assert len(conversations.pushed) == 1

    clock.at += 1
    _push_once(CRM_INBOX)

    assert len(conversations.pushed) == 1
    assert fake.calls == ["rpush"]


def test_switched_off_no_row_is_read_or_written(conversations):
    _push_once(LINKED)
    _push_once(CRM_INBOX)

    assert conversations.pushed == []


def test_a_reply_sent_by_the_record_names_the_records_row(switched_on, fake, conversations):
    payload, response = _accepted()
    with resolve.serving(CRM_INBOX):
        crm_events.user_store.save(crm_events.user_store.get_or_create(PHONE))
        crm_events.outbound("ai_reply", payload, response)

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE], None)]


def test_a_reply_to_nobody_on_file_finds_the_row_by_the_number(switched_on, fake, conversations):
    payload, response = _accepted()
    with resolve.serving(CRM_INBOX):
        crm_events.outbound("ai_reply", payload, response)

    assert conversations.pushed == [(CRM_INBOX.id, [PHONE], None)]


# --- the owner in the CRM's answer (CHAT-TASK-100) -----------------------------

OWNER = "crm-user-0042"
OWNER_SET_AT = "2026-12-10T16:00:00.123+08:00"


def _answered(answer) -> httpx.Response:
    if isinstance(answer, (dict, list)):
        return httpx.Response(200, json=answer)
    return httpx.Response(200, text=answer)


def _deliver_answered(fake, answer) -> str:
    crm_events.enqueue("customer_message", _someone(), message={})
    return crm_events.deliver_one(fake, Crm(_answered(answer)).client())


def test_an_answer_with_the_owner_writes_it_on_the_events_visitor(switched_on, fake, conversations, clock):
    answer = {"result": "stored", "owner_ref": OWNER, "owner_set_at": OWNER_SET_AT}

    assert _deliver_answered(fake, answer) == crm_events.DELIVERED

    assert fake.queue() == []
    (written,) = conversations.owners
    assert written == (["60123456789", "MY.abc123"], OWNER, datetime(2026, 12, 10, 8, 0, 0, 123000, timezone.utc))


def test_an_answer_with_no_owner_writes_none(switched_on, fake, conversations):
    _deliver_answered(fake, {"result": "duplicate", "owner_ref": None, "owner_set_at": OWNER_SET_AT})

    assert [(ref, at) for _, ref, at in conversations.owners] == [
        (None, datetime(2026, 12, 10, 8, 0, 0, 123000, timezone.utc))
    ]


def test_the_visitor_is_the_events_own_with_only_a_bsuid(switched_on, fake, conversations):
    crm_events.enqueue("customer_message", crm_events.visitor(None, "MY.abc123", None), message={})
    answer = {"result": "stored", "owner_ref": OWNER, "owner_set_at": OWNER_SET_AT}
    crm_events.deliver_one(fake, Crm(_answered(answer)).client())

    assert [identifiers for identifiers, _, _ in conversations.owners] == [[None, "MY.abc123"]]


@pytest.mark.parametrize(
    "answer",
    [
        {"result": "stored"},
        {"result": "stored", "owner_ref": OWNER},
        {"result": "stored", "owner_set_at": OWNER_SET_AT},
        {"result": "stored", "owner_ref": OWNER, "owner_set_at": None},
        {"result": "stored", "owner_ref": None, "owner_set_at": None},
    ],
    ids=["neither", "no-moment", "no-owner-key", "null-moment", "both-null"],
)
def test_an_answer_without_both_keys_or_with_a_null_moment_changes_nothing_and_says_nothing(
    switched_on, fake, conversations, caplog, answer
):
    with caplog.at_level("WARNING"):
        assert _deliver_answered(fake, answer) == crm_events.DELIVERED

    assert fake.queue() == []
    assert conversations.owners == []
    assert [r for r in caplog.records if r.name == crm_events.__name__] == []


@pytest.mark.parametrize(
    "owner_ref, owner_set_at",
    [
        ("crm user 42", OWNER_SET_AT),
        ("x" * 65, OWNER_SET_AT),
        ("", OWNER_SET_AT),
        ("销售-42", OWNER_SET_AT),
        (42, OWNER_SET_AT),
        (OWNER, "2026-12-10T08:00:00.123"),
        (OWNER, "yesterday"),
        (OWNER, 1765353600),
    ],
    ids=["space", "too-long", "empty", "not-ascii", "a-number", "no-timezone", "not-iso", "a-number-moment"],
)
def test_an_owner_that_is_not_valid_is_a_warning_and_changes_nothing(
    switched_on, fake, conversations, caplog, owner_ref, owner_set_at
):
    answer = {"result": "stored", "owner_ref": owner_ref, "owner_set_at": owner_set_at}
    with caplog.at_level("WARNING"):
        assert _deliver_answered(fake, answer) == crm_events.DELIVERED

    assert fake.queue() == []
    assert conversations.owners == []
    (warning,) = [r for r in caplog.records if r.name == crm_events.__name__]
    assert warning.levelname == "WARNING"
    assert "not valid" in warning.getMessage()
    for said in (str(owner_ref), str(owner_set_at), "60123456789", "MY.abc123"):
        # Too short a value could be any part of a log line.
        if len(said) > 4:
            assert said not in caplog.text


@pytest.mark.parametrize("answer", ["not json at all", ["stored"]], ids=["not-json", "a-list"])
def test_an_answer_that_is_not_an_object_is_delivered_and_warned_of_as_before(
    switched_on, fake, conversations, caplog, answer
):
    with caplog.at_level("WARNING"):
        assert _deliver_answered(fake, answer) == crm_events.DELIVERED

    assert fake.queue() == []
    assert conversations.owners == []
    assert "took an event but answered" in caplog.text


def test_an_unknown_result_with_an_owner_is_quoted_without_the_owner(switched_on, fake, conversations, caplog):
    answer = {"result": "filed-somewhere", "owner_ref": OWNER, "owner_set_at": OWNER_SET_AT}
    with caplog.at_level("WARNING"):
        _deliver_answered(fake, answer)

    assert "filed-somewhere" in caplog.text
    assert OWNER not in caplog.text
    assert len(conversations.owners) == 1


def test_a_write_that_fails_still_delivers_the_event_once_and_the_next_goes_on(switched_on, fake, conversations, caplog):
    crm_events.enqueue("customer_message", _someone(), message={"body": "first"})
    crm_events.enqueue("customer_message", _someone(), message={"body": "second"})
    conversations.fail_writes = True
    first, second = (event["event_id"] for event in _queued(fake))
    answer = {"result": "stored", "owner_ref": OWNER, "owner_set_at": OWNER_SET_AT}
    crm = Crm(_answered(answer), _answered(answer))
    http = crm.client()

    with caplog.at_level("WARNING"):
        assert crm_events.deliver_one(fake, http) == crm_events.DELIVERED
        assert crm_events.deliver_one(fake, http) == crm_events.DELIVERED
        assert crm_events.deliver_one(fake, http) == crm_events.EMPTY

    assert crm.event_ids() == [first, second]
    assert fake.queue() == [] and fake.dead() == []
    errors = [r for r in caplog.records if r.name == crm_events.__name__]
    assert [r.levelname for r in errors] == ["ERROR", "ERROR"]
    assert "ConversationUnavailable" in errors[0].getMessage()
    for said in (OWNER, "60123456789", "MY.abc123"):
        assert said not in caplog.text


def test_a_write_that_fails_is_not_retried_by_the_loop(switched_on, fake, conversations):
    crm_events.enqueue("customer_message", _someone(), message={})
    conversations.fail_writes = True
    answer = {"result": "stored", "owner_ref": OWNER, "owner_set_at": OWNER_SET_AT}
    crm = Crm(_answered(answer))
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise Stop()

    with pytest.raises(Stop):
        crm_events.run_forever(fake, crm.client(), sleep=sleep)

    assert len(crm.requests) == 1
    assert sleeps == [crm_events.IDLE_POLL_SECONDS, crm_events.IDLE_POLL_SECONDS]
