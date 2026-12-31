"""What the web chat does with a visitor's sentence, and with opening and reading back a conversation (CHAT-TASK-167).

DESIGN_WEB_CHAT.md 5.1 steps 2 to 9 and section 13 rules 3 to 6. The parts are
the earlier tasks': the visitor and their record (app.services.webchat_visitor),
the limits, the lock and the slots (app.services.webchat_limits), asking for a
person and its fixed answer (app.services.human_request) and the web reply
(`llm.get_web_reply`). This strings them together; nothing calls it yet, and
CHAT-TASK-168 turns what it answers into status codes.

The caller has found the channel, enabled, by its site_key. Everything here
runs in a turn on it (`resolve.serving`), so the records, counts and lock are
filed under it. A channel whose bot is gone or disabled is a channel that is
not available, as one disabled is.

A sentence goes: the visitor's record (none and unreadable told apart); the
same `message_id` as the record's last answer is that answer again, counted,
asked and filed nowhere; the conversation's lock (this sentence and another
told apart); the record read again under the lock and the last answer looked
at again, and the record read then is the one answered from; a processing
slot; the limits. The lock and the slot are given back however the sentence
is left, an exception included.

Refused by a limit, nothing is filed and the model is not asked. Otherwise the
visitor's words are filed, after the greeting when this is the conversation's
first sentence. The greeting is filed only, never put in the context: the
window shows it from `GET /config` above whatever is read back. It is made in
the record's language before the visitor's words move that language on, so
the line filed is the line the window showed. A visitor asking for a person
gets the fixed answer and its mark, and the model is not asked; anyone else
gets the web reply. A call that failed, with the interface switched on, marks
the record (`ai_failure.needs_a_person`); stopped, or the second in a row, it
is the same fixed answer and mark instead of the apology. One answered clears
the mark (DESIGN_AI_INTERFACE.md 4.4). The answer is filed, and the record written back with the
context and the last answer only if it is still there (rule 5): a conversation
ended meanwhile, or a Redis gone, costs the record, not the visitor the answer.

The rows go through app.services.audit, channel `webchat`, in a turn the
whole answer long; a database that will not take them is answered all the
same (A-5). No `customer_conversation` row, no handover, no CRM, no console
event. The visitor's words, the credential and the source are never logged;
the visitor's id may be.

Business systems and members (CHAT-TASK-216, DESIGN_INTEGRATION.md 5, 6 and
15.17):

- A member's conversation has its identity looked at first, when a sentence
  is sent and when the conversation is read back, the switch
  (`business_systems_enabled`) on or off: expired is IDENTITY_EXPIRED, one
  Redis cannot say of UNAVAILABLE, and nothing is given or counted. A
  sentence looks before the lock, and again under it once the record is read
  again, before the counts; a sentence sent again that has its answer
  already is looked at too. An anonymous conversation's is never asked of
  Redis.
- The model is asked through app.services.webchat_loop when the switch is on,
  the bot lists capabilities and app.services.webchat_query offers at least
  one (a name alone too); otherwise, or when what it may use cannot be read
  (an error logged), through the web reply as before. The sentence's 50
  seconds start the moment the lock is taken. Asking for a person is decided
  before either.
- An answer has the card the sentence made (`action`) and whether one was
  held back (`held`); the last answer keeps the card's id and `held`, and a
  sentence sent again is given the card as it is now
  (app.services.webchat_actions' `card_now`), or none and `held` when it
  cannot be read. With the switch off it is not read: no card, not held.
- A member's conversation is opened with a token: the switch off is the
  token refused, the same answer, counted nowhere; on, the source's new
  conversation is counted (DAY when full), then app.services.webchat_identity
  opens it. Opened, it has the seconds until its identity expires.
- Renewing has its own answer for each of 15.12's five; passed, the record
  is read again for the seconds left, None for an anonymous one, and one not
  to be read, or expired by then, is UNAVAILABLE.
- Ending a conversation looks at no identity, and is not here.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field

import sqlalchemy as sa

from app.bots import registry as bots_registry
from app.bots.registry import BotConfig
from app.config import settings
from app.integrations import actions
from app.routers.chat import GREETING_SUFFIX
from app.services import (
    ai_failure,
    audit,
    human_request,
    language,
    llm,
    webchat_actions,
    webchat_identity,
    webchat_loop,
    webchat_query,
    webchat_visitor,
)
from app.services.language import EN, MS, ZH
from app.services.user_store import UserProfile, WebLast, user_store
from app.services.webchat_limits import DAY, OK, ConversationBusy, NoSlot, webchat_limits
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# What a call answers, besides `OK` and the limits' `MINUTE` and `DAY` (which
# `send` passes on as the limits answer them). Named as section 13 names the
# codes the interface gives for them.
CONVERSATION_ENDED = "conversation_ended"
NOT_AVAILABLE = "not_available"
UNAVAILABLE = "unavailable"
BUSY = "busy"
STILL_ANSWERING = "still_answering"
ANSWERING_ANOTHER = "answering_another"
# And for a member's conversation, as DESIGN_INTEGRATION.md 9 names them.
IDENTITY_EXPIRED = "identity_expired"
IDENTITY_REFUSED = "identity_refused"
ANOTHER_PERSON = "another_person"

# A bot that cannot be read: the database, not the bot, is missing.
_BOT_UNREADABLE = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)

# Renewing's five (15.12), as the window is answered.
_RENEWED = {
    webchat_identity.PASSED: OK,
    webchat_identity.REJECTED: IDENTITY_REFUSED,
    webchat_identity.NOT_THIS_MEMBER: ANOTHER_PERSON,
    webchat_identity.GONE: CONVERSATION_ENDED,
    webchat_identity.UNAVAILABLE: UNAVAILABLE,
}

# The wall's clock, for the identity. Tests.
_wall = time.time


def _engine():
    return tenancy_db.runtime_engine()


@dataclass(frozen=True)
class Sent:
    """What became of a sentence: `OK` with the reply, the person mark, the card it made and whether one was held
    back, or why there is none."""

    outcome: str
    reply: str | None = None
    person: bool = False
    action: actions.Shown | None = None
    held: bool = False


@dataclass(frozen=True)
class Opened:
    """A conversation opened: `OK` with its credential (left out of repr), and a member's the seconds until their
    identity expires; or why not."""

    outcome: str
    credential: str | None = field(default=None, repr=False)
    expires_in: int | None = None


@dataclass(frozen=True)
class Renewed:
    """A conversation's identity renewed: `OK` with the seconds until it expires, None for an anonymous one; or
    why not."""

    outcome: str
    expires_in: int | None = None


@dataclass(frozen=True)
class Recalled:
    """A conversation read back: `OK` with its context, oldest first, or why not."""

    outcome: str
    messages: tuple[dict, ...] = ()


def window_language(value: object) -> str:
    """The window's language: `en`, `zh` or `ms`, anything else `en` (section 13)."""
    return value if value in (EN, ZH, MS) else EN


