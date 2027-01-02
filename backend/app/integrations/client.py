"""The support contract's client: the manifest, a preview, a call (CHAT-TASK-182).

DESIGN_INTEGRATION.md 6 (T-5 to T-7), 7.2 (C-1), 10 and 15.4;
SUPPORT_CONTRACT_V1.md 4. It reads no database: the caller gives the address
and the key in an `Endpoint`, and how many seconds its sentence has left. A
manifest answered also carries its text as written, which is what
app.integrations.service stores (15.7, CHAT-TASK-185).

Every answer is one of five outcomes, which is how C-1 tells "not done" from
"not known": `ANSWERED` (a 200 that keeps to the contract), `NOT_SENT` (httpx
could not connect, the connection or the address lookup timed out, or the
attempt's time ran out before a thread took it), `SIGNATURE_REFUSED` (401),
`NO_CAPABILITY` (404) and `UNSURE`, everything else: a read timeout, a
connection cut, a 5xx or any other status, a redirect, too large, a compressed
answer, or one that does not keep to the contract. An attempt a thread had
started on is `UNSURE` when its time runs out even if it had not connected: a
lookup goes on after the client is closed, and sends.

The body is the contract's, encoded once and signed (app.integrations.signing),
and those bytes are what go out. For the three roles of SUPPORT_CONTRACT_V1.md
12.9 (CHAT-TASK-231), a preview says only whether contact details and an
address were filled in, `contact_given` and `address_given`; a call carries the
tidied details themselves, `contact` and, when there is one, `address`. Given
none of them, the body is what it was before them, but for its version. Each attempt has a new request id and
timestamp and a client of its own, which follows no redirect, reads no proxy
from the environment, reuses no connection and asks for no compression. Only a
`read` call is tried again, once, after a 5xx or a timeout, with what is left
of the sentence at least RETRY_MIN_SECONDS; previews, writes and the manifest
are sent once whatever happens.

The time is kept here, not by httpx, whose read timeout only bounds the wait
between two pieces and does not give control back while the head comes in. An
attempt runs on a small pool's thread, and the caller waits for its deadline
only: then it closes the attempt's client from outside, and the thread ends at
its next read or read timeout. The thread also looks at the time and the size
at every piece of the body.

Logged: the capability's name, the public id, the invocation id, the outcome
and the time taken. Never the key, the address, the customer, the input, the contact
details or anything the other side answered, and none of them is in an
exception or a repr. httpx and httpcore log the full address, so their records are dropped
when made on the pool's threads, or while closing a client from outside; any
other thread's are logged as before.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import httpx

from app.config import settings
from app.integrations import contacts
from app.integrations import manifest as manifests
from app.integrations import signing

logger = logging.getLogger(__name__)

# The five outcomes.
ANSWERED = "answered"
NOT_SENT = "not_sent"
SIGNATURE_REFUSED = "signature_refused"
NO_CAPABILITY = "no_capability"
UNSURE = "unsure"

# Every request says 1.4 from the contact details on (DESIGN_CONTACT_FORM.md 12.1), which only adds to 1.3;
# 1.3 from the acceptance of the delivery and ordering packs on (DESIGN_MORE_PACKS.md 12.5);
# 1.2 before it, which no system implemented 1.1 before (DESIGN_CAPABILITY_PACKS.md 8 and 13.6).
CONTRACT_VERSION = "1.4"
SERVICE = "acuven-chatbot"
PATH_PREFIX = "/acuven-support/v1"

# Each attempt, and of it the connecting.
ATTEMPT_SECONDS = 8.0
CONNECT_SECONDS = 3.0
POOL_THREADS = 8
# Less than this left of the sentence, nothing is sent; less than that, a read is not tried again (15.4).
FIRST_ATTEMPT_MIN_SECONDS = 1.0
RETRY_MIN_SECONDS = 3.0

MANIFEST_BYTES = manifests.MAX_BYTES
ANSWER_BYTES = 20 * 1024
DATA_BYTES = 16 * 1024
SUMMARY_CHARS = 500
MESSAGE_CHARS = 500
DISPLAY_CHARS = 1000
PREVIEW_TOKEN_CHARS = 512
PENDING_ID_CHARS = 128

THREAD_NAME = "integration-client"
# The loggers that write the address: a filter on a logger holds only for records made on it.
HTTP_LOGGERS = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)

_FIXED_HEADERS = {
    "Accept": "application/json",
    "Accept-Encoding": "identity",
    "Connection": "close",
    "User-Agent": SERVICE,
}

_CAPABILITY = re.compile(r"[a-z][a-z0-9_]{2,47}")
_SUBJECT = re.compile(r"[\x21-\x7e]{1,128}")
_INVOCATION_ID = re.compile(r"[\x21-\x7e]{1,36}")
_ERROR_CODE = re.compile(r"[A-Z_]{1,32}")
_DIGITS = re.compile(r"[0-9]+")
_WRITES = (manifests.WRITE_LOW, manifests.WRITE_CONFIRM)

TransportFactory = Callable[[], httpx.BaseTransport]


@dataclass(frozen=True)
class Endpoint:
    """Where the business system is, and our key for it; the repr shows neither the address nor the key."""

    base_url: str = field(repr=False)
    public_id: str
    key_version: int
    secret: str = field(repr=False)


@dataclass(frozen=True)
class Conversation:
    id: str
    channel: str
    locale: str


@dataclass(frozen=True)
class Customer:
    """Who the conversation is verified as; the repr does not show the subject."""

    subject: str = field(repr=False)
    verified_via: str
    verified_at: datetime


@dataclass(frozen=True)
class Answer:
    """One of the five outcomes, and what an answered one said. The repr shows nothing the other side wrote."""

    outcome: str
    # `ok`, `pending_confirmation`, `ready` or `error` when answered; None for a manifest.
    status: str | None = None
    error_code: str | None = None
    # `error.retryable`; false when missing or not a boolean.
    retryable: bool = False
    # None when not given, or a write's that was larger than DATA_BYTES.
    data: Any = field(default=None, repr=False)
    display: str | None = field(default=None, repr=False)
    summary: str | None = field(default=None, repr=False)
    preview_token: str | None = field(default=None, repr=False)
    pending_id: str | None = field(default=None, repr=False)
    message: str | None = field(default=None, repr=False)
    manifest: manifests.Manifest | None = field(default=None, repr=False)
    # The manifest as the other side wrote it, decoded from its UTF-8 bytes; only with `manifest` (15.7).
    manifest_text: str | None = field(default=None, repr=False)
    # Why a 200's manifest was refused.
    manifest_error: manifests.ManifestError | None = None
    seconds: float = field(default=0.0, compare=False)


# -- the three calls ---------------------------------------------------------------


def fetch_manifest(endpoint: Endpoint, kind: str, *, seconds_left: float,
                   transport_factory: TransportFactory | None = None) -> Answer:
    """`GET /manifest`, once. Answered with the manifest, or unsure with why it was refused."""
    started = time.monotonic()
    raw = _call(endpoint, "GET", f"{PATH_PREFIX}/manifest", b"", seconds_left=seconds_left,
                limit=MANIFEST_BYTES, retry=False, transport_factory=transport_factory)
    return _finish(_manifest_answer(raw, kind), started, "manifest", endpoint, None)


def preview(endpoint: Endpoint, capability: str, *, risk: str, tenant_ref: str,
            conversation: Conversation, customer: Customer | None, input: dict,
            contact_given: bool = False, address_given: bool = False,
            seconds_left: float, transport_factory: TransportFactory | None = None) -> Answer:
    """`POST /preview/{capability}` for a write at its effective level, once; no invocation id.

    `contact_given` and `address_given` say the customer filled in the form,
    and an address on it (12.9); what they filled in is never sent here.
    """
    if risk not in _WRITES:
        raise ValueError("a preview is only for write_low or write_confirm")
    if not isinstance(contact_given, bool) or not isinstance(address_given, bool):
        raise ValueError("whether contact details and an address were given is not a boolean")
    if address_given and not contact_given:
        raise ValueError("an address was given without contact details")
    path = f"{PATH_PREFIX}/preview/{_capability(capability)}"
    given: dict[str, Any] = {}
    if contact_given:
        given["contact_given"] = True
    if address_given:
        given["address_given"] = True
    body = _body(invocation_id=None, risk=risk, tenant_ref=tenant_ref, conversation=conversation,
                 customer=customer, input=input, contact=given, preview_token=None)
    started = time.monotonic()
    raw = _call(endpoint, "POST", path, body, seconds_left=seconds_left, limit=ANSWER_BYTES,
                retry=False, transport_factory=transport_factory)
    return _finish(_answer(raw, _preview_answer), started, capability, endpoint, None)


def invoke(endpoint: Endpoint, capability: str, *, invocation_id: str, risk: str, tenant_ref: str,
           conversation: Conversation, customer: Customer | None, input: dict,
           preview_token: str | None = None, contact: contacts.Contact | None = None, seconds_left: float,
           transport_factory: TransportFactory | None = None) -> Answer:
    """`POST /invoke/{capability}` at its effective level; a `read` is tried again once, the rest are not.

    `contact` is the customer's tidied details from the form, sent as 12.9
    writes them; only a write takes them.
    """
    if risk not in manifests.RISKS:
        raise ValueError("the level is not one of read, write_low, write_confirm")
    if contact is not None and risk == manifests.READ:
        raise ValueError("a read does not carry contact details")
    if not isinstance(invocation_id, str) or _INVOCATION_ID.fullmatch(invocation_id) is None:
        raise ValueError("the invocation id is not 1 to 36 visible ASCII characters")
    if preview_token is not None and not (isinstance(preview_token, str)
                                          and len(preview_token) <= PREVIEW_TOKEN_CHARS):
        raise ValueError("the preview token is not text of at most 512 characters")
    path = f"{PATH_PREFIX}/invoke/{_capability(capability)}"
    body = _body(invocation_id=invocation_id, risk=risk, tenant_ref=tenant_ref, conversation=conversation,
                 customer=customer, input=input, contact=_contact(contact), preview_token=preview_token)
    started = time.monotonic()
    raw = _call(endpoint, "POST", path, body, seconds_left=seconds_left, limit=ANSWER_BYTES,
                retry=risk == manifests.READ, transport_factory=transport_factory)
    return _finish(_answer(raw, lambda answered: _invoke_answer(answered, risk)),
                   started, capability, endpoint, invocation_id)


def _finish(answer: Answer, started: float, what: str, endpoint: Endpoint, invocation_id: str | None) -> Answer:
    seconds = round(time.monotonic() - started, 3)
    level = logging.INFO if answer.outcome == ANSWERED else logging.WARNING
    logger.log(level, "integration %s via %s, invocation %s: %s%s in %.2fs", what, endpoint.public_id,
               invocation_id or "-", answer.outcome, f" ({answer.status})" if answer.status else "", seconds)
    return replace(answer, seconds=seconds)


# -- the request -------------------------------------------------------------------


def _capability(name: object) -> str:
    if not isinstance(name, str) or _CAPABILITY.fullmatch(name) is None:
        raise ValueError("the capability name is not one the contract allows")
    return name


def _utc(moment: object) -> str:
    if not isinstance(moment, datetime):
        raise ValueError("the moment of verifying is not a datetime")
    # A naive one is taken as UTC, as the database keeps them.
    moment = moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _customer(customer: Customer | None) -> dict | None:
    if customer is None:
        return None
    if not isinstance(customer, Customer):
        raise ValueError("the customer is not a Customer")
    if not isinstance(customer.subject, str) or _SUBJECT.fullmatch(customer.subject) is None:
        raise ValueError("the subject is not 1 to 128 visible ASCII characters")
    if not isinstance(customer.verified_via, str) or not customer.verified_via:
        raise ValueError("the way of verifying is not a non-empty string")
    return {"subject": customer.subject, "verified_via": customer.verified_via,
            "verified_at": _utc(customer.verified_at)}


def _texts(*values: object, nullable: bool) -> bool:
    return all((value is None and nullable) or (isinstance(value, str) and value) for value in values)


def _contact(contact: contacts.Contact | None) -> dict:
    """The fields 12.9 adds to a call: none without details, `contact` and maybe `address` with them."""
    if contact is None:
        return {}
    if not isinstance(contact, contacts.Contact):
        raise ValueError("the contact details are not the tidied ones")
    if not (_texts(contact.name, nullable=False) and _texts(contact.phone, contact.email, nullable=True)
            and (contact.phone is not None or contact.email is not None)):
        raise ValueError("the contact details are not the tidied ones")
    fields: dict[str, Any] = {"contact": {"name": contact.name, "phone": contact.phone, "email": contact.email}}
    address = contact.address
    if address is None:
        return fields
    if not (isinstance(address, contacts.Address) and _texts(address.line1, address.city, nullable=False)
            and _texts(address.line2, address.postcode, nullable=True)
            and address.state in contacts.STATES and address.country == contacts.COUNTRY):
        raise ValueError("the address is not a tidied one")
    fields["address"] = {"line1": address.line1, "line2": address.line2, "postcode": address.postcode,
                         "city": address.city, "state": address.state, "country": contacts.COUNTRY}
    return fields


def _body(*, invocation_id: str | None, risk: str, tenant_ref: str, conversation: Conversation,
          customer: Customer | None, input: dict, contact: dict, preview_token: str | None) -> bytes:
    """The contract's request body (4.1, and 4.0 without the invocation id), as the bytes that are signed.

    `contact` holds the fields of 12.9, put after the input; empty for every other capability.
    """
    if not isinstance(conversation, Conversation):
        raise ValueError("the conversation is not a Conversation")
    if not isinstance(tenant_ref, str) or not tenant_ref:
        raise ValueError("the tenant ref is not a non-empty string")
    if not isinstance(input, dict):
        raise ValueError("the input is not an object")
    fields: dict[str, Any] = {"contract_version": CONTRACT_VERSION}
    if invocation_id is not None:
        fields["invocation_id"] = invocation_id
    fields.update(
        tenant_ref=tenant_ref,
        source={"service": SERVICE, "instance": settings.chatbot_env},
        conversation={"id": conversation.id, "channel": conversation.channel, "locale": conversation.locale},
        customer=_customer(customer),
        risk=risk,
        input=input,
    )
    fields.update(contact)
    if preview_token is not None:
        fields["preview_token"] = preview_token
    try:
        return json.dumps(fields, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise ValueError("the request does not encode as UTF-8 JSON") from None


def _request(endpoint: Endpoint, method: str, path: str, body: bytes) -> httpx.Request:
    """The request of one attempt, with a new request id and timestamp."""
    if not isinstance(endpoint, Endpoint) or not isinstance(endpoint.base_url, str):
        raise ValueError("the endpoint is not an Endpoint with an address")
    headers = signing.sign_headers(
        api_key=endpoint.public_id, key_version=endpoint.key_version, secret=endpoint.secret,
        method=method, target=path, body=body, timestamp=int(time.time()), request_id=str(uuid.uuid4()),
    )
    headers.update(_FIXED_HEADERS)
    if body:
        headers["Content-Type"] = "application/json"
    try:
        return httpx.Request(method, f"{endpoint.base_url}{path}", headers=headers, content=body or None)
    except Exception:  # noqa: BLE001 - its message would carry the address
        raise ValueError("the address is not a usable URL") from None


# -- the attempts ------------------------------------------------------------------


@dataclass(frozen=True)
class _Raw:
    """What one attempt came to: ANSWERED for any HTTP status, with its code and a 200's body."""

    outcome: str
    code: int = 0
    body: bytes = b""
    # A 5xx or a timeout, after which a read is tried again.
    timed_out_or_5xx: bool = False
    too_large: bool = False


