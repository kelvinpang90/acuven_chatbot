"""Signing a contract request and checking one, both ways (CHAT-TASK-180).

DESIGN_INTEGRATION.md 15.2. Nothing calls this yet.

The canonical string is five lines joined by LF, with no LF at the end: the
method in capitals, the path with its query, the timestamp, the request id and
the lower-case hex SHA-256 of the body's raw bytes. The path is kept as it is;
the query is cut at `&`, each part split at its first `=`, sorted by key, value
and the whole part, in UTF-8 bytes, and joined back as it was. The signature is
HMAC-SHA256 under the whole secret's UTF-8 bytes, in 64 lower-case hex.

Signing a request with a malformed public id, version or timestamp is our own
mistake and raises ValueError without the value. Checking one answers
`ACCEPTED`, `REJECTED` or `UNAVAILABLE`, never why, and never raises: any input
of the wrong type, or that does not encode, is `REJECTED`. The checks go
format, time, key, signature, and only then the request id is taken in Redis,
so a request that fails before never touches it.

A taken request id is kept in Redis for 660 seconds under its SHA-256 only, in
a key with the instance and the public id. Redis not configured, not reachable
or not answering is `UNAVAILABLE`, logged once as an error with the exception's
type alone; there is no falling back to memory, which another process or a
restart would not see. A second to connect, a second to answer, as
app.workbench.crm_login's. No secret, signature, body or request id is ever
logged or put in an exception.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import math
import re
from collections.abc import Mapping

from app.config import settings

logger = logging.getLogger(__name__)

# What checking a request answers.
ACCEPTED = "accepted"
REJECTED = "rejected"
UNAVAILABLE = "unavailable"

API_KEY_HEADER = "X-Acuven-Api-Key"
KEY_VERSION_HEADER = "X-Acuven-Key-Version"
TIMESTAMP_HEADER = "X-Acuven-Timestamp"
REQUEST_ID_HEADER = "X-Acuven-Request-Id"
SIGNATURE_HEADER = "X-Acuven-Signature"

# chat:integration-request:{instance}:{public id}:{SHA-256 of the request id}
KEY_PREFIX = "chat:integration-request:"

MAX_SKEW_SECONDS = 300
# A timestamp may be 300 seconds ahead of now, then 300 more go by, and a minute to spare.
REQUEST_ID_SECONDS = 660

CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0

_API_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
_METHOD = re.compile(r"[A-Za-z]+")
# Decimal, no sign, no fraction, no leading zero. Bounded so a header cannot make a huge int.
_DECIMAL = re.compile(r"0|[1-9][0-9]{0,17}")
_REQUEST_ID = re.compile(r"[\x21-\x7e]{1,64}")
_SIGNATURE = re.compile(r"[0-9a-f]{64}")


def _matches(pattern: re.Pattern, value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


# -- the canonical string and the signature ---------------------------------------


def canonical_target(target: str) -> str:
    """The path as it is, and the query's parts sorted; no `?` when there is no query."""
    path, _, query = target.partition("?")
    if not query:
        return path

    def order(part: str) -> tuple[bytes, bytes, bytes]:
        key, _, value = part.partition("=")
        return key.encode("utf-8"), value.encode("utf-8"), part.encode("utf-8")

    return f"{path}?{'&'.join(sorted(query.split('&'), key=order))}"


def canonical_string(method: str, target: str, timestamp: str, request_id: str, body: bytes) -> str:
    """The five lines that are signed."""
    return "\n".join((
        method.upper(),
        canonical_target(target),
        timestamp,
        request_id,
        hashlib.sha256(bytes(body)).hexdigest(),
    ))


def signature(secret: str, canonical: str) -> str:
    """HMAC-SHA256 of the canonical string under the secret, in 64 lower-case hex."""
    return hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


# -- signing -----------------------------------------------------------------------


