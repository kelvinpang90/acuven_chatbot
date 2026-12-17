"""The operations an inbound message brings about, written to the database (CHAT-TASK-051).

DESIGN_WORKBENCH.md 0.4 sections 6.3, 7.1's first step, 7.4 and the inbound
part of W-06, for W-11 to call on a channel that assigns in place of the
existing handover service's writes there (services/handover.py, unchanged):

- `request`: the customer asks for a person, in their own words or through
  the tool (`via` the caller's). A round starts when none is going on. With
  no category of the tenant's left undeleted the round goes to the default
  group (`group_set`, `default_group`) and is chosen for in the same
  transaction, the row handed to `assignment.assign` as still waiting for
  its group, as that function wants it; with categories it waits for its
  group until now plus the menu wait the settings have then, and nothing is
  chosen -- the categories are CHAT-TASK-054's and 055's, after the commit.
- `customer_asks`: the customer asks for a person in a round a colleague
  started; a `staff` round no phone replied to becomes the customer's
  (`origin_changed`). Anything else is left as it is.
- `from_phone`: an echo of a reply from the phone app (`via` `phone_app`), or
  a management number's `#hold` (`hold=True`, `via` `admin`, as CHAT-TASK-019
  has it live; 6.3's row writes both as `phone_app`, a slip docs/TODO.md
  records). Both halves in one transaction; with no round going on one starts
  as `staff`; a round with no `round_origin` (D-23) has its top half alone
  changed.
- `end_round`: the round ends, whatever ended it the caller's to say -- the
  reason and `actor_kind` (`#bot` in the conversation or from a management
  number, a visitor's `menu` in the demo). A round with no `round_origin` is
  ended all the same, and one over already is cleaned up the same way.

Each is CHAT-TASK-048's rule (app.workbench.rounds) in a transaction of its
own that it commits, run again on a deadlock, with CHAT-TASK-049's locks in
their order (`operations.lock`): the settings row, the tenant's, the
channel's, then the conversation's. The conversation is found by its channel
and customer: a plain read first, before any lock, says whether it has a
row. `request` and `from_phone` make one when it has none, as
conversations/store.py does (INSERT ... ON DUPLICATE KEY UPDATE of an
assignment that changes nothing) and only once the settings row is locked;
two messages that both found none are then one after the other, and the
second finds the first's row. `customer_asks` and `end_round` insert nothing:
no row is no change.

Whether the channel assigns is checked under the settings row's lock: a
tenant without settings, a channel switched off, or one that is not the
tenant's is `NOT_ASSIGNING`, nothing is inserted or changed, and the caller
goes to the existing handover service. The categories and the default group
are read under the same lock, and only by `request` when it does start a
round. A tenant whose default group is empty is broken configuration, with
categories or without (CHAT-TASK-066): with them the round would wait for a
group it can never be given on time, and nothing would end it. So starting a
round always wants the default group; without one `DefaultGroupMissing` is
raised and the transaction is rolled back whole -- no row, no record, no half
a round. A round going on is answered as such all the same.

Every result carries the conversation's row before (as locked, or as just
made) and after (as committed), for the caller to push the change and tell
the customer; neither is in its repr, since they hold the customer's number.
When the colleague who had the conversation no longer does -- a round over
and not yet ended, ended before a new one starts, or a round ended --
`operations.fill_openings` is called after the commit; its failure is a line
of log and the operation still stands.

What the customer is told, and sending it, are the caller's. A database
error is raised as `InboundUnavailable`, whose message names what was being
done, the error's type and MySQL's number only: MySQL's words, and
SQLAlchemy's, can quote the customer's number. The caller gives the moment;
no clock is read here. Moments are naive datetimes in the container's local
time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.workbench import assignment, operations, rounds

# customer_conversation.customer_ref is a VARCHAR(64).
CUSTOMER_REF_CHARS = 64
# assignment_event.reason is a VARCHAR(32).
REASON_CHARS = 32

# What came of it.
NOT_ASSIGNING = operations.NOT_ASSIGNING  # the channel does not assign: the existing handover service's
ASSIGNED = "assigned"  # `request`: a round began and went to a colleague
QUEUED = "queued"  # `request`: a round began and is in its group's queue
GROUPING = "grouping"  # `request`: a round began and waits for its group (CHAT-TASK-055)
ROUND_IN_PROGRESS = rounds.ROUND_IN_PROGRESS  # `request`: one is going on already, nothing changed
CHANGED = "changed"
UNCHANGED = "unchanged"
OUTCOMES = (NOT_ASSIGNING, ASSIGNED, QUEUED, GROUPING, ROUND_IN_PROGRESS, CHANGED, UNCHANGED)

# Who may end a round from an inbound message: no colleague's account acts in one.
END_ACTOR_KINDS = tuple(kind for kind in rounds.ACTOR_KINDS if kind not in rounds.ROLES)

_FIND = sa.text("SELECT id FROM customer_conversation WHERE channel_id = :channel_id AND customer_ref = :customer_ref")
_ENSURE = sa.text(
    "INSERT INTO customer_conversation (tenant_id, channel_id, customer_ref, state, hold, round_no, updated_at)"
    " VALUES (:tenant_id, :channel_id, :customer_ref, 'ai', 0, 0, :now)"
    " ON DUPLICATE KEY UPDATE id = id"
)
_LOCK_BY_KEY = sa.text(
    "SELECT * FROM customer_conversation WHERE channel_id = :channel_id AND customer_ref = :customer_ref FOR UPDATE"
)
_LOCK_BY_ID = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
# A locking read: the transaction's snapshot is from before the settings row was locked.
_HAS_CATEGORY = sa.text(
    "SELECT id FROM conversation_category WHERE tenant_id = :tenant_id AND deleted_at IS NULL LIMIT 1 FOR SHARE"
)


class InboundUnavailable(RuntimeError):
    """The database could not do it; nothing was changed.

    The message names what was being done, the error's type and MySQL's
    number, and never the customer or MySQL's own words.
    """


class DefaultGroupMissing(RuntimeError):
    """The tenant has no default group for the round to go to, or to fall back on: nothing was written."""

    def __init__(self, tenant_id: int) -> None:
        super().__init__(f"the tenant {tenant_id} has no default group; no round was started")
        self.tenant_id = tenant_id


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _customer_ref(customer_ref: object) -> str:
    """The customer's reference, unchanged. The message never quotes it."""
    if not isinstance(customer_ref, str) or not 1 <= len(customer_ref) <= CUSTOMER_REF_CHARS:
        raise ValueError(f"the customer's reference must be text of 1 to {CUSTOMER_REF_CHARS} characters")
    return customer_ref


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


