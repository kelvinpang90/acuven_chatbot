"""What the web chat does with a visitor's sentence (CHAT-TASK-167): `app.services.webchat_turn`.

DESIGN_WEB_CHAT.md 5.1 steps 2 to 9 and section 13 rules 3 to 6. The record is
the user store's against test_user_store.py's stand-in Redis, the limits are
in memory, the audit log writes to test_audit.py's fake connection, and the
bot is the industry demo's hotel on a web chat channel. Only the model's
client is replaced: the reply is the real `llm.get_web_reply`'s.
"""
import copy
import dataclasses
import logging
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx
import pytest
import sqlalchemy as sa
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaUsage

from app.bots import registry as bots_registry
from app.config import settings
from app.console import events
from app.conversations import store as conversation_store
from app.routers.chat import GREETING_SUFFIX
from app.services import ai_failure, audit, crm_events, handover, human_request, llm, whatsapp
from app.services import user_store as us
from app.services import webchat_limits as wl
from app.services import webchat_turn as turn
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from app.tools import human
from tests.test_audit import URL, FakeConnection
from tests.test_user_store import FakeRedis

CHANNEL = resolve.ResolvedChannel(
    id=41,
    phone_number_id="",
    status="active",
    tenant_id=4,
    tenant_slug=bots_registry.demo_tenant(),
    tenant_status="active",
    app_id="",
    business_token="",
    app_secret="",
    handover="whatsapp_link",
    daily_limit=100,
    bot_selection="single",
    bot_key="hotel",
    kind=resolve.WEBCHAT,
    site_key="ws_0123456789abcdef01234567",
    site_daily_limit=1000,
)
SOURCE = "198.51.100.7"
REPLY = "Our deluxe room is RM 300 a night."
COLUMNS = (
    "conversation_id", "key_id", "channel", "bot_id", "role", "content", "source", "created_at",
    "tenant_id", "channel_id", "customer_ref",
)


def _message(text: str = REPLY) -> BetaMessage:
    return BetaMessage(
        id="msg_webchat",
        model="claude-sonnet-5",
        role="assistant",
        type="message",
        stop_reason="end_turn",
        content=[BetaTextBlock(type="text", text=text)],
        usage=BetaUsage(input_tokens=1, output_tokens=1),
    )


@pytest.fixture
def world():
    """The stores the module uses, each a stand-in, on nothing but the web chat channel."""
    fake = FakeRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: fake)
    limits = wl.WebchatLimits()
    limits._url = ""
    conn = FakeConnection()
    with patch.object(visitor, "user_store", store), patch.object(turn, "user_store", store), \
            patch.object(turn, "webchat_limits", limits), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(llm._web_client.messages, "create", return_value=_message()) as model, \
            resolve.serving(None):
        yield SimpleNamespace(fake=fake, store=store, limits=limits, conn=conn, model=model)
    audit.forget_arrival()


@pytest.fixture(autouse=True)
def untouched():
    """What the web chat never calls: the CRM, WhatsApp, the console, handover and conversations."""
    refuse = {"side_effect": AssertionError("the web chat called it")}
    with patch.object(crm_events, "enqueue", **refuse) as enqueue, \
            patch.object(crm_events, "outbound", **refuse) as outbound, \
            patch.object(whatsapp, "send_raw", **refuse) as send_raw, \
            patch.object(events, "emit", **refuse) as emit, \
            patch.object(handover, "begin", **refuse) as begin, \
            patch.object(handover, "hold", **refuse) as hold, \
            patch.object(conversation_store, "get", **refuse) as get, \
            patch.object(conversation_store, "change", **refuse) as change, \
            patch.object(conversation_store, "insert_if_absent", **refuse) as insert:
        yield [enqueue, outbound, send_raw, emit, begin, hold, get, change, insert]


def _open(language: str = "en") -> str:
    opened = turn.open_conversation(CHANNEL, SOURCE, language)
    assert opened.outcome == turn.OK
    return opened.credential


def _send(credential: str, text: str, message_id: str = "m-1", channel=CHANNEL) -> turn.Sent:
    return turn.send(channel, credential, SOURCE, message_id, text)


def _profile(credential: str):
    with resolve.serving(CHANNEL):
        return visitor.find(credential)


def _rows(conn: FakeConnection) -> list[dict]:
    return [dict(zip(COLUMNS, params)) for _, params in conn.writes("chat_messages")]


