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

Members and cards (CHAT-TASK-217, DESIGN_INTEGRATION.md 9 and 15.18). What the
switch (`business_systems_enabled`) turns on is app.services.webchat_turn's
(CHAT-TASK-216) and app.services.webchat_actions'; this turns their outcomes
into status codes.

- `GET /config` has `identity` (the switch on and the channel with an identity
  key stored, nothing opened) and `actions` (the switch on); off, both false
  and nothing more is read. A database that cannot say is 503 unavailable.
- `POST /conversations` takes a `token`: left out, null or empty, the
  anonymous conversation as before; text, a member's, whose answer has
  `expires_in` too; anything else 422, the switch on or off. Off, a token is
  403 identity_refused, never a conversation opened anonymously instead.
- `POST /messages` answers with `action`, the card the sentence made or
  null, and `held`.
- `POST /identity` and the cards' four paths are the second router's,
  `actions_router`, which `main.py` mounts only with the switch on as well;
  off, they are the framework's own 404. The writes among them are checked
  as the writes above, and a card's id not in its form is 404 no_such_action
  before anything is read.
- A press not let through whose card the flow read still waiting answers the
  reason alone, 409, 429 or 503: the card was certainly not sent, and the
  window keeps the one it has. One the flow cannot say of, or unavailable
  without a card, is 503 unsure for confirm and cancel, never told as not
  sent. "Seen" and the list answer unavailable as it is.
- A card gives the window 15.6's fields and no others: no customer, no
  integration, no number of the other side's. The token, the credential and
  what a card says are never logged.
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
from app.config import settings
from app.integrations import actions, channel_identity
from app.integrations import service as integrations
from app.routers.workbench import (
    CROSS_SITE_REQUEST,
    INVALID_REQUEST,
    NO_STORE,
    check_media_type,
    json_object,
    refusal,
    source_address,
)
from app.services import webchat_actions as cards
from app.services import webchat_turn as turn
from app.services import webchat_visitor
from app.services.webchat_limits import DAY, MINUTE, OK
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

PREFIX = "/api/widget/v1"
router = APIRouter(prefix=PREFIX)
# The paths the business systems' switch turns on (15.18): mounted by `main.py` only with it on.
actions_router = APIRouter(prefix=PREFIX)

# A write's body, in bytes; a sentence's least and most characters, trimmed.
MAX_BODY_BYTES = 8 * 1024
MIN_TEXT_CHARS = 1
MAX_TEXT_CHARS = 1000
# A message_id as the browser's crypto.randomUUID makes it, either case.
MESSAGE_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
# A card's id, an invocation id as it is stored: a UUID in lower case.
ACTION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# WhatsApp's own short link, followed by the channel's number in digits.
WHATSAPP_LINK = "https://wa.me/"
BEARER = "bearer"

# What each outcome of the flow answers with: its status, and its code as it is.
STATUS = {
    turn.CONVERSATION_ENDED: 401,
    turn.IDENTITY_EXPIRED: 403,
    turn.IDENTITY_REFUSED: 403,
    turn.NOT_AVAILABLE: 404,
    cards.NO_SUCH_ACTION: 404,
    turn.STILL_ANSWERING: 409,
    turn.ANSWERING_ANOTHER: 409,
    turn.ANOTHER_PERSON: 409,
    MINUTE: 429,
    DAY: 429,
    turn.UNAVAILABLE: 503,
    turn.BUSY: 503,
    cards.UNSURE: 503,
}

# What a confirm or a cancel answers as it is when it has no card: the rest is UNSURE (15.18).
_TOLD_WITHOUT_A_CARD = (
    cards.CONVERSATION_ENDED, cards.IDENTITY_EXPIRED, cards.NOT_AVAILABLE, cards.NO_SUCH_ACTION,
)

# A bot that cannot be read: the database, not the bot, is missing.
_BOT_UNREADABLE = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)

