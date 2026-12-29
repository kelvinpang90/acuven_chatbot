"""A person takes the conversation, and gives it back (task 20).

The answer to the last question anybody asks before buying: "and when it cannot
cope?". What these guard is the state machine and the one property the acceptance
criterion is written in terms of -- the customer never sees the join. So there is
no announcement on the way back, and while a person holds the conversation the
bot sends nothing at all, not even an apology.

Since CHAT-TASK-032 the state is the conversation's row in `customer_conversation`;
the unit tests read and age it in conftest's in-memory stand-in (`conversations`),
and the ones marked integration at the end run against a real MySQL.
"""
import logging
import time
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from anthropic.types.beta import BetaTextBlock
from fastapi.testclient import TestClient

from app.bots import registry
from app.bots.registry import get_bot
from app.config import Settings, settings
from app.console import events
from app.conversations import store as conversation_store
from app.main import app
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, crm_events, handover, llm, notify
from app.services.human_request import asked_for_a_person as _asked_for_a_person
from app.tenancy import resolve
from app.tools import human, local
from app.services.user_store import user_store
from app.session_store import session_store
from tests.test_audit_tenant_migration import _tenant_with_channels
from tests.test_llm import _assistant_message
from tests.test_migrations import at_head

client = TestClient(app)

PHONE = "60123456789"
TOKEN = "console-token-for-tests"


def _row(conversations, phone: str = PHONE):
    """The conversation's row on the turn's channel, as the stand-in holds it."""
    return conversations.row(resolve.filing_channel().id, phone)


def _at(seconds: float) -> datetime:
    """Unix seconds as the row keeps a moment: local time, cut to the millisecond."""
    moment = datetime.fromtimestamp(seconds)
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


@pytest.fixture
def _console_token():
    with patch("app.routers.console.settings.console_token", TOKEN):
        yield


def _customer(phone: str = PHONE, name: str | None = "Kelvin Peng"):
    profile = user_store.get_or_create(phone)
    profile.bot_id = "retail"
    profile.display_name = name
    user_store.save(profile)
    return profile


def _take_over(phone: str = PHONE, reason: str = "") -> bool:
    """What every caller does: act on the record rather than on a key. See
    `handover.begin` for why that distinction is load-bearing."""
    return handover.begin(user_store.get(phone), reason=reason)


def _give_back(phone: str = PHONE) -> bool:
    return handover.end(user_store.get(phone))


def _said(phone: str, text: str, seq: int = 1) -> dict:
    return {
        "id": f"wamid.{phone}.{seq}",
        "from": phone,
        "type": "text",
        "text": {"body": text},
    }


# -- the state machine ---------------------------------------------------------


def test_a_conversation_starts_in_the_bots_hands():
    assert handover.active(_customer()) is False


def test_taking_it_over_and_giving_it_back():
    _customer()

    assert _take_over(PHONE, reason="wants a person") is True
    assert handover.active(user_store.get(PHONE)) is True

    assert _give_back(PHONE) is True
    assert handover.active(user_store.get(PHONE)) is False


def test_taking_over_twice_is_not_a_second_takeover(conversations):
    """A customer who asks again while waiting has not asked for anything new,
    and the console would otherwise show the clock restarting."""
    _customer()
    _take_over(PHONE)
    first = _row(conversations)

    assert _take_over(PHONE) is True

    assert _row(conversations) == first


def test_giving_back_something_nobody_took_changes_nothing():
    _customer()

    assert _give_back(PHONE) is False


def test_a_stranger_cannot_be_handed_over():
    """Nothing on file means no conversation to take, which is the web chat's
    case and the case of a phone number somebody typed wrong."""
    assert handover.begin(user_store.get("60111000111")) is False


def test_it_survives_the_process_that_started_it():
    """The reason this was never kept in `session_store`, which is where the
    plan put it: a redeploy mid-demo would drop the flag and set the bot talking
    over whoever was mid-sentence on the second screen. It is the conversation's
    row in the database now, not anything on the record."""
    _customer()
    _take_over(PHONE)

    # Every record this process was holding, gone and read back.
    stored = user_store._memory.copy()
    user_store.reset()
    user_store._memory.update(stored)

    assert handover.active(user_store.get(PHONE)) is True


def test_the_console_is_told_who_is_being_held_and_since_when():
    _customer()
    before = time.time()

    _take_over(PHONE)

    waiting = handover.waiting()
    assert [row["key_id"] for row in waiting] == [PHONE]
    assert waiting[0]["display_name"] == "Kelvin Peng"
    # The row keeps the millisecond, not the rest.
    assert waiting[0]["since"] >= before - 0.001


def test_the_room_sees_it_happen_and_sees_it_end():
    """Scene 3's second screen. The customer's phone shows nothing at all at this
    moment, so the console is the only place the handover is visible."""
    _customer()
    events.clear()

    _take_over(PHONE, reason="wants the rider to leave it at the door")
    _give_back(PHONE)

    spans = [e for e in events.since(0) if e.tool == handover.HANDOVER_TOOL]
    assert [e.type for e in spans] == [events.TOOL_START, events.TOOL_END]
    assert "rider" in spans[0].input["reason"]
    assert spans[1].status == "ok"
    events.clear()


# -- what the customer sees ----------------------------------------------------


def test_asking_for_a_person_hands_it_over_and_says_so_once():
    phone = "60129998001"
    _customer(phone)

    # Patched even though the handover should stop it being reached: without
    # this, the day the short-circuit breaks is the day this test quietly starts
    # calling the live model instead of failing. Two mutation runs took twenty
    # seconds each before this line existed.
    with patch.object(llm, "get_reply", return_value="(the bot should not answer)"):
        sent = dispatch_message(_said(phone, "can I speak to a human please"))

    assert sent[0]["text"]["body"] == handover.HANDED_OVER_MESSAGE.en
    assert handover.active(user_store.get(phone)) is True


def test_the_words_a_malaysian_customer_actually_uses():
    for phone, said in (
        ("60129998002", "我要转人工"),
        ("60129998003", "找真人"),
        ("60129998004", "boleh cakap dengan orang sebenar tak"),
    ):
        _customer(phone)
        with patch.object(llm, "get_reply", return_value="(the bot should not answer)"):
            dispatch_message(_said(phone, said))
        assert handover.active(user_store.get(phone)) is True, said


def test_the_bot_says_nothing_at_all_once_a_person_has_it():
    """Not an apology, not a holding line. The customer is talking to a person
    now and a machine interjecting is the join becoming visible."""
    phone = "60129998005"
    _customer(phone)
    _take_over(phone)

    with patch.object(llm, "get_reply") as get_reply:
        sent = dispatch_message(_said(phone, "so can you do it or not?", seq=2))

    assert sent == []
    get_reply.assert_not_called()


def test_what_the_customer_says_while_waiting_is_still_written_down():
    """The transcript has to be whole whoever was typing, and the bot has to have
    read it when it gets the conversation back -- a customer who explained their
    problem to a person and finds the bot has never heard of it has been handed
    back badly."""
    phone = "60129998006"
    _customer(phone)
    _take_over(phone)

    with patch.object(llm, "get_reply"):
        dispatch_message(_said(phone, "the address is 12 Jalan Ampang", seq=3))

    assert user_store.get(phone).history[-1].content == "the address is 12 Jalan Ampang"