def _lines(conn: FakeConnection) -> list[tuple[str, str]]:
    return [(row["role"], row["content"]) for row in _rows(conn)]


def _lock_is_free(limits, credential: str) -> bool:
    try:
        lock = limits.take_conversation(CHANNEL, visitor.visitor_id(credential), "probe")
    except wl.ConversationBusy:
        return False
    limits.release_conversation(lock)
    return True


def _slots_are_free(limits) -> bool:
    taken = [limits.take_slot() for _ in range(wl.SLOTS)]
    for each in taken:
        if each:
            limits.release_slot()
    return all(taken)


def _bot():
    return bots_registry.tenant_bot(CHANNEL.tenant_slug, CHANNEL.bot_key)


def _later() -> float:
    return time.time() + us.RETRY_AFTER_SECONDS + 1


# --- a sentence answered


def test_the_first_sentence_files_the_greeting_the_question_and_the_answer(world):
    credential = _open("en")

    sent = _send(credential, "Do you have a room tonight?")

    assert (sent.outcome, sent.reply, sent.person) == (turn.OK, REPLY, False)
    greeting = f"{_bot().disclaimer.en}\n\n{GREETING_SUFFIX['en']}"
    assert turn.greeting(_bot(), "en") == greeting
    assert _lines(world.conn) == [
        ("assistant", greeting), ("user", "Do you have a room tonight?"), ("assistant", REPLY),
    ]
    profile = _profile(credential)
    for row in _rows(world.conn):
        assert row["channel"] == audit.WEBCHAT == "webchat"
        assert (row["tenant_id"], row["channel_id"]) == (CHANNEL.tenant_id, CHANNEL.id)
        assert row["key_id"] == row["customer_ref"] == visitor.visitor_id(credential)
        assert (row["conversation_id"], row["bot_id"]) == (profile.conversation_id, "hotel")


def test_the_greeting_is_not_in_the_context_and_the_second_sentence_files_two_rows(world):
    credential = _open("en")
    _send(credential, "Do you have a room tonight?", "m-1")
    world.model.return_value = _message("Yes, breakfast is included.")

    _send(credential, "Is breakfast included?", "m-2")

    assert len(_rows(world.conn)) == 5
    assert _lines(world.conn)[3:] == [("user", "Is breakfast included?"), ("assistant", "Yes, breakfast is included.")]
    assert world.model.call_args.kwargs["messages"] == [
        {"role": "user", "content": "Do you have a room tonight?"},
        {"role": "assistant", "content": REPLY},
        {"role": "user", "content": "Is breakfast included?"},
    ]
    profile = _profile(credential)
    assert [m.content for m in profile.history] == [
        "Do you have a room tonight?", REPLY, "Is breakfast included?", "Yes, breakfast is included.",
    ]
    assert profile.web_last == us.WebLast(message_id="m-2", reply="Yes, breakfast is included.", person=False)


def test_the_greeting_is_in_the_records_language_and_then_the_language_follows_the_visitor(world):
    credential = _open("zh")

    _send(credential, "Do you have a room tonight?")

    assert _lines(world.conn)[0] == ("assistant", turn.greeting(_bot(), "zh"))
    assert GREETING_SUFFIX["zh"] in _lines(world.conn)[0][1]
    assert _profile(credential).language == "en"


def test_the_reply_is_the_real_web_reply_functions(world):
    """Only the client is replaced: the web reply turns the model's double stars into single ones."""
    world.model.return_value = _message("Our **deluxe room** is RM 300.")
    credential = _open()

    assert _send(credential, "How much is a room?").reply == "Our *deluxe room* is RM 300."
    assert "tools" not in world.model.call_args.kwargs


# --- the same sentence again


def test_the_same_message_id_again_is_the_same_answer_and_nothing_else(world):
    credential = _open()
    first = _send(credential, "Do you have a room tonight?", "m-1")
    statements, counts = list(world.conn.statements), copy.deepcopy(world.limits._counts)
    record = dict(world.fake.values)

    again = _send(credential, "Do you have a room tonight?", "m-1")

    assert again == first
    assert world.model.call_count == 1
    assert world.conn.statements == statements
    assert world.limits._counts == counts
    assert world.fake.values == record


def test_a_person_asked_for_is_answered_again_with_its_mark(world):
    credential = _open()
    first = _send(credential, "我要找真人", "m-1")

    again = _send(credential, "我要找真人", "m-1")

    assert again == first == turn.Sent(turn.OK, human_request.WEB_CHAT_REPLY.zh, True)


