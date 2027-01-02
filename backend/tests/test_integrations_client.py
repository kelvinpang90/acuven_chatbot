"""The support contract's client (CHAT-TASK-182).

DESIGN_INTEGRATION.md 15.4 and SUPPORT_CONTRACT_V1.md 4. Most tests give the
client a stand-in transport that keeps each request and answers from a list,
the last answer standing for every attempt after; the ones about time, proxies
and the bytes on the wire use a small HTTP server on this machine, with the
attempt's time cut to a second. Redis, for checking the signatures, is a
stand-in that keeps values.
"""
import gzip
import json
import logging
import socket
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
import pytest

from app.config import settings
from app.integrations import client, contacts, signing

SECRET = "orange-river-paper-window"
KEY_VERSION = 3
ENDPOINT = client.Endpoint(base_url="https://shop.example.test", public_id="ig_shop1",
                           key_version=KEY_VERSION, secret=SECRET)
TENANT_REF = "acuven-shop-demo"
INVOCATION_ID = "0193b1f2-7c1e-7a00-8000-00000000abcd"
SUBJECT = "member:secret-1024"
CONVERSATION = client.Conversation(id="c_77", channel="webchat", locale="zh")
CUSTOMER = client.Customer(subject=SUBJECT, verified_via="webchat_token",
                           verified_at=datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc))
INPUT = {"order_no": "AS-hidden-0007", "note": "蓝色"}

MANIFEST = {
    "contract_version": "1.1",
    "system": {"kind": "shop", "name": "Shop Demo"},
    "capabilities": [{
        "name": "shop_order_status", "description": "One of the customer's orders.", "risk": "read",
        "requires_customer": True,
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }],
}


def reply(status=200, body=None, *, raw=None, headers=None):
    """A fresh answer for each attempt."""
    def make(request):
        content = raw if raw is not None else (
            json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else b"")
        return httpx.Response(status, content=content, headers=headers)
    return make


OK = reply(body={"status": "ok", "data": {"state": "shipped"}})
READY = reply(body={"status": "ready", "summary": "Refund 1 blue T-shirt (M), RM 59.00"})
PENDING = reply(body={"status": "pending_confirmation", "pending_id": "RF-1", "summary": "Refund RM 59.00"})
MANIFEST_OK = reply(body=MANIFEST)
TOO_LARGE = reply(raw=b" " * (300 * 1024))


def streamed_too_large(request):
    return httpx.Response(200, content=iter([b" " * 65536] * 5))