def test_the_bot_picks_up_again_after_it_is_handed_back(_console_token):
    """And says nothing about having been away."""
    phone = "60129998007"
    _customer(phone)
    _take_over(phone)
    _give_back(phone)

    with patch.object(llm, "get_reply", return_value="RM 328.90 each.") as get_reply:
        sent = dispatch_message(_said(phone, "how much are they?", seq=4))

    get_reply.assert_called_once()
    assert sent[0]["text"]["body"] == "RM 328.90 each."


def test_nothing_is_sent_to_the_customer_when_the_bot_takes_over_again():
    """The acceptance criterion in one line: the customer never sees the join."""
    phone = "60129998008"
    _customer(phone)
    _take_over(phone)

    with patch.object(notify, "send_now") as sent:
        _give_back(phone)

    sent.assert_not_called()


# -- the console's half --------------------------------------------------------


def test_the_console_can_take_a_conversation_and_hand_it_back(_console_token):
    _customer()

    taken = client.post(
        "/console/handover",
        json={"key_id": "+60 12-345 6789", "active": True},
        headers={"X-Console-Token": TOKEN},
    )
    assert taken.status_code == 200
    assert [c["key_id"] for c in taken.json()["customers"]] == [PHONE]

    given_back = client.post(
        "/console/handover",
        json={"key_id": PHONE, "active": False},
        headers={"X-Console-Token": TOKEN},
    )
    assert given_back.json()["customers"] == []


