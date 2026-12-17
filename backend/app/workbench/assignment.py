"""Choosing a colleague for a conversation, or its group's queue (CHAT-TASK-047).

DESIGN_WORKBENCH.md section 7.2, with the columns of sections 5.4, 5.8 and 5.9
it reads and writes: W-05. Three parts:

- The rule, without a database: who the candidates are, and which of them a
  conversation goes to -- the colleague before (R-9.17) when they are one,
  else by the tenant's base way, `round_robin` or `least_busy` (R-9.21) -- or
  none, and so the queue.
- `assign`, the rule's transaction for one conversation. It runs on the
  caller's Connection, in the caller's transaction, and neither commits nor
  rolls back, so setting the group, transferring to a group and taking a
  conversation back can go on to choose in the same transaction (W-06 to
  W-09). The conversation's group, and the `group_set` record, are the
  caller's to write first; this only reads them.
- `fill_openings`, for when a colleague has room again (7.2's last paragraph):
  the tenant's queue, earliest round first, one transaction per conversation.

Two kinds of row are chosen for. One waiting for its group (`grouping_due_at`
set): chosen for, it is assigned or queued in the same update that clears
`grouping_due_at` and `menu_options`, so 5.8's first and fifth constraints
always hold. One in the queue, of which the caller says which kind with
`just_queued`: the caller has just put it there (transferred to a group, taken
back, an account disabled: W-06, W-07, W-09 clear `assignee_id`, set
`queued_at` to now and write their own records first), and with no candidate
it gets the `queued` record it is owed; or it was waiting already (room opened
up, the loop's fallback), and with no candidate nothing at all is written --
no record, not `updated_at`: nothing changed, so it is no operation in 6.3's
sense, and the loop's every pass leaves no trace.

The order `assign` takes its locks in (6.3, D-8):

1. The tenant's assignment_settings row. Only then is anything read for the
   choice.
2. The conversation's row, read again: unless it is still a round the
   customer asked for, with no phone reply, its group set, assigned to no one
   and waiting for its group or queued, nothing is done and the result says
   so.
3. The group's members' account rows, and the conversations in their hands,
   under a shared lock; the round's records too. The caller's transaction may
   have begun before the settings row was locked, so every read from here on
   is a locking read, never the transaction's earlier snapshot. Shared, not
   exclusive: an exclusive lock on every member would deadlock with the
   account commands and logins as the account services' step 4 explains.
4. Only when someone is chosen: every account row of the tenant, shared, for
   the latest `last_auto_assigned_at`; then the chosen one's row, exclusive.

The chosen colleague's `last_auto_assigned_at` becomes the later of the
caller's moment and the tenant's latest plus one millisecond. Read under the
settings row's lock, it rises strictly from one choice to the next, across
transactions too: two choices at the same moment would otherwise tie, and the
tie go to the earlier account every time, which is no turn-taking.
`assigned_at` and `reply_due_at` keep the caller's moment; `updated_at` only
moves later, so a later moment a message left is kept.

Every record here is the automatic rule's (`actor_kind` `auto`): `assigned`,
to the colleague chosen, the reason `last_agent`, `round_robin` or
`least_busy`; or `queued`, to the conversation's group, no reason.

Starting a round, setting the group, taking back on time, the manual
operations, the background loop, notices and the API are W-06 to W-13's.
The caller gives the moment; no clock is read here. Moments are naive
datetimes in the container's local time, cut to the millisecond as
DATETIME(3) keeps them.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import NamedTuple

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.tenancy.models import STRATEGIES, AssignmentEvent

EVENT = AssignmentEvent.__table__

ROUND_ROBIN, LEAST_BUSY = STRATEGIES
# Why a colleague was chosen, as assignment_event's `reason` records it.
LAST_AGENT = "last_agent"
ONLINE = "online"
CUSTOMER = "customer"
AI = "ai"
AUTO = "auto"
# The records of this round that keep a colleague from being chosen again (5.9).
RECLAIMED = "reclaimed"
TRANSFERRED = "transferred"
ASSIGNED_EVENT = "assigned"
QUEUED_EVENT = "queued"
# DATETIME(3)'s step: how far past the tenant's latest a new choice is written.
TICK = timedelta(milliseconds=1)

# What `assign` did, for the caller to go on by.
ASSIGNED = "assigned"
QUEUED = "queued"
STILL_QUEUED = "still_queued"
NOT_ELIGIBLE = "not_eligible"
OUTCOMES = (ASSIGNED, QUEUED, STILL_QUEUED, NOT_ELIGIBLE)

_CONVERSATION_TENANT = sa.text("SELECT tenant_id FROM customer_conversation WHERE id = :id")
_LOCK_SETTINGS = sa.text(
    "SELECT tenant_id, strategy, reply_timeout_seconds, max_auto_assigned"
    " FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE"
)
_LOCK_CONVERSATION = sa.text(
    "SELECT id, tenant_id, state, round_no, round_origin, phone_touched, group_id, grouping_due_at,"
    " queued_at, assignee_id, last_agent_id FROM customer_conversation WHERE id = :id FOR UPDATE"
)
_ACCOUNT_COLUMNS = "a.id, a.created_at, a.last_auto_assigned_at, a.presence, a.disabled_at, a.expires_at"
_SHARE_MEMBERS = sa.text(
    f"SELECT {_ACCOUNT_COLUMNS} FROM agent_group_member m JOIN workbench_account a ON a.id = m.account_id"
    " WHERE m.group_id = :group_id AND a.tenant_id = :tenant_id ORDER BY a.id FOR SHARE"
)
_SHARE_ACCOUNTS = sa.text(
    f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account a WHERE a.tenant_id = :tenant_id ORDER BY a.id FOR SHARE"
)
# Rows rather than COUNT(*): each conversation in a colleague's hands is locked shared.
_SHARE_IN_HAND = sa.text(
    "SELECT assignee_id FROM customer_conversation WHERE tenant_id = :tenant_id AND assignee_id IN :ids FOR SHARE"
).bindparams(sa.bindparam("ids", expanding=True))
_SHARE_ROUND_EVENTS = sa.text(
    "SELECT kind, from_account_id, actor_account_id FROM assignment_event"
    " WHERE customer_conversation_id = :id AND round_no = :round_no AND kind IN (:reclaimed, :transferred)"
    " FOR SHARE"
)
_LOCK_ACCOUNT = sa.text("SELECT id FROM workbench_account WHERE id = :id FOR UPDATE")
_ASSIGN = sa.text(
    "UPDATE customer_conversation SET assignee_id = :account_id, assigned_at = :now, reply_due_at = :reply_due_at,"
    " grouping_due_at = NULL, menu_options = NULL, queued_at = NULL, updated_at = GREATEST(updated_at, :now)"
    " WHERE id = :id"
)
_QUEUE = sa.text(
    "UPDATE customer_conversation SET grouping_due_at = NULL, menu_options = NULL, queued_at = :now,"
    " updated_at = GREATEST(updated_at, :now) WHERE id = :id"
)
_MARK_AUTO_ASSIGNED = sa.text("UPDATE workbench_account SET last_auto_assigned_at = :at WHERE id = :id")
_QUEUE_ORDER = sa.text(
    "SELECT id FROM customer_conversation WHERE tenant_id = :tenant_id AND queued_at IS NOT NULL ORDER BY since, id"
)


class SettingsMissing(LookupError):
    """The conversation's tenant has no assignment_settings row: nothing to lock, nothing was written."""


