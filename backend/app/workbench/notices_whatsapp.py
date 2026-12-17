"""WhatsApp reminders to supervisors, at most one in five minutes each (CHAT-TASK-060).

DESIGN_WORKBENCH.md 0.4 section 10, D-15, D-16 and the WhatsApp half of W-10.
The page half is notices.py's (CHAT-TASK-059); a reminder goes with a page
notice the caller has already written and committed:

- `queue_reminder`: template `queue_reminder`, with each `queue_waiting`
  notice of `notices.queue_waiting` (or `notices.group_deleted`).
- `timeout_reminder`: template `timeout_reminder`, with each `reply_timeout`
  notice of `notices.reclaimed`. The colleague's `reclaimed_from_you` gets
  none, a supervisor's included: supervisors only, as the page has it.

The notices are found by the tenant, the kind, the group, the conversation
and the moment they were written at, which is the `now` the caller gives
here too: the same moment as given to notices.py. The one parameter is the
group's name (D-16), a deleted group's too; never a customer's number, a
name or what anyone said. A round that ended without a group has no name to
send: logged, nothing sent.

Sent on the number of the channel the conversation is on, with that
channel's active template of the purpose; it must have one parameter. No
such template, a channel that cannot be found, or a supervisor no longer
enabled or with no number registered: a line in the log and nothing sent --
the page notice is there all the same.

At most one WhatsApp a supervisor in five minutes (D-15), counted by
`workbench_notice.whatsapp_sent_at` across every notice of theirs. A
reminder is claimed before it is sent, in a short transaction of its own:
the supervisor's account row locked, the last one sent read, and the
notice's `whatsapp_sent_at` written with the moment -- so two processes
cannot both send to one supervisor. A reminder held back leaves its page
notice as it is. Then it is sent, after the commit and in no transaction
(6.3). Refused by Meta, or not sent at all: the mark is taken off again,
since nothing was sent. No answer (a timeout, Meta failing on its side): it
may have arrived, so the mark stays. Either way it is not tried again.

Nothing here raises to the caller once the arguments are good: a database
error or a failed send is logged and the reminder left, and assignment,
committed before, is untouched. The log names accounts, channels and
templates by id and purpose, never a number. The message goes through
`whatsapp.send_raw`, which remembers its id on a coexistence channel (7.4);
it is not written to the conversation, the console or the CRM (section 3).
The caller gives the moment; no clock is read here.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.services import whatsapp
from app.tenancy import resolve
from app.workbench import notices, operations

if TYPE_CHECKING:
    from app.workbench.timers import Reclaimed

logger = logging.getLogger(__name__)

# channel_template.purpose of the two reminders.
QUEUE_REMINDER = "queue_reminder"
TIMEOUT_REMINDER = "timeout_reminder"
# The page notice each goes with.
NOTICE_OF = {QUEUE_REMINDER: notices.QUEUE_WAITING, TIMEOUT_REMINDER: notices.REPLY_TIMEOUT}
# D-15.
LIMIT = timedelta(minutes=5)
# The group's name, and nothing else (D-16).
SLOTS = 1

# What came of one supervisor's reminder.
SENT = "sent"
LIMITED = "limited"  # one was sent to them less than five minutes before
NO_NUMBER = "no_number"
NOT_NOTIFIED = "not_notified"  # no longer an enabled supervisor of the tenant
FAILED = "failed"  # refused by Meta, or not sent at all
UNKNOWN = "unknown"  # no answer: it may have arrived
UNAVAILABLE = "unavailable"  # the database could not claim it
OUTCOMES = (SENT, LIMITED, NO_NUMBER, NOT_NOTIFIED, FAILED, UNKNOWN, UNAVAILABLE)

Send = Callable[[dict, resolve.ResolvedChannel], Any]

_GROUP = sa.text("SELECT tenant_id, name FROM agent_group WHERE id = :id")
_CHANNEL = sa.text("SELECT tenant_id, phone_number_id FROM channel WHERE id = :id")
_TEMPLATE = sa.text(
    "SELECT id, name, language, slot_count FROM channel_template"
    " WHERE channel_id = :channel_id AND purpose = :purpose AND status = 'active' ORDER BY id LIMIT 1"
)
_NOTICES = sa.text(
    "SELECT id, account_id FROM workbench_notice"
    " WHERE tenant_id = :tenant_id AND kind = :kind AND created_at = :now"
    " AND group_id <=> :group_id AND customer_conversation_id <=> :conversation_id"
    " AND whatsapp_sent_at IS NULL ORDER BY account_id, id"
)
_LOCK_ACCOUNT = sa.text(
    "SELECT id, tenant_id, role, expires_at, disabled_at, notify_number FROM workbench_account"
    " WHERE id = :id FOR UPDATE"
)
# Read after the account's lock: whoever claimed before has committed by then.
_LAST_SENT = sa.text("SELECT MAX(whatsapp_sent_at) FROM workbench_notice WHERE account_id = :account_id")
_MARK = sa.text("UPDATE workbench_notice SET whatsapp_sent_at = :now WHERE id = :id AND whatsapp_sent_at IS NULL")
_UNMARK = sa.text("UPDATE workbench_notice SET whatsapp_sent_at = NULL WHERE id = :id AND whatsapp_sent_at = :now")


@dataclass(frozen=True)
class Reminder:
    """One supervisor's reminder: to whom, with which notice, and what came of it (one of `OUTCOMES`)."""

    account_id: int
    notice_id: int
    outcome: str