# -- the result ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    """What an inbound operation came to.

    `outcome`: one of `OUTCOMES`. `refused`: the rule's reason when nothing
    was changed on a channel that assigns (`rounds.REASONS`), else None.
    `conversation_id` and `round_no`: the row's, None when it has none.
    `before` and `after`: the row as locked (or as just made) and as
    committed, the same when nothing changed, None when there is no row; left
    out of the repr. `assignee_id`: who has it now; `queued_group_id`: the
    group whose queue it is in now. `selection`: what choosing did, when the
    round went straight to the default group. `freed_account_id`: the
    colleague who no longer has it; `openings`: what filling the queue then
    did, None when it was not tried or failed.
    """

    outcome: str
    refused: str | None = None
    conversation_id: int | None = None
    round_no: int | None = None
    before: dict[str, Any] | None = field(default=None, repr=False)
    after: dict[str, Any] | None = field(default=None, repr=False)
    assignee_id: int | None = None
    queued_group_id: int | None = None
    selection: assignment.Selection | None = None
    freed_account_id: int | None = None
    openings: tuple[assignment.Selection, ...] | None = None

    @property
    def applies(self) -> bool:
        """Whether the channel assigns; False: the existing handover service's to do."""
        return self.outcome != NOT_ASSIGNING

    @property
    def changed(self) -> bool:
        return self.outcome in (ASSIGNED, QUEUED, GROUPING, CHANGED)


def _result(outcome: str, before: dict[str, Any], after: dict[str, Any], **more) -> Result:
    queued_group = after["group_id"] if after["queued_at"] is not None else None
    return Result(
        outcome,
        conversation_id=after["id"],
        round_no=after["round_no"],
        before=before,
        after=after,
        assignee_id=after["assignee_id"],
        queued_group_id=queued_group,
        freed_account_id=operations.freed(before, after),
        **more,
    )


def _unchanged(outcome: str, before: dict[str, Any], refused: str | None) -> Result:
    return replace(_result(outcome, before, before), refused=refused)


