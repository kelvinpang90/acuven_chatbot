"""Checking a member token a website signed, and recording its `jti` as used (CHAT-TASK-192).

DESIGN_INTEGRATION.md 5.1 point 3 and 15.12; SUPPORT_CONTRACT_V1.md 6.1.
The first half of the module: whose a conversation is, opening and renewing a
member's, is CHAT-TASK-193's. Nothing but the tests calls this yet.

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

The caller gives the Unix moment the claims are compared with; no clock is
read. No token, `jti`, member or key goes into a log, an exception's message
or an object's repr.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.config import settings
from app.integrations import channel_identity
from app.services import hs256

logger = logging.getLogger(__name__)

# What checking a token, and recording its `jti`, answer.
PASSED = "passed"
REJECTED = "rejected"
UNAVAILABLE = "unavailable"

AUDIENCE = "acuven-chatbot"
MAX_TOKEN_LENGTH = 4096
# How far `iat` may be past now, and how long a token may live.
CLOCK_SKEW_SECONDS = 30
MAX_LIFETIME_SECONDS = 600
# How long the recorded `jti` outlives the token.
KEY_GRACE_SECONDS = 30

# chat:web-identity-used:{instance}:{channel id}:{SHA-256 of the jti}
USED_PREFIX = "chat:web-identity-used:"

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
