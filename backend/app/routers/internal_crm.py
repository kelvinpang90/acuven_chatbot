"""The CRM's way in: its notice that a visitor's owner changed.

`POST /internal/crm/owner` (CHAT-TASK-103, DESIGN_CRM_LINK section 7). The CRM
signs each request the way we sign our events to it (`services/crm_events.py`),
with a key of its own. The signature does not cover the path, so the body
names its own `type`, and a body meant for anything else is refused.

Only reachable inside the shared Docker networks -- neither nginx in front of
this service forwards `/internal/` -- but the signature is the gate, not the
network. This file is the gate; what a notice that is through does is
`services/crm_owner.py`.

The CRM's replies, templates and hand-backs that came in here before are the
workbench's now (DESIGN_CRM_LINK section 7, CHAT-TASK-153).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError, field_validator, model_validator

from app.config import settings
from app.conversations import store as conversation_store
from app.services import crm_owner, phone

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/crm")

# How far the CRM's timestamp may be from our clock, either way, in seconds.
SIGNATURE_WINDOW_SECONDS = 300

# What the CRM sends after normalising a number: digits only, no `+`. ASCII
# digits on purpose -- `\d` would let Arabic-Indic digits through.
_PHONE = re.compile(r"[0-9]{8,15}")
_TIMESTAMP = re.compile(r"[0-9]{1,12}")


def _now() -> float:
    return time.time()


class Visitor(BaseModel):
    """A number or a BSUID, one alone too -- the CRM sends one notice per
    identifier (DESIGN_CRM_LINK section 14, point 3). One of the two is
    required: with neither there is nobody to look up."""

    phone: str | None = None
    bsuid: str | None = None

    @field_validator("phone")
    @classmethod
    def _normalised_number(cls, value: str | None) -> str | None:
        if value is not None and not _PHONE.fullmatch(value):
            raise ValueError("phone must be 8-15 digits, as the CRM normalises it")
        return value

    @field_validator("bsuid")
    @classmethod
    def _a_bsuid_or_nothing(cls, value: str | None) -> str | None:
        if value is not None and not phone.is_bsuid(value):
            raise ValueError("bsuid is not one")
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _someone(self) -> "Visitor":
        if not (self.phone or self.bsuid):
            raise ValueError("phone or bsuid is required")
        return self


class OwnerRequest(BaseModel):
    """`POST /internal/crm/owner`. Unknown keys are ignored.

    `owner_ref` must be there, null for no owner; it and `owner_set_at` are
    checked by `conversation_store.crm_owner`, as the owner in an event's
    answer is.
    """

    type: Literal["owner_changed"]
    visitor: Visitor
    owner_ref: str | None
    owner_set_at: str

    @model_validator(mode="after")
    def _an_owner(self) -> "OwnerRequest":
        # Says which of the two, never the value.
        conversation_store.crm_owner(self.owner_ref, self.owner_set_at)
        return self


def _secrets() -> list[str]:
    return [secret for secret in (settings.crm_send_secret, settings.crm_send_secret_previous) if secret]


def _refuse(reason: str) -> HTTPException:
    # Says why, for whoever reads the log; never the key or the signature.
    logger.warning("internal crm: refused a request: %s", reason)
    return HTTPException(status_code=401, detail="Bad signature")


async def _verified_body(request: Request) -> bytes:
    """The raw body, once it is proven to be from the CRM. Raises otherwise.

    In the order the contract's status codes imply: no key configured is 503
    before anything is read; a signature that does not check out is 401 before
    the body is parsed, so nobody unsigned learns from a 422 what a valid body
    looks like.

    Checked over the raw bytes, because those are what the CRM signed -- which
    is why the route reads the body itself rather than declaring a model
    FastAPI would parse first.
    """
    if not settings.crm_send_secret:
        raise HTTPException(status_code=503, detail="CRM_SEND_SECRET is not configured")

    timestamp = request.headers.get("X-Acuven-Timestamp", "")
    signature = request.headers.get("X-Acuven-Signature", "")
    if not _TIMESTAMP.fullmatch(timestamp):
        raise _refuse("no usable X-Acuven-Timestamp")
    if abs(_now() - int(timestamp)) > SIGNATURE_WINDOW_SECONDS:
        raise _refuse("timestamp more than 300 seconds off -- check both clocks")
    if not signature.startswith("sha256="):
        raise _refuse("no sha256= X-Acuven-Signature")

    body = await request.body()
    signed = f"{timestamp}.".encode("utf-8") + body
    # Bytes on both sides: `compare_digest` raises on a non-ASCII str, and a
    # header is whatever the caller put in it. Starlette decodes headers as
    # latin-1, so this always round-trips.
    received = signature.removeprefix("sha256=").encode("latin-1")
    for secret in _secrets():
        expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected.encode("ascii"), received):
            return body
    raise _refuse("signature does not match -- check CRM_SEND_SECRET against the CRM's CHATBOT_SEND_SECRET")


def _parsed(model: type[BaseModel], body: bytes) -> BaseModel:
    try:
        return model.model_validate_json(body)
    except ValidationError as invalid:
        # Where and why, without echoing the input back: it is a customer's
        # number and an owner.
        problems = [{"loc": list(error["loc"]), "msg": error["msg"]} for error in invalid.errors()]
        logger.error("internal crm: the CRM sent a malformed %s: %s", model.__name__, problems)
        raise HTTPException(status_code=422, detail=problems) from None


@router.post("/owner")
async def owner(request: Request) -> JSONResponse:
    """Write the owner the CRM gave a visitor (DESIGN_CRM_LINK 6.1 point 2, section 7).

    Async only to read the raw body; the write is the database's, so it runs
    on the threadpool.
    """
    parsed = _parsed(OwnerRequest, await _verified_body(request))
    owner_ref, set_at = conversation_store.crm_owner(parsed.owner_ref, parsed.owner_set_at)
    status, body = await run_in_threadpool(
        crm_owner.set_owner,
        phone=parsed.visitor.phone,
        bsuid=parsed.visitor.bsuid,
        owner_ref=owner_ref,
        set_at=set_at,
        now=datetime.fromtimestamp(_now()),
    )
    return JSONResponse(status_code=status, content=body)
