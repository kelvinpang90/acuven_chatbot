"""Signing and checking contract requests (CHAT-TASK-180), without a Redis.

DESIGN_INTEGRATION.md 15.2, with its three standard examples copied as they
are. The secrets are plain words. Redis is a stand-in that keeps values and
expiries and can be made to fail.
"""
import hashlib
import logging
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import signing

SECRET = "orange-river-paper-window"
OTHER_SECRET = "silver-garden-lamp-ocean"
TS = 1790325000
API_KEY = "ig_shop-one"
EMPTY_SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
INVOKE_BODY = '{"input":{"query":"蓝色"}}'.encode("utf-8")

EXAMPLES = [
    ("GET", "/acuven-support/v1/manifest", "req-1", b"",
     f"GET\n/acuven-support/v1/manifest\n{TS}\nreq-1\n{EMPTY_SHA}",
     "8748d692083052170490790ea3450c0aa95499d9a6a3d36ad0128baade80a925"),
    ("POST", "/acuven-support/v1/invoke/shop_search_products", "req-2", INVOKE_BODY,
     f"POST\n/acuven-support/v1/invoke/shop_search_products\n{TS}\nreq-2\n"
     f"{hashlib.sha256(INVOKE_BODY).hexdigest()}",
     "8aa3f726ba9a18bfe4890687606c3cf61339fce14738f5636f40a56fa0f18de8"),
    ("GET", "/x?b=%2F&a=1&A=2&a=", "req-3", b"",
     f"GET\n/x?A=2&a=&a=1&b=%2F\n{TS}\nreq-3\n{EMPTY_SHA}",
     "1b0ca867ff2e9ffb68efae840972ca0680340f983d33b228aebbd56ce1854a81"),
]


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.calls: list[tuple] = []
        self.error: Exception | None = None

    def set(self, key, value, nx=False, ex=None):
        self.calls.append(("set", key, ex))
        if self.error is not None:
            raise self.error
        if nx and key in self.values:
            return None
        self.values[key] = value
        self.ttls[key] = ex
        return True


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    signing.reset()
    monkeypatch.setattr(signing, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "chatbot_env", "demo"):
        yield fake
    signing.reset()


def request(method="POST", target="/acuven-support/v1/invoke/shop_search_products", body=INVOKE_BODY,
            request_id="req-9", version=1, secret=SECRET, timestamp=TS, api_key=API_KEY) -> dict:
    """The arguments `verify` takes for a request signed by `sign_headers`, checked at its timestamp."""
    headers = signing.sign_headers(api_key=api_key, key_version=version, secret=secret, method=method,
                                   target=target, body=body, timestamp=timestamp, request_id=request_id)
    return dict(method=method, target=target, api_key=headers[signing.API_KEY_HEADER],
                key_version=headers[signing.KEY_VERSION_HEADER], timestamp=headers[signing.TIMESTAMP_HEADER],
                request_id=headers[signing.REQUEST_ID_HEADER], signature=headers[signing.SIGNATURE_HEADER],
                body=body, now=float(TS), secrets={1: SECRET, 2: OTHER_SECRET})


def signed_as_given(**fields) -> dict:
    """A request whose signature is right for whatever header values it carries, odd or not."""
    args = request()
    args.update(fields)
    args["signature"] = signing.signature(SECRET, signing.canonical_string(
        args["method"], args["target"], args["timestamp"], args["request_id"], args["body"]))
    return args


# -- the standard examples ---------------------------------------------------------


@pytest.mark.parametrize("method, target, request_id, body, canonical, signed", EXAMPLES)
def test_the_standard_examples_come_out_letter_for_letter(redis, method, target, request_id, body,
                                                          canonical, signed):
    assert signing.canonical_string(method, target, str(TS), request_id, body) == canonical
    assert signing.signature(SECRET, canonical) == signed

    args = request(method=method, target=target, body=body, request_id=request_id)
    assert args["signature"] == signed
    assert signing.verify(**args) == signing.ACCEPTED


def test_the_invoke_body_is_28_bytes():
    assert len(INVOKE_BODY) == 28


@pytest.mark.parametrize("target, canonical", [
    ("/x", "/x"), ("/x?", "/x"), ("/x?b", "/x?b"), ("/x?b&a=", "/x?a=&b"), ("/x?a=1=2&a=1", "/x?a=1&a=1=2"),
])
def test_the_query_is_sorted_and_joined_as_it_was(target, canonical):
    assert signing.canonical_target(target) == canonical


