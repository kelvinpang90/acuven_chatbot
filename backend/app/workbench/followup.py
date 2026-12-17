"""After an assignment is committed: the notices it calls for, then the supervisors' WhatsApp (CHAT-TASK-061).

DESIGN_WORKBENCH.md 0.4 section 10, D-15 and the wiring of W-10. Two
functions for whoever commits an assignment -- an operation, the loop, a
deletion -- to call after its commit:

- `notify`: the page notices, in a transaction of its own, and the WhatsApp
  reminders claimed in that same transaction (notices_whatsapp.py's
  `claim`); returns the claims. It is quick: nothing is sent.
- `remind`: sends the claims (`notices_whatsapp.send_claimed`), one
  supervisor after another, in no transaction. Slow, so the caller tells the
  customer first and calls this after.

`notify` is given the tenant, the moment (not before the operation's), and:

- `queued_ids`: the conversations this operation put in a queue -- in one
  after it, and with `queued_at` other than before it. A queue going from
  empty to having a conversation is judged here, not by the operations: for
  the group of each one still in its queue, a `queue_waiting` notice is
  written unless some conversation now in that group's queue already has a
  `queue_waiting` notice about this group written no earlier than it went
  in. A group deleted into this one does not count its old group's notices.
  The notice names the earliest in the queue (`queued_at`, then id). So it
  is the queue going from empty to not, and a notice that failed to be
  written for the one before is made up by the next. One a group, at most,
  each call; called twice, the second finds the first's.
- `default_group_id`: the default group, when CHAT-TASK-053 judged that
  deleting a group took its queue from empty to having conversations. Their
  `queued_at` is kept (R-9.7), so the rule above cannot tell: the earliest in
  that queue now is named, once, and none when it has none. The caller calls
  once after its commit; this is not guarded against twice.
- `reclaimed`: CHAT-TASK-056's `timers.Reclaimed`, each conversation taken
  back on time: `reply_timeout` to each supervisor but the colleague, and
  `reclaimed_from_you` to the colleague (notices.py's `reclaimed_rows`). Not
  guarded against twice either. One that went into a queue after
  (`queued_at`) counts as in `queued_ids`.

A notice's moment is the later of the moment given and the `queued_at` of
the conversation it names, so one queued again by another process just now
is neither missed nor told twice. Accepted, on purpose: a queue whose
earliest was told of and then taken while later ones wait is told again when
another comes in; a process stopped between the assignment's commit and
`notify` tells no one until the group's next one comes in; one stopped
after the claim and before the send leaves that supervisor one WhatsApp
short, the page notice there.

The WhatsApp reminders: the timeouts first, by when they were due, then the
queues, by when the conversation named went in; each on the channel of the
conversation its notice names, with the group's name -- for a timeout the
group it had before, or the tenant's default group's name when it had none.
At most one a supervisor in five minutes (D-15); see notices_whatsapp.py.

The transaction takes CHAT-TASK-049's locks in their order: the tenant's
settings row first (`operations.lock`), then every read that judges is a
locking one -- the conversations, the accounts, the groups, then the
notices. A tenant with no settings row has nothing assigned and is told
nothing. A conversation that is not the tenant's is taken as not there.

Nothing is raised to the caller, whose assignment is committed already: a
failure is a line in the log -- ids and the error's type, never a customer's
number or what anyone said -- and when the notices were not written, there
is nothing to send. With nothing to tell of, no transaction is opened. The
caller gives the moment; no clock is read here. Moments are naive datetimes
in the container's local time, cut to the millisecond as DATETIME(3) keeps
them.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.workbench import notices, notices_whatsapp, operations
from app.workbench.notices_whatsapp import Claim, Event, Reminder, Send
from app.workbench.timers import Reclaimed

logger = logging.getLogger(__name__)

_CONVERSATIONS = sa.text(
    "SELECT id, channel_id, group_id, queued_at FROM customer_conversation"
    " WHERE tenant_id = :tenant_id AND id IN :ids ORDER BY id FOR SHARE"
).bindparams(sa.bindparam("ids", expanding=True))
_QUEUE = sa.text(
    "SELECT id, channel_id, queued_at FROM customer_conversation"
    " WHERE tenant_id = :tenant_id AND group_id = :group_id AND queued_at IS NOT NULL ORDER BY queued_at, id FOR SHARE"
)
_GROUPS = sa.text(
    "SELECT id, name FROM agent_group WHERE tenant_id = :tenant_id AND id IN :ids ORDER BY id FOR SHARE"
).bindparams(sa.bindparam("ids", expanding=True))
_QUEUE_NOTICES = sa.text(
    "SELECT customer_conversation_id, created_at FROM workbench_notice"
    " WHERE customer_conversation_id IN :ids AND kind = :kind AND group_id = :group_id FOR SHARE"
).bindparams(sa.bindparam("ids", expanding=True))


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


def _cause(error: Exception) -> str:
    return type(getattr(error, "orig", None) or error).__name__


# -- the rules, without a database ----------------------------------------------------------


class Queued(NamedTuple):
    """A conversation in a group's queue: its id, its channel, when it went in."""

    id: int
    channel_id: int
    queued_at: datetime


