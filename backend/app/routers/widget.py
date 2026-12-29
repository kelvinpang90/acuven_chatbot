"""The web chat window's five endpoints (CHAT-TASK-168).

DESIGN_WEB_CHAT.md section 5, W-6, section 3 on the two layers of the source
check, and section 13's table of the endpoints. Mounted only when
WEB_CHAT_ENABLED is on, on either instance (`main.py`); off, every path here is
the framework's own 404. What a sentence, a new conversation and a reading back
do is app.services.webchat_turn's (CHAT-TASK-167); this turns its outcomes into
status codes.

Every endpoint names its channel with the `site_key` query parameter. One not
in the channel service's form is not looked up. No such channel, a channel or
a tenant not active, and a channel whose bot is gone or disabled are one and
the same 404 not_available, never told apart; a database that cannot be read
is 503 unavailable. The credential is `Authorization: Bearer …`.

The three that write (`POST /conversations`, `POST /messages`,
`POST /conversations/end`) are refused 403 cross_site_request unless
Sec-Fetch-Site is `same-origin`, or, without that header, an Origin whose host
is the request's Host: the window is always on this host, and a site on the
same domain is `same-site`, which the workbench's check lets through. Then
not JSON is 415 unsupported_media_type, and a body past 8 KB or not a JSON
object 422 invalid_request. A sentence's `message_id` is a UUID and its `text`,
trimmed, 1 to 1000 characters that encode as UTF-8: JSON escapes can spell a
lone surrogate, which Redis and MySQL would refuse with an exception that
takes both stores, shared with WhatsApp, offline for half a minute. Other
fields are ignored. None of these refusals reads or writes anything.

No answer grants any cross-origin access, and a preflight is 405. Every
answer carries Cache-Control: no-store, and an error is `{"detail": <code>}`.

Every database, Redis and model call runs on the threadpool, never on the
event loop; the channel's context variable is entered inside the function the
worker runs (`resolve.serving`), as one set on the event loop would not reach
it. `GET /config` reads the channel and its bot and nothing else: it writes
and counts nothing. The credential, the visitor's words and the source are
never logged.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

import sqlalchemy as sa
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from app.bots import registry as bots_registry
from app.bots.registry import BotConfig
from app.routers.workbench import (
    CROSS_SITE_REQUEST,
    INVALID_REQUEST,
    NO_STORE,
    check_media_type,
    json_object,
    refusal,
    source_address,
)
from app.services import webchat_turn as turn
from app.services import webchat_visitor
from app.services.webchat_limits import DAY, MINUTE, OK
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

PREFIX = "/api/widget/v1"
router = APIRouter(prefix=PREFIX)

# A write's body, in bytes; a sentence's least and most characters, trimmed.
MAX_BODY_BYTES = 8 * 1024
MIN_TEXT_CHARS = 1
MAX_TEXT_CHARS = 1000
# A message_id as the browser's crypto.randomUUID makes it, either case.
MESSAGE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
# WhatsApp's own short link, followed by the channel's number in digits.
WHATSAPP_LINK = "https://wa.me/"
BEARER = "bearer"

# What each outcome of the flow answers with: its status, and its code as it is.
STATUS = {
    turn.CONVERSATION_ENDED: 401,
    turn.NOT_AVAILABLE: 404,
    turn.STILL_ANSWERING: 409,
    turn.ANSWERING_ANOTHER: 409,
    MINUTE: 429,
    DAY: 429,
    turn.UNAVAILABLE: 503,
    turn.BUSY: 503,
}

# A bot that cannot be read: the database, not the bot, is missing.
_BOT_UNREADABLE = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)

# The paths, for the preflights refused below.
CONFIG = "/config"
CONVERSATIONS = "/conversations"
MESSAGES = "/messages"
END = "/conversations/end"


def _refused(outcome: str):
    return refusal(STATUS[outcome], outcome)


# -- the request -----------------------------------------------------------------


def check_same_origin(request: Request) -> None:
    """Sec-Fetch-Site `same-origin`; without it, an Origin on the request's Host. Else 403."""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        if fetch_site.strip().lower() != "same-origin":
            raise refusal(403, CROSS_SITE_REQUEST)
        return
    origin = request.headers.get("origin", "")
    host = request.headers.get("host", "").strip().lower()
    try:
        parts = urlsplit(origin.strip())
    except ValueError:
        raise refusal(403, CROSS_SITE_REQUEST) from None
    if parts.scheme not in ("http", "https") or parts.path or not host or parts.netloc.lower() != host:
        raise refusal(403, CROSS_SITE_REQUEST)


async def _written(request: Request) -> dict:
    """A write's body: from this origin, JSON, an object of at most 8 KB."""
    check_same_origin(request)
    check_media_type(request)
    return await json_object(request, MAX_BODY_BYTES)


def _credential(request: Request) -> str | None:
    """The bearer credential as given; None without one. Its form is the visitor module's to judge."""
    scheme, _, value = request.headers.get("authorization", "").strip().partition(" ")
    if scheme.lower() != BEARER or not value.strip():
        return None
    return value.strip()


