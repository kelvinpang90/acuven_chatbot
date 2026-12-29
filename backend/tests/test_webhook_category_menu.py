"""The webhook on a channel that assigns: the category menu answered, its rows tapped, and asking for a person (CHAT-TASK-068).

DESIGN_WORKBENCH.md 0.4 sections 7.1 step 4, 7.4, 11 and W-11. A unit test
has no database, so the conversation is what `answering.read` is made to
answer, and CHAT-TASK-066's `intake.answer_menu`, `intake.ask` and
`intake.after_asking` are stand-ins giving the `Answer` each would; each is
tested against MySQL in its own module. The supervisors' reminders are a
stand-in for `followup.remind`.
"""
import dataclasses
import logging
from contextlib import contextmanager
from unittest.mock import Mock, patch

import pytest

from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, crm_events, handover, llm, whatsapp, whatsapp_media
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import realestate
from app.workbench import answering, customer_texts, followup, grouping, inbound, intake

PHONE = "60123450068"
REPLY = "We can exchange it within 14 days."

# A workbench channel that assigns.
ASSIGNING = resolve.ResolvedChannel(
    id=680,
    phone_number_id="3000000680",
    status="active",
    tenant_id=68,
    tenant_slug="tenant-68",
    tenant_status="active",
    app_id="1000000068",
    business_token="demo-token-680",
    app_secret="demo-secret-680",
    handover="workbench",
    reply_scope="everyone",
    assignment_enabled=True,
)
# A workbench channel that does not.
NOT_ASSIGNING = dataclasses.replace(ASSIGNING, id=681, phone_number_id="3000000681", assignment_enabled=False)

# A row of the category menu, as CHAT-TASK-055 numbers it.
CATEGORY_ROW = grouping.menu_row_id(5)
# What `followup.notify` claimed, as the webhook only passes it on.
CLAIM = "a claimed reminder"
FIRST_CLAIM = "the first step's claimed reminder"

_seq = iter(range(1, 1_000_000))


def _message(kind: str, block: dict) -> dict:
    return {"id": f"wamid.menu.{PHONE}.{next(_seq)}", "from": PHONE, "type": kind, kind: block}


def _text(body: str) -> dict:
    return _message("text", {"body": body})


def _tapped(row_id: str, title: str) -> dict:
    return _message("interactive", {"type": "list_reply", "list_reply": {"id": row_id, "title": title}})


def _customer(bot_id: str | None = "retail", language: str | None = None, history=()):
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = bot_id
    profile.language = language
    for role, content in history:
        profile.add_message(role, content)
    user_store.save(profile)
    return profile


def _on_file():
    """The customer's record on the assigning channel, which is where it is filed, read after the turn too."""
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


def _grouped(outcome: str) -> intake.Answer:
    if outcome == intake.ASSIGNED:
        return intake.Answer(intake.ASSIGNED, intake.SAY_ASSIGNED, conversation_id=7, round_no=1)
    return intake.Answer(intake.QUEUED, intake.SAY_QUEUED, True, claims=(CLAIM,), conversation_id=7, round_no=1)


VOID = intake.Answer(intake.VOID, None, True, conversation_id=7, round_no=1)


def _menu_answered(answer: intake.Answer):
    return patch.object(intake, "answer_menu", Mock(return_value=answer))


def _model(seen: dict | None = None):
    """`llm.get_reply`, standing in: the history it was given, kept in `seen`."""

    def reply(bot, profile, history, image=None, document=None, used=None):
        if seen is not None:
            seen["history"] = [(m.role, m.content) for m in history]
        return REPLY

    return patch.object(llm, "get_reply", Mock(side_effect=reply))


@pytest.fixture(autouse=True)
def _moment_moved():
    """`store.message_at`, standing in."""
    with patch.object(conversation_store, "message_at"):
        yield


