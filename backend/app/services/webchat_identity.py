"""A web chat conversation's member: their token checked, and whose the conversation is (CHAT-TASK-192, 193).

DESIGN_INTEGRATION.md 5.1 point 3, 5.2 and 15.12; SUPPORT_CONTRACT_V1.md 6.1.
CHAT-TASK-192 checks a token and records its `jti`; CHAT-TASK-193 opens a
member's conversation, renews it and says whose one is now. Nothing but the
tests calls this yet.

Checking and recording are two functions because renewing looks first at
whether the conversation is this member's, and records the `jti` only then.

A token is checked, in order:

- text of at most 4,096 characters;
- the channel's identity keys, read now by
  app.integrations.channel_identity, the current one and the previous one
  both tried; a channel with none, or no web chat channel, passes no token;
- its shape, `alg` and signature, by app.services.hs256;
- `iss` exactly the channel's `site_key`, `aud` exactly the string
  `acuven-chatbot` (a list is refused);
- `sub` and `jti` 1 to 128 visible ASCII characters (0x21 to 0x7E);
- `iat` and `exp` integers (a boolean is none), `exp` after `iat` by 1 to
  600 seconds, `iat` no later than 30 seconds past now, `exp` after now.

Any of these not met is the one answer `REJECTED`, never which, and the log
line says only that a token did not pass and the channel's id. The database
failing, or a key the vault cannot open, is `UNAVAILABLE`, logged as an error
with the exception's type alone.

A `jti` is recorded with SET NX under
`chat:web-identity-used:{instance}:{channel id}:{SHA-256 of the jti}`, kept
until the token expires and 30 seconds more, rounded up to the second. Found
there already is `REJECTED`; Redis not configured, not reachable or not
answering is `UNAVAILABLE`, with no falling back to memory, which another
process or a restart would not see. A second to connect, a second to answer,
as app.workbench.crm_login's.

A conversation from start to end is one member's, or nobody's (5.2): whose is
the visitor's record's `web_member`, written once when it is opened
(app.services.webchat_visitor.start) and changed nowhere after. Until when is
under `chat:web-identity:{instance}:{channel id}:{visitor id}`, the token's
`exp` and the moment it was checked, gone at `exp`. That key gone or not
readable is expired; Redis not answering, or not configured, is unavailable,
never expired and never valid. Neither falls back to memory.

- Opening a member's conversation checks the token, records its `jti`, files
  the record and writes until when; until when not written, the record is
  deleted again and the answer is UNAVAILABLE.
- Renewing reads the record first, then checks the token. Another member's
  token, or a member's for an anonymous conversation, is NOT_THIS_MEMBER and
  its `jti` is not recorded, so the token can still open a new conversation.
  An empty token is "nobody signed in": an anonymous conversation's PASSED, a
  member's NOT_THIS_MEMBER. A record not there is GONE.
- Who a conversation is now is ANONYMOUS, MEMBER, EXPIRED or UNAVAILABLE, of a
  record the caller has read; one not there is the caller's to answer GONE.

The record is filed under the turn's channel, as the user store does: opening
and renewing must be in `resolve.serving(...)` the token's channel.

The caller gives the Unix moment the claims are compared with; no clock is
read. No token, `jti`, member, credential or key goes into a log, an
exception's message or an object's repr.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.config import settings
from app.integrations import channel_identity
from app.services import hs256, user_store, webchat_visitor
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# What checking a token, and recording its `jti`, answer.
PASSED = "passed"
REJECTED = "rejected"
UNAVAILABLE = "unavailable"
# And what opening and renewing answer besides.
NOT_THIS_MEMBER = "not_this_member"
GONE = "gone"

# Who a conversation is now, with UNAVAILABLE.
ANONYMOUS = "anonymous"
MEMBER = "member"
EXPIRED = "expired"

AUDIENCE = "acuven-chatbot"
MAX_TOKEN_LENGTH = 4096
# How far `iat` may be past now, and how long a token may live.
CLOCK_SKEW_SECONDS = 30
MAX_LIFETIME_SECONDS = 600
# How long the recorded `jti` outlives the token.
KEY_GRACE_SECONDS = 30

# chat:web-identity-used:{instance}:{channel id}:{SHA-256 of the jti}
USED_PREFIX = "chat:web-identity-used:"
# chat:web-identity:{instance}:{channel id}:{visitor id}
VALID_PREFIX = "chat:web-identity:"

CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0

_VISIBLE = re.compile(r"[\x21-\x7e]{1,128}")

_SITE_KEY = sa.select(channel_identity.CHANNEL.c.site_key)


class Checked:
    """What checking a token came to: `outcome` one of PASSED, REJECTED and UNAVAILABLE.

    Passed, the channel, the member (`sub`), the token's `jti`, its `iat` and
    its `exp`. Its repr names only the outcome, the channel and the expiry.
    """

    __slots__ = ("outcome", "channel_id", "subject", "jti", "issued", "expires")

    def __init__(
        self,
        outcome: str,
        channel_id: int,
        *,
        subject: str | None = None,
        jti: str | None = None,
        issued: int | None = None,
        expires: int | None = None,
    ):
        self.outcome = outcome
        self.channel_id = channel_id
        self.subject = subject
        self.jti = jti
        self.issued = issued
        self.expires = expires

    @property
    def passed(self) -> bool:
        return self.outcome == PASSED

    def __repr__(self) -> str:
        return (
            f"Checked(outcome={self.outcome!r}, channel_id={self.channel_id!r}, "
            f"expires={self.expires!r}, <rest hidden>)"
        )


def _whole(value: object) -> bool:
    """A JSON integer; bool is an int to Python, and true is none."""
    return isinstance(value, int) and not isinstance(value, bool)


def _visible(value: object) -> bool:
    return isinstance(value, str) and _VISIBLE.fullmatch(value) is not None


def _unix(at: object) -> int | float:
    if isinstance(at, bool) or not isinstance(at, (int, float)) or (isinstance(at, float) and not math.isfinite(at)):
        raise TypeError("the Unix moment must be a finite number of seconds")
    return at


def _channel_id(channel_id: object) -> int:
    if not _whole(channel_id) or channel_id < 1:
        raise TypeError("the channel id must be a positive integer")
    return channel_id


def _rejected(channel_id: int) -> Checked:
    logger.info("web identity: a token did not pass, channel %s", channel_id)
    return Checked(REJECTED, channel_id)


def _right(claims: dict, site_key: str, unix_now: int | float) -> bool:
    issued, expires = claims.get("iat"), claims.get("exp")
    return (
        isinstance(claims.get("iss"), str)
        and claims["iss"] == site_key
        and isinstance(claims.get("aud"), str)
        and claims["aud"] == AUDIENCE
        and _visible(claims.get("sub"))
        and _visible(claims.get("jti"))
        and _whole(issued)
        and _whole(expires)
        and 1 <= expires - issued <= MAX_LIFETIME_SECONDS
        and issued <= unix_now + CLOCK_SKEW_SECONDS
        and expires > unix_now
    )


def check_token(connection: Connection, *, channel_id: int, token: object, unix_now: int | float) -> Checked:
    """What `token` comes to for the web chat channel at the Unix moment `unix_now`; its `jti` not recorded.

    The channel's keys and `site_key` are read on `connection`, in the
    caller's transaction. Never raises for the token.
    """
    channel_id = _channel_id(channel_id)
    unix_now = _unix(unix_now)
    if not isinstance(token, str) or len(token) > MAX_TOKEN_LENGTH:
        return _rejected(channel_id)
    try:
        keys = channel_identity.identity_keys(connection, channel_id).keys
        site_key = connection.execute(_SITE_KEY.where(channel_identity.CHANNEL.c.id == channel_id)).scalar()
    except channel_identity.service.NotFound:
        return _rejected(channel_id)
    except (sa.exc.SQLAlchemyError, channel_identity.KeyUnreadable) as error:
        # The type alone: a statement's message would carry its parameters.
        logger.error("web identity: could not read the keys of channel %s (%s)", channel_id, type(error).__name__)
        return Checked(UNAVAILABLE, channel_id)
    if not keys or not isinstance(site_key, str):
        return _rejected(channel_id)
    claims = hs256.signed_claims(token, hs256.usable_keys(keys))
    if claims is None or not _right(claims, site_key, unix_now):
        return _rejected(channel_id)
    return Checked(
        PASSED,
        channel_id,
        subject=claims["sub"],
        jti=claims["jti"],
        issued=claims["iat"],
        expires=claims["exp"],
    )


# -- recording the jti ---------------------------------------------------------------


def _default_client(url: str):
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


# Swapped out by tests, so they need no Redis.
_client_factory = _default_client
_client = None


def _redis():
    global _client
    if not settings.redis_url:
        raise RuntimeError("REDIS_URL is empty")
    if _client is None:
        _client = _client_factory(settings.redis_url)
    return _client


def reset() -> None:
    """Forget the connection. Tests."""
    global _client
    _client = None


def used_key(channel_id: int, jti: str) -> str:
    """Where a recorded `jti` is kept: its SHA-256, never the `jti` itself."""
    digest = hashlib.sha256(jti.encode("utf-8")).hexdigest()
    return f"{USED_PREFIX}{settings.chatbot_env}:{channel_id}:{digest}"


def key_seconds(expires: int, unix_now: int | float) -> int:
    """How long the recorded `jti` is kept: until the token expires and 30 seconds more, rounded up."""
    return math.ceil(expires - unix_now) + KEY_GRACE_SECONDS


def record_jti(checked: Checked, *, unix_now: int | float) -> str:
    """Record a passed token's `jti` as used: PASSED, REJECTED when used before, or UNAVAILABLE.

    A token that has expired since it was checked is REJECTED, not recorded.
    """
    global _client
    if not isinstance(checked, Checked) or not checked.passed:
        raise ValueError("only a token that passed has its jti recorded")
    unix_now = _unix(unix_now)
    if checked.expires <= unix_now:
        _rejected(checked.channel_id)
        return REJECTED
    key = used_key(checked.channel_id, checked.jti)
    try:
        if _redis().set(key, "1", nx=True, ex=key_seconds(checked.expires, unix_now)):
            return PASSED
    except Exception as error:  # noqa: BLE001 - any failure is unavailable; its message is not passed on
        _client = None
        # The type alone: the key holds the jti's digest, and a message could hold more.
        logger.error(
            "web identity: could not record a jti in Redis, channel %s (%s)", checked.channel_id, type(error).__name__
        )
        return UNAVAILABLE
    _rejected(checked.channel_id)
    return REJECTED


# -- until when -------------------------------------------------------------------------------


def valid_key(channel_id: int, visitor_id: str) -> str:
    """Where until when a member's conversation is kept: under the visitor's id, never the credential."""
    return f"{VALID_PREFIX}{settings.chatbot_env}:{channel_id}:{visitor_id}"


def _redis_failed(doing: str, channel_id: int, error: Exception) -> None:
    global _client
    _client = None
    # The type alone: a message could hold the key, and the key the visitor's id.
    logger.error("web identity: could not %s in Redis, channel %s (%s)", doing, channel_id, type(error).__name__)


def _write_valid(checked: Checked, visitor_id: str, unix_now: int | float) -> bool:
    """Write until when the conversation is the token's member's: its `exp` and `unix_now`, gone at `exp`."""
    value = json.dumps({"exp": checked.expires, "verified_at": unix_now})
    try:
        _redis().set(valid_key(checked.channel_id, visitor_id), value, ex=math.ceil(checked.expires - unix_now))
    except Exception as error:  # noqa: BLE001 - any failure is unavailable; its message is not passed on
        _redis_failed("write a conversation's expiry", checked.channel_id, error)
        return False
    return True


def _valid(raw: object, unix_now: int | float) -> tuple[int, int | float] | None:
    """The `exp` and `verified_at` written, or None for none, one not readable, or one past."""
    if not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    expires, verified = data.get("exp"), data.get("verified_at")
    if not _whole(expires) or isinstance(verified, bool) or not isinstance(verified, (int, float)):
        return None
    if not math.isfinite(verified) or expires <= unix_now:
        return None
    return expires, verified


def _filed_on(channel_id: int) -> None:
    """The record is filed under the turn's channel; the token must be that channel's."""
    if resolve.filing_channel().id != channel_id:
        raise ValueError("the conversation is filed under another channel than the token's")


# -- opening, renewing, and who it is now ----------------------------------------------------


class Opened:
    """What opening a member's conversation came to: `outcome` one of PASSED, REJECTED and UNAVAILABLE.

    Passed, the new conversation's credential and until when it is the
    member's. Its repr names only the outcome and the expiry.
    """

    __slots__ = ("outcome", "credential", "expires")

    def __init__(self, outcome: str, *, credential: str | None = None, expires: int | None = None):
        self.outcome = outcome
        self.credential = credential
        self.expires = expires

    def __repr__(self) -> str:
        return f"Opened(outcome={self.outcome!r}, expires={self.expires!r}, <rest hidden>)"


def open_member(
    connection: Connection,
    *,
    channel_id: int,
    token: object,
    language: str,
    bot_id: str | None,
    unix_now: int | float,
) -> Opened:
    """Open a conversation for the member of `token`, the web chat channel's, at `unix_now`.

    The token checked and its `jti` recorded, a record is filed with the
    member on it and until when written. Until when not written, the record
    is deleted again: UNAVAILABLE, and no record is left where it can be.
    """
    channel_id = _channel_id(channel_id)
    _filed_on(channel_id)
    checked = check_token(connection, channel_id=channel_id, token=token, unix_now=unix_now)
    if not checked.passed:
        return Opened(checked.outcome)
    recorded = record_jti(checked, unix_now=unix_now)
    if recorded != PASSED:
        return Opened(recorded)
    try:
        credential = webchat_visitor.start(language=language, bot_id=bot_id, member=checked.subject)
    except webchat_visitor.VisitorUnavailable:
        return Opened(UNAVAILABLE)
    if not _write_valid(checked, webchat_visitor.visitor_id(credential), unix_now):
        try:
            webchat_visitor.end(credential)
        except webchat_visitor.VisitorUnavailable:
            # Left behind, it has no until when, and is expired to whoever reads it.
            pass
        return Opened(UNAVAILABLE)
    return Opened(PASSED, credential=credential, expires=checked.expires)


def renew(
    connection: Connection, *, channel_id: int, credential: object, token: object, unix_now: int | float
) -> str:
    """Renew the credential's conversation with `token`: PASSED, REJECTED, NOT_THIS_MEMBER, GONE or UNAVAILABLE.

    The record is read before the token is checked, and the `jti` recorded
    only for the conversation's own member, whose until when is then
    replaced. An empty token (None or "") is nobody signed in.
    """
    channel_id = _channel_id(channel_id)
    unix_now = _unix(unix_now)
    _filed_on(channel_id)
    try:
        profile = webchat_visitor.find(credential)
    except webchat_visitor.VisitorUnavailable:
        return UNAVAILABLE
    if profile is None:
        return GONE
    if token is None or token == "":
        return PASSED if profile.web_member is None else NOT_THIS_MEMBER
    checked = check_token(connection, channel_id=channel_id, token=token, unix_now=unix_now)
    if not checked.passed:
        return checked.outcome
    if profile.web_member is None or profile.web_member != checked.subject:
        return NOT_THIS_MEMBER
    recorded = record_jti(checked, unix_now=unix_now)
    if recorded != PASSED:
        return recorded
    return PASSED if _write_valid(checked, profile.key_id, unix_now) else UNAVAILABLE


class Now:
    """Who a conversation is now: `kind` one of ANONYMOUS, MEMBER, EXPIRED and UNAVAILABLE.

    A member's, the member, the Unix moment their token was checked and the
    whole seconds left, rounded up. Its repr names neither the member nor
    the conversation.
    """

    __slots__ = ("kind", "member", "verified_at", "seconds_left")

    def __init__(
        self,
        kind: str,
        *,
        member: str | None = None,
        verified_at: int | float | None = None,
        seconds_left: int | None = None,
    ):
        self.kind = kind
        self.member = member
        self.verified_at = verified_at
        self.seconds_left = seconds_left

    def __repr__(self) -> str:
        return (
            f"Now(kind={self.kind!r}, verified_at={self.verified_at!r}, "
            f"seconds_left={self.seconds_left!r}, <member hidden>)"
        )


def who(profile: user_store.UserProfile, *, channel_id: int, unix_now: int | float) -> Now:
    """Who the conversation of `profile`, a record the caller has read, is at `unix_now`.

    An anonymous one is ANONYMOUS without Redis being asked. A member's is
    MEMBER while until when is there, readable and later than now; EXPIRED
    when it is not; UNAVAILABLE when Redis cannot say, which is neither.
    """
    if not isinstance(profile, user_store.UserProfile) or not user_store.is_web_visitor(profile.key_id):
        raise TypeError("only a web chat visitor's record has a member")
    channel_id = _channel_id(channel_id)
    unix_now = _unix(unix_now)
    if profile.web_member is None:
        return Now(ANONYMOUS)
    try:
        raw = _redis().get(valid_key(channel_id, profile.key_id))
    except Exception as error:  # noqa: BLE001 - any failure is unavailable; its message is not passed on
        _redis_failed("read a conversation's expiry", channel_id, error)
        return Now(UNAVAILABLE)
    valid = _valid(raw, unix_now)
    if valid is None:
        return Now(EXPIRED)
    expires, verified = valid
    return Now(MEMBER, member=profile.web_member, verified_at=verified, seconds_left=math.ceil(expires - unix_now))
