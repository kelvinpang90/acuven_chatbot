"""The three calls on the real SDK, against a stand-in for the interface (DESIGN_AI_INTERFACE.md 4.1 and 6).

The network is an `httpx.MockTransport` on the `http_client` of the clients
llm.py and classify.py build themselves, so their timeouts and retries are the
ones under test. The stand-in checks every request against appendix A and
keeps what it finds; a test passes only if it found nothing.
"""
import json
import re
import time

import httpx
import pytest
from anthropic import beta_tool

from app.bots.registry import get_bot, list_bots
from app.config import settings
from app.services import audit, llm
from app.services.audit import AuditStore
from app.services.user_store import UserProfile
from app.session_store import Message
from app.tenancy import resolve
from app.tools import registry as tool_registry
from app.workbench import classify
from app.workbench.classify import Category
from tests.test_usage_report import a_channel

# Plain words, not the shape of a real key: the secret scan before a push goes by shape.
HUB_KEY = "plain-words-standing-in-for-the-ai-hub-key"
ANTHROPIC_KEY = "plain-words-standing-in-for-an-anthropic-key"
CLIENT_ID = "chatbot-client-words"
HOST = "ai-billing-hub"
URL = f"http://{HOST}:8000/anthropic"
SLUG = "ai-hub-tenant"
CONVERSATION = "6f0d9a52-3c1e-4d8b-9a77-0c2b5e1f4a10"
PHONE = "60173948123"

MARKER = "[file: price-list.pdf]"
CATEGORIES = [
    Category(id=11, name="Billing", description="Invoices and refunds"),
    Category(id=12, name="Delivery", description="Late or missing parcels"),
]

# -- appendix A ------------------------------------------------------------------------

FIELDS = {"model", "max_tokens", "system", "messages", "tools", "tool_choice", "thinking", "output_config",
          "stop_sequences", "stream"}
BLOCKS = {"text", "image", "document", "tool_use", "tool_result", "thinking", "redacted_thinking"}
FEATURE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}")
CONVERSATION_ID = re.compile(r"[A-Za-z0-9._:\-]{1,128}")
MAX_BODY_BYTES = 30 * 1024 * 1024


def not_accepted(request: httpx.Request) -> list[str]:
    """What in `request` the interface would refuse, by appendix A; empty when nothing."""
    found = []
    if list(request.url.params.multi_items()) not in ([], [("beta", "true")]):
        found.append(f"query {request.url.query!r}")
    headers = request.headers
    if headers.get("x-api-key") != HUB_KEY:
        found.append("X-Api-Key is not the hub's key")
    if headers.get("x-acuven-client-id") != CLIENT_ID:
        found.append("X-Acuven-Client-Id is not the client id")
    if "authorization" in headers:
        found.append("Authorization is sent")
    if headers.get("anthropic-version") != "2023-06-01":
        found.append(f"anthropic-version {headers.get('anthropic-version')!r}")
    if headers.get("anthropic-beta", "structured-outputs-2025-12-15") != "structured-outputs-2025-12-15":
        found.append(f"anthropic-beta {headers.get('anthropic-beta')!r}")
    feature = headers.get("x-acuven-feature")
    if feature is not None and not (len(feature) <= 64 and FEATURE.fullmatch(feature)):
        found.append(f"X-Acuven-Feature {feature!r}")
    conversation = headers.get("x-acuven-conversation-id")
    if conversation is not None and not CONVERSATION_ID.fullmatch(conversation):
        found.append(f"X-Acuven-Conversation-Id {conversation!r}")
    if len(request.content) > MAX_BODY_BYTES:
        found.append("the body is over 30 MB")
    body = json.loads(request.content)
    found += [f"field {name!r}" for name in sorted(set(body) - FIELDS)]
    if body.get("stream", False) is not False:
        found.append("stream is not false")
    if not isinstance(body.get("max_tokens"), int) or body["max_tokens"] > 8192:
        found.append(f"max_tokens {body.get('max_tokens')!r}")
    if len(body.get("messages", [])) > 200:
        found.append("over 200 messages")
    for tool in body.get("tools", []):
        if tool.get("type", "custom") != "custom":
            found.append(f"tool type {tool['type']!r}")
    found += [f"output_config {name!r}" for name in sorted(set(body.get("output_config", {})) - {"effort", "format"})]
    system = body.get("system")
    blocks = list(system) if isinstance(system, list) else []
    for message in body.get("messages", []):
        if isinstance(message.get("content"), list):
            blocks += message["content"]
    found += _blocks_not_accepted(blocks)
    found += _cache_control_not_accepted(body)
    return found