@pytest.fixture(autouse=True)
def engine():
    """The runtime engine, as a name: everything that would use it stands in."""
    with patch.object(tenancy_db, "runtime_engine", return_value="engine"):
        yield "engine"


@pytest.fixture(autouse=True)
def reminded():
    """`followup.remind`, standing in."""
    with patch.object(followup, "remind") as remind:
        yield remind


@pytest.fixture
def ended():
    """`inbound.end_round`, standing in, ending a round."""
    with patch.object(inbound, "end_round", return_value=inbound.Result(inbound.CHANGED)) as end_round:
        yield end_round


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


# --- the menu answered: each kind of message sets the group, its line first


def test_a_text_that_goes_to_a_colleague_is_told_so_and_only_recorded():
    with _on(ASSIGNING, answering.MENU_OUT, answering.ASSIGNED), \
            _menu_answered(_grouped(intake.ASSIGNED)) as answered, _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("我要退货"))

    assert _said(sent) == [customer_texts.ASSIGNED.zh]
    get_reply.assert_not_called()
    call = answered.call_args
    assert call.args == ("engine",)
    assert (call.kwargs["tenant_id"], call.kwargs["channel_id"]) == (ASSIGNING.tenant_id, ASSIGNING.id)
    assert call.kwargs["customer_ref"] == PHONE
    assert call.kwargs["text"] == "我要退货"
    assert "row_id" not in call.kwargs
    # The line ahead of the message it answers, in the history and the audit log alike.
    assert _history() == [("assistant", customer_texts.ASSIGNED.zh), ("user", "我要退货")]


def test_a_text_that_goes_into_the_queue_is_told_so_and_then_answered(audited):
    seen = {}
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), \
            _menu_answered(_grouped(intake.QUEUED)), _model(seen) as get_reply:
        _customer()
        sent = dispatch_message(_text("I want to return it"))

    assert _said(sent) == [customer_texts.QUEUED.en, REPLY]
    get_reply.assert_called_once()
    # The model is given a history that ends with the customer, the line before them.
    assert seen["history"][-2:] == [("assistant", customer_texts.QUEUED.en), ("user", "I want to return it")]
    assert audited[:2] == [("assistant", customer_texts.QUEUED.en), ("user", "I want to return it")]


def test_the_language_is_read_from_the_message_before_the_line_is_picked():
    with _on(ASSIGNING, answering.MENU_OUT, answering.ASSIGNED), _menu_answered(_grouped(intake.ASSIGNED)):
        _customer(language="en")
        sent = dispatch_message(_text("saya nak tukar barang"))

    assert _said(sent) == [customer_texts.ASSIGNED.ms]
    assert _on_file().language == "ms"


def test_the_record_is_saved_before_the_menus_answer_is_asked_for():
    def answer_menu(*args, **kwargs):
        on_file = user_store.get(PHONE)
        assert on_file is not None and on_file.language == "zh"
        return _grouped(intake.ASSIGNED)

    with _on(ASSIGNING, answering.MENU_OUT, answering.ASSIGNED), \
            patch.object(intake, "answer_menu", Mock(side_effect=answer_menu)) as answered:
        _customer()
        dispatch_message(_text("售后"))

    answered.assert_called_once()


def test_a_voice_note_is_given_by_its_transcript():
    with _on(ASSIGNING, answering.MENU_OUT, answering.ASSIGNED), \
            _menu_answered(_grouped(intake.ASSIGNED)) as answered, \
            patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value="nak tanya pasal bayaran"):
        _customer()
        sent = dispatch_message(_message("audio", {"id": "media-voice"}))

    assert answered.call_args.kwargs["text"] == "nak tanya pasal bayaran"
    assert _said(sent) == [customer_texts.ASSIGNED.ms]
    assert _history() == [("assistant", customer_texts.ASSIGNED.ms), ("user", "nak tanya pasal bayaran")]


