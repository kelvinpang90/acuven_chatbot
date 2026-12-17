"""The workbench's part of the background loop: the eight timers, the queues, the notices (CHAT-TASK-065).

DESIGN_WORKBENCH.md 0.4 sections 7.3, the end of 7.2, D-10 and the loop
itself of W-09. services/handover.py's `run_expiry_forever` calls `run_round`
every 5 seconds, after ending the lapsed takeovers that were always its own;
no thread or interval of its own here. One pass, in this order:

1. `GROUPING`: CHAT-TASK-056's `timers.group_due`. Then, for each tenant, the
   page notices of those that went into a queue (CHAT-TASK-061's
   `followup.notify`), and then each customer told the line of 6.3's 定组 --
   passed to a colleague or in the queue -- by CHAT-TASK-064's
   `telling.tell`, before anything else is done, so no later step can have
   moved the conversation and made the line wrong.
2. `REPLY`: `timers.reclaim_due`, then each tenant's notices of the
   conversations taken back, those then in a queue included.
3. `QUEUE` and 4. `IDLE`: `timers.queue_due` and `timers.idle_due`. The
   customer is not told (P-30), nor is anyone else.
5. `INACTIVE`, 6. `PAGE_GONE`: CHAT-TASK-057's `presence.away_when_inactive`
   and `presence.away_when_page_gone`.
7. `ACCOUNT_EXPIRY`: `presence.expire_accounts`, then each tenant's notices
   of the conversations taken back from the accounts; `followup.notify`
   judges which of them went into a queue.
8. `REPLY_OUTCOME`: `presence.mark_replies_unknown`.
9. `OPENINGS`: `assignment.fill_openings` for each tenant with a
   conversation in a queue on a channel that assigns (7.2's last paragraph,
   the fallback). Tenants with none are not called.

Last, the supervisors' WhatsApp reminders claimed with the notices are sent
(`followup.remind`). Each timer handles as many rows as its own limit, and
leaves the rest to the next pass; filling the queues has none, and goes on
until no one has room, on purpose. The workbench API's switch
(WORKBENCH_ENABLED) is the API's alone: the loop runs whatever it says.

With no channel assigning, the first four and the queues only read: their
reads find nothing on a channel that does not assign. The other four do not
care whether any channel assigns.

Each step is its own: one that raises is a line in the log -- the step and
the error's type, never a customer's number or what anyone said -- and the
rest of the pass goes on. So is each customer told, each tenant's notices
and the reminders. Telling
and sending wait on Meta with no transaction open, and a slow one delays the
next pass, on purpose: every due moment is on its row, and a pass late misses
none.

Two processes running this at once do each row once: the timers check each
row again under its locks, and only the process that did it gets it back, so
only that one writes the notices and tells the customer. The caller gives the
moment; no clock is read here. Moments are naive datetimes in the container's
local time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app.tenancy import db as tenancy_db
from app.workbench import assignment, followup, grouping, presence, telling, timers
from app.workbench.notices_whatsapp import Claim, Reminder, Send

logger = logging.getLogger(__name__)

# The nine steps of a pass, in their order, as the result and the log lines name them.
GROUPING = timers.GROUPING
REPLY = timers.REPLY
QUEUE = timers.QUEUE
IDLE = timers.IDLE
INACTIVE = presence.INACTIVE
PAGE_GONE = presence.PAGE_GONE
ACCOUNT_EXPIRY = presence.ACCOUNT_EXPIRY
REPLY_OUTCOME = presence.REPLY_OUTCOME
OPENINGS = "openings"
STEPS = (GROUPING, REPLY, QUEUE, IDLE, INACTIVE, PAGE_GONE, ACCOUNT_EXPIRY, REPLY_OUTCOME, OPENINGS)

# The line a customer is told when the grouping time set their group (6.3 定组, section 11).
LINES = {grouping.ASSIGNED: telling.ASSIGNED, grouping.QUEUED: telling.QUEUED}

# The tenants with a conversation in a queue on a channel that assigns: a plain read.
_QUEUED_TENANTS = sa.text(
    "SELECT DISTINCT c.tenant_id FROM customer_conversation c JOIN channel ch ON ch.id = c.channel_id"
    " WHERE ch.assignment_enabled = 1 AND c.queued_at IS NOT NULL ORDER BY c.tenant_id"
)

# As `telling.tell`: the channel's id, the customer, the line; whether it went out.
Tell = Callable[[int, str, str], bool]


@dataclass
class Pass:
    """What one pass came to.

    `done`: the steps that ran to their end, in order; `failed`: those that
    raised. `swept`: what each step done came to, by its name -- the timers'
    `Swept`, and for `OPENINGS` the selections by tenant. `told`: (conversation
    id, line) of each customer told, in order, whether it went out or not.
    `claims`: the reminders claimed; `reminders`: what came of sending them.
    """

    done: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    swept: dict[str, Any] = field(default_factory=dict)
    told: list[tuple[int, str]] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    reminders: tuple[Reminder, ...] = ()


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _by_tenant(pairs: Iterable[tuple[int, Any]]) -> list[tuple[int, list]]:
    """(tenant, item) pairs gathered by tenant, smallest tenant first, each tenant's items in their order."""
    gathered: dict[int, list] = {}
    for tenant_id, item in pairs:
        gathered.setdefault(tenant_id, []).append(item)
    return sorted(gathered.items())


def _tell(tell: Tell, row: Mapping[str, Any], line: str) -> None:
    """The customer of the conversation `row` told `line`; a failure a line in the log, by the conversation's id."""
    try:
        tell(row["channel_id"], row["customer_ref"], line)
    except Exception as error:  # the next customer is told all the same
        logger.error("telling the customer of conversation %s failed (%s)", row["id"], type(error).__name__)


