"""Checking a website's member token and recording its jti (CHAT-TASK-192); whose a conversation is (CHAT-TASK-193).

DESIGN_INTEGRATION.md 5.1 point 3, 5.2 and 15.12. Tokens are signed here with
the standard library, the way a website signs them; the keys are plainly fake.
The channel's keys are read through a stand-in for
app.integrations.channel_identity.identity_keys, and Redis is a stand-in that
keeps values and expiries; the visitors' records are the user store's, against
the stand-in Redis of test_user_store.py. The last tests, marked integration,
read the keys from the migrated database.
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
import sqlalchemy as sa

from app.config import settings
from app.integrations import channel_identity
from app.services import language
from app.services import user_store as us
from app.services import webchat_identity as identity
from app.services import webchat_visitor as visitor
from app.services.user_store import UserStore
from app.tenancy import db, resolve, service
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_tenancy_web_channels import SITE_KEY, web_row
from tests.test_user_store import FakeRedis as StoreRedis

CURRENT_KEY = "fake-web-identity-key-current"
PREVIOUS_KEY = "fake-web-identity-key-previous"
OTHER_KEY = "fake-web-identity-key-other-channel"
OTHER_SITE_KEY = "ws_" + "abcdef0123456789abcdef01"
UNIX = 1_797_000_000
SUB = "member-0b6a3f7e-2c1d-4e5f-fake"
JTI = "jti-5d4c3b2a-1f0e-fake"

CHANNEL = 7
OTHER_CHANNEL = 8
KEYLESS_CHANNEL = 9
UNREADABLE_CHANNEL = 10
NOT_WEB_CHANNEL = 11

SITES = {CHANNEL: SITE_KEY, OTHER_CHANNEL: OTHER_SITE_KEY, KEYLESS_CHANNEL: "ws_" + "1" * 24,
         UNREADABLE_CHANNEL: "ws_" + "2" * 24}
KEYS = {CHANNEL: (CURRENT_KEY, PREVIOUS_KEY), OTHER_CHANNEL: (OTHER_KEY,), KEYLESS_CHANNEL: ()}


def b64(raw_bytes: bytes) -> str:
    return base64.urlsafe_b64encode(raw_bytes).rstrip(b"=").decode("ascii")


def claims(**overrides) -> dict:
    """The claims of a token the website signs at UNIX, good for 600 seconds; a None override drops one."""
    values = {"iss": SITE_KEY, "aud": "acuven-chatbot", "sub": SUB, "iat": UNIX, "exp": UNIX + 600, "jti": JTI}
    values.update(overrides)
    return {name: value for name, value in values.items() if value is not None}


def sign(body=None, *, key=CURRENT_KEY, header=None) -> str:
    header = {"alg": "HS256", "typ": "JWT"} if header is None else header
    head = b64(json.dumps(header).encode())
    payload = b64(json.dumps(claims() if body is None else body).encode())
    signature = b64(hmac.new(key.encode("utf-8"), f"{head}.{payload}".encode(), hashlib.sha256).digest())
    return f"{head}.{payload}.{signature}"


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar(self):
        return self.value


class FakeConnection:
    """Answers the site_key query by the channel id it names; breakable."""

    def __init__(self):
        self.broken = None

    def execute(self, query):
        if self.broken is not None:
            raise self.broken
        [channel_id] = query.compile().params.values()
        return FakeResult(SITES.get(channel_id))


def _identity_keys(connection, channel_id, *, lock=False):
    if connection.broken is not None:
        raise connection.broken
    if channel_id == UNREADABLE_CHANNEL:
        raise channel_identity.KeyUnreadable("the current identity key of a channel cannot be opened")
    if channel_id not in KEYS:
        raise service.NotFound(f"no web chat channel has the id {channel_id!r}")
    return channel_identity.IdentityKeys(channel_id, KEYS[channel_id])


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.setattr(channel_identity, "identity_keys", _identity_keys)
    return FakeConnection()


def _check(connection, token, channel_id=CHANNEL, at=UNIX):
    return identity.check_token(connection, channel_id=channel_id, token=token, unix_now=at)


def _answer(checked) -> tuple:
    return (checked.outcome, checked.channel_id, checked.subject, checked.jti, checked.issued, checked.expires,
            repr(checked))


# -- right tokens ----------------------------------------------------------------------


@pytest.mark.parametrize("key", [CURRENT_KEY, PREVIOUS_KEY], ids=["current", "previous"])
def test_a_token_signed_with_either_key_of_the_channel_passes(connection, key):
    checked = _check(connection, sign(key=key))

    assert checked.passed
    assert (checked.outcome, checked.channel_id, checked.subject, checked.jti) == (identity.PASSED, CHANNEL, SUB, JTI)
    assert (checked.issued, checked.expires) == (UNIX, UNIX + 600)


def test_other_claims_and_header_members_are_not_looked_at(connection):
    body = {**claims(), "name": "Someone", "locale": "en", "extra": [1]}
    assert _check(connection, sign(body, header={"alg": "HS256", "kid": 7})).passed


# -- refused, all alike ------------------------------------------------------------------


GOOD = sign()
HEAD, PAYLOAD, SIGNATURE = GOOD.split(".")

REFUSED = [
    pytest.param(sign(header={"alg": "none"}), id="alg-none"),
    pytest.param(sign(header={"alg": "HS512"}), id="alg-hs512"),
    pytest.param(sign(header={"typ": "JWT"}), id="alg-missing"),
    pytest.param(sign(key="fake-some-other-key"), id="wrong-key"),
    pytest.param(sign(key=OTHER_KEY), id="other-channels-key"),
    pytest.param(sign(claims(iss=OTHER_SITE_KEY), key=OTHER_KEY), id="other-channels-token"),
    pytest.param(f"{HEAD}.{PAYLOAD}", id="two-segments"),
    pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE}=", id="padded"),
    pytest.param(f"{HEAD}.{b64(json.dumps(claims(sub='someone-else')).encode())}.{SIGNATURE}", id="claims-changed"),
    pytest.param("", id="empty"),
    pytest.param(None, id="not-text"),
    pytest.param(b"a.b.c", id="bytes"),
    pytest.param(sign(claims(iss=None)), id="iss-missing"),
    pytest.param(sign(claims(iss=OTHER_SITE_KEY)), id="iss-other-site-key"),
    pytest.param(sign(claims(iss=SITE_KEY.upper())), id="iss-other-case"),
    pytest.param(sign(claims(iss=SITE_KEY + " ")), id="iss-padded"),
    pytest.param(sign(claims(iss=[SITE_KEY])), id="iss-list"),
    pytest.param(sign(claims(aud=None)), id="aud-missing"),
    pytest.param(sign(claims(aud="acuven-workbench")), id="aud-the-workbenchs"),
    pytest.param(sign(claims(aud="Acuven-Chatbot")), id="aud-other-case"),
    pytest.param(sign(claims(aud=["acuven-chatbot"])), id="aud-list"),
    pytest.param(sign(claims(aud=["acuven-chatbot", "other"])), id="aud-list-of-two"),
    pytest.param(sign(claims(sub=None)), id="sub-missing"),
    pytest.param(sign(claims(sub="")), id="sub-empty"),
    pytest.param(sign(claims(sub="s" * 129)), id="sub-129"),
    pytest.param(sign(claims(sub="has space")), id="sub-space"),
    pytest.param(sign(claims(sub="café")), id="sub-not-ascii"),
    pytest.param(sign(claims(sub="tab\there")), id="sub-control"),
    pytest.param(sign(claims(sub=12345)), id="sub-number"),
    pytest.param(sign(claims(jti=None)), id="jti-missing"),
    pytest.param(sign(claims(jti="")), id="jti-empty"),
    pytest.param(sign(claims(jti="j" * 129)), id="jti-129"),
    pytest.param(sign(claims(jti="has space")), id="jti-space"),
    pytest.param(sign(claims(jti=42)), id="jti-number"),
    pytest.param(sign(claims(iat=None)), id="iat-missing"),
    pytest.param(sign(claims(iat=float(UNIX))), id="iat-float"),
    pytest.param(sign(claims(iat=str(UNIX))), id="iat-string"),
    pytest.param(sign({**claims(), "iat": True, "exp": 2}), id="iat-bool"),
    pytest.param(sign(claims(exp=None)), id="exp-missing"),
    pytest.param(sign(claims(exp=float(UNIX + 600))), id="exp-float"),
    pytest.param(sign(claims(exp=str(UNIX + 600))), id="exp-string"),
    pytest.param(sign({**claims(), "iat": 0, "exp": True}), id="exp-bool"),
    pytest.param(sign(claims(iat=UNIX, exp=UNIX)), id="exp-equal-to-iat"),
    pytest.param(sign(claims(iat=UNIX, exp=UNIX - 1)), id="exp-before-iat"),
    pytest.param(sign(claims(iat=UNIX, exp=UNIX + 601)), id="lifetime-601"),
    pytest.param(sign(claims(iat=UNIX + 31, exp=UNIX + 100)), id="iat-31-seconds-ahead"),
    pytest.param(sign(claims(iat=UNIX - 600, exp=UNIX)), id="exp-at-now"),
    pytest.param(sign(claims(iat=UNIX - 700, exp=UNIX - 100)), id="exp-past"),
]


@pytest.mark.parametrize("token", REFUSED)
def test_every_rule_not_met_is_the_one_same_answer(connection, token):
    assert _answer(_check(connection, token)) == _answer(identity.Checked(identity.REJECTED, CHANNEL))


@pytest.mark.parametrize("channel_id", [KEYLESS_CHANNEL, NOT_WEB_CHANNEL], ids=["no-keys", "not-a-web-channel"])
def test_a_channel_without_keys_passes_no_token(connection, channel_id):
    for key in (CURRENT_KEY, PREVIOUS_KEY, OTHER_KEY, ""):
        token = sign(claims(iss=SITES.get(channel_id, SITE_KEY)), key=key) if key else f"{HEAD}.{PAYLOAD}."
        checked = _check(connection, token, channel_id)
        assert _answer(checked) == _answer(identity.Checked(identity.REJECTED, channel_id))


# -- the limits on either side -------------------------------------------------------------


@pytest.mark.parametrize(
    "body, passed",
    [
        (claims(iat=UNIX + 30, exp=UNIX + 100), True),
        (claims(iat=UNIX + 31, exp=UNIX + 100), False),
        (claims(iat=UNIX, exp=UNIX + 600), True),
        (claims(iat=UNIX, exp=UNIX + 601), False),
        (claims(iat=UNIX, exp=UNIX + 1), True),
        (claims(iat=UNIX, exp=UNIX), False),
        (claims(iat=UNIX - 599, exp=UNIX + 1), True),
        (claims(iat=UNIX - 600, exp=UNIX), False),
        (claims(sub="s" * 128, jti="j" * 128), True),
        (claims(sub="s" * 129), False),
        (claims(jti="j" * 129), False),
        (claims(sub="!", jti="~"), True),
    ],
    ids=[
        "iat-30-ahead", "iat-31-ahead", "lifetime-600", "lifetime-601", "lifetime-1", "lifetime-0",
        "exp-1-after-now", "exp-at-now", "128-characters", "sub-129", "jti-129", "one-character",
    ],
)
def test_each_limit_on_either_side(connection, body, passed):
    assert _check(connection, sign(body)).passed is passed


def test_a_fraction_of_a_second_counts(connection):
    token = sign(claims(iat=UNIX, exp=UNIX + 600))
    assert _check(connection, token, at=UNIX + 599.999).passed
    assert not _check(connection, token, at=UNIX + 600).passed
    ahead = sign(claims(iat=UNIX + 30, exp=UNIX + 100))
    assert _check(connection, ahead, at=UNIX).passed
    assert not _check(connection, ahead, at=UNIX - 0.001).passed


def _token_of_length(length: int) -> str:
    """A right token exactly `length` characters long, padded in a claim and the header's `kid`."""
    for kid in range(4):
        for pad in range(length):
            token = sign({**claims(), "pad": "p" * pad}, header={"alg": "HS256", "kid": "k" * kid})
            if len(token) == length:
                return token
            if len(token) > length:
                break
    raise AssertionError(f"no token of {length} characters")