class _Attempt:
    def __init__(self, request: httpx.Request, budget: float, deadline: float, limit: int,
                 transport_factory: TransportFactory):
        self.request = request
        self.timeout = httpx.Timeout(budget, connect=min(CONNECT_SECONDS, budget))
        self.deadline = deadline
        self.limit = limit
        self.transport_factory = transport_factory
        self.lock = threading.Lock()
        self.started = False
        self.abandoned = False
        self.client: httpx.Client | None = None


def _default_transport() -> httpx.BaseTransport:
    return httpx.HTTPTransport()


def _seconds(seconds_left: object) -> float:
    if isinstance(seconds_left, bool) or not isinstance(seconds_left, (int, float)) or not math.isfinite(seconds_left):
        raise ValueError("the seconds left are not a finite number")
    return float(seconds_left)


def _call(endpoint: Endpoint, method: str, path: str, body: bytes, *, seconds_left: float, limit: int,
          retry: bool, transport_factory: TransportFactory | None) -> _Raw:
    end = time.monotonic() + _seconds(seconds_left)
    factory = transport_factory or _default_transport
    if end - time.monotonic() < FIRST_ATTEMPT_MIN_SECONDS:
        # Validates the endpoint all the same, so a mistake is not hidden by a late call.
        _request(endpoint, method, path, body)
        return _Raw(NOT_SENT)
    raw = _attempt(_request(endpoint, method, path, body), end, limit, factory)
    if retry and raw.timed_out_or_5xx and end - time.monotonic() >= RETRY_MIN_SECONDS:
        first = raw
        raw = _attempt(_request(endpoint, method, path, body), end, limit, factory)
        if raw.outcome == NOT_SENT and first.outcome != NOT_SENT:
            # The first may have arrived.
            raw = _Raw(UNSURE)
    return raw