class Told(NamedTuple):
    """A `queue_waiting` notice about the group: the conversation it names, and when it was written."""

    conversation_id: int
    created_at: datetime


def earliest(queue: Iterable[Queued]) -> Queued | None:
    """The first in the queue: `queued_at`, then the smallest id; None when it is empty."""
    return min(queue, key=lambda queued: (queued.queued_at, queued.id), default=None)


def already_told(queue: Sequence[Queued], told: Iterable[Told]) -> bool:
    """Whether some conversation now in the queue has a notice about the group written no earlier than it went in."""
    went_in = {queued.id: queued.queued_at for queued in queue}
    return any(
        notice.conversation_id in went_in and notice.created_at >= went_in[notice.conversation_id] for notice in told
    )


def notice_moment(now: datetime, queued_at: datetime) -> datetime:
    """A queue's notice is written at the later of the moment given and when the conversation it names went in."""
    return max(now, queued_at)


# -- in the transaction ---------------------------------------------------------------------


class _Pointed(NamedTuple):
    """A queue to tell of: the group, and the conversation the notice names."""

    group_id: int
    conversation: Queued


def _queue(connection: Connection, tenant_id: int, group_id: int) -> list[Queued]:
    rows = connection.execute(_QUEUE, {"tenant_id": tenant_id, "group_id": group_id})
    return [Queued(row.id, row.channel_id, row.queued_at) for row in rows]


def _told(connection: Connection, group_id: int, queue: Sequence[Queued]) -> list[Told]:
    if not queue:
        return []
    rows = connection.execute(
        _QUEUE_NOTICES, {"ids": [queued.id for queued in queue], "kind": notices.QUEUE_WAITING, "group_id": group_id}
    )
    return [Told(row.customer_conversation_id, row.created_at) for row in rows]


def _names(connection: Connection, tenant_id: int, group_ids: Iterable[int | None]) -> dict[int, str]:
    """The groups' names, deleted or not; only the tenant's."""
    wanted = sorted({group_id for group_id in group_ids if group_id is not None})
    if not wanted:
        return {}
    return {row.id: row.name for row in connection.execute(_GROUPS, {"tenant_id": tenant_id, "ids": wanted})}


def _insert(connection: Connection, rows: list[dict[str, Any]], kind: str) -> tuple[tuple[int, int], ...]:
    """Write the notices one by one; (notice id, account id) of those of `kind`."""
    written = []
    for row in rows:
        notice_id = connection.execute(notices.NOTICE.insert().values(**row)).inserted_primary_key[0]
        if row["kind"] == kind:
            written.append((notice_id, row["account_id"]))
    return tuple(written)


