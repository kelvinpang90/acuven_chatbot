"""WhatsApp reminders to supervisors, at most one in five minutes each (CHAT-TASK-060, CHAT-TASK-061).

DESIGN_WORKBENCH.md 0.4 sections 5.10 and 10, D-15, D-16 and the WhatsApp
half of W-10. The page half is notices.py's (CHAT-TASK-059); a reminder goes
with a page notice written in the same transaction, and followup.py is the
one caller:

- `queue_reminder`: template `queue_reminder`, with a `queue_waiting` notice.
- `timeout_reminder`: template `timeout_reminder`, with a `reply_timeout`
  notice. The colleague's `reclaimed_from_you` gets none, a supervisor's
  included: supervisors only, as the page has it.

Two steps. `claim`, in the caller's transaction that writes the page notices
and holds the tenant's settings row (CHAT-TASK-049's first lock): for each
supervisor's notice, in the order the caller gives the events, the reminder
is claimed -- the notice's `whatsapp_sent_at` written with the notice's
moment -- when the supervisor is still an enabled supervisor of the tenant
with a number registered, the conversation's channel has an active template
of the purpose with exactly one parameter, and no reminder was sent to them
less than five minutes before (D-15), counted by `whatsapp_sent_at` across
every notice of theirs, read under a shared lock. With the settings row held,
two processes cannot both claim one supervisor's. A notice that cannot be
sent -- no template, no number, held back -- takes no place, and the next one
of the same supervisor may. `send_claimed`, after the caller's commit and in
no transaction (6.3): each claimed reminder sent once. Refused by Meta (4xx),
never connected, or the channel without its credentials: nothing was sent,
and the mark is taken off again. No answer, or Meta failing on its side
(5xx): it may have arrived, so the mark stays. Either way it is not tried
again, nor another sent in its place this time.

The one parameter is the group's name (D-16), a deleted group's too; never a
customer's number, a name or what anyone said. Sent on the number of the
channel the conversation is on.

`send_claimed` raises nothing: a failed send or a database error is logged
and the rest go on. The log names accounts, notices, channels and templates
by id and purpose, never a number. The message goes through
`whatsapp.send_raw`, which remembers its id on a coexistence channel (7.4);
it is not written to the conversation, the console or the CRM (section 3).
No clock is read here: the moments are the notices'.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.services import whatsapp
from app.tenancy import resolve
from app.workbench import notices

logger = logging.getLogger(__name__)

# channel_template.purpose of the two reminders.
QUEUE_REMINDER = "queue_reminder"
TIMEOUT_REMINDER = "timeout_reminder"
PURPOSES = (QUEUE_REMINDER, TIMEOUT_REMINDER)
# The page notice each goes with.
NOTICE_OF = {QUEUE_REMINDER: notices.QUEUE_WAITING, TIMEOUT_REMINDER: notices.REPLY_TIMEOUT}
# D-15.
LIMIT = timedelta(minutes=5)
# The group's name, and nothing else (D-16).
SLOTS = 1

# Why a supervisor's reminder is not claimed.
LIMITED = "limited"  # one was sent to them less than five minutes before
NO_NUMBER = "no_number"
NOT_NOTIFIED = "not_notified"  # no longer an enabled supervisor of the tenant

# What came of a claimed reminder.
SENT = "sent"
FAILED = "failed"  # refused by Meta, or not sent at all: the mark taken off
UNKNOWN = "unknown"  # no answer, or Meta failing on its side: it may have arrived
OUTCOMES = (SENT, FAILED, UNKNOWN)

Send = Callable[[dict, resolve.ResolvedChannel], Any]

_SHARE_ACCOUNTS = sa.text(
    "SELECT id, tenant_id, role, expires_at, disabled_at, notify_number FROM workbench_account"
    " WHERE tenant_id = :tenant_id ORDER BY id FOR SHARE"
)
# Under the settings row's lock, and a locking read: whatever claimed before has committed, and is seen.
_LAST_SENT = sa.text(
    "SELECT whatsapp_sent_at FROM workbench_notice WHERE account_id = :account_id AND whatsapp_sent_at IS NOT NULL"
    " ORDER BY whatsapp_sent_at DESC LIMIT 1 FOR SHARE"
)
_CHANNEL = sa.text("SELECT tenant_id, phone_number_id FROM channel WHERE id = :id")
_TEMPLATE = sa.text(
    "SELECT id, name, language, slot_count FROM channel_template"
    " WHERE channel_id = :channel_id AND purpose = :purpose AND status = 'active' ORDER BY id LIMIT 1"
)
_MARK = sa.text("UPDATE workbench_notice SET whatsapp_sent_at = :at WHERE id = :id AND whatsapp_sent_at IS NULL")
_UNMARK = sa.text("UPDATE workbench_notice SET whatsapp_sent_at = NULL WHERE id = :id AND whatsapp_sent_at = :at")

# Raised before anything reached Meta: nothing was sent.
_NOT_SENT = (whatsapp.ChannelUnavailable, whatsapp.UnsendableMessage, httpx.ConnectError, httpx.ConnectTimeout)


@dataclass(frozen=True)
class Event:
    """One page notice to remind of: its purpose, the conversation's channel, the group's name, its moment.

    `notices`: (notice id, account id), one for each supervisor it was
    written to. `group_name` None: no name to send, nothing claimed.
    """

    purpose: str
    channel_id: int
    group_name: str | None
    at: datetime
    notices: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Claim:
    """A reminder claimed (`whatsapp_sent_at` written with `at`), to be sent after the commit."""

    purpose: str
    tenant_id: int
    channel_id: int
    phone_number_id: str
    template_name: str
    language: str
    account_id: int
    notice_id: int
    at: datetime
    group_name: str = field(repr=False)
    number: str = field(repr=False)


@dataclass(frozen=True)
class Reminder:
    """One supervisor's reminder sent: to whom, with which notice, and what came of it (one of `OUTCOMES`)."""

    account_id: int
    notice_id: int
    outcome: str


