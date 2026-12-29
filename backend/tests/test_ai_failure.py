"""The AI stopped or failing twice in a row on WhatsApp, a channel that does not assign (DESIGN_AI_INTERFACE.md 4.2, 4.3, CHAT-TASK-177).

The webhook and `llm.get_reply` run as they are, on the demo number's channel
the unit tests serve; only the model's loop (`llm._reply_with_tools`) stands
in, answering or failing as the interface would. The conversation's row is
the unit tests' stand-in store.
"""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import anthropic
import httpx
import pytest

from app.bots.registry import get_bot
from app.config import settings
from app.routers.whatsapp_webhook import dispatch_message
from app.services import ai_failure, handover, llm
from app.services.user_store import UserProfile, user_store
from app.tools import human, local

PHONE = "60123450177"
CONVERSATION = "conversation-177"
REPLY = "It is on its way and arrives tomorrow."

_seq = iter(range(1, 1_000_000))


def _text(body: str) -> dict:
    return {"id": f"wamid.ai-failure.{next(_seq)}", "from": PHONE, "type": "text", "text": {"body": body}}


def _said(sent: list[dict]) -> list[str]:
    return [payload["text"]["body"] for payload in sent]


def _customer(language: str | None = "en", **fields) -> UserProfile:
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = "retail"
    profile.language = language
    profile.conversation_id = CONVERSATION
    for name, value in fields.items():
        setattr(profile, name, value)
    user_store.save(profile)
    return profile


def _error(code: str = "AI_PROVIDER_UNAVAILABLE", status: int = 502) -> anthropic.APIStatusError:
    """The interface's error, its body as appendix B has it."""
    body = {"type": "error", "error": {"type": "api_error", "code": code, "message": "no"}, "request_id": "req-1"}
    request = httpx.Request("POST", "http://ai-hub/anthropic/v1/messages")
    return anthropic.APIStatusError("no", response=httpx.Response(status, json=body, request=request), body=body)


BLOCKED = _error("AI_SERVICE_BLOCKED", 403)
FAILED = _error()
CONNECTION = anthropic.APIConnectionError(request=httpx.Request("POST", "http://ai-hub/anthropic/v1/messages"))


def _answer(text: str = REPLY, stop_reason: str = "end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=text, citations=None)] if text else [], stop_reason=stop_reason
    )


def _model(*outcomes, before=None):
    """The model's loop, one outcome a call in turn, the last for every call after: an error is raised,
    anything else answered. `before(profile)` first."""
    left = list(outcomes)

    def loop(bot, model, system, messages, tools, used):
        if before is not None:
            before(local.customer())
        outcome = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return patch.object(llm, "_reply_with_tools", Mock(side_effect=loop))


@pytest.fixture
def on():
    with patch.object(settings, "ai_hub_enabled", "true"):
        yield


def _on_file() -> UserProfile:
    return user_store.get(PHONE)


# --- the module itself


def test_off_marks_nothing_and_asks_for_no_one():
    profile = UserProfile(key_id=PHONE, conversation_id=CONVERSATION, ai_failed_in=CONVERSATION)

    assert ai_failure.down(profile) is False
    assert ai_failure.needs_a_person(UserProfile(key_id=PHONE, conversation_id=CONVERSATION), BLOCKED) is False
    with patch.object(human, "hand_over", side_effect=AssertionError("handed over")):
        assert ai_failure.line(profile, BLOCKED) is None


def test_a_failure_is_marked_and_the_second_in_the_same_conversation_needs_a_person(on):
    profile = UserProfile(key_id=PHONE, conversation_id=CONVERSATION)

    assert ai_failure.needs_a_person(profile, FAILED) is False
    assert profile.ai_failed_in == CONVERSATION and ai_failure.down(profile)
    assert ai_failure.needs_a_person(profile, CONNECTION) is True


def test_stopped_needs_a_person_the_first_time_and_is_marked(on):
    profile = UserProfile(key_id=PHONE, conversation_id=CONVERSATION)

    assert ai_failure.needs_a_person(profile, BLOCKED) is True
    assert profile.ai_failed_in == CONVERSATION


def test_only_the_code_says_stopped_not_the_403(on):
    profile = UserProfile(key_id=PHONE, conversation_id=CONVERSATION)

    assert ai_failure.needs_a_person(profile, _error("AI_AUTH_FAILED", 403)) is False