@pytest.mark.parametrize(("caption", "given"), [("这个坏了", "这个坏了"), (None, None)], ids=["caption", "none"])
def test_a_photo_is_given_by_its_caption_and_downloaded_once(caption, given):
    block = {"id": "media-img", "mime_type": "image/jpeg"}
    if caption is not None:
        block["caption"] = caption
    media = whatsapp_media.Media(content=b"\xff\xd8\xff-pretend-jpeg", mime_type="image/jpeg")
    with _on(ASSIGNING, answering.MENU_OUT, answering.ASSIGNED), \
            _menu_answered(_grouped(intake.ASSIGNED)) as answered, \
            patch.object(whatsapp_media, "fetch_media", return_value=media) as fetched:
        _customer(language="zh")
        sent = dispatch_message(_message("image", block))

    assert answered.call_args.kwargs["text"] == given
    fetched.assert_called_once()
    assert _said(sent) == [customer_texts.ASSIGNED.zh]
    assert _history()[0] == ("assistant", customer_texts.ASSIGNED.zh)


def test_a_tapped_row_of_the_menu_is_given_as_the_row_and_answered_as_the_category_said():
    seen = {}
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), \
            _menu_answered(_grouped(intake.QUEUED)) as answered, _model(seen):
        _customer(language="ms")
        sent = dispatch_message(_tapped(CATEGORY_ROW, "售后"))

    call = answered.call_args
    assert (call.kwargs["row_id"], call.kwargs["row_title"]) == (CATEGORY_ROW, "售后")
    assert "text" not in call.kwargs
    # The record's language, not the category's name.
    assert _said(sent) == [customer_texts.QUEUED.ms, REPLY]
    assert _on_file().language == "ms"
    assert seen["history"][-1] == ("user", "售后")


def test_a_sticker_is_given_no_words_and_only_the_line_is_on_file():
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), _menu_answered(_grouped(intake.QUEUED)) as answered:
        _customer(language="en")
        sent = dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert answered.call_args.kwargs["text"] is None
    assert _said(sent) == [customer_texts.QUEUED.en, whatsapp_webhook.UNSUPPORTED_TYPE_MESSAGE.en]
    assert _history() == [("assistant", customer_texts.QUEUED.en)]


def test_a_form_is_given_no_words_and_its_booking_is_still_kept():
    with _on(ASSIGNING, answering.MENU_OUT, answering.ASSIGNED), \
            _menu_answered(_grouped(intake.ASSIGNED)) as answered, \
            patch.object(realestate, "book_from_form", Mock(return_value="booked")) as booked:
        _customer(language="en")
        sent = dispatch_message(_message("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}}))

    assert answered.call_args.kwargs["text"] is None
    booked.assert_called_once()
    assert _said(sent) == [customer_texts.ASSIGNED.en]


def test_the_queue_s_reminders_are_kept_for_after_the_replies(reminded):
    # The first reading is for the typing indicator.
    with _on(ASSIGNING, answering.MENU_OUT, answering.MENU_OUT, answering.QUEUED), \
            _menu_answered(_grouped(intake.QUEUED)), _model(), \
            patch.object(whatsapp, "send_typing_indicator"), \
            patch.object(whatsapp, "send_raw", Mock(return_value=Mock(json=Mock(return_value={})))):
        _customer()
        whatsapp_webhook._handle_incoming_message(_text("I want to return it"), {}, ASSIGNING)

    reminded.assert_called_once_with("engine", (CLAIM,))


def test_a_menu_out_with_the_answer_failed_goes_on_as_the_message_would():
    with _on(ASSIGNING, answering.MENU_OUT), _menu_answered(intake.Answer(intake.FAILED)), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("I want to return it"))

    assert sent == []
    get_reply.assert_not_called()
    assert _history() == [("user", "I want to return it")]


def test_the_menu_not_out_is_not_answered_from_it():
    with _on(ASSIGNING, answering.QUEUED), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("asked")), _model():
        _customer()
        sent = dispatch_message(_text("I want to return it"))

    assert _said(sent) == [REPLY]