def _attempt(request: httpx.Request, end: float, limit: int, factory: TransportFactory) -> _Raw:
    """One attempt on the pool, given up at its deadline whatever the thread is doing."""
    now = time.monotonic()
    budget = min(ATTEMPT_SECONDS, end - now)
    attempt = _Attempt(request, budget, now + budget, limit, factory)
    future = _pool().submit(_run, attempt)
    wait([future], timeout=budget)
    if future.done():
        return future.result()
    with attempt.lock:
        attempt.abandoned = True
        started, client = attempt.started, attempt.client
    if not started:
        # No thread took it, and none will: `_run` sees it abandoned if it ever starts.
        future.cancel()
        return _Raw(NOT_SENT)
    if future.done():
        return future.result()
    if client is not None:
        _close_from_outside(client)
    return _Raw(UNSURE, timed_out_or_5xx=True)


def _run(attempt: _Attempt) -> _Raw:
    """On a pool thread. Never raises."""
    with attempt.lock:
        if attempt.abandoned:
            return _Raw(NOT_SENT)
        attempt.started = True
        try:
            attempt.client = httpx.Client(transport=attempt.transport_factory(), timeout=attempt.timeout,
                                          follow_redirects=False, trust_env=False)
        except Exception:  # noqa: BLE001 - nothing went out
            return _Raw(NOT_SENT)
    client = attempt.client
    try:
        return _exchange(client, attempt)
    except (httpx.ConnectError, httpx.UnsupportedProtocol, httpx.PoolTimeout):
        return _Raw(NOT_SENT)
    except httpx.ConnectTimeout:
        return _Raw(NOT_SENT, timed_out_or_5xx=True)
    except httpx.TimeoutException:
        return _Raw(UNSURE, timed_out_or_5xx=True)
    except Exception:  # noqa: BLE001 - cut off, refused half way, or closed from outside
        return _Raw(UNSURE)
    finally:
        client.close()