# -- the rule, without a database -------------------------------------------------------


@dataclass(frozen=True)
class Colleague:
    """A colleague as the rule sees them: their account's columns and the conversations in their hands."""

    id: int
    created_at: datetime
    last_auto_assigned_at: datetime | None
    presence: str
    disabled_at: datetime | None
    expires_at: datetime | None
    in_hand: int = 0


class RoundEvent(NamedTuple):
    """One record of the conversation's round, as far as the candidates go."""

    kind: str
    from_account_id: int | None
    actor_account_id: int | None


@dataclass(frozen=True)
class Choice:
    """The colleague chosen and why; `account_id` None: no candidate, the group's queue."""

    account_id: int | None
    reason: str | None = None


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def available(colleague: Colleague, now: datetime) -> bool:
    """Enabled, not past their expiry (from the moment itself on, as section 4.2 has it), and online."""
    expired = colleague.expires_at is not None and colleague.expires_at <= now
    return colleague.disabled_at is None and not expired and colleague.presence == ONLINE


def has_room(colleague: Colleague, now: datetime, limit: int) -> bool:
    """Available, with fewer conversations in hand than the tenant's limit."""
    return available(colleague, now) and colleague.in_hand < limit


def excluded_this_round(events: Iterable[RoundEvent]) -> frozenset[int]:
    """Who was taken back from this conversation in this round, or transferred it out themselves (5.9).

    A supervisor assigning it from one colleague to another is not that
    colleague transferring it out (example 9).
    """
    excluded = set()
    for event in events:
        if event.from_account_id is None:
            continue
        if event.kind == RECLAIMED:
            excluded.add(event.from_account_id)
        elif event.kind == TRANSFERRED and event.actor_account_id == event.from_account_id:
            excluded.add(event.from_account_id)
    return frozenset(excluded)