def test_a_token_of_4096_characters_is_read_and_one_more_is_not(connection, monkeypatch):
    assert _check(connection, _token_of_length(4096)).passed

    read = []
    monkeypatch.setattr(identity.hs256, "signed_claims", lambda *arguments: read.append(1))
    assert not _check(connection, _token_of_length(4097)).passed
    # Refused on its length alone, before any key is read or any segment decoded.
    assert read == []


def test_a_token_too_long_reads_no_key(connection, monkeypatch):
    monkeypatch.setattr(channel_identity, "identity_keys", lambda *a, **k: pytest.fail("keys read"))
    assert not _check(connection, "a" * 4097).passed


@pytest.mark.parametrize("at", [None, "1797000000", True, float("nan"), float("inf")])
def test_the_unix_moment_must_be_a_finite_number(connection, at):
    with pytest.raises(TypeError):
        _check(connection, sign(), at=at)


@pytest.mark.parametrize("channel_id", [None, "7", True, 0, -1, 7.0])
def test_the_channel_id_must_be_a_positive_integer(connection, channel_id):
    with pytest.raises(TypeError):
        _check(connection, sign(), channel_id)


# -- the database ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "broken, channel_id",
    [
        (sa.exc.OperationalError("SELECT site_key", {"id_1": 7}, Exception(f"gone {CURRENT_KEY}")), CHANNEL),
        (None, UNREADABLE_CHANNEL),
    ],
    ids=["database-failing", "key-unreadable"],
)
def test_keys_that_cannot_be_read_are_unavailable_and_log_only_the_type(connection, caplog, broken, channel_id):
    caplog.set_level(logging.DEBUG)
    connection.broken = broken
    token = sign()

    checked = _check(connection, token, channel_id)

    assert (checked.outcome, checked.subject, checked.jti) == (identity.UNAVAILABLE, None, None)
    [line] = [record for record in caplog.records if record.name == identity.__name__]
    assert line.levelno == logging.ERROR
    assert str(channel_id) in line.getMessage()
    for secret in (token, SUB, JTI, CURRENT_KEY, PREVIOUS_KEY):
        assert secret not in caplog.text


