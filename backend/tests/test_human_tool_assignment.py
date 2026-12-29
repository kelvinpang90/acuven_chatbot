"""The handover tool on a channel that assigns, and what the webhook sends in place of the bot's words (CHAT-TASK-069).

DESIGN_WORKBENCH.md 0.4 section 7.4 「转人工工具」 and 「模型回答完之后的复查」,
D-19, D-27 and W-11. A unit test has no database, so the conversation is
what `answering.read` is made to answer, and CHAT-TASK-066's `intake.ask` and
`intake.after_asking` are stand-ins giving the `Answer` each would; each is
tested against MySQL in its own module. The model is a stand-in that calls
the tool as the real one would, inside `local.serving`.
"""
import dataclasses
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import anthropic
import httpx
import pytest

from app.bots.registry import get_bot
from app.config import settings
from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import ai_failure, audit, crm_events, handover, llm, outbox, whatsapp
from app.services.user_store import user_store
from app.session_store import ToolCall
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import human, local
from app.workbench import answering, customer_texts, followup, grouping, intake, rounds

PHONE = "60123450069"
OWN_WORDS = "Of course, I'm passing you to a colleague now."
REPLY = "We can exchange it within 14 days."

# A workbench channel that assigns.
ASSIGNING = resolve.ResolvedChannel(
    id=690,
    phone_number_id="3000000690",
    status="active",
    tenant_id=69,
    tenant_slug="tenant-69",
    tenant_status="active",
    app_id="1000000069",
    business_token="demo-token-690",
    app_secret="demo-secret-690",
    handover="workbench",
    reply_scope="everyone",
    assignment_enabled=True,
)
# A workbench channel that does not.
NOT_ASSIGNING = dataclasses.replace(ASSIGNING, id=691, phone_number_id="3000000691", assignment_enabled=False)

CATEGORY_ROW = grouping.menu_row_id(5)
FIRST_CLAIM = "the first step's claimed reminder"
CLAIM = "a claimed reminder"

STARTED = intake.Answer(intake.STARTED, conversation_id=7, round_no=1, claims=(FIRST_CLAIM,))
STILL_QUEUED = intake.Answer(intake.GOING_ON, intake.SAY_STILL_QUEUED, conversation_id=7, round_no=1)
ASSIGNED = intake.Answer(intake.ASSIGNED, intake.SAY_ASSIGNED, conversation_id=7, round_no=1)
QUEUED = intake.Answer(intake.QUEUED, intake.SAY_QUEUED, claims=(CLAIM,), conversation_id=7, round_no=1)
VOID = intake.Answer(intake.VOID, None, True, conversation_id=7, round_no=1)
MENU_ROWS = (grouping.MenuRow(CATEGORY_ROW, "售后", 5), grouping.MenuRow(grouping.menu_row_id(6), "销售", 6))
MENU = intake.Answer(intake.MENU, intake.SAY_MENU, menu=MENU_ROWS, conversation_id=7, round_no=1)

_seq = iter(range(1, 1_000_000))


def _message(kind: str, block: dict) -> dict:
    return {"id": f"wamid.tool.{PHONE}.{next(_seq)}", "from": PHONE, "type": kind, kind: block}


def _text(body: str) -> dict:
    return _message("text", {"body": body})


def _customer(bot_id: str | None = "retail", language: str | None = None, history=(), memory=None):
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = bot_id
    profile.language = language
    for role, content in history:
        profile.add_message(role, content)
    if memory is not None:
        profile.profile = memory
    profile.conversation_id = "conversation-69"
    user_store.save(profile)
    return profile


def _on_file():
    with resolve.serving(ASSIGNING):
        return user_store.get(PHONE)


def _history() -> list[tuple[str, str]]:
    return [(m.role, m.content) for m in _on_file().history]


def _said(sent: list[dict]) -> list[str]:
    return [crm_events.outbound_body(payload) for payload in sent]


def _reading(which: str) -> answering.Reading:
    return answering.Reading(which, conversation_id=7, round_no=1, round_origin="customer")


@contextmanager
def _on(channel, *which: str):
    """A turn on `channel`, the conversation read as each of `which` in turn, the last for every read after."""
    readings = [_reading(each) for each in which]
    read = Mock(side_effect=lambda *args, **kwargs: readings.pop(0) if len(readings) > 1 else readings[0])
    with resolve.serving(channel), patch.object(answering, "read", read):
        yield read


