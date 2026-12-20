"""What the bot looked up and did is kept with what it said, and replayed with it (CHAT-130).

Until now the history was words only. On 2026-12-20 the support bot, on a real
phone, told a customer it had never searched the known issues it had searched a
minute before: nothing in front of the model said it had.
"""
import json
from unittest.mock import patch

import anthropic
import httpx
import pytest
from anthropic import beta_tool
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage
from fastapi.testclient import TestClient

from app.bots.registry import get_bot
from app.config import settings
from app.main import app
from app.routers.whatsapp_webhook import dispatch_message
from app.services import llm, user_store as user_store_module
from app.services.user_store import UserProfile, user_store
from app.session_store import Message, ToolCall

PHONE = "60123450130"
SEARCHED = ToolCall(id="tu_1", name="search", input={"query": "login"}, output="No known issue.")


@beta_tool
def search(query: str) -> str:
    """Search the known issues.

    Args:
        query: What to look for.
    """
    if query == "broken":
        raise RuntimeError("the list is unreadable")
    return "x" * 5000 if query == "everything" else "No known issue."


def _message(content: list, stop_reason: str) -> BetaMessage:
    return BetaMessage(
        id="msg_test", model="claude-haiku-5-5", role="assistant", type="message",
        stop_reason=stop_reason, content=content, usage=BetaUsage(input_tokens=1, output_tokens=1),
    )


def _wants(*queries: str, first: int = 1, stop_reason: str = "tool_use") -> BetaMessage:
    return _message(
        [BetaToolUseBlock(type="tool_use", id=f"tu_{n}", name="search", input={"query": query})
         for n, query in enumerate(queries, first)],
        stop_reason,
    )


def _says(text: str) -> BetaMessage:
    return _message([BetaTextBlock(type="text", text=text)], "end_turn")


def _model(*answers):
    """The bot with `search` as its only tool, the API answering each of `answers` in turn."""
    return (
        patch.object(llm, "get_tools", return_value=[search]),
        patch.object(llm._client.beta.messages, "parse", side_effect=list(answers)),
    )


def _ask(*answers, history=()):
    tools, parse = _model(*answers)
    with tools, parse as sent:
        used = []
        reply = llm.get_reply(get_bot("saas"), UserProfile(key_id=PHONE, phone=PHONE), list(history), used=used)
    return reply, used, sent


# -- what a turn hands back ---------------------------------------------------


def test_a_reply_says_what_was_called_on_the_way_to_it():
    reply, used, _ = _ask(_wants("login"), _says("Nothing on file."))

    assert reply == "Nothing on file."
    assert used == [SEARCHED]


def test_calls_are_kept_in_the_order_they_were_made_parallel_ones_too():
    _, used, _ = _ask(_wants("login", "sso"), _wants("password", first=3), _says("Nothing."))

    assert [(call.id, call.input["query"]) for call in used] == [
        ("tu_1", "login"), ("tu_2", "sso"), ("tu_3", "password"),
    ]


def test_a_turn_with_no_call_says_so():
    reply, used, _ = _ask(_says("Hello!"))

    assert used == []
    assert reply == "Hello!"


def test_the_apology_still_carries_what_was_done_before_the_failure():
    """The ticket is open whether or not the sentence about it ever came."""
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    reply, used, _ = _ask(_wants("login"), error)

    assert reply == llm.FALLBACK_REPLY.pick(None)
    assert used == [SEARCHED]


def test_a_call_the_refused_turn_asked_for_is_not_kept():
    _, used, _ = _ask(_wants("login", stop_reason="refusal"))

    assert used == []


def test_a_tool_that_failed_is_kept_as_failed():
    _, used, _ = _ask(_wants("broken"), _says("I could not look that up."))

    (call,) = used
    assert call.is_error


def test_a_long_result_is_kept_short_and_says_it_was_cut():
    _, used, _ = _ask(_wants("everything"), _says("Here."))

    (call,) = used
    assert call.output == "x" * llm.MAX_REMEMBERED_OUTPUT_CHARS + llm.OUTPUT_CUT


