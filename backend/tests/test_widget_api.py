"""The web chat window's five endpoints (CHAT-TASK-168): `app.routers.widget`.

DESIGN_WEB_CHAT.md section 5, W-6, section 3's source check and section 13's
endpoints and codes. The app is the demo instance's with WEB_CHAT_ENABLED on;
whether the routes are mounted at all is test_instance.py's. As in
test_webchat_turn.py, the record is the user store's against
test_user_store.py's stand-in Redis, the limits are in memory, the audit log
writes to test_audit.py's fake connection, and the bot is the industry demo's
hotel; the channel is read from a dictionary in place of the database, and
only the model's client is replaced.
"""
import copy
import dataclasses
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaUsage
from fastapi.testclient import TestClient

from app.bots import registry as bots_registry
from app.config import settings
from app.integrations import channel_identity
from app.main import create_app
from app.routers import widget
from app.routers.chat import GREETING_SUFFIX
from app.services import audit, human_request, llm
from app.services import webchat_limits as wl
from app.services import webchat_turn as turn
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_user_store import FakeRedis

SITE_KEY = "ws_0123456789abcdef01234567"
OTHER_SITE_KEY = "ws_fedcba9876543210fedcba98"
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
    site_key=SITE_KEY,
    allowed_origins=("https://www.example.com",),
    contact_number="60123456789",
    privacy_url="https://www.example.com/privacy",
    site_daily_limit=1000,
)
SOURCE = "198.51.100.7"
REPLY = "Our deluxe room is RM 300 a night."
SAME_ORIGIN = {"Sec-Fetch-Site": "same-origin"}
MESSAGE_ID = "6f1c2a8e-3b4d-4c5e-9f60-718293a4b5c6"
OTHER_MESSAGE_ID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"

CONFIG = f"{widget.PREFIX}/config"
CONVERSATIONS = f"{widget.PREFIX}/conversations"
MESSAGES = f"{widget.PREFIX}/messages"
END = f"{widget.PREFIX}/conversations/end"
QUERY = {"site_key": SITE_KEY}


def _message(text: str = REPLY) -> BetaMessage:
    return BetaMessage(
        id="msg_widget",
        model="claude-sonnet-5",
        role="assistant",
        type="message",
        stop_reason="end_turn",
        content=[BetaTextBlock(type="text", text=text)],
        usage=BetaUsage(input_tokens=1, output_tokens=1),
    )


@pytest.fixture
def world():
    """The stores the flow uses, each a stand-in, and the channels by site_key in place of the database."""
    fake = FakeRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: fake)
    limits = wl.WebchatLimits()
    limits._url = ""
    conn = FakeConnection()
    channels = {SITE_KEY: CHANNEL}
    reads = []

    def read_web_channel(site_key):
        reads.append(site_key)
        return channels.get(site_key)

    with patch.object(visitor, "user_store", store), patch.object(turn, "user_store", store), \
            patch.object(turn, "webchat_limits", limits), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(resolve, "read_web_channel", read_web_channel), \
            patch.object(llm._web_client.messages, "create", return_value=_message()) as model:
        yield SimpleNamespace(
            fake=fake, store=store, limits=limits, conn=conn, model=model, channels=channels, reads=reads,
        )
    audit.forget_arrival()


@pytest.fixture
def http(world):
    """The demo instance's app with the web chat on and the business systems off, from SOURCE, with no source
    headers of its own. test_widget_actions_api.py has them on."""
    with patch.object(settings, "business_systems_enabled", False):
        with patch.object(settings, "web_chat_enabled", True):
            app = create_app()
        with TestClient(app, headers={"X-Real-IP": SOURCE}) as client:
            yield client


def _bot():
    return bots_registry.tenant_bot(CHANNEL.tenant_slug, CHANNEL.bot_key)


def _bearer(credential: str) -> dict:
    return {"Authorization": f"Bearer {credential}"}


def _post(http, path, body=None, *, credential=None, headers=SAME_ORIGIN, query=QUERY):
    sent = dict(headers)
    if credential is not None:
        sent.update(_bearer(credential))
    return http.post(path, params=query, json={} if body is None else body, headers=sent)