@dataclass(frozen=True)
class _Template:
    name: str
    language: str


@dataclass(frozen=True)
class _Source:
    """What a reminder on a channel needs besides the group: the template and the number to send from."""

    template: _Template
    phone_number_id: str


def _cause(error: Exception) -> str:
    return type(getattr(error, "orig", None) or error).__name__


# -- the rules, without a database ----------------------------------------------------------


def limited(last_sent_at: datetime | None, now: datetime) -> bool:
    """Whether one sent at `last_sent_at` holds back another at `now`: less than five minutes since (D-15)."""
    return last_sent_at is not None and now < last_sent_at + LIMIT


def recipient(account: Any, tenant_id: int, now: datetime) -> str | None:
    """Why the account gets no reminder (`NOT_NOTIFIED`, `NO_NUMBER`), or None when it does."""
    if account is None or account["tenant_id"] != tenant_id:
        return NOT_NOTIFIED
    as_notified = notices.Account(account["id"], account["role"], account["expires_at"], account["disabled_at"])
    if not notices.notified(as_notified, now):
        return NOT_NOTIFIED
    if not account["notify_number"]:
        return NO_NUMBER
    return None


def message(number: str, template: _Template, group_name: str) -> dict:
    """The template message to `number`: its one parameter the group's name."""
    return whatsapp.build_template_message(number, template.name, template.language, [group_name])


# -- claiming, in the caller's transaction ------------------------------------------------------


def _source(connection: Connection, *, tenant_id: int, channel_id: int, purpose: str) -> _Source | None:
    """The channel's active template of the purpose and its number; None, logged, when there is none to use."""
    channel = connection.execute(_CHANNEL, {"id": channel_id}).first()
    if channel is None or channel.tenant_id != tenant_id:
        logger.error("%s: the channel %s is not the tenant %s's; nothing sent", purpose, channel_id, tenant_id)
        return None
    template = connection.execute(_TEMPLATE, {"channel_id": channel_id, "purpose": purpose}).first()
    if template is None:
        logger.info("%s: the channel %s has no active template for it; the page notices alone", purpose, channel_id)
        return None
    if template.slot_count != SLOTS:
        logger.error(
            "%s: the template %s of the channel %s has %s parameters, not %s; the page notices alone",
            purpose,
            template.id,
            channel_id,
            template.slot_count,
            SLOTS,
        )
        return None
    return _Source(_Template(template.name, template.language), channel.phone_number_id)


def claim(connection: Connection, *, tenant_id: int, events: Iterable[Event]) -> tuple[Claim, ...]:
    """Claim the reminders of `events`, in their order, in the caller's transaction; the claims to send.

    The caller holds the tenant's settings row and has written the events'
    notices in this transaction. Database errors are raised, for the caller
    to roll back the notices with them.
    """
    events = [event for event in events if event.notices]
    if not events:
        return ()
    accounts = {row["id"]: row for row in connection.execute(_SHARE_ACCOUNTS, {"tenant_id": tenant_id}).mappings()}
    last: dict[int, datetime | None] = {}
    sources: dict[tuple[int, str], _Source | None] = {}
    claims: list[Claim] = []
    for event in events:
        purpose = event.purpose
        if event.group_name is None:
            logger.info("%s: no group's name to send on channel %s; the page notices alone", purpose, event.channel_id)
            continue
        key = (event.channel_id, purpose)
        if key not in sources:
            sources[key] = _source(connection, tenant_id=tenant_id, channel_id=event.channel_id, purpose=purpose)
        source = sources[key]
        if source is None:
            continue
        for notice_id, account_id in event.notices:
            account = accounts.get(account_id)
            why_not = recipient(account, tenant_id, event.at)
            if why_not == NO_NUMBER:
                logger.info("%s: supervisor %s has no number registered; the page notice alone", purpose, account_id)
                continue
            if why_not is not None:
                logger.info("%s: account %s is no enabled supervisor of the tenant; nothing sent", purpose, account_id)
                continue
            if account_id not in last:
                last[account_id] = connection.execute(_LAST_SENT, {"account_id": account_id}).scalar()
            if limited(last[account_id], event.at):
                logger.info(
                    "%s: supervisor %s had one less than five minutes ago; the page notice alone", purpose, account_id
                )
                continue
            if connection.execute(_MARK, {"id": notice_id, "at": event.at}).rowcount != 1:
                continue  # pragma: no cover - the notice was written just now, unmarked
            last[account_id] = event.at
            claims.append(
                Claim(
                    purpose=purpose,
                    tenant_id=tenant_id,
                    channel_id=event.channel_id,
                    phone_number_id=source.phone_number_id,
                    template_name=source.template.name,
                    language=source.template.language,
                    account_id=account_id,
                    notice_id=notice_id,
                    at=event.at,
                    group_name=event.group_name,
                    number=account["notify_number"],
                )
            )
    return tuple(claims)