# -- what the next turn is shown ----------------------------------------------


HISTORY = [
    Message("user", "I can't log in"),
    Message("assistant", "Nothing on file.", tools=[SEARCHED]),
    Message("user", "open a ticket"),
]


def test_the_next_turn_is_shown_each_call_and_its_result_before_the_words():
    _, _, sent = _ask(_says("Done."), history=HISTORY)

    assert sent.call_args.kwargs["messages"] == [
        {"role": "user", "content": "I can't log in"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "tu_1", "name": "search", "input": {"query": "login"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "tu_1", "content": "No known issue.", "is_error": False}]},
        {"role": "assistant", "content": "Nothing on file."},
        {"role": "user", "content": "open a ticket"},
    ]


def test_with_the_tools_switched_off_the_calls_are_not_shown():
    """The API refuses tool blocks in a request that names no tools."""
    with patch.object(llm, "get_tools", return_value=[]):
        with patch.object(llm._client.messages, "create", return_value=_says("Hi")) as create:
            llm.get_reply(get_bot("saas"), None, list(HISTORY))

    assert create.call_args.kwargs["messages"] == [{"role": m.role, "content": m.content} for m in HISTORY]


# -- what is on file ----------------------------------------------------------


def test_the_calls_survive_being_saved():
    profile = UserProfile(key_id=PHONE, phone=PHONE)
    profile.add_message("user", "I can't log in")
    profile.add_message("assistant", "Nothing on file.", [SEARCHED])

    read = user_store_module._deserialise(user_store_module._serialise(profile))

    assert read.history == profile.history
    assert read.history[1].tools == [SEARCHED]


@pytest.mark.parametrize("tools", [
    None, "search", [None], [{}], [{"id": "tu_1", "name": "search", "input": "login", "output": "x"}],
    [{"id": "tu_1", "name": "search", "input": {}, "output": None}],
    [{"id": "", "name": "search", "input": {}, "output": "x"}],
])
def test_a_call_that_cannot_be_replayed_is_dropped_and_the_words_kept(tools):
    """One malformed block would have the API refuse every message for seven days."""
    raw = json.dumps({"key_id": PHONE, "history": [{"role": "assistant", "content": "Hi", "tools": tools}]})

    assert user_store_module._deserialise(raw).history == [Message("assistant", "Hi")]


def test_a_record_from_before_the_calls_were_kept_still_loads():
    raw = json.dumps({"key_id": PHONE, "history": [{"role": "assistant", "content": "Hi"}]})

    assert user_store_module._deserialise(raw).history == [Message("assistant", "Hi")]


# -- the channels -------------------------------------------------------------


def _support_customer() -> None:
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = "saas"
    user_store.save(profile)


def test_on_whatsapp_the_second_message_is_answered_with_the_first_ones_calls():
    _support_customer()
    tools, parse = _model(_wants("login"), _says("Nothing on file."), _says("Opened."))
    with tools, parse as sent:
        for n, text in enumerate(("I can't log in", "open a ticket")):
            dispatch_message({"id": f"wamid.130.{n}", "from": PHONE, "type": "text", "text": {"body": text}})

    assert user_store.get(PHONE).history[1] == Message("assistant", "Nothing on file.", [SEARCHED])
    assert [type(m["content"]) for m in sent.call_args.kwargs["messages"]] == [str, list, list, str, str]


def test_on_the_web_chat_the_calls_are_kept_and_not_shown_to_the_page():
    _support_customer()
    tools, parse = _model(_wants("login"), _says("Nothing on file."))
    with patch.object(settings, "console_token", "t"), tools, parse:
        with TestClient(app, headers={"X-Console-Token": "t"}) as http:
            sent = http.post(f"/api/chat/{PHONE}/message", json={"message": "I can't log in"})
            page = http.post("/api/chat/identify", json={"phone": PHONE, "lang": "en"})

    assert sent.json() == {"reply": "Nothing on file."}
    assert user_store.get(PHONE).history[1].tools == [SEARCHED]
    assert page.json()["history"][1] == {"role": "assistant", "content": "Nothing on file."}
