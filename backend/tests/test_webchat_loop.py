"""Asking the model about a web chat sentence, with tools (CHAT-TASK-215): `app.services.webchat_loop`.

DESIGN_INTEGRATION.md 6 and 15.16. The model's client is `llm._web_client`
with its `create` scripted; one lookup (app.services.webchat_query's
`look_up`) and making a card (app.services.webchat_actions' `make_card`) are
stand-ins, their own rules being test_webchat_query.py's and
test_webchat_actions.py's. The sentence's clock is a fake one.
"""
import json
import logging
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import anthropic
import httpx
import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaThinkingBlock, BetaToolUseBlock, BetaUsage

from app.bots.registry import get_bot
from app.integrations import actions
from app.services import llm, webchat_actions
from app.services import webchat_action_text as text
from app.services import webchat_loop as loop
from app.services import webchat_query as query
from app.services.user_store import UserProfile
from app.session_store import Message
from tests.test_webchat_query import CHANNEL, TEXT, _schema, _usable

BOT = get_bot("retail")
BOT_ID = 7
MEMBER = "member-green-tree"

SEARCH = _usable("shop_search_products", description="Products matching a query.")
ITEM = _usable("shop_product_detail", role="catalog.item", schema=_schema(item=TEXT))
REFUND = _usable("shop_request_refund", risk="write_low", schema=_schema(order=TEXT))
CANCEL = _usable("shop_cancel_order", risk="write_high", schema=_schema(order=TEXT))
TOOLS = tuple(query._tool(one) for one in (SEARCH, ITEM, REFUND, CANCEL))

CARD = actions.Shown(
    invocation_id="0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b", status="draft", error_code=None,
    summary="Refund 1 Blue T-shirt (M), RM 59.00", result_text=None, expires_in=600, can_recheck=False,
    member=False, seen=False,
)


class Clock:
    """The sentence's clock, standing still until moved."""

    def __init__(self):
        self.at = 1000.0

    def __call__(self) -> float:
        return self.at


def _message(content: list, stop_reason: str, request_id: str = "msg_test") -> BetaMessage:
    return BetaMessage(
        id=request_id, model="claude-sonnet-5", role="assistant", type="message", stop_reason=stop_reason,
        content=content, usage=BetaUsage(input_tokens=1, output_tokens=1),
    )


def _said(words: str, stop_reason: str = "end_turn") -> BetaMessage:
    return _message([BetaTextBlock(type="text", text=words)], stop_reason)


def _use(call_id: str, name: str, input: dict) -> BetaToolUseBlock:
    return BetaToolUseBlock(type="tool_use", id=call_id, name=name, input=input)


def _asks(*blocks, words: str | None = None, thinking: bool = False) -> BetaMessage:
    """An answer that asks for the tools `blocks`, after some thinking and words if given."""
    content = []
    if thinking:
        content.append(BetaThinkingBlock(type="thinking", thinking="The visitor wants a shirt.", signature="sig-1"))
    if words is not None:
        content.append(BetaTextBlock(type="text", text=words))
    return _message([*content, *blocks], "tool_use")


def _profile(said: str = "Do you have a blue shirt?", *, language: str = "en", member: str | None = None,
             history: list[Message] | None = None) -> UserProfile:
    return UserProfile(
        key_id="wv_0123456789abcdef", conversation_id="conv-1", language=language, web_member=member,
        history=history if history is not None else [Message(role="user", content=said)],
    )


def _offer(*, member: bool = False, tools=TOOLS, names=()) -> query.Offer:
    return query.Offer(BOT_ID, member, tuple(tools), tuple(names))


def _found(name, input) -> query.Looked:
    words = query.encoded({"ok": True, "data": {"name": name, "input": input}})
    return query.Looked(words, len(words.encode("utf-8")), True)