def _exchange(client: httpx.Client, attempt: _Attempt) -> _Raw:
    response = client.send(attempt.request, stream=True)
    try:
        code = response.status_code
        if code != 200:
            return _Raw(ANSWERED, code=code, timed_out_or_5xx=500 <= code <= 599)
        if response.headers.get("content-encoding", "").strip().lower() not in ("", "identity"):
            return _Raw(UNSURE)
        length = response.headers.get("content-length", "")
        if _DIGITS.fullmatch(length) and int(length) > attempt.limit:
            return _Raw(UNSURE, too_large=True)
        if response.is_stream_consumed:
            # A transport may hand back an answer it has already read whole.
            body = response.content
            if len(body) > attempt.limit:
                return _Raw(UNSURE, too_large=True)
            return _Raw(ANSWERED, code=200, body=body)
        body = bytearray()
        # Raw: nothing is decoded, so a compressed answer cannot grow past the count.
        for piece in response.iter_raw():
            body += piece
            if len(body) > attempt.limit:
                return _Raw(UNSURE, too_large=True)
            if time.monotonic() > attempt.deadline:
                return _Raw(UNSURE, timed_out_or_5xx=True)
        return _Raw(ANSWERED, code=200, body=bytes(body))
    finally:
        response.close()


# -- the pool and its logs ---------------------------------------------------------


