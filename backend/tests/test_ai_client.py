"""The model's clients and the check before they are used (app/services/ai_client.py, DESIGN_AI_INTERFACE.md 3 and 4.1).

The real SDK throughout; where a request is sent, the network is an
`httpx.MockTransport` that keeps it and answers as the interface would.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import anthropic
import httpx
import pytest

from app.config import Settings, settings
from app.services import ai_client, audit
from app.tenancy import resolve
from app.tenancy.db import InstanceError
from tests.test_migrations import at_head, insert, raw, tenant_row
from tests.test_usage_report import a_channel

BACKEND = Path(__file__).resolve().parents[1]

# Plain words, not the shape of a real key: the secret scan before a push goes by shape.
HUB_KEY = "plain-words-standing-in-for-the-ai-hub-key"
ANTHROPIC_KEY = "plain-words-standing-in-for-an-anthropic-key"
OPENAI_KEY = "plain-words-standing-in-for-an-openai-key"
CLIENT_ID = "chatbot-client-words"
HOST = "ai-billing-hub"
URL = f"http://{HOST}:8000/anthropic"
SLUG = "ai-hub-tenant"
CONVERSATION = "6f0d9a52-3c1e-4d8b-9a77-0c2b5e1f4a10"
MODEL = "claude-haiku-5-5"

FIVE = ("AI_HUB_ENABLED", "AI_HUB_BASE_URL", "AI_HUB_CLIENT_ID", "AI_HUB_API_KEY", "AI_HUB_TENANT_SLUG")

# What no refusal may carry: every value set, and the address's host.
VALUES = (HUB_KEY, ANTHROPIC_KEY, OPENAI_KEY, CLIENT_ID, HOST, "ai-hub.example", "user:words", SLUG)


def says_no_value(text: str) -> None:
    for value in VALUES:
        assert value not in text


@pytest.fixture(autouse=True)
def _no_anthropic_variables(monkeypatch):
    """The SDK reads these when it is not given them; whatever this machine has, none here."""
    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", ANTHROPIC_KEY)
    for name in ("ai_hub_base_url", "ai_hub_client_id", "ai_hub_api_key", "ai_hub_tenant_slug"):
        monkeypatch.setattr(settings, name, "")


@pytest.fixture
def on(monkeypatch):
    """Switched on and configured as 3.2 asks, for the demo instance; for production, `production`."""
    monkeypatch.setattr(settings, "ai_hub_enabled", "true")
    monkeypatch.setattr(settings, "ai_hub_base_url", URL)
    monkeypatch.setattr(settings, "ai_hub_client_id", CLIENT_ID)
    monkeypatch.setattr(settings, "ai_hub_api_key", HUB_KEY)
    monkeypatch.setattr(settings, "ai_hub_tenant_slug", SLUG)
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "billing_report_enabled", "")


@pytest.fixture
def production(monkeypatch, on):
    """Production, its tenant taken as in the database; the reads it was asked for kept."""
    monkeypatch.setattr(settings, "chatbot_env", "production")
    asked = []
    monkeypatch.setattr(ai_client, "_check_tenant", asked.append)
    return asked


class Interface:
    """The standard interface as the SDK's transport sees it: every request kept, one answer for all."""

    def __init__(self, status: int = 200, body=None):
        self.status = status
        self.body = body
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            if isinstance(self.body, (dict, list)):
                return httpx.Response(self.status, json=self.body)
            return httpx.Response(self.status, text=self.body or "")
        return httpx.Response(
            200,
            json={
                "id": "msg_words",
                "type": "message",
                "role": "assistant",
                "model": MODEL,
                "content": [{"type": "text", "text": "hello"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 3, "output_tokens": 1},
            },
        )

    def client(self, **kwargs) -> anthropic.Anthropic:
        return ai_client.client(http_client=httpx.Client(transport=httpx.MockTransport(self)), **kwargs)


def call(client: anthropic.Anthropic, kind: str = "reply"):
    return client.messages.create(
        model=MODEL,
        max_tokens=16,
        messages=[{"role": "user", "content": "hi"}],
        **ai_client.call_options(kind),
    )


# -- the settings and the switch ---------------------------------------------------


def test_the_five_settings_are_text_and_empty_by_default(monkeypatch):
    for name in FIVE:
        monkeypatch.delenv(name, raising=False)
    built = Settings(_env_file=None)

    for name in FIVE:
        assert getattr(built, name.lower()) == "", name


@pytest.mark.parametrize("written", ["ture", "TRUE", "1", "yes", "on"])
def test_a_mistyped_switch_still_builds_the_settings(monkeypatch, written):
    monkeypatch.setenv("AI_HUB_ENABLED", written)

    assert Settings(_env_file=None).ai_hub_enabled == written


@pytest.mark.parametrize("switch, on", [("", False), (" ", False), ("false", False), ("  false ", False),
                                        ("true", True), ("  true ", True), ("\ttrue\n", True)])
def test_the_switch_reads_as_the_design_says(monkeypatch, switch, on):
    monkeypatch.setattr(settings, "ai_hub_enabled", switch)

    assert ai_client.enabled() is on


@pytest.mark.parametrize("switch", ["ture", "TRUE", "True", "1", "on", "false true"])
def test_a_mistyped_switch_is_off_and_refused_by_the_check(monkeypatch, on, switch):
    monkeypatch.setattr(settings, "ai_hub_enabled", switch)

    assert ai_client.enabled() is False
    assert ai_client.call_options("reply") == {}
    for env in ("demo", "production"):
        with pytest.raises(InstanceError, match="AI_HUB_ENABLED"):
            ai_client.check_configuration(env)


# -- switched off: as the callers build theirs today ------------------------------------


@pytest.mark.parametrize(
    "given",
    [
        {},
        {"timeout": httpx.Timeout(40.0, connect=5.0), "max_retries": 0},
        {"timeout": 10.0, "max_retries": 0},
        {"max_retries": 1},
    ],
)
def test_switched_off_the_client_is_the_one_built_today(off, given):
    built = ai_client.client(**given)
    today = anthropic.Anthropic(api_key=settings.anthropic_api_key, **given)

    assert built.base_url == today.base_url
    assert built.api_key == today.api_key == ANTHROPIC_KEY
    assert built.timeout == today.timeout
    assert built.max_retries == today.max_retries


def test_switched_off_the_hub_settings_are_never_used(monkeypatch, off):
    monkeypatch.setattr(settings, "ai_hub_base_url", URL)
    monkeypatch.setattr(settings, "ai_hub_api_key", HUB_KEY)
    monkeypatch.setattr(settings, "ai_hub_client_id", CLIENT_ID)
    interface = Interface()

    call(interface.client())

    (request,) = interface.requests
    assert request.url.host == "api.anthropic.com"
    assert request.headers["x-api-key"] == ANTHROPIC_KEY
    assert "x-acuven-client-id" not in request.headers
    assert "x-acuven-feature" not in request.headers


def test_switched_off_there_are_no_call_options_on_either_instance(monkeypatch, off):
    assert ai_client.call_options("reply") == {}
    assert ai_client.call_options("classify") == {}
    monkeypatch.setattr(settings, "chatbot_env", "production")
    with resolve.serving(None):
        assert ai_client.call_options("reply") == {}


def test_a_kind_that_is_not_one_is_refused(on):
    with pytest.raises(ValueError):
        ai_client.call_options("transcribe")


# -- switched on: the client ---------------------------------------------------------


def test_switched_on_the_client_has_the_designs_timeout_and_the_sdks_retries(on):
    built = ai_client.client()

    assert str(built.base_url) == f"{URL}/"
    assert built.api_key == HUB_KEY
    assert built.timeout.read == 100.0
    assert built.timeout.connect == 5.0
    assert built.max_retries == 2 == anthropic.Anthropic(api_key=HUB_KEY).max_retries


def test_switched_on_a_given_timeout_and_retries_are_used(on):
    timeout = httpx.Timeout(40.0, connect=5.0)
    built = ai_client.client(timeout=timeout, max_retries=0)

    assert built.timeout == timeout
    assert built.max_retries == 0
    assert ai_client.client(timeout=10.0).timeout == 10.0


def test_switched_on_with_everything_else_empty_the_client_is_still_built(monkeypatch):
    monkeypatch.setattr(settings, "ai_hub_enabled", "true")
    for name in ("ai_hub_base_url", "ai_hub_client_id", "ai_hub_api_key", "ai_hub_tenant_slug", "anthropic_api_key"):
        monkeypatch.setattr(settings, name, "")

    built = ai_client.client()

    assert built.base_url.host.endswith(".invalid")
    assert built.api_key == ""


@pytest.mark.parametrize("url", ["not a url", "http://[bad", "https://ai-hub.example:notaport/anthropic"])
def test_switched_on_an_address_the_check_refuses_is_never_called(monkeypatch, on, url):
    monkeypatch.setattr(settings, "ai_hub_base_url", url)

    assert ai_client.client().base_url.host.endswith(".invalid")


def test_switched_on_and_empty_the_app_still_imports():
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AI_HUB_", "ANTHROPIC_"))}
    env.update({name: "" for name in FIVE}, AI_HUB_ENABLED="true")
    result = subprocess.run(
        [sys.executable, "-c", "import app.main; from app.services import ai_client; ai_client.client()"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


# -- switched on: what goes out --------------------------------------------------------


def test_the_key_goes_in_x_api_key_and_never_in_authorization(on):
    interface = Interface()
    audit.begin(conversation_id=CONVERSATION, key_id="60123456789", channel=audit.WHATSAPP, bot_id="retail")
    try:
        call(interface.client())
    finally:
        audit.close()

    (request,) = interface.requests
    assert str(request.url) == f"{URL}/v1/messages"
    assert request.headers["x-api-key"] == HUB_KEY
    assert "authorization" not in request.headers
    assert request.headers["x-acuven-client-id"] == CLIENT_ID
    assert request.headers["x-acuven-feature"] == "industry_demo.reply"
    assert request.headers["x-acuven-conversation-id"] == CONVERSATION
    assert json.loads(request.content)["model"] == MODEL


def test_outside_a_turn_there_is_no_conversation_header(on):
    interface = Interface()

    call(interface.client(), kind="classify")

    (request,) = interface.requests
    assert request.headers["x-acuven-feature"] == "industry_demo.classify"
    assert "x-acuven-conversation-id" not in request.headers
    assert CONVERSATION not in json.dumps(ai_client.call_options("classify"))


def test_the_demo_calls_on_any_channel_or_none(on):
    with resolve.serving(a_channel("someone-else")):
        assert ai_client.call_options("reply")["extra_headers"]["X-Acuven-Feature"] == "industry_demo.reply"
    with resolve.serving(None):
        assert ai_client.call_options("classify")["extra_headers"]["X-Acuven-Feature"] == "industry_demo.classify"


def test_production_calls_on_its_tenants_channel_as_customer_service(production):
    interface = Interface()
    with resolve.serving(a_channel(SLUG)):
        audit.begin(conversation_id=CONVERSATION, key_id="60123456789", channel=audit.WHATSAPP, bot_id="retail")
        try:
            call(interface.client())
        finally:
            audit.close()
        call(interface.client(), kind="classify")

    first, second = interface.requests
    assert first.headers["x-acuven-feature"] == "customer_service.reply"
    assert first.headers["x-acuven-conversation-id"] == CONVERSATION
    assert second.headers["x-acuven-feature"] == "customer_service.classify"
    assert "x-acuven-conversation-id" not in second.headers


@pytest.mark.parametrize("channel", [a_channel("someone-else"), a_channel("AI-Hub-Tenant"), a_channel(f"{SLUG} "), None])
def test_production_off_its_tenants_channel_has_no_key(production, channel):
    with resolve.serving(channel):
        with pytest.raises(ai_client.NoKeyForTenant) as refused:
            ai_client.call_options("reply")

    assert isinstance(refused.value, ai_client.FAILURES)
    says_no_value(str(refused.value))


# -- what a caller catches ---------------------------------------------------------------


def test_the_failures_are_the_sdks_errors_and_no_key():
    assert ai_client.FAILURES == (anthropic.APIError, ai_client.NoKeyForTenant)


def _failed(on_body, status: int = 403) -> Exception:
    interface = Interface(status=status, body=on_body)
    with pytest.raises(ai_client.FAILURES) as failed:
        call(interface.client(max_retries=0))
    return failed.value


def test_blocked_is_the_code_and_only_the_code(on):
    blocked = {"type": "error", "error": {"type": "permission_error", "code": "AI_SERVICE_BLOCKED", "message": "x"},
               "request_id": "req_words"}
    other = {"type": "error", "error": {"type": "permission_error", "code": "AI_AUTH_FAILED", "message": "x"}}

    assert ai_client.blocked(_failed(blocked)) is True
    assert ai_client.blocked(_failed({**blocked, "error": {**blocked["error"]}}, status=503)) is True
    assert ai_client.blocked(_failed(other)) is False


@pytest.mark.parametrize("body", ["", "not json", {"error": "AI_SERVICE_BLOCKED"}, {"code": "AI_SERVICE_BLOCKED"},
                                  ["AI_SERVICE_BLOCKED"], {"error": None}])
def test_a_body_missing_or_of_another_shape_is_not_blocked(on, body):
    assert ai_client.blocked(_failed(body)) is False


def test_errors_with_no_body_are_not_blocked():
    assert ai_client.blocked(ai_client.NoKeyForTenant()) is False
    assert ai_client.blocked(anthropic.APIConnectionError(request=httpx.Request("POST", URL))) is False
    assert ai_client.blocked(ValueError("x")) is False


# -- the check (3.2) ---------------------------------------------------------------------


def test_switched_off_the_check_passes_whatever_the_rest_says(monkeypatch):
    for name in ("ai_hub_base_url", "ai_hub_client_id", "ai_hub_api_key", "ai_hub_tenant_slug"):
        monkeypatch.setattr(settings, name, "wrong words ’")
    monkeypatch.setattr(settings, "anthropic_api_key", ANTHROPIC_KEY)
    monkeypatch.setattr(settings, "openai_api_key", OPENAI_KEY)
    monkeypatch.setattr(settings, "billing_report_enabled", "ture")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "words")
    monkeypatch.setattr(ai_client, "_check_tenant", lambda slug: pytest.fail("the database was read"))

    for switch in ("", "false", " false "):
        monkeypatch.setattr(settings, "ai_hub_enabled", switch)
        for env in ("demo", "production"):
            assert ai_client.check_configuration(env) is None


@pytest.mark.parametrize(
    "url",
    [
        URL,
        f"{URL}/",
        "http://aihub/anthropic",
        "https://ai-hub.example/anthropic",
        "https://ai-hub.example:8443/anthropic/",
    ],
)
def test_the_check_passes_an_address_as_the_design_says(monkeypatch, on, url):
    monkeypatch.setattr(settings, "ai_hub_base_url", url)

    assert ai_client.check_configuration("demo") is None


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://ai-hub.example",
        "https://ai-hub.example/",
        "https://ai-hub.example/anthropic/v1",
        "https://ai-hub.example/Anthropic",
        "https://ai-hub.example/anthropic//",
        "https://user:words@ai-hub.example/anthropic",
        "https://user@ai-hub.example/anthropic",
        "https://ai-hub.example/anthropic?beta=true",
        "https://ai-hub.example/anthropic?",
        "https://ai-hub.example/anthropic#words",
        "http://ai-hub.example/anthropic",
        "http://10.0.0.5:8000/anthropic",
        "ftp://aihub/anthropic",
        "aihub/anthropic",
        " https://ai-hub.example/anthropic",
        "https:///anthropic",
        "https://ai-hub.example:notaport/anthropic",
    ],
)
def test_the_check_refuses_each_wrong_address_naming_the_variable(monkeypatch, on, url):
    monkeypatch.setattr(settings, "ai_hub_base_url", url)

    with pytest.raises(InstanceError, match="AI_HUB_BASE_URL") as refused:
        ai_client.check_configuration("demo")

    says_no_value(str(refused.value))
    if url:
        assert url.strip() not in str(refused.value)


