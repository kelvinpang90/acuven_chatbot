"""The CRM's "hand back to AI" (task 42.1): `POST /internal/crm/handback`.

The contract is `docs/chatbot-replies.md` section 5 in acuven_crm_demo. What it
is for: an agent in the CRM gives the conversation back, the visitor's next
message is answered by the bot, and the CRM is told at once -- with the same
moment the `handover_changed` event will carry -- that nobody holds it now.

Nothing is sent to the visitor: `whatsapp.send_raw` is wired to fail if it is
ever called. Every signature is computed here from the contract's text.
"""
import hashlib
import hmac
import itertools
import json
import time
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.bots import registry
from app.config import settings
from app.main import app
from app.routers import internal_crm
from app.routers.whatsapp_webhook import dispatch_message
from app.services import crm_events, handover, llm, whatsapp
from app.services.user_store import user_store
from app.tenancy import resolve

client = TestClient(app)

URL = "/internal/crm/handback"
SECRET = "test-send-secret"
NOW = 1_760_000_000
REQUEST_ID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
PHONE = "60123456789"
BSUID = "MY.4f9a2c7e"
TOKEN = "console-token-for-tests"


@pytest.fixture(autouse=True)
def configured():
    """Signed requests accepted, and any message to the visitor a failure."""
    with patch.object(settings, "crm_send_secret", SECRET), \
            patch.object(settings, "crm_send_secret_previous", ""), \
            patch.object(internal_crm, "_now", lambda: NOW), \
            patch.object(whatsapp, "send_raw", side_effect=AssertionError("a hand-back sends nothing")) as send:
        yield send


@pytest.fixture
def queue(monkeypatch):
    """The CRM event queue switched on and read back."""
    pushed = []
    fake = MagicMock()
    fake.rpush.side_effect = lambda key, value: pushed.append(json.loads(value))
    crm_events.reset()
    monkeypatch.setattr(crm_events, "_client_factory", lambda url: fake)
    with patch.object(settings, "crm_events_enabled", True), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "crm_events_secret", "test-events-secret"):
        yield pushed
    crm_events.reset()


def _request(**overrides) -> dict:
    request = {
        "request_id": REQUEST_ID,
        "visitor": {"phone": PHONE, "bsuid": None},
        "agent": {"id": "user-9", "name": "Manager Lim"},
    }
    request.update(overrides)
    return request


def _post(request: dict | None = None, *, secret: str = SECRET, body: bytes | None = None, signature=None):
    body = json.dumps(_request() if request is None else request).encode() if body is None else body
    if signature is None:
        signature = "sha256=" + hmac.new(secret.encode(), f"{NOW}.".encode() + body, hashlib.sha256).hexdigest()
    return client.post(URL, content=body, headers={
        "Content-Type": "application/json", "X-Acuven-Timestamp": str(NOW), "X-Acuven-Signature": signature,
    })


def _held(identifier: str = PHONE, *, idle_for: float = 0.0):
    """A visitor a person has, last touched `idle_for` seconds ago."""
    profile = user_store.get_or_create(identifier)
    profile.bot_id = "retail"
    user_store.save(profile)
    with patch("app.services.handover.time.time", return_value=time.time() - idle_for):
        handover.begin(user_store.get(identifier))
    return user_store.get(identifier)


def _changes(queue) -> list[dict]:
    return [event for event in queue if event["type"] == "handover_changed"]


def _state(conversations, identifier: str = PHONE) -> str | None:
    """Who has the visitor's conversation, as its row in conftest's stand-in says (CHAT-TASK-032)."""
    row = conversations.row(resolve.filing_channel().id, identifier)
    return None if row is None else row.state


# --- ended ----------------------------------------------------------------------


def test_handing_back_a_held_conversation_ends_it_and_says_when(queue, conversations):
    _held()
    queue.clear()

    response = _post()

    assert response.status_code == 200
    body = response.json()
    assert body["result"] == "ended"
    assert body["handover"]["active"] is False
    assert body["handover"]["expires_at"] is None
    row = conversations.row(resolve.filing_channel().id, PHONE)
    assert (row.state, row.since, row.last_human_at, row.expires_at) == ("ai", None, None, None)
    (changed,) = _changes(queue)
    assert changed["handover"] == {"active": False, "expires_at": None}
    assert changed["occurred_at"] == body["handover"]["occurred_at"]