def _asked(answer):
    return patch.object(intake, "ask", answer if isinstance(answer, Mock) else Mock(return_value=answer))


def _after(answer):
    return patch.object(intake, "after_asking", answer if isinstance(answer, Mock) else Mock(return_value=answer))


NOT_AGAIN = Mock(side_effect=AssertionError("the second step was taken"))


def _model(seen: dict | None = None, *, reason="wants a refund", before=None, after=None, raises=None,
           words=OWN_WORDS, calls=1):
    """`llm.get_reply`, standing in: calls the tool `calls` times as the model would, `before` and `after` it.

    What the tool told it is kept in `seen["told"]`; `raises`, raised once the tool was called.
    """
    seen = {} if seen is None else seen

    def get_reply(bot, profile, history, image=None, document=None, used=None):
        with local.serving(bot, profile):
            if before is not None:
                before(profile)
            seen["told"] = [human.request_human_help(reason) for _ in range(calls)]
            if after is not None:
                after(profile)
        if raises is not None:
            raise raises
        return words

    return patch.object(llm, "get_reply", Mock(side_effect=get_reply))


def _meanwhile(words: str, **changes):
    """Another message filed by another thread: `words` from the customer, and `changes` to the record."""
    def file(_profile=None):
        on_file = user_store.get(PHONE)
        on_file.add_message("user", words)
        for name, value in changes.items():
            setattr(on_file, name, value)
        user_store.save(on_file)

    return file


def _menu_sent_meanwhile(_profile=None):
    """`menu` from another thread: the record back at the demo list, its conversation gone."""
    on_file = user_store.get(PHONE)
    on_file.bot_id = None
    on_file.conversation_id = None
    on_file.history.clear()
    user_store.save(on_file)


@pytest.fixture(autouse=True)
def _moment_moved():
    with patch.object(conversation_store, "message_at"):
        yield


@pytest.fixture(autouse=True)
def engine():
    """The runtime engine, as a name: everything that would use it stands in."""
    with patch.object(tenancy_db, "runtime_engine", return_value="engine"):
        yield "engine"


@pytest.fixture(autouse=True)
def reminded():
    with patch.object(followup, "remind") as remind:
        yield remind


@pytest.fixture
def audited():
    """What went into the audit log, role and words, in order."""
    recorded = []
    real = audit.record_message

    def record(role, content, source=audit.TEXT):
        recorded.append((role, content))
        return real(role, content, source)

    with patch.object(audit, "record_message", side_effect=record):
        yield recorded


# --- the tool itself


def _turn(file=None) -> human.Turn:
    return human.Turn(
        tenant_id=ASSIGNING.tenant_id,
        channel_id=ASSIGNING.id,
        customer_ref=PHONE,
        clock=whatsapp_webhook._now,
        file=file or Mock(return_value=True),
    )


def _called_in(turn: human.Turn, *reasons: str) -> list[str]:
    with resolve.serving(ASSIGNING):
        profile = _customer()
        with local.serving(get_bot("retail"), profile), human.assigning(turn):
            return [human.request_human_help(reason) for reason in reasons]


def test_the_tool_files_the_record_then_takes_the_first_step_and_leaves_it_in_the_turn():
    order = []
    turn = _turn(file=Mock(side_effect=lambda: order.append("filed") or True))
    ask = Mock(side_effect=lambda *args, **kwargs: order.append("asked") or STARTED)
    with _asked(ask), patch.object(handover, "begin", side_effect=AssertionError("the handover's")):
        told = _called_in(turn, "  wants a refund  ")

    assert told == [human.HANDED_OVER]
    assert order == ["filed", "asked"]
    call = ask.call_args
    assert call.args == ("engine",)
    assert (call.kwargs["tenant_id"], call.kwargs["channel_id"]) == (ASSIGNING.tenant_id, ASSIGNING.id)
    assert call.kwargs["customer_ref"] == PHONE
    assert call.kwargs["via"] == rounds.VIA_TOOL
    assert (turn.answer, turn.engine, turn.reason) == (STARTED, "engine", "wants a refund")


def test_only_the_first_call_of_a_turn_counts():
    turn = _turn()
    with _asked(STARTED) as ask:
        told = _called_in(turn, "first", "second")

    assert told == [human.HANDED_OVER, human.HANDED_OVER]
    ask.assert_called_once()
    assert turn.reason == "first"