def started_outcome(after: Mapping[str, Any]) -> str:
    """What a round the customer began came to, by the row as committed."""
    if after["assignee_id"] is not None:
        return ASSIGNED
    if after["queued_at"] is not None:
        return QUEUED
    return GROUPING


# -- the transaction -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Held:
    """What an operation stands on, all locked: the tenant's settings and the conversation's row."""

    connection: Connection
    tenant_id: int
    settings: Mapping[str, Any]
    before: dict[str, Any]


_Apply = Callable[[_Held, datetime], Result]


def _conversation(connection: Connection, conversation_id: int) -> dict[str, Any]:
    return dict(connection.execute(_LOCK_BY_ID, {"id": conversation_id}).mappings().one())


def _written(held: _Held, outcome: rounds.Outcome, now: datetime) -> dict[str, Any]:
    """The rule's row and records written; the row as it is now."""
    conversation_id = held.before["id"]
    operations.write(held.connection, tenant_id=held.tenant_id, conversation_id=conversation_id, outcome=outcome, now=now)
    return _conversation(held.connection, conversation_id)


def _operate(
    engine: Engine,
    what: str,
    apply: _Apply,
    *,
    tenant_id: int,
    channel_id: int,
    customer_ref: str,
    now: datetime,
    create: bool,
) -> Result:
    key = {"channel_id": channel_id, "customer_ref": customer_ref}

    def work(connection: Connection) -> Result:
        known = connection.execute(_FIND, key).scalar()
        locked = operations.lock(connection, tenant_id=tenant_id, channel_id=channel_id)
        if locked is None or locked.channel is None or not locked.channel["assignment_enabled"]:
            return Result(NOT_ASSIGNING)
        before = None
        if known is not None:
            found = connection.execute(_LOCK_BY_KEY, key).mappings().first()
            before = None if found is None else dict(found)
        if before is None:
            if not create:
                return Result(UNCHANGED)
            connection.execute(_ENSURE, {**key, "tenant_id": tenant_id, "now": now})
            before = dict(connection.execute(_LOCK_BY_KEY, key).mappings().one())
        return apply(_Held(connection, tenant_id, locked.settings, before), now)

    try:
        result = operations.transaction(engine, work)
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise InboundUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})") from None
    if result.freed_account_id is not None:
        openings = operations.fill_openings(engine, tenant_id=tenant_id, conversation_id=result.conversation_id, now=now)
        result = replace(result, openings=openings)
    return result


# -- the operations --------------------------------------------------------------------------


def _has_category(connection: Connection, tenant_id: int) -> bool:
    return connection.execute(_HAS_CATEGORY, {"tenant_id": tenant_id}).first() is not None


def request(
    engine: Engine, *, tenant_id: int, channel_id: int, customer_ref: str, now: datetime, via: str = rounds.VIA_CUSTOMER
) -> Result:
    """The customer, or the tool for them, asks for a person (6.3 开始一轮).

    `ASSIGNED` or `QUEUED`: no category, the round went to the default group
    and was chosen for. `GROUPING`: the round waits for its group, its
    `round_no` given for the categories to be judged against.
    `ROUND_IN_PROGRESS`: one is going on -- waiting for its group, queued
    (past `expires_at` too), assigned, or held -- and nothing was changed.
    A round to start and no default group, categories or not:
    `DefaultGroupMissing`, nothing written.
    """
    now = _moment(now)
    customer_ref = _customer_ref(customer_ref)
    if via not in (rounds.VIA_CUSTOMER, rounds.VIA_TOOL):
        raise ValueError(f"a round the customer asks for is via {rounds.VIA_CUSTOMER} or {rounds.VIA_TOOL}, not {via!r}")

    def apply(held: _Held, at: datetime) -> Result:
        row = operations.rules_row(held.before)
        settings = operations.rules_settings(held.settings)
        outcome = rounds.start_round(row, at, settings, via=via)
        if outcome.refused is not None:
            return _unchanged(ROUND_IN_PROGRESS, held.before, outcome.refused)
        default_group = held.settings["default_group_id"]
        if default_group is None:
            raise DefaultGroupMissing(held.tenant_id)
        if not _has_category(held.connection, held.tenant_id):
            outcome = rounds.start_round(row, at, settings, via=via, default_group_id=default_group)
        conversation_id = held.before["id"]
        operations.write(held.connection, tenant_id=held.tenant_id, conversation_id=conversation_id, outcome=outcome, now=at)
        selection = None
        if outcome.choose:
            selection = assignment.assign(held.connection, conversation_id=conversation_id, now=at)
        after = _conversation(held.connection, conversation_id)
        return _result(started_outcome(after), held.before, after, selection=selection)

    return _operate(
        engine,
        "start a round",
        apply,
        tenant_id=tenant_id,
        channel_id=channel_id,
        customer_ref=customer_ref,
        now=now,
        create=True,
    )


