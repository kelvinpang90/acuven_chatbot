"""Reading the CRM's login token and taking its id (CHAT-TASK-096), without a database.

DESIGN_CRM_LINK.md L-7 and section 6.2 steps 2 and 4. Tokens are signed here
with the standard library, the way the CRM signs them; the keys are plainly
fake. Redis is a stand-in that keeps values and expiries. What needs the
login record is test_workbench_crm_login_db.py's.
"""
import ast
import base64
import hashlib
import hmac
import json
import logging
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import settings
from app.services import hs256
from app.workbench import crm_login

CURRENT_KEY = "fake-crm-login-key-current"
PREVIOUS_KEY = "fake-crm-login-key-previous"
KEYS = (CURRENT_KEY, PREVIOUS_KEY)
UNIX = 1_797_000_000
SUB = "0b6a3f7e-2c1d-4e5f-8a9b-1c2d3e4f5a6b"
JTI = "jti-5d4c3b2a-fake"
SLUG = "first-example"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def claims(**overrides) -> dict:
    """The claims of a token the CRM signs at UNIX, good for 60 seconds; a None override drops one."""
    values = {
        "iss": "crm",
        "aud": "acuven-workbench",
        "sub": SUB,
        "ten": SLUG,
        "conv": "501",
        "iat": UNIX,
        "exp": UNIX + 60,
        "jti": JTI,
    }
    values.update(overrides)
    return {name: value for name, value in values.items() if value is not None}


def sign(body=None, *, key=CURRENT_KEY, header=None, raw_claims: bytes | None = None) -> str:
    header = {"alg": "HS256", "typ": "JWT", "kid": "current"} if header is None else header
    head = b64(json.dumps(header).encode())
    payload = b64(raw_claims if raw_claims is not None else json.dumps(claims() if body is None else body).encode())
    signature = b64(hmac.new(key.encode("utf-8"), f"{head}.{payload}".encode(), hashlib.sha256).digest())
    return f"{head}.{payload}.{signature}"


def _read(token, keys=KEYS, at=UNIX):
    return crm_login.read_token(token, keys, at)


# -- right tokens ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    [
        sign(key=CURRENT_KEY),
        sign(key=PREVIOUS_KEY, header={"alg": "HS256", "typ": "JWT", "kid": "previous"}),
        sign(header={"alg": "HS256"}),
        sign(header={"alg": "HS256", "kid": "anything at all", "typ": 7}),
    ],
    ids=["current", "previous", "bare-header", "other-header-members-unread"],
)
def test_a_token_signed_with_either_key_is_valid(token):
    reading = _read(token)

    assert reading.verdict == crm_login.VALID
    assert (reading.slug, reading.subject, reading.jti, reading.expires) == (SLUG, SUB, JTI, UNIX + 60)
    assert reading.conversation_id == 501
    assert (reading.throttle_slug, reading.throttle_username) == (SLUG, f"crm:{SUB}")


def test_the_slug_comes_back_lowercased():
    assert _read(sign(claims(ten="First-Example"))).slug == SLUG


@pytest.mark.parametrize(
    "keys",
    [[CURRENT_KEY], ["", CURRENT_KEY], [None, CURRENT_KEY, ""], (PREVIOUS_KEY, CURRENT_KEY)],
)
def test_empty_keys_do_not_count(keys):
    assert _read(sign(), keys).verdict == crm_login.VALID


@pytest.mark.parametrize("keys", [[], [""], ["", ""], [PREVIOUS_KEY], ["\ud800"]])
def test_with_no_key_that_signed_it_no_token_is_right(keys):
    assert _read(sign(), keys).verdict == crm_login.UNSIGNED


def test_one_string_for_the_keys_is_refused_without_quoting_it():
    with pytest.raises(TypeError) as raised:
        _read(sign(), CURRENT_KEY)
    assert CURRENT_KEY not in str(raised.value)


# -- wrong shapes and signatures --------------------------------------------------------