# -- recording the jti -------------------------------------------------------------------------


class FakeRedis:
    """`set` with `nx` and `ex`, atomic; breakable."""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.broken = False
        # A key prefix whose writes fail, the rest written.
        self.refused: str | None = None
        self.reads = 0
        self._lock = threading.Lock()

    def set(self, key, value, nx=False, ex=None):
        with self._lock:
            if self.broken or (self.refused is not None and key.startswith(self.refused)):
                raise ConnectionError(f"redis set {key} failed")
            if nx and key in self.values:
                return None
            self.values[key] = value
            self.ttls[key] = ex
            return True

    def get(self, key):
        with self._lock:
            self.reads += 1
            if self.broken:
                raise ConnectionError(f"redis get {key} failed")
            return self.values.get(key)


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: fake)
    with patch.multiple(settings, redis_url="redis://stand-in:6379/16", chatbot_env="demo"):
        yield fake
    identity.reset()


def _digest(jti: str) -> str:
    return hashlib.sha256(jti.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    "expires, at, seconds",
    [(UNIX + 600, UNIX, 630), (UNIX + 600, UNIX + 0.2, 630), (UNIX + 600, UNIX + 599.5, 31), (UNIX + 1, UNIX, 31)],
)
def test_the_key_outlives_the_token_by_30_seconds_rounded_up(expires, at, seconds):
    assert identity.key_seconds(expires, at) == seconds