def test_the_method_is_signed_in_capitals(redis):
    args = request(method="post")
    assert args["signature"] == request(method="POST")["signature"]
    assert signing.verify(**args) == signing.ACCEPTED


# -- what is signed ------------------------------------------------------------------


@pytest.mark.parametrize("field, value", [
    ("method", "PUT"),
    ("target", "/acuven-support/v1/invoke/shop_cancel_order"),
    ("timestamp", str(TS + 1)),
    ("request_id", "req-8"),
    ("body", b'{"input":{"query":"red"}}'),
    ("key_version", "2"),
])
def test_changing_anything_signed_is_refused(redis, field, value):
    args = request()
    args[field] = value
    assert signing.verify(**args) == signing.REJECTED


def test_a_query_value_changed_is_refused_and_its_order_is_not(redis):
    args = request(method="GET", target="/x?a=1&b=2", body=b"")
    assert signing.verify(**{**args, "target": "/x?a=1&b=3"}) == signing.REJECTED
    assert signing.verify(**{**args, "target": "/x?b=2&a=1"}) == signing.ACCEPTED


# -- the time ----------------------------------------------------------------------


@pytest.mark.parametrize("offset, result", [
    (300, signing.ACCEPTED), (-300, signing.ACCEPTED), (301, signing.REJECTED), (-301, signing.REJECTED),
    (300.4, signing.REJECTED), (-300.4, signing.REJECTED),
])
def test_300_seconds_either_way_and_no_more(redis, offset, result):
    assert signing.verify(**{**request(), "now": TS + offset}) == result


# -- the formats -------------------------------------------------------------------


@pytest.mark.parametrize("field, value", [
    ("timestamp", f"+{TS}"), ("timestamp", f"-{TS}"), ("timestamp", f"{TS}.0"), ("timestamp", f"0{TS}"),
    ("timestamp", f" {TS}"), ("timestamp", f"{TS} "), ("timestamp", f"{TS}\n"), ("timestamp", "１７９０３２５０００"),
    ("key_version", "+1"), ("key_version", "-1"), ("key_version", "1.0"), ("key_version", "01"),
    ("key_version", " 1"), ("key_version", "1 "),
    ("request_id", ""), ("request_id", "r" * 65), ("request_id", "req 9"), ("request_id", "请求九"),
    ("api_key", ""), ("api_key", "k" * 65), ("api_key", "ig shop"),
    ("method", "G-ET"), ("method", ""),
])
def test_a_malformed_header_is_refused_even_when_signed(redis, field, value):
    assert signing.verify(**signed_as_given(**{field: value})) == signing.REJECTED
    assert redis.calls == []


def test_a_request_id_of_64_visible_characters_is_taken(redis):
    assert signing.verify(**signed_as_given(request_id="~" * 64)) == signing.ACCEPTED


@pytest.mark.parametrize("bad", [lambda s: s.upper(), lambda s: s[:-1], lambda s: s + "0"])
def test_a_signature_in_capitals_or_of_the_wrong_length_is_refused(redis, bad):
    args = request()
    assert signing.verify(**{**args, "signature": bad(args["signature"])}) == signing.REJECTED


@pytest.mark.parametrize("field, value", [
    ("body", INVOKE_BODY.decode("utf-8")), ("body", None), ("now", str(TS)), ("now", True),
    ("now", float("nan")), ("timestamp", TS), ("key_version", 1), ("signature", None), ("secrets", None),
    ("secrets", {1: b"orange-river-paper-window"}), ("target", "/x\ud800"), ("method", None),
])
def test_input_of_the_wrong_type_is_refused_without_raising(redis, field, value):
    assert signing.verify(**{**request(), field: value}) == signing.REJECTED


# -- the keys ----------------------------------------------------------------------


def test_each_version_has_its_own_key(redis):
    second = request(version=2, secret=OTHER_SECRET, request_id="req-20")
    assert signing.verify(**second) == signing.ACCEPTED
    assert signing.verify(**{**request(version=2, secret=OTHER_SECRET, request_id="req-21"),
                             "key_version": "1"}) == signing.REJECTED
    assert signing.verify(**request(version=3, request_id="req-22")) == signing.REJECTED


def test_no_key_is_refused(redis):
    assert signing.verify(**{**request(), "secrets": {}}) == signing.REJECTED
    assert signing.verify(**{**request(), "secrets": {1: ""}}) == signing.REJECTED