def _with_signature(token, signature: str) -> str:
    head, payload, _ = token.split(".")
    return f"{head}.{payload}.{signature}"


GOOD = sign()
HEAD, PAYLOAD, SIGNATURE = GOOD.split(".")

UNSIGNED = [
    pytest.param(sign(header={"alg": "none"}), id="alg-none"),
    pytest.param(f"{b64(json.dumps({'alg': 'none'}).encode())}.{PAYLOAD}.", id="alg-none-unsigned"),
    pytest.param(sign(header={"alg": "HS512"}), id="alg-hs512"),
    pytest.param(sign(header={"alg": "hs256"}), id="alg-lowercase"),
    pytest.param(sign(header={"alg": "Hs256"}), id="alg-mixed-case"),
    pytest.param(sign(header={"alg": ["HS256"]}), id="alg-not-a-string"),
    pytest.param(sign(header={"typ": "JWT"}), id="alg-missing"),
    pytest.param(sign(key="fake-some-other-key"), id="wrong-key"),
    pytest.param(_with_signature(GOOD, b64(b"\x00" * 32)), id="wrong-signature"),
    pytest.param(_with_signature(GOOD, ""), id="empty-signature"),
    pytest.param(_with_signature(GOOD, SIGNATURE[:-2]), id="short-signature"),
    pytest.param(f"{HEAD}.{b64(json.dumps(claims(sub='someone-else')).encode())}.{SIGNATURE}", id="claims-changed"),
    pytest.param(f"{HEAD}.{PAYLOAD}", id="two-segments"),
    pytest.param(f"{GOOD}.", id="four-segments"),
    pytest.param(f"{GOOD}.{SIGNATURE}", id="four-segments-signed"),
    pytest.param("", id="empty"),
    pytest.param(f"{HEAD}=.{PAYLOAD}.{SIGNATURE}", id="padded"),
    pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE}=", id="padded-signature"),
    pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE[:-1]}+", id="plain-base64-plus"),
    pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE[:-1]}/", id="plain-base64-slash"),
    pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE} ", id="trailing-space"),
    pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE}\n", id="trailing-newline"),
    pytest.param(f"{HEAD}.{PAYLOAD}.A", id="impossible-length"),
    pytest.param(sign(header=["HS256"]), id="header-not-an-object"),
    pytest.param(f"{b64(b'not json')}.{PAYLOAD}.{SIGNATURE}", id="header-not-json"),
    pytest.param(f"{b64(bytes([0xff, 0xfe]))}.{PAYLOAD}.{SIGNATURE}", id="header-not-utf8"),
    pytest.param(sign(raw_claims=b"[1, 2]"), id="claims-not-an-object"),
    pytest.param(sign(raw_claims=b"not json"), id="claims-not-json"),
    pytest.param(sign(raw_claims=b'"a string"'), id="claims-a-string"),
    pytest.param(None, id="not-text"),
    pytest.param(b"a.b.c", id="bytes"),
]


@pytest.mark.parametrize("token", UNSIGNED)
def test_a_token_of_the_wrong_shape_or_signature_is_unsigned(token):
    reading = _read(token)
    assert reading.verdict == crm_login.UNSIGNED
    assert not reading.signed


ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def test_a_signature_of_another_spelling_is_refused_though_it_decodes_the_same():
    # The last of a 43-character segment's characters carries two bits no byte uses.
    other = SIGNATURE[:-1] + ALPHABET[ALPHABET.index(SIGNATURE[-1]) ^ 1]
    assert len(SIGNATURE) == 43
    assert base64.urlsafe_b64decode(other + "=") == base64.urlsafe_b64decode(SIGNATURE + "=")

    assert _read(_with_signature(GOOD, other)).verdict == crm_login.UNSIGNED