@pytest.mark.parametrize("name", ["ai_hub_client_id", "ai_hub_api_key"])
@pytest.mark.parametrize("value", ["", "two words", "tab\there", " leading", "trailing\n", "中文words", "curly’quote",
                                   "été"])
def test_the_check_refuses_an_id_or_key_missing_or_not_visible_ascii(monkeypatch, on, name, value):
    monkeypatch.setattr(settings, name, value)

    with pytest.raises(InstanceError, match=name.upper()) as refused:
        ai_client.check_configuration("demo")

    says_no_value(str(refused.value))
    if value.strip():
        assert value.strip() not in str(refused.value)


def test_the_check_refuses_an_anthropic_key(monkeypatch, on):
    monkeypatch.setattr(settings, "anthropic_api_key", ANTHROPIC_KEY)

    with pytest.raises(InstanceError, match="ANTHROPIC_API_KEY") as refused:
        ai_client.check_configuration("demo")

    says_no_value(str(refused.value))


@pytest.mark.parametrize("token", ["plain-words-for-a-token", ""])
def test_the_check_refuses_an_anthropic_token_in_the_environment(monkeypatch, on, token):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", token)

    with pytest.raises(InstanceError, match="ANTHROPIC_AUTH_TOKEN") as refused:
        ai_client.check_configuration("demo")

    assert "plain-words-for-a-token" not in str(refused.value)