# --- what does not answer the menu


@pytest.mark.parametrize("words", ["menu", " MENU ", "菜单"])
def test_menu_typed_while_the_menu_is_out_is_menu(ended, words):
    with _on(ASSIGNING, answering.MENU_OUT), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("taken as the menu's answer")):
        _customer()
        sent = dispatch_message(_text(words))

    assert len(sent) == 1 and sent[0]["interactive"]["type"] == "list"
    ended.assert_called_once()


def test_menu_said_while_the_menu_is_out_is_menu(ended):
    with _on(ASSIGNING, answering.MENU_OUT), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("taken as the menu's answer")), \
            patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value="Menu"):
        _customer()
        dispatch_message(_message("audio", {"id": "media-voice"}))

    ended.assert_called_once()


def test_menu_typed_is_menu_even_where_a_category_is_called_that(ended):
    """Whatever the categories are: `answer_menu` is never asked, so a category named 菜单 cannot catch it."""
    with _on(ASSIGNING, answering.MENU_OUT), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("taken as the menu's answer")):
        _customer()
        dispatch_message(_text("菜单"))

    ended.assert_called_once()


def test_a_category_row_called_menu_is_the_category(ended):
    seen = {}
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), \
            _menu_answered(_grouped(intake.QUEUED)) as answered, _model(seen):
        _customer(language="zh")
        sent = dispatch_message(_tapped(CATEGORY_ROW, "菜单"))

    ended.assert_not_called()
    assert answered.call_args.kwargs["row_id"] == CATEGORY_ROW
    assert _said(sent) == [customer_texts.QUEUED.zh, REPLY]
    assert seen["history"][-1] == ("user", "菜单")
    assert _on_file().bot_id == "retail"


def test_a_category_row_tapped_after_the_menu_ran_out_is_answered_as_the_category_said(ended):
    seen = {}
    with _on(ASSIGNING, answering.QUEUED), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("taken as the menu's answer")), \
            _model(seen) as get_reply:
        _customer(language="en")
        sent = dispatch_message(_tapped(CATEGORY_ROW, "菜单"))

    ended.assert_not_called()
    get_reply.assert_called_once()
    assert _said(sent) == [REPLY]
    assert seen["history"][-1] == ("user", "菜单")
    # Not a demo picked, and the language is the record's.
    assert (_on_file().bot_id, _on_file().language) == ("retail", "en")


def test_a_category_row_tapped_with_a_colleague_on_it_is_only_recorded():
    with _on(ASSIGNING, answering.ASSIGNED), _model() as get_reply:
        _customer()
        sent = dispatch_message(_tapped(CATEGORY_ROW, "售后"))

    assert sent == []
    get_reply.assert_not_called()
    assert _history() == [("user", "售后")]


def test_a_customer_over_the_cap_does_not_answer_the_menu():
    with _on(ASSIGNING, answering.MENU_OUT), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("taken as the menu's answer")), \
            patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        _customer()
        sent = dispatch_message(_text("售后"))

    assert sent == []


@pytest.mark.parametrize(("bot_id", "demo_menu"), [("retail", False), (None, True)], ids=["chosen", "not chosen"])
def test_an_old_category_row_on_a_channel_that_does_not_assign_is_as_it_was(bot_id, demo_menu):
    with resolve.serving(NOT_ASSIGNING), \
            patch.object(answering, "read", side_effect=AssertionError("the assignment was read")), \
            patch.object(intake, "answer_menu", side_effect=AssertionError("taken as the menu's answer")), \
            patch.object(handover, "active", return_value=False), _model() as get_reply:
        _customer(bot_id=bot_id)
        sent = dispatch_message(_tapped(CATEGORY_ROW, "售后"))

    get_reply.assert_not_called()
    if demo_menu:
        assert len(sent) == 1 and sent[0]["interactive"]["type"] == "list"
    else:
        assert sent == []