def candidates(
    members: Iterable[Colleague], *, now: datetime, limit: int, excluded: Iterable[int] = ()
) -> tuple[Colleague, ...]:
    """The group's members who may be chosen (7.2): with room, and not excluded this round."""
    excluded = frozenset(excluded)
    return tuple(member for member in members if has_room(member, now, limit) and member.id not in excluded)


def _turn(colleague: Colleague) -> tuple:
    """Round robin's order: never chosen first, then the earliest chosen; then the oldest account, then the id."""
    chosen = colleague.last_auto_assigned_at
    return (chosen is not None, chosen or datetime.min, colleague.created_at, colleague.id)


def choose(
    members: Iterable[Colleague],
    *,
    now: datetime,
    strategy: str,
    limit: int,
    last_agent_id: int | None = None,
    excluded: Iterable[int] = (),
) -> Choice:
    """Section 7.2: the colleague before when a candidate, else by `strategy`; no candidate, the queue."""
    if strategy not in STRATEGIES:
        raise ValueError(f"the strategy must be one of {', '.join(STRATEGIES)}")
    found = candidates(members, now=now, limit=limit, excluded=excluded)
    if not found:
        return Choice(None)
    if last_agent_id is not None and any(colleague.id == last_agent_id for colleague in found):
        return Choice(last_agent_id, LAST_AGENT)
    if strategy == LEAST_BUSY:
        chosen = min(found, key=lambda colleague: (colleague.in_hand, *_turn(colleague)))
    else:
        chosen = min(found, key=_turn)
    return Choice(chosen.id, strategy)


def next_auto_assigned_at(now: datetime, latest: datetime | None) -> datetime:
    """The chosen colleague's `last_auto_assigned_at`: `now`, or just past the tenant's latest if that is not before it."""
    if latest is None:
        return now
    return max(now, latest + TICK)


# -- in the caller's transaction --------------------------------------------------------


@dataclass(frozen=True)
class Selection:
    """What `assign` did with a conversation: one of `OUTCOMES`, and whom it went to and why."""

    conversation_id: int
    outcome: str
    account_id: int | None = None
    reason: str | None = None


def _colleagues(rows: Sequence[sa.Row], in_hand: dict[int, int]) -> list[Colleague]:
    return [
        Colleague(
            id=row.id,
            created_at=row.created_at,
            last_auto_assigned_at=row.last_auto_assigned_at,
            presence=row.presence,
            disabled_at=row.disabled_at,
            expires_at=row.expires_at,
            in_hand=in_hand.get(row.id, 0),
        )
        for row in rows
    ]


def _in_hand(connection: Connection, tenant_id: int, ids: Sequence[int]) -> dict[int, int]:
    """How many of the tenant's conversations each of `ids` has in hand, every one of them locked shared."""
    if not ids:
        return {}
    counts: dict[int, int] = {}
    for (assignee_id,) in connection.execute(_SHARE_IN_HAND, {"tenant_id": tenant_id, "ids": list(ids)}):
        counts[assignee_id] = counts.get(assignee_id, 0) + 1
    return counts


def _shared_colleagues(
    connection: Connection, statement: sa.TextClause, params: dict, tenant_id: int, now: datetime
) -> list[Colleague]:
    """The colleagues `statement` reads, locked shared, each with the conversations in hand counted if available."""
    bare = _colleagues(connection.execute(statement, params).all(), {})
    # Only those who could have room need their conversations counted.
    counts = _in_hand(connection, tenant_id, [colleague.id for colleague in bare if available(colleague, now)])
    return [replace(colleague, in_hand=counts.get(colleague.id, 0)) for colleague in bare]


def _eligible(row: sa.Row | None) -> bool:
    """Still a round the customer asked for, no phone reply, its group set, with no one, waiting for a group or queued."""
    return (
        row is not None
        and row.state != AI
        and row.round_origin == CUSTOMER
        and not row.phone_touched
        and row.group_id is not None
        and row.assignee_id is None
        and (row.grouping_due_at is not None or row.queued_at is not None)
    )


def _record(connection: Connection, conversation: sa.Row, kind: str, now: datetime, **columns) -> None:
    connection.execute(
        EVENT.insert().values(
            tenant_id=conversation.tenant_id,
            customer_conversation_id=conversation.id,
            round_no=conversation.round_no,
            kind=kind,
            actor_kind=AUTO,
            created_at=now,
            **columns,
        )
    )


def _lock_settings(connection: Connection, tenant_id: int) -> sa.Row | None:
    return connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).first()