def _notify(engine: Engine, tenant_id: int, now: datetime, result: Pass, **conversations: Any) -> None:
    """`followup.notify` for one tenant, its claims kept; a failure a line in the log, by the tenant's id.

    The step's own work is committed by then and is not found again, so a
    tenant whose notices fail must not cost the others theirs, nor the
    customers their line.
    """
    try:
        result.claims.extend(followup.notify(engine, tenant_id=tenant_id, now=now, **conversations))
    except Exception as error:  # the other tenants' notices and the customers' lines all the same
        logger.error(
            "the workbench loop could not write the notices of tenant %s (%s)", tenant_id, type(error).__name__
        )


# -- the steps that are told of -----------------------------------------------------------------


def _grouping(engine: Engine, now: datetime, tell: Tell, result: Pass) -> timers.Swept:
    """The grouping times up; the notices of those queued, then each customer told, before the next step."""
    swept = timers.group_due(engine, now=now)
    grouped = [done for done in swept.grouped if done.outcome in LINES and done.after is not None]
    queued = _by_tenant(
        (done.after["tenant_id"], done.conversation_id) for done in grouped if done.outcome == grouping.QUEUED
    )
    for tenant_id, conversation_ids in queued:
        _notify(engine, tenant_id, now, result, queued_ids=conversation_ids)
    for done in grouped:
        line = LINES[done.outcome]
        _tell(tell, done.after, line)
        result.told.append((done.conversation_id, line))
    return swept


def _reclaimed(engine: Engine, now: datetime, result: Pass) -> timers.Swept:
    """The first replies overdue taken back; then each tenant's notices of them."""
    swept = timers.reclaim_due(engine, now=now)
    for tenant_id, reclaimed in _by_tenant((done.tenant_id, done) for done in swept.reclaimed):
        _notify(engine, tenant_id, now, result, reclaimed=reclaimed)
    return swept


def _expired_accounts(engine: Engine, now: datetime, result: Pass) -> presence.Swept:
    """The accounts past their expiry disabled; then each tenant's notices of the queues they went into."""
    swept = presence.expire_accounts(engine, now=now)
    taken_back = _by_tenant(
        (taken.tenant_id, conversation_id)
        for taken in swept.taken_back
        for conversation_id in taken.conversation_ids
    )
    for tenant_id, conversation_ids in taken_back:
        _notify(engine, tenant_id, now, result, queued_ids=conversation_ids)
    return swept


def _fill_queues(engine: Engine, now: datetime) -> dict[int, tuple[assignment.Selection, ...]]:
    """`assignment.fill_openings` for each tenant with a queue on a channel that assigns; a tenant that fails logged."""
    with engine.connect() as connection:
        tenants = list(connection.execute(_QUEUED_TENANTS).scalars())
    filled = {}
    for tenant_id in tenants:
        try:
            filled[tenant_id] = tuple(assignment.fill_openings(engine, tenant_id=tenant_id, now=now))
        except Exception as error:  # the other tenants' queues all the same; the next pass tries again
            logger.error(
                "the workbench loop could not fill the queue of tenant %s (%s)", tenant_id, type(error).__name__
            )
    return filled


def _remind(engine: Engine, claims: list[Claim], send: Send | None) -> tuple[Reminder, ...]:
    if not claims:
        return ()
    try:
        return followup.remind(engine, claims, send=send)
    except Exception as error:  # pragma: no cover - remind raises nothing; the loop lives on regardless
        logger.error("the workbench loop's reminders were not sent (%s)", type(error).__name__)
        return ()


# -- the pass -----------------------------------------------------------------------------------


def run_round(
    engine: Engine | None = None, *, now: datetime, tell: Tell | None = None, send: Send | None = None
) -> Pass:
    """One pass of the nine steps at `now`, then the reminders; see the module's docstring.

    `engine` None is the runtime engine of app.tenancy.db; one that cannot
    be had is a line in the log and nothing done. `tell` is `telling.tell`
    and `send` `whatsapp.send_raw` (through `followup.remind`) unless given.
    Nothing is raised.
    """
    result = Pass()
    try:
        now = _moment(now)
        engine = tenancy_db.runtime_engine() if engine is None else engine
    except Exception as error:
        logger.error("the workbench loop did not run this pass (%s)", type(error).__name__)
        return result
    tell = telling.tell if tell is None else tell

    def step(name: str, work: Callable[[], Any]) -> None:
        try:
            result.swept[name] = work()
        except Exception as error:  # one step never holds up the others; the next pass tries it again
            logger.error("the workbench loop's %s step failed (%s); the rest go on", name, type(error).__name__)
            result.failed.append(name)
        else:
            result.done.append(name)

    step(GROUPING, lambda: _grouping(engine, now, tell, result))
    step(REPLY, lambda: _reclaimed(engine, now, result))
    step(QUEUE, lambda: timers.queue_due(engine, now=now))
    step(IDLE, lambda: timers.idle_due(engine, now=now))
    step(INACTIVE, lambda: presence.away_when_inactive(engine, now=now))
    step(PAGE_GONE, lambda: presence.away_when_page_gone(engine, now=now))
    step(ACCOUNT_EXPIRY, lambda: _expired_accounts(engine, now, result))
    step(REPLY_OUTCOME, lambda: presence.mark_replies_unknown(engine, now=now))
    step(OPENINGS, lambda: _fill_queues(engine, now))
    result.reminders = _remind(engine, result.claims, send)
    return result