def test_a_typed_reply_reaches_the_customer_as_the_business(_console_token):
    """No mark on it, filed as an assistant turn: to the customer it is simply
    the answer. Only the audit log knows a person wrote it."""
    _customer()
    _take_over(PHONE)

    with patch.object(notify, "send_now") as sent:
        response = client.post(
            "/console/reply",
            json={"key_id": PHONE, "text": "Boss, I'll get the rider to leave it at the door."},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 200
    to, text = sent.call_args.args
    assert to == PHONE
    assert text == "Boss, I'll get the rider to leave it at the door."
    assert sent.call_args.kwargs["source"] == audit.HUMAN
    assert sent.call_args.kwargs["label"] == notify.HUMAN_TOOL


def test_typing_into_a_conversation_the_bot_still_has_is_refused(_console_token):
    """Two voices the customer cannot tell apart, neither aware of the other."""
    _customer()

    with patch.object(notify, "send_now") as sent:
        response = client.post(
            "/console/reply",
            json={"key_id": PHONE, "text": "hello?"},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 409
    sent.assert_not_called()


def test_an_empty_reply_is_not_sent(_console_token):
    _customer()
    _take_over(PHONE)

    with patch.object(notify, "send_now") as sent:
        response = client.post(
            "/console/reply",
            json={"key_id": PHONE, "text": "   "},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 400
    sent.assert_not_called()


def test_the_handover_controls_are_behind_the_console_token(_console_token):
    """They silence the bot and put words on a customer's phone."""
    for path, body in (
        ("/console/handover", {"key_id": PHONE, "active": True}),
        ("/console/reply", {"key_id": PHONE, "text": "hello"}),
    ):
        assert client.post(path, json=body).status_code == 401
    assert client.get("/console/handover").status_code == 401


# -- the tool the bot calls when it decides for itself --------------------------


def test_the_bot_can_hand_over_the_conversation_it_is_in():
    """Scene 3's move: the customer asks for something outside what any tool can
    do, and the bot passes it on rather than guessing. The conversation it hands
    over is the one it is in -- the model never names it, and could not."""
    profile = _customer("60129998010")

    with local.serving(get_bot("retail"), profile):
        answer = human.request_human_help("wants the rider to leave it at the door")

    assert answer == human.HANDED_OVER
    assert handover.active(profile) is True


def test_the_reason_reaches_the_colleague_picking_it_up():
    profile = _customer("60129998011")
    events.clear()

    with local.serving(get_bot("retail"), profile):
        human.request_human_help("wants to add chilli sauce and pay the difference")

    started = [e for e in events.since(0) if e.tool == handover.HANDOVER_TOOL][0]
    assert "chilli sauce" in started.input["reason"]
    events.clear()


def test_the_flag_lands_on_the_record_the_router_is_about_to_save():
    """The bug this shape was built to prevent: the tool runs mid-turn while the
    router holds the record, and the router saves it when the turn ends. With
    the state on the conversation's row, that save cannot undo it either."""
    profile = _customer("60129998012")

    with local.serving(get_bot("retail"), profile):
        human.request_human_help("needs a manager")

    # Exactly what the router does next.
    user_store.save(profile)
    assert handover.active(user_store.get("60129998012")) is True


def test_a_visitor_with_no_record_is_not_promised_a_colleague():
    """The web chat. Better to say there is nobody to hand to than to let the bot
    tell somebody a colleague is coming who never will."""
    with local.serving(get_bot("retail"), None):
        answer = human.request_human_help("wants a person")

    assert answer == human.NO_ONE_TO_HAND_TO


def test_the_tool_outside_a_turn_hands_over_nothing():
    assert human.request_human_help("...") == human.NO_ONE_TO_HAND_TO


def test_asking_twice_does_not_announce_it_twice():
    """A bot that called it, was told it had happened, and called it again."""
    profile = _customer("60129998013")
    events.clear()

    with local.serving(get_bot("retail"), profile):
        human.request_human_help("first")
        human.request_human_help("second")

    started = [e for e in events.since(0) if e.type == events.TOOL_START]
    assert len(started) == 1
    events.clear()


def test_starting_the_demo_over_takes_it_back_from_the_person_too():
    """`menu` is the reset, and a flag that outlived the conversation it belonged
    to would show the customer the demo list and then say nothing ever again."""
    phone = "60129998014"
    _customer(phone)
    _take_over(phone)

    sent = dispatch_message(_said(phone, "menu", seq=9))

    assert sent  # the demo list, not silence
    assert handover.active(user_store.get(phone)) is False


# -- what the cold review found (2026-09-12) -----------------------------------
#
# Every one of these was green before the review ran and red after it. They are
# kept in the reviewer's own words where possible, because the value is in the
# examples rather than in the mechanism.


@pytest.mark.parametrize(
    "said",
    [
        # "Is this an AI?" -- the likeliest question anybody asks an AI demo, and
        # 人工智能 contains 人工.
        "你们这是人工智能吗？",
        "这是人工智能做的吗",
        # realestate's own persona tells the bot to offer this word.
        "I bought it from your agent last week, can I return it?",
        "Do you have an agent in Penang?",
        "is this suitable for human resources teams?",
        "human error la",
    ],
)
def test_ordinary_sentences_do_not_silence_the_bot(said):
    """The first version matched "human", "agent" and "人工" as substrings. Each
    of these muted the bot for seven days."""
    assert _asked_for_a_person(said) is False, said


@pytest.mark.parametrize(
    "said",
    [
        "我要转人工",
        "找真人",
        "可以帮我转人工客服吗",
        "can I speak to a human please",
        "i want to talk to a person",
        "boleh cakap dengan orang sebenar tak",
    ],
)
def test_somebody_actually_asking_still_gets_a_person(said):
    assert _asked_for_a_person(said) is True, said


@pytest.mark.parametrize(
    "message",
    [
        {"type": "sticker", "sticker": {"id": "media-stk-1"}},
        {"type": "audio", "audio": {"mime_type": "audio/ogg"}},
        {"type": "image", "image": {"mime_type": "image/jpeg"}},
        {"type": "document", "document": {"mime_type": "application/pdf"}},
    ],
)
def test_the_bots_own_apologies_do_not_interrupt_a_person(message):
    """Five paths return before the guard inside `_handle_text_message`, and the
    lines they send are the ones that announce there is a bot at all. "This demo
    can only read text, voice, photo and PDF", arriving in the middle of a human
    conversation, is the join made visible in a single line."""
    phone = "60129998020"
    _customer(phone)
    _take_over(phone)

    sent = dispatch_message({"id": f"wamid.{phone}.20", "from": phone, **message})

    assert sent == []


def test_the_daily_cap_does_not_interrupt_a_person():
    """The same shape as the four above, from further up the function."""
    phone = "60129998021"
    _customer(phone)
    _take_over(phone)

    with patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        sent = dispatch_message(_said(phone, "hello?", seq=21))

    assert sent == []


def test_a_push_queued_before_the_handover_does_not_interrupt_it():
    """The worst shape of the six: the others are the bot answering, this one is
    the bot interrupting. Order placed, push queued, customer asks for a person,
    and a minute later "your order is on its way" lands on top of whatever the
    colleague is typing."""
    phone = "60129998022"
    _customer(phone)
    _take_over(phone)

    with patch.object(notify.whatsapp_media, "send_message") as send:
        notify._send(phone, notify.Push(delay_seconds=0, text="您的订单已确认"), time.time())

    send.assert_not_called()


def test_a_person_typing_is_never_swallowed_as_a_push():
    """The guard above must not silence the thing it exists to protect."""
    phone = "60129998023"
    _customer(phone)
    _take_over(phone)

    with patch.object(notify.whatsapp_media, "send_message") as send:
        notify.send_now(phone, "Boss, I'll sort it", label=notify.HUMAN_TOOL, source=audit.HUMAN)

    send.assert_called_once()


def test_a_person_taking_over_mid_turn_stops_the_answer_going_out():
    """A turn takes seconds and several tool calls, and the moment somebody
    reaches for the console is the moment the bot is visibly struggling. The
    router has held a copy of the record the whole time and knows nothing."""
    phone = "60129998024"
    _customer(phone)

    def take_over_while_it_thinks(*_args, **_kwargs):
        _take_over(phone)
        return "Sorry, I'm not sure about that."

    with patch.object(llm, "get_reply", side_effect=take_over_while_it_thinks):
        sent = dispatch_message(_said(phone, "can you do it or not", seq=24))

    assert sent == []
    # And the answer nobody sent is not in the history the model is replayed.
    assert [m.role for m in user_store.get(phone).history] == ["user"]
    # And the save that recorded the question did not undo the takeover that
    # caused it -- the copy being saved was loaded before the console was
    # clicked, which is the lost update this whole shape exists to avoid.
    assert handover.active(user_store.get(phone)) is True


def test_the_bot_handing_over_itself_still_tells_the_customer():
    """Task 26 on a real phone, scene 3: the customer asked for the rider to
    leave it at the door, the model called `request_human_help` -- and the phone
    got nothing. `handover.begin` saves the flag as it runs, so the mid-turn
    guard above read this turn's own handover as a person barging in and
    dropped the "passing you to a colleague" line."""
    phone = "60129998027"
    _customer(phone)

    def hand_over_from_the_tool(_bot, profile, *_args, **_kwargs):
        # What `request_human_help` does: the record the router is holding.
        handover.begin(profile, reason="wants it left at the door")
        return "好的，我帮您转接同事。"

    with patch.object(llm, "get_reply", side_effect=hand_over_from_the_tool):
        sent = dispatch_message(_said(phone, "能让骑手放门口吗？", seq=27))

    assert [p["text"]["body"] for p in sent] == ["好的，我帮您转接同事。"]
    stored = user_store.get(phone)
    assert [m.role for m in stored.history] == ["user", "assistant"]
    assert handover.active(stored) is True


def test_the_console_types_to_the_newest_handover_not_the_oldest():
    """One conversation nobody handed back last week is enough to make the
    default wrong for every demo after it: the banner names the wrong customer
    and every line the owner types lands on a stranger's phone."""
    _customer("60129998025", name="Last week")
    _take_over("60129998025")
    time.sleep(0.01)
    _customer("60129998026", name="Today")
    _take_over("60129998026")

    assert [row["key_id"] for row in handover.waiting()][0] == "60129998026"


def test_a_customer_who_hides_their_number_can_still_be_answered(_console_token):
    """Silenced by the keyword path and then never answered by anybody, bot or
    human, because the reply endpoint wanted a phone number that a BSUID record
    does not have -- while every other path addresses them by key perfectly well."""
    hidden = "US.1349120865"
    profile = user_store.get_or_create(hidden)
    profile.bot_id = "retail"
    user_store.save(profile)
    _take_over(hidden)

    with patch.object(notify, "send_now") as sent:
        response = client.post(
            "/console/reply",
            json={"key_id": hidden, "text": "Boss, we can do that."},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 200
    assert sent.call_args.args[0] == hidden


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("post", "/console/reply", {"key_id": PHONE, "text": "hello"}),
        ("post", "/console/handover", {"key_id": PHONE, "active": True}),
        ("post", "/console/tools", {"enabled": False}),
        ("post", "/console/demo-summary", {}),
    ],
)
def test_a_token_in_the_url_cannot_write(_console_token, method, path, body):
    """It lands in the nginx access log and in browser history by design. That
    was an acceptable key for reading a feed; it is not one for silencing the bot
    or putting arbitrary text on a customer's phone."""
    response = getattr(client, method)(f"{path}?token={TOKEN}", json=body)

    assert response.status_code == 401


def test_a_token_in_the_url_can_still_read(_console_token):
    """EventSource cannot send a header, so reading has to keep accepting it."""
    assert client.get(f"/console/handover?token={TOKEN}").status_code == 200


# -- what round two of the cold review found (2026-09-12) ----------------------


def test_the_closing_summary_is_not_swallowed_by_a_handover(_console_token):
    """N1, a regression the round-one fix introduced. The guard keyed on the
    label, so task 19.1's summary -- sent with the default one -- was dropped
    while the endpoint went on reporting success: the console said it had gone
    to Kelvin and the phone got nothing."""
    _customer()
    _take_over(PHONE)

    with patch.object(notify.whatsapp_media, "send_message") as send:
        notify.send_now(PHONE, "📋 刚才这 10 分钟里…")

    send.assert_called_once()


def test_only_the_bots_own_timed_push_is_dropped():
    """What separates the two is not who they are addressed to but who started
    them: a timer, or a person's finger."""
    phone = "60129998030"
    _customer(phone)
    _take_over(phone)

    with patch.object(notify.whatsapp_media, "send_message") as send:
        notify._send(phone, notify.Push(delay_seconds=30, text="您的订单已确认"), time.time())

    send.assert_not_called()


@pytest.mark.parametrize(
    "said",
    [
        "转接人工",  # how every Malaysian bank chat words it
        "能不能转真人",
        "人工在吗",
        "get me a human",
        "speak to an agent",
        "can I chat with a human",
        "nak cakap dengan manusia",
        "boleh saya bercakap dengan wakil",
        "人工",
        "有真人客服吗",
        "我需要人工",
        "我要跟真人聊",
        "human please",
        "live agent",
        "connect me to an agent",
        "transfer me to a customer service agent",
        "I need a human",
        "I'd like to talk to a real person",
        "I'm a customer service manager, let me talk to a human",
        "你好，人工客服",
        "在吗 人工",
        "要人工",
        "轉人工",
        "transfer to human",
        "need human help",
        "软件打不开，转人工",
        "get me a human right now",
        "connect me to a person who can help",
        "give me a real person to talk to",
    ],
)
def test_the_ways_people_actually_ask_for_a_person(said):
    """N2. The phrase list that replaced the word list missed 23 of 25 realistic
    phrasings -- an over-correction, and on the bots with no tools it was the
    only path there was."""
    assert _asked_for_a_person(said) is True, said


@pytest.mark.parametrize(
    "said",
    [
        "Let me talk to someone in my team and get back to you",
        "I need to speak to someone in accounts first",
        "I'll talk to someone about the budget",
        "我想找个人一起拼单",
        "我找同事帮我下单",
        "boleh saya cakap dengan orang yang hantar barang tu?",
        "I want a personal recommendation",
        # Round three (2026-12-25): what Acuven's own customers ask about.
        "I want an AI agent for my shop",
        "Can your bot replace a human agent?",
        "can your chatbot transfer to a human agent?",
        "get one more person to use the CRM",
        "I need a human resources system",
        "I'll talk to the person in charge first",
        "How many agents can use it?",
        "give this agent admin access",
        "can you give this person a login",
        "give me a human readable report",
        "give me an agent price",
        "give us a person to contact at your company",
        "with your system, can a customer talk to a human?",
        "Can it transfer a chat to a live agent?",
        "I don't want to talk to a human",
        "系统可以转人工吗",
        "智能客服可以转人工吗",
        "顾客可以转客服吗",
        "怎么转客服",
        "软件能转人工吗",
        "可以设置转人工吗",
        "客人可以转人工吗",
        "can users talk to a human",
        "do you have a feature to talk to an agent",
        "不用转人工",
        "我们请人工处理订单",
        "这个需要人工吗",
        "saya tak nak cakap dengan wakil",
        "你是真人吗？",
        "AI客服能代替人工吗",
        "AI 答不了的时候能转人工吗？",
        "需要人工录入吗",
        "我们现在请人工盘点，很慢",
        "saya wakil syarikat ABC",
    ],
)
def test_deciding_out_loud_is_not_asking_for_a_person(said):
    """N3, the other direction. The first three are what a prospect says as they
    are deciding to buy -- the bot went silent at the close."""
    assert _asked_for_a_person(said) is False, said


def test_every_bot_can_reach_a_person():
    """N2's structural half. The keyword floor has now been wrong in both
    directions; judgement belongs to the model, and the light-tier bots are the
    ones least able to cope and so most in need of the way out."""
    for bot in registry.list_bots():
        assert "request_human_help" in bot.tools, bot.id


def test_tapping_a_button_does_not_interrupt_a_person():
    """N4, the seventh leak and the only one that is not an apology: a customer
    taken over before they had picked a demo taps one off the list."""
    phone = "60129998031"
    profile = user_store.get_or_create(phone)
    user_store.save(profile)
    _take_over(phone)

    sent = dispatch_message(
        {
            "id": f"wamid.{phone}.31",
            "from": phone,
            "type": "interactive",
            "interactive": {"type": "list_reply", "list_reply": {"id": "retail", "title": "Retail"}},
        }
    )

    assert sent == []


def test_a_message_that_arrived_while_the_model_thought_is_not_erased():
    """N5, the mid-turn guard's own lost update -- the bug it was written to
    prevent, reintroduced one line lower. Two messages in flight: the second is
    filed by the silent path, and the first then saves the copy it loaded before
    the second existed."""
    phone = "60129998032"
    _customer(phone)

    def take_over_and_let_another_message_land(*_args, **_kwargs):
        _take_over(phone)
        # The second message, handled by the silent path while this turn runs.
        dispatch_message(_said(phone, "the address is 12 Jalan Ampang", seq=33))
        return "Sorry, I'm not sure."

    with patch.object(llm, "get_reply", side_effect=take_over_and_let_another_message_land):
        dispatch_message(_said(phone, "how much?", seq=32))

    said = [m.content for m in user_store.get(phone).history]
    assert "the address is 12 Jalan Ampang" in said
    assert "how much?" in said
    assert "Sorry, I'm not sure." not in said


def _idle_for(conversations, phone: str, seconds: float) -> None:
    """Age the takeover so the person has been quiet for `seconds`: every moment
    on its row moved back by the same amount, the expiry with them -- and cut to
    the millisecond, as DATETIME(3) would keep them, or the next write would."""
    key = (resolve.filing_channel().id, phone)
    row = conversations.rows[key]
    shift = (row.last_human_at or row.since) - (datetime.now() - timedelta(seconds=seconds))
    conversations.rows[key] = conversation_store._stored(replace(
        row,
        since=row.since - shift,
        last_human_at=row.last_human_at - shift if row.last_human_at else None,
        expires_at=row.expires_at - shift,
    ))


def test_a_takeover_nobody_is_attending_lapses_on_its_own(conversations):
    """A1, the root the review pressed on in the confrontation pass: both
    round-one findings trace back to a flag with no ceiling, and the mitigation
    recorded for it -- the console banner -- is visible only to somebody with a
    console open on the day."""
    phone = "60129998033"
    _customer(phone)
    _take_over(phone)

    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)

    assert handover.active(user_store.get(phone)) is False
    assert [row["key_id"] for row in handover.waiting()] == []


def test_a_takeover_somebody_is_still_working_holds(conversations):
    phone = "60129998034"
    _customer(phone)
    _take_over(phone)

    _idle_for(conversations, phone, settings.handover_idle_seconds - 600)

    assert handover.active(user_store.get(phone)) is True


def test_a_colleague_who_keeps_replying_never_runs_out_of_time(_console_token, conversations):
    """The reason the clock is idle-based rather than absolute. A ceiling on the
    whole takeover would drop a colleague mid-sentence at two hours and one
    minute, and the customer would watch the bot take over the conversation they
    were having with a person. Each reply puts the clock back to zero."""
    phone = "60129998035"
    _customer(phone)
    _take_over(phone)
    # Nearly out of time, in the way somebody who stepped away for coffee is.
    _idle_for(conversations, phone, settings.handover_idle_seconds - 60)

    with patch.object(notify, "send_now"):
        response = client.post(
            "/console/reply",
            json={"key_id": phone, "text": "still here Boss, checking with the warehouse"},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 200
    # Back to zero: not "an hour and fifty-nine minutes used up".
    fresh = _row(conversations, phone)
    assert time.time() - fresh.last_human_at.timestamp() < 5
    assert fresh.expires_at == fresh.last_human_at + timedelta(seconds=settings.handover_idle_seconds)
    assert fresh.state == "human"
    assert handover.active(user_store.get(phone)) is True


def test_once_it_has_lapsed_the_console_has_to_take_it_over_again(_console_token, conversations):
    """The bot is answering this conversation again. Somebody typing into it
    from the console would be the second voice all over again, so the reply is
    refused rather than quietly delivered beside the bot's."""
    phone = "60129998038"
    _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)

    with patch.object(notify, "send_now") as sent:
        response = client.post(
            "/console/reply",
            json={"key_id": phone, "text": "sorry for the wait"},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 409
    sent.assert_not_called()


def test_asking_for_a_person_again_after_it_lapsed_gets_one(conversations):
    """Task 40.0. A lapsed takeover nobody has ended is still on the row, and
    `begin` used to read that as "already in a person's hands" and do nothing:
    the customer was told a colleague was coming and the bot answered the very
    next message."""
    phone = "60129998044"
    _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)

    with patch.object(llm, "get_reply", return_value="(the bot should not answer)") as get_reply:
        sent = dispatch_message(_said(phone, "can I speak to a human please", seq=44))
        assert sent[0]["text"]["body"] == handover.HANDED_OVER_MESSAGE.en

        sent = dispatch_message(_said(phone, "hello?", seq=45))

    assert sent == []
    get_reply.assert_not_called()


def test_once_it_has_lapsed_the_console_can_take_it_over_again(_console_token, conversations):
    """The other half of the test above: "has to take it over again" is only
    fair if taking it over again works."""
    phone = "60129998045"
    _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)

    taken = client.post(
        "/console/handover",
        json={"key_id": phone, "active": True},
        headers={"X-Console-Token": TOKEN},
    )
    assert taken.status_code == 200

    with patch.object(notify, "send_now"):
        response = client.post(
            "/console/reply",
            json={"key_id": phone, "text": "sorry for the wait"},
            headers={"X-Console-Token": TOKEN},
        )

    assert response.status_code == 200