def test_another_conversation_is_counted_afresh(on):
    profile = UserProfile(key_id=PHONE, conversation_id="another", ai_failed_in=CONVERSATION)

    assert ai_failure.down(profile) is False
    assert ai_failure.needs_a_person(profile, FAILED) is False


@pytest.mark.parametrize("error", [FAILED, BLOCKED], ids=["failed", "stopped"])
@pytest.mark.parametrize("profile", [None, UserProfile(key_id=PHONE)], ids=["no record", "no conversation"])
def test_no_record_or_no_conversation_is_not_counted(on, profile, error):
    assert ai_failure.needs_a_person(profile, error) is False
    assert ai_failure.needs_a_person(profile, error) is False
    assert profile is None or profile.ai_failed_in is None
    assert ai_failure.down(profile) is False
    with patch.object(human, "hand_over", side_effect=AssertionError("handed over")):
        assert ai_failure.line(profile, error) is None


def test_answered_clears_the_mark():
    profile = UserProfile(key_id=PHONE, conversation_id=CONVERSATION, ai_failed_in=CONVERSATION)

    ai_failure.answered(profile)

    assert profile.ai_failed_in is None


def test_the_line_is_the_designs_word_for_word():
    assert ai_failure.HANDED_LINE.zh == "抱歉，我暂时没法继续处理。已为您转给同事，同事会在这里跟进确认。"
    assert ai_failure.HANDED_LINE.en == (
        "Sorry, I can't continue on my end right now. I've passed this to a colleague, who will follow up with you here."
    )
    assert ai_failure.HANDED_LINE.ms == (
        "Maaf, saya tidak dapat teruskan buat masa ini. Saya telah serahkan kepada rakan sekerja saya, "
        "yang akan membuat susulan dengan anda di sini."
    )


# --- llm.get_reply


@pytest.mark.parametrize(
    "answered",
    [_answer(), _answer(stop_reason="refusal"), _answer(stop_reason="max_tokens"), _answer(text=""), None],
    ids=["an answer", "refused", "cut off", "no text", "no message"],
)
def test_whatever_the_interface_answered_clears_the_mark(on, answered):
    customer = UserProfile(key_id=PHONE, phone=PHONE, conversation_id=CONVERSATION, ai_failed_in=CONVERSATION)

    with _model(answered):
        llm.get_reply(get_bot("retail"), customer, [])

    assert customer.ai_failed_in is None


def test_stopped_with_no_conversation_on_the_record_is_the_apology(on):
    customer = UserProfile(key_id=PHONE, phone=PHONE)

    with _model(BLOCKED), patch.object(handover, "begin", side_effect=AssertionError("handed over")):
        reply = llm.get_reply(get_bot("retail"), customer, [])

    assert reply == llm.FALLBACK_REPLY.pick(None)
    assert customer.ai_failed_in is None


# --- the webhook, switched on


@pytest.mark.parametrize(
    ("language", "words"),
    [("zh", "我的订单到了吗？"), ("en", "where is my order please"), ("ms", "di mana pesanan saya")],
)
def test_stopped_hands_over_the_first_time_and_the_bot_says_nothing_after(on, language, words):
    _customer(language)

    with _model(BLOCKED):
        first = dispatch_message(_text(words))
        after = dispatch_message(_text(words))

    assert _said(first) == [getattr(ai_failure.HANDED_LINE, language)]
    assert after == []
    assert handover.active(_on_file()) is True
    assert _on_file().ai_failed_in == CONVERSATION


@pytest.mark.parametrize(
    ("language", "words"),
    [("zh", "我的订单到了吗？"), ("en", "where is my order please"), ("ms", "di mana pesanan saya")],
)
def test_another_failure_is_the_apology_first_and_handed_over_the_second_time(on, language, words):
    _customer(language)

    with _model(FAILED):
        first = dispatch_message(_text(words))
        assert handover.active(_on_file()) is False
        second = dispatch_message(_text(words))

    assert _said(first) == [getattr(llm.FALLBACK_REPLY, language)]
    assert _said(second) == [getattr(ai_failure.HANDED_LINE, language)]
    assert handover.active(_on_file()) is True


def test_the_colleague_is_told_why(on):
    _customer()

    with _model(FAILED), patch.object(handover, "begin", wraps=handover.begin) as begin:
        dispatch_message(_text("where is my order please"))
        dispatch_message(_text("where is my order please"))

    assert begin.call_args.kwargs["reason"] == ai_failure.FAILED_REASON
    assert "twice" in ai_failure.FAILED_REASON and "stopped" in ai_failure.BLOCKED_REASON