@pytest.mark.parametrize(
    "segment, raw",
    [("", b""), ("AA", b"\x00"), ("AAA", b"\x00\x00"), ("AAAA", b"\x00\x00\x00"), ("_-8", b"\xff\xef"),
     ("AB", None), ("A", None), ("AA==", None), ("A+", None), ("A/", None), ("A A", None), ("ÀA", None)],
)
def test_a_segment_is_unpadded_base64url_in_its_one_spelling(segment, raw):
    assert hs256._segment(segment) == raw


def test_the_claims_are_not_looked_at_before_the_signature(monkeypatch):
    looked = []
    real = hs256._json_object

    def counting(raw):
        looked.append(raw)
        return real(raw)

    monkeypatch.setattr(hs256, "_json_object", counting)
    _read(sign(key="fake-some-other-key"))
    # The header only.
    assert len(looked) == 1


# -- wrong claims ------------------------------------------------------------------------


INVALID = [
    pytest.param(claims(iss=None), id="iss-missing"),
    pytest.param(claims(iss="CRM"), id="iss-other-case"),
    pytest.param(claims(iss="crm "), id="iss-padded"),
    pytest.param(claims(iss=["crm"]), id="iss-list"),
    pytest.param(claims(aud=None), id="aud-missing"),
    pytest.param(claims(aud="acuven"), id="aud-wrong"),
    pytest.param(claims(aud=["acuven-workbench"]), id="aud-list"),
    pytest.param(claims(sub=None), id="sub-missing"),
    pytest.param(claims(sub=""), id="sub-empty"),
    pytest.param(claims(sub="a" * 65), id="sub-65"),
    pytest.param(claims(sub="has space"), id="sub-space"),
    pytest.param(claims(sub="café"), id="sub-not-ascii"),
    pytest.param(claims(sub="tab\there"), id="sub-control"),
    pytest.param(claims(sub=12345), id="sub-number"),
    pytest.param(claims(ten=None), id="ten-missing"),
    pytest.param(claims(ten="first example"), id="ten-not-a-slug"),
    pytest.param(claims(ten="a" * 33), id="ten-too-long"),
    pytest.param(claims(ten=7), id="ten-number"),
    pytest.param(claims(iat=None), id="iat-missing"),
    pytest.param(claims(iat=float(UNIX)), id="iat-float"),
    pytest.param(claims(iat=str(UNIX)), id="iat-string"),
    pytest.param(claims(iat=True), id="iat-bool"),
    pytest.param(claims(exp=None), id="exp-missing"),
    pytest.param(claims(exp=float(UNIX + 60)), id="exp-float"),
    pytest.param(claims(exp=str(UNIX + 60)), id="exp-string"),
    pytest.param({**claims(), "exp": True, "iat": 0}, id="exp-bool"),
    pytest.param(claims(jti=None), id="jti-missing"),
    pytest.param(claims(jti=""), id="jti-empty"),
    pytest.param(claims(jti="j" * 65), id="jti-65"),
    pytest.param(claims(jti="has space"), id="jti-space"),
    pytest.param(claims(jti=42), id="jti-number"),
    pytest.param(claims(iat=UNIX + 31, exp=UNIX + 61), id="iat-31-seconds-ahead"),
    pytest.param(claims(iat=UNIX, exp=UNIX + 61), id="lifetime-61"),
    pytest.param(claims(iat=UNIX, exp=UNIX), id="lifetime-0"),
    pytest.param(claims(iat=UNIX, exp=UNIX - 1), id="lifetime-negative"),
    # Wrong as well as past: wrong first.
    pytest.param(claims(iat=UNIX - 200, exp=UNIX - 100), id="lifetime-100-and-past"),
]


@pytest.mark.parametrize("body", INVALID)
def test_a_signed_token_with_a_claim_missing_or_wrong_is_invalid(body):
    reading = _read(sign(body))
    assert reading.verdict == crm_login.INVALID
    assert reading.signed
    assert reading.subject is None and reading.jti is None