def test_asking_again_before_it_lapses_still_changes_nothing(conversations):
    """The fix for the two tests above must not turn a customer who asks twice
    into a second takeover -- including late in the idle window, where a fresh
    one would quietly hand the person a whole new idle window."""
    phone = "60129998046"
    _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds - 60)
    before = _row(conversations, phone)

    _take_over(phone)

    after = _row(conversations, phone)
    assert after == before
    assert (after.since, after.last_human_at, after.expires_at) == (
        before.since, before.last_human_at, before.expires_at
    )


def test_a_customer_typing_into_the_silence_does_not_keep_it_alive(conversations):
    """Only the person's own actions count. Somebody still writing to a
    conversation nobody is reading is the failure this ceiling exists for, not
    evidence against it."""
    phone = "60129998036"
    _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds - 30)

    with patch.object(llm, "get_reply", return_value="(the bot should not answer)"):
        dispatch_message(_said(phone, "hello? anyone there?", seq=36))

    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)
    assert handover.active(user_store.get(phone)) is False


def test_a_fresh_takeover_already_counts_as_a_sign_of_life(conversations):
    """Taking it over is itself the person doing something: the idle time is
    counted from the moment it began, and the expiry is on the row from then."""
    phone = "60129998039"
    _customer(phone)

    _take_over(phone)

    fresh = _row(conversations, phone)
    assert time.time() - fresh.since.timestamp() < 5
    assert fresh.expires_at == fresh.since + timedelta(seconds=settings.handover_idle_seconds)