_local = threading.local()


class _QuietOnThePool(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        on_the_pool = threading.current_thread().name.startswith(f"{THREAD_NAME}_")
        return not (on_the_pool or getattr(_local, "quiet", False))


_QUIET = _QuietOnThePool()
for _name in HTTP_LOGGERS:
    if not any(isinstance(known, _QuietOnThePool) for known in logging.getLogger(_name).filters):
        logging.getLogger(_name).addFilter(_QUIET)


def _close_from_outside(client: httpx.Client) -> None:
    before = getattr(_local, "quiet", False)
    _local.quiet = True
    try:
        client.close()
    except Exception:  # noqa: BLE001 - the attempt is given up either way
        pass
    finally:
        _local.quiet = before


_pool_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _pool_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=POOL_THREADS, thread_name_prefix=THREAD_NAME)
        return _executor


def reset() -> None:
    """Drop the pool without waiting for it, so the next call makes one of POOL_THREADS. Tests."""
    global _executor
    with _pool_lock:
        if _executor is not None:
            _executor.shutdown(wait=False, cancel_futures=True)
        _executor = None


# -- the answers -------------------------------------------------------------------


def _settled(raw: _Raw) -> str | None:
    """The outcome, or None for a 200 whose body is still to be read."""
    if raw.outcome != ANSWERED:
        return raw.outcome
    if raw.code == 401:
        return SIGNATURE_REFUSED
    if raw.code == 404:
        return NO_CAPABILITY
    if raw.code != 200:
        return UNSURE
    return None


