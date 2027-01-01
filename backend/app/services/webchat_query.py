"""What a web chat conversation may look up, as the model's tools, and one lookup (CHAT-TASK-214).

DESIGN_INTEGRATION.md 6 (T-4, T-5, T-7), 15.15; SUPPORT_CONTRACT_V1.md 12.4
and 12.5. From checking the model's input to the text the model reads; this
asks no model, and nothing calls it yet: the loop that does is 15.16's.

`offer` is what a conversation may use now: 15.8's "usable now", without the
roles app.integrations.packs says are not in conversations yet, which are
neither offered nor named. One needing no member is a tool for everyone; one
needing a member is a tool in a member's conversation, and in an anonymous one
only a name, for the model to say it can be done once signed in to the website
-- and not even that on a channel with no identity key stored, where signing
in would not help. Whether there is one is only whether it is stored
(app.integrations.channel_identity's `has_identity_key`): a member's
conversation carries on after its key is revoked, until its identity expires.
A tool's name is the capability's, its description the title (English, else
Chinese, else Malay; the name for none), a line break and the manifest's
description, its input schema the manifest's text of it, with the properties'
descriptions. The order is the bot's configuration's, the same each time.

`look_up` runs one `read`, each step only once the one before passed:

1. the name among the tools the sentence began with;
2. the input against the schema (app.integrations.inputs), the places and
   rules told to the model when it does not keep to it;
3. in a member's conversation, the record and the identity read again: gone,
   expired or not to be told all stop it, a capability needing no member as
   much as one that does;
4. the capability read again (15.8's "only one"): no longer usable, no longer
   a `read`, or needing a member in an anonymous conversation, it is not
   available;
5. the request, with a new invocation id, and the customer only where 15.8
   says the integration is sent who they are and the conversation is a
   member's.

An answer with a role is checked (app.integrations.answers' `check_answer`,
with the input sent) and what is not sold here withheld, with the kinds the
operator opened; its `display` is not given. A "none" the check takes, one
product withheld, a `NOT_FOUND`, and an orders or refunds pack's
`NOT_ALLOWED`, all come to the same words, never the other side's message
(contract 12.4). One with no role is given as it came.

A sentence's answers come to at most `SENTENCE_BYTES` of UTF-8: the caller
says how many it has used, and an answer that would go past it is
`too_much`, those given before left as they were. Only what the business
system's answers become counts, not the fixed words.

Every text for the model has each lone surrogate made U+FFFD first, and its
JSON keeps Chinese as it is. A request handed to the contract's client is
sent, whatever came of it: it has its `tool_calls` row, with the name, the
input, ok or not and the time taken, and an output of the bytes given to the
model only. What the business system answered is in no row, log line,
exception or repr, nor the customer, nor the key; no console event is sent.
The database or the client failing is "not available", never raised.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa

from app.integrations import actions, answers, capabilities, channel_identity, client, inputs
from app.integrations import manifest as manifests
from app.integrations import packs
from app.services import audit, webchat_identity
from app.services import webchat_action_text as text
from app.services.user_store import UserProfile, user_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# The contract's conversation channel, and how a member here was verified (contract 4.1).
CONVERSATION_CHANNEL = "webchat"
VERIFIED_VIA = "webchat_token"
# A sentence's answers, together (T-5).
SENTENCE_BYTES = 32 * 1024

# Why the model is not given an answer, and what it is to say (15.15).
NO_SUCH_TOOL = "no_such_tool"
BAD_INPUT = "bad_input"
SIGNED_OUT = "signed_out"
UNAVAILABLE = "unavailable"
NOT_FOUND = "NOT_FOUND"
TOO_MUCH = "too_much"
NO_MORE = "no_more"
ONE_AT_A_TIME = "one_at_a_time"
NOT_DONE = "not_done"
SAY = {
    NO_SUCH_TOOL: "There is no such tool.",
    BAD_INPUT: "Correct the input, or ask the visitor for what is missing.",
    SIGNED_OUT: "The visitor's sign-in has lapsed. Ask them to sign in to the website again.",
    UNAVAILABLE: "This cannot be looked up right now. Say so, and that they can use the WhatsApp button.",
    NOT_FOUND: "Nothing was found. Say it could not be found with what they gave, and nothing about why.",
    TOO_MUCH: "That is too much for one question. Ask the visitor to narrow it down.",
    NO_MORE: "Nothing more can be looked up for this message. Answer with what you have.",
    ONE_AT_A_TIME: "Only one request can be prepared at a time.",
    NOT_DONE: "This was not done.",
}

# The packs whose "not allowed" is "not found" (contract 12.4).
NOT_ALLOWED = "NOT_ALLOWED"
HIDDEN_PACKS = (packs.ORDERS, packs.REFUNDS)
# What a tool_calls row says of the lookup.
OK = "ok"
ERROR = "error"

_DATABASE_ERRORS = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)


class Unreadable(Exception):
    """What the conversation may use could not be read from the database; the message names its type only."""


@dataclass(frozen=True)
class Tool:
    """One capability the model is given as a tool; the repr shows the name only."""

    name: str
    description: str = field(repr=False)
    input_schema: dict = field(repr=False, compare=False)
    usable: capabilities.Usable = field(repr=False)

    def for_model(self) -> dict[str, Any]:
        """The tool as the model's client takes it."""
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


