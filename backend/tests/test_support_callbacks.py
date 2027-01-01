"""The business system's callback of a staff decision (CHAT-TASK-218), without a database.

DESIGN_INTEGRATION.md 8 and 15.19. The app is the demo instance's with
BUSINESS_SYSTEMS_ENABLED on, its lifespan not run. The key is read from a
stand-in `inbound_key`, the card's result written by a stand-in
`record_callback`, and Redis is test_integrations_signing.py's stand-in; the
clock is held at the signature's timestamp. Against a database it is
test_support_callbacks_db.py.
"""
import asyncio
import json
import logging
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import instance
from app.config import settings
from app.integrations import actions, signing
from app.integrations import service as integrations
from app.main import create_app
from app.routers import support_callbacks as callbacks
from tests.test_integrations_signing import FakeRedis

SECRET = "orange-river-paper-window"
TS = 1790325000
PUBLIC_ID = "ig_" + "a1" * 12
PATH = f"{callbacks.PREFIX}{callbacks.CONFIRMATION}"
INVOCATION = "01890a5d-ac96-774b-bcce-b302099a8057"
CONN = object()
KEY = integrations.InboundKey(7, 3, PUBLIC_ID, 1, SECRET)
CALLBACK = {"callback_id": "cb-1", "invocation_id": INVOCATION, "pending_id": "RF-1", "outcome": "approved",
            "message": "Refund of RM 59.00 approved."}