def test_a_success_in_between_counts_afresh(on):
    _customer()

    with _model(FAILED, _answer(), FAILED):
        sent = [_said(dispatch_message(_text("where is my order please"))) for _ in range(3)]

    assert sent == [[llm.FALLBACK_REPLY.en], [REPLY], [llm.FALLBACK_REPLY.en]]
    assert handover.active(_on_file()) is False
    assert _on_file().ai_failed_in == CONVERSATION


def test_menu_counts_afresh(on):
    _customer()

    with _model(FAILED):
        first = dispatch_message(_text("where is my order please"))
        dispatch_message(_text("menu"))
        # The customer picks the same demo again: a new conversation.
        profile = _on_file()
        profile.bot_id = "retail"
        user_store.save(profile)
        second = dispatch_message(_text("where is my order please"))

    assert _said(first) == [llm.FALLBACK_REPLY.en]
    assert _said(second) == [llm.FALLBACK_REPLY.en]
    assert handover.active(_on_file()) is False
    assert _on_file().conversation_id not in (None, CONVERSATION)


def test_after_the_model_asked_for_a_person_a_failure_is_the_handed_line_and_one_round(on):
    _customer()

    def asks(_profile):
        human.request_human_help("wants a refund")

    with _model(FAILED, before=asks), patch.object(handover, "begin", wraps=handover.begin) as begin:
        sent = dispatch_message(_text("I want a refund please"))

    assert _said(sent) == [ai_failure.HANDED_LINE.en]
    begin.assert_called_once()
    assert begin.call_args.kwargs["reason"] == "wants a refund"
    assert handover.active(_on_file()) is True


def test_nobody_to_hand_to_is_the_apology(on):
    _customer()

    with _model(BLOCKED), patch.object(handover, "begin", return_value=False):
        sent = dispatch_message(_text("where is my order please"))

    assert _said(sent) == [llm.FALLBACK_REPLY.en]


def test_a_colleague_taking_over_while_the_model_thought_is_not_handed_over_again(on):
    _customer(history=[])

    def taken_over_meanwhile(_profile):
        on_file = _on_file()
        on_file.add_message("user", "the order is A123")
        user_store.save(on_file)
        handover.hold(_on_file(), via=handover.VIA_CONSOLE)

    with _model(BLOCKED, before=taken_over_meanwhile), \
            patch.object(handover, "begin", side_effect=AssertionError("handed over again")):
        sent = dispatch_message(_text("where is my order please"))

    assert sent == []
    assert [m.content for m in _on_file().history] == ["the order is A123", "where is my order please"]


@pytest.mark.parametrize("error", [BLOCKED, FAILED], ids=["stopped", "failed again"])
def test_menu_while_the_model_thought_sends_nothing_and_the_bot_keeps_the_conversation(on, error):
    _customer(ai_failed_in=CONVERSATION)

    def menu_meanwhile(_profile):
        on_file = _on_file()
        on_file.bot_id = None
        on_file.conversation_id = None
        on_file.history.clear()
        on_file.display_name = "Kok Hao"
        user_store.save(on_file)

    with _model(error, before=menu_meanwhile), \
            patch.object(handover, "begin", side_effect=AssertionError("handed over")):
        sent = dispatch_message(_text("where is my order please"))

    assert sent == []
    on_file = _on_file()
    assert (on_file.bot_id, on_file.history, on_file.display_name) == (None, [], "Kok Hao")
    assert handover.active(on_file) is False


# --- the webhook, switched off


def test_off_three_failures_are_three_apologies_and_no_mark():
    _customer()

    with _model(BLOCKED), patch.object(handover, "begin", side_effect=AssertionError("handed over")):
        sent = [_said(dispatch_message(_text("where is my order please"))) for _ in range(3)]

    assert sent == [[llm.FALLBACK_REPLY.en]] * 3
    assert _on_file().ai_failed_in is None
    assert handover.active(_on_file()) is False


def test_off_the_model_asking_for_a_person_then_failing_is_the_apology_as_ever():
    _customer()

    def asks(_profile):
        human.request_human_help("wants a refund")

    with _model(FAILED, before=asks):
        sent = dispatch_message(_text("I want a refund please"))

    assert _said(sent) == [llm.FALLBACK_REPLY.en]
