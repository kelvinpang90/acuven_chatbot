"""The webhook on a channel that assigns: when the bot keeps quiet, the last message's moment, and `menu` (CHAT-TASK-067).

DESIGN_WORKBENCH.md 0.4 sections 6.1, 6.3, 7.4 and W-11. A unit test has no
database, so the conversation is what `answering.read` is made to answer, the
round is ended by a stand-in for `inbound.end_round`, and the last message's
moment by one for `store.message_at`; each is tested against MySQL in its own
module. Where nothing stands in, the database cannot be reached, as it cannot
under pytest: that is the conversation that cannot be read.
"""
import dataclasses
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest

from app.channels import echo
from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, handover, llm, whatsapp
from app.services.language import Localized
from app.services.user_store import user_store
from app.session_store import ToolCall, session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import realestate
from app.workbench import answering, inbound

PHONE = "60123450067"
REPLY = "We deliver anywhere in the Klang Valley."

# A workbench channel that assigns.
ASSIGNING = resolve.ResolvedChannel(
    id=670,
    phone_number_id="3000000670",
    status="active",
    tenant_id=67,
    tenant_slug="tenant-67",
    tenant_status="active",
    app_id="1000000067",
    business_token="demo-token-670",
    app_secret="demo-secret-670",
    handover="workbench",
    reply_scope="everyone",
    assignment_enabled=True,
)
# A workbench channel that does not.
NOT_ASSIGNING = dataclasses.replace(ASSIGNING, id=671, phone_number_id="3000000671", assignment_enabled=False)
# A channel that hands over to the phone App: not the workbench's.
PHONE_APP = dataclasses.replace(
    ASSIGNING, id=672, phone_number_id="3000000672", handover="phone_app", assignment_enabled=False
)

_seq = iter(range(1, 1_000_000))


def _message(kind: str = "text", block: dict | None = None) -> dict:
    block = {"body": "do you deliver?"} if block is None and kind == "text" else (block or {})
    return {"id": f"wamid.assign.{PHONE}.{next(_seq)}", "from": PHONE, "type": kind, kind: block}


def _text(body: str) -> dict:
    return _message("text", {"body": body})


def _customer(bot_id: str | None = "retail"):
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = bot_id
    user_store.save(profile)
    return profile


def _reading(which: str) -> answering.Reading:
    if which == answering.UNREADABLE:
        return answering.Reading(which)
    return answering.Reading(which, conversation_id=7, round_no=1, round_origin="customer")


def _situated(*which: str) -> Mock:
    """`answering.read` answering `which`, the last one for every read after."""
    readings = [_reading(each) for each in which]
    return Mock(side_effect=lambda *args, **kwargs: readings.pop(0) if len(readings) > 1 else readings[0])


@pytest.fixture(autouse=True)
def messaged():
    """`store.message_at`, standing in: what it was called with."""
    with patch.object(conversation_store, "message_at") as message_at:
        yield message_at


@pytest.fixture
def ended():
    """`inbound.end_round`, standing in, ending a round; the database engine never built."""
    with patch.object(inbound, "end_round", return_value=inbound.Result(inbound.CHANGED)) as end_round, \
            patch.object(tenancy_db, "runtime_engine", return_value="engine"):
        yield end_round


@contextmanager
def _on(channel, which: str, *more: str):
    """A turn on `channel`, the conversation read as `which`, then as each of `more`; the stand-in for `read`."""
    read = _situated(which, *more)
    with resolve.serving(channel), patch.object(answering, "read", read):
        yield read


def _no_database():
    """No engine can be built, as under pytest without MYSQL_URL; said outright, so no engine left behind is used."""
    return patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError("MYSQL_URL must be set"))


def _is_the_demo_menu(sent: list[dict]) -> bool:
    return len(sent) == 1 and sent[0]["type"] == "interactive" and sent[0]["interactive"]["type"] == "list"


# --- R-9.9, on the text path: every row of 6.1 but the menu's


@pytest.mark.parametrize(
    ("which", "answered"),
    [
        (answering.NO_ROUND, True),
        (answering.QUEUED, True),
        (answering.JUDGING, False),
        (answering.ASSIGNED, False),
        (answering.HELD, False),
        (answering.UNREADABLE, False),
    ],
)
def test_the_bot_answers_by_the_row_of_6_1(which, answered):
    with _on(ASSIGNING, which) as read, patch.object(llm, "get_reply", return_value=REPLY) as get_reply:
        _customer()
        sent = dispatch_message(_text("do you deliver?"))
        history = [m.content for m in user_store.get(PHONE).history]

    assert bool(sent) is answered
    assert get_reply.called is answered
    # Asked by the customer's reference, on the channel of the turn.
    assert read.call_args.args[:2] == (ASSIGNING.id, PHONE)
    # Answered or not, what they said is on file.
    assert "do you deliver?" in history