def test_an_answer_found_only_once_the_lock_is_taken_is_given_as_it_is(world):
    """Step 4: the sentence may have been answered between the first look and the lock."""
    credential = _open()
    first = _send(credential, "Do you have a room tonight?", "m-1")
    statements, counts = list(world.conn.statements), copy.deepcopy(world.limits._counts)
    stale = _profile(credential)
    stale.web_last = None
    real_find = visitor.find
    reads = []

    def find(value):
        reads.append(value)
        return stale if len(reads) == 1 else real_find(value)

    with patch.object(visitor, "find", side_effect=find):
        again = _send(credential, "Do you have a room tonight?", "m-1")

    assert len(reads) == 2
    assert again == first
    assert world.model.call_count == 1
    assert world.conn.statements == statements
    assert world.limits._counts == counts
    assert _lock_is_free(world.limits, credential) and _slots_are_free(world.limits)


# --- two sentences at once


def test_a_second_sentence_while_the_first_is_answered_waits_and_then_has_the_first_in_its_context(world):
    credential = _open()
    entered, go_on = threading.Event(), threading.Event()
    asked = []

    def create(**kwargs):
        asked.append(kwargs["messages"])
        if len(asked) == 1:
            entered.set()
            assert go_on.wait(10)
        return _message(f"answer {len(asked)}")

    world.model.side_effect = create
    results = {}
    first = threading.Thread(target=lambda: results.update(first=_send(credential, "First question?", "m-1")))
    first.start()
    try:
        assert entered.wait(10)
        assert _send(credential, "Second question?", "m-2").outcome == turn.ANSWERING_ANOTHER
        assert _send(credential, "First question?", "m-1").outcome == turn.STILL_ANSWERING
    finally:
        go_on.set()
        first.join(10)

    assert results["first"] == turn.Sent(turn.OK, "answer 1", False)
    # The refused two filed and counted nothing.
    assert len(_rows(world.conn)) == 3
    second = _send(credential, "Second question?", "m-2")

    assert second == turn.Sent(turn.OK, "answer 2", False)
    assert asked[1] == [
        {"role": "user", "content": "First question?"},
        {"role": "assistant", "content": "answer 1"},
        {"role": "user", "content": "Second question?"},
    ]


# --- refused: nothing filed, nothing asked, the lock and the slot given back


def _nothing_happened(world, credential=None):
    assert world.conn.writes("chat_messages") == []
    assert world.conn.writes("model_usage") == []
    world.model.assert_not_called()
    assert _slots_are_free(world.limits)
    if credential is not None:
        assert _lock_is_free(world.limits, credential)


def test_over_the_conversations_day_is_day_and_nothing_filed(world):
    credential = _open()
    tight = dataclasses.replace(CHANNEL, daily_limit=1)
    _send(credential, "Do you have a room tonight?", "m-1", channel=tight)
    world.conn.statements.clear()
    world.model.reset_mock()

    sent = _send(credential, "And tomorrow?", "m-2", channel=tight)

    assert sent == turn.Sent(wl.DAY)
    _nothing_happened(world, credential)
    assert _profile(credential).web_last.message_id == "m-1"


def test_over_the_sources_minute_is_minute_and_nothing_filed(world):
    credential = _open()
    with resolve.serving(CHANNEL):
        for n in range(wl.SOURCE_MINUTE_LIMIT):
            assert world.limits.count_message(CHANNEL, f"web-{n:040x}", SOURCE) == wl.OK

    assert _send(credential, "Do you have a room tonight?") == turn.Sent(wl.MINUTE)
    _nothing_happened(world, credential)


def test_every_slot_taken_is_busy_and_nothing_filed_or_counted(world):
    credential = _open()
    counts = copy.deepcopy(world.limits._counts)
    taken = [world.limits.take_slot() for _ in range(wl.SLOTS)]
    assert all(taken)
    try:
        sent = _send(credential, "Do you have a room tonight?")
    finally:
        for _ in taken:
            world.limits.release_slot()

    assert sent == turn.Sent(turn.BUSY)
    assert world.limits._counts == counts
    _nothing_happened(world, credential)