# --- asking for a person in the message that answers the menu


def test_asking_for_a_person_in_the_message_that_set_the_group_is_only_the_line():
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), _menu_answered(_grouped(intake.QUEUED)), \
            patch.object(intake, "ask", side_effect=AssertionError("asked again")), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("售后，转人工"))

    assert _said(sent) == [customer_texts.QUEUED.zh]
    get_reply.assert_not_called()
    assert _history() == [("assistant", customer_texts.QUEUED.zh), ("user", "售后，转人工")]


def test_asking_for_a_person_in_a_void_answer_is_answered_as_the_conversation_stands():
    with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), _menu_answered(VOID), \
            patch.object(intake, "ask", side_effect=AssertionError("asked again")), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("售后，转人工"))

    # Nothing said for the void, no 仍在排队: the bot answers, as in the queue it does.
    assert _said(sent) == [REPLY]
    get_reply.assert_called_once()


# --- asking for a person in words


def _asked(answer: intake.Answer | Mock):
    return patch.object(intake, "ask", answer if isinstance(answer, Mock) else Mock(return_value=answer))


def _after(answer: intake.Answer | Mock):
    return patch.object(intake, "after_asking", answer if isinstance(answer, Mock) else Mock(return_value=answer))


STARTED = intake.Answer(intake.STARTED, conversation_id=7, round_no=1, claims=(FIRST_CLAIM,))
NOT_AGAIN = Mock(side_effect=AssertionError("the second step was taken"))


def test_asking_for_a_person_is_told_the_queues_line_in_place_of_the_handovers(audited):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED) as ask, _after(_grouped(intake.QUEUED)) as after, \
            patch.object(handover, "begin", side_effect=AssertionError("the handover's")), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    assert _said(sent) == [customer_texts.QUEUED.zh]
    get_reply.assert_not_called()
    call = ask.call_args
    assert call.args == ("engine",)
    assert (call.kwargs["tenant_id"], call.kwargs["channel_id"]) == (ASSIGNING.tenant_id, ASSIGNING.id)
    assert call.kwargs["customer_ref"] == PHONE
    assert after.call_args.args == ("engine", STARTED)
    assert _history() == [("user", "我要转人工"), ("assistant", customer_texts.QUEUED.zh)]
    assert audited == [("user", "我要转人工"), ("assistant", customer_texts.QUEUED.zh)]


def test_asking_for_a_person_is_told_a_colleague_has_it():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(_grouped(intake.ASSIGNED)):
        _customer()
        sent = dispatch_message(_text("can I talk to a real person"))

    assert _said(sent) == [customer_texts.ASSIGNED.en]


def test_asking_for_a_person_with_the_category_unclear_is_sent_the_menu_and_it_is_filed_as_sent(audited):
    menu = (grouping.MenuRow(CATEGORY_ROW, "售后", 5), grouping.MenuRow(grouping.menu_row_id(6), "销售", 6))
    shown = intake.Answer(intake.MENU, intake.SAY_MENU, menu=menu, conversation_id=7, round_no=1)
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(shown):
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    [payload] = sent
    assert payload == customer_texts.menu_message(PHONE, menu, "zh")
    filed = crm_events.outbound_body(payload)
    assert _history()[-1] == ("assistant", filed)
    assert audited[-1] == ("assistant", filed)


def test_the_judging_is_given_the_customers_own_last_six_messages_this_one_among_them():
    earlier = []
    for number in range(1, 8):
        earlier += [("user", f"question {number}"), ("assistant", f"answer {number}")]
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(_grouped(intake.QUEUED)) as after:
        _customer(history=earlier)
        dispatch_message(_text("I want to speak to a human"))

    assert after.call_args.kwargs["messages"] == [
        "question 3", "question 4", "question 5", "question 6", "question 7", "I want to speak to a human"
    ]