# The paths, for the preflights refused below.
CONFIG = "/config"
CONVERSATIONS = "/conversations"
MESSAGES = "/messages"
END = "/conversations/end"
IDENTITY = "/identity"
ACTIONS = "/actions"
CONFIRM = "/actions/{action_id}/confirm"
CANCEL = "/actions/{action_id}/cancel"
SEEN = "/actions/{action_id}/seen"


def _refused(outcome: str):
    return refusal(STATUS[outcome], outcome)


def _engine():
    return tenancy_db.runtime_engine()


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


def _token(body: dict, *, required: bool) -> str | None:
    """A body's `token`: text, None for null, empty or (unless `required`) left out; else 422."""
    if "token" not in body and required:
        raise refusal(422, INVALID_REQUEST)
    token = body.get("token")
    if token is not None and not isinstance(token, str):
        raise refusal(422, INVALID_REQUEST)
    return token or None


def _action_id(action_id: str) -> str:
    """A card's id in its form; else 404 no_such_action, as a card never made, before anything is read."""
    if not ACTION_ID.fullmatch(action_id):
        raise _refused(cards.NO_SUCH_ACTION)
    return action_id


def card(shown: actions.Shown | None) -> dict | None:
    """A card as the window is given it (15.6, 15.18): these fields and no others."""
    if shown is None:
        return None
    return {
        "id": shown.invocation_id,
        "status": shown.status,
        "code": shown.error_code,
        "summary": shown.summary,
        "result": shown.result_text,
        "expires_in": shown.expires_in,
        "can_recheck": shown.can_recheck,
        "member": shown.member,
        "seen": shown.seen,
    }


# -- the channel and its bot -------------------------------------------------------


async def _channel(request: Request, *, unavailable: str = turn.UNAVAILABLE) -> resolve.ResolvedChannel:
    """The active web chat channel of the request's site_key, on an active tenant; else 404, or 503 `unavailable`."""
    site_key = request.query_params.get("site_key")
    if not isinstance(site_key, str) or not resolve.SITE_KEY.fullmatch(site_key):
        raise _refused(turn.NOT_AVAILABLE)
    try:
        channel = await run_in_threadpool(resolve.find_web_channel, site_key)
    except resolve.ChannelUnavailable as error:
        # Its message names the site_key, which is public, and no secret.
        logger.warning("web chat: %s", error)
        raise _refused(unavailable) from None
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


def _configured(channel: resolve.ResolvedChannel) -> tuple[str, BotConfig | None, bool]:
    """The channel's bot as `_bot` has it, and whether members are recognised on the channel (15.18).

    With the switch on, whether an identity key is stored, nothing opened: a
    key that does not open keeps no anonymous visitor out. Off, nothing more
    is read.
    """
    outcome, bot = _bot(channel)
    if outcome != OK or not settings.business_systems_enabled:
        return outcome, bot, False
    try:
        with _engine().connect() as connection:
            keyed = channel_identity.has_identity_key(connection, channel.id)
    except integrations.NotFound:
        return turn.NOT_AVAILABLE, None, False
    except _BOT_UNREADABLE as error:
        logger.error("web chat channel %s: whether it has an identity key could not be read (%s)", channel.id,
                     type(error).__name__)
        return turn.UNAVAILABLE, None, False
    return OK, bot, keyed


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
    outcome, bot, keyed = await run_in_threadpool(_configured, channel)
    if outcome != OK:
        raise _refused(outcome)
    return JSONResponse(
        {
            "name": getattr(bot.name, lang),
            "greeting": turn.greeting(bot, lang),
            "quick_questions": [getattr(question, lang) for question in bot.quick_questions],
            "whatsapp_url": whatsapp_url(channel),
            "privacy_url": channel.privacy_url,
            "identity": keyed,
            "actions": bool(settings.business_systems_enabled),
        },
        headers=NO_STORE,
    )