@pytest.mark.parametrize(
    "body, verdict",
    [
        (claims(iat=UNIX + 30, exp=UNIX + 90), crm_login.VALID),
        (claims(iat=UNIX + 31, exp=UNIX + 91), crm_login.INVALID),
        (claims(iat=UNIX, exp=UNIX + 60), crm_login.VALID),
        (claims(iat=UNIX, exp=UNIX + 61), crm_login.INVALID),
        (claims(iat=UNIX, exp=UNIX + 1), crm_login.VALID),
        (claims(iat=UNIX - 59, exp=UNIX + 1), crm_login.VALID),
        (claims(iat=UNIX - 60, exp=UNIX), crm_login.EXPIRED),
        (claims(iat=UNIX - 61, exp=UNIX - 1), crm_login.EXPIRED),
        (claims(sub="a" * 64, jti="j" * 64), crm_login.VALID),
        (claims(sub="!", jti="~"), crm_login.VALID),
        (claims(ten="a"), crm_login.VALID),
        (claims(ten="a" * 32), crm_login.VALID),
    ],
    ids=[
        "iat-30-ahead", "iat-31-ahead", "lifetime-60", "lifetime-61", "lifetime-1",
        "exp-1-after-now", "exp-at-now", "exp-before-now", "64-characters", "one-character",
        "slug-1", "slug-32",
    ],
)
def test_each_limit_on_either_side(body, verdict):
    assert _read(sign(body)).verdict == verdict


def test_a_fraction_of_a_second_counts():
    token = sign(claims(iat=UNIX, exp=UNIX + 60))
    assert _read(token, at=UNIX + 59.999).verdict == crm_login.VALID
    assert _read(token, at=UNIX + 60).verdict == crm_login.EXPIRED
    assert _read(sign(claims(iat=UNIX + 30, exp=UNIX + 60)), at=UNIX - 0.001).verdict == crm_login.INVALID


def test_an_expired_token_is_expired_only_when_every_other_claim_is_right():
    reading = _read(sign(claims(iat=UNIX - 70, exp=UNIX - 10)))
    assert reading.verdict == crm_login.EXPIRED
    assert (reading.slug, reading.subject, reading.jti) == (SLUG, SUB, JTI)


@pytest.mark.parametrize("at", [None, "1797000000", True, float("nan"), float("inf")])
def test_the_unix_moment_must_be_a_finite_number(at):
    with pytest.raises(TypeError):
        _read(sign(), at=at)


# -- the throttle's names -----------------------------------------------------------------


@pytest.mark.parametrize(
    "body, slug, username",
    [
        (claims(), SLUG, f"crm:{SUB}"),
        (claims(ten="First-Example", sub="ABC"), "First-Example", "crm:ABC"),
        (claims(ten=None, sub=None), "", "crm:"),
        (claims(ten=7, sub=["x"]), "", "crm:"),
        (claims(sub="has space"), SLUG, "crm:has space"),
        ({"no": "claims"}, "", "crm:"),
    ],
)
def test_a_signed_token_names_its_slug_and_crm_user_for_the_throttle(body, slug, username):
    reading = _read(sign(body))
    assert (reading.throttle_slug, reading.throttle_username) == (slug, username)


def test_an_unsigned_token_names_nothing_for_the_throttle():
    reading = _read(sign(key="fake-some-other-key"))
    assert (reading.throttle_slug, reading.throttle_username) == ("", "")


# -- the conversation ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "conv, expected",
    [
        ("501", 501),
        (501, 501),
        ("1", 1),
        ("9223372036854775807", 2**63 - 1),
        (2**63 - 1, 2**63 - 1),
        ("9223372036854775808", None),
        (2**63, None),
        ("99999999999999999999", None),
        ("0", None),
        (0, None),
        (-5, None),
        ("-5", None),
        ("0501", None),
        ("+501", None),
        (" 501", None),
        ("501\n", None),
        ("５０１", None),
        ("", None),
        (501.0, None),
        (True, None),
        (False, None),
        (None, None),
        (["501"], None),
        ({"id": 501}, None),
    ],
)
def test_conv_is_the_conversation_only_when_spelled_as_the_crm_does(conv, expected):
    body = {**claims(), "conv": conv}
    reading = _read(sign(body))
    # Never a reason to refuse.
    assert reading.verdict == crm_login.VALID
    assert reading.conversation_id == expected