def test_a_second_call_is_told_what_the_first_was_when_that_was_nobody():
    turn = _turn()
    with _asked(intake.Answer(intake.FAILED)) as ask:
        told = _called_in(turn, "first", "second")

    assert told == [human.NO_ONE_TO_HAND_TO, human.NO_ONE_TO_HAND_TO]
    ask.assert_called_once()


def test_a_round_going_on_is_recorded_too():
    turn = _turn()
    with _asked(STILL_QUEUED):
        assert _called_in(turn, "again") == [human.HANDED_OVER]

    assert turn.answer == STILL_QUEUED


def test_a_first_step_that_failed_is_nobody_to_hand_to_and_nothing_recorded():
    turn = _turn()
    with _asked(intake.Answer(intake.FAILED)), patch.object(handover, "begin") as begin:
        assert _called_in(turn, "x") == [human.NO_ONE_TO_HAND_TO]

    assert turn.answer is None and not turn.handover
    begin.assert_not_called()


def test_no_database_is_nobody_to_hand_to():
    turn = _turn()
    with patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError("MYSQL_URL must be set")), \
            _asked(Mock(side_effect=AssertionError("asked"))):
        assert _called_in(turn, "x") == [human.NO_ONE_TO_HAND_TO]

    assert turn.answer is None


def test_another_conversation_by_now_begins_no_round():
    turn = _turn(file=Mock(return_value=False))
    with _asked(Mock(side_effect=AssertionError("asked"))):
        assert _called_in(turn, "x") == [human.NO_ONE_TO_HAND_TO]

    assert turn.gone and turn.answer is None


def test_a_channel_switched_off_is_the_handovers():
    turn = _turn()
    with _asked(intake.Answer(intake.HANDOVER)), patch.object(handover, "begin", return_value=True) as begin:
        assert _called_in(turn, "wants a manager") == [human.HANDED_OVER]

    assert turn.handover and turn.answer is None
    assert begin.call_args.kwargs == {"reason": "wants a manager", "via": handover.VIA_TOOL}


def test_the_web_chat_on_a_channel_that_assigns_begins_nothing():
    """A customer, and no turn readied by the webhook: nowhere to take the second step (D-24)."""
    with resolve.serving(ASSIGNING), _asked(Mock(side_effect=AssertionError("asked"))), \
            patch.object(handover, "begin", side_effect=AssertionError("the handover's")):
        profile = _customer()
        with local.serving(get_bot("retail"), profile):
            assert human.request_human_help("wants a person") == human.NO_ONE_TO_HAND_TO


def test_the_web_chat_on_a_channel_that_does_not_assign_is_as_it_was():
    with resolve.serving(NOT_ASSIGNING), _asked(Mock(side_effect=AssertionError("asked"))), \
            patch.object(handover, "begin", return_value=True) as begin:
        profile = _customer()
        with local.serving(get_bot("retail"), profile):
            assert human.request_human_help("wants a person") == human.HANDED_OVER

    begin.assert_called_once()


# --- the webhook: the four lines in place of the bot's words


@pytest.mark.parametrize(
    ("second", "line"),
    [(ASSIGNED, customer_texts.ASSIGNED.en), (QUEUED, customer_texts.QUEUED.en)],
    ids=["to a colleague", "into the queue"],
)
def test_the_tool_s_line_goes_out_in_place_of_the_bot_s_words(audited, second, line):
    seen = {}
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(second) as after, _model(seen):
        _customer(language="en")
        sent = dispatch_message(_text("I want a refund, this is broken"))

    assert seen["told"] == [human.HANDED_OVER]
    assert _said(sent) == [line]
    assert _history() == [("user", "I want a refund, this is broken"), ("assistant", line)]
    assert audited == [("user", "I want a refund, this is broken"), ("assistant", line)]
    assert OWN_WORDS not in [content for _, content in audited]
    call = after.call_args
    assert call.args == ("engine", STARTED)
    assert call.kwargs["reason"] == "wants a refund"
    assert call.kwargs["messages"] == ["I want a refund, this is broken"]


def test_the_menu_goes_out_in_place_of_the_bot_s_words(audited):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(MENU), _model():
        _customer(language="zh")
        sent = dispatch_message(_text("东西坏了"))

    [payload] = sent
    assert payload == customer_texts.menu_message(PHONE, MENU_ROWS, "zh")
    filed = crm_events.outbound_body(payload)
    assert _history() == [("user", "东西坏了"), ("assistant", filed)]
    assert audited == [("user", "东西坏了"), ("assistant", filed)]