def test_no_conversation_on_file_is_conversation_ended(world):
    credential = _open()
    with resolve.serving(CHANNEL):
        visitor.end(credential)

    assert _send(credential, "Hello?") == turn.Sent(turn.CONVERSATION_ENDED)
    assert _send(visitor.new_credential(), "Hello?") == turn.Sent(turn.CONVERSATION_ENDED)
    _nothing_happened(world, credential)


def test_a_record_redis_cannot_read_is_unavailable_not_ended(world):
    credential = _open()
    world.fake.fail = True

    assert _send(credential, "Hello?") == turn.Sent(turn.UNAVAILABLE)
    _nothing_happened(world, credential)


def test_a_record_that_cannot_be_read_again_under_the_lock_is_unavailable_and_the_lock_given_back(world):
    credential = _open()
    real_find = visitor.find
    reads = []

    def find(value):
        reads.append(value)
        if len(reads) == 2:
            raise visitor.VisitorUnavailable("could not read the web chat conversation")
        return real_find(value)

    with patch.object(visitor, "find", side_effect=find):
        assert _send(credential, "Hello?") == turn.Sent(turn.UNAVAILABLE)

    _nothing_happened(world, credential)


def test_a_record_gone_by_the_time_the_lock_is_taken_is_conversation_ended(world):
    credential = _open()
    real_find = visitor.find
    reads = []

    def find(value):
        reads.append(value)
        return real_find(value) if len(reads) == 1 else None

    with patch.object(visitor, "find", side_effect=find):
        assert _send(credential, "Hello?") == turn.Sent(turn.CONVERSATION_ENDED)

    _nothing_happened(world, credential)


@pytest.mark.parametrize("failing", ["model", "record"])
def test_an_exception_on_the_way_gives_back_the_lock_and_the_slot(world, failing):
    credential = _open()
    if failing == "model":
        world.model.side_effect = RuntimeError("the client broke")
        broken = nullcontext()
    else:
        broken = patch.object(audit, "record_message", side_effect=RuntimeError("the log broke"))

    with broken, pytest.raises(RuntimeError):
        _send(credential, "Do you have a room tonight?")

    assert _lock_is_free(world.limits, credential)
    assert _slots_are_free(world.limits)
    assert audit.current() is None


# --- the channel's bot


def test_a_bot_gone_or_disabled_is_a_channel_not_available(world):
    credential = _open()
    gone = dataclasses.replace(CHANNEL, bot_key="no-such-bot")
    none = dataclasses.replace(CHANNEL, bot_key=None)

    for channel in (gone, none):
        assert _send(credential, "Hello?", channel=channel) == turn.Sent(turn.NOT_AVAILABLE)
        assert turn.open_conversation(channel, SOURCE, "en") == turn.Opened(turn.NOT_AVAILABLE)
        assert turn.recall(channel, credential) == turn.Recalled(turn.NOT_AVAILABLE)
    _nothing_happened(world, credential)


def test_a_bot_that_cannot_be_read_is_unavailable(world):
    credential = _open()
    failure = sa.exc.OperationalError("SELECT", {}, Exception("gone away"))

    with patch.object(bots_registry, "tenant_bot", side_effect=failure):
        assert _send(credential, "Hello?") == turn.Sent(turn.UNAVAILABLE)
        assert turn.open_conversation(CHANNEL, SOURCE, "en") == turn.Opened(turn.UNAVAILABLE)
        assert turn.recall(CHANNEL, credential) == turn.Recalled(turn.UNAVAILABLE)
    _nothing_happened(world, credential)


# --- asking for a person


@pytest.mark.parametrize(
    ("said", "lang"), [("我要找真人", "zh"), ("Can I talk to a human please?", "en")], ids=["zh", "en"],
)
def test_asking_for_a_person_is_the_fixed_answer_with_its_mark_and_no_model(world, said, lang):
    credential = _open("ms")

    sent = _send(credential, said)

    reply = getattr(human_request.WEB_CHAT_REPLY, lang)
    assert sent == turn.Sent(turn.OK, reply, True)
    world.model.assert_not_called()
    assert world.conn.writes("model_usage") == []
    assert _lines(world.conn) == [("assistant", turn.greeting(_bot(), "ms")), ("user", said), ("assistant", reply)]
    profile = _profile(credential)
    assert profile.web_last == us.WebLast(message_id="m-1", reply=reply, person=True)
    assert [m.content for m in profile.history] == [said, reply]