_request_ids = iter(range(1, 10**6))


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    signing.reset()
    monkeypatch.setattr(signing, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield fake
    signing.reset()


@pytest.fixture
def desk(redis):
    """The key found, the card written, the clock at TS; each stand-in records what it was given."""
    given = SimpleNamespace(keys=[], recorded=[], key=KEY, called=SimpleNamespace(outcome=actions.WRITTEN),
                            redis=redis)

    def inbound_key(connection, public_id, key_version):
        assert connection is CONN
        given.keys.append((public_id, key_version))
        if isinstance(given.key, BaseException):
            raise given.key
        return given.key

    def record_callback(connection, **arguments):
        assert connection is CONN
        given.recorded.append(arguments)
        if isinstance(given.called, BaseException):
            raise given.called
        return given.called

    with patch.object(callbacks, "_engine", return_value=SimpleNamespace(begin=lambda: nullcontext(CONN))), \
            patch.object(callbacks, "_clock", return_value=float(TS)), \
            patch.object(integrations, "inbound_key", side_effect=inbound_key), \
            patch.object(actions, "record_callback", side_effect=record_callback):
        yield given


@pytest.fixture
def http(desk):
    with patch.object(settings, "business_systems_enabled", True):
        yield TestClient(create_app())


def _signed(body: bytes, target: str = PATH, *, request_id=None, secret=SECRET, version=1, timestamp=TS) -> dict:
    return signing.sign_headers(
        api_key=PUBLIC_ID, key_version=version, secret=secret, method="POST", target=target, body=body,
        timestamp=timestamp, request_id=request_id or f"req-{next(_request_ids)}",
    )


def _body(**changes) -> bytes:
    fields = {**CALLBACK, **changes}
    return json.dumps({name: value for name, value in fields.items() if value is not ...}).encode("utf-8")


def _send(http, body: bytes | None = None, target: str = PATH, headers=None, **signed):
    body = _body() if body is None else body
    return http.post(target, content=body, headers=_signed(body, target, **signed) if headers is None else headers)


def _said(response, status, detail):
    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert response.headers["cache-control"] == "no-store"


# --- mounted


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_the_switch_off_there_is_no_such_path(env):
    with patch.multiple(settings, chatbot_env=env, business_systems_enabled=False):
        app = create_app()
    response = TestClient(app).post(PATH, content=_body())
    assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_the_switch_on_the_path_is_there_on_both_instances(env):
    with patch.multiple(settings, chatbot_env=env, business_systems_enabled=True):
        app = create_app()
    assert TestClient(app).request("TRACE", PATH).status_code == 405


# --- taken


def test_a_callback_signed_right_is_written_and_answered_ok(http, desk):
    response = _send(http)

    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert desk.keys == [(PUBLIC_ID, 1)]
    assert desk.recorded == [{
        "integration_id": KEY.integration_id, "invocation_id": INVOCATION, "outcome": "approved",
        "callback_id": "cb-1", "pending_id": "RF-1", "message": "Refund of RM 59.00 approved.",
        "now": datetime.fromtimestamp(TS),
    }]


@pytest.mark.parametrize("outcome", [actions.SAME, actions.KEPT])
def test_the_same_result_again_and_the_first_kept_are_ok_too(http, desk, outcome):
    desk.called = SimpleNamespace(outcome=outcome)

    response = _send(http)
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_null_is_left_out_and_content_type_is_not_looked_at(http, desk):
    body = _body(pending_id=None, message=None)
    response = http.post(PATH, content=body, headers={**_signed(body), "Content-Type": "text/plain"})

    assert response.status_code == 200
    assert (desk.recorded[0]["pending_id"], desk.recorded[0]["message"]) == (None, None)
    _send(http, _body(pending_id=..., message=...))
    assert (desk.recorded[1]["pending_id"], desk.recorded[1]["message"]) == (None, None)


def test_a_message_past_500_characters_is_cut_and_taken_the_body_never_logged(http, desk, caplog):
    caplog.set_level(logging.DEBUG)
    message = "批" * 499 + "准OVER-THE-LIMIT"

    assert _send(http, _body(message=message)).status_code == 200

    assert desk.recorded[0]["message"] == "批" * 499 + "准"
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "cut to 500" in logged and PUBLIC_ID in logged
    for secret in ("OVER-THE-LIMIT", "批", SECRET, "cb-1", "RF-1", INVOCATION):
        assert secret not in logged


# --- the path and query as they came


@pytest.mark.parametrize("query", ["", "?b=%2F&a=1&A=2&a=", "?z=1"])
def test_the_signature_is_over_the_path_and_query_as_they_came(http, desk, query):
    assert _send(http, target=PATH + query).status_code == 200


def test_a_signature_over_another_query_or_none_is_refused(http, desk):
    body = _body()
    _said(http.post(PATH + "?a=1", content=body, headers=_signed(body, PATH)), 401, "unauthorized")
    _said(http.post(PATH, content=body, headers=_signed(body, PATH + "?a=1")), 401, "unauthorized")
    _said(http.post(PATH + "?a=2", content=body, headers=_signed(body, PATH + "?a=1")), 401, "unauthorized")
    assert desk.recorded == []


# --- 8 KB


def test_a_body_past_8_kb_is_413_and_nothing_is_looked_up(http, desk):
    body = _body(message="x" * (8 * 1024))

    _said(_send(http, body), 413, "too_large")
    assert (desk.keys, desk.recorded, desk.redis.calls) == ([], [], [])
    # 8 KB exactly is read, and is then only what it says.
    exactly = b" " * (8 * 1024 - len(_body())) + _body()
    assert _send(http, exactly).status_code == 200


def _request(chunks, headers=()):
    """A request whose body comes in `chunks`; the list it records how many were asked for."""
    asked = []
    pending = list(chunks)

    async def receive():
        asked.append(1)
        chunk = pending.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(pending)}

    scope = {"type": "http", "method": "POST", "path": PATH, "headers": list(headers), "query_string": b""}
    return Request(scope, receive), asked


def test_a_body_coming_past_8_kb_is_not_read_to_its_end():
    request, asked = _request([b"x" * 4096] * 5)

    with pytest.raises(HTTPException) as refused:
        asyncio.run(callbacks.read_body(request))
    assert (refused.value.status_code, refused.value.detail) == (413, "too_large")
    assert len(asked) == 3


def test_a_body_declared_past_8_kb_is_not_read_at_all():
    request, asked = _request([b"{}"], headers=[(b"content-length", b"8193")])

    with pytest.raises(HTTPException) as refused:
        asyncio.run(callbacks.read_body(request))
    assert refused.value.status_code == 413 and asked == []


# --- 401, all alike


def _refusals(body: bytes) -> list[dict]:
    """A wrong signature, a version the key is not, too early, too late, a header left out, a version out of form."""
    signed = _signed(body)
    return [
        _signed(body, secret="another-secret"),
        _signed(body, version=2),
        _signed(body, timestamp=TS - 301),
        _signed(body, timestamp=TS + 301),
        {name: value for name, value in signed.items() if name != signing.TIMESTAMP_HEADER},
        {**signed, signing.KEY_VERSION_HEADER: "01"},
    ]