def test_a_jti_is_recorded_once_by_instance_channel_and_digest(connection, redis):
    checked = _check(connection, sign(claims(exp=UNIX + 45)))

    assert identity.record_jti(checked, unix_now=UNIX) == identity.PASSED
    assert identity.record_jti(checked, unix_now=UNIX + 1) == identity.REJECTED

    assert redis.ttls == {f"chat:web-identity-used:demo:{CHANNEL}:{_digest(JTI)}": 75}
    # The same jti on another channel is another key.
    other = _check(connection, sign(claims(iss=OTHER_SITE_KEY), key=OTHER_KEY), OTHER_CHANNEL)
    assert identity.record_jti(other, unix_now=UNIX) == identity.PASSED
    assert len(redis.values) == 2


def test_the_same_jti_in_another_token_is_used_already(connection, redis):
    first = _check(connection, sign(claims(exp=UNIX + 60)))
    second = _check(connection, sign(claims(exp=UNIX + 300), key=PREVIOUS_KEY))

    assert identity.record_jti(first, unix_now=UNIX) == identity.PASSED
    assert identity.record_jti(second, unix_now=UNIX) == identity.REJECTED


def test_a_token_expired_since_it_was_checked_is_not_recorded(connection, redis):
    checked = _check(connection, sign(claims(exp=UNIX + 10)))

    assert identity.record_jti(checked, unix_now=UNIX + 10) == identity.REJECTED
    assert redis.values == {}


@pytest.mark.parametrize("outcome", [identity.REJECTED, identity.UNAVAILABLE])
def test_only_a_passed_token_has_its_jti_recorded(redis, outcome):
    with pytest.raises(ValueError):
        identity.record_jti(identity.Checked(outcome, CHANNEL), unix_now=UNIX)
    assert redis.values == {}


def test_redis_failing_is_unavailable_with_no_memory_to_fall_back_to(connection, redis, caplog):
    caplog.set_level(logging.DEBUG)
    checked = _check(connection, sign())
    redis.broken = True

    assert identity.record_jti(checked, unix_now=UNIX) == identity.UNAVAILABLE
    # Asked again, still unsure: nothing was kept in this process to answer from.
    assert identity.record_jti(checked, unix_now=UNIX) == identity.UNAVAILABLE

    lines = [record for record in caplog.records if record.name == identity.__name__]
    assert [line.levelno for line in lines] == [logging.ERROR, logging.ERROR]
    for secret in (JTI, _digest(JTI), SUB, GOOD):
        assert secret not in caplog.text

    # Back again, it is Redis that answers.
    redis.broken = False
    assert identity.record_jti(checked, unix_now=UNIX) == identity.PASSED


def test_no_redis_configured_is_unavailable(connection, monkeypatch):
    checked = _check(connection, sign())
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: pytest.fail("connected without a url"))
    with patch.object(settings, "redis_url", ""):
        assert identity.record_jti(checked, unix_now=UNIX) == identity.UNAVAILABLE
        assert identity.record_jti(checked, unix_now=UNIX) == identity.UNAVAILABLE
    identity.reset()


def test_the_connection_waits_a_second_at_most():
    assert identity.CONNECT_TIMEOUT_SECONDS == 1.0
    assert identity.OPERATION_TIMEOUT_SECONDS == 1.0


# -- nothing in clear ---------------------------------------------------------------------


def test_a_refusal_logs_only_that_it_did_not_pass_and_the_channel(connection, redis, caplog):
    caplog.set_level(logging.DEBUG)
    refused = sign(claims(aud="acuven-workbench"))

    _check(connection, refused)
    _check(connection, sign(key=OTHER_KEY))
    checked = _check(connection, sign())
    identity.record_jti(checked, unix_now=UNIX)
    identity.record_jti(checked, unix_now=UNIX)

    lines = [record for record in caplog.records if record.name == identity.__name__]
    assert [line.getMessage() for line in lines] == [f"web identity: a token did not pass, channel {CHANNEL}"] * 3
    for secret in (refused, GOOD, SUB, JTI, _digest(JTI), CURRENT_KEY, PREVIOUS_KEY, OTHER_KEY):
        assert secret not in caplog.text