def test_the_tool_again_in_the_queue_is_told_it_is_still_queued(audited):
    with _on(ASSIGNING, answering.QUEUED), _asked(STILL_QUEUED), _after(NOT_AGAIN), _model():
        _customer(language="en")
        sent = dispatch_message(_text("is anyone there?"))

    assert _said(sent) == [customer_texts.STILL_QUEUED.en]
    assert _history() == [("user", "is anyone there?"), ("assistant", customer_texts.STILL_QUEUED.en)]
    assert OWN_WORDS not in [content for _, content in audited]


@pytest.mark.parametrize(
    "nothing",
    [
        intake.Answer(intake.GOING_ON, conversation_id=7, round_no=1),
        VOID,
        intake.Answer(intake.FAILED),
    ],
    ids=["a colleague has it", "void", "second step failed"],
)
def test_nothing_to_say_is_nothing_sent_and_the_message_kept(audited, nothing):
    first = nothing if nothing.outcome == intake.GOING_ON else STARTED
    with _on(ASSIGNING, answering.NO_ROUND, answering.QUEUED), _asked(first), _after(nothing), _model():
        _customer()
        sent = dispatch_message(_text("can someone call me"))

    assert sent == []
    assert _history() == [("user", "can someone call me")]
    assert audited == [("user", "can someone call me")]


def test_the_reminders_of_both_steps_go_after_the_line(reminded):
    order = []
    reminded.side_effect = lambda engine, claims: order.append(("remind", claims))

    def send(payload):
        order.append(("send", crm_events.outbound_body(payload)))
        return Mock(json=Mock(return_value={}))

    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(QUEUED), _model(), \
            patch.object(whatsapp, "send_typing_indicator"), patch.object(whatsapp, "send_raw", Mock(side_effect=send)):
        _customer(language="en")
        whatsapp_webhook._handle_incoming_message(_text("I want a refund"), {}, ASSIGNING)

    assert order == [("send", customer_texts.QUEUED.en), ("remind", (FIRST_CLAIM,)), ("remind", (CLAIM,))]


# --- the first step committed before the model goes on (D-27)


def test_the_round_is_committed_while_the_model_is_still_speaking_and_a_model_that_fails_still_gets_the_line():
    seen = {}
    ask = Mock(return_value=STARTED)
    after = Mock(return_value=QUEUED)

    def after_the_tool(_profile):
        # The first step is done; the second, the line's, waits for the model. A
        # process that stops here leaves a round waiting for its group, which the
        # loop puts in the default group on time.
        seen["asked"], seen["second"] = ask.called, after.called

    with _on(ASSIGNING, answering.NO_ROUND), _asked(ask), _after(after), \
            _model(after=after_the_tool, raises=RuntimeError("overloaded")):
        _customer(language="en")
        sent = dispatch_message(_text("I want a refund"))

    assert (seen["asked"], seen["second"]) == (True, False)
    assert _said(sent) == [customer_texts.QUEUED.en]
    assert _history() == [("user", "I want a refund"), ("assistant", customer_texts.QUEUED.en)]


def test_the_model_s_own_apology_after_the_tool_is_not_sent():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(ASSIGNED), \
            _model(words=llm.FALLBACK_REPLY.en):
        _customer(language="en")
        sent = dispatch_message(_text("I want a refund"))

    assert _said(sent) == [customer_texts.ASSIGNED.en]
    assert llm.FALLBACK_REPLY.en not in [content for _, content in _history()]


def test_the_record_is_on_file_before_the_first_step_commits():
    def ask(*args, **kwargs):
        on_file = user_store.get(PHONE)
        assert [(m.role, m.content) for m in on_file.history] == [("user", "我要退款")]
        assert on_file.language == "zh"
        return STARTED

    with _on(ASSIGNING, answering.NO_ROUND), _asked(Mock(side_effect=ask)) as asked, _after(QUEUED), _model():
        _customer()
        dispatch_message(_text("我要退款"))

    asked.assert_called_once()


# --- the first step did not happen, or the channel no longer assigns


def test_a_first_step_that_failed_is_answered_honestly_when_the_conversation_reads():
    seen = {}
    with _on(ASSIGNING, answering.NO_ROUND), _asked(intake.Answer(intake.FAILED)), _after(NOT_AGAIN), \
            _model(seen, words=REPLY):
        _customer(language="en")
        sent = dispatch_message(_text("please sort out my refund"))

    assert seen["told"] == [human.NO_ONE_TO_HAND_TO]
    assert _said(sent) == [REPLY]
    assert _history() == [("user", "please sort out my refund"), ("assistant", REPLY)]