def _open(http, language="en") -> str:
    response = _post(http, CONVERSATIONS, {"language": language})
    assert response.status_code == 201, response.text
    return response.json()["credential"]


def _send(http, credential, text, message_id=MESSAGE_ID, **kwargs):
    return _post(http, MESSAGES, {"message_id": message_id, "text": text}, credential=credential, **kwargs)


def _read(http, credential):
    return http.get(MESSAGES, params=QUERY, headers=_bearer(credential))


def _profile(credential):
    with resolve.serving(CHANNEL):
        return visitor.find(credential)


def _lines(conn):
    return [(params[4], params[5]) for _, params in conn.writes("chat_messages")]


def _detail(response) -> str:
    return response.json()["detail"]


def _no_store(response) -> None:
    assert response.headers.get("cache-control") == "no-store", response.request.url
    assert not [name for name in response.headers if name.lower().startswith("access-control-")]


def _slots_are_free(limits) -> bool:
    taken = [limits.take_slot() for _ in range(wl.SLOTS)]
    for each in taken:
        if each:
            limits.release_slot()
    return all(taken)


def _lock_is_free(limits, credential) -> bool:
    try:
        lock = limits.take_conversation(CHANNEL, visitor.visitor_id(credential), "probe")
    except wl.ConversationBusy:
        return False
    limits.release_conversation(lock)
    return True


def _snapshot(world):
    """What a refused request must leave as it was: Redis, its calls, the log, the counts and the model."""
    return (
        dict(world.fake.values), world.fake.calls, list(world.conn.statements),
        copy.deepcopy(world.limits._counts), world.model.call_count,
    )


# --- a conversation from start to end


def test_open_send_read_back_and_end(world, http):
    opened = _post(http, CONVERSATIONS, {"language": "en"})
    assert opened.status_code == 201
    assert set(opened.json()) == {"credential"}
    credential = opened.json()["credential"]
    assert visitor.is_credential(credential)

    sent = _send(http, credential, "  Do you have a room tonight?  ")
    assert sent.status_code == 200
    assert sent.json() == {"reply": REPLY, "person": False, "action": None, "held": False}
    assert world.model.call_args.kwargs["messages"][-1] == {"role": "user", "content": "Do you have a room tonight?"}
    assert _lines(world.conn) == [
        ("assistant", turn.greeting(_bot(), "en")),
        ("user", "Do you have a room tonight?"),
        ("assistant", REPLY),
    ]

    read = _read(http, credential)
    assert read.status_code == 200
    assert read.json() == {"messages": [
        {"role": "user", "content": "Do you have a room tonight?"},
        {"role": "assistant", "content": REPLY},
    ]}

    ended = _post(http, END, {}, credential=credential)
    assert (ended.status_code, ended.content) == (204, b"")
    assert _profile(credential) is None

    for after in (_read(http, credential), _send(http, credential, "Hello?", OTHER_MESSAGE_ID)):
        assert (after.status_code, _detail(after)) == (401, "conversation_ended")
    again = _post(http, END, {}, credential=credential)
    assert again.status_code == 204
    for response in (opened, sent, read, ended, again):
        _no_store(response)


def test_the_same_message_id_again_is_the_same_answer_without_the_model(world, http):
    credential = _open(http)
    first = _send(http, credential, "Do you have a room tonight?")
    before = _snapshot(world)

    again = _send(http, credential, "Do you have a room tonight?")

    assert again.json() == first.json()
    assert world.model.call_count == before[4]
    assert list(world.conn.statements) == before[2]


def test_asking_for_a_person_is_marked(world, http):
    credential = _open(http, "zh")

    sent = _send(http, credential, "我要找真人")

    assert sent.status_code == 200
    assert sent.json() == {"reply": human_request.WEB_CHAT_REPLY.zh, "person": True, "action": None, "held": False}
    world.model.assert_not_called()