def test_no_answer_names_the_token_its_jti_the_member_or_a_key(connection):
    checked = _check(connection, sign())
    for text in (repr(checked), str(checked)):
        for secret in (SUB, JTI, GOOD, CURRENT_KEY, PREVIOUS_KEY):
            assert secret not in text


def test_no_error_names_what_it_was_given(connection):
    for call in (
        lambda: _check(connection, GOOD, at=GOOD),
        lambda: _check(connection, GOOD, channel_id=SUB),
        lambda: identity.record_jti(identity.Checked(identity.REJECTED, CHANNEL, subject=SUB, jti=JTI), unix_now=UNIX),
    ):
        with pytest.raises((TypeError, ValueError)) as raised:
            call()
        for secret in (GOOD, SUB, JTI):
            assert secret not in str(raised.value)


def test_the_module_reads_no_clock_and_imports_no_jwt_library():
    tree = ast.parse(Path(identity.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}

    assert not called & {"now", "utcnow", "today", "time", "monotonic"}
    assert not any(name and ("jwt" in name.lower() or "jose" in name.lower()) for name in imported)


# -- opening, renewing, and who it is now (CHAT-TASK-193) -----------------------------------------


OTHER_SUB = "member-9f8e7d6c-other-fake"
OTHER_JTI = "jti-other-0a1b2c-fake"

WEB = resolve.ResolvedChannel(
    id=CHANNEL,
    phone_number_id="",
    status="active",
    tenant_id=4,
    tenant_slug="acme",
    tenant_status="active",
    app_id="",
    business_token="",
    app_secret="",
    bot_selection="single",
    bot_key="acme-support",
    kind="webchat",
    site_key=SITE_KEY,
)


@pytest.fixture
def records():
    """The visitors' records: the user store against its own stand-in Redis, on the web chat channel served."""
    fake = StoreRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: fake)
    with patch.object(visitor, "user_store", store), resolve.serving(WEB):
        yield store, fake


def _record_key(visitor_id: str) -> str:
    return f"{us.KEY_PREFIX}{CHANNEL}:{visitor_id}"


def _valid_key(credential: str) -> str:
    return f"chat:web-identity:demo:{CHANNEL}:{visitor.visitor_id(credential)}"


def _open(connection, token, at=UNIX) -> identity.Opened:
    return identity.open_member(
        connection, channel_id=CHANNEL, token=token, language="en", bot_id=WEB.bot_key, unix_now=at
    )


def _renew(connection, credential, token, at=UNIX) -> str:
    return identity.renew(connection, channel_id=CHANNEL, credential=credential, token=token, unix_now=at)


def _who(credential, at=UNIX) -> identity.Now:
    return identity.who(visitor.find(credential), channel_id=CHANNEL, unix_now=at)


def _anonymous() -> str:
    return visitor.start(language="en", bot_id=WEB.bot_key)


def test_a_members_conversation_is_filed_with_the_member_and_until_when(connection, redis, records):
    _, fake = records

    opened = _open(connection, sign())

    assert (opened.outcome, opened.expires) == (identity.PASSED, UNIX + 600)
    profile = visitor.find(opened.credential)
    assert profile.web_member == SUB
    assert (profile.language, profile.bot_id) == ("en", WEB.bot_key)
    assert json.loads(redis.values[_valid_key(opened.credential)]) == {"exp": UNIX + 600, "verified_at": UNIX}
    assert redis.ttls[_valid_key(opened.credential)] == 600
    assert f"chat:web-identity-used:demo:{CHANNEL}:{_digest(JTI)}" in redis.values
    assert list(fake.values) == [_record_key(visitor.visitor_id(opened.credential))]


def test_an_anonymous_conversation_has_no_member(redis, records):
    assert visitor.find(_anonymous()).web_member is None


@pytest.mark.parametrize(
    "token", [sign(claims(aud="acuven-workbench")), sign(key=OTHER_KEY), "", None], ids=["aud", "key", "empty", "none"]
)
def test_a_token_that_does_not_pass_opens_nothing(connection, redis, records, token):
    _, fake = records

    assert _open(connection, token).outcome == identity.REJECTED
    assert fake.values == {} and redis.values == {}


def test_a_token_used_before_opens_nothing(connection, redis, records):
    _, fake = records
    first = _open(connection, sign())

    assert _open(connection, sign()).outcome == identity.REJECTED
    assert list(fake.values) == [_record_key(visitor.visitor_id(first.credential))]


def test_until_when_not_written_leaves_no_record_and_is_unavailable(connection, redis, records):
    store, fake = records
    redis.refused = "chat:web-identity:"

    opened = _open(connection, sign())

    assert (opened.outcome, opened.credential) == (identity.UNAVAILABLE, None)
    assert fake.values == {} and store._memory == {}
    assert list(redis.values) == [f"chat:web-identity-used:demo:{CHANNEL}:{_digest(JTI)}"]