def _every_other_clock_runs_on():
    """Every other reading of `time.time` a second later than the last, from
    an hour ahead: any code that reads its own clock instead of using the
    hand-back's moment lands on a different second. (`handover.time.time` is
    `time.time` itself, so this moves it for everyone.)"""
    ticks = itertools.count(time.time() + 3600)
    return patch("app.services.handover.time.time", side_effect=lambda: float(next(ticks)))


def test_the_response_and_the_event_carry_the_same_moment_even_across_a_second(queue):
    _held()
    queue.clear()
    with patch("app.services.crm_send._now", return_value=NOW + 0.999), \
            patch.object(crm_events, "_now", return_value=NOW + 1.0), \
            _every_other_clock_runs_on():
        response = _post()
    (changed,) = _changes(queue)
    assert response.json()["handover"]["occurred_at"] == changed["occurred_at"] == crm_events.utc(NOW)


def test_after_handing_back_the_bot_answers_the_visitor_again(queue):
    _held()
    _post()
    with patch.object(llm, "get_reply", return_value="Happy to help.") as get_reply:
        sent = dispatch_message({"id": "wamid.in.1", "from": PHONE, "type": "text", "text": {"body": "hello?"}})
    get_reply.assert_called_once()
    assert any(message.get("text", {}).get("body") == "Happy to help." for message in sent)


def test_a_takeover_that_had_lapsed_is_still_ended_and_reported(queue):
    """The contract ends whatever is not with the AI, lapsed or not, so the
    CRM's stored state is put right either way."""
    _held(idle_for=settings.handover_idle_seconds + 60)
    assert not handover.active(user_store.get(PHONE))
    queue.clear()

    response = _post()

    assert response.json()["result"] == "ended"
    assert len(_changes(queue)) == 1


def test_a_visitor_known_only_by_bsuid_is_handed_back_by_it(queue, conversations):
    _held(BSUID)
    queue.clear()
    response = _post(_request(visitor={"phone": None, "bsuid": BSUID}))
    assert response.json()["result"] == "ended"
    assert _state(conversations, BSUID) == "ai"


def test_both_keys_are_tried_when_the_number_has_no_takeover(queue, conversations):
    user_store.save(user_store.get_or_create(PHONE))
    _held(BSUID)
    queue.clear()
    response = _post(_request(visitor={"phone": PHONE, "bsuid": BSUID}))
    assert response.json()["result"] == "ended"
    assert _state(conversations, BSUID) == "ai"


def test_two_records_both_held_are_both_ended_at_one_moment(queue, conversations):
    _held(PHONE)
    _held(BSUID)
    queue.clear()
    with _every_other_clock_runs_on():
        response = _post(_request(visitor={"phone": PHONE, "bsuid": BSUID}))
    changes = _changes(queue)
    assert len(changes) == 2
    assert {change["occurred_at"] for change in changes} == {response.json()["handover"]["occurred_at"]}
    assert _state(conversations, PHONE) == "ai"
    assert _state(conversations, BSUID) == "ai"


# --- not active -----------------------------------------------------------------


def test_handing_back_twice_is_not_active_the_second_time(queue):
    _held()
    _post()
    queue.clear()
    response = _post()
    assert response.status_code == 200
    assert response.json() == {"result": "not_active", "handover": None}
    assert queue == []


def test_a_lapsed_takeover_the_background_loop_ended_is_not_active_and_not_reported(queue, conversations):
    """Accepted with CHAT-TASK-034: once the loop has put a lapsed takeover back
    with the bot, there is nothing left to hand back. Before, this was `ended`
    and a `handover_changed`; the CRM already showed nobody holding it, since
    it reads `expires_at` (contract section 5)."""
    _held(idle_for=settings.handover_idle_seconds + 60)
    queue.clear()
    assert handover.end_expired_round() == 1
    assert _state(conversations) == "ai"

    response = _post()

    assert response.status_code == 200
    assert response.json() == {"result": "not_active", "handover": None}
    assert queue == []


def test_a_visitor_nobody_has_is_not_active(queue):
    user_store.save(user_store.get_or_create(PHONE))
    response = _post()
    assert response.json() == {"result": "not_active", "handover": None}
    assert queue == []


def test_a_visitor_not_on_file_is_not_active_and_is_not_filed(queue):
    response = _post()
    assert response.json() == {"result": "not_active", "handover": None}
    assert user_store.get(PHONE) is None
    assert queue == []


# --- the door -------------------------------------------------------------------