@pytest.mark.parametrize("report", ["true", " true ", "ture", "TRUE", "1"])
def test_the_check_refuses_the_usage_report_on_or_mistyped(monkeypatch, on, report):
    monkeypatch.setattr(settings, "billing_report_enabled", report)

    with pytest.raises(InstanceError, match="BILLING_REPORT_ENABLED"):
        ai_client.check_configuration("demo")


@pytest.mark.parametrize("report", ["", "false", " false "])
def test_the_check_passes_the_usage_report_off(monkeypatch, on, report):
    monkeypatch.setattr(settings, "billing_report_enabled", report)

    assert ai_client.check_configuration("demo") is None


def test_the_demo_passes_with_an_openai_key_and_no_tenant(monkeypatch, on):
    monkeypatch.setattr(settings, "openai_api_key", OPENAI_KEY)
    monkeypatch.setattr(settings, "ai_hub_tenant_slug", "")
    monkeypatch.setattr(ai_client, "_check_tenant", lambda slug: pytest.fail("the database was read"))

    assert ai_client.check_configuration("demo") is None


def test_production_passes_with_its_tenant_read_from_the_database(production):
    assert ai_client.check_configuration("production") is None

    assert production == [SLUG]


def test_production_refuses_an_openai_key(monkeypatch, production):
    monkeypatch.setattr(settings, "openai_api_key", OPENAI_KEY)

    with pytest.raises(InstanceError, match="OPENAI_API_KEY") as refused:
        ai_client.check_configuration("production")

    says_no_value(str(refused.value))
    assert production == []