@dataclass(frozen=True)
class _Template:
    name: str
    language: str


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _id(value: object, what: str) -> int:
    # bool is an int to Python, and True is no id.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"the {what}'s id must be an int")
    return value


def _optional_id(value: object, what: str) -> int | None:
    return None if value is None else _id(value, what)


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


# -- what the reminder needs --------------------------------------------------------------------


@dataclass(frozen=True)
class _Event:
    group_name: str
    template: _Template
    phone_number_id: str
    notices: tuple[tuple[int, int], ...]  # (notice id, account id)


def _event(
    connection: Connection,
    *,
    purpose: str,
    tenant_id: int,
    channel_id: int,
    group_id: int,
    conversation_id: int | None,
    now: datetime,
) -> _Event | None:
    """The group's name, the template, the channel's number and the notices to go with; None, logged, if any is not."""
    group = connection.execute(_GROUP, {"id": group_id}).first()
    if group is None or group.tenant_id != tenant_id:
        logger.error("%s: the group %s is not the tenant %s's; nothing sent", purpose, group_id, tenant_id)
        return None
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
            "%s: the template %s of the channel %s has %s parameters, not %s; nothing sent",
            purpose,
            template.id,
            channel_id,
            template.slot_count,
            SLOTS,
        )
        return None
    rows = connection.execute(
        _NOTICES,
        {
            "tenant_id": tenant_id,
            "kind": NOTICE_OF[purpose],
            "now": now,
            "group_id": group_id,
            "conversation_id": conversation_id,
        },
    ).all()
    seen: dict[int, int] = {}
    for row in rows:
        seen.setdefault(row.account_id, row.id)
    return _Event(
        group_name=group.name,
        template=_Template(template.name, template.language),
        phone_number_id=channel.phone_number_id,
        notices=tuple((notice_id, account_id) for account_id, notice_id in seen.items()),
    )


def _claim(engine: Engine, *, tenant_id: int, account_id: int, notice_id: int, now: datetime):
    """Claim the reminder (`whatsapp_sent_at` written) and give the number; else the outcome it came to."""

    def work(connection: Connection) -> tuple[str | None, str | None]:
        account = connection.execute(_LOCK_ACCOUNT, {"id": account_id}).mappings().first()
        why_not = recipient(account, tenant_id, now)
        if why_not is not None:
            return why_not, None
        if limited(connection.execute(_LAST_SENT, {"account_id": account_id}).scalar(), now):
            return LIMITED, None
        if connection.execute(_MARK, {"id": notice_id, "now": now}).rowcount != 1:
            # Claimed already, by another call about the same notice.
            return LIMITED, None
        return None, account["notify_number"]

    return operations.transaction(engine, work)


def _unclaim(engine: Engine, *, notice_id: int, now: datetime, purpose: str) -> None:
    """Take the mark off a reminder that was not sent."""
    try:
        with engine.begin() as connection:
            connection.execute(_UNMARK, {"id": notice_id, "now": now})
    except sa.exc.SQLAlchemyError as error:
        logger.error(
            "%s: notice %s was not sent but stays marked as sent (%s)", purpose, notice_id, _cause(error)
        )