@pytest.mark.parametrize(
    "request_body",
    [
        pytest.param(_request(visitor={"phone": None, "bsuid": None}), id="neither phone nor bsuid"),
        pytest.param(_request(visitor={}), id="visitor empty"),
        pytest.param(_request(visitor={"phone": "", "bsuid": ""}), id="both blank"),
        pytest.param(_request(visitor={"phone": "+60123456789", "bsuid": None}), id="phone malformed"),
        pytest.param(_request(visitor={"phone": None, "bsuid": "not a bsuid"}), id="bsuid malformed"),
        pytest.param(_request(request_id="not-a-uuid"), id="request_id not a uuid"),
        pytest.param(_request(agent={"id": "user-9"}), id="agent without name"),
        pytest.param(_request(agent={"id": " ", "name": "Lim"}), id="agent id blank"),
    ],
)
def test_an_invalid_hand_back_is_422_and_changes_nothing(queue, request_body):
    _held()
    queue.clear()
    assert _post(request_body).status_code == 422
    assert handover.active(user_store.get(PHONE))
    assert queue == []


def test_a_bad_signature_is_401_even_on_an_invalid_body():
    body = json.dumps(_request(visitor={"phone": None, "bsuid": None})).encode()
    assert _post(body=body, secret="wrong").status_code == 401


def test_a_signature_over_the_body_alone_is_401():
    body = json.dumps(_request()).encode()
    signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert _post(body=body, signature=signature).status_code == 401


def test_without_a_secret_it_is_503_and_nothing_is_handed_back(queue):
    _held()
    with patch.object(settings, "crm_send_secret", ""):
        assert _post().status_code == 503
    assert handover.active(user_store.get(PHONE))


# --- shared with the console, and switched off ---------------------------------


def test_the_console_no_longer_holds_it_after_a_crm_hand_back(queue):
    _held()
    _post()
    headers = {"X-Console-Token": TOKEN}
    with patch("app.routers.console.settings.console_token", TOKEN):
        held = client.get("/console/handover", headers=headers).json()["customers"]
        reply = client.post("/console/reply", json={"key_id": PHONE, "text": "still me"}, headers=headers)
    assert held == []
    assert reply.status_code == 409


def test_with_the_events_switched_off_it_still_hands_back(conversations):
    """No `queue` fixture: CRM_EVENTS_ENABLED stays false."""
    _held()
    response = _post()
    assert response.json()["result"] == "ended"
    assert _state(conversations) == "ai"


def test_nothing_is_sent_to_the_visitor(configured, queue):
    _held()
    _post()
    configured.assert_not_called()


# Keeps the import honest: the bot registry is what `dispatch_message` answers
# with, and a missing "retail" would make the bot-answers test pass vacuously.
assert registry.get_bot("retail") is not None


# --- a visitor store that cannot be read (cold review of 42.1, P2-1) -------------


class FlakyRedis:
    """A dict-backed Redis for `user_store` that can fail on reads or on writes."""

    def __init__(self):
        self.data = {}
        self.fail_reads = False
        self.fail_writes = False

    def get(self, key):
        if self.fail_reads:
            raise ConnectionError("redis is down")
        return self.data.get(key)

    def set(self, key, value, ex=None):
        if self.fail_writes:
            raise ConnectionError("redis is down")
        self.data[key] = value

    def delete(self, key):
        self.data.pop(key, None)


@pytest.fixture
def flaky():
    """`user_store` on a Redis of its own, the way production runs it."""
    fake = FlakyRedis()
    user_store.reset()
    with patch.object(user_store, "_url", "redis://stand-in:6379/16"), \
            patch.object(user_store, "_client_factory", lambda url: fake):
        yield fake
    user_store.reset()


def _back_up(flaky):
    flaky.fail_reads = flaky.fail_writes = False
    user_store._offline_until = 0.0


def test_a_visitor_store_that_cannot_be_read_is_503_not_nobody_held(flaky, queue):
    """`user_store.get` falls back to memory and answers None rather than
    raising; not_active would tell the CRM, falsely and for good, that nobody
    holds the visitor."""
    _held()
    queue.clear()
    flaky.fail_reads = True

    response = _post()

    assert response.status_code == 503
    assert response.json() == {"result": "unavailable"}
    assert queue == []
    _back_up(flaky)
    assert handover.active(user_store.get(PHONE)), "still held, and the CRM was not told otherwise"


