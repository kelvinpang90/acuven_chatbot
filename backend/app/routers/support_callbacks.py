"""The business system's callback of a staff decision (CHAT-TASK-218).

DESIGN_INTEGRATION.md 8 and 15.19, contract 7.1: `POST
/acuven-support/v1/callbacks/confirmation`, mounted by `main.py` only with
BUSINESS_SYSTEMS_ENABLED on; off, it is the framework's own 404. The other two
callbacks of the contract are not here.

In this order, and nothing after a step that does not pass:

1. The body, at most 8 KB: a Content-Length over it, or more bytes than that
   as they come, is 413 too_large, the rest never read.
2. The five signature headers, each there once; the key the public id and
   version name, read now (`inbound_key`); the signature over the path and
   query as they came, never put together again. No such key (an unknown
   integration or version, a revoked key, an integration disabled), a header
   missing or twice, and a signature, time or request id that does not pass
   are one and the same 401 unauthorized. The database or Redis not there, or a
   stored key the vault cannot open, is 503 unavailable: the other side tries
   again, with another request id.
3. Only then the body is read as JSON: an object whose `callback_id` is 1 to 64
   visible ASCII characters, `outcome` approved, rejected or expired,
   `invocation_id` text, `pending_id` left out or 1 to 128 characters and
   `message` left out or text, null being left out; else 422 invalid. A
   message past 500 characters is cut to 500 and taken, logged: refused, the
   other side would send it for ever and the customer never see the result.
   Content-Type is not looked at.
4. An invocation id not in a UUID's lower-case form is 404 no_such_action,
   never looked up; so is one the integration that signed has no card sent for.
   Otherwise the card takes the result as 15.13 has it (`record_callback`), and
   written, the same again and the first one kept are all 200 `{"status": "ok"}`.

Every error is `{"detail": <code>}` with Cache-Control: no-store. The database
and Redis are called on the threadpool. The public id is logged only once the
signature has passed; the body, the secret, the signature and the request id
never are.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from app.integrations import actions, signing
from app.integrations import service as integrations
from app.routers.workbench import NO_STORE, refusal
from app.tenancy import db as tenancy_db

logger = logging.getLogger(__name__)

PREFIX = "/acuven-support/v1/callbacks"
CONFIRMATION = "/confirmation"
router = APIRouter(prefix=PREFIX)

MAX_BODY_BYTES = 8 * 1024
MAX_MESSAGE_CHARS = 500
MAX_PENDING_ID_CHARS = 128
CALLBACK_ID = re.compile(r"[\x21-\x7e]{1,64}")
# An invocation id as it is stored: a UUID in lower case.
INVOCATION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# As the signature's own check takes a version; bounded so a header cannot make a huge int.
KEY_VERSION = re.compile(r"[1-9][0-9]{0,17}")

UNAUTHORIZED = "unauthorized"
NO_SUCH_ACTION = "no_such_action"
TOO_LARGE = "too_large"
INVALID = "invalid"
UNAVAILABLE = "unavailable"

SIGNED_HEADERS = (
    signing.API_KEY_HEADER,
    signing.KEY_VERSION_HEADER,
    signing.TIMESTAMP_HEADER,
    signing.REQUEST_ID_HEADER,
    signing.SIGNATURE_HEADER,
)

# The database, not the request, is missing.
_UNREADABLE = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)

# Unix seconds; swapped out by tests.
_clock = time.time


def _engine():
    return tenancy_db.runtime_engine()


# -- the request -----------------------------------------------------------------


async def read_body(request: Request, limit: int = MAX_BODY_BYTES) -> bytes:
    """The body's bytes, at most `limit`; else 413, with what is past the limit never read."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > limit:
        raise refusal(413, TOO_LARGE)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise refusal(413, TOO_LARGE)
    return bytes(body)


def _signed_headers(request: Request) -> dict[str, str]:
    """The five signature headers, each given once; else 401."""
    found = {}
    for name in SIGNED_HEADERS:
        values = request.headers.getlist(name)
        if len(values) != 1:
            raise refusal(401, UNAUTHORIZED)
        found[name] = values[0]
    return found


def _target(request: Request) -> str:
    """The path and the query as they came, not as the framework decoded them; 401 if not UTF-8."""
    # A server's raw_path has no query; some test clients' have, which is not signed twice.
    path = (request.scope.get("raw_path") or request.scope["path"].encode("utf-8")).split(b"?", 1)[0]
    query = request.scope.get("query_string") or b""
    try:
        return path.decode("utf-8") + ("?" + query.decode("utf-8") if query else "")
    except UnicodeDecodeError:
        raise refusal(401, UNAUTHORIZED) from None