def test_a_new_customer_s_language_and_conversation_are_on_file_before_the_round_begins():
    def ask(*args, **kwargs):
        on_file = user_store.get(PHONE)
        assert on_file is not None
        assert on_file.language == "zh"
        assert on_file.conversation_id
        assert [(m.role, m.content) for m in on_file.history] == [("user", "我要人工客服")]
        return STARTED

    with _on(ASSIGNING, answering.NO_ROUND), _asked(Mock(side_effect=ask)) as asked, \
            _after(_grouped(intake.QUEUED)):
        sent = dispatch_message(_text("我要人工客服"))
        on_file = user_store.get(PHONE)

    asked.assert_called_once()
    assert _said(sent) == [customer_texts.QUEUED.zh]
    assert on_file.language == "zh" and on_file.conversation_id
    assert [(m.role, m.content) for m in on_file.history] == [
        ("user", "我要人工客服"), ("assistant", customer_texts.QUEUED.zh)
    ]


def test_a_message_while_the_category_is_judged_is_only_recorded_and_stays_on_file():
    state = {"now": answering.NO_ROUND}
    read = Mock(side_effect=lambda *args, **kwargs: _reading(state["now"]))
    inner = {}

    def ask(*args, **kwargs):
        state["now"] = answering.JUDGING
        return STARTED

    def after_asking(*args, **kwargs):
        # Another message, on another thread, while the model is asked.
        inner["sent"] = dispatch_message(_text("还有，订单号是 A123"))
        state["now"] = answering.QUEUED
        return _grouped(intake.QUEUED)

    with resolve.serving(ASSIGNING), patch.object(answering, "read", read), \
            _asked(Mock(side_effect=ask)), _after(Mock(side_effect=after_asking)), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    assert inner["sent"] == []
    get_reply.assert_not_called()
    assert _said(sent) == [customer_texts.QUEUED.zh]
    assert _history() == [
        ("user", "我要转人工"), ("user", "还有，订单号是 A123"), ("assistant", customer_texts.QUEUED.zh)
    ]


def test_asking_again_in_the_queue_is_only_told_it_is_still_queued():
    still = intake.Answer(intake.GOING_ON, intake.SAY_STILL_QUEUED, conversation_id=7, round_no=1)
    with _on(ASSIGNING, answering.QUEUED), _asked(still), _after(NOT_AGAIN), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("can I talk to a real person"))

    assert _said(sent) == [customer_texts.STILL_QUEUED.en]
    get_reply.assert_not_called()
    assert _history() == [("user", "can I talk to a real person"), ("assistant", customer_texts.STILL_QUEUED.en)]


@pytest.mark.parametrize("which", [answering.ASSIGNED, answering.HELD, answering.JUDGING])
def test_asking_with_a_colleague_on_it_says_nothing_and_is_only_recorded(which):
    going_on = intake.Answer(intake.GOING_ON, conversation_id=7, round_no=1)
    with _on(ASSIGNING, which), _asked(going_on) as ask, _after(NOT_AGAIN), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    assert sent == []
    ask.assert_called_once()
    get_reply.assert_not_called()
    assert _history() == [("user", "我要转人工")]


def test_a_round_ended_while_judging_only_records_the_message():
    ended_meanwhile = intake.Answer(intake.VOID, None, False, conversation_id=7, round_no=1)
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(ended_meanwhile), _model() as get_reply:
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    assert sent == []
    get_reply.assert_not_called()
    assert _history() == [("user", "我要转人工")]


def test_a_void_second_step_in_the_queue_is_answered_with_the_message_once_and_last():
    seen = {}

    def after_asking(*args, **kwargs):
        meanwhile = user_store.get(PHONE)
        meanwhile.add_message("user", "the order number is A123")
        user_store.save(meanwhile)
        return VOID

    with _on(ASSIGNING, answering.NO_ROUND, answering.QUEUED), _asked(STARTED), \
            _after(Mock(side_effect=after_asking)), _model(seen) as get_reply:
        _customer()
        sent = dispatch_message(_text("I want to speak to a human"))

    get_reply.assert_called_once()
    assert _said(sent) == [REPLY]
    assert seen["history"] == [("user", "the order number is A123"), ("user", "I want to speak to a human")]
    assert _history() == [
        ("user", "the order number is A123"), ("user", "I want to speak to a human"), ("assistant", REPLY)
    ]


