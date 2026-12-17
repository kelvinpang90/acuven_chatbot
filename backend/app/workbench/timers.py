"""The background loop's first four timers: grouping, the first reply, the queue, the idle time (CHAT-TASK-056).

DESIGN_WORKBENCH.md 0.4 section 7.3's first four rows, 6.3's 超时收回 and the
first half of W-09. Four functions for the loop to call, each with the
moment of its pass:

- `group_due`: `grouping_due_at` not after the moment -- CHAT-TASK-055's
  `grouping.group_when_due`, the default group.
- `reclaim_due`: `reply_due_at` not after the moment -- 6.3's 超时收回. The
  colleague who has it is written away; the customer's round goes back to
  its group (the default group when it had none) and is chosen for there in
  the same transaction, as CHAT-TASK-048's `rounds.reclaim` has it -- the
  colleague is excluded this round, and away besides -- and a round not the
  customer's ends. The supervisors and the colleague are to be told
  (section 10); that is W-10's, and the result carries what it needs:
  `Reclaimed`, one for each conversation taken back.
- `queue_due`: `queued_at` a day or more before the moment -- the round ends,
  `queue_expired` (R-9.27).
- `idle_due`: a round going on, `expires_at` not after the moment, and
  `queued_at`, `reply_due_at` and `grouping_due_at` all empty -- the round
  ends, `idle_expired`. The idle expiry gives way to the other three: a round
  in the queue, waiting for its group or for its first reply is never ended
  by it, whatever its `expires_at`. A colleague who had it has room again,
  and after the pass the queue of each such tenant is filled
  (`operations.fill_openings`); its failure is logged and left to the loop.

Each looks for the due rows with a plain read, on channels that assign
only, earliest due first and at most `limit` of them, then handles them one
by one, each in a transaction of its own (CHAT-TASK-049's
`operations.transaction`, run again on a deadlock) with its locks in their
order (`operations.lock`: the settings row, the tenant's, the channel's, the
conversation's, then the colleague's account, exclusive, for `reclaim_due`).
Under the locks the row is checked again -- still the tenant's, the channel
still assigns, still due, and for `reclaim_due` still the colleague the read
found -- and when it no longer is, nothing at all is written: a claim, a
transfer, a reply or another process got there first. So the same moment
twice, or two processes at once, do it once. Rows on a channel that does not
assign are not touched: conversations/store.py's `end_expired` ends theirs.

Ending a round is CHAT-TASK-048's `rounds.end_round`; every record written
here is `actor_kind` `system`, the reason `reply_timeout` for a conversation
taken back on time, and `queue_expired` or `idle_expired` for a round ended.
Choosing writes its own records (`auto`), and `group_when_due` its own. The
customer is told nothing by any of the four (section 11, P-30).

A conversation that fails is logged in one line -- its id, the timer, the
error's type -- and the rest go on; the result lists it. Neither a log line
nor an error quotes a customer's number or what anyone said: MySQL's own
words could, and are never used. The loop itself, presence and the idle
time of accounts, accounts expiring, replies of unknown outcome and the
notices are not here. The caller gives the moment; no clock is read here.
Moments are naive datetimes in the container's local time, cut to the
millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.workbench import assignment, bulk, grouping, operations, rounds

logger = logging.getLogger(__name__)

# The four timers, as results and log lines name them.
GROUPING = "grouping"
REPLY = "reply"
QUEUE = "queue"
IDLE = "idle"
TIMERS = (GROUPING, REPLY, QUEUE, IDLE)

# assignment_event.reason, those written here.
REPLY_TIMEOUT = "reply_timeout"
QUEUE_EXPIRED = bulk.QUEUE_EXPIRED
IDLE_EXPIRED = rounds.IDLE_EXPIRED
# How long a conversation waits in a queue before its round ends (7.3, R-9.27).
QUEUE_LIMIT = bulk.QUEUE_LIMIT
# workbench_account.presence.
AWAY = "away"
# How many due rows one call handles at most.
BATCH = 200

# Why a rule did nothing.
NOT_DUE = "not_due"

# The plain reads: the due rows on channels that assign, earliest due first.
_FIND = (
    "SELECT c.id, c.tenant_id, c.channel_id, c.assignee_id FROM customer_conversation c"
    " JOIN channel ch ON ch.id = c.channel_id WHERE ch.assignment_enabled = 1 AND {where}"
    " ORDER BY {order}, c.id LIMIT :limit"
)
_FIND_GROUPING = sa.text(_FIND.format(where="c.grouping_due_at <= :now", order="c.grouping_due_at"))
_FIND_REPLY = sa.text(
    _FIND.format(where="c.reply_due_at <= :now AND c.assignee_id IS NOT NULL", order="c.reply_due_at")
)
_FIND_QUEUE = sa.text(_FIND.format(where="c.queued_at <= :cutoff", order="c.queued_at"))
_FIND_IDLE = sa.text(
    _FIND.format(
        where="c.state <> 'ai' AND c.expires_at <= :now AND c.queued_at IS NULL AND c.reply_due_at IS NULL"
        " AND c.grouping_due_at IS NULL",
        order="c.expires_at",
    )
)
_LOCK_CONVERSATION = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
_AWAY = sa.text("UPDATE workbench_account SET presence = :away WHERE id = :id")


class TimersUnavailable(RuntimeError):
    """The due rows could not be read; nothing was changed.

    The message names the timer, the error's type and MySQL's number, and
    never a customer or MySQL's own words.
    """


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("the limit must be a whole number above 0")
    return limit


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


# -- the rules, without a database ----------------------------------------------------------


def is_grouping_due(row: rounds.Conversation, now: datetime) -> bool:
    """A round waiting for its group whose grouping time is up (7.3 定组到时)."""
    return row.state != rounds.AI and row.grouping_due_at is not None and row.grouping_due_at <= now


def is_reply_due(row: rounds.Conversation, now: datetime) -> bool:
    """A round waiting for its first reply past the time (7.3 超时收回)."""
    return (
        row.state != rounds.AI
        and row.assignee_id is not None
        and row.reply_due_at is not None
        and row.reply_due_at <= now
    )


def is_queue_due(row: rounds.Conversation, now: datetime) -> bool:
    """A round a day or more in the queue (7.3 排队到期)."""
    return row.state != rounds.AI and bulk.queue_expired(row, now)


def is_idle_due(row: rounds.Conversation, now: datetime) -> bool:
    """A round going on with none of the other three timers, past `expires_at` (7.3 空闲到期)."""
    return rounds.lapsed(row, now)


def on_time(row: rounds.Conversation, now: datetime, *, default_group_id: int | None) -> rounds.Outcome:
    """The conversation taken back from the colleague who did not reply in time (6.3 超时收回).

    Refused as `NOT_DUE`, nothing changed, when it is not waiting for a first
    reply past the time. Else `rounds.reclaim`, `system`, `reply_timeout`:
    the customer's round in its group -- `default_group_id` when it had
    none, which is then required -- queued from `now` and to choose; a round
    not the customer's ended. Writing the colleague away is the caller's.
    """
    now = _moment(now)
    if not is_reply_due(row, now):
        return rounds.Outcome(row, refused=NOT_DUE)
    return rounds.reclaim(row, now, actor_kind=rounds.SYSTEM, reason=REPLY_TIMEOUT, default_group_id=default_group_id)


def expired(row: rounds.Conversation, now: datetime, *, reason: str) -> rounds.Outcome:
    """The round ended, `system`, when the timer `reason` names is up; else `NOT_DUE`, nothing changed."""
    now = _moment(now)
    if reason == QUEUE_EXPIRED:
        due = is_queue_due(row, now)
    elif reason == IDLE_EXPIRED:
        due = is_idle_due(row, now)
    else:
        raise ValueError(f"the reason must be {QUEUE_EXPIRED} or {IDLE_EXPIRED}, not {reason!r}")
    if not due:
        return rounds.Outcome(row, refused=NOT_DUE)
    return rounds.end_round(row, now, actor_kind=rounds.SYSTEM, reason=reason)


# -- the results ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reclaimed:
    """A conversation taken back on time, and what telling of it needs (section 10, W-10).

    `account_id`: the colleague it was taken from, now away, to get
    `reclaimed_from_you`; the tenant's supervisors get `reply_timeout`, by
    WhatsApp through `channel_id`'s number with `group_id`'s name -- the
    conversation's group after it was taken back, or for a round that ended
    the group it had (None when none). `ended`: the round was not the
    customer's and ended. `assignee_id`: who it was chosen for, None when
    queued or ended.

    For followup.py (CHAT-TASK-061), and not compared: `previous_group_id`,
    the group it had before it was taken back (None when none);
    `queued_at`, when it is in a queue after the choice, the moment it went
    in; `due_at`, the `reply_due_at` it was taken back at.
    """

    tenant_id: int
    channel_id: int
    conversation_id: int
    round_no: int
    account_id: int
    group_id: int | None
    ended: bool
    assignee_id: int | None = None
    selection: assignment.Selection | None = None
    previous_group_id: int | None = field(default=None, compare=False)
    queued_at: datetime | None = field(default=None, compare=False)
    due_at: datetime | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Swept:
    """What one call came to.

    `timer`: one of `TIMERS`. `found`: how many due rows the plain read
    found. `done`: the conversations changed, in the order handled;
    `failed`: those that raised, and were left as they were. `reclaimed`:
    `reclaim_due`'s, one for each in `done`. `grouped`: `group_due`'s,
    the grouping results of those in `done`, left out of the repr.
    `freed_account_ids`: `idle_due`'s, the colleagues who had a round ended;
    `openings`: what filling those tenants' queues then did.
    """

    timer: str
    found: int = 0
    done: tuple[int, ...] = ()
    failed: tuple[int, ...] = ()
    reclaimed: tuple[Reclaimed, ...] = ()
    grouped: tuple[grouping.Result, ...] = field(default=(), repr=False)
    freed_account_ids: tuple[int, ...] = ()
    openings: tuple[assignment.Selection, ...] = ()


# -- in the database --------------------------------------------------------------------------


class _Due(NamedTuple):
    """A due row as the plain read found it."""

    id: int
    tenant_id: int
    channel_id: int
    assignee_id: int | None


def _find(engine: Engine, timer: str, statement: sa.TextClause, params: Mapping[str, Any]) -> list[_Due]:
    """The due rows, by a plain read on a connection closed again; nothing is locked."""
    try:
        with engine.connect() as connection:
            rows = connection.execute(statement, dict(params)).all()
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise TimersUnavailable(
            f"cannot read the conversations due for the {timer} timer ({cause}, MySQL error {_error_code(error)})"
        ) from None
    return [_Due(row.id, row.tenant_id, row.channel_id, row.assignee_id) for row in rows]


def _held(
    connection: Connection, due: _Due, *, account_id: int | None = None
) -> tuple[operations.Locked, dict[str, Any]] | None:
    """The locks in their order; what was locked and the row, or None when the channel no longer assigns."""
    locked = operations.lock(
        connection,
        tenant_id=due.tenant_id,
        channel_id=due.channel_id,
        conversation_ids=(due.id,),
        write_account_ids=() if account_id is None else (account_id,),
    )
    if locked is None or locked.channel is None or not locked.channel["assignment_enabled"]:
        return None
    before = locked.conversations.get(due.id)
    if before is None or before["channel_id"] != due.channel_id:  # pragma: no cover - a row's place never changes
        return None
    return locked, before


def _each(timer: str, found: list[_Due], handle: Callable[[_Due], Any]) -> tuple[list[tuple[_Due, Any]], list[int]]:
    """`handle` on each row in turn; a failure logged in one line and the rest gone on with.

    Returns those done, each with what came of it (None: nothing to do), and the ids of those that failed.
    """
    done, failed = [], []
    for due in found:
        try:
            outcome = handle(due)
        except Exception as error:  # one row never holds up the others; the next pass tries it again
            logger.warning(
                "the %s timer failed on conversation %s of tenant %s (%s); left as it was",
                timer,
                due.id,
                due.tenant_id,
                type(error).__name__,
            )
            failed.append(due.id)
            continue
        if outcome is not None:
            done.append((due, outcome))
    return done, failed


def group_due(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """The default group for each round whose grouping time is up (7.3 定组到时, 7.1 step 5).

    `grouping.group_when_due` on each, which locks and checks again; a
    tenant with no default group is a failure of that row, logged.
    """
    now = _moment(now)
    limit = _limit(limit)
    found = _find(engine, GROUPING, _FIND_GROUPING, {"now": now, "limit": limit})

    def handle(due: _Due) -> grouping.Result | None:
        result = grouping.group_when_due(engine, tenant_id=due.tenant_id, conversation_id=due.id, now=now)
        return result if result.changed else None

    done, failed = _each(GROUPING, found, handle)
    return Swept(
        GROUPING,
        found=len(found),
        done=tuple(due.id for due, _ in done),
        failed=tuple(failed),
        grouped=tuple(result for _, result in done),
    )


def reclaim_due(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each conversation whose first reply is overdue taken back, its colleague away (7.3 超时收回, 6.3)."""
    now = _moment(now)
    limit = _limit(limit)
    found = _find(engine, REPLY, _FIND_REPLY, {"now": now, "limit": limit})

    def work(connection: Connection, due: _Due) -> Reclaimed | None:
        held = _held(connection, due, account_id=due.assignee_id)
        if held is None:
            return None
        locked, before = held
        row = operations.rules_row(before)
        if row.assignee_id != due.assignee_id:
            # Given to someone else since it was found: theirs is a timer of its own, for a later pass.
            return None
        outcome = on_time(row, now, default_group_id=locked.settings["default_group_id"])
        if outcome.refused is not None:
            return None
        account = locked.accounts.get(row.assignee_id)
        if account is not None and account["presence"] != AWAY:
            # First, so the choice that follows never falls on them.
            connection.execute(_AWAY, {"id": row.assignee_id, "away": AWAY})
        operations.write(connection, tenant_id=due.tenant_id, conversation_id=due.id, outcome=outcome, now=now)
        selection = None
        if outcome.choose:
            selection = assignment.assign(connection, conversation_id=due.id, now=now, just_queued=True)
        after = connection.execute(_LOCK_CONVERSATION, {"id": due.id}).mappings().one()
        ended = after["state"] == rounds.AI
        return Reclaimed(
            tenant_id=due.tenant_id,
            channel_id=due.channel_id,
            conversation_id=due.id,
            round_no=row.round_no,
            account_id=row.assignee_id,
            group_id=row.group_id if ended else after["group_id"],
            ended=ended,
            assignee_id=after["assignee_id"],
            selection=selection,
            previous_group_id=row.group_id,
            queued_at=after["queued_at"],
            due_at=row.reply_due_at,
        )

    done, failed = _each(
        REPLY, found, lambda due: operations.transaction(engine, lambda connection: work(connection, due))
    )
    return Swept(
        REPLY,
        found=len(found),
        done=tuple(due.id for due, _ in done),
        failed=tuple(failed),
        reclaimed=tuple(reclaimed for _, reclaimed in done),
    )


