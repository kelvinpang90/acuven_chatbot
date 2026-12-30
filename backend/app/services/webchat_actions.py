"""A write's card in the web chat: cancelling it, "seen", the window's list, and the words filed (CHAT-TASK-196).

DESIGN_INTEGRATION.md 15.6 and 15.14. The parts are the earlier tasks': the
card's rules (app.integrations.actions), whose a conversation is now
(app.services.webchat_identity), the conversation's lock and the processing
slots (app.services.webchat_limits) and the visitor's record
(app.services.webchat_visitor). This strings them together; nothing calls it
yet: the window's interface is the fifteenth step's, and making a card and
pressing "confirm" are CHAT-TASK-197's, in this module too.

Every call runs in a turn on the web chat channel (`resolve.serving`), whose
bot is the one the cards' capabilities are judged for. Identity first, for
each of them: a member's conversation expired is IDENTITY_EXPIRED, one Redis
cannot say of UNAVAILABLE, a record not there CONVERSATION_ENDED, and nothing
is changed; a card not the asker's is NO_SUCH_ACTION, as one never made. The
conversation locked and words filed are the window's own now, never the one
the card was made in.

- Cancelling takes the lock, under `CANCEL_PREFIX` and the invocation id, and
  a slot, and counts nothing. Under the lock the record and the identity are
  read again, and 15.13's cancel runs in a transaction of its own. A `draft`
  cancelled has `cancelled` filed; one cancelled already, or one sent, is
  left and answered as it is now.
- Not getting through (the lock held, no slot, the database not writing) the
  card is read once first: one no longer a `draft` is answered as it is now,
  with why the press did not go through (`not_through`); a `draft` still
  waiting with the reason alone as the outcome; one that cannot even be read
  is UNSURE, never "not cancelled".
- "Seen" takes the lock, under `SEEN_PREFIX`, but no slot; held, it is
  ANSWERING_ANOTHER and the window reports again. A result `approved` or
  `rejected` has its line filed, `lapsed` and `expired` theirs with `again`,
  only when `seen_at` was written this time; `done` and `failed` none.
- The window's list is read without a lock.

Words are filed twice, as the assistant's: in the conversation's rows
(`chat_messages`, through app.services.audit) and in the record's context for
the model. A context still empty has neither, so that the greeting stays the
first row once the visitor speaks; the card shows the result, and the model
learns of it from the last five writes. Words not filed do not change the
answer; a line is logged. Logs name a capability, an invocation id, a status
and the time taken only: no input, summary, result text or member.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa

from app.integrations import actions, capabilities
from app.integrations import service as integrations
from app.services import audit, webchat_identity, webchat_visitor
from app.services import webchat_action_text as text
from app.services.user_store import UserProfile, user_store
from app.services.webchat_limits import ConversationBusy, NoSlot, webchat_limits
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# What a call answers. Named as DESIGN_WEB_CHAT.md section 13 and DESIGN_INTEGRATION.md 9 name the codes.
OK = "ok"
CONVERSATION_ENDED = "conversation_ended"
NOT_AVAILABLE = "not_available"
UNAVAILABLE = "unavailable"
IDENTITY_EXPIRED = "identity_expired"
NO_SUCH_ACTION = "no_such_action"
BUSY = "busy"
ANSWERING_ANOTHER = "answering_another"
# The card could not even be read after a press did not get through: whether it was is not known.
UNSURE = "unsure"

# What the lock holds while a card is cancelled or seen; confirming holds the invocation id itself (15.14).
CANCEL_PREFIX = "cancel:"
SEEN_PREFIX = "seen:"

_DATABASE_ERRORS = (tenancy_db.InstanceError, sa.exc.SQLAlchemyError)


@dataclass(frozen=True)
class Pressed:
    """What a press came to: `OK` and the card as it is now, or why not.

    With `OK`, `not_through` is why the press itself did not get through (the
    lock held, no slot, the database), the card being no longer a `draft`. A
    `draft` still waiting that the press did not reach has the reason as its
    outcome and the card. The card's repr shows nothing the customer or the
    other side wrote.
    """

    outcome: str
    card: actions.Shown | None = None
    not_through: str | None = None


@dataclass(frozen=True)
class Listed:
    """The window's cards (15.6), oldest first, or why there are none to give."""

    outcome: str
    cards: tuple[actions.Shown, ...] = ()