# --- the model stopped or failing twice in a row (DESIGN_AI_INTERFACE.md 4.4, CHAT-TASK-178)


def _error(code: str = "AI_PROVIDER_UNAVAILABLE", status: int = 502) -> anthropic.APIStatusError:
    """The interface's error, its body as appendix B has it."""
    body = {"type": "error", "error": {"type": "api_error", "code": code, "message": "no"}, "request_id": "req-1"}
    request = httpx.Request("POST", "http://ai-hub/anthropic/v1/messages")
    return anthropic.APIStatusError("no", response=httpx.Response(status, json=body, request=request), body=body)


BLOCKED = _error("AI_SERVICE_BLOCKED", 403)
FAILED = _error()
ASKED = {"zh": "今晚有房间吗？", "en": "Do you have a room tonight?", "ms": "Ada bilik kosong untuk malam ini?"}


@pytest.fixture
def on():
    with patch.object(settings, "ai_hub_enabled", "true"):
        yield


def _failing(world, *outcomes):
    """The model, one outcome a call in turn: an error is raised, anything else answered."""
    left = list(outcomes)

    def create(**kwargs):
        outcome = left.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    world.model.side_effect = create


@pytest.mark.parametrize("lang", ["zh", "en", "ms"])
def test_stopped_is_the_whatsapp_answer_with_its_mark_at_once(world, on, lang):
    credential = _open("en")
    _failing(world, BLOCKED)

    sent = _send(credential, ASKED[lang])

    assert sent == turn.Sent(turn.OK, getattr(human_request.WEB_CHAT_REPLY, lang), True)
    profile = _profile(credential)
    assert profile.ai_failed_in == profile.conversation_id
    assert profile.web_last == us.WebLast(message_id="m-1", reply=sent.reply, person=True)


@pytest.mark.parametrize("lang", ["zh", "en", "ms"])
def test_a_failure_is_the_apology_and_the_next_in_a_row_the_whatsapp_answer(world, on, lang):
    credential = _open("en")
    _failing(world, FAILED, FAILED)

    first = _send(credential, ASKED[lang], "m-1")
    assert first == turn.Sent(turn.OK, getattr(llm.FALLBACK_REPLY, lang), False)
    profile = _profile(credential)
    assert profile.ai_failed_in == profile.conversation_id

    second = _send(credential, ASKED[lang], "m-2")
    assert second == turn.Sent(turn.OK, getattr(human_request.WEB_CHAT_REPLY, lang), True)


def test_an_answer_in_between_starts_the_count_again(world, on):
    credential = _open("en")
    _failing(world, FAILED, _message(), FAILED, FAILED)

    assert _send(credential, ASKED["en"], "m-1") == turn.Sent(turn.OK, llm.FALLBACK_REPLY.en, False)
    assert _send(credential, ASKED["en"], "m-2") == turn.Sent(turn.OK, REPLY, False)
    assert _profile(credential).ai_failed_in is None
    assert _send(credential, ASKED["en"], "m-3") == turn.Sent(turn.OK, llm.FALLBACK_REPLY.en, False)
    assert _send(credential, ASKED["en"], "m-4") == turn.Sent(turn.OK, human_request.WEB_CHAT_REPLY.en, True)


@pytest.mark.parametrize("error", [FAILED, BLOCKED], ids=["failed", "stopped"])
def test_off_the_same_failures_three_times_are_the_apology_and_no_mark(world, error):
    credential = _open("en")
    _failing(world, error, error, error)

    for message_id in ("m-1", "m-2", "m-3"):
        assert _send(credential, ASKED["en"], message_id) == turn.Sent(turn.OK, llm.FALLBACK_REPLY.en, False)
        assert _profile(credential).ai_failed_in is None
    assert world.model.call_count == 3


@pytest.mark.parametrize("failures", [1, 2], ids=["first", "second"])
def test_a_failed_sentence_sent_again_is_the_same_answer_and_counted_nowhere(world, on, failures):
    credential = _open("en")
    _failing(world, *[FAILED] * failures)
    for n in range(1, failures + 1):
        first = _send(credential, ASKED["en"], f"m-{n}")
    statements, counts = list(world.conn.statements), copy.deepcopy(world.limits._counts)
    record = dict(world.fake.values)

    again = _send(credential, ASKED["en"], f"m-{failures}")

    assert again == first
    assert first.person is (failures == 2)
    assert world.model.call_count == failures
    assert world.conn.statements == statements
    assert world.limits._counts == counts
    assert world.fake.values == record