def test_a_first_step_that_failed_is_not_answered_when_the_conversation_still_cannot_be_read():
    # Read for the menu, before the model, and then after it: unreadable.
    with _on(ASSIGNING, answering.NO_ROUND, answering.NO_ROUND, answering.UNREADABLE), \
            _asked(intake.Answer(intake.FAILED)), _model(words=REPLY):
        _customer()
        sent = dispatch_message(_text("please sort out my refund"))

    assert sent == []
    assert _history() == [("user", "please sort out my refund")]


def test_a_channel_switched_off_meanwhile_is_the_handovers_line_and_all():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(intake.Answer(intake.HANDOVER)), _after(NOT_AGAIN), \
            _model(words=OWN_WORDS):
        _customer(language="en")
        sent = dispatch_message(_text("please sort out my refund"))

    # `handover.begin` began a round on this turn's record, and the check is `begun_this_turn`'s.
    assert _said(sent) == [OWN_WORDS]
    assert _history() == [("user", "please sort out my refund"), ("assistant", OWN_WORDS)]


def test_a_channel_switched_off_meanwhile_keeps_a_message_filed_after_the_first_step():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(intake.Answer(intake.HANDOVER)), _after(NOT_AGAIN), \
            _model(words=OWN_WORDS, after=_meanwhile("the order is A123")):
        _customer(language="en", history=[("user", "hi"), ("assistant", "hello")])
        sent = dispatch_message(_text("please sort out my refund"))

    assert _said(sent) == [OWN_WORDS]
    assert _history() == [
        ("user", "hi"),
        ("assistant", "hello"),
        ("user", "please sort out my refund"),
        ("user", "the order is A123"),
        ("assistant", OWN_WORDS),
    ]


def test_a_channel_switched_off_meanwhile_and_menu_after_the_first_step_sends_nothing():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(intake.Answer(intake.HANDOVER)), _after(NOT_AGAIN), \
            _model(words=OWN_WORDS, after=_menu_sent_meanwhile):
        _customer(language="en")
        sent = dispatch_message(_text("please sort out my refund"))

    assert sent == []
    on_file = _on_file()
    assert (on_file.bot_id, on_file.history) == (None, [])


# --- the message that set the group, and the files


def test_the_tool_in_the_message_that_set_the_group_says_nothing_more():
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), \
            patch.object(intake, "answer_menu", Mock(return_value=QUEUED)), \
            _asked(STILL_QUEUED), _after(NOT_AGAIN), _model():
        _customer(language="zh")
        sent = dispatch_message(_text("售后"))

    assert _said(sent) == [customer_texts.QUEUED.zh]
    assert _history() == [("assistant", customer_texts.QUEUED.zh), ("user", "售后")]


def test_a_file_made_this_turn_goes_after_the_line_and_options_do_not():
    def made(_profile):
        outbox.add(outbox.Attachment("media-1", "invoice.pdf", "Your invoice"))
        outbox.add(outbox.Choices("Pick one", "Pick", "Options", [whatsapp.list_row("a", "A", "")]))

    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(QUEUED), _model(before=made):
        _customer(language="en")
        sent = dispatch_message(_text("send me the invoice please"))

    assert [payload["type"] for payload in sent] == ["text", "document"]
    assert _said(sent)[0] == customer_texts.QUEUED.en


def test_a_file_with_no_line_to_go_after_is_not_sent():
    def made(_profile):
        outbox.add(outbox.Attachment("media-1", "invoice.pdf", "Your invoice"))

    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(VOID), _model(before=made):
        _customer()
        sent = dispatch_message(_text("send me the invoice please"))

    assert sent == []


# --- the record, merged


def test_messages_filed_meanwhile_stay_and_this_one_is_filed_once():
    seen = {}
    after = Mock(side_effect=lambda *args, **kwargs: _meanwhile("and the order is A123")() or QUEUED)
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(after), \
            _model(seen, before=_meanwhile("it arrived broken")):
        _customer(language="en", history=[("user", "hi"), ("assistant", "hello")])
        sent = dispatch_message(_text("I want a refund"))

    assert _said(sent) == [customer_texts.QUEUED.en]
    assert _history() == [
        ("user", "hi"),
        ("assistant", "hello"),
        ("user", "it arrived broken"),
        ("user", "I want a refund"),
        ("user", "and the order is A123"),
        ("assistant", customer_texts.QUEUED.en),
    ]
    # The judging is given the record as merged: the message that came while the model thought among them.
    assert after.call_args.kwargs["messages"] == ["hi", "it arrived broken", "I want a refund"]