def test_a_record_the_store_cannot_take_is_unavailable(connection, redis, records):
    store, fake = records
    fake.fail = True

    assert _open(connection, sign()).outcome == identity.UNAVAILABLE
    assert store._memory == {}
    assert not [key for key in redis.values if key.startswith("chat:web-identity:")]


def test_without_redis_no_members_conversation_is_opened(connection, monkeypatch, records):
    store, _ = records
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: pytest.fail("connected without a url"))
    with patch.object(settings, "redis_url", ""):
        assert _open(connection, sign()).outcome == identity.UNAVAILABLE
    assert store._memory == {}
    identity.reset()


def test_a_conversation_is_opened_only_on_the_channel_being_served(connection, redis, records):
    with pytest.raises(ValueError):
        identity.open_member(
            connection, channel_id=OTHER_CHANNEL, token=sign(), language="en", bot_id=None, unix_now=UNIX
        )
    with pytest.raises(ValueError):
        identity.renew(connection, channel_id=OTHER_CHANNEL, credential=_anonymous(), token="", unix_now=UNIX)


# renewing


def test_the_same_members_token_renews_and_until_when_is_replaced(connection, redis, records):
    _, fake = records
    credential = _open(connection, sign()).credential
    filed = dict(fake.values)

    later = sign(claims(iat=UNIX + 300, exp=UNIX + 900, jti=OTHER_JTI), key=PREVIOUS_KEY)
    assert _renew(connection, credential, later, at=UNIX + 300) == identity.PASSED

    assert json.loads(redis.values[_valid_key(credential)]) == {"exp": UNIX + 900, "verified_at": UNIX + 300}
    assert redis.ttls[_valid_key(credential)] == 600
    # The record is not written: whose it is stays as it was opened.
    assert fake.values == filed
    assert visitor.find(credential).web_member == SUB
    # A renewed token is used.
    assert _renew(connection, credential, later, at=UNIX + 301) == identity.REJECTED


def test_a_members_conversation_expired_is_renewed_by_the_same_member(connection, redis, records):
    credential = _open(connection, sign(claims(exp=UNIX + 60))).credential
    del redis.values[_valid_key(credential)]
    assert _who(credential, at=UNIX + 30).kind == identity.EXPIRED

    renewed = sign(claims(iat=UNIX + 100, exp=UNIX + 700, jti=OTHER_JTI))
    assert _renew(connection, credential, renewed, at=UNIX + 100) == identity.PASSED
    assert _who(credential, at=UNIX + 100).kind == identity.MEMBER


def test_another_members_token_is_not_this_member_and_still_opens_a_conversation(connection, redis, records):
    credential = _open(connection, sign()).credential
    valid = redis.values[_valid_key(credential)]
    another = sign(claims(sub=OTHER_SUB, jti=OTHER_JTI))

    assert _renew(connection, credential, another) == identity.NOT_THIS_MEMBER

    assert f"chat:web-identity-used:demo:{CHANNEL}:{_digest(OTHER_JTI)}" not in redis.values
    assert redis.values[_valid_key(credential)] == valid
    assert visitor.find(credential).web_member == SUB
    opened = _open(connection, another)
    assert opened.outcome == identity.PASSED
    assert visitor.find(opened.credential).web_member == OTHER_SUB


def test_a_members_token_for_an_anonymous_conversation_is_not_this_member(connection, redis, records):
    credential = _anonymous()

    assert _renew(connection, credential, sign()) == identity.NOT_THIS_MEMBER

    assert redis.values == {}
    assert visitor.find(credential).web_member is None
    assert _open(connection, sign()).outcome == identity.PASSED


@pytest.mark.parametrize("empty", ["", None], ids=["empty", "none"])
def test_an_empty_token_is_nobody_signed_in(connection, redis, records, empty):
    anonymous = _anonymous()
    member = _open(connection, sign()).credential

    assert _renew(connection, anonymous, empty) == identity.PASSED
    assert _renew(connection, member, empty) == identity.NOT_THIS_MEMBER
    assert visitor.find(member).web_member == SUB


def test_a_conversation_not_there_is_gone(connection, redis, records):
    ended = _open(connection, sign()).credential
    visitor.end(ended)

    for credential in (ended, visitor.new_credential(), "not-a-credential"):
        assert _renew(connection, credential, sign(claims(jti=OTHER_JTI))) == identity.GONE
    assert f"chat:web-identity-used:demo:{CHANNEL}:{_digest(OTHER_JTI)}" not in redis.values


def test_a_record_whose_member_cannot_be_read_is_gone_not_anonymous(connection, redis, records):
    _, fake = records
    credential = visitor.new_credential()
    filed_as = visitor.visitor_id(credential)
    fake.values[_record_key(filed_as)] = json.dumps({"key_id": filed_as, "language": "en", "web_member": 42})

    assert _renew(connection, credential, "") == identity.GONE
    assert _renew(connection, credential, sign()) == identity.GONE