# -- the signature ---------------------------------------------------------------


def _key(public_id: str, key_version: int) -> integrations.InboundKey | None:
    with _engine().begin() as connection:
        return integrations.inbound_key(connection, public_id, key_version)


def _verified(headers: Mapping[str, str], target: str, body: bytes) -> integrations.InboundKey:
    """The key the request is signed with, the signature passed and its request id taken; else 401 or 503."""
    version = headers[signing.KEY_VERSION_HEADER]
    if not KEY_VERSION.fullmatch(version):
        raise refusal(401, UNAUTHORIZED)
    try:
        key = _key(headers[signing.API_KEY_HEADER], int(version))
    except integrations.KeyUnreadable:
        # Its message names the integration, which is not logged before the signature has passed.
        logger.error("support callback: a stored inbound key cannot be opened")
        raise refusal(503, UNAVAILABLE) from None
    except _UNREADABLE as error:
        logger.error("support callback: the key could not be read (%s)", type(error).__name__)
        raise refusal(503, UNAVAILABLE) from None
    if key is None:
        raise refusal(401, UNAUTHORIZED)
    checked = signing.verify(
        method="POST", target=target, api_key=headers[signing.API_KEY_HEADER], key_version=version,
        timestamp=headers[signing.TIMESTAMP_HEADER], request_id=headers[signing.REQUEST_ID_HEADER],
        signature=headers[signing.SIGNATURE_HEADER], body=body, now=_clock(),
        secrets={key.key_version: key.secret},
    )
    if checked == signing.UNAVAILABLE:
        raise refusal(503, UNAVAILABLE)
    if checked != signing.ACCEPTED:
        raise refusal(401, UNAUTHORIZED)
    return key


# -- the callback ----------------------------------------------------------------


def _callback(body: bytes, public_id: str) -> dict[str, Any]:
    """The callback's fields, the message cut to 500 characters; else 422."""
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        raise refusal(422, INVALID) from None
    if not isinstance(parsed, dict):
        raise refusal(422, INVALID)
    callback_id, outcome, invocation_id = parsed.get("callback_id"), parsed.get("outcome"), parsed.get("invocation_id")
    pending_id, message = parsed.get("pending_id"), parsed.get("message")
    if not isinstance(callback_id, str) or not CALLBACK_ID.fullmatch(callback_id):
        raise refusal(422, INVALID)
    if not isinstance(outcome, str) or outcome not in actions.CALLBACK_STATUSES:
        raise refusal(422, INVALID)
    if not isinstance(invocation_id, str):
        raise refusal(422, INVALID)
    if pending_id is not None and (not isinstance(pending_id, str) or not 1 <= len(pending_id) <= MAX_PENDING_ID_CHARS):
        raise refusal(422, INVALID)
    if message is not None and not isinstance(message, str):
        raise refusal(422, INVALID)
    if message is not None and len(message) > MAX_MESSAGE_CHARS:
        logger.warning(
            "support callback from %s: a message of %d characters cut to %d", public_id, len(message),
            MAX_MESSAGE_CHARS,
        )
        message = message[:MAX_MESSAGE_CHARS]
    return {
        "invocation_id": invocation_id, "outcome": outcome, "callback_id": callback_id, "pending_id": pending_id,
        "message": message,
    }


def _record(key: integrations.InboundKey, fields: dict[str, Any], unix: float) -> actions.Called | None:
    with _engine().begin() as connection:
        return actions.record_callback(
            connection, integration_id=key.integration_id, now=datetime.fromtimestamp(unix), **fields
        )


def _stored(key: integrations.InboundKey, fields: dict[str, Any]) -> actions.Called | None:
    try:
        return _record(key, fields, _clock())
    except _UNREADABLE as error:
        logger.error("support callback from %s: not stored (%s)", key.public_id, type(error).__name__)
        raise refusal(503, UNAVAILABLE) from None


@router.post(CONFIRMATION)
async def confirmation(request: Request) -> JSONResponse:
    body = await read_body(request)
    headers = _signed_headers(request)
    key = await run_in_threadpool(_verified, headers, _target(request), body)
    fields = _callback(body, key.public_id)
    if not INVOCATION_ID.fullmatch(fields["invocation_id"]):
        logger.info("support callback from %s: no such card", key.public_id)
        raise refusal(404, NO_SUCH_ACTION)
    called = await run_in_threadpool(_stored, key, fields)
    if called is None:
        logger.info("support callback from %s: no such card", key.public_id)
        raise refusal(404, NO_SUCH_ACTION)
    logger.info("support callback from %s: %s, %s", key.public_id, fields["outcome"], called.outcome)
    return JSONResponse({"status": "ok"}, headers=NO_STORE)