def test_a_new_conversation_keeps_the_windows_language(world, http):
    assert _profile(_open(http, "ms")).language == "ms"
    assert _profile(_open(http, "fr")).language == "en"
    response = _post(http, CONVERSATIONS, {})
    assert response.status_code == 201
    assert _profile(response.json()["credential"]).language == "en"


def test_ending_without_a_credential_or_with_one_never_given_is_204(world, http):
    assert _post(http, END, {}).status_code == 204
    assert _post(http, END, {}, credential=visitor.new_credential()).status_code == 204
    assert _post(http, END, {}, credential="not-one").status_code == 204


def test_reading_back_without_a_credential_is_conversation_ended(world, http):
    response = http.get(MESSAGES, params=QUERY)
    assert (response.status_code, _detail(response)) == (401, "conversation_ended")
    response = http.get(MESSAGES, params=QUERY, headers={"Authorization": "Basic abc"})
    assert (response.status_code, _detail(response)) == (401, "conversation_ended")


# --- every code of section 13


def test_every_code_of_the_table_has_its_status():
    assert widget.STATUS == {
        "conversation_ended": 401,
        "identity_expired": 403,
        "identity_refused": 403,
        "not_available": 404,
        "no_such_action": 404,
        "still_answering": 409,
        "answering_another": 409,
        "another_person": 409,
        "minute": 429,
        "day": 429,
        "unavailable": 503,
        "busy": 503,
        "unsure": 503,
    }


def test_401_conversation_ended(world, http):
    response = _send(http, visitor.new_credential(), "Hello?")
    assert (response.status_code, _detail(response)) == (401, "conversation_ended")
    _no_store(response)


def test_403_cross_site_request(world, http):
    response = _send(http, visitor.new_credential(), "Hello?", headers={"Sec-Fetch-Site": "cross-site"})
    assert (response.status_code, _detail(response)) == (403, "cross_site_request")
    _no_store(response)


def test_404_not_available(world, http):
    response = http.get(CONFIG, params={"site_key": OTHER_SITE_KEY})
    assert (response.status_code, _detail(response)) == (404, "not_available")
    _no_store(response)


def test_409_still_answering_and_answering_another(world, http):
    credential = _open(http)
    lock = world.limits.take_conversation(CHANNEL, visitor.visitor_id(credential), MESSAGE_ID)
    try:
        same = _send(http, credential, "Hello?", MESSAGE_ID)
        other = _send(http, credential, "Hello?", OTHER_MESSAGE_ID)
    finally:
        world.limits.release_conversation(lock)

    assert (same.status_code, _detail(same)) == (409, "still_answering")
    assert (other.status_code, _detail(other)) == (409, "answering_another")
    world.model.assert_not_called()
    for response in (same, other):
        _no_store(response)


def test_415_unsupported_media_type(world, http):
    response = http.post(
        MESSAGES, params=QUERY, content=json.dumps({"message_id": MESSAGE_ID, "text": "Hi"}),
        headers={**SAME_ORIGIN, "Content-Type": "text/plain"},
    )
    assert (response.status_code, _detail(response)) == (415, "unsupported_media_type")
    _no_store(response)


def test_422_invalid_request(world, http):
    response = _send(http, visitor.new_credential(), "")
    assert (response.status_code, _detail(response)) == (422, "invalid_request")
    _no_store(response)


def test_429_minute(world, http):
    credential = _open(http)
    with resolve.serving(CHANNEL):
        for n in range(wl.SOURCE_MINUTE_LIMIT):
            assert world.limits.count_message(CHANNEL, f"web-{n:040x}", SOURCE) == wl.OK

    response = _send(http, credential, "Hello?")

    assert (response.status_code, _detail(response)) == (429, "minute")
    world.model.assert_not_called()
    _no_store(response)


def test_429_day(world, http):
    for _ in range(wl.SOURCE_NEW_CONVERSATION_LIMIT):
        _open(http)

    response = _post(http, CONVERSATIONS, {"language": "en"})

    assert (response.status_code, _detail(response)) == (429, "day")
    _no_store(response)