@dataclass(frozen=True)
class _Ended:
    """A round ended here, and who had it."""

    assignee_id: int | None


def _end_due(engine: Engine, timer: str, found: list[_Due], now: datetime, reason: str):
    """Each row's round ended when, locked, it is still due; see `_each` for what is returned."""

    def work(connection: Connection, due: _Due) -> _Ended | None:
        held = _held(connection, due)
        if held is None:
            return None
        _, before = held
        row = operations.rules_row(before)
        outcome = expired(row, now, reason=reason)
        if outcome.refused is not None:
            return None
        operations.write(connection, tenant_id=due.tenant_id, conversation_id=due.id, outcome=outcome, now=now)
        return _Ended(row.assignee_id)

    return _each(timer, found, lambda due: operations.transaction(engine, lambda connection: work(connection, due)))


def queue_due(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each round a day or more in the queue ended, `queue_expired`; the customer is not told (7.3 排队到期, P-30)."""
    now = _moment(now)
    limit = _limit(limit)
    found = _find(engine, QUEUE, _FIND_QUEUE, {"cutoff": now - QUEUE_LIMIT, "limit": limit})
    done, failed = _end_due(engine, QUEUE, found, now, QUEUE_EXPIRED)
    return Swept(QUEUE, found=len(found), done=tuple(due.id for due, _ in done), failed=tuple(failed))


def idle_due(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each round past `expires_at` with none of the other three timers ended, `idle_expired` (7.3 空闲到期).

    Afterwards, for each tenant where a colleague had one of them, the queue
    is filled (`operations.fill_openings`), as when any operation frees room.
    """
    now = _moment(now)
    limit = _limit(limit)
    found = _find(engine, IDLE, _FIND_IDLE, {"now": now, "limit": limit})
    done, failed = _end_due(engine, IDLE, found, now, IDLE_EXPIRED)

    freed: dict[int, int] = {}  # tenant -> the last conversation that freed room there, for the log line
    for due, ended in done:
        if ended.assignee_id is not None:
            freed[due.tenant_id] = due.id
    openings: list[assignment.Selection] = []
    for tenant_id, conversation_id in sorted(freed.items()):
        filled = operations.fill_openings(engine, tenant_id=tenant_id, conversation_id=conversation_id, now=now)
        openings.extend(filled or ())
    return Swept(
        IDLE,
        found=len(found),
        done=tuple(due.id for due, _ in done),
        failed=tuple(failed),
        freed_account_ids=tuple(sorted({ended.assignee_id for _, ended in done if ended.assignee_id is not None})),
        openings=tuple(openings),
    )