@pytest.fixture
def world():
    """The stand-ins, and what each was asked: `world.requests` the model's, `world.looked` the lookups."""
    clock = Clock()
    made = SimpleNamespace(clock=clock, replies=[], requests=[], looked=[], cards=[], usage=[], recent=[],
                           look=_found, card=lambda **asked: webchat_actions.Made(webchat_actions.UNAVAILABLE),
                           member_now=None, step=0.0)

    def create(**kwargs):
        made.requests.append(kwargs)
        clock.at += made.step
        reply = made.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def look_up(channel, profile, offered, name, input, *, tool_use_id, seconds_left, used_bytes):
        made.looked.append(SimpleNamespace(name=name, input=input, tool_use_id=tool_use_id,
                                           seconds_left=seconds_left, used_bytes=used_bytes))
        return made.look(name, input)

    def make_card(channel, profile, name, input, *, seconds_left, more):
        made.cards.append(SimpleNamespace(name=name, input=input, seconds_left=seconds_left, more=more))
        return made.card(name=name, input=input, more=more, language=profile.language)

    def recent(connection, *, who, now):
        made.who = who
        if isinstance(made.recent, BaseException):
            raise made.recent
        return made.recent

    def member_now(channel, profile, unix):
        return made.member_now

    def usage(bot, model, response, console=True):
        made.usage.append((response.id, console))

    with patch.object(llm._web_client.messages, "create", side_effect=create), \
            patch.object(llm._client.messages, "create", side_effect=AssertionError("WhatsApp's client")), \
            patch.object(llm, "_record_usage", side_effect=usage), \
            patch.object(query, "look_up", side_effect=look_up), \
            patch.object(query, "_member_now", side_effect=member_now), \
            patch.object(webchat_actions, "make_card", side_effect=make_card), \
            patch.object(actions, "recent", side_effect=recent), \
            patch.object(loop, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(object()))), \
            patch.object(loop, "_clock", clock):
        yield made


def _answer(world, profile=None, offered=None, *, started=None) -> loop.Answered:
    return loop.answer(
        BOT, CHANNEL, profile or _profile(), offered or _offer(),
        started=world.clock.at if started is None else started,
    )


def _results(request: dict) -> list[dict]:
    """The tool results the last message of `request` gives."""
    last = request["messages"][-1]
    assert last["role"] == "user"
    return last["content"]


def _told(result: dict) -> dict:
    return json.loads(result["content"])


# --- looking up, and what each request carries


def test_one_lookup_then_the_answer(world):
    first = _asks(_use("t1", SEARCH.name, {"query": "blue shirt"}), words="Let me look.", thinking=True)
    world.replies = [first, _said("We have the **Blue T-shirt** at RM 59.")]
    profile = _profile()

    answered = _answer(world, profile)

    assert answered == loop.Answered("We have the *Blue T-shirt* at RM 59.")
    assert len(world.requests) == 2
    base = [{"role": "user", "content": "Do you have a blue shirt?"}]
    assert world.requests[0]["messages"] == base
    second = world.requests[1]["messages"]
    assert second[:1] == base
    assert second[1]["role"] == "assistant"
    # The blocks as they came, the thinking and its signature with them.
    assert second[1]["content"] is first.content
    assert [block.type for block in second[1]["content"]] == ["thinking", "text", "tool_use"]
    assert second[2] == {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": _found(SEARCH.name, {"query": "blue shirt"}).text}
    ]}
    assert [(one.name, one.input, one.tool_use_id) for one in world.looked] == [
        (SEARCH.name, {"query": "blue shirt"}, "t1")
    ]


def test_two_lookups_then_the_answer_send_the_same_tools_and_prompt_each_time(world):
    first = _asks(_use("t1", SEARCH.name, {"query": "blue shirt"}), thinking=True)
    second = _asks(_use("t2", ITEM.name, {"item": "P-1"}), _use("t3", SEARCH.name, {"query": "red"}))
    world.replies = [first, second, _said("Here it is.")]

    assert _answer(world).reply == "Here it is."

    requests = world.requests
    assert len(requests) == 3
    assert all(request["tools"] == [tool.for_model() for tool in TOOLS] for request in requests)
    assert all(request["system"] == requests[0]["system"] for request in requests)
    assert all("tool_choice" not in request for request in requests)
    assert all(request["model"] == llm.model_for(BOT) for request in requests)
    last = requests[2]["messages"]
    assert last[:3] == requests[1]["messages"]
    assert last[3] == {"role": "assistant", "content": second.content}
    assert [result["tool_use_id"] for result in _results(requests[2])] == ["t2", "t3"]
    # Each lookup is told what the sentence's answers came to before it.
    sizes = [len(_found(one.name, one.input).text.encode("utf-8")) for one in world.looked]
    assert [one.used_bytes for one in world.looked] == [0, sizes[0], sizes[0] + sizes[1]]


def test_the_prompt_is_the_tools_one_with_the_shared_prefix(world):
    world.replies = [_said("Hi.")]

    _answer(world)

    stable, tail = world.requests[0]["system"]
    assert stable == llm.build_web_system_blocks(BOT)[0]
    assert llm.WEB_VISITOR_WITH_TOOLS_TEXT in tail["text"]
    assert llm.WEB_VISITOR_TEXT not in tail["text"]