def test_503_unavailable_when_the_channel_cannot_be_read(world, http):
    with patch.object(resolve, "read_web_channel", side_effect=resolve.ChannelUnavailable("cannot read")):
        responses = [
            http.get(CONFIG, params=QUERY),
            _post(http, CONVERSATIONS, {"language": "en"}),
            _send(http, visitor.new_credential(), "Hello?"),
        ]
    for response in responses:
        assert (response.status_code, _detail(response)) == (503, "unavailable")
        _no_store(response)


def test_503_unavailable_when_redis_cannot_be_reached(world, http):
    credential = _open(http)
    world.fake.fail = True

    responses = [
        _read(http, credential),
        _send(http, credential, "Hello?"),
        _post(http, END, {}, credential=credential),
        _post(http, CONVERSATIONS, {"language": "en"}),
    ]

    for response in responses:
        assert (response.status_code, _detail(response)) == (503, "unavailable")
        _no_store(response)
    world.model.assert_not_called()


def test_503_busy(world, http):
    credential = _open(http)
    taken = [world.limits.take_slot() for _ in range(wl.SLOTS)]
    try:
        response = _send(http, credential, "Hello?")
    finally:
        for each in taken:
            if each:
                world.limits.release_slot()

    assert (response.status_code, _detail(response)) == (503, "busy")
    world.model.assert_not_called()
    assert _lock_is_free(world.limits, credential)


# --- not available, never told apart


def _unusable(world):
    world.channels[OTHER_SITE_KEY] = dataclasses.replace(CHANNEL, status="disabled")
    yield "disabled channel", OTHER_SITE_KEY
    world.channels[OTHER_SITE_KEY] = dataclasses.replace(CHANNEL, tenant_status="disabled")
    yield "disabled tenant", OTHER_SITE_KEY
    world.channels[OTHER_SITE_KEY] = dataclasses.replace(CHANNEL, bot_key="no-such-bot")
    yield "bot gone", OTHER_SITE_KEY
    world.channels[OTHER_SITE_KEY] = dataclasses.replace(CHANNEL, bot_key=None)
    yield "no bot", OTHER_SITE_KEY
    world.channels.pop(OTHER_SITE_KEY)
    yield "no such channel", OTHER_SITE_KEY
    yield "malformed site_key", "ws_NOT-A-KEY"
    yield "no site_key", None


def _answer(response):
    return response.status_code, response.content, sorted(response.headers.items())


@pytest.mark.parametrize("ask", ["config", "open", "send", "read", "end"])
def test_every_channel_not_available_is_the_same_404(world, http, ask):
    credential = _open(http)
    calls = {
        "config": lambda q: http.get(CONFIG, params=q),
        "open": lambda q: _post(http, CONVERSATIONS, {"language": "en"}, query=q),
        "send": lambda q: _send(http, credential, "Hello?", query=q),
        "read": lambda q: http.get(MESSAGES, params=q, headers=_bearer(credential)),
        "end": lambda q: _post(http, END, {}, credential=credential, query=q),
    }
    answers = {}
    for why, site_key in _unusable(world):
        resolve.clear_cache()
        answers[why] = _answer(calls[ask]({} if site_key is None else {"site_key": site_key}))

    first = answers["no such channel"]
    assert first[0] == 404 and json.loads(first[1]) == {"detail": "not_available"}
    assert {why: answer for why, answer in answers.items() if answer != first} == {}
    world.model.assert_not_called()
    assert _profile(credential) is not None


def test_a_malformed_site_key_is_not_looked_up(world, http):
    for site_key in ("ws_NOT-A-KEY", "ws_0123456789ABCDEF01234567", SITE_KEY + "0", ""):
        assert http.get(CONFIG, params={"site_key": site_key}).status_code == 404
    assert world.reads == []


