"""A channel with one bot is answered by that bot, from the first message on (DESIGN.md section 5.1).

The channel's bot was written by the onboarding commands and read by nobody: on
production, which has no industry demo tenant, every message was answered with
the demo list, and an empty one. Each call here goes through the app, signed as
Meta signs, on a production instance; the model alone is stood in for.
"""
import hashlib
import hmac
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.bots import registry
from app.config import settings
from app.main import app
from app.routers import whatsapp_webhook
from app.services import handover, llm, whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve

client = TestClient(app)

SECRET = "demo-secret-single"
PHONE = "60123450412"
REPLY = "Hi, I'm the AI assistant."


def _bot(bot_id: str, name: str) -> registry.BotConfig:
    text = {"zh": name, "en": name, "ms": name}
    return registry.BotConfig(
        id=bot_id, name=text, menu_title=name, description=text, icon="x", disclaimer=text, persona_prompt=name,
        quick_questions=[],
    )


def _channel(phone_number_id: str, slug: str, bot_key: str | None, **others) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-3:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=int(phone_number_id[-3:]),
        tenant_slug=slug,
        tenant_status="active",
        app_id="1000000412",
        business_token="demo-token-single",
        app_secret=SECRET,
        reply_scope="everyone",
        **{"bot_selection": "single", "bot_key": bot_key, **others},
    )


ACME = _channel("3000000412", "acme", "desk")
# Another tenant's channel, whose bot has the same key.
BETA = _channel("3000000413", "beta", "desk")


@pytest.fixture
def tenants(monkeypatch):
    """The production instance's database: each tenant's active bots, and its channels by number."""
    bots = {"acme": [_bot("desk", "Acme"), _bot("night", "Acme at night")], "beta": [_bot("desk", "Beta")]}
    channels = {channel.phone_number_id: channel for channel in (ACME, BETA)}
    monkeypatch.setattr(settings, "chatbot_env", registry.PRODUCTION)
    monkeypatch.setattr(registry, "read_bots", lambda slug=None, env=None: bots.get(slug, []))
    monkeypatch.setattr(resolve, "read_channel", channels.get)
    registry._cache.clear()
    yield SimpleNamespace(bots=bots, channels=channels)
    registry._cache.clear()


@pytest.fixture
def seen():
    accepted = httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
    with patch.object(whatsapp.httpx, "post", return_value=accepted) as post, \
            patch.object(llm, "get_reply", return_value=REPLY) as asked:
        yield SimpleNamespace(post=post, asked=asked)


_seq = iter(range(1, 1_000_000))


def _typing(post: Mock) -> int:
    """How many read marks went out, each with its typing indicator."""
    return sum("typing_indicator" in call.kwargs["json"] for call in post.call_args_list)


def _edit(message: dict) -> dict:
    return {"original_message_id": "wamid.single.0", "message": message}


def _send(kind: str, block, channel=ACME) -> None:
    """One message from the customer on `channel`."""
    message = {"id": f"wamid.single.{next(_seq)}", "from": PHONE, "timestamp": "1760000000", "type": kind, kind: block}
    metadata = {"display_phone_number": "60100000000", "phone_number_id": channel.phone_number_id}
    value = {"messaging_product": "whatsapp", "metadata": metadata, "messages": [message]}
    payload = {"object": "whatsapp_business_account",
               "entry": [{"id": "2000000001", "changes": [{"field": "messages", "value": value}]}]}
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    answer = client.post("/webhook/whatsapp", content=body, headers={"X-Hub-Signature-256": f"sha256={signature}"})
    assert answer.status_code == 200


def _sent(post: Mock) -> list[dict]:
    """The messages sent, without the read marks and typing indicators."""
    return [call.kwargs["json"] for call in post.call_args_list if "status" not in call.kwargs["json"]]


def _texts(post: Mock) -> list[str]:
    return [payload["text"]["body"] for payload in _sent(post)]


def _record(channel=ACME):
    with resolve.serving(channel):
        return user_store.get(PHONE)


def test_a_strangers_first_words_are_answered_by_the_channels_bot(tenants, seen):
    _send("text", {"body": "hi, how much is a website?"})

    assert _texts(seen.post) == [REPLY]
    bot, _profile, history = seen.asked.call_args.args[:3]
    assert bot.persona_prompt == "Acme"
    assert [said.content for said in history][:1] == ["hi, how much is a website?"]
    assert _record().bot_id == "desk"
    assert _record().phone == PHONE