def test_handing_back_leaves_nothing_behind_on_the_row(conversations):
    """Every column of the round, not just the one `active` happens to read
    first. Stale data left on a row is how the next bug gets built."""
    phone = "60129998041"
    _customer(phone)
    _take_over(phone)

    _give_back(phone)

    fresh = _row(conversations, phone)
    assert fresh.state == "ai"
    assert (fresh.via, fresh.since, fresh.last_human_at, fresh.expires_at, fresh.hold) == (
        None, None, None, None, False
    )


def test_touching_a_conversation_the_bot_still_has_stamps_nothing(conversations):
    """`touch` says "the person holding this is still here". There is no person
    holding this one."""
    phone = "60129998042"
    _customer(phone)

    assert handover.touch(user_store.get(phone)) is False

    row = _row(conversations, phone)
    assert row is None or (row.state, row.last_human_at) == ("ai", None)


def test_a_new_idle_ceiling_applies_from_the_next_takeover_or_action(conversations):
    """A judgement about how a room behaves, not a technical constant -- and one
    you want to be able to turn down to a minute while rehearsing, or up when a
    service desk leaves conversations open over lunch. The expiry is written on
    the row when a takeover starts or a colleague acts (DESIGN_WORKBENCH.md 7.3),
    so a new value applies from the next of those, not to a takeover running."""
    phone = "60129998043"
    _customer(phone)
    with patch.object(settings, "handover_idle_seconds", 600):
        _take_over(phone)
    _idle_for(conversations, phone, 90)

    with patch.object(settings, "handover_idle_seconds", 60):
        # Ninety seconds quiet, and still the 600 it was given when it began.
        assert handover.active(user_store.get(phone)) is True
        # A colleague's next action counts the new time from itself.
        assert handover.touch(user_store.get(phone)) is True
        renewed = _row(conversations, phone)
        assert renewed.expires_at == renewed.last_human_at + timedelta(seconds=60)
        # And a takeover begun now is given it from the start.
        _customer("60129998047")
        _take_over("60129998047")
        fresh = _row(conversations, "60129998047")
        assert fresh.expires_at == fresh.since + timedelta(seconds=60)


# -- the default ceiling is a day (task 42.2) ------------------------------------
#
# D2 / Q7 of the CRM phase-two design: a colleague keeps the conversation for
# 24 hours after their last action, and there is one takeover however they
# took it. Read off the class default rather than
# `settings`, which a local .env may override.

DEFAULT_IDLE = Settings.model_fields["handover_idle_seconds"].default
# Spelled out, not read off DEFAULT_IDLE: these tests pin the number itself, and
# a default that slid back to two hours must turn them red.
A_DAY = 24 * 60 * 60


def test_the_default_ceiling_is_24_hours():
    assert DEFAULT_IDLE == A_DAY


def test_with_the_default_a_takeover_holds_for_just_under_a_day(conversations):
    phone = "60129998090"
    _customer(phone)
    with patch.object(settings, "handover_idle_seconds", DEFAULT_IDLE):
        _take_over(phone)
        _idle_for(conversations, phone, A_DAY - 60)
        assert handover.active(user_store.get(phone)) is True


def test_with_the_default_a_takeover_lapses_at_exactly_a_day():
    """`<`, so the 24th hour itself is lapsed. Asked for a person and nobody
    came: back with the bot a day later."""
    phone = "60129998091"
    profile = _customer(phone)
    with patch.object(settings, "handover_idle_seconds", DEFAULT_IDLE):
        with patch("app.services.handover.time.time", return_value=1_000_000.0):
            assert handover.begin(profile) is True
        with patch("app.services.handover.time.time", return_value=1_000_000.0 + A_DAY - 1):
            assert handover.active(profile) is True
        with patch("app.services.handover.time.time", return_value=1_000_000.0 + A_DAY):
            assert handover.active(profile) is False


def test_with_the_default_the_crm_is_told_a_day_from_the_last_action(conversations):
    phone = "60129998092"
    _customer(phone)
    with patch.object(settings, "handover_idle_seconds", DEFAULT_IDLE), \
            patch.object(crm_events, "enqueue") as told:
        _take_over(phone)
        taken = handover.hold(user_store.get(phone), via=handover.VIA_CONSOLE)
    acted = _row(conversations, phone).last_human_at.timestamp()

    assert taken["expires_at"] == crm_events.utc(acted + A_DAY)
    assert told.call_args.kwargs["handover"] == {"active": True, "expires_at": crm_events.utc(acted + A_DAY)}


# -- the conversation's row: what is read, what is written (CHAT-TASK-032) -------