@dataclass(frozen=True)
class _Asker:
    """Who is asking, as read now: their record, the cards' `Who`, and the bot's id in the database."""

    profile: UserProfile = field(repr=False)
    who: actions.Who
    bot_id: int


# The one clock here; the database's moments are its local time, as app.integrations.service's `_now`.
_clock = time.time


def _moment(unix: float) -> datetime:
    return datetime.fromtimestamp(unix)


def _engine():
    return tenancy_db.runtime_engine()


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


def _asker(channel: resolve.ResolvedChannel, credential: object, unix: float) -> _Asker | str:
    """Who is asking now, or the outcome that says why nothing is to be done (15.14: identity first)."""
    if not channel.bot_key:
        return NOT_AVAILABLE
    try:
        profile = webchat_visitor.find(credential)
    except webchat_visitor.VisitorUnavailable:
        return UNAVAILABLE
    if profile is None:
        return CONVERSATION_ENDED
    now = webchat_identity.who(profile, channel_id=channel.id, unix_now=unix)
    if now.kind == webchat_identity.EXPIRED:
        return IDENTITY_EXPIRED
    if now.kind == webchat_identity.UNAVAILABLE:
        return UNAVAILABLE
    try:
        bot_id = _bot_id(channel)
    except _DATABASE_ERRORS as error:
        logger.error("web chat channel %s: its bot could not be read (%s)", channel.id, type(error).__name__)
        return UNAVAILABLE
    if bot_id is None:
        return NOT_AVAILABLE
    return _Asker(profile, actions.Who(channel.id, profile.conversation_id or "", now.member), bot_id)


def _read(asker: _Asker, invocation_id: str, now: datetime) -> actions.Card | None:
    with _engine().connect() as connection:
        return actions.read_card(connection, invocation_id=invocation_id, who=asker.who, bot_id=asker.bot_id, now=now)


def _not_through(asker: _Asker, invocation_id: str, reason: str, unix: float) -> Pressed:
    """A press that did not get through, answered from the card read once (15.14)."""
    now = _moment(unix)
    try:
        card = _read(asker, invocation_id, now)
    except _DATABASE_ERRORS as error:
        logger.error("a web chat card could not be read after a press did not go through (%s)", type(error).__name__)
        return Pressed(UNSURE)
    if card is None:
        return Pressed(NO_SUCH_ACTION)
    shown = actions.shown(card, now)
    if card.status == actions.DRAFT:
        return Pressed(reason, shown)
    return Pressed(OK, shown, not_through=reason)


def _logged(what: str, pressed: Pressed, started: float) -> Pressed:
    took = round((time.monotonic() - started) * 1000)
    if pressed.card is None:
        logger.info("web chat %s came to %s in %s ms", what, pressed.outcome, took)
    else:
        logger.info(
            "business action %s: %s came to %s, %s, in %s ms",
            pressed.card.invocation_id, what, pressed.outcome, pressed.card.status, took,
        )
    return pressed


# --- the words filed


def file_words(profile: UserProfile, words: str, invocation_id: str) -> bool:
    """File `words` as the assistant's in the conversation's rows and its context; whether the context took them.

    A context still empty has neither. Not filed, a line is logged and the
    caller answers all the same; a row the audit log drops it logs itself. In
    a turn on the channel, with the conversation held.
    """
    if not profile.history:
        return False
    try:
        audit.begin_for(profile, audit.WEBCHAT)
        try:
            audit.record_message("assistant", words)
        finally:
            audit.close()
        profile.add_message("assistant", words)
        kept = user_store.save(profile, only_if_present=True)
    except Exception as error:  # noqa: BLE001 - the answer stands; the type alone is logged
        logger.error("business action %s: its words were not filed (%s)", invocation_id, type(error).__name__)
        return False
    if not kept:
        logger.warning("business action %s: its words were not kept in the context", invocation_id)
    return bool(kept)


# --- cancelling


def cancel(channel: resolve.ResolvedChannel, credential: object, invocation_id: object) -> Pressed:
    """The window pressed "cancel" on the card `invocation_id` (15.14)."""
    started = time.monotonic()
    with resolve.serving(channel):
        pressed = _cancel(channel, credential, invocation_id)
    return _logged("cancel", pressed, started)