def greeting(bot: BotConfig, language_: str | None) -> str:
    """The greeting in `language_`, as the operator's web chat makes it: the bot's disclaimer and a line of welcome."""
    lang = window_language(language_)
    disclaimer = getattr(bot.disclaimer, lang, None) or bot.disclaimer.en
    return f"{disclaimer}\n\n{GREETING_SUFFIX[lang]}"


def _bot(channel: resolve.ResolvedChannel) -> BotConfig | None:
    """The channel's bot, if it is there and active. A database that cannot be read raises."""
    if not channel.bot_key:
        return None
    return bots_registry.tenant_bot(channel.tenant_slug, channel.bot_key)


def _identity(channel: resolve.ResolvedChannel, profile: UserProfile) -> str | None:
    """Why a member's conversation is not to be answered now, or None: anonymous, or the member still valid.

    An anonymous one is never asked of Redis.
    """
    now = webchat_identity.who(profile, channel_id=channel.id, unix_now=_wall())
    if now.kind == webchat_identity.EXPIRED:
        return IDENTITY_EXPIRED
    if now.kind == webchat_identity.UNAVAILABLE:
        return UNAVAILABLE
    return None


def _answered_already(channel: resolve.ResolvedChannel, profile: UserProfile, message_id: str) -> Sent | None:
    """The last answer again, with the card it made as it is now; None when it is another sentence's."""
    last = profile.web_last
    if last is None or last.message_id != message_id:
        return None
    if not settings.business_systems_enabled:
        return Sent(OK, last.reply, last.person)
    if last.action is None:
        return Sent(OK, last.reply, last.person, held=last.held)
    card = webchat_actions.card_now(channel, profile, last.action)
    # Not to be read, the window asks for its cards itself.
    return Sent(OK, last.reply, last.person, action=card, held=card is None)