@pytest.mark.parametrize("handed_over", [False, True], ids=["the line sent instead", "switched off meanwhile"])
def test_the_calls_the_model_made_are_kept_with_what_the_customer_was_told(handed_over):
    """CHAT-130: the ticket it opened before asking for a person is still opened."""
    opened = ToolCall(id="tu_1", name="saas_create_ticket", input={"subject": "login"}, output="TCK-1")
    stand_in = _model().new.side_effect

    def get_reply(bot, profile, history, image=None, document=None, used=None):
        used.append(opened)
        return stand_in(bot, profile, history)

    first = intake.Answer(intake.HANDOVER) if handed_over else STARTED
    with _on(ASSIGNING, answering.NO_ROUND), _asked(first), _after(QUEUED), \
            patch.object(llm, "get_reply", Mock(side_effect=get_reply)):
        _customer(language="en")
        sent = dispatch_message(_text("open a ticket, I want my money back"))
        said = _on_file().history[-1]

    assert (said.role, said.content) == ("assistant", _said(sent)[0])
    assert said.tools == [opened]


def test_the_language_read_this_turn_is_kept():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(ASSIGNED), \
            _model(before=_meanwhile("还有")):
        _customer(language=None)
        sent = dispatch_message(_text("我要退款，东西坏了"))

    assert _said(sent) == [customer_texts.ASSIGNED.zh]
    assert _on_file().language == "zh"


def test_menu_sent_while_the_model_thought_begins_no_round_and_sends_nothing():
    seen = {}
    with _on(ASSIGNING, answering.NO_ROUND), _asked(Mock(side_effect=AssertionError("asked"))), \
            _after(NOT_AGAIN), _model(seen, before=_menu_sent_meanwhile):
        _customer(history=[("user", "an earlier question")])
        sent = dispatch_message(_text("please sort out my refund"))

    assert seen["told"] == [human.NO_ONE_TO_HAND_TO]
    assert sent == []
    on_file = _on_file()
    assert (on_file.bot_id, on_file.history) == (None, [])


def test_menu_sent_after_the_first_step_sends_no_line():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(QUEUED), _model(after=_menu_sent_meanwhile):
        _customer()
        sent = dispatch_message(_text("please sort out my refund"))

    assert sent == []
    on_file = _on_file()
    assert (on_file.bot_id, on_file.history) == (None, [])


def test_the_cart_of_an_order_placed_this_turn_stays_empty_and_what_another_message_kept_stays():
    def order_placed(profile):
        profile.profile["retail"]["cart"] = []
        profile.profile["retail"]["last_order"] = "SO-1"

    def address_kept_meanwhile(_profile):
        on_file = user_store.get(PHONE)
        on_file.profile["retail"]["address"] = "12 Jalan Ampang"
        user_store.save(on_file)

    def placed_then_meanwhile(profile):
        order_placed(profile)
        address_kept_meanwhile(profile)

    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(QUEUED), _model(before=placed_then_meanwhile):
        _customer(memory={"retail": {"cart": [{"sku": "H-1", "qty": 1}]}})
        dispatch_message(_text("place the order please"))

    assert _on_file().profile["retail"] == {"cart": [], "last_order": "SO-1", "address": "12 Jalan Ampang"}


# --- the AI stopped or failing twice in a row (DESIGN_AI_INTERFACE.md 4.3, CHAT-TASK-177)
#
# `llm.get_reply` as it is; only the model's loop stands in, failing or answering.


def _hub_error(code: str, status: int) -> anthropic.APIStatusError:
    body = {"type": "error", "error": {"type": "api_error", "code": code, "message": "no"}, "request_id": "req-1"}
    request = httpx.Request("POST", "http://ai-hub/anthropic/v1/messages")
    return anthropic.APIStatusError("no", response=httpx.Response(status, json=body, request=request), body=body)


BLOCKED = _hub_error("AI_SERVICE_BLOCKED", 403)
FAILED = _hub_error("AI_PROVIDER_UNAVAILABLE", 502)
A_COLLEAGUE_HAS_IT = intake.Answer(intake.GOING_ON, conversation_id=7, round_no=1)