def _work(
    connection: Connection,
    *,
    tenant_id: int,
    now: datetime,
    queued_ids: tuple[int, ...],
    reclaimed: tuple[Reclaimed, ...],
    default_group_id: int | None,
) -> tuple[Claim, ...]:
    locked = operations.lock(connection, tenant_id=tenant_id)
    if locked is None:
        logger.info("followup: tenant %s has no assignment settings; no one told", tenant_id)
        return ()
    asked = sorted(set(queued_ids) | {result.conversation_id for result in reclaimed})
    rows = {}
    if asked:
        found = connection.execute(_CONVERSATIONS, {"tenant_id": tenant_id, "ids": asked})
        rows = {row.id: row for row in found}
    taken_back = [result for result in reclaimed if result.tenant_id == tenant_id and result.conversation_id in rows]
    entered = set(queued_ids) | {result.conversation_id for result in taken_back if result.queued_at is not None}
    groups = sorted(
        {
            rows[conversation_id].group_id
            for conversation_id in entered
            if conversation_id in rows
            and rows[conversation_id].queued_at is not None
            and rows[conversation_id].group_id is not None
        }
    )

    queues: dict[int, list[Queued]] = {}
    for group_id in ([] if default_group_id is None else [default_group_id]) + groups:
        if group_id not in queues:
            queues[group_id] = _queue(connection, tenant_id, group_id)
    accounts = notices.tenant_accounts(connection, tenant_id)
    default = locked.settings["default_group_id"]
    names = _names(
        connection,
        tenant_id,
        list(queues)
        + [default if result.previous_group_id is None else result.previous_group_id for result in taken_back],
    )

    pointed: list[_Pointed] = []
    if default_group_id is not None:
        first = earliest(queues[default_group_id])
        if first is not None:
            pointed.append(_Pointed(default_group_id, first))
    for group_id in groups:
        if any(queue.group_id == group_id for queue in pointed):
            continue
        queue = queues[group_id]
        if not queue or already_told(queue, _told(connection, group_id, queue)):
            continue
        pointed.append(_Pointed(group_id, earliest(queue)))

    events: list[Event] = []
    for result in sorted(taken_back, key=lambda result: (result.due_at or now, result.conversation_id)):
        written = _insert(connection, notices.reclaimed_rows(accounts, result, now), notices.REPLY_TIMEOUT)
        group_id = default if result.previous_group_id is None else result.previous_group_id
        events.append(
            Event(
                notices_whatsapp.TIMEOUT_REMINDER,
                rows[result.conversation_id].channel_id,
                names.get(group_id),
                now,
                written,
            )
        )
    for queue in sorted(pointed, key=lambda queue: (queue.conversation.queued_at, queue.conversation.id)):
        at = notice_moment(now, queue.conversation.queued_at)
        rows_to_write = notices.queue_waiting_rows(
            accounts, tenant_id=tenant_id, group_id=queue.group_id, now=at, conversation_id=queue.conversation.id
        )
        written = _insert(connection, rows_to_write, notices.QUEUE_WAITING)
        events.append(
            Event(notices_whatsapp.QUEUE_REMINDER, queue.conversation.channel_id, names.get(queue.group_id), at, written)
        )
    return notices_whatsapp.claim(connection, tenant_id=tenant_id, events=events)


# -- the two ----------------------------------------------------------------------------------


def notify(
    engine: Engine,
    *,
    tenant_id: int,
    now: datetime,
    queued_ids: Iterable[int] = (),
    reclaimed: Iterable[Reclaimed] = (),
    default_group_id: int | None = None,
) -> tuple[Claim, ...]:
    """The page notices of an assignment committed, and the WhatsApp reminders claimed with them.

    See the module's docstring for the arguments. Returns the claims for
    `remind`; none when nothing was written, or nothing is to be sent.
    Nothing is raised.
    """
    try:
        tenant_id = _id(tenant_id, "tenant")
        now = _moment(now)
        queued_ids = tuple(_id(conversation_id, "conversation") for conversation_id in queued_ids)
        reclaimed = tuple(reclaimed)
        if not all(isinstance(result, Reclaimed) for result in reclaimed):
            raise TypeError("each one taken back must be a timers.Reclaimed")
        if default_group_id is not None:
            default_group_id = _id(default_group_id, "group")
    except (TypeError, ValueError) as error:
        logger.error("followup: nothing told, the arguments are wrong (%s)", type(error).__name__)
        return ()
    if not queued_ids and not reclaimed and default_group_id is None:
        return ()
    try:
        return operations.transaction(
            engine,
            lambda connection: _work(
                connection,
                tenant_id=tenant_id,
                now=now,
                queued_ids=queued_ids,
                reclaimed=reclaimed,
                default_group_id=default_group_id,
            ),
        )
    except Exception as error:  # the assignment is committed; a notice is never worth failing it
        logger.error(
            "followup: the notices of tenant %s were not written (%s); no reminder sent", tenant_id, _cause(error)
        )
        return ()


def remind(engine: Engine, claims: Iterable[Claim], *, send: Send | None = None) -> tuple[Reminder, ...]:
    """Send the reminders `notify` claimed, after the caller's commit and in no transaction.

    `send` is `whatsapp.send_raw` unless given. Returns what came of each.
    Nothing is raised.
    """
    try:
        claims = tuple(claims)
        if not claims:
            return ()
        return notices_whatsapp.send_claimed(engine, claims, send=send)
    except Exception as error:  # pragma: no cover - send_claimed raises nothing; never the caller's problem
        logger.error("followup: the reminders were not sent (%s)", _cause(error))
        return ()