def test_a_conversation_that_cannot_be_read_is_not_answered(conversations, caplog):
    """D-1: better silent than talking over a colleague the bot cannot see."""
    phone = "60129998060"
    _customer(phone)
    conversations.fail_reads = True

    with patch.object(llm, "get_reply", return_value="(the bot should not answer)") as get_reply, \
            caplog.at_level(logging.ERROR, logger="app.services.handover"):
        sent = dispatch_message(_said(phone, "how much are they?", seq=60))

    assert sent == []
    get_reply.assert_not_called()
    assert any(record.levelname == "ERROR" for record in caplog.records)


def test_nobody_on_file_is_neither_active_nor_held_and_nothing_is_read(conversations):
    conversations.fail_reads = True

    assert handover.active(None) is False
    assert handover.held(None) is False


def test_held_says_when_the_row_cannot_be_read(conversations):
    """Only `active` and `waiting` swallow a failed read; `held` has a caller
    that must not mistake "cannot tell" for "not held"."""
    profile = _customer("60129998061")
    conversations.fail_reads = True

    with pytest.raises(conversation_store.ConversationUnavailable):
        handover.held(profile)


def test_the_console_list_is_empty_rather_than_an_error_when_the_table_cannot_be_read(conversations):
    _customer("60129998062")
    _take_over("60129998062")
    conversations.fail_reads = True

    assert handover.waiting() == []


def test_the_console_list_names_a_customer_no_longer_on_file_by_key(conversations):
    _customer("60129998063")
    _take_over("60129998063")
    user_store.reset()

    assert handover.waiting() == [
        {
            "key_id": "60129998063",
            "display_name": None,
            "phone": None,
            "bot_id": None,
            "since": _row(conversations, "60129998063").since.timestamp(),
        }
    ]


def test_a_change_the_database_did_not_take_is_told_to_nobody(conversations):
    phone = "60129998064"
    _customer(phone)
    _take_over(phone)
    before = _row(conversations, phone)
    _customer("60129998065")
    conversations.fail_writes = True

    with patch.object(crm_events, "enqueue") as told:
        assert handover.begin(user_store.get("60129998065")) is False
        assert handover.touch(user_store.get(phone)) is False
        assert handover.end(user_store.get(phone)) is False
        assert handover.hold(user_store.get(phone), via=handover.VIA_CONSOLE) is None
        assert handover.park(user_store.get(phone)) is False

    told.assert_not_called()
    assert _row(conversations, phone) == before
    assert _row(conversations, "60129998065") is None


def test_a_reply_does_not_take_over_again_what_was_handed_back(conversations):
    """`touch` decides on the row it has locked: a reply meant for a takeover
    that has just been given back is not a new one."""
    phone = "60129998066"
    _customer(phone)
    _take_over(phone)
    _give_back(phone)

    with patch.object(crm_events, "enqueue") as told:
        assert handover.touch(user_store.get(phone)) is False

    told.assert_not_called()
    assert _row(conversations, phone).state == "ai"
    assert handover.active(user_store.get(phone)) is False


def test_a_reply_does_not_take_over_again_what_lapsed(conversations):
    phone = "60129998067"
    _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)
    lapsed = _row(conversations, phone)

    assert handover.touch(user_store.get(phone)) is False

    assert _row(conversations, phone) == lapsed
    assert handover.active(user_store.get(phone)) is False


def test_only_the_record_object_this_turn_handed_over_counts_as_its_own():
    """What the mid-turn check asks: `request_human_help` is given the object
    the turn holds; the console, the phone app and the seed have objects of their own,
    and outside a turn nothing is remembered at all."""
    phone = "60129998068"
    held_by_the_turn = _customer(phone)

    assert handover.begin(held_by_the_turn) is True
    assert handover.begun_this_turn(held_by_the_turn) is False
    _give_back(phone)

    with handover.turn():
        assert handover.begin(held_by_the_turn) is True
        assert handover.begun_this_turn(held_by_the_turn) is True
        assert handover.begun_this_turn(user_store.get(phone)) is False
        with handover.turn():
            assert handover.begun_this_turn(held_by_the_turn) is False
        assert handover.begun_this_turn(held_by_the_turn) is True
    assert handover.begun_this_turn(held_by_the_turn) is False


def test_a_begin_the_database_did_not_take_is_not_this_turns_own(conversations):
    phone = "60129998069"
    held_by_the_turn = _customer(phone)
    conversations.fail_writes = True

    with handover.turn():
        assert handover.begin(held_by_the_turn) is False
        assert handover.begun_this_turn(held_by_the_turn) is False


def test_the_row_is_the_turns_channels():
    """Found on the channel the turn serves, and outside a turn on none, as the
    record itself is (`resolve.filing_channel`)."""
    profile = _customer("60129998070")
    with resolve.serving(None), pytest.raises(resolve.ChannelUnavailable):
        handover.active(profile)


# -- a management number's `#hold`, and what `#list` shows (CHAT-TASK-019) -------


def test_a_park_starts_a_round_by_admin_held_for_30_days_and_tells_the_crm(conversations):
    phone = "60129998071"
    profile = _customer(phone)

    with patch.object(crm_events, "enqueue") as told:
        assert handover.park(profile, reason="#hold") is True

    row = _row(conversations, phone)
    assert (row.state, row.via, row.hold, row.round_no) == ("human", "admin", True, 1)
    assert row.expires_at == row.since + timedelta(days=30)
    assert [call.args[0] for call in told.call_args_list] == ["handover_changed"]
    assert told.call_args.kwargs["handover"] == {
        "active": True,
        "expires_at": crm_events.utc(row.expires_at.timestamp()),
    }
    assert handover.mode(profile) == handover.MODE_HOLD
    assert handover.active(profile) is True


def test_every_change_the_crm_is_told_of_names_the_records_key(conversations):
    """CHAT-TASK-098: the conversation the event names is the row just changed, found by the record's `key_id`."""
    hidden = "MY.4f9a2c7e"
    profile = _customer(hidden)

    with patch.object(crm_events, "enqueue") as told:
        assert handover.begin(profile) is True
        assert handover.hold(user_store.get(hidden), via=handover.VIA_CONSOLE) is not None
        assert handover.end(user_store.get(hidden)) is True

    assert [call.args[0] for call in told.call_args_list] == ["handover_changed"] * 3
    assert [call.kwargs["key_id"] for call in told.call_args_list] == [hidden] * 3


def test_a_park_keeps_the_via_of_a_round_already_in_progress(conversations):
    """031's rule: `#hold` on a round under way keeps who started it."""
    phone = "60129998072"
    _customer(phone)
    _take_over(phone)

    with patch.object(crm_events, "enqueue") as told:
        assert handover.park(user_store.get(phone)) is True

    row = _row(conversations, phone)
    assert (row.state, row.via, row.hold, row.round_no) == ("human", "customer", True, 1)
    assert [call.args[0] for call in told.call_args_list] == ["handover_changed"]


def test_a_park_needs_no_customer_record_only_the_key(conversations):
    """The row is found by `key_id`: a takeover nobody filed a record for can be held too."""
    blank = user_store.get_or_create("60129998073")

    assert handover.park(blank) is True

    assert _row(conversations, "60129998073").hold is True
    assert user_store.get("60129998073") is None


def test_a_park_the_database_did_not_take_is_false_and_told_to_nobody(conversations):
    profile = _customer("60129998074")
    conversations.fail_writes = True

    with patch.object(crm_events, "enqueue") as told:
        assert handover.park(profile) is False
        assert handover.park(None) is False

    told.assert_not_called()