def _cancel(channel, credential, invocation_id) -> Pressed:
    unix = _clock()
    asker = _asker(channel, credential, unix)
    if isinstance(asker, str):
        return Pressed(asker)
    if not isinstance(invocation_id, str):
        return Pressed(NO_SUCH_ACTION)
    try:
        with webchat_limits.conversation(channel, asker.profile.key_id, CANCEL_PREFIX + invocation_id):
            with webchat_limits.processing_slot():
                return _cancel_held(channel, credential, invocation_id)
    except ConversationBusy:
        return _not_through(asker, invocation_id, ANSWERING_ANOTHER, _clock())
    except NoSlot:
        return _not_through(asker, invocation_id, BUSY, _clock())


def _cancel_held(channel, credential, invocation_id: str) -> Pressed:
    unix = _clock()
    # Read again: the sentence before may have changed the record, or the member gone, while this waited.
    asker = _asker(channel, credential, unix)
    if isinstance(asker, str):
        return Pressed(asker)
    now = _moment(unix)
    try:
        done = integrations._transaction(
            _engine(),
            lambda connection: actions.cancel(
                connection, invocation_id=invocation_id, who=asker.who, bot_id=asker.bot_id, now=now
            ),
        )
    except _DATABASE_ERRORS as error:
        logger.error("a web chat card could not be cancelled (%s)", type(error).__name__)
        return _not_through(asker, invocation_id, UNAVAILABLE, _clock())
    if done is None:
        return Pressed(NO_SUCH_ACTION)
    if done.before.stored == actions.DRAFT and done.card.stored != actions.DRAFT:
        words = text.after_cancel(done.card.stored, asker.profile.language)
        if words is not None:
            file_words(asker.profile, words, done.card.invocation_id)
    return Pressed(OK, actions.shown(done.card, now))


# --- seen


def seen(channel: resolve.ResolvedChannel, credential: object, invocation_id: object) -> Pressed:
    """The window showed the card `invocation_id`'s result (15.6, 15.14)."""
    started = time.monotonic()
    with resolve.serving(channel):
        pressed = _seen(channel, credential, invocation_id)
    return _logged("seen", pressed, started)


def _seen(channel, credential, invocation_id) -> Pressed:
    asker = _asker(channel, credential, _clock())
    if isinstance(asker, str):
        return Pressed(asker)
    if not isinstance(invocation_id, str):
        return Pressed(NO_SUCH_ACTION)
    try:
        with webchat_limits.conversation(channel, asker.profile.key_id, SEEN_PREFIX + invocation_id):
            return _seen_held(channel, credential, invocation_id)
    except ConversationBusy:
        return Pressed(ANSWERING_ANOTHER)


def _seen_held(channel, credential, invocation_id: str) -> Pressed:
    unix = _clock()
    asker = _asker(channel, credential, unix)
    if isinstance(asker, str):
        return Pressed(asker)
    now = _moment(unix)
    try:
        done = integrations._transaction(
            _engine(),
            lambda connection: actions.report_seen(
                connection, invocation_id=invocation_id, who=asker.who, bot_id=asker.bot_id, now=now
            ),
        )
    except _DATABASE_ERRORS as error:
        # Nothing was written; the window reports again.
        logger.error("a web chat card could not be marked seen (%s)", type(error).__name__)
        return Pressed(UNAVAILABLE)
    if done is None:
        return Pressed(NO_SUCH_ACTION)
    if done.wrote:
        words = text.after_seen(done.card.stored, asker.profile.language)
        if words is not None:
            file_words(asker.profile, words, done.card.invocation_id)
    return Pressed(OK, actions.shown(done.card, now))


# --- the window's list


def window_cards(channel: resolve.ResolvedChannel, credential: object) -> Listed:
    """The cards `GET /actions` gives (15.6, 15.13), read without a lock."""
    with resolve.serving(channel):
        unix = _clock()
        asker = _asker(channel, credential, unix)
        if isinstance(asker, str):
            return Listed(asker)
        try:
            with _engine().connect() as connection:
                cards = actions.window_cards(connection, who=asker.who, bot_id=asker.bot_id, now=_moment(unix))
        except _DATABASE_ERRORS as error:
            logger.error("web chat channel %s: its cards could not be read (%s)", channel.id, type(error).__name__)
            return Listed(UNAVAILABLE)
    return Listed(OK, tuple(cards))