def test_a_failed_sentence_sent_again_does_not_count_as_a_second_failure(world, on):
    credential = _open("en")
    _failing(world, FAILED, FAILED)
    _send(credential, ASKED["en"], "m-1")
    _send(credential, ASKED["en"], "m-1")

    assert _send(credential, ASKED["en"], "m-2") == turn.Sent(turn.OK, human_request.WEB_CHAT_REPLY.en, True)
    assert world.model.call_count == 2


@pytest.mark.parametrize("stop_reason", ["refusal", "end_turn"], ids=["refused", "no_text"])
def test_a_refusal_or_no_text_is_not_a_failure_and_clears_the_mark(world, on, stop_reason):
    credential = _open("en")
    unusable = _message().model_copy(update={"stop_reason": stop_reason, "content": []})
    _failing(world, FAILED, unusable, FAILED)

    _send(credential, ASKED["en"], "m-1")
    assert _send(credential, ASKED["en"], "m-2") == turn.Sent(turn.OK, llm.FALLBACK_REPLY.en, False)
    assert _profile(credential).ai_failed_in is None
    assert _send(credential, ASKED["en"], "m-3") == turn.Sent(turn.OK, llm.FALLBACK_REPLY.en, False)


def test_a_visitor_asking_for_a_person_after_a_failure_leaves_the_mark_as_it_was(world, on):
    credential = _open("en")
    _failing(world, FAILED, FAILED)
    _send(credential, ASKED["en"], "m-1")
    marked = _profile(credential).ai_failed_in
    assert marked is not None

    asked = _send(credential, "Can I talk to a human please?", "m-2")

    assert asked == turn.Sent(turn.OK, human_request.WEB_CHAT_REPLY.en, True)
    assert world.model.call_count == 1
    assert _profile(credential).ai_failed_in == marked
    assert _send(credential, ASKED["en"], "m-3") == turn.Sent(turn.OK, human_request.WEB_CHAT_REPLY.en, True)


def test_the_whatsapp_answer_is_the_one_filed_kept_and_given_and_nothing_handed_over(world, on, untouched):
    credential = _open("en")
    _failing(world, FAILED, BLOCKED)
    refuse = {"side_effect": AssertionError("the web chat called it")}

    with patch.object(ai_failure, "line", **refuse) as line, patch.object(human, "hand_over", **refuse) as hand_over:
        _send(credential, ASKED["en"], "m-1")
        sent = _send(credential, ASKED["en"], "m-2")

    reply = human_request.WEB_CHAT_REPLY.en
    assert sent == turn.Sent(turn.OK, reply, True)
    assert _lines(world.conn)[-1] == ("assistant", reply)
    profile = _profile(credential)
    assert (profile.history[-1].role, profile.history[-1].content) == ("assistant", reply)
    assert profile.web_last == us.WebLast(message_id="m-2", reply=reply, person=True)
    for mock in [*untouched, line, hand_over]:
        mock.assert_not_called()


# --- answered whatever happens to the record and the log


def test_a_conversation_ended_while_answering_is_answered_and_not_written_back(world):
    credential = _open()

    def ended(**kwargs):
        with resolve.serving(CHANNEL):
            visitor.end(credential)
        return _message()

    world.model.side_effect = ended

    assert _send(credential, "Do you have a room tonight?") == turn.Sent(turn.OK, REPLY, False)
    assert world.fake.values == {}
    assert world.store._memory == {}
    assert _profile(credential) is None
    assert len(_rows(world.conn)) == 3


def test_redis_gone_while_answering_is_answered_and_the_record_left_as_it_was(world):
    credential = _open()

    def gone(**kwargs):
        world.fake.fail = True
        return _message()

    world.model.side_effect = gone

    assert _send(credential, "Do you have a room tonight?") == turn.Sent(turn.OK, REPLY, False)
    assert world.store._memory == {}
    world.fake.fail = False
    with patch.object(us.time, "time", return_value=_later()):
        profile = _profile(credential)
    assert (profile.history, profile.web_last) == ([], None)
    assert _lock_is_free(world.limits, credential) and _slots_are_free(world.limits)