@dataclass(frozen=True)
class Offer:
    """What a conversation may use now: its tools, and the names of what it may do once signed in.

    `bot_id` is the bot's id in the database, None when there is no active one;
    `member` whether the conversation is a member's. The repr shows no title.
    """

    bot_id: int | None
    member: bool
    tools: tuple[Tool, ...] = ()
    signed_in_only: tuple[str, ...] = field(default=(), repr=False)

    def tool(self, name: object) -> Tool | None:
        return next((tool for tool in self.tools if tool.name == name), None)


@dataclass(frozen=True)
class Looked:
    """What one lookup came to: the text for the model, the bytes of it that count towards the sentence's
    `SENTENCE_BYTES`, and whether a request was sent. The repr shows no text."""

    text: str = field(repr=False)
    bytes: int = 0
    sent: bool = False


# The one clock here, as app.services.webchat_actions'.
_clock = time.time
# What the client's attempts go through; None is its own. Tests.
_transport_factory = None


def _engine():
    return tenancy_db.runtime_engine()


# --- the texts


def _clean(value: Any) -> Any:
    return capabilities._clean(value)


def encoded(value: Any) -> str:
    """`value` as JSON for the model: lone surrogates made U+FFFD, Chinese not escaped, no spaces."""
    return json.dumps(_clean(value), ensure_ascii=False, separators=(",", ":"))


def said(reason: str, **more: Any) -> str:
    """The fixed words for `reason` (15.15), with `more` after them."""
    return encoded({"ok": False, "reason": reason, "say": SAY[reason], **more})


def _size(words: str) -> int:
    return len(words.encode("utf-8"))


# --- what the conversation may use


def _bot_id(channel: resolve.ResolvedChannel) -> int | None:
    """The channel's bot's id in the database, if it is there and active. A database that cannot be read raises."""
    bot = capabilities.BOT
    with _engine().connect() as connection:
        row = connection.execute(
            sa.select(bot.c.id, bot.c.status).where(
                bot.c.tenant_id == channel.tenant_id, bot.c.bot_key == channel.bot_key
            )
        ).first()
    return row.id if row is not None and row.status == capabilities.ACTIVE else None


def _title(title: manifests.Title, order: tuple[str, ...], name: str) -> str:
    return next((getattr(title, language) for language in order if getattr(title, language)), name)


def tool_description(usable: capabilities.Usable) -> str:
    """The title, English first, a line break and the manifest's description; the name for no title."""
    title = _title(usable.capability.title, manifests.TITLE_LANGUAGES, usable.name)
    return _clean(f"{title}\n{usable.capability.description}")


def signed_in_name(usable: capabilities.Usable, language: object) -> str:
    """The title in the conversation's language, else English, else the one there is; the name for none."""
    first = text.language_of(language)
    order = tuple(dict.fromkeys((first, *manifests.TITLE_LANGUAGES)))
    return _clean(_title(usable.capability.title, order, usable.name))


def _tool(usable: capabilities.Usable) -> Tool | None:
    if usable.input_schema is None:
        return None
    return Tool(usable.name, tool_description(usable), json.loads(usable.input_schema), usable)