# -- taking the request id ---------------------------------------------------------


def test_the_same_request_twice_is_refused_the_second_time(redis):
    args = request()
    assert signing.verify(**args) == signing.ACCEPTED
    assert signing.verify(**args) == signing.REJECTED


def test_the_same_request_id_under_another_public_id_or_instance_is_not_a_repeat(redis):
    assert signing.verify(**request()) == signing.ACCEPTED
    assert signing.verify(**request(api_key="ig_shop-two")) == signing.ACCEPTED
    with patch.object(settings, "chatbot_env", "production"):
        assert signing.verify(**request()) == signing.ACCEPTED
    assert len(redis.values) == 3


def test_a_wrong_signature_never_touches_redis(redis):
    args = request()
    assert signing.verify(**{**args, "body": b"{}"}) == signing.REJECTED
    assert signing.verify(**{**args, "now": TS + 400}) == signing.REJECTED
    assert redis.calls == []


def test_the_key_holds_the_ids_digest_for_660_seconds(redis):
    assert signing.verify(**request(request_id="req-secret-77")) == signing.ACCEPTED

    digest = hashlib.sha256(b"req-secret-77").hexdigest()
    key = f"chat:integration-request:demo:{API_KEY}:{digest}"
    assert redis.ttls == {key: 660}
    assert "req-secret-77" not in key


# -- Redis not usable --------------------------------------------------------------


def test_no_redis_configured_is_unavailable(monkeypatch):
    signing.reset()
    monkeypatch.setattr(signing, "_client_factory", lambda url: pytest.fail("connected without a url"))
    with patch.object(settings, "redis_url", ""):
        assert signing.verify(**request()) == signing.UNAVAILABLE
    signing.reset()


def test_a_connection_that_fails_is_unavailable(monkeypatch):
    signing.reset()

    def refuse(url):
        raise ConnectionError("cannot reach redis://stand-in:6379/16")

    monkeypatch.setattr(signing, "_client_factory", refuse)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        assert signing.verify(**request()) == signing.UNAVAILABLE
    signing.reset()


@pytest.mark.parametrize("error", [TimeoutError("timed out"), ConnectionError("connection reset")])
def test_redis_not_answering_is_unavailable_and_logs_only_the_type(redis, caplog, error):
    caplog.set_level(logging.DEBUG)
    redis.error = error
    args = request(request_id="req-secret-55")

    assert signing.verify(**args) == signing.UNAVAILABLE

    [line] = [record for record in caplog.records if record.name == signing.__name__]
    assert line.levelno == logging.ERROR
    assert type(error).__name__ in caplog.text
    for secret in (SECRET, OTHER_SECRET, args["signature"], "req-secret-55", "蓝色", str(error)):
        assert secret not in caplog.text


def test_the_connection_waits_a_second_at_most():
    assert signing.CONNECT_TIMEOUT_SECONDS == 1.0
    assert signing.OPERATION_TIMEOUT_SECONDS == 1.0


# -- nothing in clear --------------------------------------------------------------


def test_no_result_or_log_names_a_secret_a_signature_a_body_or_a_request_id(redis, caplog):
    caplog.set_level(logging.DEBUG)
    args = request(request_id="req-secret-66")
    results = [signing.verify(**args), signing.verify(**args), signing.verify(**{**args, "body": b"x"})]

    assert results == [signing.ACCEPTED, signing.REJECTED, signing.REJECTED]
    for shown in [repr(result) for result in results] + [caplog.text]:
        for secret in (SECRET, args["signature"], "req-secret-66", "蓝色", "query"):
            assert secret not in shown


@pytest.mark.parametrize("field, value", [
    ("api_key", "ig shop hidden"), ("key_version", -7), ("key_version", "7"), ("key_version", True),
    ("timestamp", -1790325000), ("timestamp", 1790325000.5), ("request_id", "req hidden"),
    ("method", "GET hidden"), ("secret", ""), ("body", "body hidden"), ("target", "/x\ud800hidden"),
])
def test_signing_malformed_input_raises_value_error_without_the_value(field, value):
    fields = dict(api_key=API_KEY, key_version=1, secret=SECRET, method="POST", target="/x",
                  body=b"", timestamp=TS, request_id="req-1")
    fields[field] = value
    with pytest.raises(ValueError) as raised:
        signing.sign_headers(**fields)
    message = str(raised.value)
    for shown in ("hidden", str(value), SECRET):
        assert not shown or shown not in message
