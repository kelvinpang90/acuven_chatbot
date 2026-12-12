"""The onboarding Graph requests (CHAT-TASK-024): what goes out, what comes back, how each fails.

httpx.MockTransport throughout -- nothing here reaches Meta. Meta's error
messages in the stand-in answers quote the token and the code, and httpx's own
exceptions quote the address, so the tests that look for the credentials in
logs and in the exceptions have something to find if they leak.
"""
import json
import logging

import httpx
import pytest

from app.tenancy import whatsapp_onboard as onboard
from app.tenancy.whatsapp_onboard import GraphFailed

APP_ID = "1234"
APP_SECRET = "test-app-secret"
CODE = "test-code"
TOKEN = "test-token"
WABA = "5678"
NUMBER = "9012"
SECRETS = (APP_SECRET, CODE, TOKEN)


class Meta:
    """A Graph that answers from a script, and remembers every request it saw."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, type) and issubclass(answer, Exception):
            # httpx's own wording carries the address, credentials and all.
            raise answer(f"failed on {request.url}", request=request)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            # A fresh response per request: one answer serves many parametrized tests.
            return answer()
        return answer


@pytest.fixture
def meta(monkeypatch):
    def install(*answers) -> Meta:
        graph = Meta(*answers)
        monkeypatch.setattr(onboard, "_transport", httpx.MockTransport(graph))
        return graph

    return install


def ok(body) -> httpx.Response:
    return httpx.Response(200, json=body)


META_ERROR = {
    "error": {
        "message": f"Invalid OAuth access token {TOKEN}, code {CODE}, secret {APP_SECRET}",
        "type": "OAuthException",
        "code": 190,
        "error_subcode": 463,
        "fbtrace_id": "AbCdEf1",
    }
}

# Each function, called with the stand-in credentials, and an answer it takes as success.
CALLS = {
    "exchange_code": (
        lambda: onboard.exchange_code(app_id=APP_ID, app_secret=APP_SECRET, code=CODE),
        {"access_token": TOKEN, "token_type": "bearer"},
    ),
    "display_number": (
        lambda: onboard.display_number(token=TOKEN, waba_id=WABA, phone_number_id=NUMBER),
        {"data": [{"id": NUMBER, "display_phone_number": "+60 12-345 6789"}]},
    ),
    "subscribe": (
        lambda: onboard.subscribe(token=TOKEN, waba_id=WABA),
        {"success": True},
    ),
    "request_sync": (
        lambda: onboard.request_sync(token=TOKEN, phone_number_id=NUMBER, sync_type="history"),
        {"messaging_product": "whatsapp", "request_id": "req-1"},
    ),
    "number_status": (
        lambda: onboard.number_status(token=TOKEN, phone_number_id=NUMBER),
        {"display_phone_number": "+60 12-345 6789", "id": NUMBER},
    ),
}


def _assert_hides(*texts: str):
    for text in texts:
        for secret in SECRETS:
            assert secret not in text


def _only(graph: Meta) -> httpx.Request:
    assert len(graph.requests) == 1
    return graph.requests[0]


def _assert_sent(request: httpx.Request, method: str, path: str, params: dict, *, bearer: bool = True):
    assert request.method == method
    assert request.url.scheme == "https"
    assert request.url.host == "graph.facebook.com"
    assert request.url.path == f"/v26.0/{path}"
    assert dict(request.url.params) == params
    assert len(request.url.params.multi_items()) == len(params)
    if bearer:
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
    else:
        assert "authorization" not in request.headers
    assert request.extensions["timeout"] == {"connect": 20.0, "read": 20.0, "write": 20.0, "pool": 20.0}


# --- what each function sends, and what it returns


def test_the_version_is_the_modules_own():
    assert onboard.GRAPH_VERSION == "v26.0"
    assert onboard.GRAPH_BASE == "https://graph.facebook.com/v26.0"


def test_exchange_code_sends_the_app_and_the_code_and_returns_the_token(meta):
    graph = meta(ok({"access_token": TOKEN, "token_type": "bearer"}))

    assert onboard.exchange_code(app_id=APP_ID, app_secret=APP_SECRET, code=CODE) == TOKEN

    request = _only(graph)
    _assert_sent(
        request,
        "GET",
        "oauth/access_token",
        {"client_id": APP_ID, "client_secret": APP_SECRET, "code": CODE},
        bearer=False,
    )
    assert request.content == b""


def test_display_number_lists_the_wabas_numbers_and_picks_the_one_asked(meta):
    graph = meta(ok({"data": [
        {"id": "1111", "display_phone_number": "+60 11-111 1111"},
        {"id": NUMBER, "display_phone_number": "+60 12-345 6789"},
    ]}))

    assert onboard.display_number(token=TOKEN, waba_id=WABA, phone_number_id=NUMBER) == "+60 12-345 6789"

    request = _only(graph)
    _assert_sent(request, "GET", f"{WABA}/phone_numbers", {"fields": "id,display_phone_number", "limit": "100"})
    assert request.content == b""


def test_display_number_is_none_when_the_waba_has_no_such_number(meta):
    meta(ok({"data": [{"id": "1111", "display_phone_number": "+60 11-111 1111"}]}))
    assert onboard.display_number(token=TOKEN, waba_id=WABA, phone_number_id=NUMBER) is None


def test_display_number_is_none_for_an_empty_list(meta):
    meta(ok({"data": []}))
    assert onboard.display_number(token=TOKEN, waba_id=WABA, phone_number_id=NUMBER) is None


@pytest.mark.parametrize("item", [{"id": NUMBER}, {"id": NUMBER, "display_phone_number": None},
                                  {"id": NUMBER, "display_phone_number": ""}])
def test_display_number_fails_unknown_when_the_number_has_no_display(meta, item):
    meta(ok({"data": [item]}))
    with pytest.raises(GraphFailed) as failed:
        onboard.display_number(token=TOKEN, waba_id=WABA, phone_number_id=NUMBER)
    assert failed.value.unknown is True


@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": {"id": NUMBER}}, {"data": "x"}])
def test_display_number_fails_unknown_when_data_is_not_a_list(meta, body):
    meta(ok(body))
    with pytest.raises(GraphFailed) as failed:
        onboard.display_number(token=TOKEN, waba_id=WABA, phone_number_id=NUMBER)
    assert failed.value.unknown is True


def test_subscribe_posts_to_the_wabas_subscribed_apps(meta):
    graph = meta(ok({"success": True}))

    assert onboard.subscribe(token=TOKEN, waba_id=WABA) is None

    request = _only(graph)
    _assert_sent(request, "POST", f"{WABA}/subscribed_apps", {})
    assert request.content == b""


@pytest.mark.parametrize("body", [{"success": False}, {}, {"success": None}])
def test_subscribe_without_success_fails_and_is_known_not_done(meta, body):
    meta(ok(body))
    with pytest.raises(GraphFailed) as failed:
        onboard.subscribe(token=TOKEN, waba_id=WABA)
    assert failed.value.unknown is False
    assert "subscribe" in str(failed.value)


@pytest.mark.parametrize("sync_type", ["history", "smb_app_state_sync"])
def test_request_sync_posts_the_sync_type_and_returns_the_request_id(meta, sync_type):
    graph = meta(ok({"messaging_product": "whatsapp", "request_id": "req-1"}))

    assert onboard.request_sync(token=TOKEN, phone_number_id=NUMBER, sync_type=sync_type) == "req-1"

    request = _only(graph)
    _assert_sent(request, "POST", f"{NUMBER}/smb_app_data", {})
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {"messaging_product": "whatsapp", "sync_type": sync_type}


def test_request_sync_without_a_request_id_is_none(meta):
    meta(ok({"messaging_product": "whatsapp"}))
    assert onboard.request_sync(token=TOKEN, phone_number_id=NUMBER, sync_type="history") is None


@pytest.mark.parametrize("sync_type", ["", "History", "contacts", "smb_message_echoes"])
def test_request_sync_refuses_another_sync_type_before_sending(meta, sync_type):
    graph = meta()
    with pytest.raises(ValueError):
        onboard.request_sync(token=TOKEN, phone_number_id=NUMBER, sync_type=sync_type)
    assert graph.requests == []


def test_number_status_asks_for_the_five_fields_and_returns_them(meta):
    answer = {
        "display_phone_number": "+60 12-345 6789",
        "verified_name": "Acuven",
        "is_on_biz_app": True,
        "platform_type": "CLOUD_API",
        "quality_rating": "GREEN",
        "id": NUMBER,
    }
    graph = meta(ok(answer))

    assert onboard.number_status(token=TOKEN, phone_number_id=NUMBER) == {
        "display_phone_number": "+60 12-345 6789",
        "verified_name": "Acuven",
        "is_on_biz_app": True,
        "platform_type": "CLOUD_API",
        "quality_rating": "GREEN",
    }

    request = _only(graph)
    _assert_sent(
        request,
        "GET",
        NUMBER,
        {"fields": "display_phone_number,verified_name,is_on_biz_app,platform_type,quality_rating"},
    )
    assert request.content == b""


def test_number_status_leaves_what_meta_left_out_as_none(meta):
    meta(ok({"id": NUMBER, "verified_name": "Acuven"}))
    assert onboard.number_status(token=TOKEN, phone_number_id=NUMBER) == {
        "display_phone_number": None,
        "verified_name": "Acuven",
        "is_on_biz_app": None,
        "platform_type": None,
        "quality_rating": None,
    }


def test_exchange_code_without_an_access_token_fails_unknown(meta):
    meta(ok({"token_type": "bearer"}))
    with pytest.raises(GraphFailed) as failed:
        onboard.exchange_code(app_id=APP_ID, app_secret=APP_SECRET, code=CODE)
    assert failed.value.unknown is True


# --- every failure, for every function, and whether Meta may have acted

FAILURES = [
    # Surely not delivered, or surely not done.
    ("connect error", httpx.ConnectError, False),
    ("connect timeout", httpx.ConnectTimeout, False),
    ("pool timeout", httpx.PoolTimeout, False),
    ("redirect", lambda: httpx.Response(302, headers={"location": "https://graph.facebook.com/elsewhere"}), False),
    ("not modified", lambda: httpx.Response(304), False),
    ("bad request", lambda: httpx.Response(400, json=META_ERROR), False),
    ("unauthorized", lambda: httpx.Response(401, json=META_ERROR), False),
    ("not found", lambda: httpx.Response(404, text="nothing here"), False),
    ("too many", lambda: httpx.Response(429, json=META_ERROR), False),
    # Meta may have done it.
    ("read timeout", httpx.ReadTimeout, True),
    ("write timeout", httpx.WriteTimeout, True),
    ("dropped", httpx.RemoteProtocolError, True),
    ("read error", httpx.ReadError, True),
    ("write error", httpx.WriteError, True),
    ("other request error", httpx.UnsupportedProtocol, True),
    ("server error", lambda: httpx.Response(500, json=META_ERROR), True),
    ("unavailable", lambda: httpx.Response(503, text="try later"), True),
    ("not json", lambda: httpx.Response(200, text="<html>ok</html>"), True),
    ("json list", lambda: httpx.Response(200, json=[{"success": True}]), True),
    ("json string", lambda: httpx.Response(200, json="ok"), True),
    ("empty", lambda: httpx.Response(200), True),
]


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize(("_kind", "answer", "unknown"), FAILURES, ids=[f[0] for f in FAILURES])
def test_each_failure_raises_graph_failed_with_its_unknown(meta, call, _kind, answer, unknown):
    graph = meta(answer)
    invoke, _success = CALLS[call]

    with pytest.raises(GraphFailed) as failed:
        invoke()

    # Once: no retry, no redirect followed.
    assert len(graph.requests) == 1
    assert failed.value.unknown is unknown
    # From None: neither httpx's exception nor anything else rides along.
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None
    assert failed.value.__suppress_context__ is True
    _assert_hides(str(failed.value), repr(failed.value))
    assert "graph.facebook.com" not in str(failed.value)


def test_the_message_names_meta_errors_parts_but_not_its_message(meta):
    meta(httpx.Response(400, json=META_ERROR))
    with pytest.raises(GraphFailed) as failed:
        onboard.subscribe(token=TOKEN, waba_id=WABA)

    message = str(failed.value)
    assert message.startswith("subscribe failed: HTTP 400")
    for part in ("type=OAuthException", "code=190", "error_subcode=463", "fbtrace_id=AbCdEf1"):
        assert part in message
    assert "Invalid OAuth" not in message


def test_a_transport_failure_names_the_action_and_the_kind(meta):
    meta(httpx.ConnectError)
    with pytest.raises(GraphFailed) as failed:
        onboard.exchange_code(app_id=APP_ID, app_secret=APP_SECRET, code=CODE)
    assert str(failed.value).startswith("exchange_code failed: ConnectError")
    assert "failed on" not in str(failed.value)


# --- logs


LOUD = ("httpx", "httpcore")


@pytest.fixture
def loud(caplog):
    """Everything at DEBUG, httpx and httpcore included, as an operator chasing a fault might set it."""
    caplog.set_level(logging.DEBUG)
    for name in LOUD:
        caplog.set_level(logging.DEBUG, logger=name)
    return caplog


def test_httpx_itself_would_log_the_address(loud):
    """The control: unquietened, httpx writes the exchange's address, secret and code in it."""
    transport = httpx.MockTransport(lambda request: ok({"access_token": TOKEN}))
    with httpx.Client(transport=transport) as client:
        client.get(f"{onboard.GRAPH_BASE}/oauth/access_token", params={"client_secret": APP_SECRET, "code": CODE})
    assert APP_SECRET in loud.text