def test_two_tenants_bots_of_one_key_are_told_apart(tenants, seen):
    for channel, name in ((ACME, "Acme"), (BETA, "Beta")):
        _send("text", {"body": "hi"}, channel)
        assert seen.asked.call_args.args[0].persona_prompt == name


@pytest.mark.parametrize("word", ["menu", "菜单", " MENU "])
def test_menu_is_a_word_like_any_other(tenants, seen, word):
    _send("text", {"body": "hi"})
    conversation = _record().conversation_id
    _send("text", {"body": word})

    assert _texts(seen.post) == [REPLY, REPLY]
    assert _record().conversation_id == conversation
    assert [said.content for said in _record().history] == ["hi", REPLY, word, REPLY]


def test_a_strangers_sticker_gets_the_line_and_no_demo_list(tenants, seen):
    _send("sticker", {"id": "m-1"})

    assert _texts(seen.post) == [whatsapp_webhook.UNSUPPORTED_TYPE_MESSAGE.pick(None)]
    seen.asked.assert_not_called()


@pytest.mark.parametrize("known", [False, True])
def test_a_reaction_is_not_answered(tenants, seen, known):
    if known:
        _send("text", {"body": "hi"})
        seen.post.reset_mock()

    _send("reaction", {"message_id": "wamid.out.1", "emoji": "👍"})

    assert _sent(seen.post) == []


def test_a_reaction_is_not_told_the_limit_nor_counted(tenants, seen):
    with patch.object(session_store, "check_and_increment_daily_count", return_value=False) as counted:
        _send("reaction", {"message_id": "wamid.out.1", "emoji": "👍"})

    counted.assert_not_called()
    assert seen.post.call_args_list == []


@pytest.mark.parametrize(
    "edited",
    [{"type": "text", "text": {"body": " 5 units, not 3 "}}, {"type": "image", "image": {"caption": "5 units, not 3"}}],
)
def test_an_edit_is_answered_by_its_new_words(tenants, seen, edited):
    _send("text", {"body": "3 units please"})
    _send("edit", _edit(edited))

    assert _texts(seen.post) == [REPLY, REPLY]
    assert [said.content for said in _record().history] == ["3 units please", REPLY, "[edited] 5 units, not 3", REPLY]


def test_an_edit_that_is_only_asking_for_a_person_is_heard(tenants, seen):
    _send("text", {"body": "hi"})
    _send("edit", _edit({"type": "text", "text": {"body": "human please"}}))

    assert seen.asked.call_count == 1
    with resolve.serving(ACME):
        assert handover.active(user_store.get(PHONE))


@pytest.mark.parametrize("kind", ["edit", "revoke"])
def test_an_edit_and_a_message_taken_back_open_no_window(kind):
    """Meta's documents do not say they do (`_last_message_now`)."""
    assert kind in whatsapp_webhook.NOT_CUSTOMER_WRITING


def test_an_edit_answers_the_category_menu_by_its_new_words():
    message = {"type": "edit", "edit": _edit({"type": "text", "text": {"body": "Sales"}})}
    told = whatsapp_webhook._menu_words(message, "")
    assert told == whatsapp_webhook._menu_words({"type": "text", "text": {"body": "Sales"}}, "")


@pytest.mark.parametrize("asked_for_a_person", [None, "before", "after"])
def test_starting_over_while_the_model_thinks_drops_the_answer_unless_a_person_was_asked_for_since(
    tenants, seen, asked_for_a_person
):
    ended = []  # an error in `think` is swallowed on the way and would look like nothing sent

    def think(bot, profile, history, **attached):
        if asked_for_a_person == "before":
            handover.begin(profile, reason="test")
            assert handover.end(user_store.get(PHONE))
            ended.append(True)
        now = user_store.get(PHONE)
        now.conversation_id = "another"
        user_store.save(now)
        if asked_for_a_person == "after":
            handover.begin(profile, reason="test")
        return REPLY

    _send("text", {"body": "hi"})
    seen.post.reset_mock()
    seen.asked.side_effect = think
    _send("text", {"body": "how much?"})

    assert ended == ([True] if asked_for_a_person == "before" else [])
    assert _texts(seen.post) == ([REPLY] if asked_for_a_person == "after" else [])
    assert "how much?" not in [said.content for said in _record().history]