def assign(connection: Connection, *, conversation_id: int, now: datetime, just_queued: bool = False) -> Selection:
    """Choose a colleague for the conversation, or queue it, in the caller's transaction (7.2, 6.3's 选人).

    `just_queued`: the caller has just put a queued conversation there, and it
    is owed a `queued` record if no one is chosen. Ignored for a conversation
    still waiting for its group, which is always recorded as it is queued.

    A conversation that is not there, or no longer to be chosen for, is left
    as it is: `NOT_ELIGIBLE`. Raises `SettingsMissing` when its tenant has no
    settings row.
    """
    now = _moment(now)
    tenant_id = connection.execute(_CONVERSATION_TENANT, {"id": conversation_id}).scalar()
    if tenant_id is None:
        return Selection(conversation_id, NOT_ELIGIBLE)
    settings = _lock_settings(connection, tenant_id)
    if settings is None:
        raise SettingsMissing(f"the tenant {tenant_id} has no assignment settings")
    conversation = connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).first()
    if not _eligible(conversation):
        return Selection(conversation_id, NOT_ELIGIBLE)

    members = _shared_colleagues(
        connection, _SHARE_MEMBERS, {"group_id": conversation.group_id, "tenant_id": tenant_id}, tenant_id, now
    )
    events = [
        RoundEvent(row.kind, row.from_account_id, row.actor_account_id)
        for row in connection.execute(
            _SHARE_ROUND_EVENTS,
            {
                "id": conversation.id,
                "round_no": conversation.round_no,
                "reclaimed": RECLAIMED,
                "transferred": TRANSFERRED,
            },
        )
    ]
    choice = choose(
        members,
        now=now,
        strategy=settings.strategy,
        limit=settings.max_auto_assigned,
        last_agent_id=conversation.last_agent_id,
        excluded=excluded_this_round(events),
    )

    if choice.account_id is None:
        if conversation.grouping_due_at is not None:
            connection.execute(_QUEUE, {"id": conversation.id, "now": now})
        elif not just_queued:
            return Selection(conversation_id, STILL_QUEUED)
        _record(connection, conversation, QUEUED_EVENT, now, to_group_id=conversation.group_id)
        return Selection(conversation_id, QUEUED)

    accounts = connection.execute(_SHARE_ACCOUNTS, {"tenant_id": tenant_id}).all()
    latest = max((row.last_auto_assigned_at for row in accounts if row.last_auto_assigned_at), default=None)
    connection.execute(_LOCK_ACCOUNT, {"id": choice.account_id}).one()
    connection.execute(
        _ASSIGN,
        {
            "id": conversation.id,
            "account_id": choice.account_id,
            "now": now,
            "reply_due_at": now + timedelta(seconds=settings.reply_timeout_seconds),
        },
    )
    connection.execute(_MARK_AUTO_ASSIGNED, {"id": choice.account_id, "at": next_auto_assigned_at(now, latest)})
    _record(connection, conversation, ASSIGNED_EVENT, now, to_account_id=choice.account_id, reason=choice.reason)
    return Selection(conversation_id, ASSIGNED, choice.account_id, choice.reason)


# -- when room opens up -----------------------------------------------------------------


def _anyone_has_room(connection: Connection, tenant_id: int, limit: int, now: datetime) -> bool:
    """Whether any enabled, unexpired, online colleague of the tenant has fewer conversations than the limit."""
    colleagues = _shared_colleagues(connection, _SHARE_ACCOUNTS, {"tenant_id": tenant_id}, tenant_id, now)
    return any(has_room(colleague, now, limit) for colleague in colleagues)


def fill_openings(engine: Engine, *, tenant_id: int, now: datetime) -> list[Selection]:
    """Choose again for the tenant's queue, earliest round first (`since`, then `id`), as 7.2's last paragraph has it.

    Each conversation in a transaction of its own, which locks the settings
    row first. One with no candidate stays queued, untouched, and the next is
    tried; it stops before the next one once no enabled, unexpired, online
    colleague of the tenant has room. The queue is read once, at the start.
    Returns what was done with each conversation tried, in order.
    """
    now = _moment(now)
    with engine.connect() as connection:
        queued = list(connection.execute(_QUEUE_ORDER, {"tenant_id": tenant_id}).scalars())
    done: list[Selection] = []
    for conversation_id in queued:
        with engine.begin() as connection:
            settings = _lock_settings(connection, tenant_id)
            if settings is None or not _anyone_has_room(connection, tenant_id, settings.max_auto_assigned, now):
                break
            done.append(assign(connection, conversation_id=conversation_id, now=now))
    return done