def test_a_hand_back_whose_write_fails_is_503_and_can_be_retried(queue, conversations):
    _held()
    queue.clear()
    conversations.fail_writes = True

    response = _post()

    assert response.status_code == 503
    assert response.json() == {"result": "unavailable"}
    # Not "ended" by the back door either: the CRM stores whatever the queue
    # says, and a 503 beside an `active=false` event is two answers, the
    # second one false (round 2 of the cold review).
    assert _changes(queue) == []
    conversations.fail_writes = False
    assert handover.active(user_store.get(PHONE)), "the row is still held"
    retried = _post()
    assert retried.json()["result"] == "ended"
    assert _state(conversations) == "ai"


def test_a_conversation_that_cannot_be_read_is_503_not_nobody_held(queue, conversations):
    """The same as a visitor store that cannot be read: not knowing whether a
    person has them is not "not active"."""
    _held()
    queue.clear()
    conversations.fail_reads = True

    response = _post()

    assert response.status_code == 503
    assert response.json() == {"result": "unavailable"}
    assert queue == []
    conversations.fail_reads = False
    assert handover.active(user_store.get(PHONE))


def test_with_redis_up_a_visitor_not_on_file_is_still_not_active(flaky, queue):
    """Offline is the exception: a clean read that finds nobody is a real answer."""
    response = _post()
    assert response.json() == {"result": "not_active", "handover": None}


def test_a_takeover_that_was_not_written_is_not_reported_to_the_crm(queue, conversations):
    """The same rule for every change, not just a hand-back: a takeover the
    database did not take is not there to be read, so the CRM is not told it
    began."""
    profile = user_store.get_or_create(PHONE)
    user_store.save(profile)
    conversations.fail_writes = True

    assert handover.begin(user_store.get(PHONE)) is False

    assert _changes(queue) == []


def test_a_hand_back_that_reached_redis_is_told_even_if_the_store_trips_just_after(flaky, queue):
    """Round 3 (P3-1): the answer is about this write, not about a process-wide
    flag that another thread's failure can set a moment after it landed."""
    _held()
    queue.clear()
    real_set = flaky.set

    def set_then_someone_else_fails(key, value, ex=None):
        real_set(key, value, ex=ex)
        user_store._offline_until = time.time() + 30  # another request's failure

    flaky.set = set_then_someone_else_fails
    response = _post()

    assert response.json()["result"] == "ended"
    assert len(_changes(queue)) == 1


# --- moved to the workbench (CHAT-TASK-103, DESIGN_CRM_LINK section 7) --------------

MOVED = {"result": "rejected", "error_code": "moved_to_workbench"}


def _linked(answer=True):
    if isinstance(answer, Exception):
        return patch.object(resolve, "read_crm_linked", MagicMock(side_effect=answer))
    return patch.object(resolve, "read_crm_linked", MagicMock(return_value=answer))


@pytest.mark.parametrize("visitor", [{"phone": PHONE, "bsuid": None}, {"bsuid": BSUID}], ids=["number", "bsuid"])
def test_with_a_linked_channel_a_hand_back_is_422_and_ends_nothing(queue, conversations, caplog, visitor):
    _held(PHONE)
    _held(BSUID)
    queue.clear()
    caplog.clear()
    rows = dict(conversations.rows)

    with _linked(), patch.object(resolve, "read_inbox_channel") as inbox:
        response = _post(_request(visitor=visitor))

    assert response.status_code == 422
    assert response.json() == MOVED
    assert conversations.rows == rows
    assert handover.active(user_store.get(PHONE)) and handover.active(user_store.get(BSUID))
    assert queue == []
    inbox.assert_not_called()
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert REQUEST_ID in logged
    assert PHONE not in logged and BSUID not in logged


def test_with_a_linked_channel_a_visitor_nobody_holds_is_422_too(queue):
    with _linked():
        response = _post()
    assert (response.status_code, response.json()) == (422, MOVED)


def test_not_knowing_whether_a_channel_is_linked_a_hand_back_is_503_and_ends_nothing(queue, conversations):
    _held()
    queue.clear()
    with _linked(resolve.ChannelUnavailable("cannot read")):
        response = _post()
    assert (response.status_code, response.json()) == (503, {"result": "unavailable"})
    assert handover.active(user_store.get(PHONE))
    assert queue == []


def test_unlinked_again_a_hand_back_ends_it_as_before(queue):
    _held()
    queue.clear()
    with _linked():
        assert _post().status_code == 422
    resolve.clear_cache()
    with _linked(False):
        response = _post()

    assert response.status_code == 200
    assert response.json()["result"] == "ended"
    assert len(_changes(queue)) == 1