def _blocks_not_accepted(blocks: list) -> list[str]:
    found = []
    for block in blocks:
        kind = block.get("type")
        if kind not in BLOCKS:
            found.append(f"block {kind!r}")
        if kind in ("image", "document") and block.get("source", {}).get("type") != "base64":
            found.append(f"{kind} source {block.get('source', {}).get('type')!r}")
        if kind == "tool_result" and isinstance(block.get("content"), list):
            found += _blocks_not_accepted(block["content"])
    return found


def _cache_control_not_accepted(value) -> list[str]:
    found = []
    if isinstance(value, dict):
        for key, inner in value.items():
            if key == "cache_control" and (
                not isinstance(inner, dict) or inner.get("type") != "ephemeral" or inner.get("ttl", "5m") != "5m"
            ):
                found.append(f"cache_control {inner!r}")
            found += _cache_control_not_accepted(inner)
    elif isinstance(value, list):
        for inner in value:
            found += _cache_control_not_accepted(inner)
    return found


# -- the stand-in ----------------------------------------------------------------------


def answer(text: str, content: list | None = None, stop_reason: str = "end_turn", model: str = "claude-haiku-5-5"):
    return {
        "id": "msg_words",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content if content is not None else [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


# Round one of the loop: thinking, words citing the file, and a call of the tool.
ROUND_ONE = answer(
    "",
    content=[
        {"type": "thinking", "thinking": "They want A1 looked up.", "signature": "words-standing-in-for-a-signature"},
        {
            "type": "text",
            "text": "Let me look A1 up.",
            "citations": [{"type": "page_location", "cited_text": "A1 RM 12", "document_index": 0,
                           "document_title": "price-list.pdf", "start_page_number": 1, "end_page_number": 2}],
        },
        {"type": "tool_use", "id": "toolu_words_1", "name": "look_up_word", "input": {"word": "A1"}},
    ],
    stop_reason="tool_use",
)
ROUND_TWO = answer("A1 is in stock.")


class Interface:
    """The interface as the SDK's transport sees it: every request kept and checked, answers in turn."""

    def __init__(self, *answers, error=None, read_timeout=False):
        self.answers = list(answers)
        self.error = error
        self.read_timeout = read_timeout
        self.requests: list[httpx.Request] = []
        self.problems: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.problems += [f"request {len(self.requests)}: {problem}" for problem in not_accepted(request)]
        if self.read_timeout:
            raise httpx.ReadTimeout("no answer", request=request)
        if self.error is not None:
            status, code, should_retry = self.error
            return httpx.Response(
                status,
                headers={} if should_retry is None else {"x-should-retry": should_retry},
                json={"type": "error", "error": {"type": "api_error", "code": code, "message": "words"},
                      "request_id": "req_words"},
            )
        if not self.answers:
            self.problems.append(f"request {len(self.requests)}: one more than there are answers")
            return httpx.Response(400, headers={"x-should-retry": "false"}, json={"type": "error"})
        return httpx.Response(200, json=self.answers.pop(0))

    def http_client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def wire(monkeypatch, interface: Interface) -> None:
    """The three clients as their modules build them, on the stand-in's network."""
    monkeypatch.setattr(llm, "_client", llm.build_client(http_client=interface.http_client()))
    monkeypatch.setattr(llm, "_web_client", llm.build_web_client(http_client=interface.http_client()))
    monkeypatch.setattr(classify, "_client", classify.build_client(http_client=interface.http_client()))


def counted_tool(calls: list):
    @beta_tool
    def look_up_word(word: str) -> str:
        """Look a product code up.

        Args:
            word: The product code.
        """
        calls.append(word)
        return "in stock"

    return look_up_word


def customer() -> UserProfile:
    return UserProfile(key_id=PHONE, phone=PHONE)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """No Anthropic variables, no audit database, the tools on, and no real wait between retries."""
    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(audit, "audit_store", AuditStore(""))
    monkeypatch.setattr(tool_registry, "_tools_enabled", True)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    monkeypatch.setattr(settings, "ai_hub_enabled", "true")
    monkeypatch.setattr(settings, "ai_hub_base_url", URL)
    monkeypatch.setattr(settings, "ai_hub_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "ai_hub_api_key", HUB_KEY)
    monkeypatch.setattr(settings, "ai_hub_tenant_slug", SLUG)
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "billing_report_enabled", "")


# -- switched off ------------------------------------------------------------------------


def test_switched_off_the_three_calls_go_to_anthropic_with_nothing_of_the_interfaces(monkeypatch):
    monkeypatch.setattr(settings, "ai_hub_enabled", "")
    monkeypatch.setattr(settings, "anthropic_api_key", ANTHROPIC_KEY)
    interface = Interface(answer("hello"), answer("hello"), answer("12"))
    wire(monkeypatch, interface)
    monkeypatch.setattr(llm, "get_tools", lambda bot: [])

    assert llm.get_reply(get_bot("hotel"), customer(), [Message(role="user", content="Hi")]) == "hello"
    assert llm.get_web_reply(get_bot("hotel"), "en", [Message(role="user", content="Hi")]) == "hello"
    assert classify.classify(CATEGORIES, ["my parcel never arrived"]) == 12

    assert len(interface.requests) == 3
    for request in interface.requests:
        assert request.url.host == "api.anthropic.com"
        assert request.headers["x-api-key"] == ANTHROPIC_KEY
        assert not [name for name in request.headers if name.lower().startswith("x-acuven-")]


# -- switched on: the clients ------------------------------------------------------------


def test_switched_on_each_module_builds_its_client_with_its_own_timeout_and_retries(on):
    reply, web, sorting = llm.build_client(), llm.build_web_client(), classify.build_client()

    assert (reply.timeout.read, reply.timeout.connect, reply.max_retries) == (100.0, 5.0, 2)
    assert (web.timeout.read, web.timeout.connect, web.max_retries) == (40.0, 5.0, 0)
    assert (sorting.timeout, sorting.max_retries) == (10.0, 0)
    assert str(reply.base_url) == str(web.base_url) == str(sorting.base_url) == f"{URL}/"


# -- switched on: what goes out ----------------------------------------------------------


@pytest.mark.parametrize("bot_id", [bot.id for bot in list_bots()])
def test_each_bots_two_round_tool_loop_with_a_photo_and_a_pdf_is_accepted(monkeypatch, on, bot_id):
    bot = get_bot(bot_id)
    calls: list = []
    tool = counted_tool(calls)
    monkeypatch.setattr(llm, "get_tools", lambda bot_: [*tool_registry.get_tools(bot_), tool])
    interface = Interface(ROUND_ONE, ROUND_TWO)
    wire(monkeypatch, interface)
    history = [
        Message(role="user", content=MARKER),
        Message(role="assistant", content="Got your file."),
        Message(role="user", content="Is A1 in stock?"),
    ]
    image = llm.Image(data=b"words standing in for a photo", media_type="image/png")
    document = llm.Document(data=b"%PDF-1.4 words standing in for a file", filename="price-list.pdf", marker=MARKER)

    audit.begin(conversation_id=CONVERSATION, key_id=PHONE, channel=audit.WHATSAPP, bot_id=bot.id)
    try:
        reply = llm.get_reply(bot, customer(), history, image=image, document=document)
    finally:
        audit.close()

    assert reply == "A1 is in stock."
    assert calls == ["A1"]
    assert interface.problems == []
    first, second = interface.requests
    for request in (first, second):
        assert request.url.path == "/anthropic/v1/messages"
        assert request.headers["x-acuven-client-id"] == CLIENT_ID
        assert request.headers["x-acuven-feature"] == "industry_demo.reply"
        assert request.headers["x-acuven-conversation-id"] == CONVERSATION
    sent = json.loads(first.content)["messages"]
    assert sent[0]["content"][0]["type"] == "document"
    assert sent[-1]["content"][0]["type"] == "image"
    echoed = json.loads(second.content)["messages"]
    assert [block["type"] for block in echoed[-2]["content"]] == ["thinking", "text", "tool_use"]
    assert echoed[-1]["content"][0]["type"] == "tool_result"


def test_the_web_chat_and_the_category_are_accepted(monkeypatch, on):
    interface = Interface(answer("hello"), answer("12"))
    wire(monkeypatch, interface)

    assert llm.get_web_reply(get_bot("hotel"), "en", [Message(role="user", content="Hi")]) == "hello"
    assert classify.classify(CATEGORIES, ["my parcel never arrived"]) == 12

    assert interface.problems == []
    web, sorting = interface.requests
    assert web.headers["x-acuven-feature"].endswith(".reply")
    assert sorting.headers["x-acuven-feature"].endswith(".classify")


# -- switched on: appendix B -------------------------------------------------------------

ERRORS = [
    (401, "AI_AUTH_FAILED", "false", 1),
    (403, "AI_SERVICE_BLOCKED", "false", 1),
    (400, "MODEL_NOT_ALLOWED", "false", 1),
    (400, "VALIDATION_ERROR", "false", 1),
    (400, "PROVIDER_REJECTED_REQUEST", "false", 1),
    (411, "LENGTH_REQUIRED", "false", 1),
    (413, "PAYLOAD_TOO_LARGE", "false", 1),
    (424, "AI_GATEWAY_UNAVAILABLE", None, 1),
    (429, "RATE_LIMITED", None, 3),
    (429, "AI_PROVIDER_RATE_LIMITED", "true", 3),
    (502, "AI_PROVIDER_UNAVAILABLE", "true", 3),
    (502, "AI_PROVIDER_RESULT_UNKNOWN", "false", 1),
    (503, "AI_BUSY", "true", 3),
    (503, "AI_STORE_UNAVAILABLE", "true", 3),
    (503, "AI_PROVIDER_NOT_CONFIGURED", "false", 1),
    (503, "AI_USAGE_NOT_PERSISTED", "false", 1),
    (504, "AI_PROVIDER_TIMEOUT", "false", 1),
]
ERROR_IDS = [f"{status}-{code}" for status, code, _, _ in ERRORS]


@pytest.mark.parametrize("with_tools", [False, True], ids=["plain", "tools"])
@pytest.mark.parametrize("status, code, should_retry, sends", ERRORS, ids=ERROR_IDS)
def test_a_reply_is_sent_as_often_as_the_table_says_and_gets_the_apology(
    monkeypatch, on, status, code, should_retry, sends, with_tools
):
    calls: list = []
    monkeypatch.setattr(llm, "get_tools", lambda bot: [counted_tool(calls)] if with_tools else [])
    interface = Interface(error=(status, code, should_retry))
    wire(monkeypatch, interface)

    reply = llm.get_reply(get_bot("hotel"), customer(), [Message(role="user", content="Hi")])

    assert reply == llm.FALLBACK_REPLY.pick(None)
    assert len(interface.requests) == sends
    assert calls == []
    assert interface.problems == []


@pytest.mark.parametrize("status, code, should_retry, sends", ERRORS, ids=ERROR_IDS)
def test_the_web_chat_and_the_category_send_once_whatever_the_error(monkeypatch, on, status, code, should_retry, sends):
    web = Interface(error=(status, code, should_retry))
    sorting = Interface(error=(status, code, should_retry))
    monkeypatch.setattr(llm, "_web_client", llm.build_web_client(http_client=web.http_client()))
    monkeypatch.setattr(classify, "_client", classify.build_client(http_client=sorting.http_client()))

    assert llm.get_web_reply(get_bot("hotel"), "zh", [Message(role="user", content="今晚有房间吗？")]) == llm.FALLBACK_REPLY.zh
    assert classify.classify(CATEGORIES, ["my parcel never arrived"]) is None

    assert (len(web.requests), len(sorting.requests)) == (1, 1)
    assert web.problems == sorting.problems == []


def test_a_read_timeout_is_sent_once_by_the_web_chat_and_the_category(monkeypatch, on):
    web = Interface(read_timeout=True)
    sorting = Interface(read_timeout=True)
    monkeypatch.setattr(llm, "_web_client", llm.build_web_client(http_client=web.http_client()))
    monkeypatch.setattr(classify, "_client", classify.build_client(http_client=sorting.http_client()))

    assert llm.get_web_reply(get_bot("hotel"), "en", [Message(role="user", content="Hi")]) == llm.FALLBACK_REPLY.en
    assert classify.classify(CATEGORIES, ["my parcel never arrived"]) is None

    assert (len(web.requests), len(sorting.requests)) == (1, 1)


# -- production off its tenant -----------------------------------------------------------


@pytest.mark.parametrize("with_tools", [False, True], ids=["plain", "tools"])
def test_production_off_its_tenants_channel_sends_nothing(monkeypatch, on, with_tools):
    # Resolved before the instance becomes production, and before serving: in
    # production, or under another tenant's channel, the registry has no hotel.
    bot = get_bot("hotel")
    assert bot is not None

    monkeypatch.setattr(settings, "chatbot_env", "production")
    calls: list = []
    monkeypatch.setattr(llm, "get_tools", lambda bot: [counted_tool(calls)] if with_tools else [])
    interface = Interface(answer("hello"), answer("hello"), answer("12"))
    wire(monkeypatch, interface)

    with resolve.serving(a_channel("someone-else")):
        reply = llm.get_reply(bot, customer(), [Message(role="user", content="Hi")])
        web = llm.get_web_reply(bot, "en", [Message(role="user", content="Hi")])
        category = classify.classify(CATEGORIES, ["my parcel never arrived"])

    assert reply == llm.FALLBACK_REPLY.pick(None)
    assert web == llm.FALLBACK_REPLY.en
    assert category is None
    assert interface.requests == []
    assert calls == []