def test_a_record_the_store_cannot_read_is_unavailable(connection, redis, records):
    _, fake = records
    credential = _open(connection, sign()).credential
    fake.fail = True

    assert _renew(connection, credential, sign(claims(jti=OTHER_JTI))) == identity.UNAVAILABLE
    assert f"chat:web-identity-used:demo:{CHANNEL}:{_digest(OTHER_JTI)}" not in redis.values


def test_a_renewal_whose_token_does_not_pass_changes_nothing(connection, redis, records):
    credential = _open(connection, sign()).credential
    valid = redis.values[_valid_key(credential)]

    assert _renew(connection, credential, sign(claims(aud="acuven-workbench", jti=OTHER_JTI))) == identity.REJECTED
    assert redis.values[_valid_key(credential)] == valid


def test_a_renewal_whose_until_when_is_not_written_is_unavailable(connection, redis, records):
    credential = _open(connection, sign()).credential
    redis.refused = "chat:web-identity:"

    assert _renew(connection, credential, sign(claims(exp=UNIX + 300, jti=OTHER_JTI))) == identity.UNAVAILABLE
    assert json.loads(redis.values[_valid_key(credential)])["exp"] == UNIX + 600


# who it is now


def test_an_anonymous_conversation_is_anonymous_without_asking_redis(redis, records):
    credential = _anonymous()
    redis.broken = True

    now = _who(credential)

    assert (now.kind, now.member, now.verified_at, now.seconds_left) == (identity.ANONYMOUS, None, None, None)
    assert redis.reads == 0


def test_a_members_conversation_is_the_member_with_when_and_seconds_left(connection, redis, records):
    credential = _open(connection, sign()).credential

    now = _who(credential, at=UNIX + 10)
    assert (now.kind, now.member, now.verified_at, now.seconds_left) == (identity.MEMBER, SUB, UNIX, 590)
    assert _who(credential, at=UNIX + 599.5).seconds_left == 1


def test_until_when_gone_or_past_is_expired(connection, redis, records):
    credential = _open(connection, sign()).credential

    assert _who(credential, at=UNIX + 600).kind == identity.EXPIRED
    del redis.values[_valid_key(credential)]
    now = _who(credential)
    assert (now.kind, now.member) == (identity.EXPIRED, None)


@pytest.mark.parametrize(
    "written",
    [
        "not json",
        "[]",
        json.dumps({"exp": UNIX + 600}),
        json.dumps({"verified_at": UNIX}),
        json.dumps({"exp": str(UNIX + 600), "verified_at": UNIX}),
        json.dumps({"exp": float(UNIX + 600), "verified_at": UNIX}),
        json.dumps({"exp": True, "verified_at": UNIX}),
        json.dumps({"exp": UNIX + 600, "verified_at": "now"}),
        json.dumps({"exp": UNIX + 600, "verified_at": True}),
        '{"exp": 1797000600, "verified_at": NaN}',
    ],
    ids=["text", "a list", "no verified-at", "no exp", "exp-string", "exp-float", "exp-bool", "verified-string",
         "verified-bool", "verified-nan"],
)
def test_until_when_not_readable_is_expired_not_valid(connection, redis, records, written):
    credential = _open(connection, sign()).credential
    redis.values[_valid_key(credential)] = written

    assert _who(credential).kind == identity.EXPIRED


def test_redis_not_answering_is_unavailable_not_expired_or_valid(connection, redis, records, caplog):
    caplog.set_level(logging.DEBUG)
    credential = _open(connection, sign()).credential
    redis.broken = True

    now = _who(credential)

    assert (now.kind, now.member, now.seconds_left) == (identity.UNAVAILABLE, None, None)
    [line] = [record for record in caplog.records if record.name == identity.__name__]
    assert line.levelno == logging.ERROR
    redis.broken = False
    assert _who(credential).kind == identity.MEMBER


def test_without_redis_who_a_member_is_is_unavailable(connection, redis, records):
    credential = _open(connection, sign()).credential
    profile = visitor.find(credential)
    identity.reset()
    with patch.object(settings, "redis_url", ""):
        assert identity.who(profile, channel_id=CHANNEL, unix_now=UNIX).kind == identity.UNAVAILABLE


def test_until_when_is_the_channels_own(connection, redis, records):
    profile = visitor.find(_open(connection, sign()).credential)

    assert identity.who(profile, channel_id=OTHER_CHANNEL, unix_now=UNIX).kind == identity.EXPIRED


@pytest.mark.parametrize("profile", [None, us.UserProfile(key_id="60111222333", web_member=SUB)], ids=["none", "phone"])
def test_who_is_asked_only_of_a_visitors_record(redis, profile):
    with pytest.raises(TypeError):
        identity.who(profile, channel_id=CHANNEL, unix_now=UNIX)


# the member stays as it was opened