def test_a_long_history_is_cut_as_the_web_chat_cuts_it(world):
    # Each earlier message alone is over the budget: three bytes a character in UTF-8.
    over = llm.MAX_WEB_HISTORY_BYTES // 3 + 1
    history = [
        Message(role="user", content="甲" * over),
        Message(role="assistant", content="乙" * over),
        Message(role="user", content="现在呢"),
    ]
    world.replies = [_said("好的")]

    _answer(world, _profile(history=history))

    assert world.requests[0]["messages"] == [{"role": "user", "content": "现在呢"}]
    assert world.requests[0]["messages"] == [
        {"role": m.role, "content": m.content} for m in llm._within_web_budget(history)
    ]


def test_names_only_send_no_tools(world):
    world.replies = [_said("Please sign in first.")]

    _answer(world, offered=_offer(tools=(), names=("Where is my order",)))

    assert "tools" not in world.requests[0]
    assert "tool_choice" not in world.requests[0]


# --- how many


def test_the_fourth_ask_says_no_tools(world):
    world.replies = [
        _asks(_use("t1", SEARCH.name, {"query": "a"})),
        _asks(_use("t2", SEARCH.name, {"query": "b"})),
        _asks(_use("t3", SEARCH.name, {"query": "c"})),
        _said("That is all I found."),
    ]

    assert _answer(world).reply == "That is all I found."

    assert ["tool_choice" in request for request in world.requests] == [False, False, False, True]
    assert world.requests[3]["tool_choice"] == {"type": "none"}
    assert world.requests[3]["tools"] == world.requests[0]["tools"]


def test_a_fourth_answer_asking_for_tools_anyway_is_not_run(world):
    asking = _asks(_use("t1", SEARCH.name, {"query": "a"}))
    world.replies = [asking, asking, asking, _asks(_use("t9", SEARCH.name, {"query": "d"}), words="Found it.")]

    assert _answer(world).reply == "Found it."
    assert len(world.requests) == 4
    assert len(world.looked) == 3


def test_calls_past_the_six_are_not_sent_and_still_have_a_result(world):
    many = [_use(f"t{n}", SEARCH.name, {"query": str(n)}) for n in range(1, 8)]
    world.replies = [_asks(*many), _said("Here is what I have.")]

    _answer(world)

    assert [one.tool_use_id for one in world.looked] == ["t1", "t2", "t3", "t4", "t5", "t6"]
    results = _results(world.requests[1])
    assert [result["tool_use_id"] for result in results] == [f"t{n}" for n in range(1, 8)]
    assert results[6]["content"] == query.said(query.NO_MORE)
    # The calls used up: the next ask, only the second, says no tools.
    assert world.requests[1]["tool_choice"] == {"type": "none"}


def test_lookups_never_sent_do_not_count(world):
    world.look = lambda name, input: query.Looked(query.said(query.BAD_INPUT, errors=["input: bad"]))
    world.replies = [_asks(*[_use(f"t{n}", SEARCH.name, {"query": "x"}) for n in range(8)]), _said("Tell me more.")]

    _answer(world)

    assert len(world.looked) == 8
    assert "tool_choice" not in world.requests[1]


def test_a_write_when_the_calls_are_used_up_is_no_more(world):
    lookups = [_use(f"t{n}", SEARCH.name, {"query": "x"}) for n in range(6)]
    world.replies = [_asks(*lookups), _asks(_use("w1", REFUND.name, {"order": "A-1"})), _said("Sorry.")]

    _answer(world)

    assert world.cards == []
    assert _results(world.requests[2])[0]["content"] == query.said(query.NO_MORE)


# --- time


def test_each_wait_is_no_longer_than_what_is_left(world):
    world.step = 15.0
    asking = _asks(_use("t1", SEARCH.name, {"query": "a"}))
    world.replies = [asking, asking, _said("Done looking.")]

    assert _answer(world).reply == "Done looking."

    reads = [request["timeout"].read for request in world.requests]
    assert reads == [40.0, 35.0, 20.0]
    assert all(request["timeout"].connect <= request["timeout"].read for request in world.requests)
    # The lookups are given what is left after each answer came.
    assert [one.seconds_left for one in world.looked] == [35.0, 20.0]


def test_with_under_ten_seconds_left_after_a_lookup_the_model_is_not_asked_again(world):
    world.step = 41.0
    world.replies = [_asks(_use("t1", SEARCH.name, {"query": "a"}))]

    answered = _answer(world)

    assert answered == loop.Answered(llm.UNFINISHED_REPLY.en)
    assert len(world.requests) == 1