@pytest.mark.parametrize("slug", ["", "   "])
def test_production_refuses_no_tenant(monkeypatch, production, slug):
    monkeypatch.setattr(settings, "ai_hub_tenant_slug", slug)

    with pytest.raises(InstanceError, match="AI_HUB_TENANT_SLUG"):
        ai_client.check_configuration("production")

    assert production == []


def test_the_check_refuses_a_database_it_cannot_read_without_its_password(monkeypatch, on):
    monkeypatch.setattr(settings, "mysql_url", "mysql://app:s3cret%21@127.0.0.1:1/chatbot")

    with pytest.raises(InstanceError, match="MYSQL_URL") as refused:
        ai_client.check_configuration("production")

    assert "s3cret" not in str(refused.value)
    says_no_value(str(refused.value))


@pytest.fixture
def tenants(mysql_url, monkeypatch):
    """A production database at head with an active tenant and a closed one."""
    at_head(monkeypatch, mysql_url, "production")
    conn = raw(mysql_url)
    try:
        insert(conn, "tenant", tenant_row(SLUG, kind="internal"))
        insert(conn, "tenant", tenant_row("ai-hub-closed", status="closed"))
    finally:
        conn.close()
    monkeypatch.setattr(settings, "mysql_url", mysql_url)
    return mysql_url


@pytest.mark.integration
@pytest.mark.parametrize("slug", [SLUG, "ai-hub-closed"])
def test_the_check_passes_a_tenant_in_the_database_closed_or_not(monkeypatch, tenants, on, slug):
    monkeypatch.setattr(settings, "ai_hub_tenant_slug", slug)

    assert ai_client.check_configuration("production") is None


@pytest.mark.integration
@pytest.mark.parametrize("slug", ["AI-Hub-Tenant", f"{SLUG} ", "ai-hub-nobody"])
def test_the_check_refuses_a_slug_only_sql_would_match(monkeypatch, tenants, on, slug):
    monkeypatch.setattr(settings, "ai_hub_tenant_slug", slug)

    with pytest.raises(InstanceError, match="AI_HUB_TENANT_SLUG") as refused:
        ai_client.check_configuration("production")

    says_no_value(str(refused.value))
    assert tenants not in str(refused.value)