def test_a_turn_written_back_and_a_language_changed_keep_the_member(connection, redis, records):
    """As app.services.webchat_turn writes a sentence back: the record read, spoken in, saved over itself."""
    store, _ = records
    credential = _open(connection, sign()).credential

    profile = visitor.find(credential)
    language.remember(profile, "有没有电饭锅")
    profile.add_message("user", "有没有电饭锅")
    profile.add_message("assistant", "有的。")
    profile.web_last = us.WebLast(message_id="m-1", reply="有的。")
    assert store.save(profile, only_if_present=True) is True

    again = visitor.find(credential)
    assert (again.language, len(again.history), again.web_member) == ("zh", 2, SUB)
    assert _renew(connection, credential, sign(claims(jti=OTHER_JTI))) == identity.PASSED
    assert visitor.find(credential).web_member == SUB


def test_an_anonymous_turn_written_back_stays_anonymous(redis, records):
    store, _ = records
    credential = _anonymous()

    profile = visitor.find(credential)
    language.remember(profile, "ada barang ini tak")
    profile.add_message("user", "ada barang ini tak")
    store.save(profile, only_if_present=True)

    again = visitor.find(credential)
    assert (again.language, again.web_member) == ("ms", None)


# nothing in clear


def test_the_member_and_credential_are_in_no_log_error_or_repr(connection, redis, records, caplog):
    caplog.set_level(logging.DEBUG)
    opened = _open(connection, sign())
    profile = visitor.find(opened.credential)
    _renew(connection, opened.credential, sign(claims(sub=OTHER_SUB, jti=OTHER_JTI)))
    _renew(connection, opened.credential, "")
    now = _who(opened.credential)
    redis.broken = True
    _who(opened.credential)
    _renew(connection, opened.credential, sign(claims(jti="jti-third-fake")))
    redis.broken = False
    redis.refused = "chat:web-identity:"
    _open(connection, sign(claims(jti="jti-fourth-fake")))

    with pytest.raises(ValueError) as refused:
        visitor.start(language="en", bot_id=None, member="has space " + SUB)

    shown = " ".join([caplog.text, repr(opened), str(opened), repr(now), str(now), repr(profile), str(refused.value)])
    for secret in (SUB, OTHER_SUB, opened.credential, GOOD, JTI, OTHER_JTI):
        assert secret not in shown


# -- against the migrated database ----------------------------------------------------------


VAULT_KEY = base64.b64encode(bytes([7]) * 32).decode()


def _seed(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


@pytest.fixture
def engine(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    with patch.multiple(settings, chatbot_secrets_key=VAULT_KEY, chatbot_secrets_key_previous=""):
        engine = db.engine_from_url(mysql_url, feature="the web identity tests")
        yield mysql_url, engine
        engine.dispose()


def _web_channel(url, slug, site_key) -> int:
    tenant = _seed(url, "tenant", tenant_row(slug))
    bot = _seed(url, "bot", bot_row(tenant))
    return _seed(url, "channel", web_row(tenant, bot, site_key=site_key))


def _generate(engine, site_key) -> str:
    with engine.begin() as connection:
        return channel_identity.generate_identity_key(connection, actor="kelvin", site_key=site_key).secret


def _checked(engine, channel_id, token):
    with engine.begin() as connection:
        return identity.check_token(connection, channel_id=channel_id, token=token, unix_now=UNIX)


@pytest.mark.integration
def test_the_keys_and_site_key_are_read_from_the_database_now(engine):
    url, engine = engine
    web = _web_channel(url, "acuven", SITE_KEY)
    other = _web_channel(url, "other-shop", OTHER_SITE_KEY)

    # Neither channel has a key yet: no token passes, whatever signed it.
    assert not _checked(engine, web, sign(key=CURRENT_KEY)).passed

    previous = _generate(engine, SITE_KEY)
    current = _generate(engine, SITE_KEY)
    assert not _checked(engine, other, sign(claims(iss=OTHER_SITE_KEY), key=previous)).passed
    other_key = _generate(engine, OTHER_SITE_KEY)

    for key in (current, previous):
        checked = _checked(engine, web, sign(key=key))
        assert (checked.outcome, checked.subject, checked.jti) == (identity.PASSED, SUB, JTI)
    # The other channel's key, with this channel's site_key or its own.
    assert not _checked(engine, web, sign(key=other_key)).passed
    assert not _checked(engine, web, sign(claims(iss=OTHER_SITE_KEY), key=other_key)).passed
    assert _checked(engine, other, sign(claims(iss=OTHER_SITE_KEY), key=other_key)).passed
    # This channel's token on the other channel.
    assert not _checked(engine, other, sign(key=current)).passed


@pytest.mark.integration
def test_a_revoked_key_passes_no_token_from_then_on(engine):
    url, engine = engine
    web = _web_channel(url, "acuven", SITE_KEY)
    previous = _generate(engine, SITE_KEY)
    current = _generate(engine, SITE_KEY)

    with engine.begin() as connection:
        channel_identity.revoke_identity_key(connection, actor="kelvin", site_key=SITE_KEY, which="previous")
    assert not _checked(engine, web, sign(key=previous)).passed
    assert _checked(engine, web, sign(key=current)).passed

    with engine.begin() as connection:
        channel_identity.revoke_identity_key(connection, actor="kelvin", site_key=SITE_KEY, which="current")
    assert not _checked(engine, web, sign(key=current)).passed