def offer(channel: resolve.ResolvedChannel, profile: UserProfile) -> Offer:
    """What the conversation of `profile`, on the web chat channel, may use now (15.15).

    Read now, never through a cache (I-8). A database that cannot be read is
    `Unreadable`.
    """
    member = profile.web_member is not None
    if not channel.bot_key:
        return Offer(None, member)
    try:
        bot_id = _bot_id(channel)
        if bot_id is None:
            return Offer(None, member)
        with _engine().connect() as connection:
            usable = capabilities.usable_capabilities(connection, tenant_id=channel.tenant_id, bot_id=bot_id)
            named = member or channel_identity.has_identity_key(connection, channel.id)
    except (*_DATABASE_ERRORS, capabilities.service.NotFound) as error:
        raise Unreadable(f"what the conversation may use could not be read ({type(error).__name__})") from None
    tools, names = [], []
    for one in usable:
        if one.capability.role in packs.NOT_IN_CONVERSATION_YET:
            continue
        if one.requires_customer and not member:
            if named:
                names.append(signed_in_name(one, profile.language))
            continue
        made = _tool(one)
        if made is not None:
            tools.append(made)
    return Offer(bot_id, member, tuple(tools), tuple(names))


# --- one lookup


def _pack(role: str | None) -> str | None:
    return packs.ROLES[role].pack if role in packs.ROLES else None


def _member_now(channel: resolve.ResolvedChannel, profile: UserProfile, unix: float) -> webchat_identity.Now | str:
    """Who a member's conversation is now, its record read again; or the reason to give the model instead."""
    try:
        fresh = user_store.get(profile.key_id)
        if user_store.offline():
            return UNAVAILABLE
    except Exception as error:  # noqa: BLE001 - not to be told, as Redis not answering is
        logger.error("web chat channel %s: a conversation could not be read again (%s)", channel.id,
                     type(error).__name__)
        return UNAVAILABLE
    if fresh is None or fresh.web_member != profile.web_member:
        return SIGNED_OUT
    now = webchat_identity.who(fresh, channel_id=channel.id, unix_now=unix)
    if now.kind == webchat_identity.EXPIRED:
        return SIGNED_OUT
    if now.kind != webchat_identity.MEMBER:
        return UNAVAILABLE
    return now


def _customer(usable: capabilities.Usable, now: webchat_identity.Now | None) -> client.Customer | None:
    """Who the customer is, only to the integration 15.8 says is sent it, and only for a member verified."""
    if not usable.sends_customer or now is None or now.member is None or now.verified_at is None:
        return None
    return client.Customer(now.member, VERIFIED_VIA, datetime.fromtimestamp(now.verified_at, tz=timezone.utc))


@dataclass(frozen=True)
class _Told:
    """An answer as the model is told it: the words, whether they count towards the sentence's bytes (the other
    side's words do, the fixed ones do not), and whether the lookup succeeded."""

    words: str = field(repr=False)
    counts: bool = False
    ok: bool = False


def _fixed(reason: str) -> _Told:
    return _Told(said(reason))


@dataclass(frozen=True)
class Reading:
    """What an answer came to, before any words: `reason`, the fixed words' to say instead (`UNAVAILABLE` or
    `NOT_FOUND`), or `told`, what the model is told of the other side's words, which count towards the sentence's
    bytes. `ok` is whether the lookup succeeded; `data` is then a role's answer checked and withheld, None for one
    with no role. app.services.whatsapp_query reads answers by it too. The repr shows no words."""

    reason: str | None = None
    told: dict | None = field(default=None, repr=False)
    ok: bool = False
    data: Any = field(default=None, repr=False)


def reading(usable: capabilities.Usable, answer: client.Answer, sent: object) -> Reading:
    """What an answer to the lookup of `usable` with the input `sent` came to; never raises."""
    if answer.outcome != client.ANSWERED:
        return Reading(UNAVAILABLE)
    role = usable.capability.role
    if answer.status == "error":
        if role is not None and (
            answer.error_code == NOT_FOUND or (answer.error_code == NOT_ALLOWED and _pack(role) in HIDDEN_PACKS)
        ):
            return Reading(NOT_FOUND)
        told = {"ok": False, "reason": answer.error_code}
        if answer.message is not None:
            told["message"] = answer.message
        return Reading(told=told)
    if answer.status != "ok":
        return Reading(UNAVAILABLE)
    if role is None:
        given = {"ok": True, "data": answer.data}
        if answer.display is not None:
            given["display"] = answer.display
        return Reading(told=given, ok=True)
    checked = answers.check_answer(role, answer.data, sent)
    if not checked.ok:
        # The place alone: the rule after it is ours, but a place is all the log needs.
        logger.error("integration %s: %s answered out of form at %s", usable.public_id, usable.name,
                     checked.problem.partition(":")[0])
        return Reading(UNAVAILABLE)
    if checked.data is None:
        return Reading(NOT_FOUND)
    withheld = answers.withhold_restricted(role, checked.data, usable.allowed_restricted)
    if withheld.forbidden_seen:
        logger.error("integration %s: %s answered a kind never sold in the chat", usable.public_id, usable.name)
    if withheld.data is None:
        return Reading(NOT_FOUND)
    return Reading(told={"ok": True, "data": withheld.data}, ok=True, data=withheld.data)