def test_asking_on_a_channel_switched_off_meanwhile_is_the_handovers():
    with _on(ASSIGNING, answering.NO_ROUND), _asked(intake.Answer(intake.HANDOVER)), _after(NOT_AGAIN), \
            patch.object(handover, "active", return_value=False), patch.object(handover, "begin") as begin:
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    begin.assert_called_once()
    assert _said(sent) == [handover.HANDED_OVER_MESSAGE.zh]
    assert _history() == [("user", "我要转人工"), ("assistant", handover.HANDED_OVER_MESSAGE.zh)]


def test_asking_on_a_channel_that_does_not_assign_is_the_handovers():
    with resolve.serving(NOT_ASSIGNING), _asked(Mock(side_effect=AssertionError("the assignment's"))), \
            patch.object(handover, "active", return_value=False), patch.object(handover, "begin") as begin:
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    begin.assert_called_once()
    assert _said(sent) == [handover.HANDED_OVER_MESSAGE.zh]


def test_asking_with_no_database_says_nothing_and_keeps_the_message():
    with resolve.serving(ASSIGNING), \
            patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError("MYSQL_URL must be set")), \
            _asked(Mock(side_effect=AssertionError("asked"))):
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    assert sent == []
    assert _history() == [("user", "我要转人工")]


# --- the supervisors' WhatsApp, after the replies


def _send_in_order(order: list, fails: bool = False) -> Mock:
    def send(payload):
        order.append(("send", crm_events.outbound_body(payload)))
        if fails:
            raise whatsapp.WhatsAppSendError("refused")
        return Mock(json=Mock(return_value={}))

    return Mock(side_effect=send)


@pytest.mark.parametrize("fails", [False, True], ids=["sent", "refused"])
def test_the_reminders_go_after_the_replies_sent_or_not(reminded, fails):
    order = []
    reminded.side_effect = lambda engine, claims: order.append(("remind", engine, claims))
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(_grouped(intake.QUEUED)), \
            patch.object(whatsapp, "send_typing_indicator"), patch.object(whatsapp, "send_raw", _send_in_order(order, fails)):
        _customer()
        whatsapp_webhook._handle_incoming_message(_text("我要转人工"), {}, ASSIGNING)

    assert order == [
        ("send", customer_texts.QUEUED.zh),
        ("remind", "engine", (FIRST_CLAIM,)),
        ("remind", "engine", (CLAIM,)),
    ]


def test_dispatch_message_called_on_its_own_sends_no_reminder(reminded):
    with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(_grouped(intake.QUEUED)):
        _customer()
        sent = dispatch_message(_text("我要转人工"))

    assert _said(sent) == [customer_texts.QUEUED.zh]
    reminded.assert_not_called()


# --- what the new lines of log say


def test_the_new_lines_of_log_name_neither_the_customer_nor_their_words(caplog):
    with caplog.at_level(logging.INFO, logger=whatsapp_webhook.logger.name):
        with _on(ASSIGNING, answering.NO_ROUND), _asked(STARTED), _after(_grouped(intake.QUEUED)):
            _customer()
            dispatch_message(_text("我要转人工"))
        with _on(ASSIGNING, answering.MENU_OUT, answering.QUEUED), _menu_answered(_grouped(intake.QUEUED)), _model():
            dispatch_message(_text("售后，转人工"))

    lines = [record.getMessage() for record in caplog.records if "on channel" in record.getMessage()]
    assert len(lines) >= 3
    for line in lines:
        assert PHONE not in line
        assert "转人工" not in line
        assert "售后" not in line