SUCCESS_AND_FAILURE = [
    (call, outcome)
    for call in CALLS
    for outcome in ("success", "meta refused", "server error", "timed out", "connect error")
]


@pytest.mark.parametrize(("call", "outcome"), SUCCESS_AND_FAILURE)
def test_no_credential_reaches_the_log_or_the_exception(meta, loud, call, outcome):
    invoke, success = CALLS[call]
    answer = {
        "success": ok(success),
        "meta refused": httpx.Response(400, json=META_ERROR),
        "server error": httpx.Response(500, json=META_ERROR),
        "timed out": httpx.ReadTimeout,
        "connect error": httpx.ConnectError,
    }[outcome]
    meta(answer)

    shown = []
    if outcome == "success":
        invoke()
    else:
        with pytest.raises(GraphFailed) as failed:
            invoke()
        shown = [str(failed.value), repr(failed.value)]

    _assert_hides(loud.text, *(record.getMessage() for record in loud.records), *shown)
    # And the two loggers are back where the operator had them.
    for name in LOUD:
        assert logging.getLogger(name).level == logging.DEBUG


def test_the_loggers_are_restored_when_something_unforeseen_escapes(meta, loud):
    meta(RuntimeError("not httpx's"))
    with pytest.raises(RuntimeError):
        onboard.subscribe(token=TOKEN, waba_id=WABA)
    for name in LOUD:
        assert logging.getLogger(name).level == logging.DEBUG


def test_the_loggers_are_left_alone_when_already_quieter(meta):
    meta(ok({"success": True}))
    quieter = logging.getLogger("httpx")
    before = quieter.level
    quieter.setLevel(logging.ERROR)
    try:
        seen = []
        original = onboard._transport

        def watching(request):
            seen.append(quieter.level)
            return original.handle_request(request)

        onboard._transport = httpx.MockTransport(watching)
        onboard.subscribe(token=TOKEN, waba_id=WABA)
        assert seen == [logging.ERROR]
        assert quieter.level == logging.ERROR
    finally:
        quieter.setLevel(before)


def test_during_the_request_both_loggers_are_at_warning(meta, loud):
    seen = []
    graph = meta(ok({"success": True}))

    def watching(request):
        seen.append(tuple(logging.getLogger(name).level for name in LOUD))
        return graph(request)

    onboard._transport = httpx.MockTransport(watching)
    onboard.subscribe(token=TOKEN, waba_id=WABA)

    assert seen == [(logging.WARNING, logging.WARNING)]