def _manifest_answer(raw: _Raw, kind: str) -> Answer:
    settled = _settled(raw)
    if settled is not None:
        refused = manifests.ManifestError(manifests.TOO_LARGE, "") if raw.too_large else None
        return Answer(settled, manifest_error=refused)
    read = manifests.read_manifest(raw.body, kind)
    if isinstance(read, manifests.Manifest):
        # Read already, so the bytes are UTF-8; the text is what gets stored, not the manifest parsed.
        return Answer(ANSWERED, manifest=read, manifest_text=raw.body.decode("utf-8"))
    return Answer(UNSURE, manifest_error=read)


def _no_constant(name: str) -> float:
    raise ValueError("NaN or Infinity")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("not finite")
    return value


def _json_object(raw: bytes) -> dict | None:
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=_no_constant, parse_float=_finite)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _answer(raw: _Raw, read: Callable[[dict], Answer]) -> Answer:
    settled = _settled(raw)
    if settled is not None:
        return Answer(settled)
    body = _json_object(raw.body)
    if body is None:
        return Answer(UNSURE)
    return read(body)


def _text(value: object, longest: int) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= longest


def _cut(value: object, longest: int) -> str | None:
    return value[:longest] if isinstance(value, str) else None


def _error_answer(body: dict) -> Answer:
    error = body.get("error")
    if not isinstance(error, dict):
        return Answer(UNSURE)
    code = error.get("code")
    # A code not known yet is taken, as long as it looks like one (4.2).
    if not isinstance(code, str) or _ERROR_CODE.fullmatch(code) is None:
        return Answer(UNSURE)
    return Answer(ANSWERED, status="error", error_code=code, retryable=error.get("retryable") is True,
                  message=_cut(error.get("message"), MESSAGE_CHARS))


def _preview_answer(body: dict) -> Answer:
    status = body.get("status")
    if status == "error":
        return _error_answer(body)
    if status != "ready":
        return Answer(UNSURE)
    # The customer must see all of it before pressing, so it is never cut.
    summary = body.get("summary")
    if not _text(summary, SUMMARY_CHARS):
        return Answer(UNSURE)
    # Dropping it would leave the business system unable to tell what changed.
    token = body.get("preview_token")
    if token is not None and not (isinstance(token, str) and len(token) <= PREVIEW_TOKEN_CHARS):
        return Answer(UNSURE)
    return Answer(ANSWERED, status="ready", summary=summary, preview_token=token)


def _fits(data: object) -> bool:
    try:
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return False
    return len(encoded) <= DATA_BYTES


def _invoke_answer(body: dict, risk: str) -> Answer:
    status = body.get("status")
    if status == "error":
        return _error_answer(body)
    if risk == manifests.WRITE_CONFIRM:
        # Anything else could not be told to the customer as "waiting for staff".
        if status != "pending_confirmation":
            return Answer(UNSURE)
        pending_id = body.get("pending_id")
        if not _text(pending_id, PENDING_ID_CHARS):
            return Answer(UNSURE)
        # The request was taken: a summary missing or too long does not make it unsure.
        return Answer(ANSWERED, status=status, pending_id=pending_id,
                      summary=_cut(body.get("summary"), SUMMARY_CHARS))
    if status != "ok":
        return Answer(UNSURE)
    data = body.get("data")
    if data is not None and not _fits(data):
        if risk == manifests.READ:
            return Answer(UNSURE)
        # A write was done all the same.
        data = None
    return Answer(ANSWERED, status="ok", data=data, display=_cut(body.get("display"), DISPLAY_CHARS))