# --- the source check


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "none"},
        {"Sec-Fetch-Site": "same-site", "Origin": "http://testserver"},
        {"Origin": "https://www.example.com"},
        {"Origin": "http://testserver.example.com"},
        {"Origin": "null"},
        {},
    ],
    ids=["same-site", "cross-site", "none", "same-site-own-origin", "other-origin", "longer-host", "null", "neither"],
)
@pytest.mark.parametrize("write", ["open", "send", "end"])
def test_a_write_not_from_this_origin_is_403_and_does_nothing(world, http, headers, write):
    credential = _open(http)
    before = _snapshot(world)
    if write == "open":
        response = _post(http, CONVERSATIONS, {"language": "en"}, headers=headers)
    elif write == "send":
        response = _send(http, credential, "Hello?", headers=headers)
    else:
        response = _post(http, END, {}, credential=credential, headers=headers)

    assert (response.status_code, _detail(response)) == (403, "cross_site_request")
    _no_store(response)
    assert _snapshot(world) == before
    assert world.reads == [SITE_KEY]
    assert _profile(credential) is not None


def test_without_sec_fetch_site_an_origin_on_this_host_is_let_through(world, http):
    origin = {"Origin": "http://testserver"}
    credential = _post(http, CONVERSATIONS, {"language": "en"}, headers=origin).json()["credential"]

    assert _send(http, credential, "Hello?", headers=origin).status_code == 200
    assert _post(http, END, {}, credential=credential, headers=origin).status_code == 204


# --- the body


@pytest.mark.parametrize("write", ["open", "send", "end"])
def test_a_write_not_json_is_415_and_does_nothing(world, http, write):
    path = {"open": CONVERSATIONS, "send": MESSAGES, "end": END}[write]
    before = _snapshot(world)

    for content_type in ("text/plain", "application/x-www-form-urlencoded", None):
        headers = dict(SAME_ORIGIN)
        if content_type is not None:
            headers["Content-Type"] = content_type
        response = http.post(path, params=QUERY, content=b"{}", headers=headers)
        assert (response.status_code, _detail(response)) == (415, "unsupported_media_type")

    assert _snapshot(world) == before


def _raw(http, body: str, credential=None):
    headers = {**SAME_ORIGIN, "Content-Type": "application/json"}
    if credential is not None:
        headers.update(_bearer(credential))
    return http.post(MESSAGES, params=QUERY, content=body.encode("utf-8"), headers=headers)


@pytest.mark.parametrize(
    "body",
    [
        {"message_id": MESSAGE_ID, "text": "Hi", "padding": "x" * widget.MAX_BODY_BYTES},
        {"message_id": MESSAGE_ID, "text": ""},
        {"message_id": MESSAGE_ID, "text": " \n\t "},
        {"message_id": MESSAGE_ID, "text": "a" * (widget.MAX_TEXT_CHARS + 1)},
        {"message_id": MESSAGE_ID, "text": "字" * (widget.MAX_TEXT_CHARS + 1)},
        {"message_id": MESSAGE_ID, "text": 42},
        {"message_id": MESSAGE_ID},
        {"message_id": "m-1", "text": "Hi"},
        {"message_id": MESSAGE_ID + "0", "text": "Hi"},
        {"message_id": 7, "text": "Hi"},
        {"text": "Hi"},
        [MESSAGE_ID, "Hi"],
    ],
    ids=[
        "past-8kb", "empty", "blank", "too-long", "too-long-chinese", "not-text", "no-text",
        "id-not-uuid", "id-too-long", "id-not-text", "no-id", "not-an-object",
    ],
)
def test_a_sentence_not_as_it_must_be_is_422_and_does_nothing(world, http, body):
    credential = _open(http)
    before = _snapshot(world)

    response = _raw(http, json.dumps(body), credential)

    assert (response.status_code, _detail(response)) == (422, "invalid_request")
    _no_store(response)
    assert _snapshot(world) == before


def test_a_body_that_is_not_json_is_422(world, http):
    response = _raw(http, '{"message_id": ', visitor.new_credential())
    assert (response.status_code, _detail(response)) == (422, "invalid_request")