def _offered(bot: BotConfig, channel: resolve.ResolvedChannel, profile: UserProfile) -> webchat_query.Offer | None:
    """What the sentence may use, when the model is asked through the loop (15.16); None for the web reply."""
    if not settings.business_systems_enabled or not bot.capabilities:
        return None
    try:
        offered = webchat_query.offer(channel, profile)
    except webchat_query.Unreadable as error:
        # The message names the type alone.
        logger.error("web chat channel %s: answered without its capabilities: %s", channel.id, error)
        return None
    if not offered.tools and not offered.signed_in_only:
        return None
    return offered


def send(channel: resolve.ResolvedChannel, credential: object, source: object,
         message_id: str, text: str) -> Sent:
    """Answer `text`, the visitor's sentence `message_id`, from `source` on `channel`."""
    with resolve.serving(channel):
        sent = _send(channel, credential, source, message_id, text)
    if sent.outcome != OK:
        logger.info("web chat channel %s did not answer a sentence: %s", channel.id, sent.outcome)
    return sent


def _send(channel, credential, source, message_id, text) -> Sent:
    try:
        bot = _bot(channel)
    except _BOT_UNREADABLE:
        return Sent(UNAVAILABLE)
    if bot is None:
        return Sent(NOT_AVAILABLE)
    try:
        profile = webchat_visitor.find(credential)
    except webchat_visitor.VisitorUnavailable:
        return Sent(UNAVAILABLE)
    if profile is None:
        return Sent(CONVERSATION_ENDED)
    refused = _identity(channel, profile)
    if refused is not None:
        return Sent(refused)
    again = _answered_already(channel, profile, message_id)
    if again is not None:
        return again

    try:
        with webchat_limits.conversation(channel, profile.key_id, message_id):
            # The sentence's 50 seconds start here (T-2).
            started = webchat_loop.now()
            # Read again: the sentence before may have been written while this one waited.
            try:
                profile = webchat_visitor.find(credential)
            except webchat_visitor.VisitorUnavailable:
                return Sent(UNAVAILABLE)
            if profile is None:
                return Sent(CONVERSATION_ENDED)
            # And the member looked at again: their identity may have expired while this one waited.
            refused = _identity(channel, profile)
            if refused is not None:
                return Sent(refused)
            again = _answered_already(channel, profile, message_id)
            if again is not None:
                return again
            with webchat_limits.processing_slot():
                counted = webchat_limits.count_message(channel, profile.key_id, source)
                if counted != OK:
                    return Sent(counted)
                return _answer(bot, channel, profile, message_id, text, started)
    except ConversationBusy as busy:
        return Sent(STILL_ANSWERING if busy.same_message else ANSWERING_ANOTHER)
    except NoSlot:
        return Sent(BUSY)


def _answer(bot: BotConfig, channel: resolve.ResolvedChannel, profile: UserProfile, message_id: str, text: str,
            started: float) -> Sent:
    """Steps 6 to 9, the conversation held since `started` and the sentence counted."""
    audit.forget_arrival()
    audit.begin_for(profile, audit.WEBCHAT)
    card, held = None, False
    try:
        if not profile.history:
            audit.record_message("assistant", greeting(bot, profile.language))
        language.remember(profile, text)
        profile.add_message("user", text)
        audit.record_message("user", text)
        person = human_request.asked_for_a_person(text)
        if person:
            reply = human_request.WEB_CHAT_REPLY.pick(profile.language)
        else:
            failed: list[BaseException] = []
            offered = _offered(bot, channel, profile)
            if offered is None:
                reply = llm.get_web_reply(bot, profile.language, profile.history, on_failure=failed.append)
            else:
                answered = webchat_loop.answer(bot, channel, profile, offered, started=started)
                reply, card, held = answered.reply, answered.card, answered.held
                if answered.failure is not None:
                    failed.append(answered.failure)
            if not failed:
                ai_failure.answered(profile)
            elif ai_failure.needs_a_person(profile, failed[0]):
                # No handover here (4.4): the WhatsApp button, as when asked for.
                reply = human_request.WEB_CHAT_REPLY.pick(profile.language)
                person = True
        profile.add_message("assistant", reply)
        audit.record_message("assistant", reply)
        profile.web_last = WebLast(
            message_id=message_id, reply=reply, person=person,
            action=card.invocation_id if card is not None else None, held=held,
        )
        kept = user_store.save(profile, only_if_present=True)
    finally:
        audit.close()
    if not kept:
        logger.info("web chat visitor %s was answered, and their record not written back", profile.key_id)
    return Sent(OK, reply, person, action=card, held=held)