# -- sending, after the caller's commit ---------------------------------------------------------


def _unclaim(engine: Engine, claimed: Claim) -> None:
    """Take the mark off a reminder that was not sent, in a short transaction of its own."""
    try:
        with engine.begin() as connection:
            connection.execute(_UNMARK, {"id": claimed.notice_id, "at": claimed.at})
    except sa.exc.SQLAlchemyError as error:
        logger.error(
            "%s: notice %s was not sent but stays marked as sent (%s)",
            claimed.purpose,
            claimed.notice_id,
            _cause(error),
        )


def _send(send: Send, payload: dict, channel: resolve.ResolvedChannel, claimed: Claim) -> str:
    """Send once, never again; the outcome, logged, and nothing raised."""
    purpose, account_id = claimed.purpose, claimed.account_id
    try:
        send(payload, channel)
    except whatsapp.WhatsAppSendError as failure:
        if failure.status_code is not None and 400 <= failure.status_code < 500:
            logger.warning(
                "%s: Meta refused the reminder to supervisor %s on channel %s (HTTP %s); not tried again",
                purpose, account_id, channel.id, failure.status_code,
            )
            return FAILED
        logger.error(
            "%s: Meta failed on its side sending to supervisor %s on channel %s (HTTP %s); not tried again",
            purpose, account_id, channel.id, failure.status_code,
        )
        return UNKNOWN
    except _NOT_SENT as failure:
        logger.error(
            "%s: the reminder to supervisor %s was not sent on channel %s (%s); not tried again",
            purpose, account_id, channel.id, type(failure).__name__,
        )
        return FAILED
    except Exception as failure:
        logger.error(
            "%s: no answer sending to supervisor %s on channel %s (%s); not tried again",
            purpose, account_id, channel.id, type(failure).__name__,
        )
        return UNKNOWN
    logger.info("%s: sent to supervisor %s on channel %s", purpose, account_id, channel.id)
    return SENT


def _channel(claimed: Claim, found: dict[str, resolve.ResolvedChannel | None]) -> resolve.ResolvedChannel | None:
    """The channel to send on, with its credentials; None, logged, when it cannot be had."""
    if claimed.phone_number_id not in found:
        try:
            found[claimed.phone_number_id] = resolve.find_channel(claimed.phone_number_id)
        except Exception as error:
            logger.error(
                "%s: the channel %s cannot be read (%s); nothing sent",
                claimed.purpose, claimed.channel_id, type(error).__name__,
            )
            found[claimed.phone_number_id] = None
            return None
        if found[claimed.phone_number_id] is None:
            logger.error("%s: the channel %s is not found to send on; nothing sent", claimed.purpose, claimed.channel_id)
    return found[claimed.phone_number_id]


def _one(engine: Engine, claimed: Claim, send: Send, found: dict[str, resolve.ResolvedChannel | None]) -> str:
    channel = _channel(claimed, found)
    if channel is None:
        outcome = FAILED
    else:
        try:
            payload = message(claimed.number, _Template(claimed.template_name, claimed.language), claimed.group_name)
        except Exception as failure:
            logger.error(
                "%s: cannot build the reminder to supervisor %s (%s)",
                claimed.purpose, claimed.account_id, type(failure).__name__,
            )
            outcome = FAILED
        else:
            outcome = _send(send, payload, channel, claimed)
    if outcome == FAILED:
        _unclaim(engine, claimed)
    return outcome


def send_claimed(engine: Engine, claims: Iterable[Claim], *, send: Send | None = None) -> tuple[Reminder, ...]:
    """Send each claimed reminder once, in order, in no transaction; what came of each.

    `send` is `whatsapp.send_raw` unless given. Nothing is raised.
    """
    send = whatsapp.send_raw if send is None else send
    found: dict[str, resolve.ResolvedChannel | None] = {}
    reminders = []
    for claimed in claims:
        try:
            outcome = _one(engine, claimed, send, found)
        except Exception as error:  # pragma: no cover - each step above logs its own; one never stops the next
            logger.error(
                "%s: the reminder to supervisor %s failed (%s)", claimed.purpose, claimed.account_id, _cause(error)
            )
            outcome = UNKNOWN
        reminders.append(Reminder(claimed.account_id, claimed.notice_id, outcome))
    return tuple(reminders)