@router.post(CONVERSATIONS)
async def open_conversation(request: Request) -> JSONResponse:
    """A new conversation in the window's language, and its credential; a member's with a `token`."""
    body = await _written(request)
    token = _token(body, required=False)
    channel = await _channel(request)
    opened = await run_in_threadpool(
        turn.open_conversation, channel, source_address(request), body.get("language"), token
    )
    if opened.outcome != OK:
        raise _refused(opened.outcome)
    answer = {"credential": opened.credential}
    if token is not None:
        answer["expires_in"] = opened.expires_in
    return JSONResponse(answer, status_code=201, headers=NO_STORE)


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
    return JSONResponse(
        {"reply": sent.reply, "person": sent.person, "action": card(sent.action), "held": sent.held},
        headers=NO_STORE,
    )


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


# -- the business systems' paths (15.18) -------------------------------------------


def _pressed(pressed: cards.Pressed, *, sure: bool) -> JSONResponse:
    """What a press came to, as the window is answered.

    200 with the card as it is now, and why the press did not get through
    when it did not. A card still waiting that the press did not reach is the
    reason alone. Without a card, a confirm or a cancel (`sure` false) says
    only what is certain: the rest is UNSURE, never "not sent".
    """
    if pressed.outcome == cards.OK and pressed.card is not None:
        return JSONResponse({"action": card(pressed.card), "not_through": pressed.not_through}, headers=NO_STORE)
    if pressed.card is not None and pressed.outcome in STATUS:
        raise _refused(pressed.outcome)
    if sure and pressed.outcome in STATUS:
        raise _refused(pressed.outcome)
    if not sure and pressed.outcome in _TOLD_WITHOUT_A_CARD:
        raise _refused(pressed.outcome)
    raise _refused(cards.UNSURE if not sure else turn.UNAVAILABLE)


@actions_router.post(IDENTITY)
async def renew_identity(request: Request) -> JSONResponse:
    """The conversation's identity renewed with a `token`; null or empty, nobody signed in."""
    token = _token(await _written(request), required=True)
    channel = await _channel(request)
    renewed = await run_in_threadpool(turn.renew, channel, _credential(request), token)
    if renewed.outcome != OK:
        raise _refused(renewed.outcome)
    return JSONResponse({"expires_in": renewed.expires_in}, headers=NO_STORE)


@actions_router.get(ACTIONS)
async def list_actions(request: Request) -> JSONResponse:
    """The window's cards, oldest first."""
    channel = await _channel(request)
    listed = await run_in_threadpool(cards.window_cards, channel, _credential(request))
    if listed.outcome != cards.OK:
        raise _refused(listed.outcome)
    return JSONResponse({"actions": [card(one) for one in listed.cards]}, headers=NO_STORE)


@actions_router.post(CONFIRM)
async def confirm_action(request: Request, action_id: str) -> JSONResponse:
    """The window pressed "confirm", or "check again"."""
    await _written(request)
    invocation_id = _action_id(action_id)
    channel = await _channel(request, unavailable=cards.UNSURE)
    pressed = await run_in_threadpool(
        cards.confirm, channel, _credential(request), source_address(request), invocation_id
    )
    return _pressed(pressed, sure=False)


@actions_router.post(CANCEL)
async def cancel_action(request: Request, action_id: str) -> JSONResponse:
    """The window pressed "cancel"."""
    await _written(request)
    invocation_id = _action_id(action_id)
    channel = await _channel(request, unavailable=cards.UNSURE)
    pressed = await run_in_threadpool(cards.cancel, channel, _credential(request), invocation_id)
    return _pressed(pressed, sure=False)


@actions_router.post(SEEN)
async def seen_action(request: Request, action_id: str) -> JSONResponse:
    """The window showed the card's result."""
    await _written(request)
    invocation_id = _action_id(action_id)
    channel = await _channel(request)
    pressed = await run_in_threadpool(cards.seen, channel, _credential(request), invocation_id)
    return _pressed(pressed, sure=True)


for _path in (IDENTITY, ACTIONS, CONFIRM, CANCEL, SEEN):
    actions_router.add_api_route(_path, _no_preflight, methods=["OPTIONS"], include_in_schema=False)