def _sentence(body: dict) -> tuple[str, str]:
    """A sentence's message_id and its text, trimmed; else 422."""
    message_id, text = body.get("message_id"), body.get("text")
    if not isinstance(message_id, str) or not MESSAGE_ID.fullmatch(message_id):
        raise refusal(422, INVALID_REQUEST)
    if not isinstance(text, str):
        raise refusal(422, INVALID_REQUEST)
    text = text.strip()
    if not MIN_TEXT_CHARS <= len(text) <= MAX_TEXT_CHARS:
        raise refusal(422, INVALID_REQUEST)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise refusal(422, INVALID_REQUEST) from None
    return message_id, text


# -- the channel and its bot -------------------------------------------------------


async def _channel(request: Request) -> resolve.ResolvedChannel:
    """The active web chat channel of the request's site_key, on an active tenant; else 404, or 503."""
    site_key = request.query_params.get("site_key")
    if not isinstance(site_key, str) or not resolve.SITE_KEY.fullmatch(site_key):
        raise _refused(turn.NOT_AVAILABLE)
    try:
        channel = await run_in_threadpool(resolve.find_web_channel, site_key)
    except resolve.ChannelUnavailable as error:
        # Its message names the site_key, which is public, and no secret.
        logger.warning("web chat: %s", error)
        raise _refused(turn.UNAVAILABLE) from None
    if channel is None or channel.status != resolve.ACTIVE or channel.tenant_status != resolve.ACTIVE:
        raise _refused(turn.NOT_AVAILABLE)
    return channel


def _bot(channel: resolve.ResolvedChannel) -> tuple[str, BotConfig | None]:
    """The channel's bot when it is there and active, or why there is none to answer with."""
    if not channel.bot_key:
        return turn.NOT_AVAILABLE, None
    try:
        bot = bots_registry.tenant_bot(channel.tenant_slug, channel.bot_key)
    except _BOT_UNREADABLE:
        return turn.UNAVAILABLE, None
    return (OK, bot) if bot is not None else (turn.NOT_AVAILABLE, None)


def _end(channel: resolve.ResolvedChannel, credential: str | None) -> str:
    """End the credential's conversation on `channel`, in a turn on it."""
    with resolve.serving(channel):
        outcome, _ = _bot(channel)
        if outcome != OK:
            return outcome
        try:
            webchat_visitor.end(credential)
        except webchat_visitor.VisitorUnavailable:
            return turn.UNAVAILABLE
    return OK


def whatsapp_url(channel: resolve.ResolvedChannel) -> str | None:
    """The link to the channel's number on WhatsApp; None without a number."""
    return f"{WHATSAPP_LINK}{channel.contact_number}" if channel.contact_number else None


# -- the endpoints ---------------------------------------------------------------


@router.get(CONFIG)
async def config(request: Request) -> JSONResponse:
    """What the window shows before anything is said, in the window's language."""
    channel = await _channel(request)
    lang = turn.window_language(request.query_params.get("lang"))
    outcome, bot = await run_in_threadpool(_bot, channel)
    if outcome != OK:
        raise _refused(outcome)
    return JSONResponse(
        {
            "name": getattr(bot.name, lang),
            "greeting": turn.greeting(bot, lang),
            "quick_questions": [getattr(question, lang) for question in bot.quick_questions],
            "whatsapp_url": whatsapp_url(channel),
            "privacy_url": channel.privacy_url,
        },
        headers=NO_STORE,
    )


@router.post(CONVERSATIONS)
async def open_conversation(request: Request) -> JSONResponse:
    """A new conversation in the window's language, and its credential."""
    body = await _written(request)
    channel = await _channel(request)
    opened = await run_in_threadpool(
        turn.open_conversation, channel, source_address(request), body.get("language")
    )
    if opened.outcome != OK:
        raise _refused(opened.outcome)
    return JSONResponse({"credential": opened.credential}, status_code=201, headers=NO_STORE)


@router.get(MESSAGES)
async def read_messages(request: Request) -> JSONResponse:
    """The conversation's context, oldest first, as the window shows it again."""
    channel = await _channel(request)
    recalled = await run_in_threadpool(turn.recall, channel, _credential(request))
    if recalled.outcome != OK:
        raise _refused(recalled.outcome)
    return JSONResponse({"messages": list(recalled.messages)}, headers=NO_STORE)


@router.post(MESSAGES)
async def send_message(request: Request) -> JSONResponse:
    """Answer the visitor's sentence."""
    message_id, text = _sentence(await _written(request))
    channel = await _channel(request)
    sent = await run_in_threadpool(
        turn.send, channel, _credential(request), source_address(request), message_id, text
    )
    if sent.outcome != OK:
        raise _refused(sent.outcome)
    return JSONResponse({"reply": sent.reply, "person": sent.person}, headers=NO_STORE)


@router.post(END)
async def end_conversation(request: Request) -> Response:
    """End the conversation: 204, an ended one too."""
    await _written(request)
    channel = await _channel(request)
    outcome = await run_in_threadpool(_end, channel, _credential(request))
    if outcome != OK:
        raise _refused(outcome)
    return Response(status_code=204, headers=NO_STORE)


async def _no_preflight(request: Request) -> Response:
    """A preflight is refused, and says nothing of what another origin may do."""
    return Response(status_code=405, headers=NO_STORE)


for _path in (CONFIG, CONVERSATIONS, MESSAGES, END):
    router.add_api_route(_path, _no_preflight, methods=["OPTIONS"], include_in_schema=False)
