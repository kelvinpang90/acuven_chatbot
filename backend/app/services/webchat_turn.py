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
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import sqlalchemy as sa

from app.bots import registry as bots_registry
from app.bots.registry import BotConfig
from app.routers.chat import GREETING_SUFFIX
from app.services import ai_failure, audit, human_request, language, llm, webchat_visitor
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

# A bot that cannot be read: the database, not the bot, is missing.
_BOT_UNREADABLE = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)


@dataclass(frozen=True)
class Sent:
    """What became of a sentence: `OK` with the reply and the person mark, or why there is none."""

    outcome: str
    reply: str | None = None
    person: bool = False


@dataclass(frozen=True)
class Opened:
    """A conversation opened: `OK` with its credential (left out of repr), or why not."""

    outcome: str
    credential: str | None = field(default=None, repr=False)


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


def _answered_already(profile: UserProfile, message_id: str) -> Sent | None:
    last = profile.web_last
    if last is not None and last.message_id == message_id:
        return Sent(OK, last.reply, last.person)
    return None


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
    again = _answered_already(profile, message_id)
    if again is not None:
        return again

    try:
        with webchat_limits.conversation(channel, profile.key_id, message_id):
            # Read again: the sentence before may have been written while this one waited.
            try:
                profile = webchat_visitor.find(credential)
            except webchat_visitor.VisitorUnavailable:
                return Sent(UNAVAILABLE)
            if profile is None:
                return Sent(CONVERSATION_ENDED)
            again = _answered_already(profile, message_id)
            if again is not None:
                return again
            with webchat_limits.processing_slot():
                counted = webchat_limits.count_message(channel, profile.key_id, source)
                if counted != OK:
                    return Sent(counted)
                return _answer(bot, profile, message_id, text)
    except ConversationBusy as busy:
        return Sent(STILL_ANSWERING if busy.same_message else ANSWERING_ANOTHER)
    except NoSlot:
        return Sent(BUSY)


def _answer(bot: BotConfig, profile: UserProfile, message_id: str, text: str) -> Sent:
    """Steps 6 to 9, the conversation held and the sentence counted."""
    audit.forget_arrival()
    audit.begin_for(profile, audit.WEBCHAT)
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
            reply = llm.get_web_reply(bot, profile.language, profile.history, on_failure=failed.append)
            if not failed:
                ai_failure.answered(profile)
            elif ai_failure.needs_a_person(profile, failed[0]):
                # No handover here (4.4): the WhatsApp button, as when asked for.
                reply = human_request.WEB_CHAT_REPLY.pick(profile.language)
                person = True
        profile.add_message("assistant", reply)
        audit.record_message("assistant", reply)
        profile.web_last = WebLast(message_id=message_id, reply=reply, person=person)
        kept = user_store.save(profile, only_if_present=True)
    finally:
        audit.close()
    if not kept:
        logger.info("web chat visitor %s was answered, and their record not written back", profile.key_id)
    return Sent(OK, reply, person)


def open_conversation(channel: resolve.ResolvedChannel, source: object, language_: object) -> Opened:
    """Open a conversation in the window's `language_` for a visitor at `source`, once the source's day allows."""
    with resolve.serving(channel):
        try:
            bot = _bot(channel)
        except _BOT_UNREADABLE:
            return Opened(UNAVAILABLE)
        if bot is None:
            return Opened(NOT_AVAILABLE)
        if webchat_limits.count_new_conversation(channel, source) != OK:
            return Opened(DAY)
        try:
            credential = webchat_visitor.start(language=window_language(language_), bot_id=bot.id)
        except webchat_visitor.VisitorUnavailable:
            return Opened(UNAVAILABLE)
    return Opened(OK, credential)


def recall(channel: resolve.ResolvedChannel, credential: object) -> Recalled:
    """The conversation's context as the window shows it again: no greeting, which is not in it."""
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
    return Recalled(OK, tuple({"role": m.role, "content": m.content} for m in profile.history))