def test_every_refusal_is_the_same_401_and_nothing_is_written(http, desk):
    body = _body()
    answers = [http.post(PATH, content=body, headers=headers) for headers in _refusals(body)]

    for response in answers:
        _said(response, 401, "unauthorized")
    assert len({response.content for response in answers}) == 1
    assert desk.recorded == [] and desk.redis.calls == []
    # 300 seconds either way is taken.
    assert _send(http, timestamp=TS - 300).status_code == 200
    assert _send(http, timestamp=TS + 300).status_code == 200


def test_a_version_with_no_key_is_401_as_a_wrong_signature_is(http, desk):
    desk.key = None

    _said(_send(http, version=2), 401, "unauthorized")
    assert desk.keys == [(PUBLIC_ID, 2)] and desk.recorded == [] and desk.redis.calls == []


def test_a_request_id_used_already_is_401(http, desk):
    assert _send(http, request_id="req-once").status_code == 200
    _said(_send(http, request_id="req-once"), 401, "unauthorized")
    assert len(desk.recorded) == 1


def test_a_header_given_twice_is_401(http, desk):
    body = _body()
    signed = _signed(body)
    headers = list(signed.items()) + [(signing.SIGNATURE_HEADER, signed[signing.SIGNATURE_HEADER])]

    _said(http.post(PATH, content=body, headers=headers), 401, "unauthorized")
    assert desk.keys == []


def test_nothing_is_logged_of_a_refusal(http, desk, caplog):
    caplog.set_level(logging.DEBUG)
    _send(http, version=2)
    desk.key = None
    _send(http)

    assert PUBLIC_ID not in caplog.text and SECRET not in caplog.text


# --- 503, then taken with another request id


@pytest.mark.parametrize("failure", [
    integrations.KeyUnreadable(f"the inbound key 1 of the integration {PUBLIC_ID} cannot be opened"),
    sa.exc.OperationalError("SELECT", {}, Exception("gone")),
])
def test_a_key_that_cannot_be_read_is_503_then_taken(http, desk, failure, caplog):
    desk.key = failure

    _said(_send(http), 503, "unavailable")
    assert desk.recorded == [] and desk.redis.calls == []
    assert PUBLIC_ID not in caplog.text

    desk.key = KEY
    assert _send(http).status_code == 200


def test_redis_not_there_is_503_then_taken(http, desk):
    desk.redis.error = ConnectionError("down")
    _said(_send(http), 503, "unavailable")
    assert desk.recorded == []

    desk.redis.error = None
    assert _send(http).status_code == 200


def test_a_database_not_there_for_the_card_is_503_then_taken_with_another_request_id(http, desk):
    desk.called = sa.exc.OperationalError("UPDATE", {}, Exception("gone"))
    _said(_send(http), 503, "unavailable")

    desk.called = SimpleNamespace(outcome=actions.WRITTEN)
    assert _send(http).status_code == 200
    assert len(desk.recorded) == 2


# --- 422 and 404


@pytest.mark.parametrize("body", [
    b"not json",
    b"[]",
    b'"text"',
    b"\xff\xfe",
    _body(callback_id=...),
    _body(callback_id=""),
    _body(callback_id="c" * 65),
    _body(callback_id="has space"),
    _body(callback_id=1),
    _body(outcome="pending"),
    _body(outcome=...),
    _body(invocation_id=...),
    _body(invocation_id=7),
    _body(pending_id=""),
    _body(pending_id="p" * 129),
    _body(pending_id=12),
    _body(message=["no"]),
])
def test_a_callback_not_in_form_is_422(http, desk, body):
    _said(_send(http, body), 422, "invalid")
    assert desk.recorded == []


def test_a_pending_id_of_128_characters_is_taken(http, desk):
    assert _send(http, _body(pending_id="p" * 128)).status_code == 200


@pytest.mark.parametrize("invocation_id", ["not-a-uuid", INVOCATION.upper(), INVOCATION + "0", ""])
def test_an_invocation_id_not_in_a_uuids_form_is_404_never_looked_up(http, desk, invocation_id):
    _said(_send(http, _body(invocation_id=invocation_id)), 404, "no_such_action")
    assert desk.recorded == []


def test_no_card_sent_for_this_integration_is_404(http, desk):
    desk.called = None

    _said(_send(http), 404, "no_such_action")
    assert len(desk.recorded) == 1