@pytest.mark.parametrize(
    "kind, block",
    [
        ("revoke", {"original_message_id": "wamid.single.0"}),
        ("edit", _edit({"type": "image", "image": {"id": "m-1"}})),
        ("edit", {}),
        ("edit", None),
    ],
)
def test_a_message_taken_back_or_an_edit_without_words_is_not_answered(tenants, seen, kind, block):
    _send("text", {"body": "hi"})
    seen.post.reset_mock()

    _send(kind, block)

    assert seen.post.call_args_list == []
    assert [said.content for said in _record().history] == ["hi", REPLY]


def test_nobody_is_shown_typing_while_a_person_has_it(tenants, seen):
    _send("text", {"body": "hi"})
    assert _typing(seen.post) == 1
    with resolve.serving(ACME):
        handover.begin(user_store.get(PHONE), reason="test")
    seen.post.reset_mock()

    _send("text", {"body": "hello?"})

    assert seen.post.call_args_list == []
    assert _record().history[-1].content == "hello?"


def test_not_knowing_who_has_it_shows_no_typing_and_answers_all_the_same(tenants, seen):
    failing = Mock(side_effect=[RuntimeError("no database"), False, False, False, False])
    with patch.object(whatsapp_webhook, "_person_has_it", failing):
        _send("text", {"body": "hi"})

    assert _typing(seen.post) == 0
    assert _texts(seen.post) == [REPLY]


def test_a_message_answered_while_the_model_thinks_stays_in_the_history(tenants, seen):
    """Two in a row: the first one's save used to put back the record as it was before the second."""

    def think(bot, profile, history, **attached):
        if history[-1].content == "how much?":
            _send("text", {"body": "for a cafe"})
            return "From RM 1."
        return "A cafe, noted."

    seen.asked.side_effect = think
    _send("text", {"body": "how much?"})

    assert _texts(seen.post) == ["A cafe, noted.", "From RM 1."]
    assert [said.content for said in _record().history] == [
        "for a cafe", "A cafe, noted.", "how much?", "From RM 1.",
    ]


def test_a_person_taking_over_while_the_model_thinks_keeps_the_question_and_drops_the_answer(tenants, seen):
    def think(bot, profile, history, **attached):
        handover.begin(user_store.get(PHONE), reason="test")
        return REPLY

    seen.asked.side_effect = think
    _send("text", {"body": "how much?"})

    assert _sent(seen.post) == []
    assert [said.content for said in _record().history] == ["how much?"]


def test_a_button_from_elsewhere_is_not_answered_with_the_demo_list(tenants, seen):
    _send("interactive", {"type": "button_reply", "button_reply": {"id": "retail", "title": "Retail"}})

    assert _sent(seen.post) == []
    assert _record().bot_id == "desk"


def test_asking_for_a_person_first_thing_hands_over(tenants, seen):
    _send("text", {"body": "can I speak to a human please"})
    _send("text", {"body": "hello?"})

    assert _texts(seen.post) == [handover.HANDED_OVER_MESSAGE.en]
    seen.asked.assert_not_called()


def test_a_channel_given_another_bot_is_answered_by_that_one(tenants, seen):
    _send("text", {"body": "hi"})
    tenants.channels[ACME.phone_number_id] = _channel(ACME.phone_number_id, "acme", "night")
    resolve.clear_cache()

    _send("text", {"body": "still there?"})

    assert seen.asked.call_args.args[0].persona_prompt == "Acme at night"
    assert [said.content for said in _record().history][:2] == ["hi", REPLY]


def test_a_bot_that_is_gone_is_an_apology_and_an_error_not_a_demo_list(tenants, seen, caplog):
    tenants.bots["acme"] = []

    with caplog.at_level(logging.ERROR):
        _send("text", {"body": "hi"})

    assert _texts(seen.post) == [llm.FALLBACK_REPLY.pick(None)]
    assert "its bot 'desk' is not among its tenant's active bots" in caplog.text
    assert PHONE not in caplog.text