def _answered(usable: capabilities.Usable, answer: client.Answer, sent: object) -> _Told:
    """What the model is told of an answer to the lookup of `usable` with the input `sent`."""
    read = reading(usable, answer, sent)
    if read.reason is not None:
        return _fixed(read.reason)
    return _Told(encoded(read.told), counts=True, ok=read.ok)


def look_up(
    channel: resolve.ResolvedChannel,
    profile: UserProfile,
    offered: Offer,
    name: object,
    input: object,
    *,
    tool_use_id: str,
    seconds_left: float,
    used_bytes: int = 0,
) -> Looked:
    """One lookup the model asked for: `name` with `input`, in the sentence that began with `offered` (15.15).

    In a turn on the web chat channel, the conversation held; `seconds_left` is
    what the sentence has left, `used_bytes` what its answers have come to so
    far. Nothing raises for the business system, the database or Redis.
    """
    tool = offered.tool(name)
    if tool is None:
        return Looked(said(NO_SUCH_TOOL))
    problems = inputs.check_input(tool.usable.capability.input_schema, input)
    if problems:
        return Looked(said(BAD_INPUT, errors=problems))
    if not profile.conversation_id:
        raise ValueError("the sentence's conversation has no id yet")
    unix = _clock()
    now = None
    if offered.member:
        now = _member_now(channel, profile, unix)
        if isinstance(now, str):
            return Looked(said(now))
    try:
        with _engine().connect() as connection:
            ready = (
                capabilities.usable_capability(connection, tenant_id=channel.tenant_id, bot_id=offered.bot_id,
                                               name=tool.name)
                if offered.bot_id is not None else None
            )
    except (*_DATABASE_ERRORS, LookupError, capabilities.service.NotFound) as error:
        logger.error("web chat channel %s: %s could not be looked at (%s)", channel.id, tool.name,
                     type(error).__name__)
        return Looked(said(UNAVAILABLE))
    if (ready is None or ready.capability.effective_risk != manifests.READ
            or (ready.capability.requires_customer and not offered.member)):
        return Looked(said(UNAVAILABLE))
    return _sent(channel, profile, ready, input, now, tool_use_id, seconds_left, used_bytes, unix)


def _sent(channel, profile, ready, input, now, tool_use_id, seconds_left, used_bytes, unix) -> Looked:
    usable = ready.capability
    invocation_id = actions.new_invocation_id(datetime.fromtimestamp(unix))
    started = time.monotonic()
    try:
        answer = client.invoke(
            ready.endpoint, usable.name, invocation_id=invocation_id, risk=manifests.READ,
            tenant_ref=usable.tenant_ref,
            conversation=client.Conversation(profile.conversation_id, CONVERSATION_CHANNEL,
                                             text.language_of(profile.language)),
            customer=_customer(usable, now), input=input, seconds_left=seconds_left,
            transport_factory=_transport_factory,
        )
    except Exception as error:  # noqa: BLE001 - not available, whatever it was; the type alone is logged
        logger.error("integration %s: %s, invocation %s, was not looked up (%s)", usable.public_id, usable.name,
                     invocation_id, type(error).__name__)
        answer = client.Answer(client.UNSURE)
    took = round((time.monotonic() - started) * 1000)
    told = _answered(usable, answer, input)
    size = _size(told.words) if told.counts else 0
    if told.counts and used_bytes + size > SENTENCE_BYTES:
        told, size = _fixed(TOO_MUCH), 0
    _record(tool_use_id, usable.name, input, _size(told.words), took, told.ok)
    logger.info("integration %s: %s, invocation %s, came to %s in %s ms", usable.public_id, usable.name,
                invocation_id, OK if told.ok else ERROR, took)
    return Looked(told.words, size, True)


def _record(tool_use_id: str, name: str, input: object, size: int, took: int, given: bool) -> None:
    """The lookup's tool_calls row: its output the bytes given to the model, never what they were."""
    try:
        audit.record_tool_call(
            tool=name, tool_use_id=tool_use_id, input=_clean(input if isinstance(input, dict) else {"value": input}),
            output=json.dumps({"bytes": size}), duration_ms=took, status=OK if given else ERROR,
        )
    except Exception as error:  # noqa: BLE001 - the answer stands; the type alone is logged
        logger.error("a lookup of %s was not filed (%s)", name, type(error).__name__)