def customer_asks(engine: Engine, *, tenant_id: int, channel_id: int, customer_ref: str, now: datetime) -> Result:
    """The customer asks for a person in a round a colleague started (6.3 顾客在接手中明说要人工, R-9.15).

    `CHANGED`: a `staff` round no phone replied to is the customer's now.
    `UNCHANGED` otherwise, the rule's reason in `refused`; with no row, none.
    """
    now = _moment(now)
    customer_ref = _customer_ref(customer_ref)

    def apply(held: _Held, at: datetime) -> Result:
        outcome = rounds.customer_asks(operations.rules_row(held.before), at)
        if outcome.refused is not None:
            return _unchanged(UNCHANGED, held.before, outcome.refused)
        return _result(CHANGED, held.before, _written(held, outcome, at))

    return _operate(
        engine,
        "change the round's origin",
        apply,
        tenant_id=tenant_id,
        channel_id=channel_id,
        customer_ref=customer_ref,
        now=now,
        create=False,
    )


def from_phone(
    engine: Engine, *, tenant_id: int, channel_id: int, customer_ref: str, now: datetime, hold: bool = False
) -> Result:
    """An echo of a reply from the phone app, or with `hold` a management number's `#hold` (6.3 手机回音、`#hold`).

    Always `CHANGED`: the colleagues have it from now, and nothing is chosen
    for it again this round; `#hold` keeps it at least 30 days.
    """
    now = _moment(now)
    customer_ref = _customer_ref(customer_ref)
    if not isinstance(hold, bool):
        raise TypeError("hold must be True or False")

    def apply(held: _Held, at: datetime) -> Result:
        row = operations.rules_row(held.before)
        settings = operations.rules_settings(held.settings)
        if hold:
            outcome = rounds.hold_command(row, at, settings, via=rounds.VIA_ADMIN)
        else:
            outcome = rounds.phone_reply(row, at, settings, via=rounds.VIA_PHONE)
        return _result(CHANGED, held.before, _written(held, outcome, at))

    return _operate(
        engine,
        "hold the conversation" if hold else "record the phone's reply",
        apply,
        tenant_id=tenant_id,
        channel_id=channel_id,
        customer_ref=customer_ref,
        now=now,
        create=True,
    )


def end_round(
    engine: Engine,
    *,
    tenant_id: int,
    channel_id: int,
    customer_ref: str,
    now: datetime,
    actor_kind: str,
    reason: str | None,
) -> Result:
    """End the round, over or not, with no `round_origin` too (6.3 结束一轮): `#bot`, a visitor's `menu`.

    `actor_kind` is one of `END_ACTOR_KINDS`, `reason` assignment_event's.
    `CHANGED`, or `UNCHANGED` with the AI already or no row.
    """
    now = _moment(now)
    customer_ref = _customer_ref(customer_ref)
    if actor_kind not in END_ACTOR_KINDS:
        raise ValueError(f"the actor kind must be one of {', '.join(END_ACTOR_KINDS)}, not {actor_kind!r}")
    if reason is not None and (not isinstance(reason, str) or not 1 <= len(reason) <= REASON_CHARS):
        raise ValueError(f"the reason must be None or text of 1 to {REASON_CHARS} characters")

    def apply(held: _Held, at: datetime) -> Result:
        outcome = rounds.end_round(operations.rules_row(held.before), at, actor_kind=actor_kind, reason=reason)
        if outcome.refused is not None:
            return _unchanged(UNCHANGED, held.before, outcome.refused)
        return _result(CHANGED, held.before, _written(held, outcome, at))

    return _operate(
        engine,
        "end the round",
        apply,
        tenant_id=tenant_id,
        channel_id=channel_id,
        customer_ref=customer_ref,
        now=now,
        create=False,
    )