def sign_headers(*, api_key: str, key_version: int, secret: str, method: str, target: str,
                 body: bytes, timestamp: int, request_id: str) -> dict[str, str]:
    """The five headers of a request; the caller gives the timestamp and the request id."""
    if not _matches(_API_KEY, api_key):
        raise ValueError("the public id is not 1 to 64 letters, digits, underscores or hyphens")
    if not _whole(key_version):
        raise ValueError("the key version is not a whole number of at least 0")
    if not _whole(timestamp):
        raise ValueError("the timestamp is not a whole number of at least 0")
    if not _matches(_METHOD, method):
        raise ValueError("the method is not English letters")
    if not _matches(_REQUEST_ID, request_id):
        raise ValueError("the request id is not 1 to 64 visible ASCII characters")
    if not isinstance(secret, str) or not secret:
        raise ValueError("the secret is not a non-empty string")
    if not isinstance(target, str) or not isinstance(body, (bytes, bytearray)):
        raise ValueError("the target is not a string or the body is not bytes")
    try:
        signed = signature(secret, canonical_string(method, target, str(timestamp), request_id, body))
    except UnicodeEncodeError:
        raise ValueError("the target or the secret does not encode as UTF-8") from None
    return {
        API_KEY_HEADER: api_key,
        KEY_VERSION_HEADER: str(key_version),
        TIMESTAMP_HEADER: str(timestamp),
        REQUEST_ID_HEADER: request_id,
        SIGNATURE_HEADER: signed,
    }


# -- checking ----------------------------------------------------------------------


def _signed_right(method, target, api_key, key_version, timestamp, request_id, signed,
                  body, now, secrets) -> bool:
    """Everything up to taking the request id, in the design's order. Raises on odd input."""
    if not (_matches(_METHOD, method) and isinstance(target, str) and _matches(_API_KEY, api_key)
            and _matches(_DECIMAL, key_version) and _matches(_DECIMAL, timestamp)
            and _matches(_REQUEST_ID, request_id) and _matches(_SIGNATURE, signed)
            and isinstance(body, (bytes, bytearray))):
        return False
    if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
        return False
    if abs(now - int(timestamp)) > MAX_SKEW_SECONDS:
        return False
    if not isinstance(secrets, Mapping):
        return False
    secret = secrets.get(int(key_version))
    if not isinstance(secret, str) or not secret:
        return False
    expected = signature(secret, canonical_string(method, target, timestamp, request_id, body))
    return hmac.compare_digest(expected, signed)


def verify(*, method: str, target: str, api_key: str, key_version: str, timestamp: str,
           request_id: str, signature: str, body: bytes, now: float,
           secrets: Mapping[int, str]) -> str:
    """Check a request: `ACCEPTED`, `REJECTED` or `UNAVAILABLE`. The headers' values as they came."""
    try:
        if not _signed_right(method, target, api_key, key_version, timestamp, request_id,
                             signature, body, now, secrets):
            return REJECTED
    except Exception:  # noqa: BLE001 - any odd input is a refusal, and says nothing of itself
        return REJECTED
    return take_request_id(api_key, request_id)


# -- taking the request id ---------------------------------------------------------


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


def request_key(api_key: str, request_id: str) -> str:
    """Where a taken request id is kept: its SHA-256, never the id itself."""
    digest = hashlib.sha256(request_id.encode("utf-8")).hexdigest()
    return f"{KEY_PREFIX}{settings.chatbot_env}:{api_key}:{digest}"


def take_request_id(api_key: str, request_id: str) -> str:
    """Take a request id once: `ACCEPTED`, `REJECTED` when already taken, else `UNAVAILABLE`."""
    global _client
    try:
        if _redis().set(request_key(api_key, request_id), "1", nx=True, ex=REQUEST_ID_SECONDS):
            return ACCEPTED
        return REJECTED
    except Exception as error:  # noqa: BLE001 - any failure is unavailable; its message is not passed on
        _client = None
        # The type alone: the key holds the request id's digest, and a message could hold more.
        logger.error("integration signing: could not take the request id in Redis (%s)", type(error).__name__)
        return UNAVAILABLE