@pytest.mark.parametrize(("said", "language", "expected"), [
    ("Do you have a blue shirt?", "en", llm.UNFINISHED_REPLY.en),
    ("有蓝色的 T 恤吗？", "en", llm.UNFINISHED_REPLY.zh),
    ("Ada baju biru tak?", "en", llm.UNFINISHED_REPLY.ms),
], ids=["en", "zh", "ms"])
def test_under_ten_seconds_left_at_the_first_ask_is_unfinished_in_the_visitors_language(world, said, language,
                                                                                        expected):
    answered = _answer(world, _profile(said, language=language), started=world.clock.at - 40.5)

    assert answered == loop.Answered(expected)
    assert answered.failure is None
    assert world.requests == []


def test_exactly_ten_seconds_left_is_still_asked(world):
    world.replies = [_said("Yes, we do.")]

    assert _answer(world, started=world.clock.at - 40.0).reply == "Yes, we do."
    assert world.requests[0]["timeout"].read == 10.0


# --- a write


def _card():
    """A card made, with the words making one gives."""
    def made(*, name, input, more, language):
        return webchat_actions.Made(webchat_actions.CARD, CARD, words=text.ask(language, more=more))
    return made


def test_a_card_made_ends_the_sentence_with_its_words(world):
    world.card = _card()
    world.replies = [_asks(_use("t1", SEARCH.name, {"query": "a"}), _use("w1", REFUND.name, {"order": "A-1"}),
                           words="I have refunded it for you.")]

    answered = _answer(world)

    assert answered == loop.Answered(text.ask("en"), card=CARD)
    assert "refunded" not in answered.reply
    assert len(world.requests) == 1
    assert world.looked == []
    assert [(one.name, one.input, one.more) for one in world.cards] == [(REFUND.name, {"order": "A-1"}, False)]


def test_a_card_held_back_ends_the_sentence_too(world):
    world.card = lambda **asked: webchat_actions.Made(webchat_actions.HELD, words=text.wait("zh"))
    world.replies = [_asks(_use("w1", REFUND.name, {"order": "A-1"}), _use("t1", SEARCH.name, {"query": "a"}),
                           words="好的，已经帮你办了。")]

    answered = _answer(world, _profile("帮我退款", language="zh"))

    assert answered == loop.Answered(text.wait("zh"), held=True)
    assert len(world.requests) == 1
    assert world.looked == []


def test_two_writes_at_once_make_one_card_and_say_one_at_a_time(world):
    world.card = _card()
    world.replies = [_asks(_use("w1", REFUND.name, {"order": "A-1"}), _use("w2", CANCEL.name, {"order": "A-2"}))]

    answered = _answer(world)

    assert [one.name for one in world.cards] == [REFUND.name]
    assert world.cards[0].more is True
    assert text.line("one", "en") in answered.reply
    assert answered.card == CARD


def test_a_preview_refused_is_told_to_the_model_with_the_rest_of_the_answer(world):
    world.card = lambda **asked: webchat_actions.Made(
        webchat_actions.REFUSED, error_code="NOT_ALLOWED", message="Past the 30-day refund period."
    )
    world.replies = [
        _asks(_use("w1", REFUND.name, {"order": "A-1"}), _use("t1", SEARCH.name, {"query": "a"}),
              _use("w2", CANCEL.name, {"order": "A-1"})),
        _said("Sorry, that order is past the refund period."),
    ]

    answered = _answer(world)

    assert answered.reply == "Sorry, that order is past the refund period."
    assert answered.card is None and not answered.held
    assert len(world.cards) == 1
    results = _results(world.requests[1])
    assert [result["tool_use_id"] for result in results] == ["w1", "t1", "w2"]
    assert _told(results[0]) == {"ok": False, "reason": "NOT_ALLOWED", "message": "Past the 30-day refund period."}
    assert [one.tool_use_id for one in world.looked] == ["t1"]
    assert results[2]["content"] == query.said(query.ONE_AT_A_TIME)


def test_a_write_not_available_is_told_to_the_model(world):
    world.replies = [_asks(_use("w1", REFUND.name, {"order": "A-1"})), _said("It cannot be done right now.")]

    _answer(world)

    assert _results(world.requests[1])[0]["content"] == query.said(query.UNAVAILABLE)


def test_a_member_whose_sign_in_just_lapsed_is_signed_out_for_the_whole_answer(world):
    world.member_now = query.SIGNED_OUT
    world.replies = [
        _asks(_use("t1", SEARCH.name, {"query": "a"}), _use("w1", REFUND.name, {"order": "A-1"})),
        _said("Please sign in again."),
    ]

    _answer(world, _profile(member=MEMBER), _offer(member=True))

    assert world.cards == [] and world.looked == []
    assert [result["content"] for result in _results(world.requests[1])] == [query.said(query.SIGNED_OUT)] * 2


