"""Logging in to the workbench with a one-time token the CRM signed (CHAT-TASK-096).

DESIGN_CRM_LINK.md L-7, L-8 and section 6.2, steps 2, 4, 5 and 6: the token
checked, its id taken so it is used once, and a session made. The endpoint
and the two settings are CHAT-TASK-097's, so the keys are given by the
caller: one or two, an empty one not counting; with none, no token is ever
right.

The token is an HS256 JWT, checked here with the standard library alone:
exactly three segments, each unpadded base64url in its one spelling; the
header and the claims JSON objects; the header's `alg` exactly `HS256`, its
other members (`kid`, `typ`) not looked at. The signature is checked with
every key, each the UTF-8 bytes of its text, by `hmac.compare_digest`, and
only a right one has its claims looked at:

- `iss` exactly `crm`; `aud` exactly the string `acuven-workbench`;
- `sub` and `jti` 1 to 64 visible ASCII characters (0x21 to 0x7E, no space);
- `ten` a slug `sessions.normalize_slug` takes;
- `iat` and `exp` integers (a boolean is none);
- `conv` only says which conversation to open, so it refuses nothing: a
  string of 1 to 19 ASCII digits not starting with 0, as the CRM sends it,
  or a positive JSON integer, either no more than BIGINT's largest, is the
  conversation's id; anything else, null or missing is none;
- `iat` no later than 30 seconds past now; `exp` after `iat` by more than 0
  and at most 60 seconds; `exp` after now.

The claims' moments are Unix seconds, and the caller gives the Unix moment
they are compared with beside the local moment the login record and the
session are written at, as app.workbench.sessions has them; no clock is read.

In order, one row of workbench_login_attempt written whatever happens, its
source digest as sessions computes it, and the windows and limits sessions'
own:

1. In a first transaction: the source's failures at the limit is `locked`.
   A token of the wrong shape or signature is a `crm_token_invalid` whose
   username digest is the empty string. Signed right, the username digest is
   sessions' throttle key of the slug `ten` and the username `crm:` and
   `sub` (either not text counted as empty), and its failures at the limit
   are `locked`. A claim missing or wrong is a `crm_token_invalid`; every
   claim right but `exp` not after now, a `crm_token_expired`, which counts
   towards no lock (a person clicked too slowly). A password login's
   username digest is of a username nobody checked, so one tried as `crm:`
   and someone's id runs up that person's count from that source: at worst
   locking them out there, as the source's own count could.
2. The token's id taken, once, outside any transaction: a Redis key by `ten`
   and `jti`, SET NX, expiring when the token does plus 30 seconds, rounded
   up to the second. A key already there is a `crm_token_reused`; Redis
   failing or not configured refuses, as a `crm_token_invalid`, and logs one
   error line. That counts towards the lock as any failure does: while Redis
   is down no one gets in from the CRM, and clicking 30 times locks out the
   source's password logins too for up to 60 minutes. Accepted.
3. In a last transaction, the lock not judged again: a tenant not there or
   closed, one with no channel linked to the CRM (a disabled channel counts),
   or no account bound to (tenant, `sub`), is a `crm_user_unlinked`; the
   account's row is locked, and one disabled or past its expiry is a
   `disabled`; otherwise a session is made as sessions.login makes one (12
   hours, never longer), its CRM user the locked row's `crm_user_ref`, and
   the login is a `success`. A suspended tenant is
   logged in to, as by password. The outcome of step 2 is recorded here too.

Run side by side, logins may each get one past a limit, as sessions accepts.
A deadlock runs the last transaction again with step 2's outcome, so a token
is never found used by its own login. A token whose id was taken and whose
last transaction then failed is spent: the person clicks again in the CRM.
The login record names the tenant and account found, and neither for a
login refused before step 3.

The caller learns only what sessions.login tells: logged in, locked out or
failed, never which failure; logged in, the session, its token and the
conversation `conv` names, if any.

No token, key, `jti` or `sub` goes into a log, an exception's message or an
object's repr. A database error is raised as sessions.SessionsUnavailable.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.config import settings
from app.workbench import sessions

logger = logging.getLogger(__name__)

ALGORITHM = "HS256"
ISSUER = "crm"
AUDIENCE = "acuven-workbench"
# The prefix of the username a CRM user's throttle key is computed with.
USERNAME_PREFIX = "crm:"
# How far `iat` may be past now, and how long a token may live (6.2 step 4).
CLOCK_SKEW_SECONDS = 30
MAX_LIFETIME_SECONDS = 60
# How long the taken id outlives the token.
KEY_GRACE_SECONDS = 30
# BIGINT's largest, and so the most digits a conversation's id has.
MAX_CONVERSATION_ID = 2**63 - 1

KEY_PREFIX = "chat:crm_login:"
# Redis is one hop away, and down it must cost a second, not a default
# multi-second timeout: the colleague is waiting on the sign-in.
CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0

# What the token's reading comes to.
UNSIGNED = "unsigned"  # the wrong shape, or no key's signature
INVALID = "invalid"  # signed, but a claim missing or wrong
EXPIRED = "expired"  # every claim right, but `exp` not after now
VALID = "valid"

# Taking the token's id: taken, used before, or Redis could not say.
TAKEN = "taken"
REUSED = "reused"
UNAVAILABLE = "unavailable"

_SEGMENT = re.compile(r"[A-Za-z0-9_-]*")
_VISIBLE = re.compile(r"[\x21-\x7e]{1,64}")
_CONVERSATION = re.compile(r"[1-9][0-9]{0,18}")

_TENANT = sa.text("SELECT id, status FROM tenant WHERE slug = :slug")
_LINKED = sa.text("SELECT 1 FROM channel WHERE tenant_id = :tenant_id AND crm_linked LIMIT 1")
_LOCK_ACCOUNT = sa.text(
    "SELECT id, tenant_id, username, temp_password_expires_at, role, expires_at, disabled_at, crm_user_ref"
    " FROM workbench_account WHERE tenant_id = :tenant_id AND crm_user_ref = :crm_user_ref FOR UPDATE"
)


# -- the token ---------------------------------------------------------------------


class TokenReading:
    """What a token comes to: `verdict` one of UNSIGNED, INVALID, EXPIRED and VALID.

    Signed right, `throttle_slug` and `throttle_username` for the throttle
    key; VALID or EXPIRED, the slug (lowercased), the CRM user, the token's
    id, its expiry and the conversation, if any. Its repr names only the
    verdict and the conversation.
    """

    __slots__ = (
        "verdict",
        "throttle_slug",
        "throttle_username",
        "slug",
        "subject",
        "jti",
        "expires",
        "conversation_id",
    )

    def __init__(
        self,
        verdict: str,
        *,
        throttle_slug: str = "",
        throttle_username: str = "",
        slug: str | None = None,
        subject: str | None = None,
        jti: str | None = None,
        expires: int | None = None,
        conversation_id: int | None = None,
    ):
        self.verdict = verdict
        self.throttle_slug = throttle_slug
        self.throttle_username = throttle_username
        self.slug = slug
        self.subject = subject
        self.jti = jti
        self.expires = expires
        self.conversation_id = conversation_id

    @property
    def signed(self) -> bool:
        return self.verdict != UNSIGNED

    def __repr__(self) -> str:
        return f"TokenReading(verdict={self.verdict!r}, conversation_id={self.conversation_id!r}, <rest hidden>)"


def usable_keys(keys: object) -> list[bytes]:
    """The keys given, as the UTF-8 bytes each is checked with; empty ones and anything not text left out.

    One that cannot be spelled in UTF-8 (a lone surrogate) is left out too,
    rather than raised on with a message quoting it.
    """
    if isinstance(keys, (str, bytes)):
        raise TypeError("the keys must be a sequence of strings, not one string")
    if not isinstance(keys, Iterable):
        raise TypeError("the keys must be a sequence of strings")
    usable = []
    for key in keys:
        if not isinstance(key, str) or not key:
            continue
        try:
            usable.append(key.encode("utf-8"))
        except UnicodeEncodeError:
            continue
    return usable


def _segment(text: str) -> bytes | None:
    """An unpadded base64url segment's bytes, in its one spelling; None for anything else."""
    if _SEGMENT.fullmatch(text) is None or len(text) % 4 == 1:
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    # Bits left over in the last character must be zero: one token, one spelling.
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != text:
        return None
    return raw