def _send(send: Send, payload: dict, channel: resolve.ResolvedChannel, purpose: str, account_id: int) -> str:
    """Send once, never again; the outcome, logged, and nothing raised."""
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
    except (whatsapp.ChannelUnavailable, whatsapp.UnsendableMessage) as failure:
        logger.error(
            "%s: the reminder to supervisor %s was not sent on channel %s (%s)",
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


def _remind(
    engine: Engine,
    *,
    purpose: str,
    tenant_id: int,
    channel_id: int,
    group_id: int,
    conversation_id: int | None,
    now: datetime,
    send: Send | None,
) -> tuple[Reminder, ...]:
    send = whatsapp.send_raw if send is None else send
    try:
        event = operations.transaction(
            engine,
            lambda connection: _event(
                connection,
                purpose=purpose,
                tenant_id=tenant_id,
                channel_id=channel_id,
                group_id=group_id,
                conversation_id=conversation_id,
                now=now,
            ),
        )
    except sa.exc.SQLAlchemyError as error:
        logger.error("%s: cannot read what the reminders need (%s); nothing sent", purpose, _cause(error))
        return ()
    if event is None or not event.notices:
        return ()
    try:
        channel = resolve.find_channel(event.phone_number_id)
    except resolve.ChannelUnavailable as error:
        logger.error("%s: the channel %s cannot be read (%s); nothing sent", purpose, channel_id, type(error).__name__)
        return ()
    if channel is None:
        logger.error("%s: the channel %s is not found to send on; nothing sent", purpose, channel_id)
        return ()

    reminders = []
    for notice_id, account_id in event.notices:
        try:
            why_not, number = _claim(engine, tenant_id=tenant_id, account_id=account_id, notice_id=notice_id, now=now)
        except sa.exc.SQLAlchemyError as error:
            logger.error("%s: cannot claim the reminder to supervisor %s (%s)", purpose, account_id, _cause(error))
            reminders.append(Reminder(account_id, notice_id, UNAVAILABLE))
            continue
        if why_not == NO_NUMBER:
            logger.info("%s: supervisor %s has no number registered; the page notice alone", purpose, account_id)
        elif why_not == LIMITED:
            logger.info("%s: supervisor %s had one less than five minutes ago; the page notice alone", purpose, account_id)
        elif why_not is not None:
            logger.info("%s: account %s is no enabled supervisor of the tenant; nothing sent", purpose, account_id)
        if why_not is not None:
            reminders.append(Reminder(account_id, notice_id, why_not))
            continue
        try:
            payload = message(number, event.template, event.group_name)
        except Exception as failure:
            logger.error("%s: cannot build the reminder to supervisor %s (%s)", purpose, account_id, type(failure).__name__)
            outcome = FAILED
        else:
            outcome = _send(send, payload, channel, purpose, account_id)
        if outcome == FAILED:
            _unclaim(engine, notice_id=notice_id, now=now, purpose=purpose)
        reminders.append(Reminder(account_id, notice_id, outcome))
    return tuple(reminders)


# -- after the caller's commit --------------------------------------------------------------------


def queue_reminder(
    engine: Engine,
    *,
    tenant_id: int,
    channel_id: int,
    group_id: int,
    now: datetime,
    conversation_id: int | None = None,
    send: Send | None = None,
) -> tuple[Reminder, ...]:
    """Remind each supervisor told `queue_waiting` that the group's queue has a conversation (`queue_reminder`).

    `tenant_id`, `group_id`, `conversation_id` and `now` as given to
    `notices.queue_waiting`; `channel_id` the conversation's channel, whose
    number sends. `send` is `whatsapp.send_raw` unless given. Returns what
    came of each supervisor's; none when there was nothing to send.
    """
    tenant_id = _id(tenant_id, "tenant")
    channel_id = _id(channel_id, "channel")
    group_id = _id(group_id, "group")
    conversation_id = _optional_id(conversation_id, "conversation")
    now = _moment(now)
    return _remind(
        engine,
        purpose=QUEUE_REMINDER,
        tenant_id=tenant_id,
        channel_id=channel_id,
        group_id=group_id,
        conversation_id=conversation_id,
        now=now,
        send=send,
    )


def timeout_reminder(
    engine: Engine, result: Reclaimed, *, now: datetime, send: Send | None = None
) -> tuple[Reminder, ...]:
    """Remind each supervisor told `reply_timeout` of a conversation taken back on time (`timeout_reminder`).

    `result` and `now` as given to `notices.reclaimed`; sent on the result's
    channel with its group's name. A round ended without a group: logged,
    nothing sent.
    """
    tenant_id = _id(result.tenant_id, "tenant")
    channel_id = _id(result.channel_id, "channel")
    conversation_id = _id(result.conversation_id, "conversation")
    group_id = _optional_id(result.group_id, "group")
    now = _moment(now)
    if group_id is None:
        logger.info(
            "%s: conversation %s has no group to name; the page notices alone", TIMEOUT_REMINDER, conversation_id
        )
        return ()
    return _remind(
        engine,
        purpose=TIMEOUT_REMINDER,
        tenant_id=tenant_id,
        channel_id=channel_id,
        group_id=group_id,
        conversation_id=conversation_id,
        now=now,
        send=send,
    )