def test_the_limits_redis_gone_while_answering_is_answered(world):
    from tests.test_webchat_limits import Clock
    from tests.test_webchat_limits import FakeRedis as LimitsRedis

    limits_redis = LimitsRedis(Clock())
    world.limits._url = "redis://stand-in:6379/0"
    world.limits._client_factory = lambda url: limits_redis
    credential = _open()

    def gone(**kwargs):
        limits_redis.fail = True
        return _message()

    world.model.side_effect = gone

    assert _send(credential, "Do you have a room tonight?") == turn.Sent(turn.OK, REPLY, False)
    assert _slots_are_free(world.limits)


def test_a_database_that_will_not_take_the_rows_is_answered_all_the_same(world):
    world.conn.fail_on = "INTO chat_messages"
    credential = _open()

    assert _send(credential, "Do you have a room tonight?") == turn.Sent(turn.OK, REPLY, False)
    assert world.conn.writes("chat_messages") == []
    assert _profile(credential).web_last.reply == REPLY


# --- nothing else touched, nothing told


def test_nothing_of_whatsapp_the_crm_the_console_or_handover_is_called(world, untouched):
    credential = _open()
    _send(credential, "Do you have a room tonight?", "m-1")
    _send(credential, "我要找真人", "m-2")
    turn.recall(CHANNEL, credential)

    for mock in untouched:
        mock.assert_not_called()


def test_the_visitors_words_the_credential_and_the_source_are_not_logged(world, caplog):
    caplog.set_level(logging.DEBUG)
    credential = _open()
    words = "My secret question about room 1207"
    person = "我要找真人，房间 1207"

    _send(credential, words, "m-1")
    assert _send(credential, person, "m-2").person
    _send(credential, "One more about room 1207", "m-3", channel=dataclasses.replace(CHANNEL, daily_limit=2))
    world.fake.fail = True
    _send(credential, "Redis is down for room 1207", "m-4")

    assert caplog.records
    for secret in (words, person, "room 1207", credential, SOURCE):
        assert secret not in caplog.text


# --- a new conversation


def test_a_new_conversation_is_in_the_windows_language_with_the_channels_bot(world):
    opened = turn.open_conversation(CHANNEL, SOURCE, "ms")

    assert opened.outcome == turn.OK
    assert opened.credential not in repr(opened)
    profile = _profile(opened.credential)
    assert (profile.language, profile.bot_id, profile.history) == ("ms", "hotel", [])


@pytest.mark.parametrize("given", ["fr", "", None, "ZH"])
def test_a_language_not_known_is_english(world, given):
    assert _profile(turn.open_conversation(CHANNEL, SOURCE, given).credential).language == "en"


def test_new_conversations_past_the_sources_day_are_day_and_none_opened(world):
    for _ in range(wl.SOURCE_NEW_CONVERSATION_LIMIT):
        assert turn.open_conversation(CHANNEL, SOURCE, "en").outcome == turn.OK
    opened = len(world.fake.values)

    assert turn.open_conversation(CHANNEL, SOURCE, "en") == turn.Opened(wl.DAY)
    assert len(world.fake.values) == opened
    assert turn.open_conversation(CHANNEL, "203.0.113.9", "en").outcome == turn.OK


def test_a_new_conversation_redis_cannot_take_is_unavailable(world):
    world.fake.fail = True

    assert turn.open_conversation(CHANNEL, SOURCE, "en") == turn.Opened(turn.UNAVAILABLE)
    assert world.store._memory == {}


# --- a conversation read back


def test_a_conversation_read_back_is_its_context_without_the_greeting(world):
    credential = _open()
    _send(credential, "Do you have a room tonight?", "m-1")

    recalled = turn.recall(CHANNEL, credential)

    assert recalled == turn.Recalled(turn.OK, (
        {"role": "user", "content": "Do you have a room tonight?"},
        {"role": "assistant", "content": REPLY},
    ))


def test_a_new_conversation_read_back_is_empty(world):
    assert turn.recall(CHANNEL, _open()) == turn.Recalled(turn.OK, ())


def test_a_conversation_read_back_ended_or_unreadable_is_told_apart(world):
    credential = _open()
    world.fake.fail = True
    assert turn.recall(CHANNEL, credential) == turn.Recalled(turn.UNAVAILABLE)

    world.fake.fail = False
    with patch.object(us.time, "time", return_value=_later()):
        with resolve.serving(CHANNEL):
            visitor.end(credential)
        assert turn.recall(CHANNEL, credential) == turn.Recalled(turn.CONVERSATION_ENDED)