def _json_object(raw: bytes) -> dict | None:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _whole(value: object) -> bool:
    """A JSON integer; bool is an int to Python, and true is none."""
    return isinstance(value, int) and not isinstance(value, bool)


def _visible(value: object) -> bool:
    return isinstance(value, str) and _VISIBLE.fullmatch(value) is not None


def conversation_id(value: object) -> int | None:
    """The conversation `conv` names, or None: never a reason to refuse."""
    if isinstance(value, str):
        if _CONVERSATION.fullmatch(value) is None:
            return None
        number = int(value)
    elif _whole(value):
        number = value
    else:
        return None
    return number if 1 <= number <= MAX_CONVERSATION_ID else None


def _unix(at: object) -> int | float:
    if isinstance(at, bool) or not isinstance(at, (int, float)) or (isinstance(at, float) and not math.isfinite(at)):
        raise TypeError("the Unix moment must be a finite number of seconds")
    return at


def _signed_claims(token: object, keys: list[bytes]) -> dict | None:
    """The claims of a token of the right shape whose signature one key makes; None otherwise."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_text, claims_text, signature_text = parts
    header_raw, claims_raw, signature = (_segment(part) for part in parts)
    if header_raw is None or claims_raw is None or signature is None:
        return None
    header = _json_object(header_raw)
    if header is None or not isinstance(header.get("alg"), str) or header["alg"] != ALGORITHM:
        return None
    signing_input = f"{header_text}.{claims_text}".encode("ascii")
    # Every key is tried, whichever matches.
    matched = [hmac.compare_digest(hmac.new(key, signing_input, hashlib.sha256).digest(), signature) for key in keys]
    if not any(matched):
        return None
    return _json_object(claims_raw)


def read_token(token: object, keys: object, unix_now: int | float) -> TokenReading:
    """What `token` comes to at the Unix moment `unix_now`, checked with `keys`. Never raises for the token."""
    usable = usable_keys(keys)
    unix_now = _unix(unix_now)
    claims = _signed_claims(token, usable)
    if claims is None:
        return TokenReading(UNSIGNED)

    raw_slug, raw_subject = claims.get("ten"), claims.get("sub")
    throttle = {
        "throttle_slug": raw_slug if isinstance(raw_slug, str) else "",
        "throttle_username": USERNAME_PREFIX + (raw_subject if isinstance(raw_subject, str) else ""),
    }
    slug = sessions.normalize_slug(raw_slug)
    issued, expires, jti = claims.get("iat"), claims.get("exp"), claims.get("jti")
    right = (
        isinstance(claims.get("iss"), str)
        and claims["iss"] == ISSUER
        and isinstance(claims.get("aud"), str)
        and claims["aud"] == AUDIENCE
        and _visible(raw_subject)
        and slug is not None
        and _whole(issued)
        and _whole(expires)
        and _visible(jti)
        and issued <= unix_now + CLOCK_SKEW_SECONDS
        and 0 < expires - issued <= MAX_LIFETIME_SECONDS
    )
    if not right:
        return TokenReading(INVALID, **throttle)
    return TokenReading(
        VALID if expires > unix_now else EXPIRED,
        **throttle,
        slug=slug,
        subject=raw_subject,
        jti=jti,
        expires=expires,
        conversation_id=conversation_id(claims.get("conv")),
    )


# -- taking the token's id -----------------------------------------------------------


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


def key_seconds(expires: int, unix_now: int | float) -> int:
    """How long the taken id is kept: until the token expires and 30 seconds more, rounded up."""
    return math.ceil(expires - unix_now) + KEY_GRACE_SECONDS


def take(reading: TokenReading, unix_now: int | float) -> str:
    """Take the id of a VALID token: TAKEN, REUSED, or UNAVAILABLE when Redis failed or is not configured."""
    key = f"{KEY_PREFIX}{reading.slug}:{reading.jti}"
    try:
        if _redis().set(key, "1", nx=True, ex=key_seconds(reading.expires, unix_now)):
            return TAKEN
        return REUSED
    except Exception as error:  # noqa: BLE001 - any failure refuses; its message is not passed on
        # The type alone: the key, and so the token's id, is no business of the log.
        logger.error("crm login: could not take the token's id in Redis (%s), so refused", type(error).__name__)
        return UNAVAILABLE


# -- logging in --------------------------------------------------------------------


@dataclass(frozen=True)
class CrmLoginResult:
    """`sessions.LOGGED_IN`, `LOCKED_OUT` or `FAILED`; logged in, the token, the session and `conv`'s conversation.

    Its repr does not name the token.
    """

    outcome: str
    token: str | None = field(default=None, repr=False)
    session: sessions.CurrentSession | None = None
    conversation_id: int | None = None


def login(*, token: object, keys: object, source: object, now: datetime, unix_now: int | float) -> CrmLoginResult:
    """Log in with the CRM's `token`, checked with `keys`, from `source` as given.

    `now` is the local moment the login is recorded and its session made at;
    `unix_now` the Unix moment the token's claims are compared with.
    """
    now = sessions.moment(now)
    reading = read_token(token, keys, unix_now)
    normalized_source = sessions.normalize_source(source)
    keys_of_record = {
        "source_key": sessions.source_key(normalized_source),
        "throttle_key": (
            sessions.throttle_key(normalized_source, reading.throttle_slug, reading.throttle_username)
            if reading.signed
            else ""
        ),
    }

    def record(connection: Connection, outcome: str, tenant_id: int | None = None, account_id: int | None = None):
        sessions.record_attempt(
            connection, now=now, outcome=outcome, tenant_id=tenant_id, account_id=account_id, **keys_of_record
        )

    def judge(connection: Connection) -> CrmLoginResult | None:
        if sessions.source_locked(connection, keys_of_record["source_key"], now):
            record(connection, sessions.LOCKED)
            return CrmLoginResult(sessions.LOCKED_OUT)
        if not reading.signed:
            record(connection, sessions.CRM_TOKEN_INVALID)
            return CrmLoginResult(sessions.FAILED)
        if sessions.throttle_locked(connection, keys_of_record["throttle_key"], now):
            record(connection, sessions.LOCKED)
            return CrmLoginResult(sessions.LOCKED_OUT)
        if reading.verdict == INVALID:
            record(connection, sessions.CRM_TOKEN_INVALID)
            return CrmLoginResult(sessions.FAILED)
        if reading.verdict == EXPIRED:
            record(connection, sessions.CRM_TOKEN_EXPIRED)
            return CrmLoginResult(sessions.FAILED)
        return None

    judged = sessions.transaction("log in from the CRM", judge)
    if judged is not None:
        return judged

    # Once, outside the transaction: run again on a deadlock, it must not find its own key.
    taken = take(reading, unix_now)

    def finish(connection: Connection) -> CrmLoginResult:
        if taken == REUSED:
            record(connection, sessions.CRM_TOKEN_REUSED)
            return CrmLoginResult(sessions.FAILED)
        if taken != TAKEN:
            record(connection, sessions.CRM_TOKEN_INVALID)
            return CrmLoginResult(sessions.FAILED)

        tenant = connection.execute(_TENANT, {"slug": reading.slug}).first()
        if tenant is None:
            record(connection, sessions.CRM_USER_UNLINKED)
            return CrmLoginResult(sessions.FAILED)
        if tenant.status == sessions.CLOSED or connection.execute(_LINKED, {"tenant_id": tenant.id}).first() is None:
            record(connection, sessions.CRM_USER_UNLINKED, tenant.id)
            return CrmLoginResult(sessions.FAILED)
        account = connection.execute(
            _LOCK_ACCOUNT, {"tenant_id": tenant.id, "crm_user_ref": reading.subject}
        ).first()
        if account is None:
            record(connection, sessions.CRM_USER_UNLINKED, tenant.id)
            return CrmLoginResult(sessions.FAILED)
        if not sessions.account_usable(account, now):
            record(connection, sessions.DISABLED, tenant.id, account.id)
            return CrmLoginResult(sessions.FAILED)

        made = sessions.open_session(connection, tenant.id, account, now)
        record(connection, sessions.SUCCESS, tenant.id, account.id)
        return CrmLoginResult(
            sessions.LOGGED_IN, token=made.token, session=made.session, conversation_id=reading.conversation_id
        )

    return sessions.transaction("log in from the CRM", finish)