def test_the_mode_is_who_has_the_conversation_now(conversations):
    phone = "60129998075"
    profile = _customer(phone)
    assert handover.mode(profile) == handover.MODE_AI
    assert handover.mode(None) == handover.MODE_AI

    _take_over(phone)
    assert handover.mode(profile) == handover.MODE_REQUESTED
    handover.touch(profile)
    assert handover.mode(profile) == handover.MODE_HUMAN
    handover.park(profile)
    assert handover.mode(profile) == handover.MODE_HOLD
    handover.end(profile)
    assert handover.mode(profile) == handover.MODE_AI


def test_a_lapsed_round_nobody_has_ended_is_the_ais_mode(conversations):
    phone = "60129998076"
    profile = _customer(phone)
    _take_over(phone)
    _idle_for(conversations, phone, settings.handover_idle_seconds + 60)

    assert handover.mode(profile) == handover.MODE_AI
    assert handover.held(profile) is True


def test_the_mode_says_when_the_row_cannot_be_read(conversations):
    profile = _customer("60129998077")
    conversations.fail_reads = True

    with pytest.raises(conversation_store.ConversationUnavailable):
        handover.mode(profile)


# -- who started it, and who is told (CHAT-TASK-021) -------------------------------


def test_a_customer_asking_in_their_own_words_is_recorded_as_the_customer(conversations):
    phone = "60129998081"
    _customer(phone)

    with patch.object(llm, "get_reply", return_value="(the bot should not answer)"):
        dispatch_message(_said(phone, "can I speak to a human please", seq=81))

    row = _row(conversations, phone)
    assert (row.state, row.via) == ("requested", "customer")


def test_the_bot_handing_over_is_recorded_as_the_tool(conversations):
    phone = "60129998082"
    profile = _customer(phone)

    with local.serving(get_bot("retail"), profile):
        assert human.request_human_help("needs a manager") == human.HANDED_OVER

    row = _row(conversations, phone)
    assert (row.state, row.via) == ("requested", "tool")


def test_the_console_taking_over_is_a_colleague_already_on_it(_console_token, conversations):
    phone = "60129998083"
    _customer(phone)
    events.clear()

    with patch.object(crm_events, "enqueue") as told:
        taken = client.post(
            "/console/handover", json={"key_id": phone, "active": True}, headers={"X-Console-Token": TOKEN}
        )

    row = _row(conversations, phone)
    assert taken.status_code == 200
    assert taken.json() == {
        "customers": [{"key_id": phone, "display_name": "Kelvin Peng", "bot_id": "retail", "since": row.since.timestamp()}]
    }
    assert (row.state, row.via, row.round_no) == ("human", "console", 1)
    assert row.last_human_at == row.since
    told.assert_called_once()
    assert told.call_args.args[0] == "handover_changed"
    assert told.call_args.kwargs["occurred_at"] == row.since.timestamp()
    assert told.call_args.kwargs["handover"] == {
        "active": True,
        "expires_at": crm_events.utc(row.since.timestamp() + settings.handover_idle_seconds),
    }
    started = [e for e in events.since(0) if e.tool == handover.HANDOVER_TOOL]
    assert [e.type for e in started] == [events.TOOL_START]
    assert started[0].input["reason"] == "taken over from the console"
    events.clear()


def test_taking_over_again_on_the_console_renews_the_round(_console_token, conversations):
    """An accepted change: pressing it again on a conversation already taken
    used to do nothing; it is a colleague's action now, and renews the round."""
    phone = "60129998084"
    _customer(phone)
    client.post("/console/handover", json={"key_id": phone, "active": True}, headers={"X-Console-Token": TOKEN})
    _idle_for(conversations, phone, 600)
    before = _row(conversations, phone)
    events.clear()

    with patch.object(crm_events, "enqueue") as told:
        client.post("/console/handover", json={"key_id": phone, "active": True}, headers={"X-Console-Token": TOKEN})

    after = _row(conversations, phone)
    assert (after.round_no, after.since, after.via) == (before.round_no, before.since, "console")
    assert after.last_human_at > before.last_human_at
    assert after.expires_at == after.last_human_at + timedelta(seconds=settings.handover_idle_seconds)
    told.assert_called_once()
    assert told.call_args.kwargs["handover"] == {
        "active": True,
        "expires_at": crm_events.utc(after.expires_at.timestamp()),
    }
    # A renewal, not a start: the console's span is already open.
    assert [e for e in events.since(0) if e.tool == handover.HANDOVER_TOOL] == []
    events.clear()


def test_the_console_taking_over_what_a_customer_asked_for_keeps_their_via(_console_token, conversations):
    """031's rule for a colleague acting on a round in progress: it is theirs now, started by whoever started it."""
    phone = "60129998085"
    _customer(phone)
    _take_over(phone)

    client.post("/console/handover", json={"key_id": phone, "active": True}, headers={"X-Console-Token": TOKEN})

    row = _row(conversations, phone)
    assert (row.state, row.via, row.round_no) == ("human", "customer", 1)


@pytest.fixture
def subscribers():
    """The subscriber list, put back as it was after the test."""
    with patch.object(handover, "_subscribers", list(handover._subscribers)):
        yield


def test_every_committed_change_is_told_to_the_subscribers(subscribers, conversations):
    phone = "60129998086"
    profile = _customer(phone)
    heard = []
    handover.subscribe(heard.append)

    assert handover.begin(profile, reason="wants a person") is True
    assert handover.begin(profile) is True  # a round already: no change told
    assert handover.touch(profile) is True
    held = handover.hold(profile, reason="taken over on the console", via=handover.VIA_CONSOLE)
    assert handover.park(profile, reason="#hold") is True
    parked = _row(conversations, phone)
    ended_at = time.time()
    with patch("app.services.handover.time.time", return_value=ended_at):
        assert handover.end(profile) is True
    assert handover.end(profile) is False  # nobody held it: no change told

    assert [change.function for change in heard] == ["begin", "touch", "hold", "park", "end"]
    begun = heard[0]
    assert begun.profile is profile
    assert (begun.before.round_no, begun.after.round_no, begun.after.state) == (0, 1, "requested")
    assert begun.at == begun.after.since.timestamp()
    assert begun.reason == "wants a person"
    assert heard[2].at == heard[2].after.last_human_at.timestamp()
    assert crm_events.utc(heard[2].at) == held["occurred_at"]
    assert heard[2].reason == "taken over on the console"
    assert heard[3].after == parked
    assert heard[3].at == parked.last_human_at.timestamp()
    assert heard[4].before.state == "human" and heard[4].after.state == "ai"
    assert heard[4].at == ended_at
    assert heard[4].after == _row(conversations, phone)


def test_a_change_that_was_not_committed_is_told_to_no_subscriber(subscribers, conversations):
    profile = _customer("60129998087")
    heard = []
    handover.subscribe(heard.append)
    conversations.fail_writes = True

    handover.begin(profile)
    handover.hold(profile, via=handover.VIA_CONSOLE)
    handover.park(profile)
    handover.end(profile)

    assert heard == []


def test_a_subscriber_that_fails_stops_neither_the_others_nor_the_answer(subscribers, caplog):
    phone = "60129998088"
    profile = _customer(phone)
    heard = []

    def fails(change):
        raise RuntimeError(f"cannot reach {change.profile.key_id}")

    handover.subscribe(fails)
    handover.subscribe(heard.append)

    with patch.object(crm_events, "enqueue") as told, \
            caplog.at_level(logging.ERROR, logger="app.services.handover"):
        assert handover.begin(profile, reason="wants a person") is True

    assert [change.function for change in heard] == ["begin"]
    told.assert_called_once()
    failures = [record.getMessage() for record in caplog.records if record.levelname == "ERROR"]
    assert len(failures) == 1
    assert phone not in failures[0]


