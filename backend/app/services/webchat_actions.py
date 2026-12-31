"""A write's card in the web chat: making it, confirming, cancelling, "seen", the window's list, the words filed.

CHAT-TASK-196 (cancelling, "seen", the list, the words) and 197 (making a
card, confirming and checking again). DESIGN_INTEGRATION.md 7.1, 15.6 and
15.14. The parts are the earlier tasks': the contract's client
(app.integrations.client), the card's rules (app.integrations.actions), whose a
conversation is now (app.services.webchat_identity), the conversation's lock,
the processing slots and the counts (app.services.webchat_limits) and the
visitor's record (app.services.webchat_visitor). This strings them together;
nothing calls it yet: the window's interface is the fifteenth step's, and the
model asking for a write the thirteenth's.

The customer's identity goes with a preview, a confirm or a check again only
where 15.8 says the integration is sent it (`sends_customer`), never because
the conversation is a member's: a member number sent to another system is
someone else's there. Checking again sends the card's own subject and
conversation, with the moment of verifying and the language of the
conversation the window has now, and whether the identity goes as it is now.

- Making a card is called by the sentence being answered, which holds the
  lock and a slot already. C-3 first, then the preview, in what the sentence
  has left, then the `draft`. It comes to a card and `ask`; `wait` or `first`
  and no card; the other side's code and message, for the model; or
  UNAVAILABLE. Held back only on writing is the second; the capability, its
  level or address changed, the same request sent meanwhile, or the database
  not writing, the fourth.
- Confirming takes the lock, under the invocation id itself, and a slot;
  reads the record and the identity again; counts; runs 15.13's confirm in a
  transaction of its own, committed; sends with no transaction open; writes
  the answer in another; files the words. A `draft` waiting counts as a
  sentence, an `unknown` that can be checked again in the source's minute
  alone, anything else nothing, as read without a lock before the first
  transaction. Not getting that far (the lock held, no slot, too fast, the
  day full, the database not writing), the card is read once, as for
  cancelling; a `draft` waiting while the lock is held by this very card's
  confirm is answered `sending`: the first press is most likely sending it.
  Once the first transaction is committed nothing raises: a card not to be
  sent is answered as that transaction left it, one sent as the database has
  it now, or `sending` when it cannot even be read.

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
- A sentence sent again that made a card is given it as it is now
  (`card_now`, 15.17), read without a lock; whose the conversation is the
  sentence has looked at already.

Words are filed twice, as the assistant's: in the conversation's rows
(`chat_messages`, through app.services.audit) and in the record's context for
the model. A context still empty has neither, so that the greeting stays the
first row once the visitor speaks; the card shows the result, and the model
learns of it from the last five writes. After confirming, words are filed
only when the status the database has after it all is not the one read under
the lock before the first transaction (a `sending` an interruption left that
is `unknown` now counts as changed). Words not filed do not change the
answer; a line is logged. Logs name a capability, a public id, an invocation
id, a status and the time taken only: no input, summary, result text, member
or key.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa

from app.integrations import actions, capabilities, client
from app.integrations import service as integrations
from app.services import audit, webchat_identity, webchat_visitor
from app.services import webchat_action_text as text
from app.services.user_store import UserProfile, user_store
from app.services.webchat_limits import ConversationBusy, NoSlot, webchat_limits
from app.services.webchat_limits import DAY as _DAY
from app.services.webchat_limits import MINUTE as _MINUTE
from app.services.webchat_limits import OK as _COUNTED
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tenancy.models import WRITE_RISKS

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
# A confirm the source's minute or the day's allowance did not let through: the limits' own two.
MINUTE = _MINUTE
DAY = _DAY

# What making a card comes to (15.14), besides UNAVAILABLE: a card and `ask`; `wait` or `first` and no
# card; the business system's reason, for the model to pass on.
CARD = "card"
HELD = "held"
REFUSED = "refused"

# What the lock holds while a card is cancelled or seen; confirming holds the invocation id itself (15.14).
CANCEL_PREFIX = "cancel:"
SEEN_PREFIX = "seen:"

# What confirming gives the request; the client keeps each attempt to its own 8 seconds (15.14).
SEND_SECONDS = 20.0
# The contract's conversation channel, and how a member here was verified (contract 4.1).
CONVERSATION_CHANNEL = "webchat"
VERIFIED_VIA = "webchat_token"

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
class Made:
    """What making a card came to (15.14): `CARD`, `HELD`, `REFUSED` or `UNAVAILABLE`.

    `CARD` has the card and the words `ask` (with `one` when the model asked
    for more than one write); `HELD` the words `wait` or `first`; `REFUSED`
    the business system's code and message, for the model. The repr shows
    neither the words nor the message.
    """

    outcome: str
    card: actions.Shown | None = None
    words: str | None = field(default=None, repr=False)
    error_code: str | None = None
    message: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class _Asker:
    """Who is asking, as read now: their record, the cards' `Who`, the bot's id in the database, and for a
    member the Unix moment their token was checked."""

    profile: UserProfile = field(repr=False)
    who: actions.Who
    bot_id: int
    verified_at: float | None = None


# The one clock here; the database's moments are its local time, as app.integrations.service's `_now`.
_clock = time.time
# What the client's attempts go through; None is its own. Tests.
_transport_factory = None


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
    return _Asker(
        profile, actions.Who(channel.id, profile.conversation_id or "", now.member), bot_id, now.verified_at
    )


def _read(asker: _Asker, invocation_id: str, now: datetime) -> actions.Card | None:
    with _engine().connect() as connection:
        return actions.read_card(connection, invocation_id=invocation_id, who=asker.who, bot_id=asker.bot_id, now=now)


def _not_through(asker: _Asker, invocation_id: str, reason: str, unix: float, *, pressing: bool = False) -> Pressed:
    """A press that did not get through, answered from the card read once (15.14).

    `pressing`: the lock is held by this very card's confirm, so a `draft` still waiting is `sending`.
    """
    now = _moment(unix)
    try:
        card = _read(asker, invocation_id, now)
    except _DATABASE_ERRORS as error:
        logger.error("a web chat card could not be read after a press did not go through (%s)", type(error).__name__)
        return Pressed(UNSURE)
    if card is None:
        return Pressed(NO_SUCH_ACTION)
    return _answered(card, reason, now, pressing=pressing)


def _answered(card: actions.Card, reason: str, now: datetime, *, pressing: bool = False) -> Pressed:
    shown = actions.shown(card, now)
    if card.status == actions.DRAFT:
        if pressing:
            # The first press holds the lock and is most likely writing `sending` now (C-4).
            return Pressed(OK, _as_sending(shown), not_through=reason)
        return Pressed(reason, shown)
    return Pressed(OK, shown, not_through=reason)


def _as_sending(shown: actions.Shown) -> actions.Shown:
    return replace(shown, status=actions.SENDING, expires_in=None, can_recheck=False)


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


# --- what goes with a request


def _conversation(conversation_id: str, language: object) -> client.Conversation:
    return client.Conversation(conversation_id, CONVERSATION_CHANNEL, text.language_of(language))


def _customer(usable: capabilities.Usable, subject: str | None, verified_at: float | None) -> client.Customer | None:
    """Who the customer is, only to the integration 15.8 says is sent it, and only for a member verified."""
    if not usable.sends_customer or subject is None or verified_at is None:
        return None
    return client.Customer(subject, VERIFIED_VIA, datetime.fromtimestamp(verified_at, tz=timezone.utc))


# --- making a card


def make_card(
    channel: resolve.ResolvedChannel,
    profile: UserProfile,
    name: str,
    input: dict[str, Any],
    *,
    seconds_left: float,
    more: bool = False,
) -> Made:
    """A card for the write `name` the model asked for with `input`, checked against its schema already (15.14).

    Called by the sentence being answered, in its turn on the channel, which
    holds the conversation's lock and a slot and has given the conversation
    its id. `seconds_left` is what the sentence has left, the preview's time;
    `more`, whether the model asked for more than one write. C-3 first: held
    back, nothing is previewed. Nothing raises for the business system, the
    database or Redis.
    """
    started = time.monotonic()
    made, public_id = _make(channel, profile, name, input, seconds_left, more)
    took = round((time.monotonic() - started) * 1000)
    if made.card is None:
        logger.info("web chat card for %s via %s came to %s in %s ms", name, public_id or "-", made.outcome, took)
    else:
        logger.info(
            "business action %s: a card for %s via %s came to %s in %s ms",
            made.card.invocation_id, name, public_id, made.outcome, took,
        )
    return made


def _held(held: str, language: object) -> Made:
    return Made(HELD, words=text.wait(language) if held == actions.SENDING else text.first(language))


def _make(channel, profile, name, input, seconds_left, more) -> tuple[Made, str | None]:
    if not profile.conversation_id:
        raise ValueError("the sentence's conversation has no id yet")
    unix = _clock()
    asked_at = _moment(unix)
    now = webchat_identity.who(profile, channel_id=channel.id, unix_now=unix)
    if now.kind in (webchat_identity.EXPIRED, webchat_identity.UNAVAILABLE):
        return Made(UNAVAILABLE), None
    who = actions.Who(channel.id, profile.conversation_id, now.member)
    try:
        bot_id = _bot_id(channel)
        if bot_id is None:
            return Made(UNAVAILABLE), None
        with _engine().connect() as connection:
            held = actions.holding_back(connection, who=who, capability=name, now=asked_at)
            ready = None if held is not None else capabilities.usable_capability(
                connection, tenant_id=channel.tenant_id, bot_id=bot_id, name=name
            )
    except (*_DATABASE_ERRORS, LookupError, capabilities.service.NotFound) as error:
        logger.error("web chat channel %s: %s could not be looked at (%s)", channel.id, name, type(error).__name__)
        return Made(UNAVAILABLE), None
    if held is not None:
        return _held(held, profile.language), None
    if ready is None or ready.capability.effective_risk not in WRITE_RISKS:
        return Made(UNAVAILABLE), None
    usable = ready.capability
    try:
        answer = client.preview(
            ready.endpoint, name, risk=usable.effective_risk, tenant_ref=usable.tenant_ref,
            conversation=_conversation(who.conversation_id, profile.language),
            customer=_customer(usable, now.member, now.verified_at), input=input, seconds_left=seconds_left,
            transport_factory=_transport_factory,
        )
    except ValueError as error:
        logger.error("integration %s: %s could not be previewed (%s)", usable.public_id, name, type(error).__name__)
        return Made(UNAVAILABLE), usable.public_id
    if answer.outcome != client.ANSWERED:
        return Made(UNAVAILABLE), usable.public_id
    if answer.status != "ready":
        return Made(REFUSED, error_code=answer.error_code, message=answer.message), usable.public_id
    written_at = _moment(_clock())
    try:
        made = integrations._transaction(
            _engine(),
            lambda connection: actions.make_card(
                connection, tenant_id=channel.tenant_id, bot_id=bot_id, who=who, customer_ref=profile.key_id,
                usable=usable, input=input, summary=answer.summary, preview_token=answer.preview_token,
                asked_at=asked_at, now=written_at,
            ),
        )
    except (*_DATABASE_ERRORS, ValueError, LookupError) as error:
        logger.error("integration %s: the card for %s was not written (%s)", usable.public_id, name,
                     type(error).__name__)
        return Made(UNAVAILABLE), usable.public_id
    if made.outcome == actions.MADE:
        words = text.ask(profile.language, more=more)
        return Made(CARD, actions.shown(made.card, written_at), words=words), usable.public_id
    if made.outcome in (actions.SENDING, actions.UNKNOWN):
        return _held(made.outcome, profile.language), usable.public_id
    # Changed since the preview, the same sent meanwhile, or a token that cannot go back as it came.
    return Made(UNAVAILABLE), usable.public_id


# --- confirming and checking again


def confirm(channel: resolve.ResolvedChannel, credential: object, source: object, invocation_id: object) -> Pressed:
    """The window pressed "confirm", or "check again", on the card `invocation_id`, from `source` (15.14)."""
    started = time.monotonic()
    with resolve.serving(channel):
        pressed = _confirm(channel, credential, source, invocation_id)
    return _logged("confirm", pressed, started)


def _confirm(channel, credential, source, invocation_id) -> Pressed:
    asker = _asker(channel, credential, _clock())
    if isinstance(asker, str):
        return Pressed(asker)
    if not isinstance(invocation_id, str):
        return Pressed(NO_SUCH_ACTION)
    try:
        with webchat_limits.conversation(channel, asker.profile.key_id, invocation_id):
            with webchat_limits.processing_slot():
                return _confirm_held(channel, credential, source, invocation_id)
    except ConversationBusy as busy:
        return _not_through(asker, invocation_id, ANSWERING_ANOTHER, _clock(), pressing=busy.same_message)
    except NoSlot:
        return _not_through(asker, invocation_id, BUSY, _clock())


def _count(channel: resolve.ResolvedChannel, asker: _Asker, source: object, card: actions.Card) -> str:
    """A `draft` waiting counts as a sentence; one that can be checked again in the minute alone; else nothing."""
    if card.status == actions.DRAFT:
        return webchat_limits.count_message(channel, asker.profile.key_id, source)
    if card.can_recheck:
        return webchat_limits.count_minute(channel, source)
    return _COUNTED


def _confirm_held(channel, credential, source, invocation_id: str) -> Pressed:
    unix = _clock()
    asker = _asker(channel, credential, unix)
    if isinstance(asker, str):
        return Pressed(asker)
    now = _moment(unix)
    try:
        before = _read(asker, invocation_id, now)
    except _DATABASE_ERRORS as error:
        logger.error("a web chat card could not be read before confirming (%s)", type(error).__name__)
        return Pressed(UNSURE)
    if before is None:
        return Pressed(NO_SUCH_ACTION)
    counted = _count(channel, asker, source, before)
    if counted != _COUNTED:
        return _answered(before, counted, now)
    try:
        confirmed = integrations._transaction(
            _engine(),
            lambda connection: actions.confirm(
                connection, invocation_id=invocation_id, who=asker.who, bot_id=asker.bot_id, now=now
            ),
        )
    except (*_DATABASE_ERRORS, ValueError, LookupError) as error:
        logger.error("a web chat card could not be confirmed (%s)", type(error).__name__)
        return _not_through(asker, invocation_id, UNAVAILABLE, _clock())
    if confirmed is None:
        return Pressed(NO_SUCH_ACTION)
    # Committed: from here on nothing raises, and the card is answered as it is.
    after = confirmed.card if confirmed.send is None else _sent(asker, confirmed)
    at = _moment(_clock())
    if after is None:
        return Pressed(OK, _as_sending(actions.shown(confirmed.card, at)))
    if after.stored != before.stored:
        words = text.after_confirm(
            after.status, after.error_code, member=after.subject is not None, can_recheck=after.can_recheck,
            language=asker.profile.language,
        )
        if words is not None:
            file_words(asker.profile, words, after.invocation_id)
    return Pressed(OK, actions.shown(after, at))


def _sent(asker: _Asker, confirmed: actions.Confirmed) -> actions.Card | None:
    """The request sent, with no transaction open, and its answer written; the card as the database has it then.

    None when the card cannot even be read. Never raises.
    """
    send, card = confirmed.send, confirmed.card
    usable = send.ready.capability
    try:
        answer = client.invoke(
            send.ready.endpoint, card.capability, invocation_id=send.invocation_id, risk=send.risk,
            tenant_ref=usable.tenant_ref, conversation=_conversation(card.conversation_id, asker.profile.language),
            customer=_customer(usable, card.subject, asker.verified_at), input=send.input,
            preview_token=send.preview_token, seconds_left=SEND_SECONDS, transport_factory=_transport_factory,
        )
    except ValueError as error:
        # The client refuses before anything goes out.
        logger.error("business action %s: the request was not made (%s)", send.invocation_id, type(error).__name__)
        answer = client.Answer(client.NOT_SENT)
    except Exception as error:  # noqa: BLE001 - whether it went out is not known
        logger.error("business action %s: the request failed (%s)", send.invocation_id, type(error).__name__)
        answer = client.Answer(client.UNSURE)
    at = _moment(_clock())
    try:
        written = integrations._transaction(
            _engine(),
            lambda connection: actions.record_answer(
                connection, invocation_id=send.invocation_id, answer=answer, bot_id=asker.bot_id, now=at
            ),
        )
    except Exception as error:  # noqa: BLE001 - the card is answered as the database has it
        logger.error("business action %s: its answer was not written (%s)", send.invocation_id, type(error).__name__)
        written = None
    if written is not None:
        return written
    try:
        return _read(asker, send.invocation_id, _moment(_clock()))
    except Exception as error:  # noqa: BLE001 - answered `sending`
        logger.error("business action %s: it could not be read back (%s)", send.invocation_id, type(error).__name__)
        return None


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


# --- one card, for a sentence sent again


def card_now(channel: resolve.ResolvedChannel, profile: UserProfile, invocation_id: str) -> actions.Shown | None:
    """The card `invocation_id`, which the conversation of `profile` made, as it is now (15.17).

    In a turn on the web chat channel; whose the conversation is the caller
    has looked at, and `profile` is the record it read. None when the card
    cannot be read, is not there, is not the asker's or the bot is gone:
    the window then asks for its cards itself. Read without a lock; never
    raises.
    """
    unix = _clock()
    now = _moment(unix)
    who = actions.Who(channel.id, profile.conversation_id or "", profile.web_member)
    try:
        bot_id = _bot_id(channel) if channel.bot_key else None
        if bot_id is None:
            return None
        with _engine().connect() as connection:
            card = actions.read_card(connection, invocation_id=invocation_id, who=who, bot_id=bot_id, now=now)
    except Exception as error:  # noqa: BLE001 - not given, whatever it was; the type alone is logged
        logger.error("business action %s: it could not be read for a sentence sent again (%s)", invocation_id,
                     type(error).__name__)
        return None
    if card is None:
        logger.info("business action %s: not found for a sentence sent again", invocation_id)
        return None
    return actions.shown(card, now)