def test_without_conv_the_token_is_valid_with_no_conversation():
    reading = _read(sign(claims(conv=None)))
    assert reading.verdict == crm_login.VALID
    assert reading.conversation_id is None


# -- taking the id ------------------------------------------------------------------------


class FakeRedis:
    """`set` with `nx` and `ex`, atomic; breakable."""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.calls: list[tuple] = []
        self.broken = False
        self._lock = threading.Lock()

    def set(self, key, value, nx=False, ex=None):
        with self._lock:
            self.calls.append(("set", key, ex))
            if self.broken:
                raise ConnectionError(f"redis set {key} failed")
            if nx and key in self.values:
                return None
            self.values[key] = value
            self.ttls[key] = ex
            return True


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    crm_login.reset()
    monkeypatch.setattr(crm_login, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield fake
    crm_login.reset()


@pytest.mark.parametrize(
    "expires, at, seconds",
    [(UNIX + 60, UNIX, 90), (UNIX + 60, UNIX + 0.2, 90), (UNIX + 60, UNIX + 59.5, 31), (UNIX + 1, UNIX, 31)],
)
def test_the_key_outlives_the_token_by_30_seconds_rounded_up(expires, at, seconds):
    assert crm_login.key_seconds(expires, at) == seconds


def test_an_id_is_taken_once_by_tenant_and_id(redis):
    reading = _read(sign(claims(exp=UNIX + 45)))

    assert crm_login.take(reading, UNIX) == crm_login.TAKEN
    assert crm_login.take(reading, UNIX + 1) == crm_login.REUSED

    assert redis.ttls == {f"chat:crm_login:{SLUG}:{JTI}": 75}
    # The same id in another tenant is another key.
    other = _read(sign(claims(ten="other-example")))
    assert crm_login.take(other, UNIX) == crm_login.TAKEN


def test_redis_failing_is_unavailable_and_logs_no_id(redis, caplog):
    caplog.set_level(logging.DEBUG)
    redis.broken = True

    assert crm_login.take(_read(sign()), UNIX) == crm_login.UNAVAILABLE

    [line] = [record for record in caplog.records if record.name == crm_login.__name__]
    assert line.levelno == logging.ERROR
    for secret in (JTI, SUB, GOOD):
        assert secret not in caplog.text


def test_no_redis_configured_is_unavailable(monkeypatch):
    crm_login.reset()
    monkeypatch.setattr(crm_login, "_client_factory", lambda url: pytest.fail("connected without a url"))
    with patch.object(settings, "redis_url", ""):
        assert crm_login.take(_read(sign()), UNIX) == crm_login.UNAVAILABLE
    crm_login.reset()


def test_the_connection_waits_a_second_at_most():
    assert crm_login.CONNECT_TIMEOUT_SECONDS == 1.0
    assert crm_login.OPERATION_TIMEOUT_SECONDS == 1.0


# -- nothing in clear ---------------------------------------------------------------------


def test_no_reading_or_result_names_the_token_its_id_or_the_crm_user():
    reading = _read(sign())
    result = crm_login.CrmLoginResult("success", token="a-session-token-in-clear", conversation_id=501)
    for text in (repr(reading), str(reading), repr(result), str(result)):
        for secret in (SUB, JTI, GOOD, CURRENT_KEY, "a-session-token-in-clear"):
            assert secret not in text


def test_the_module_reads_no_clock():
    tree = ast.parse(Path(crm_login.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}


def test_the_module_imports_no_jwt_library():
    tree = ast.parse(Path(crm_login.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not any(name and ("jwt" in name.lower() or "jose" in name.lower()) for name in imported)