def test_a_hold_must_name_who_acted(conversations):
    """No default source: every caller names itself, and nothing is written for one that does not."""
    phone = "60129998089"
    profile = _customer(phone)

    with pytest.raises(TypeError):
        handover.hold(profile)

    assert _row(conversations, phone) is None


# -- against a real MySQL (CHAT-TASK-032) -----------------------------------------
#
# The same rules on the real store: an empty database migrated to head, one
# tenant with one channel, and `handover`'s clock in the test's hands rather
# than `time.time` moved for everyone.

DATABASE_PHONE = "60100000001"


@pytest.fixture
def on_a_database(mysql_url, monkeypatch):
    """A turn on a channel of a freshly migrated database; yields `handover`'s clock to set."""
    at_head(monkeypatch, mysql_url, "demo")
    tenant, [channel_id] = _tenant_with_channels(mysql_url, "first-example", "100000000000001")
    channel = resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id="100000000000001",
        status="active",
        tenant_id=tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
    )
    clock = [float(int(time.time()))]
    with patch.object(settings, "mysql_url", mysql_url), \
            patch.object(settings, "handover_idle_seconds", A_DAY), \
            patch.object(handover, "_now", lambda: clock[0]), \
            resolve.serving(channel):
        yield clock


def _stored(phone: str = DATABASE_PHONE):
    return conversation_store.get(resolve.filing_channel(), phone)


@pytest.mark.integration
def test_on_the_database_asking_for_a_person_silences_the_bot_and_a_quiet_day_gives_it_back(on_a_database):
    clock = on_a_database
    profile = _customer(DATABASE_PHONE)

    assert handover.begin(profile, reason="wants a person") is True

    row = _stored()
    assert (row.state, row.via, row.since, row.round_no) == ("requested", "customer", _at(clock[0]), 1)
    assert row.expires_at == _at(clock[0]) + timedelta(seconds=A_DAY)
    clock[0] += A_DAY - 1
    assert handover.active(profile) is True
    clock[0] += 1
    assert handover.active(profile) is False
    # Lapsed, not yet ended: the phone app's hand-back still counts it as held.
    assert handover.held(profile) is True


@pytest.mark.integration
def test_on_the_database_a_colleagues_reply_renews_the_day(on_a_database):
    clock = on_a_database
    profile = _customer(DATABASE_PHONE)
    handover.begin(profile)
    clock[0] += A_DAY - 60

    assert handover.touch(profile) is True

    row = _stored()
    assert (row.state, row.last_human_at) == ("human", _at(clock[0]))
    assert row.expires_at == _at(clock[0]) + timedelta(seconds=A_DAY)
    clock[0] += A_DAY - 60
    assert handover.active(profile) is True


@pytest.mark.integration
def test_on_the_database_a_reply_does_not_take_over_again_what_ended_or_lapsed(on_a_database):
    clock = on_a_database
    profile = _customer(DATABASE_PHONE)
    handover.begin(profile)
    assert handover.end(profile) is True

    assert handover.touch(profile) is False
    assert _stored().state == "ai"

    handover.begin(profile)
    lapsed_at = clock[0] + A_DAY + 1
    clock[0] = lapsed_at
    before = _stored()

    assert handover.touch(profile) is False
    assert _stored() == before
    assert handover.active(profile) is False


@pytest.mark.integration
def test_on_the_database_a_console_hold_answers_with_the_committed_row(on_a_database):
    clock = on_a_database
    profile = _customer(DATABASE_PHONE)

    taken = handover.hold(profile, reason="taken over on the console", via=handover.VIA_CONSOLE)

    row = _stored()
    assert (row.state, row.via, row.last_human_at) == ("human", "console", _at(clock[0]))
    assert taken == {
        "active": True,
        "expires_at": crm_events.utc(row.expires_at.timestamp()),
        "occurred_at": crm_events.utc(row.last_human_at.timestamp()),
    }
    assert taken["expires_at"] == crm_events.utc(clock[0] + A_DAY)


@pytest.mark.integration
def test_on_the_database_a_park_holds_for_30_days_by_admin_and_ends(on_a_database):
    """CHAT-TASK-019: a management number's `#hold` and `#bot` on the real row."""
    clock = on_a_database
    profile = _customer(DATABASE_PHONE)

    assert handover.park(profile, reason="#hold") is True

    row = _stored()
    assert (row.state, row.via, row.hold, row.round_no) == ("human", "admin", True, 1)
    assert row.expires_at == _at(clock[0]) + timedelta(days=30)
    clock[0] += 29 * A_DAY
    assert handover.mode(profile) == handover.MODE_HOLD
    assert handover.end(profile) is True
    assert (_stored().state, _stored().hold) == ("ai", False)
    assert handover.mode(profile) == handover.MODE_AI


@pytest.mark.integration
def test_on_an_unreachable_database_the_bot_does_not_answer():
    channel = resolve.ResolvedChannel(
        id=1,
        phone_number_id="100000000000001",
        status="active",
        tenant_id=1,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
    )
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"), resolve.serving(channel):
        profile = _customer(DATABASE_PHONE)
        assert handover.active(profile) is True
        assert handover.waiting() == []
        assert handover.begin(profile) is False


# -- a photo the bot was never shown -------------------------------------------


def _photo(seq: int, caption: str | None = None) -> dict:
    image = {"id": f"media-{seq}", "mime_type": "image/png"}
    if caption is not None:
        image["caption"] = caption
    return {"id": f"wamid.photo.{seq}", "from": PHONE, "type": "image", "image": image}


def _asked(message: dict, stop_reason: str = "end_turn"):
    """The call the model was sent for `message`, or None if it was not asked."""
    response = _assistant_message([BetaTextBlock(type="text", text="The Sony WF-C710N.")], stop_reason)
    with (
        patch.object(llm, "get_tools", return_value=[]),
        patch("app.routers.whatsapp_webhook._fetch_photo", return_value=llm.Image(b"x", "image/png")),
        patch.object(llm._client.messages, "create", return_value=response) as create,
    ):
        dispatch_message(message)
    return create.call_args


def _told_it_saw_a_photo() -> bool:
    call = _asked(_said(PHONE, "so which model is it?", 90))
    return llm.PHOTO_SEEN_EARLIER in call.kwargs["system"][-1]["text"]


def test_a_photo_the_bot_answered_is_one_it_saw():
    _customer()
    _asked(_photo(1, "what is this?"))

    assert _told_it_saw_a_photo()


def test_a_photo_a_colleague_answered_is_not_one_the_bot_saw():
    """A colleague's reply is filed as the assistant's: told it had seen the
    picture, the model would stand by what the colleague read off it."""
    _customer()
    _take_over()
    assert _asked(_photo(1)) is None
    profile = user_store.get(PHONE)
    profile.add_message("assistant", "Hi, Ali here, that is the Sony")
    user_store.save(profile)
    _give_back()

    assert not _told_it_saw_a_photo()


def test_a_photo_the_model_gave_no_answer_to_is_not_one_it_saw():
    _customer()
    _asked(_photo(1), stop_reason="refusal")

    assert not _told_it_saw_a_photo()