def test_a_thousand_characters_trimmed_and_other_fields_are_taken(world, http):
    credential = _open(http)
    text = "字" * widget.MAX_TEXT_CHARS

    response = _send(http, credential, f"  {text}\n")
    other = _post(http, MESSAGES, {"message_id": OTHER_MESSAGE_ID, "text": "Hi", "extra": {"x": 1}},
                  credential=credential)

    assert response.status_code == 200
    assert other.status_code == 200
    assert ("user", text) in _lines(world.conn)


def test_a_lone_surrogate_is_422_before_anything_is_touched(world, http):
    credential = _open(http)
    with resolve.serving(CHANNEL):
        profile_before = visitor.find(credential)
    before = _snapshot(world)

    for text in ("Hello \\ud800", "\\udfff", "a\\ud83d b"):
        response = _raw(http, f'{{"message_id": "{MESSAGE_ID}", "text": "{text}"}}', credential)
        assert (response.status_code, _detail(response)) == (422, "invalid_request")

    world.model.assert_not_called()
    assert _snapshot(world) == before
    assert world.conn.writes("chat_messages") == []
    assert _profile(credential).history == profile_before.history
    assert not world.store.offline()
    assert audit.audit_store._offline_until == 0.0
    # A pair, escaped the same way, is a character like any other.
    response = _raw(http, f'{{"message_id": "{MESSAGE_ID}", "text": "\\ud83d\\ude00"}}', credential)
    assert response.status_code == 200


# --- no-store and no cross-origin access


def test_every_answer_is_no_store_and_grants_no_cross_origin_access(world, http):
    credential = _open(http)
    responses = [
        http.get(CONFIG, params=QUERY),
        http.get(CONFIG, params={"site_key": OTHER_SITE_KEY}),
        _post(http, CONVERSATIONS, {"language": "en"}),
        _send(http, credential, "Hello?"),
        _read(http, credential),
        _post(http, END, {}, credential=credential),
        _read(http, credential),
        _send(http, credential, "", headers={**SAME_ORIGIN, "Origin": "https://www.example.com"}),
        _send(http, credential, "Hello?", headers={"Origin": "https://www.example.com"}),
    ]
    for response in responses:
        _no_store(response)


@pytest.mark.parametrize("path", [CONFIG, CONVERSATIONS, MESSAGES, END])
def test_a_preflight_is_given_no_permission(world, http, path):
    response = http.options(path, params=QUERY, headers={
        "Origin": "https://www.example.com",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type, authorization",
    })

    assert response.status_code == 405
    _no_store(response)
    assert world.reads == []


# --- config


@pytest.mark.parametrize("lang", ["en", "zh", "ms"])
def test_config_in_each_language(world, http, lang):
    bot = _bot()

    response = http.get(CONFIG, params={**QUERY, "lang": lang})

    assert response.status_code == 200
    _no_store(response)
    assert response.json() == {
        "name": getattr(bot.name, lang),
        "greeting": turn.greeting(bot, lang),
        "quick_questions": [getattr(question, lang) for question in bot.quick_questions],
        "whatsapp_url": "https://wa.me/60123456789",
        "privacy_url": "https://www.example.com/privacy",
        "identity": False,
        "actions": False,
    }
    # The greeting is the operator's web chat's, its AI disclaimer first.
    assert response.json()["greeting"] == f"{getattr(bot.disclaimer, lang)}\n\n{GREETING_SUFFIX[lang]}"
    assert bot.quick_questions


@pytest.mark.parametrize("lang", [None, "fr", "EN", ""])
def test_config_in_a_language_not_known_is_english(world, http, lang):
    params = dict(QUERY) if lang is None else {**QUERY, "lang": lang}
    assert http.get(CONFIG, params=params).json()["name"] == _bot().name.en


def test_config_writes_and_counts_nothing(world, http):
    before = _snapshot(world)

    for lang in ("en", "zh", "ms"):
        assert http.get(CONFIG, params={**QUERY, "lang": lang}).status_code == 200

    assert _snapshot(world) == before
    assert world.fake.calls == 0
    assert world.store._memory == {}
    assert world.conn.statements == []