def _loop(outcome, before=None):
    """The model's loop: `before(profile)`, then `outcome` raised if an error, else answered."""
    def loop(bot, model, system, messages, tools, used):
        if before is not None:
            before(local.customer())
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return patch.object(llm, "_reply_with_tools", Mock(side_effect=loop))


def _answering(text: str):
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text, citations=None)], stop_reason="end_turn")


@pytest.fixture
def hub():
    with patch.object(settings, "ai_hub_enabled", "true"):
        yield


def _marked():
    profile = user_store.get(PHONE)
    profile.ai_failed_in = profile.conversation_id
    user_store.save(profile)


@pytest.mark.parametrize("second", [ASSIGNED, QUEUED], ids=["to a colleague", "into the queue"])
def test_stopped_takes_both_steps_and_says_the_handed_line_once(hub, audited, second):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED) as ask, _after(second) as after, _loop(BLOCKED):
        _customer(language="en")
        sent = dispatch_message(_text("I want a refund, this is broken"))

    assert _said(sent) == [ai_failure.HANDED_LINE.en]
    assert _history() == [("user", "I want a refund, this is broken"), ("assistant", ai_failure.HANDED_LINE.en)]
    assert not any("keep asking me" in content for _, content in audited)
    assert ask.call_args.kwargs["via"] == rounds.VIA_TOOL
    assert after.call_args.kwargs["reason"] == ai_failure.BLOCKED_REASON
    assert _on_file().ai_failed_in == "conversation-69"


def test_stopped_and_no_category_sends_the_menu_and_the_handed_line_after_it_is_answered(hub):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(MENU), _loop(BLOCKED):
        _customer(language="zh")
        menu = dispatch_message(_text("东西坏了"))

    assert menu == [customer_texts.menu_message(PHONE, MENU_ROWS, "zh")]

    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), \
            patch.object(intake, "answer_menu", Mock(return_value=QUEUED)), \
            _asked(STILL_QUEUED), _after(NOT_AGAIN), _loop(BLOCKED):
        sent = dispatch_message(_text("售后"))

    assert _said(sent) == [ai_failure.HANDED_LINE.zh]
    assert customer_texts.QUEUED.zh not in [content for _, content in _history()]


def test_failing_again_in_the_queue_says_it_again_and_back_it_answers_and_clears_the_mark(hub):
    with _on(ASSIGNING, answering.QUEUED), _asked(STILL_QUEUED), _after(NOT_AGAIN), _loop(FAILED):
        _customer(language="en")
        _marked()
        again = dispatch_message(_text("is anyone there?"))

    assert _said(again) == [ai_failure.HANDED_LINE.en]

    with _on(ASSIGNING, answering.QUEUED), _asked(Mock(side_effect=AssertionError("asked"))), \
            _loop(_answering(REPLY)):
        back = dispatch_message(_text("what is the return policy?"))

    assert _said(back) == [REPLY]
    assert _on_file().ai_failed_in is None


def test_menu_while_the_model_thought_and_then_stopped_sends_nothing_and_begins_nothing(hub):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(Mock(side_effect=AssertionError("asked"))), \
            _after(NOT_AGAIN), _loop(BLOCKED, before=_menu_sent_meanwhile):
        _customer(language="en")
        sent = dispatch_message(_text("please sort out my refund"))

    assert sent == []
    on_file = _on_file()
    assert (on_file.bot_id, on_file.history) == (None, [])


def test_a_colleague_taking_it_meanwhile_and_failing_again_sends_nothing_and_keeps_both_messages(hub):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(A_COLLEAGUE_HAS_IT), _after(NOT_AGAIN), \
            _loop(FAILED, before=_meanwhile("the order is A123")):
        _customer(language="en")
        _marked()
        sent = dispatch_message(_text("please sort out my refund"))

    assert sent == []
    assert _history() == [("user", "the order is A123"), ("user", "please sort out my refund")]


def test_switched_off_a_stopped_model_is_the_apology_and_no_one_is_asked_for():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(Mock(side_effect=AssertionError("asked"))), _loop(BLOCKED):
        _customer(language="en")
        sent = dispatch_message(_text("please sort out my refund"))

    assert _said(sent) == [llm.FALLBACK_REPLY.en]
    assert _on_file().ai_failed_in is None
