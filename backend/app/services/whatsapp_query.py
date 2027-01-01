"""What a WhatsApp sentence may look up, as the model's tools, and one lookup (CHAT-TASK-241).

DESIGN_CAPABILITY_PACKS.md 7 and 14.1, beside app.services.webchat_query; this
asks no model. app.services.llm's `get_reply` gives the offer's tools to its
loop, after the bot's own (14.2); nothing hands it an offer yet.

`offer` is what the sentence may use now: 15.8's "usable now" for the bot the
conversation is using (its menu number differs from one conversation to the
next) and the channel's tenant, with only those app.integrations.packs'
`on_whatsapp` gives -- the catalog pack's three roles, at `read` and needing no
member. The rest are neither offered nor named; one with no role is not
offered either, since its answer would be kept in three places unknown. With
no channel, a bot that names no capability, or `BUSINESS_SYSTEMS_ENABLED`
off, it is None and no database is read. A database that cannot be read is an
offer with no tools, `unreadable`, told apart from one with nothing usable.

The offer is the sentence's and keeps its count: at most `SENTENCE_REQUESTS`
requests sent (`no_more` after), its answers at most `SENTENCE_BYTES` of UTF-8
together (`too_much` for one that would go past), and `SENTENCE_SECONDS` from
its first lookup (`unavailable` after). The bot's own tools, and the loop's
eight turns, are not counted here.

`look_up` runs one `read`, each step only once the one before passed: the name
among the tools offered, the input against the schema, the sentence's count,
the conversation's id, and the capability read again -- no longer usable, no
longer on WhatsApp by `on_whatsapp`, it is `unavailable` and nothing is sent.
The request's conversation is `whatsapp`, with the conversation's id and the
web chat's locale; the customer is none, and neither the customer's number nor
name is sent. The answer is read as the web chat's is
(app.services.webchat_query's `reading`): checked, what is not sold here
withheld, and every "none" the same words.

Each lookup gives the text for the model, whole, and the copy the console and
the history keep: a role's answer found is app.integrations.trim's, at most
`trim.MAX_KEPT_CHARS` characters with its wrapping; not available, no more or
too much is marked `could_not_check`, for app.services.llm to keep its
`COULD_NOT_CHECK_EARLIER` instead (that module imports this one); the rest is
kept as told, for the loop to cut as it cuts any tool's. No tool_calls row is
written here: the loop writes it, as for the bot's own tools.

Nothing raises for the business system, the database or a missing id; the log
names the error's type alone. What the business system answered is in no log
line or repr.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from app.bots.registry import BotConfig
from app.config import settings
from app.integrations import actions, capabilities, client, inputs, packs, trim
from app.integrations import manifest as manifests
from app.services import webchat_query
from app.services import webchat_action_text as text
from app.services.user_store import UserProfile
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# The contract's conversation channel (contract 4.1).
CONVERSATION_CHANNEL = "whatsapp"
# A sentence's requests sent, answers' bytes together, and seconds from its first lookup (14.1).
SENTENCE_REQUESTS = 6
SENTENCE_BYTES = webchat_query.SENTENCE_BYTES
SENTENCE_SECONDS = 50.0

# Why the model is not given an answer, and what it is to say: the web chat's, of a customer, and with no button.
NO_SUCH_TOOL = webchat_query.NO_SUCH_TOOL
BAD_INPUT = webchat_query.BAD_INPUT
UNAVAILABLE = webchat_query.UNAVAILABLE
NOT_FOUND = webchat_query.NOT_FOUND
TOO_MUCH = webchat_query.TOO_MUCH
NO_MORE = webchat_query.NO_MORE
SAY = {
    NO_SUCH_TOOL: "There is no such tool.",
    BAD_INPUT: "Correct the input, or ask the customer for what is missing.",
    UNAVAILABLE: (
        "This cannot be looked up right now. Say so plainly. If you have a tool that brings in a person, offer that."
    ),
    NOT_FOUND: "Nothing was found. Say it could not be found with what they gave, and nothing about why.",
    TOO_MUCH: "That is too much for one question. Ask the customer to narrow it down.",
    NO_MORE: "Nothing more can be looked up for this message. Answer with what you have.",
}
# Those that hold for their own turn only: the history keeps llm's COULD_NOT_CHECK_EARLIER instead.
COULD_NOT_CHECK = (UNAVAILABLE, NO_MORE, TOO_MUCH)

_DATABASE_ERRORS = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)
# What wraps a role's answer for the model and in the copy kept, beside the answer itself.
_WRAPPING = len(webchat_query.encoded({"ok": True, "data": None})) - len("null")


@dataclass
class Offer:
    """What a sentence may use now, and what it has used: requests sent, bytes of answers, and when its first
    lookup began (the clock's, None before it). `bot_id` is the bot's id in the database, None when there is no
    active one. The repr shows neither the channel nor the conversation."""

    channel: resolve.ResolvedChannel = field(repr=False)
    bot_id: int | None
    conversation_id: str | None = field(repr=False)
    locale: str
    tools: tuple[webchat_query.Tool, ...] = ()
    unreadable: bool = False
    sent: int = 0
    bytes: int = 0
    started: float | None = None

    def tool(self, name: object) -> webchat_query.Tool | None:
        return next((tool for tool in self.tools if tool.name == name), None)


@dataclass(frozen=True)
class Looked:
    """What one lookup came to: the text for the model, whole; the copy kept for the console and the history;
    the role; a role's answer as withheld, None for none; whether the history is to keep llm's
    `COULD_NOT_CHECK_EARLIER` instead; and whether a request was sent. The repr shows no text."""

    text: str = field(repr=False)
    kept: str = field(repr=False)
    role: str | None = None
    data: Any = field(default=None, repr=False)
    could_not_check: bool = False
    sent: bool = False


# The one clock here, as app.services.webchat_query's. Tests.
_clock = time.time
# What the client's attempts go through; None is its own. Tests.
_transport_factory = None


def _engine():
    return tenancy_db.runtime_engine()


# --- the texts


def said(reason: str) -> str:
    """The fixed words for `reason` (14.1)."""
    return webchat_query.encoded({"ok": False, "reason": reason, "say": SAY[reason]})


def _size(words: str) -> int:
    return len(words.encode("utf-8"))


def _fixed(reason: str, role: str | None = None, *, sent: bool = False) -> Looked:
    words = said(reason)
    return Looked(words, words, role, could_not_check=reason in COULD_NOT_CHECK, sent=sent)


def kept_copy(role: str, data: Any) -> str:
    """A role's answer as kept: trim's copy, at most `trim.MAX_KEPT_CHARS` characters with its wrapping."""
    return webchat_query.encoded({"ok": True, "data": trim.trim_answer(role, data, trim.MAX_KEPT_CHARS - _WRAPPING)})


# --- what the sentence may use


def _bot_id(tenant_id: int, bot_key: str) -> int | None:
    """The bot's id in the database, if it is there and active. A database that cannot be read raises."""
    bot = capabilities.BOT
    with _engine().connect() as connection:
        row = connection.execute(
            sa.select(bot.c.id, bot.c.status).where(bot.c.tenant_id == tenant_id, bot.c.bot_key == bot_key)
        ).first()
    return row.id if row is not None and row.status == capabilities.ACTIVE else None


def _tool(usable: capabilities.Usable) -> webchat_query.Tool | None:
    if usable.input_schema is None:
        return None
    return webchat_query.Tool(usable.name, webchat_query.tool_description(usable), json.loads(usable.input_schema),
                              usable)


def _given(usable: capabilities.Usable) -> bool:
    return packs.on_whatsapp(usable.capability.role, usable.effective_risk, usable.requires_customer) is None


def offer(channel: resolve.ResolvedChannel | None, bot: BotConfig | None, profile: UserProfile) -> Offer | None:
    """What the sentence of `profile`, with `bot` on the WhatsApp `channel`, may use now (14.1).

    None, with no database read, for no channel, no bot naming a capability, or
    the switch off. Read now, never through a cache (I-8).
    """
    if channel is None or bot is None or not bot.capabilities or not settings.business_systems_enabled:
        return None
    made = Offer(channel, None, profile.conversation_id, text.language_of(profile.language))
    try:
        made.bot_id = _bot_id(channel.tenant_id, bot.id)
        if made.bot_id is None:
            return made
        with _engine().connect() as connection:
            usable = capabilities.usable_capabilities(connection, tenant_id=channel.tenant_id, bot_id=made.bot_id)
    except (*_DATABASE_ERRORS, capabilities.service.NotFound) as error:
        logger.error("WhatsApp channel %s: what the sentence may use could not be read (%s)", channel.id,
                     type(error).__name__)
        made.unreadable = True
        return made
    made.tools = tuple(tool for tool in (_tool(one) for one in usable if _given(one)) if tool is not None)
    return made


# --- one lookup


def look_up(offered: Offer, name: object, input: object) -> Looked:
    """One lookup the model asked for: `name` with `input`, in the sentence `offered` is (14.1).

    Counts it in `offered`. Nothing raises for the business system, the
    database or a missing id.
    """
    tool = offered.tool(name)
    if tool is None:
        return _fixed(NO_SUCH_TOOL)
    role = tool.usable.capability.role
    problems = inputs.check_input(tool.usable.capability.input_schema, input)
    if problems:
        words = webchat_query.encoded({"ok": False, "reason": BAD_INPUT, "say": SAY[BAD_INPUT], "errors": problems})
        return Looked(words, words, role)
    if offered.sent >= SENTENCE_REQUESTS:
        return _fixed(NO_MORE, role)
    unix = _clock()
    if offered.started is None:
        offered.started = unix
    seconds_left = SENTENCE_SECONDS - (unix - offered.started)
    if seconds_left <= 0:
        return _fixed(UNAVAILABLE, role)
    if not offered.conversation_id:
        logger.error("WhatsApp channel %s: %s was not looked up (no conversation id)", offered.channel.id, tool.name)
        return _fixed(UNAVAILABLE, role)
    try:
        with _engine().connect() as connection:
            ready = capabilities.usable_capability(connection, tenant_id=offered.channel.tenant_id,
                                                   bot_id=offered.bot_id, name=tool.name)
    except (*_DATABASE_ERRORS, LookupError, capabilities.service.NotFound) as error:
        logger.error("WhatsApp channel %s: %s could not be looked at (%s)", offered.channel.id, tool.name,
                     type(error).__name__)
        return _fixed(UNAVAILABLE, role)
    if ready is None or not _given(ready.capability):
        return _fixed(UNAVAILABLE, role)
    return _sent(offered, ready, input, seconds_left, unix)


def _sent(offered: Offer, ready: capabilities.Ready, input: object, seconds_left: float, unix: float) -> Looked:
    usable = ready.capability
    invocation_id = actions.new_invocation_id(datetime.fromtimestamp(unix))
    offered.sent += 1
    started = time.monotonic()
    try:
        answer = client.invoke(
            ready.endpoint, usable.name, invocation_id=invocation_id, risk=manifests.READ,
            tenant_ref=usable.tenant_ref,
            conversation=client.Conversation(offered.conversation_id, CONVERSATION_CHANNEL, offered.locale),
            customer=None, input=input, seconds_left=seconds_left, transport_factory=_transport_factory,
        )
    except Exception as error:  # noqa: BLE001 - not available, whatever it was; the type alone is logged
        logger.error("integration %s: %s, invocation %s, was not looked up (%s)", usable.public_id, usable.name,
                     invocation_id, type(error).__name__)
        answer = client.Answer(client.UNSURE)
    took = round((time.monotonic() - started) * 1000)
    looked = _told(usable, answer, input, offered)
    logger.info("integration %s: %s, invocation %s, on WhatsApp came to %s in %s ms", usable.public_id, usable.name,
                invocation_id, webchat_query.OK if looked.data is not None else webchat_query.ERROR, took)
    return looked


def _told(usable: capabilities.Usable, answer: client.Answer, input: object, offered: Offer) -> Looked:
    """What the model is told of the answer, and the copy kept; its bytes counted in `offered`."""
    role = usable.capability.role
    read = webchat_query.reading(usable, answer, input)
    if read.reason is not None:
        return _fixed(read.reason, role, sent=True)
    words = webchat_query.encoded(read.told)
    size = _size(words)
    if offered.bytes + size > SENTENCE_BYTES:
        return _fixed(TOO_MUCH, role, sent=True)
    offered.bytes += size
    if read.ok and read.data is not None:
        return Looked(words, kept_copy(role, read.data), role, read.data, sent=True)
    return Looked(words, words, role, sent=True)