def test_the_greeting_config_gives_is_the_one_filed(world, http):
    greeting = http.get(CONFIG, params={**QUERY, "lang": "zh"}).json()["greeting"]
    credential = _open(http, "zh")

    _send(http, credential, "有房间吗？")

    assert _lines(world.conn)[0] == ("assistant", greeting)


# --- a slow answer holds up nobody else


def test_a_slow_answer_does_not_hold_up_other_requests(world, http):
    credential = _open(http)
    other_credential = _open(http)
    entered, go_on = threading.Event(), threading.Event()

    def slow(**kwargs):
        entered.set()
        assert go_on.wait(20)
        return _message()

    world.model.side_effect = slow
    results = {}
    sender = threading.Thread(target=lambda: results.update(sent=_send(http, credential, "Slow question?")))
    sender.start()
    try:
        assert entered.wait(10)
        others = {}

        def meanwhile():
            others["config"] = http.get(CONFIG, params=QUERY)
            others["read"] = _read(http, other_credential)
            others["another"] = _send(http, credential, "Another?", OTHER_MESSAGE_ID)
            others["open"] = _post(http, CONVERSATIONS, {"language": "en"})

        other = threading.Thread(target=meanwhile)
        other.start()
        other.join(10)
        assert not other.is_alive()
        assert not go_on.is_set()
    finally:
        go_on.set()
        sender.join(20)

    assert others["config"].status_code == 200
    assert others["read"].status_code == 200
    assert (others["another"].status_code, _detail(others["another"])) == (409, "answering_another")
    assert others["open"].status_code == 201
    assert results["sent"].status_code == 200
    assert results["sent"].json() == {"reply": REPLY, "person": False, "action": None, "held": False}
    assert _slots_are_free(world.limits)


# --- the business systems switched off (CHAT-TASK-217, DESIGN_INTEGRATION.md 15.18)


def test_switched_off_config_says_neither_and_reads_no_identity_key(world, http):
    with patch.object(channel_identity, "has_identity_key", side_effect=AssertionError("read a key")):
        response = http.get(CONFIG, params=QUERY)

    assert response.status_code == 200
    assert (response.json()["identity"], response.json()["actions"]) == (False, False)


@pytest.mark.parametrize("token", ["a-token-of-plain-words", "x"])
def test_switched_off_a_token_is_refused_and_nothing_is_opened_or_counted(world, http, token):
    before = _snapshot(world)

    response = _post(http, CONVERSATIONS, {"language": "en", "token": token})

    assert (response.status_code, _detail(response)) == (403, "identity_refused")
    _no_store(response)
    assert _snapshot(world) == before
    assert token not in response.text


@pytest.mark.parametrize("body", [{"language": "en"}, {"language": "en", "token": None}, {"token": ""}])
def test_no_token_null_or_empty_is_the_anonymous_conversation_as_before(world, http, body):
    response = _post(http, CONVERSATIONS, body)

    assert response.status_code == 201
    assert set(response.json()) == {"credential"}
    assert _profile(response.json()["credential"]).web_member is None


@pytest.mark.parametrize("token", [42, True, ["a"], {"t": "a"}])
def test_a_token_not_text_is_422_and_does_nothing(world, http, token):
    before = _snapshot(world)

    response = _post(http, CONVERSATIONS, {"language": "en", "token": token})

    assert (response.status_code, _detail(response)) == (422, "invalid_request")
    assert _snapshot(world) == before


@pytest.mark.parametrize("path", [
    f"{widget.PREFIX}/identity", f"{widget.PREFIX}/actions", f"{widget.PREFIX}/actions/{MESSAGE_ID}/confirm",
    f"{widget.PREFIX}/actions/{MESSAGE_ID}/cancel", f"{widget.PREFIX}/actions/{MESSAGE_ID}/seen",
])
def test_switched_off_the_new_paths_are_the_frameworks_404(world, http, path):
    for response in (http.get(path, params=QUERY), _post(http, path, {"token": None})):
        assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})
    assert world.reads == []