def open_conversation(channel: resolve.ResolvedChannel, source: object, language_: object,
                      token: object = None) -> Opened:
    """Open a conversation in the window's `language_` for a visitor at `source`, once the source's day allows.

    With a `token` (not None and not empty), a member's conversation (15.17):
    the switch off, the token is refused and nothing is counted.
    """
    with resolve.serving(channel):
        try:
            bot = _bot(channel)
        except _BOT_UNREADABLE:
            return Opened(UNAVAILABLE)
        if bot is None:
            return Opened(NOT_AVAILABLE)
        member = token is not None and token != ""
        if member and not settings.business_systems_enabled:
            return Opened(IDENTITY_REFUSED)
        if webchat_limits.count_new_conversation(channel, source) != OK:
            return Opened(DAY)
        if member:
            return _open_member(channel, bot, token, window_language(language_))
        try:
            credential = webchat_visitor.start(language=window_language(language_), bot_id=bot.id)
        except webchat_visitor.VisitorUnavailable:
            return Opened(UNAVAILABLE)
    return Opened(OK, credential)


def _open_member(channel: resolve.ResolvedChannel, bot: BotConfig, token: object, language_: str) -> Opened:
    """A member's conversation opened as 15.12 has it, in the turn on the channel; the source counted already."""
    unix = _wall()
    try:
        with _engine().connect() as connection:
            opened = webchat_identity.open_member(
                connection, channel_id=channel.id, token=token, language=language_, bot_id=bot.id, unix_now=unix,
            )
    except _BOT_UNREADABLE as error:
        logger.error("web chat channel %s: a member's conversation was not opened (%s)", channel.id,
                     type(error).__name__)
        return Opened(UNAVAILABLE)
    if opened.outcome == webchat_identity.REJECTED:
        return Opened(IDENTITY_REFUSED)
    if opened.outcome != webchat_identity.PASSED:
        return Opened(UNAVAILABLE)
    return Opened(OK, opened.credential, expires_in=math.ceil(opened.expires - unix))


def renew(channel: resolve.ResolvedChannel, credential: object, token: object) -> Renewed:
    """Renew the identity of the credential's conversation with `token`, None or "" for nobody signed in (15.12).

    Passed, the record is read again for the seconds left: None for an
    anonymous conversation; one not to be read, or expired by then,
    UNAVAILABLE, and the window asks for a new token when it tries again.
    """
    with resolve.serving(channel):
        try:
            bot = _bot(channel)
        except _BOT_UNREADABLE:
            return Renewed(UNAVAILABLE)
        if bot is None:
            return Renewed(NOT_AVAILABLE)
        unix = _wall()
        try:
            with _engine().connect() as connection:
                renewed = webchat_identity.renew(
                    connection, channel_id=channel.id, credential=credential, token=token, unix_now=unix,
                )
        except _BOT_UNREADABLE as error:
            logger.error("web chat channel %s: a conversation was not renewed (%s)", channel.id,
                         type(error).__name__)
            return Renewed(UNAVAILABLE)
        if renewed != webchat_identity.PASSED:
            return Renewed(_RENEWED[renewed])
        try:
            profile = webchat_visitor.find(credential)
        except webchat_visitor.VisitorUnavailable:
            return Renewed(UNAVAILABLE)
        if profile is None:
            return Renewed(CONVERSATION_ENDED)
        now = webchat_identity.who(profile, channel_id=channel.id, unix_now=_wall())
    if now.kind == webchat_identity.ANONYMOUS:
        return Renewed(OK)
    if now.kind == webchat_identity.MEMBER:
        return Renewed(OK, now.seconds_left)
    return Renewed(UNAVAILABLE)


def recall(channel: resolve.ResolvedChannel, credential: object) -> Recalled:
    """The conversation's context as the window shows it again: no greeting, which is not in it.

    A member's only while their identity is valid, the switch on or off.
    """
    with resolve.serving(channel):
        try:
            bot = _bot(channel)
        except _BOT_UNREADABLE:
            return Recalled(UNAVAILABLE)
        if bot is None:
            return Recalled(NOT_AVAILABLE)
        try:
            profile = webchat_visitor.find(credential)
        except webchat_visitor.VisitorUnavailable:
            return Recalled(UNAVAILABLE)
        if profile is None:
            return Recalled(CONVERSATION_ENDED)
        refused = _identity(channel, profile)
    if refused is not None:
        return Recalled(refused)
    return Recalled(OK, tuple({"role": m.role, "content": m.content} for m in profile.history))