class Recorder:
    """A transport factory: a new stand-in for each attempt, answering from `answers` in turn."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []
        self.made = 0

    def __call__(self):
        self.made += 1
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer(request)


def invoke(*answers, risk="read", seconds_left=50.0, customer=CUSTOMER, preview_token=None, **contact):
    recorder = Recorder(*answers)
    answer = client.invoke(ENDPOINT, "shop_order_status", invocation_id=INVOCATION_ID, risk=risk,
                           tenant_ref=TENANT_REF, conversation=CONVERSATION, customer=customer, input=INPUT,
                           preview_token=preview_token, seconds_left=seconds_left, transport_factory=recorder,
                           **contact)
    return answer, recorder


def preview(*answers, risk="write_confirm", customer=CUSTOMER, seconds_left=50.0, **given):
    recorder = Recorder(*answers)
    answer = client.preview(ENDPOINT, "shop_request_refund", risk=risk, tenant_ref=TENANT_REF,
                            conversation=CONVERSATION, customer=customer, input=INPUT,
                            seconds_left=seconds_left, transport_factory=recorder, **given)
    return answer, recorder


def manifest(*answers, seconds_left=50.0):
    recorder = Recorder(*answers)
    return client.fetch_manifest(ENDPOINT, "shop", seconds_left=seconds_left, transport_factory=recorder), recorder


CALLS = {
    "manifest": (manifest, MANIFEST_OK),
    "preview": (preview, READY),
    "read": (lambda *answers: invoke(*answers, risk="read"), OK),
    "write_low": (lambda *answers: invoke(*answers, risk="write_low"), OK),
    "write_confirm": (lambda *answers: invoke(*answers, risk="write_confirm"), PENDING),
}


def expected_body(**changes) -> dict:
    body = {
        "contract_version": "1.4", "invocation_id": INVOCATION_ID, "tenant_ref": TENANT_REF,
        "source": {"service": "acuven-chatbot", "instance": "demo"},
        "conversation": {"id": "c_77", "channel": "webchat", "locale": "zh"},
        "customer": {"subject": SUBJECT, "verified_via": "webchat_token", "verified_at": "2026-11-26T08:00:00Z"},
        "risk": "read", "input": INPUT,
    }
    body.update(changes)
    return {name: value for name, value in body.items() if value is not ...}


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True


@pytest.fixture(autouse=True)
def _fresh_pool():
    client.reset()
    with patch.object(settings, "chatbot_env", "demo"):
        yield
    client.reset()


@pytest.fixture
def redis(monkeypatch):
    signing.reset()
    monkeypatch.setattr(signing, "_client_factory", lambda url: FakeRedis())
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield
    signing.reset()


@pytest.fixture
def short(monkeypatch):
    """A second for each attempt, half of it to connect."""
    monkeypatch.setattr(client, "ATTEMPT_SECONDS", 1.0)
    monkeypatch.setattr(client, "CONNECT_SECONDS", 0.5)


@pytest.fixture
def one_thread(monkeypatch):
    monkeypatch.setattr(client, "POOL_THREADS", 1)
    client.reset()


def verified(method, target, headers, body) -> str:
    return signing.verify(
        method=method, target=target, api_key=headers["x-acuven-api-key"],
        key_version=headers["x-acuven-key-version"], timestamp=headers["x-acuven-timestamp"],
        request_id=headers["x-acuven-request-id"], signature=headers["x-acuven-signature"],
        body=body, now=time.time(), secrets={KEY_VERSION: SECRET})


def verified_request(request: httpx.Request) -> str:
    return verified(request.method, request.url.raw_path.decode("ascii"),
                    {name.lower(): value for name, value in request.headers.items()}, request.content)


# -- a small server on this machine ------------------------------------------------


def read_request(conn) -> bytes:
    data = b""
    while b"\r\n\r\n" not in data:
        piece = conn.recv(4096)
        if not piece:
            return data
        data += piece
    head, _, body = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value)
    while len(body) < length:
        piece = conn.recv(4096)
        if not piece:
            break
        body += piece
    return head + b"\r\n\r\n" + body


def parse(raw: bytes):
    head, _, body = raw.partition(b"\r\n\r\n")
    request_line, *lines = head.decode("ascii").split("\r\n")
    method, target, _ = request_line.split(" ")
    headers = {}
    for line in lines:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return method, target, headers, body


class Server:
    """Answers each connection as `behave` says, on a thread of its own; keeps what it was sent."""

    def __init__(self, behave):
        self.behave = behave
        self.received: list[bytes] = []
        self.stopped = threading.Event()
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.stopped.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        with conn:
            conn.settimeout(10)
            try:
                self.received.append(read_request(conn))
                self.behave(conn, self.stopped)
            except OSError:
                pass

    def close(self):
        self.stopped.set()
        self.sock.close()


def answer_with(body: bytes):
    def behave(conn, stopped):
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                     b"Connection: close\r\n\r\n%s" % (len(body), body))
    return behave


def drip(conn, data, stopped):
    for byte in data:
        if stopped.is_set():
            return
        conn.sendall(bytes([byte]))
        time.sleep(0.05)


def slow_head(conn, stopped):
    drip(conn, b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 400, stopped)


def slow_body(conn, stopped):
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 400\r\n\r\n")
    drip(conn, b"{" + b" " * 399, stopped)


def silent(conn, stopped):
    stopped.wait(10)


def endless(conn, stopped):
    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    while not stopped.is_set():
        conn.sendall(b" " * 4096)


@pytest.fixture
def serve():
    servers = []

    def start(behave):
        servers.append(Server(behave))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


def pool_is_free():
    client._pool().submit(lambda: None).result(timeout=4)


# -- what goes out -----------------------------------------------------------------


def test_a_call_sends_the_contracts_body_signed(redis):
    answer, recorder = invoke(OK)

    assert answer.outcome == client.ANSWERED
    [request] = recorder.requests
    assert request.method == "POST"
    assert str(request.url) == "https://shop.example.test/acuven-support/v1/invoke/shop_order_status"
    assert request.content == json.dumps(expected_body(), ensure_ascii=False, separators=(",", ":")).encode()
    assert "蓝色".encode("utf-8") in request.content
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["Accept-Encoding"] == "identity"
    assert request.headers["X-Acuven-Api-Key"] == "ig_shop1"
    assert request.headers["X-Acuven-Key-Version"] == "3"
    assert verified_request(request) == signing.ACCEPTED


def test_a_write_carries_its_effective_level_and_the_preview_token(redis):
    _, recorder = invoke(PENDING, risk="write_confirm", preview_token="tok-1")
    _, without = invoke(OK, risk="write_low")

    assert json.loads(recorder.requests[0].content) == expected_body(risk="write_confirm", preview_token="tok-1")
    assert json.loads(without.requests[0].content) == expected_body(risk="write_low")
    assert verified_request(recorder.requests[0]) == signing.ACCEPTED


def test_a_preview_has_no_invocation_id_and_no_preview_token(redis):
    answer, recorder = preview(READY, risk="write_low")

    assert answer.outcome == client.ANSWERED
    [request] = recorder.requests
    assert request.url.path == "/acuven-support/v1/preview/shop_request_refund"
    assert json.loads(request.content) == expected_body(invocation_id=..., risk="write_low")
    assert verified_request(request) == signing.ACCEPTED


def test_an_anonymous_customer_is_null():
    _, recorder = invoke(OK, customer=None)
    _, previewed = preview(READY, customer=None)

    assert json.loads(recorder.requests[0].content)["customer"] is None
    assert json.loads(previewed.requests[0].content)["customer"] is None


def test_the_manifest_is_a_signed_get_without_a_body(redis):
    answer, recorder = manifest(MANIFEST_OK)

    assert answer.outcome == client.ANSWERED
    assert [capability.name for capability in answer.manifest.capabilities] == ["shop_order_status"]
    [request] = recorder.requests
    assert (request.method, request.url.path, request.content) == ("GET", "/acuven-support/v1/manifest", b"")
    assert "Content-Type" not in request.headers
    assert verified_request(request) == signing.ACCEPTED


def test_the_bytes_on_the_wire_are_the_bytes_signed(redis, serve):
    server = serve(answer_with(b'{"status":"ok","data":{}}'))
    answer = client.invoke(replace(ENDPOINT, base_url=server.url), "shop_order_status", invocation_id=INVOCATION_ID,
                           risk="read", tenant_ref=TENANT_REF, conversation=CONVERSATION, customer=CUSTOMER,
                           input=INPUT, seconds_left=10)

    assert answer.outcome == client.ANSWERED
    [raw] = server.received
    method, target, headers, body = parse(raw)
    assert (method, target) == ("POST", "/acuven-support/v1/invoke/shop_order_status")
    assert json.loads(body) == expected_body()
    assert headers["accept-encoding"] == "identity"
    assert verified(method, target, headers, body) == signing.ACCEPTED


# -- the outcomes (15.4's table) ---------------------------------------------------


FAILURES = [
    ("cannot connect", httpx.ConnectError("refused"), client.NOT_SENT),
    ("connect timeout", httpx.ConnectTimeout("slow"), client.NOT_SENT),
    ("read timeout", httpx.ReadTimeout("slow"), client.UNSURE),
    ("cut off", httpx.RemoteProtocolError("server disconnected"), client.UNSURE),
    ("reset", httpx.ReadError("connection reset"), client.UNSURE),
    ("500", reply(500), client.UNSURE),
    ("503", reply(503), client.UNSURE),
    ("302", reply(302, headers={"Location": "https://shop.example.test/elsewhere"}), client.UNSURE),
    ("400", reply(400), client.UNSURE),
    ("403", reply(403), client.UNSURE),
    ("429", reply(429), client.UNSURE),
    ("201", reply(201, body={"status": "ok"}), client.UNSURE),
    ("401", reply(401), client.SIGNATURE_REFUSED),
    ("404", reply(404), client.NO_CAPABILITY),
    ("too large", TOO_LARGE, client.UNSURE),
    ("too large, no length", streamed_too_large, client.UNSURE),
    ("compressed", reply(raw=gzip.compress(b'{"status":"ok"}'), headers={"Content-Encoding": "gzip"}),
     client.UNSURE),
    ("not json", reply(raw=b"<html>busy</html>"), client.UNSURE),
    ("not utf-8", reply(raw=b'{"status":"ok","display":"\xff"}'), client.UNSURE),
    ("an array", reply(raw=b"[]"), client.UNSURE),
    ("nan", reply(raw=b'{"status":"ok","data":NaN}'), client.UNSURE),
]


@pytest.mark.parametrize("call", list(CALLS))
@pytest.mark.parametrize("what, failure, outcome", FAILURES, ids=[case[0] for case in FAILURES])
def test_each_case_of_the_table_comes_to_its_outcome(call, what, failure, outcome):
    send, _ = CALLS[call]
    answer, _ = send(failure)
    assert answer.outcome == outcome


@pytest.mark.parametrize("call", list(CALLS))
def test_a_200_that_keeps_to_the_contract_is_answered(call):
    send, success = CALLS[call]
    answer, recorder = send(success)
    assert answer.outcome == client.ANSWERED
    assert len(recorder.requests) == 1


def test_a_redirect_is_not_followed():
    answer, recorder = invoke(reply(307, headers={"Location": "https://shop.example.test/x"}), OK)
    assert answer.outcome == client.UNSURE
    assert len(recorder.requests) == 1


def streamed(answer):
    """The same answer, its body given in pieces rather than read already."""
    def make(request):
        whole = answer(request)
        return httpx.Response(whole.status_code, headers=whole.headers,
                              content=iter([whole.content[:7], whole.content[7:]]))
    return make


@pytest.mark.parametrize("call", list(CALLS))
def test_an_answer_read_already_is_taken_as_one_given_in_pieces(call):
    send, success = CALLS[call]
    whole, _ = send(success)
    pieces, _ = send(streamed(success))

    assert whole.outcome == pieces.outcome == client.ANSWERED
    assert replace(whole, manifest=None) == replace(pieces, manifest=None)
    assert (whole.manifest is None) == (pieces.manifest is None)


def test_an_answer_read_already_and_too_large_is_unsure_without_a_length():
    def without_length(request):
        response = httpx.Response(200, content=b" " * (300 * 1024))
        del response.headers["Content-Length"]
        return response

    answer, _ = manifest(without_length)
    assert answer.outcome == client.UNSURE
    assert answer.manifest_error.code == "too_large"
    assert invoke(without_length)[0].outcome == client.UNSURE


@pytest.mark.parametrize("raw", [b"<html>busy</html>", b'{"status":"ok","display":"\xff"}', b"[]",
                                 b'{"status":"ok","data":NaN}'], ids=["not json", "not utf-8", "an array", "nan"])
def test_a_body_out_of_the_contract_is_refused_on_reading_it(raw):
    # Unsure because the body was read and refused, not because it could not be read.
    assert client._json_object(raw) is None
    for answer in (reply(raw=raw), streamed(reply(raw=raw))):
        refused, _ = manifest(answer)
        assert refused.outcome == client.UNSURE
        assert refused.manifest_error is not None


# -- trying again ------------------------------------------------------------------


@pytest.mark.parametrize("failure", [reply(500), reply(503), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow")],
                         ids=["500", "503", "read timeout", "connect timeout"])
def test_a_read_is_tried_once_more_with_a_new_request_id_and_the_same_invocation(redis, failure):
    answer, recorder = invoke(failure, OK)

    assert answer.outcome == client.ANSWERED
    first, second = recorder.requests
    assert recorder.made == 2
    assert first.headers["X-Acuven-Request-Id"] != second.headers["X-Acuven-Request-Id"]
    assert first.content == second.content
    assert json.loads(second.content)["invocation_id"] == INVOCATION_ID
    assert verified_request(first) == verified_request(second) == signing.ACCEPTED


def test_a_read_is_tried_only_once_more():
    answer, recorder = invoke(reply(500))
    assert answer.outcome == client.UNSURE
    assert len(recorder.requests) == 2


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), reply(400), reply(401), reply(404), reply(302),
                                     httpx.RemoteProtocolError("cut"), TOO_LARGE, reply(raw=b"nope")],
                         ids=["cannot connect", "400", "401", "404", "302", "cut off", "too large", "not json"])
def test_a_read_is_not_tried_again_for_anything_else(failure):
    _, recorder = invoke(failure, OK)
    assert len(recorder.requests) == 1


@pytest.mark.parametrize("call", ["manifest", "preview", "write_low", "write_confirm"])
@pytest.mark.parametrize("failure", [reply(500), httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow"),
                                     httpx.RemoteProtocolError("cut")],
                         ids=["500", "read timeout", "connect timeout", "cut off"])
def test_nothing_but_a_read_is_ever_tried_again(call, failure):
    send, success = CALLS[call]
    answer, recorder = send(failure, success)
    assert answer.outcome != client.ANSWERED
    assert len(recorder.requests) == 1


def test_a_read_is_not_tried_again_with_less_than_3_seconds_left():
    answer, recorder = invoke(reply(500), OK, seconds_left=2.9)
    assert answer.outcome == client.UNSURE
    assert len(recorder.requests) == 1

    answer, recorder = invoke(reply(500), OK, seconds_left=3.5)
    assert answer.outcome == client.ANSWERED
    assert len(recorder.requests) == 2


def test_a_read_that_used_up_its_own_time_is_still_tried_again(short):
    release = threading.Event()

    def hang(request):
        release.wait(10)
        return httpx.Response(500)

    try:
        started = time.monotonic()
        answer, recorder = invoke(hang, OK, seconds_left=4.6)
        took = time.monotonic() - started
        short_of_time, again = invoke(hang, OK, seconds_left=3.8)
    finally:
        release.set()

    assert answer.outcome == client.ANSWERED
    assert len(recorder.requests) == 2
    assert 1.0 <= took < 2.0
    assert short_of_time.outcome == client.UNSURE
    assert len(again.requests) == 1


def test_an_unsure_first_attempt_stays_unsure_when_the_second_is_not_sent():
    answer, recorder = invoke(reply(500), httpx.ConnectError("refused"))
    assert answer.outcome == client.UNSURE
    assert len(recorder.requests) == 2


@pytest.mark.parametrize("seconds_left", [0.99, 0, -5])
def test_less_than_a_second_left_sends_nothing(seconds_left):
    for call in CALLS:
        success = CALLS[call][1]
        if call == "manifest":
            answer, recorder = manifest(success, seconds_left=seconds_left)
        elif call == "preview":
            answer, recorder = preview(success, seconds_left=seconds_left)
        else:
            answer, recorder = invoke(success, risk=call, seconds_left=seconds_left)
        assert answer.outcome == client.NOT_SENT
        assert recorder.made == 0


# -- the time, against a real server -----------------------------------------------


@pytest.mark.parametrize("behave", [slow_head, slow_body, silent, endless])
def test_a_slow_or_endless_answer_is_unsure_within_half_a_second_of_the_attempt(short, one_thread, serve, behave):
    server = serve(behave)
    started = time.monotonic()
    answer = client.fetch_manifest(replace(ENDPOINT, base_url=server.url), "shop", seconds_left=5)
    took = time.monotonic() - started

    assert answer.outcome == client.UNSURE
    assert took <= client.ATTEMPT_SECONDS + 0.5
    assert len(server.received) == 1
    # The thread ends on its own, and the one thread is free for the next.
    pool_is_free()


def test_endless_is_cut_off_at_the_size(short, one_thread, serve):
    server = serve(endless)
    answer = client.fetch_manifest(replace(ENDPOINT, base_url=server.url), "shop", seconds_left=5)
    assert answer.outcome == client.UNSURE
    assert answer.manifest_error.code == "too_large"


def test_a_full_pool_at_the_deadline_is_not_sent_and_never_sent_after(short, one_thread):
    blocker = threading.Event()
    client._pool().submit(blocker.wait, 10)
    try:
        started = time.monotonic()
        answer, recorder = invoke(OK, risk="write_confirm", seconds_left=5)
        took = time.monotonic() - started
    finally:
        blocker.set()
    pool_is_free()
    time.sleep(0.1)

    assert answer.outcome == client.NOT_SENT
    assert took <= client.ATTEMPT_SECONDS + 0.5
    assert recorder.made == 0
    assert recorder.requests == []


def test_an_attempt_started_but_not_connected_at_the_deadline_is_unsure(short, one_thread):
    release = threading.Event()
    connected_late = []

    class LookingUp(httpx.BaseTransport):
        def handle_request(self, request):
            release.wait(10)
            connected_late.append(request)
            raise httpx.ConnectError("connected late")

    try:
        started = time.monotonic()
        answer = client.invoke(ENDPOINT, "shop_request_refund", invocation_id=INVOCATION_ID, risk="write_confirm",
                               tenant_ref=TENANT_REF, conversation=CONVERSATION, customer=CUSTOMER, input=INPUT,
                               seconds_left=5, transport_factory=LookingUp)
        took = time.monotonic() - started
    finally:
        release.set()

    assert answer.outcome == client.UNSURE
    assert took <= client.ATTEMPT_SECONDS + 0.5
    # It went on after it was given up, as a lookup does; so it could not be called not sent.
    pool_is_free()
    assert len(connected_late) == 1


# -- proxies -----------------------------------------------------------------------


def test_a_proxy_in_the_environment_is_not_used(serve, monkeypatch):
    proxy = serve(answer_with(b"{}"))
    server = serve(answer_with(json.dumps(MANIFEST).encode()))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, proxy.url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    # A client that reads the environment would go through it.
    with httpx.Client(timeout=3) as plain:
        plain.get(f"{server.url}/sanity")
    assert len(proxy.received) == 1

    answer = client.fetch_manifest(replace(ENDPOINT, base_url=server.url), "shop", seconds_left=10)

    assert answer.outcome == client.ANSWERED
    assert len(proxy.received) == 1
    assert parse(server.received[-1])[1] == "/acuven-support/v1/manifest"


# -- answers that keep to the contract, or do not ----------------------------------


def invoke_answer(body, risk="read"):
    return invoke(reply(body=body), risk=risk)[0]


def test_a_write_needing_staff_answered_ok_is_unsure():
    assert invoke_answer({"status": "ok", "data": {}}, risk="write_confirm").outcome == client.UNSURE


@pytest.mark.parametrize("risk", ["read", "write_low"])
def test_pending_confirmation_for_a_level_without_staff_is_unsure(risk):
    body = {"status": "pending_confirmation", "pending_id": "RF-1", "summary": "Refund"}
    assert invoke_answer(body, risk=risk).outcome == client.UNSURE


@pytest.mark.parametrize("pending_id", [..., None, "", "p" * 129, 5])
def test_pending_confirmation_without_a_right_pending_id_is_unsure(pending_id):
    body = {"status": "pending_confirmation", "summary": "Refund"}
    if pending_id is not ...:
        body["pending_id"] = pending_id
    assert invoke_answer(body, risk="write_confirm").outcome == client.UNSURE


@pytest.mark.parametrize("summary, kept", [(..., None), (7, None), ("s" * 600, "s" * 500), ("Refund", "Refund")])
def test_pending_confirmation_is_answered_whatever_its_summary(summary, kept):
    body = {"status": "pending_confirmation", "pending_id": "p" * 128}
    if summary is not ...:
        body["summary"] = summary
    answer = invoke_answer(body, risk="write_confirm")
    assert (answer.outcome, answer.status, answer.pending_id, answer.summary) == (
        client.ANSWERED, "pending_confirmation", "p" * 128, kept)


@pytest.mark.parametrize("risk", ["read", "write_low", "write_confirm"])
@pytest.mark.parametrize("status", [..., None, "verified", "done", "ready", 1])
def test_a_status_not_allowed_is_unsure(risk, status):
    body = {"data": {}, "pending_id": "RF-1"}
    if status is not ...:
        body["status"] = status
    assert invoke_answer(body, risk=risk).outcome == client.UNSURE


def test_ok_without_data_is_answered():
    answer = invoke_answer({"status": "ok"})
    assert (answer.outcome, answer.status, answer.data) == (client.ANSWERED, "ok", None)


@pytest.mark.parametrize("display, kept", [("d" * 1200, "d" * 1000), (["x"], None), ("Shipped", "Shipped")])
def test_display_is_cut_or_dropped(display, kept):
    assert invoke_answer({"status": "ok", "display": display}).display == kept


def test_data_of_16_kb_is_counted_compact_and_unescaped():
    # 8 + 3 * 5458 bytes in UTF-8; escaped it would be twice that.
    chinese = invoke_answer({"status": "ok", "data": {"t": "蓝" * 5458}})
    exact = invoke_answer({"status": "ok", "data": {"t": "x" * 16376}})
    spaced = invoke(reply(raw=b'{"status": "ok", "data": {"t":   "' + b"x" * 16376 + b'"  }}'))[0]

    assert chinese.outcome == exact.outcome == spaced.outcome == client.ANSWERED
    assert chinese.data == {"t": "蓝" * 5458}


def test_data_over_16_kb_is_unsure_for_a_read_and_dropped_for_a_write():
    body = {"status": "ok", "data": {"t": "x" * 16377}, "display": "Done"}
    read, written = invoke_answer(body, risk="read"), invoke_answer(body, risk="write_low")

    assert read.outcome == client.UNSURE
    assert (written.outcome, written.data, written.display) == (client.ANSWERED, None, "Done")


@pytest.mark.parametrize("code", ["NOT_FOUND", "CONFLICT", "SOMETHING_NEW_LATER", "A" * 32])
def test_an_error_code_in_the_right_form_is_taken_known_or_not(code):
    answer = invoke_answer({"status": "error", "error": {"code": code, "message": "No.", "retryable": True}})
    assert (answer.outcome, answer.status, answer.error_code, answer.message, answer.retryable) == (
        client.ANSWERED, "error", code, "No.", True)


@pytest.mark.parametrize("error", [None, "NOT_FOUND", {}, {"code": ""}, {"code": "not_found"}, {"code": "A" * 33},
                                   {"code": "NOT-FOUND"}, {"code": 404}])
def test_an_error_without_a_code_in_the_right_form_is_unsure(error):
    assert invoke_answer({"status": "error", "error": error}).outcome == client.UNSURE
    assert preview(reply(body={"status": "error", "error": error}))[0].outcome == client.UNSURE


@pytest.mark.parametrize("retryable", [..., "yes", 1, None])
def test_retryable_missing_or_not_a_boolean_is_false(retryable):
    error = {"code": "UNAVAILABLE"}
    if retryable is not ...:
        error["retryable"] = retryable
    answer = invoke_answer({"status": "error", "error": error}, risk="write_low")
    assert (answer.outcome, answer.retryable) == (client.ANSWERED, False)


@pytest.mark.parametrize("message, kept", [("m" * 600, "m" * 500), (5, None)])
def test_an_error_message_is_cut_or_dropped(message, kept):
    answer = invoke_answer({"status": "error", "error": {"code": "NOT_ALLOWED", "message": message}})
    assert (answer.outcome, answer.message) == (client.ANSWERED, kept)


@pytest.mark.parametrize("body", [
    {"status": "ready"},
    {"status": "ready", "summary": ""},
    {"status": "ready", "summary": "s" * 501},
    {"status": "ready", "summary": ["Refund"]},
    {"status": "ready", "summary": "Refund", "preview_token": "t" * 513},
    {"status": "ready", "summary": "Refund", "preview_token": 5},
    {"status": "ok", "summary": "Refund"},
    {"status": "pending_confirmation", "pending_id": "RF-1", "summary": "Refund"},
], ids=["no summary", "empty summary", "summary too long", "summary not text", "token too long",
        "token not text", "ok", "pending"])
def test_a_preview_that_does_not_keep_to_the_contract_is_unsure(body):
    assert preview(reply(body=body))[0].outcome == client.UNSURE


@pytest.mark.parametrize("token", [..., "t" * 512])
def test_a_preview_is_answered_with_its_whole_summary_and_token(token):
    body = {"status": "ready", "summary": "s" * 500}
    if token is not ...:
        body["preview_token"] = token
    answer = preview(reply(body=body))[0]
    assert (answer.outcome, answer.status, answer.summary) == (client.ANSWERED, "ready", "s" * 500)
    assert answer.preview_token == (None if token is ... else token)


@pytest.mark.parametrize("answer, code", [
    (reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}), "kind"),
    (reply(raw=b"not json"), "not_json"),
    (TOO_LARGE, "too_large"),
    (streamed_too_large, "too_large"),
])
def test_a_manifest_refused_is_unsure_with_why(answer, code):
    result, _ = manifest(answer)
    assert result.outcome == client.UNSURE
    assert result.manifest_error.code == code
    assert result.manifest is None


@pytest.mark.parametrize("status, outcome", [(401, client.SIGNATURE_REFUSED), (404, client.NO_CAPABILITY),
                                             (500, client.UNSURE)])
def test_a_manifest_status_is_not_a_manifest_error(status, outcome):
    result, _ = manifest(reply(status))
    assert (result.outcome, result.manifest_error) == (outcome, None)


# Spaced and ordered as no encoder would, with a whole number no float holds, Chinese and escapes.
MANIFEST_AS_WRITTEN = (
    '{ "system": {"name": "Shop Demo", "kind": "shop"},\n  "contract_version": "1.1",\n'
    '  "x_build": 123456789012345678901234567890123456789,\n  "capabilities": [ {\n'
    '    "name": "shop_order_status", "title": {"zh": "订单状态"},\n'
    '    "description": "查订单 \\"quoted\\" \\\\ \\/ \\u84dd\\n next line", "risk": "read",\n'
    '    "requires_customer": true,\n'
    '    "input_schema": {"type": "object", "properties": {}, "additionalProperties": false} } ] }\n'
).encode("utf-8")


@pytest.mark.parametrize("answer", [reply(raw=MANIFEST_AS_WRITTEN), streamed(reply(raw=MANIFEST_AS_WRITTEN))],
                         ids=["whole", "in pieces"])
def test_a_manifest_answered_carries_its_text_as_written(answer):
    result, _ = manifest(answer)

    assert result.outcome == client.ANSWERED
    assert result.manifest_text.encode("utf-8") == MANIFEST_AS_WRITTEN
    assert result.manifest.capabilities[0].title.zh == "订单状态"
    assert "订单状态" not in repr(result) and "x_build" not in repr(result)


@pytest.mark.parametrize("answer", [reply(401), reply(404), reply(500), httpx.ConnectError("refused"),
                                    reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}), TOO_LARGE],
                         ids=["401", "404", "500", "not sent", "refused", "too large"])
def test_a_manifest_not_answered_carries_no_text(answer):
    result, _ = manifest(answer)

    assert result.outcome != client.ANSWERED
    assert result.manifest_text is None


def test_nothing_but_a_manifest_carries_a_text():
    assert invoke(OK)[0].manifest_text is None
    assert preview(READY)[0].manifest_text is None


# -- nothing in clear --------------------------------------------------------------


HIDDEN = (SECRET, "shop.example.test", SUBJECT, "AS-hidden-0007", "蓝色", "data-hidden", "display-hidden",
          "summary-hidden", "token-hidden", "RF-hidden", "message-hidden", "body-hidden")


def test_no_log_or_repr_shows_the_key_the_address_the_customer_the_input_or_the_answer(caplog):
    caplog.set_level(logging.DEBUG)
    answers = [
        invoke(reply(body={"status": "ok", "data": {"x": "data-hidden"}, "display": "display-hidden"}))[0],
        invoke(reply(body={"status": "pending_confirmation", "pending_id": "RF-hidden",
                           "summary": "summary-hidden"}), risk="write_confirm")[0],
        invoke(reply(body={"status": "error", "error": {"code": "NOT_ALLOWED", "message": "message-hidden"}}))[0],
        invoke(reply(500, raw=b"body-hidden"))[0],
        preview(reply(body={"status": "ready", "summary": "summary-hidden", "preview_token": "token-hidden"}))[0],
        manifest(MANIFEST_OK)[0],
    ]
    assert answers[0].data == {"x": "data-hidden"}

    shown = [caplog.text, repr(ENDPOINT), repr(CUSTOMER)] + [repr(answer) for answer in answers]
    for text in shown:
        for hidden in HIDDEN:
            assert hidden not in text
    assert not [record for record in caplog.records if record.name.startswith(("httpx", "httpcore"))]

    ours = [record.getMessage() for record in caplog.records if record.name == client.__name__]
    assert len(ours) == 6
    assert all("ig_shop1" in line for line in ours)
    assert "shop_order_status" in ours[0] and INVOCATION_ID in ours[0] and "answered" in ours[0]
    assert "manifest" in ours[-1]


def test_httpx_still_logs_on_any_other_thread(caplog):
    caplog.set_level(logging.INFO)
    invoke(OK)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200))) as other:
        other.get("https://other.example.test/ping")

    lines = [record.getMessage() for record in caplog.records if record.name == "httpx"]
    assert len(lines) == 1
    assert "other.example.test" in lines[0]


def test_the_real_transports_logs_name_no_address(caplog, serve):
    caplog.set_level(logging.DEBUG)
    server = serve(answer_with(json.dumps(MANIFEST).encode()))
    answer = client.fetch_manifest(replace(ENDPOINT, base_url=server.url), "shop", seconds_left=10)

    assert answer.outcome == client.ANSWERED
    assert "127.0.0.1" not in caplog.text
    assert not [record for record in caplog.records if record.name.startswith(("httpx", "httpcore"))]


@pytest.mark.parametrize("change", [
    dict(customer=replace(CUSTOMER, subject="member hidden")),
    dict(customer=replace(CUSTOMER, subject="m" * 129 + "hidden")),
    dict(endpoint=replace(ENDPOINT, base_url="https://shop.example.test:hidden")),
    dict(endpoint=replace(ENDPOINT, public_id="ig hidden")),
    dict(capability="Shop_hidden"),
    dict(invocation_id="hidden-" * 6),
    dict(risk="hidden"),
    dict(preview_token="hidden" * 100),
    dict(input=["hidden"]),
    dict(input={"x": float("nan")}),
    dict(seconds_left=float("nan")),
], ids=["subject with a space", "subject too long", "address", "public id", "capability", "invocation id", "risk",
        "preview token", "input not an object", "input not json", "seconds"])
def test_our_own_mistake_raises_without_the_value_and_sends_nothing(change):
    recorder = Recorder(OK)
    args = dict(endpoint=ENDPOINT, capability="shop_order_status", invocation_id=INVOCATION_ID, risk="read",
                tenant_ref=TENANT_REF, conversation=CONVERSATION, customer=CUSTOMER, input=INPUT,
                preview_token=None, seconds_left=10)
    args.update(change)
    endpoint, capability = args.pop("endpoint"), args.pop("capability")

    with pytest.raises(ValueError) as raised:
        client.invoke(endpoint, capability, transport_factory=recorder, **args)

    assert "hidden" not in str(raised.value)
    assert SECRET not in str(raised.value)
    assert recorder.made == 0


def test_a_preview_is_only_for_a_write():
    with pytest.raises(ValueError):
        preview(READY, risk="read")


# -- contact details (DESIGN_CONTACT_FORM.md 6 and 12.4, SUPPORT_CONTRACT_V1.md 12.9) ---


ADDRESS = contacts.Address(line1="12, Jalan Hidden 5", line2=None, postcode="68000", city="Ampang-hidden",
                           state="MY-10")
CONTACT = contacts.Contact(name="陈美玲", phone="+60123456789", email=None, address=None)
WITH_ADDRESS = contacts.Contact(name="陈美玲", phone=None, email="hidden@example.test", address=ADDRESS)
CONTACT_HIDDEN = ("陈美玲", "60123456789", "hidden@example.test", "Jalan Hidden", "Ampang-hidden", "68000")

# The bodies as they went out before contact details, word for word, at version 1.3.
BEFORE = (
    '{"contract_version":"1.3",%s"tenant_ref":"acuven-shop-demo",'
    '"source":{"service":"acuven-chatbot","instance":"demo"},'
    '"conversation":{"id":"c_77","channel":"webchat","locale":"zh"},'
    '"customer":{"subject":"member:secret-1024","verified_via":"webchat_token","verified_at":"2026-11-26T08:00:00Z"},'
    '"risk":"%s","input":{"order_no":"AS-hidden-0007","note":"蓝色"}%s}'
)


def before(risk, *, invocation=True, token=None) -> bytes:
    text = BEFORE % (f'"invocation_id":"{INVOCATION_ID}",' if invocation else "", risk,
                     f',"preview_token":"{token}"' if token else "")
    return text.replace('"contract_version":"1.3"', '"contract_version":"1.4"').encode("utf-8")


@pytest.mark.parametrize("given", [{}, {"contact_given": False, "address_given": False}], ids=["left out", "false"])
def test_a_preview_without_contact_details_is_the_bytes_of_before_but_the_version(given):
    _, recorder = preview(READY, risk="write_low", **given)
    assert recorder.requests[0].content == before("write_low", invocation=False)


@pytest.mark.parametrize("given", [{}, {"contact": None}], ids=["left out", "none"])
@pytest.mark.parametrize("risk, token", [("read", None), ("write_low", None), ("write_confirm", "tok-1")])
def test_a_call_without_contact_details_is_the_bytes_of_before_but_the_version(given, risk, token):
    _, recorder = invoke(OK, risk=risk, preview_token=token, **given)
    assert recorder.requests[0].content == before(risk, token=token)


@pytest.mark.parametrize("given", [{"contact_given": True}, {"contact_given": True, "address_given": True}],
                         ids=["contact", "contact and address"])
def test_a_preview_says_only_what_was_filled_in(redis, given):
    answer, recorder = preview(READY, risk="write_low", **given)

    assert answer.outcome == client.ANSWERED
    [request] = recorder.requests
    # Only `true` is ever written: what was not filled in has no field.
    assert json.loads(request.content) == expected_body(invocation_id=..., risk="write_low", **given)
    assert verified_request(request) == signing.ACCEPTED


def test_a_preview_takes_no_contact_details_at_all():
    recorder = Recorder(READY)
    with pytest.raises(TypeError):
        client.preview(ENDPOINT, "shop_request_refund", risk="write_low", tenant_ref=TENANT_REF,
                       conversation=CONVERSATION, customer=None, input=INPUT, contact=WITH_ADDRESS,
                       seconds_left=10, transport_factory=recorder)
    assert recorder.made == 0

    _, sent = preview(READY, contact_given=True, address_given=True)
    content = sent.requests[0].content.decode("utf-8")
    assert '"contact":' not in content and '"address":' not in content
    for hidden in CONTACT_HIDDEN:
        assert hidden not in content


@pytest.mark.parametrize("risk", ["write_low", "write_confirm"])
def test_a_call_carries_the_contact_details_and_no_address_without_one(redis, risk):
    answer, recorder = invoke(OK if risk == "write_low" else PENDING, risk=risk, contact=CONTACT)

    assert answer.outcome == client.ANSWERED
    [request] = recorder.requests
    assert json.loads(request.content) == expected_body(
        risk=risk, contact={"name": "陈美玲", "phone": "+60123456789", "email": None})
    assert b'"email":null' in request.content
    # Not escaped, as the rest of the body.
    assert "陈美玲".encode("utf-8") in request.content and b"\\u" not in request.content
    assert verified_request(request) == signing.ACCEPTED


def test_a_call_carries_the_address_in_six_cells_the_country_fixed(redis):
    _, recorder = invoke(OK, risk="write_low", preview_token="tok-1", contact=WITH_ADDRESS)

    [request] = recorder.requests
    assert json.loads(request.content) == expected_body(
        risk="write_low", preview_token="tok-1",
        contact={"name": "陈美玲", "phone": None, "email": "hidden@example.test"},
        address={"line1": "12, Jalan Hidden 5", "line2": None, "postcode": "68000", "city": "Ampang-hidden",
                 "state": "MY-10", "country": "MY"})
    assert verified_request(request) == signing.ACCEPTED


def test_the_signature_covers_the_contact_details(redis):
    _, recorder = invoke(OK, risk="write_low", contact=WITH_ADDRESS)
    [request] = recorder.requests
    headers = {name.lower(): value for name, value in request.headers.items()}
    target = request.url.raw_path.decode("ascii")

    for before_, after in [(b"hidden@example.test", b"other1@example.test"), (b'"MY-10"', b'"MY-11"'),
                           ("陈美玲".encode("utf-8"), "陈美琳".encode("utf-8"))]:
        changed = request.content.replace(before_, after)
        assert changed != request.content
        assert verified("POST", target, headers, changed) == signing.REJECTED
    assert verified("POST", target, headers, request.content) == signing.ACCEPTED


def test_the_details_read_back_from_where_they_are_kept_go_out_as_the_same_bytes():
    # A call asked again carries the same details (12.9), read back from action_contact.
    _, first = invoke(OK, risk="write_low", contact=WITH_ADDRESS)
    _, again = invoke(OK, risk="write_low", contact=contacts.loads(contacts.dumps(WITH_ADDRESS)))
    assert first.requests[0].content == again.requests[0].content


@pytest.mark.parametrize("call", [
    lambda recorder: client.preview(ENDPOINT, "shop_request_refund", risk="write_low", tenant_ref=TENANT_REF,
                                    conversation=CONVERSATION, customer=None, input=INPUT, address_given=True,
                                    seconds_left=10, transport_factory=recorder),
    lambda recorder: client.preview(ENDPOINT, "shop_request_refund", risk="write_low", tenant_ref=TENANT_REF,
                                    conversation=CONVERSATION, customer=None, input=INPUT, contact_given=1,
                                    seconds_left=10, transport_factory=recorder),
    lambda recorder: client.preview(ENDPOINT, "shop_request_refund", risk="write_low", tenant_ref=TENANT_REF,
                                    conversation=CONVERSATION, customer=None, input=INPUT, contact_given=True,
                                    address_given="hidden", seconds_left=10, transport_factory=recorder),
], ids=["address without contact", "contact not a boolean", "address not a boolean"])
def test_a_preview_told_wrongly_what_was_filled_in_raises_and_sends_nothing(call):
    recorder = Recorder(READY)
    with pytest.raises(ValueError) as raised:
        call(recorder)
    assert "hidden" not in str(raised.value)
    assert recorder.made == 0


@pytest.mark.parametrize("risk, contact", [
    ("read", CONTACT),
    ("read", WITH_ADDRESS),
    ("write_low", {"name": "陈美玲", "phone": "+60123456789", "email": None}),
    ("write_low", contacts.dumps(CONTACT)),
    ("write_low", ADDRESS),
    ("write_low", replace(CONTACT, name="")),
    ("write_low", replace(CONTACT, phone=None)),
    ("write_low", replace(CONTACT, phone=60123456789)),
    ("write_low", replace(CONTACT, address={"line1": "12, Jalan Hidden 5"})),
    ("write_low", replace(WITH_ADDRESS, address=replace(ADDRESS, country="SG"))),
    ("write_low", replace(WITH_ADDRESS, address=replace(ADDRESS, state="Selangor-hidden"))),
    ("write_low", replace(WITH_ADDRESS, address=replace(ADDRESS, line1=None))),
], ids=["a read", "a read with an address", "a dict", "the kept text", "an address", "no name", "neither phone "
        "nor email", "phone not text", "address a dict", "another country", "state not a code", "no first line"])
def test_contact_details_a_call_does_not_take_raise_and_send_nothing(risk, contact):
    recorder = Recorder(OK)
    with pytest.raises(ValueError) as raised:
        client.invoke(ENDPOINT, "shop_order_status", invocation_id=INVOCATION_ID, risk=risk, tenant_ref=TENANT_REF,
                      conversation=CONVERSATION, customer=None, input=INPUT, contact=contact, seconds_left=10,
                      transport_factory=recorder)
    message = str(raised.value) + repr(raised.value)
    for hidden in (*CONTACT_HIDDEN, "hidden"):
        assert hidden not in message
    assert recorder.made == 0


def echoing(kind):
    """An exception of `kind` whose message is the body sent, as a careless transport might raise."""
    def make(request):
        raise kind(request.content.decode("utf-8"), request=request)
    return make


def test_no_log_exception_or_repr_shows_the_contact_details_whatever_the_answer(caplog):
    caplog.set_level(logging.DEBUG)
    echoed = "陈美玲 hidden@example.test 12, Jalan Hidden 5 Ampang-hidden 68000"
    answers = [
        reply(body={"status": "ok", "data": {"ref": "E-1", "echo": echoed}, "display": echoed}),
        reply(body={"status": "error", "error": {"code": "INVALID_INPUT", "message": echoed}}),
        reply(body={"status": "done", "display": echoed}),
        reply(500, raw=echoed.encode("utf-8")),
        reply(raw=echoed.encode("utf-8")),
        echoing(httpx.ReadTimeout),
        echoing(httpx.ConnectTimeout),
        echoing(httpx.ConnectError),
        echoing(httpx.RemoteProtocolError),
    ]
    results = [invoke(answer, risk="write_low", contact=WITH_ADDRESS)[0] for answer in answers]
    results.append(preview(reply(body={"status": "ready", "summary": echoed}), contact_given=True,
                           address_given=True)[0])

    assert [result.outcome for result in results] == [
        client.ANSWERED, client.ANSWERED, client.UNSURE, client.UNSURE, client.UNSURE, client.UNSURE,
        client.NOT_SENT, client.NOT_SENT, client.UNSURE, client.ANSWERED]
    shown = [caplog.text, repr(CONTACT), repr(WITH_ADDRESS), repr(ADDRESS)] + [repr(result) for result in results]
    for text in shown:
        for hidden in CONTACT_HIDDEN:
            assert hidden not in text
    assert len([record for record in caplog.records if record.name == client.__name__]) == len(results)


@pytest.mark.parametrize("behave", [silent, slow_body], ids=["silent", "slow body"])
def test_a_call_with_contact_details_that_times_out_logs_none_of_them(short, one_thread, serve, caplog, behave):
    caplog.set_level(logging.DEBUG)
    server = serve(behave)
    answer = client.invoke(replace(ENDPOINT, base_url=server.url), "shop_order_status", invocation_id=INVOCATION_ID,
                           risk="write_low", tenant_ref=TENANT_REF, conversation=CONVERSATION, customer=None,
                           input=INPUT, contact=WITH_ADDRESS, seconds_left=5)
    pool_is_free()

    assert answer.outcome == client.UNSURE
    [raw] = server.received
    assert "hidden@example.test".encode() in raw
    for hidden in CONTACT_HIDDEN:
        assert hidden not in caplog.text and hidden not in repr(answer)


def test_a_call_with_contact_details_that_cannot_connect_logs_none_of_them(caplog):
    caplog.set_level(logging.DEBUG)
    with socket.create_server(("127.0.0.1", 0)) as closed:
        url = f"http://127.0.0.1:{closed.getsockname()[1]}"
    answer = client.invoke(replace(ENDPOINT, base_url=url), "shop_order_status", invocation_id=INVOCATION_ID,
                           risk="write_low", tenant_ref=TENANT_REF, conversation=CONVERSATION, customer=None,
                           input=INPUT, contact=WITH_ADDRESS, seconds_left=5)

    assert answer.outcome == client.NOT_SENT
    for hidden in CONTACT_HIDDEN:
        assert hidden not in caplog.text and hidden not in repr(answer)