def test_a_write_out_of_form_is_skipped_for_the_next(world):
    world.card = _card()
    world.replies = [_asks(_use("w1", REFUND.name, {}), _use("w2", CANCEL.name, {"order": "A-2"}))]

    answered = _answer(world)

    assert [(one.name, one.more) for one in world.cards] == [(CANCEL.name, True)]
    assert answered.card == CARD


def test_a_write_out_of_form_alone_is_told_bad_input_and_the_lookups_run(world):
    world.replies = [_asks(_use("w1", REFUND.name, {}), _use("t1", SEARCH.name, {"query": "a"})), _said("Which order?")]

    _answer(world)

    first = _told(_results(world.requests[1])[0])
    assert first["reason"] == query.BAD_INPUT and first["errors"]
    assert world.cards == []
    assert [one.tool_use_id for one in world.looked] == ["t1"]


# --- the model's side


def _failed() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))


@pytest.mark.parametrize("at", [0, 1, 3], ids=["first", "middle", "last"])
def test_the_model_failing_at_any_ask_is_one_failure_and_the_apology(world, at):
    asking = _asks(_use("t1", SEARCH.name, {"query": "a"}))
    error = _failed()
    world.replies = [asking] * at + [error]

    answered = _answer(world, _profile("有蓝色的吗？"))

    assert answered == loop.Answered(llm.FALLBACK_REPLY.zh, failure=error)
    assert len(world.requests) == at + 1
    assert len(world.usage) == at


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_a_refused_or_cut_off_answer_runs_none_of_its_tools(world, stop_reason):
    world.card = _card()
    world.replies = [_message([_use("t1", SEARCH.name, {"query": "a"}), _use("w1", REFUND.name, {"order": "A-1"})],
                              stop_reason)]

    answered = _answer(world)

    assert answered == loop.Answered(llm.FALLBACK_REPLY.en)
    assert world.looked == [] and world.cards == []


def test_every_ask_has_its_usage_recorded_off_the_console(world):
    world.replies = [
        _asks(_use("t1", SEARCH.name, {"query": "a"})).model_copy(update={"id": "msg_1"}),
        _said("Here.").model_copy(update={"id": "msg_2"}),
    ]

    _answer(world)

    assert world.usage == [("msg_1", False), ("msg_2", False)]


# --- what the prompt is told


def test_the_names_and_the_last_writes_are_in_the_prompt_as_data(world):
    world.recent = [
        actions.Recent("shop_request_refund", "pending", None, "Refund 1 Blue T-shirt (M), RM 59.00"),
        actions.Recent("shop_cancel_order", "failed", "CONFLICT", "Cancel order A-2"),
    ]
    world.replies = [_said("Hi.")]

    _answer(world, _profile(member=MEMBER), _offer(member=True, names=("Where is my order", "我的退款")))

    tail = world.requests[0]["system"][1]["text"]
    data = tail.split(llm.WEB_DATA_NOT_INSTRUCTIONS, 1)[1]
    assert f'{llm.WEB_SIGNED_IN_ONLY}\n["Where is my order","我的退款"]' in data
    recent = json.loads(data.split(f"{llm.WEB_RECENT_WRITES}\n", 1)[1])
    assert recent == [
        {"capability": "shop_request_refund", "status": "pending", "code": None,
         "summary": "Refund 1 Blue T-shirt (M), RM 59.00"},
        {"capability": "shop_cancel_order", "status": "failed", "code": "CONFLICT", "summary": "Cancel order A-2"},
    ]
    assert MEMBER not in tail
    assert world.who == actions.Who(CHANNEL.id, "conv-1", MEMBER)


def test_last_writes_that_cannot_be_read_are_left_out_and_the_sentence_answered(world, caplog):
    world.recent = RuntimeError("the database is away")
    world.replies = [_said("Hi.")]

    with caplog.at_level(logging.ERROR, logger="app.services.webchat_loop"):
        answered = _answer(world, offered=_offer(names=("Where is my order",)))

    assert answered.reply == "Hi."
    tail = world.requests[0]["system"][1]["text"]
    assert llm.WEB_RECENT_WRITES not in tail
    assert llm.WEB_SIGNED_IN_ONLY in tail
    assert any("last writes could not be read (RuntimeError)" in record.getMessage() for record in caplog.records)
    assert "database is away" not in caplog.text


def test_no_names_and_no_writes_leave_the_data_out(world):
    world.replies = [_said("Hi.")]

    _answer(world)

    assert llm.WEB_DATA_NOT_INSTRUCTIONS not in world.requests[0]["system"][1]["text"]