def test_a_conversation_that_cannot_be_read_is_not_answered():
    """Nothing stands in for the reading: the database cannot be reached, and the bot says nothing (D-1)."""
    with resolve.serving(ASSIGNING), _no_database(), \
            patch.object(llm, "get_reply", return_value=REPLY) as get_reply:
        _customer()
        sent = dispatch_message(_text("hello?"))

    assert sent == []
    get_reply.assert_not_called()


def test_a_stranger_who_cannot_be_read_is_not_shown_the_menu():
    with resolve.serving(ASSIGNING), _no_database():
        sent = dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert sent == []


# --- the seven places, each in the queue and assigned


QUEUED_OR_ASSIGNED = [(answering.QUEUED, True), (answering.ASSIGNED, False)]


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_the_text_path(which, answered):
    with _on(ASSIGNING, which), patch.object(llm, "get_reply", return_value=REPLY) as get_reply:
        _customer()
        sent = dispatch_message(_text("how much are they?"))

    assert (sent != []) is answered
    assert get_reply.called is answered


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_an_unsupported_message(which, answered):
    with _on(ASSIGNING, which):
        _customer()
        sent = dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert (sent != []) is answered


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_a_canned_apology(which, answered):
    with _on(ASSIGNING, which), patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        _customer()
        sent = dispatch_message(_text("hello?"))

    assert (sent != []) is answered


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_a_tapped_list_row(which, answered):
    with _on(ASSIGNING, which):
        _customer(bot_id=None)
        sent = dispatch_message(
            _message("interactive", {"type": "list_reply", "list_reply": {"id": "retail", "title": "Retail"}})
        )

    assert (sent != []) is answered


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_a_submitted_form(which, answered):
    with _on(ASSIGNING, which), \
            patch.object(realestate, "book_from_form", Mock(return_value="booked")) as booked, \
            patch.object(llm, "get_reply", return_value=REPLY) as get_reply:
        _customer()
        sent = dispatch_message(_message("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}}))

    assert (sent != []) is answered
    assert get_reply.called is answered
    booked.assert_called_once()


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_the_check_after_the_model_answers(which, answered):
    """In the queue before the model was asked, and as given by the time it answered."""
    with _on(ASSIGNING, answering.QUEUED, which) as read, patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        sent = dispatch_message(_text("can you do it or not"))
        history = [m.content for m in user_store.get(PHONE).history]

    assert read.call_count == 2
    assert (sent != []) is answered
    assert (REPLY in history) is answered
    assert "can you do it or not" in history


@pytest.mark.parametrize(
    ("which", "answered"),
    [
        (answering.NO_ROUND, True),
        (answering.JUDGING, False),
        (answering.MENU_OUT, False),
        (answering.HELD, False),
        (answering.UNREADABLE, False),
    ],
)
def test_the_check_after_the_model_answers_reads_6_1_again(which, answered):
    """CHAT-TASK-069: assigned, held or waiting for its group by the time the model answered -- another
    message may have done it -- the answer is not sent and only the customer's message kept."""
    with _on(ASSIGNING, answering.QUEUED, which), patch.object(llm, "get_reply", return_value=REPLY), \
            patch.object(handover, "begun_this_turn", side_effect=AssertionError("asked the handover")):
        _customer()
        sent = dispatch_message(_text("can you do it or not"))
        history = [m.content for m in user_store.get(PHONE).history]

    assert (sent != []) is answered
    assert history == (["can you do it or not", REPLY] if answered else ["can you do it or not"])


# --- the record saved once the model has answered: merged (CHAT-TASK-069)


def _thinking(meanwhile=None, in_hand=None, reply: str = REPLY) -> Mock:
    """`llm.get_reply`, standing in: `in_hand` done to the turn's record, `meanwhile` by another thread."""

    def get_reply(bot, profile, history, image=None, document=None, used=None):
        if in_hand is not None:
            in_hand(profile)
        if meanwhile is not None:
            on_file = user_store.get(PHONE)
            meanwhile(on_file)
            user_store.save(on_file)
        return reply

    return patch.object(llm, "get_reply", Mock(side_effect=get_reply))


def test_a_message_filed_while_the_model_thought_stays_and_this_one_is_filed_once():
    with _on(ASSIGNING, answering.QUEUED), \
            _thinking(meanwhile=lambda on_file: on_file.add_message("user", "and it is the blue one")):
        profile = _customer()
        profile.add_message("user", "hi")
        user_store.save(profile)
        sent = dispatch_message(_text("我要换货"))
        after = user_store.get(PHONE)

    assert sent != []
    assert [(m.role, m.content) for m in after.history] == [
        ("user", "hi"), ("user", "and it is the blue one"), ("user", "我要换货"), ("assistant", REPLY)
    ]
    # Read from this message, and kept over the record read again.
    assert after.language == "zh"


def test_the_calls_behind_an_answer_are_merged_in_with_it():
    """CHAT-130: the merge is a save of its own, so it must carry them too."""
    looked_up = ToolCall(id="tu_1", name="erp_check_stock", input={"sku": "H-1"}, output="12 left")

    def get_reply(bot, profile, history, image=None, document=None, used=None):
        on_file = user_store.get(PHONE)
        on_file.add_message("user", "and it is the blue one")
        user_store.save(on_file)
        used.append(looked_up)
        return REPLY

    with _on(ASSIGNING, answering.QUEUED), patch.object(llm, "get_reply", Mock(side_effect=get_reply)):
        _customer()
        dispatch_message(_text("any helmets?"))
        after = user_store.get(PHONE)

    assert [(m.content, m.tools) for m in after.history] == [
        ("and it is the blue one", []), ("any helmets?", []), (REPLY, [looked_up])
    ]


# The two below: without the mark the next turn is not told the picture was
# seen, and the bot takes its answer back.


def test_an_answer_to_a_photo_is_filed_as_one():
    def get_reply(bot, profile, history, image=None, document=None, used=None):
        history[-1].photo_read = True
        return REPLY

    with _on(ASSIGNING, answering.QUEUED), patch.object(llm, "get_reply", Mock(side_effect=get_reply)):
        _customer()
        dispatch_message(_text("what is this?"))
        after = user_store.get(PHONE)

    assert [(m.content, m.photo_read) for m in after.history] == [("what is this?", False), (REPLY, True)]


def test_an_answer_to_a_photo_is_filed_as_one_when_the_channel_was_switched_off_meanwhile():
    sender = whatsapp_webhook.Sender(key=PHONE, phone=PHONE, user_id=None, username=None)
    with _on(ASSIGNING, answering.QUEUED):
        profile = _customer()
        filing = whatsapp_webhook._Filing(profile, dataclasses.replace(profile))
        filing.add("user", "[photo]")
        profile.history[-1].photo_read = True
        whatsapp_webhook._reply_handed_over(sender, filing, REPLY, [])
        after = user_store.get(PHONE)

    assert [(m.content, m.photo_read) for m in after.history] == [("[photo]", False), (REPLY, True)]


def test_what_this_turn_changed_is_its_own_and_the_rest_is_the_record_s():
    def in_hand(profile):
        profile.profile.setdefault("retail", {})["cart"] = [{"sku": "H-1", "qty": 2}]

    def meanwhile(on_file):
        on_file.profile.setdefault("retail", {})["address"] = "12 Jalan Ampang"
        on_file.display_name = "Mei"

    with _on(ASSIGNING, answering.QUEUED), _thinking(meanwhile=meanwhile, in_hand=in_hand):
        _customer()
        dispatch_message(_text("two helmets please"))
        after = user_store.get(PHONE)

    assert after.profile["retail"] == {"cart": [{"sku": "H-1", "qty": 2}], "address": "12 Jalan Ampang"}
    assert after.display_name == "Mei"


def test_an_order_placed_this_turn_leaves_the_cart_empty_whatever_was_saved_meanwhile():
    def in_hand(profile):
        profile.profile["retail"]["cart"] = []

    def meanwhile(on_file):
        on_file.add_message("user", "and one more")

    with _on(ASSIGNING, answering.QUEUED), _thinking(meanwhile=meanwhile, in_hand=in_hand):
        profile = _customer()
        profile.profile["retail"] = {"cart": [{"sku": "H-1", "qty": 1}]}
        user_store.save(profile)
        dispatch_message(_text("place the order"))
        after = user_store.get(PHONE)

    assert after.profile["retail"]["cart"] == []
    assert "and one more" in [m.content for m in after.history]


def test_menu_sent_while_the_model_thought_is_another_conversation_and_nothing_is_sent_or_written():
    def menu(on_file):
        on_file.bot_id = None
        on_file.conversation_id = None
        on_file.history.clear()

    with _on(ASSIGNING, answering.QUEUED), _thinking(meanwhile=menu):
        profile = _customer()
        profile.conversation_id = "conversation-67"
        user_store.save(profile)
        sent = dispatch_message(_text("how much are they?"))
        after = user_store.get(PHONE)

    assert sent == []
    assert (after.bot_id, after.history) == (None, [])


def test_a_record_gone_while_the_model_thought_is_saved_from_the_copy_in_hand():
    with _on(ASSIGNING, answering.QUEUED), _thinking(meanwhile=None, in_hand=lambda _: user_store.delete(PHONE)):
        _customer()
        sent = dispatch_message(_text("how much are they?"))
        after = user_store.get(PHONE)

    assert sent != []
    assert [m.content for m in after.history] == ["how much are they?", REPLY]


@pytest.mark.parametrize(("which", "answered"), QUEUED_OR_ASSIGNED)
def test_a_refused_form_asked_for_in_the_chat(which, answered):
    fallback = Localized(zh="请告诉我时间。", en="Which day suits you?", ms="Hari apa sesuai?")
    with _on(ASSIGNING, which), patch.object(whatsapp_webhook.whatsapp, "send_raw") as send:
        _customer()
        whatsapp_webhook._say_instead_of_the_form({"to": PHONE}, fallback, RuntimeError("blocked"))

    assert send.called is answered


# --- a stranger a colleague has


def test_a_stranger_a_colleague_has_is_not_shown_the_menu_for_a_sticker():
    with _on(ASSIGNING, answering.ASSIGNED) as read:
        sent = dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert sent == []
    assert read.call_args.args[:2] == (ASSIGNING.id, PHONE)


def test_a_stranger_a_colleague_has_is_not_shown_the_menu_for_words():
    with _on(ASSIGNING, answering.ASSIGNED):
        sent = dispatch_message(_text("hi"))

    assert sent == []


def test_a_stranger_in_the_queue_is_shown_the_menu():
    """Never chose a demo: the bot's answer is the demo list, as ever."""
    with _on(ASSIGNING, answering.QUEUED):
        sent = dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert _is_the_demo_menu(sent)


# --- a channel that does not assign: as it was


def test_a_channel_that_does_not_assign_asks_the_handover_and_not_the_table():
    read = Mock(side_effect=AssertionError("the assignment was read"))
    with resolve.serving(NOT_ASSIGNING), patch.object(answering, "read", read), \
            patch.object(handover, "active", return_value=True) as active:
        _customer()
        sent = dispatch_message(_text("hello?"))

    assert sent == []
    active.assert_called()
    read.assert_not_called()


def test_a_stranger_on_a_channel_that_does_not_assign_is_asked_of_the_handover_and_shown_the_menu():
    """The record filed on arrival (CHAT-TASK-143) is asked of the handover, as anyone's is; never the assignment."""
    read = Mock(side_effect=AssertionError("the assignment was read"))
    with resolve.serving(NOT_ASSIGNING), patch.object(answering, "read", read), \
            patch.object(handover, "active", return_value=False) as active:
        sent = dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert _is_the_demo_menu(sent)
    active.assert_called()
    assert active.call_args.args[0].key_id == PHONE
    read.assert_not_called()


# --- the last message's moment


def test_a_customers_message_moves_the_last_message_on_before_the_cap(messaged):
    order = []
    messaged.side_effect = lambda *args, **kwargs: order.append("message")
    counted = Mock(side_effect=lambda key: order.append("count") or True)
    with _on(ASSIGNING, answering.ASSIGNED), patch.object(session_store, "check_and_increment_daily_count", counted):
        _customer()
        dispatch_message(_text("hello?"))

    assert order[:2] == ["message", "count"]
    [call] = messaged.call_args_list
    channel, customer_ref, at = call.args
    assert (channel.id, customer_ref) == (ASSIGNING.id, PHONE)
    assert isinstance(at, datetime) and at.tzinfo is None


def test_a_customer_over_the_cap_still_moves_it_on(messaged):
    with _on(ASSIGNING, answering.QUEUED), \
            patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        dispatch_message(_text("hello?"))

    assert messaged.call_count == 1


@pytest.mark.parametrize("channel", [ASSIGNING, NOT_ASSIGNING], ids=["assigning", "not assigning"])
def test_every_workbench_channel_writes_it(messaged, channel):
    with _on(channel, answering.ASSIGNED), patch.object(handover, "active", return_value=True):
        _customer()
        dispatch_message(_message("sticker", {"id": "media-stk"}))

    assert [call.args[0].id for call in messaged.call_args_list] == [channel.id]


def test_another_channel_does_not(messaged):
    with resolve.serving(PHONE_APP), patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        dispatch_message(_text("hello?"))

    messaged.assert_not_called()


def test_a_duplicate_does_not(messaged):
    message = _text("hello?")
    with _on(ASSIGNING, answering.ASSIGNED):
        _customer()
        dispatch_message(message)
        dispatch_message(message)

    assert messaged.call_count == 1


def _answered_on(channel, which: str, send: Mock):
    with _on(channel, which), patch.object(whatsapp, "send_typing_indicator"), \
            patch.object(whatsapp, "send_raw", send), \
            patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        whatsapp_webhook._handle_incoming_message(_text("do you deliver?"), {}, channel)


def test_each_reply_sent_moves_it_on(messaged):
    _answered_on(ASSIGNING, answering.QUEUED, Mock(return_value=Mock(json=Mock(return_value={}))))

    assert [call.args[1] for call in messaged.call_args_list] == [PHONE, PHONE]


def test_a_reply_that_was_not_sent_does_not(messaged):
    _answered_on(ASSIGNING, answering.QUEUED, Mock(side_effect=whatsapp.WhatsAppSendError("refused")))

    # The customer's message only.
    assert messaged.call_count == 1


def test_the_line_said_instead_of_a_form_moves_it_on(messaged):
    fallback = Localized(zh="请告诉我时间。", en="Which day suits you?", ms="Hari apa sesuai?")
    with _on(ASSIGNING, answering.QUEUED), patch.object(whatsapp_webhook.whatsapp, "send_raw"):
        _customer()
        whatsapp_webhook._say_instead_of_the_form({"to": PHONE}, fallback, RuntimeError("blocked"))

    assert [call.args[1] for call in messaged.call_args_list] == [PHONE]


def test_a_failure_to_move_it_on_is_a_line_without_the_customer_and_the_message_goes_on(messaged, caplog):
    messaged.side_effect = RuntimeError(f"cannot write {PHONE}")
    with _on(ASSIGNING, answering.QUEUED), patch.object(llm, "get_reply", return_value=REPLY), \
            caplog.at_level(logging.WARNING, logger=whatsapp_webhook.logger.name):
        _customer()
        sent = dispatch_message(_text("do you deliver?"))

    assert sent != []
    [line] = [r for r in caplog.records if "last message" in r.getMessage()]
    # The channel and the kind of failure, and nothing of the customer's.
    assert line.args == (ASSIGNING.id, "RuntimeError")
    assert PHONE not in line.getMessage()
    assert "do you deliver" not in line.getMessage()


# --- the moment the customer wrote (CHAT-TASK-075)


# The moment of the turn, and one five minutes before it that Meta says the customer wrote at.
NOW = datetime(2026, 12, 17, 10, 0, 0, 456789)
WROTE = datetime(2026, 12, 17, 9, 55, 0)


def _sent_at(message: dict, timestamp) -> dict:
    """`message` with Meta's `timestamp`; None for one without."""
    if timestamp is not None:
        message["timestamp"] = timestamp
    return message


def _stamp(moment: datetime) -> str:
    """`moment`, in the container's local time, as Meta writes it: the Unix seconds as a string."""
    return str(int(moment.timestamp()))


@contextmanager
def _at_now(channel=ASSIGNING, which: str = answering.ASSIGNED):
    """A turn on `channel` read as `which`, whose clock says NOW."""
    with _on(channel, which), patch.object(whatsapp_webhook, "_now", return_value=NOW):
        yield


def _customer_at(call) -> datetime | None:
    """The moment the customer wrote, as a call of `store.message_at` gave it; None for none."""
    assert len(call.args) == 3
    return call.kwargs.get("customer_at")


@pytest.mark.parametrize(
    "made",
    [
        lambda: _text("do you deliver?"),
        lambda: _message("sticker", {"id": "media-stk"}),
        lambda: _message("interactive", {"type": "list_reply", "list_reply": {"id": "retail", "title": "Retail"}}),
        lambda: _message("interactive", {"type": "button_reply", "button_reply": {"id": "yes", "title": "Yes"}}),
        lambda: _message("button", {"payload": "yes", "text": "Yes"}),
    ],
    ids=["text", "sticker", "list row", "button", "template button"],
)
def test_what_the_customer_sent_writes_metas_moment(messaged, made):
    with _at_now(), patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        dispatch_message(_sent_at(made(), _stamp(WROTE)))

    [call] = messaged.call_args_list
    channel, customer_ref, at = call.args
    assert (channel.id, customer_ref, at) == (ASSIGNING.id, PHONE, NOW)
    assert call.kwargs == {"customer_at": WROTE}


def test_over_the_cap_it_is_written_too(messaged):
    with _at_now(which=answering.QUEUED), \
            patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        dispatch_message(_sent_at(_text("hello?"), _stamp(WROTE)))

    [call] = messaged.call_args_list
    assert _customer_at(call) == WROTE


def test_on_a_workbench_channel_that_does_not_assign_it_is_written_too(messaged):
    with _at_now(NOT_ASSIGNING), patch.object(handover, "active", return_value=True):
        _customer()
        dispatch_message(_sent_at(_text("hello?"), _stamp(WROTE)))

    [call] = messaged.call_args_list
    assert (call.args[0].id, _customer_at(call)) == (NOT_ASSIGNING.id, WROTE)


@pytest.mark.parametrize(
    "timestamp",
    [None, "", "soon", "nan", "inf", "-inf", "1e400", "99999999999999999999", ["1760000000"], {"at": 1}],
    ids=["none", "empty", "words", "nan", "inf", "-inf", "overflow", "too far", "a list", "an object"],
)
def test_a_moment_missing_or_unreadable_is_now(messaged, timestamp):
    with _at_now():
        _customer()
        dispatch_message(_sent_at(_text("hello?"), timestamp))

    [call] = messaged.call_args_list
    assert (call.args[2], _customer_at(call)) == (NOW, NOW)


def test_a_moment_later_than_now_is_now(messaged):
    with _at_now():
        _customer()
        dispatch_message(_sent_at(_text("hello?"), _stamp(NOW + timedelta(minutes=3))))

    [call] = messaged.call_args_list
    assert _customer_at(call) == NOW


def test_a_moment_given_as_a_number_is_read_too(messaged):
    with _at_now():
        _customer()
        dispatch_message(_sent_at(_text("hello?"), int(WROTE.timestamp())))

    [call] = messaged.call_args_list
    assert _customer_at(call) == WROTE


@pytest.mark.parametrize(
    "made",
    [
        lambda: _message("system", {"body": "The customer changed their number.", "type": "user_changed_number"}),
        lambda: _message("reaction", {"message_id": "wamid.ours.1", "emoji": "\N{THUMBS UP SIGN}"}),
    ],
    ids=["system", "reaction"],
)
def test_a_system_message_and_a_reaction_move_the_last_message_on_but_not_the_customers(messaged, made):
    with _at_now():
        _customer()
        dispatch_message(_sent_at(made(), _stamp(WROTE)))

    [call] = messaged.call_args_list
    assert call.args[1:] == (PHONE, NOW)
    assert call.kwargs == {}


def test_a_duplicate_writes_the_customers_moment_once(messaged):
    message = _sent_at(_text("hello?"), _stamp(WROTE))
    with _at_now():
        _customer()
        dispatch_message(message)
        dispatch_message(message)

    assert [_customer_at(call) for call in messaged.call_args_list] == [WROTE]


def test_the_bots_replies_and_the_line_instead_of_a_form_do_not_write_it(messaged):
    send = Mock(return_value=Mock(json=Mock(return_value={})))
    fallback = Localized(zh="请告诉我时间。", en="Which day suits you?", ms="Hari apa sesuai?")
    with _on(ASSIGNING, answering.QUEUED), patch.object(whatsapp_webhook, "_now", return_value=NOW), \
            patch.object(whatsapp, "send_typing_indicator"), patch.object(whatsapp, "send_raw", send), \
            patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        whatsapp_webhook._handle_incoming_message(_sent_at(_text("do you deliver?"), _stamp(WROTE)), {}, ASSIGNING)
        whatsapp_webhook._say_instead_of_the_form({"to": PHONE}, fallback, RuntimeError("blocked"))

    # The customer's message, the bot's reply, the line said instead of the form.
    assert [_customer_at(call) for call in messaged.call_args_list] == [WROTE, None, None]
    assert all(call.args[2] == NOW for call in messaged.call_args_list)


@pytest.mark.parametrize(
    "block",
    [
        {"type": "text", "text": {"body": "Mei here, let me check"}},
        {"type": "image", "image": {"id": "1000000000000001", "mime_type": "image/jpeg"}},
    ],
    ids=["text", "image"],
)
def test_a_phone_echo_moves_the_last_message_on_but_not_the_customers(messaged, block):
    sent_from_the_phone = {"from": "60100000000", "to": PHONE, "id": f"wamid.echo.{next(_seq)}", **block}
    taken = Mock(return_value=inbound.Result(inbound.CHANGED))
    with patch.object(inbound, "from_phone", taken), patch.object(tenancy_db, "runtime_engine", return_value="engine"), \
            patch.object(echo, "_now", return_value=NOW), patch.object(audit, "record_message"):
        echo.handle(_sent_at(sent_from_the_phone, _stamp(WROTE)), ASSIGNING)

    taken.assert_called_once()
    [call] = messaged.call_args_list
    assert (call.args[0].id, *call.args[1:]) == (ASSIGNING.id, PHONE, NOW)
    assert call.kwargs == {}


def test_another_channel_writes_no_moment_of_the_customers(messaged):
    with resolve.serving(PHONE_APP), patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        dispatch_message(_sent_at(_text("hello?"), _stamp(WROTE)))

    messaged.assert_not_called()


def test_a_failure_to_write_it_is_a_line_without_the_customer_and_the_message_is_answered(messaged, caplog):
    messaged.side_effect = RuntimeError(f"cannot write {PHONE}")
    with _at_now(which=answering.QUEUED), patch.object(llm, "get_reply", return_value=REPLY), \
            caplog.at_level(logging.WARNING, logger=whatsapp_webhook.logger.name):
        _customer()
        sent = dispatch_message(_sent_at(_text("do you deliver?"), _stamp(WROTE)))

    assert sent != []
    assert messaged.call_args.kwargs == {"customer_at": WROTE}
    [line] = [r for r in caplog.records if "last message" in r.getMessage()]
    assert line.args == (ASSIGNING.id, "RuntimeError")
    assert PHONE not in line.getMessage()


# --- a message slow to handle moves it on again (CHAT-TASK-141)


class _Clock:
    """The webhook's `time`, standing in: a monotonic clock that moves only when told."""

    def __init__(self):
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@contextmanager
def _clocked():
    """The clock the webhook module sees, and only it, standing in."""
    clock = _Clock()
    with patch.object(whatsapp_webhook, "time", clock):
        yield clock


def _heard_in(clock: _Clock, seconds: float, words: str = "where is my parcel"):
    """`_transcribe_voice_note`, standing in: `words`, heard in `seconds`."""
    return patch.object(whatsapp_webhook, "_transcribe_voice_note",
                        Mock(side_effect=lambda audio: clock.advance(seconds) or words))


def _voice() -> dict:
    return _message("audio", {"id": "media-voice", "mime_type": "audio/ogg"})


def test_a_voice_note_slow_to_hear_moves_it_on_again_after_it_is_filed(messaged):
    order = []
    messaged.side_effect = lambda *args, **kwargs: order.append(("row", kwargs.get("customer_at")))
    recorded = Mock(side_effect=lambda role, *args, **kwargs: order.append(("message", role)))
    # Filed the moment it arrives, before anything else (CHAT-TASK-143).
    arrived = Mock(side_effect=lambda content, source, **kwargs: order.append(("arrived", content)))
    with _clocked() as clock, _at_now(), _heard_in(clock, 6), patch.object(audit, "record_message", recorded), \
            patch.object(audit, "arrive", arrived), patch.object(llm, "get_reply", return_value=REPLY) as get_reply:
        _customer()
        sent = dispatch_message(_sent_at(_voice(), _stamp(WROTE)))

    assert order == [("arrived", "[voice]"), ("row", WROTE), ("message", "user"), ("row", None)]
    # The second time without the customer's moment.
    assert messaged.call_args_list[1].args[1:] == (PHONE, NOW)
    assert messaged.call_args_list[1].kwargs == {}
    assert sent == []
    get_reply.assert_not_called()


@pytest.mark.parametrize(("seconds", "again"), [(6, True), (5, True), (4.9, False)])
def test_a_photo_slow_to_download_moves_it_on_again_from_five_seconds(messaged, seconds, again):
    photo = _message("image", {"id": "media-img", "mime_type": "image/jpeg"})
    fetched = Mock(side_effect=lambda block: clock.advance(seconds) or Mock())
    with _clocked() as clock, _at_now(), patch.object(whatsapp_webhook, "_fetch_photo", fetched), \
            patch.object(llm, "get_reply", return_value=REPLY) as get_reply:
        _customer()
        sent = dispatch_message(_sent_at(photo, _stamp(WROTE)))

    assert [_customer_at(call) for call in messaged.call_args_list] == ([WROTE, None] if again else [WROTE])
    assert sent == []
    get_reply.assert_not_called()


def test_a_model_that_fails_after_six_seconds_moves_it_on_again_and_the_failure_goes_on(messaged):
    with _clocked() as clock, _at_now(which=answering.QUEUED), \
            patch.object(llm, "get_reply", Mock(side_effect=lambda *a, **k: clock.advance(6) or 1 / 0)):
        _customer()
        with pytest.raises(ZeroDivisionError):
            dispatch_message(_sent_at(_text("do you deliver?"), _stamp(WROTE)))

    assert [_customer_at(call) for call in messaged.call_args_list] == [WROTE, None]


def test_a_customer_over_the_cap_is_not_moved_on_again_however_slow(messaged):
    counted = Mock(side_effect=lambda key: clock.advance(60) or False)
    with _clocked() as clock, _at_now(which=answering.QUEUED), \
            patch.object(session_store, "check_and_increment_daily_count", counted):
        dispatch_message(_sent_at(_text("hello?"), _stamp(WROTE)))

    counted.assert_called_once()
    assert [_customer_at(call) for call in messaged.call_args_list] == [WROTE]


def test_a_duplicate_is_not_moved_on_again_however_slow(messaged):
    with _clocked() as clock, _at_now(), \
            patch.object(session_store, "is_duplicate_message", Mock(side_effect=lambda _: clock.advance(60) or True)):
        _customer()
        sent = dispatch_message(_voice())

    assert sent == []
    messaged.assert_not_called()


def test_another_channel_is_not_moved_on_again_however_slow(messaged):
    with resolve.serving(PHONE_APP), _clocked() as clock, _heard_in(clock, 60), \
            patch.object(llm, "get_reply", return_value=REPLY):
        _customer()
        dispatch_message(_voice())

    messaged.assert_not_called()


# --- `menu`


@pytest.mark.parametrize("which", [answering.QUEUED, answering.JUDGING, answering.ASSIGNED, answering.HELD])
def test_menu_ends_the_round_and_shows_the_menu(ended, which):
    with _on(ASSIGNING, which), patch.object(handover, "end") as handover_end:
        profile = _customer()
        profile.add_message("user", "an earlier question")
        user_store.save(profile)
        sent = dispatch_message(_text("menu"))
        after = user_store.get(PHONE)

    assert _is_the_demo_menu(sent)
    [call] = ended.call_args_list
    assert call.args == ("engine",)
    assert call.kwargs["tenant_id"] == ASSIGNING.tenant_id
    assert call.kwargs["channel_id"] == ASSIGNING.id
    assert call.kwargs["customer_ref"] == PHONE
    assert call.kwargs["actor_kind"] == "system"
    assert call.kwargs["reason"] == "menu_keyword"
    assert isinstance(call.kwargs["now"], datetime)
    handover_end.assert_not_called()
    assert (after.bot_id, after.history) == (None, [])


def test_menu_from_a_stranger_ends_the_round_by_their_reference(ended):
    with _on(ASSIGNING, answering.ASSIGNED):
        sent = dispatch_message(_text("菜单"))
        on_file = user_store.get(PHONE)

    assert _is_the_demo_menu(sent)
    assert ended.call_args.kwargs["customer_ref"] == PHONE
    # The record filed on arrival (CHAT-TASK-143), cleared like anyone's and given the menu's conversation.
    assert (on_file.bot_id, on_file.history) == (None, [])
    assert on_file.phone == PHONE and on_file.conversation_id


def test_menu_tells_the_handovers_subscribers_nothing(ended):
    told = Mock()
    with _on(ASSIGNING, answering.ASSIGNED), patch.object(handover, "_subscribers", [told]):
        _customer()
        dispatch_message(_text("menu"))

    told.assert_not_called()


def test_menu_on_a_channel_just_switched_off_is_the_handovers(ended):
    ended.return_value = inbound.Result(inbound.NOT_ASSIGNING)
    with _on(ASSIGNING, answering.ASSIGNED), patch.object(handover, "end") as handover_end:
        profile = _customer()
        sent = dispatch_message(_text("menu"))

    assert _is_the_demo_menu(sent)
    handover_end.assert_called_once()
    assert handover_end.call_args.args[0].key_id == profile.key_id


def test_menu_on_a_channel_that_does_not_assign_is_the_handovers(ended):
    with resolve.serving(NOT_ASSIGNING), patch.object(handover, "end") as handover_end:
        _customer()
        sent = dispatch_message(_text("menu"))

    assert _is_the_demo_menu(sent)
    ended.assert_not_called()
    handover_end.assert_called_once()


def test_menu_whose_round_was_not_ended_sends_nothing_and_clears_nothing(ended, caplog):
    ended.side_effect = inbound.InboundUnavailable("cannot end the round (OperationalError, MySQL error 2003)")
    with _on(ASSIGNING, answering.ASSIGNED), patch.object(handover, "end") as handover_end, \
            caplog.at_level(logging.INFO, logger=whatsapp_webhook.logger.name):
        profile = _customer()
        profile.add_message("user", "an earlier question")
        user_store.save(profile)
        sent = dispatch_message(_text("menu"))
        after = user_store.get(PHONE)

    assert sent == []
    handover_end.assert_not_called()
    assert after.bot_id == "retail"
    assert [m.content for m in after.history] == ["an earlier question"]
    [line] = [r for r in caplog.records if "not ended" in r.getMessage()]
    assert line.levelno == logging.ERROR
    # The channel and the kind of failure, and nothing of the customer's.
    assert line.args == (ASSIGNING.id, "InboundUnavailable")
    assert PHONE not in line.getMessage()


def test_menu_with_no_database_sends_nothing():
    """No engine can be built, and the menu waits."""
    with resolve.serving(ASSIGNING), _no_database():
        _customer()
        sent = dispatch_message(_text("menu"))
        after = user_store.get(PHONE)

    assert sent == []
    assert after.bot_id == "retail"


def test_a_retired_demo_back_at_the_menu_ends_no_round(ended):
    with _on(ASSIGNING, answering.QUEUED), patch.object(handover, "end") as handover_end:
        _customer(bot_id="a-demo-since-retired")
        sent = dispatch_message(_text("hello?"))
        after = user_store.get(PHONE)

    assert _is_the_demo_menu(sent)
    ended.assert_not_called()
    handover_end.assert_not_called()
    assert after.bot_id is None
