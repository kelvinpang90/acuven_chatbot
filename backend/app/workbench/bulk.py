"""Two of the assignment's batch operations: a channel switched off, a group deleted (CHAT-TASK-053).

DESIGN_WORKBENCH.md 0.4 section 6.3's 「渠道关掉分配」 and 「删除组」, R-9.7,
R-9.32 and the rest of W-07 (the account part is accounts.py's):

- `switch_off`: the channel's `assignment_enabled` cleared and, in the same
  transaction, each conversation on it with a round going on (`state` not
  `ai`) left with the colleagues as one on a channel that does not assign:
  the round's last replier, when there is one, kept as `last_agent_id` (with
  it cleared nothing else would remember them, R-9.17), the rest of the
  bottom half cleared, `state` as it is, `expires_at` now plus 24 hours --
  straight, not the later of the two, the row being locked -- but a held
  round's (`#hold`) as it is; one `unassigned` record each, reason
  `switch_off`, `actor_kind` `system`, from whoever had it and from its
  group, empty when none. A round over and not yet ended by the loop is not
  given more time but ended (`idle_expired`, CHAT-TASK-048), and one a day in
  the queue that the loop has not ended yet is ended as 7.3 has it
  (`queue_expired`); both `system`. One waiting for its first reply past due
  is still going on, and done as the rest. A channel off already: nothing at
  all, and the result says it did not change.
- `delete_group`: the group must be the tenant's and not deleted; refused
  with a fixed reason when it is the default group, when a category not
  deleted points to it, or when a conversation is in it and the tenant has no
  default group. No channel row is locked or changed. Every conversation
  whose group it is goes to the default group, keeping when it was queued
  and who has it (R-9.7: the queue joins the default group's), one
  `group_set` each, reason `group_deleted`, from the group to the default,
  the operator the supervisor given; a round over, or a day in the queue, is
  ended as above instead, its group not changed. Then the group is written
  deleted at the moment given; its members' rows stay. The result counts the
  conversations that joined the default group's queue and says whether that
  queue was empty before, for telling the supervisors later (W-10).

Both run on the caller's Connection, in the caller's transaction, and neither
commits nor rolls back: the operator command (W-15) and the supervisor's
settings API (W-14) write their config_change in the same transaction, and
whether the operator may do it, and the words of the hint, are theirs too. A
refusal writes nothing and leaves rolling back to the caller. Each row
written gets `updated_at`, and each record the caller's moment.

The order of the locks, CHAT-TASK-049's (operations.py):

1. The tenant's assignment_settings row, exclusive; a plain read first says
   whether it is there, as `operations.lock` does, so a tenant without one
   has no gap locked (and no channel that assigns by section 5.4).
2. The tenant's row, shared.
3. `switch_off` only: the channel's row, exclusive, and the switch cleared
   at once.
4. The conversations: the channel's (`switch_off`) or the group's
   (`delete_group`), in one locking read through the channel's or the
   group's index, so only those rows are locked; handled and written one by
   one, by id, smallest first. Never one UPDATE by channel or group: on a
   small table the optimiser scans the primary key for it, locking every
   row, which deadlocks with conversations/store.py's `change`.
   `delete_group` then reads the default group's queue, shared.
5. `delete_group` only: the group's row, exclusive; then the categories that
   point to it, shared.

Every read from step 1 on is a locking read, so it is the latest committed
row and not the transaction's earlier snapshot: an operation that began
first and got the settings row second sees the channel off and the
conversations cleared (`NOT_ASSIGNING`), or the group deleted.

The caller must call these first in its transaction, and lock or change any
other row only after; above all it must not lock the tenant's row before:
the operations lock the settings row and then the tenant's, and a caller
holding the tenant's row exclusive while this waits on the settings row
deadlocks with them. A deadlock, or any other database error, is raised as
it is; the caller runs the whole transaction again through CHAT-TASK-049's
`operations.transaction`.

Nothing is chosen here, before or after the commit: the conversations that
joined the default group's queue are chosen for by the background loop's
next pass, or the caller calls `operations.fill_openings` (or
`assignment.fill_openings`) itself once committed. Switching assignment on
(W-15), creating and renaming groups and categories (W-14), the notices, the
API and the commands are not here. The caller gives the moment; no clock is
read here. Moments are naive datetimes in the container's local time, cut to
the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.workbench import operations, rounds

# assignment_event.kind and reason, those written here (5.9).
UNASSIGNED = "unassigned"
SWITCH_OFF = "switch_off"
GROUP_DELETED = "group_deleted"
QUEUE_EXPIRED = "queue_expired"
IDLE_EXPIRED = rounds.IDLE_EXPIRED
# How long a conversation left on a channel switched off waits for a colleague (6.3).
SWITCH_OFF_GRACE = timedelta(hours=24)
# How long a conversation waits in a queue before its round ends (7.3, R-9.27).
QUEUE_LIMIT = timedelta(hours=24)

# Why nothing was done.
CHANNEL_NOT_FOUND = "channel_not_found"
GROUP_NOT_FOUND = "group_not_found"  # not there, another tenant's, or deleted already
DEFAULT_GROUP = "default_group"
GROUP_HAS_CATEGORIES = "group_has_categories"
NO_DEFAULT_GROUP = "no_default_group"  # conversations are in the group, and nowhere to move them
REASONS = (CHANNEL_NOT_FOUND, GROUP_NOT_FOUND, DEFAULT_GROUP, GROUP_HAS_CATEGORIES, NO_DEFAULT_GROUP)

_CHANNEL_TENANT = sa.text("SELECT tenant_id FROM channel WHERE id = :id")
_GROUP_TENANT = sa.text("SELECT tenant_id FROM agent_group WHERE id = :id")
_HAS_SETTINGS = sa.text("SELECT COUNT(*) FROM assignment_settings WHERE tenant_id = :tenant_id")
_LOCK_SETTINGS = sa.text(
    "SELECT tenant_id, default_group_id FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE"
)
_SHARE_TENANT = sa.text("SELECT id FROM tenant WHERE id = :id FOR SHARE")
_LOCK_CHANNEL = sa.text("SELECT id, tenant_id, assignment_enabled FROM channel WHERE id = :id FOR UPDATE")
_SWITCH_OFF = sa.text("UPDATE channel SET assignment_enabled = 0, updated_at = :now WHERE id = :id")
# By the (channel, customer) index, so only the channel's rows are locked.
_LOCK_ON_CHANNEL = sa.text(
    "SELECT * FROM customer_conversation FORCE INDEX (uq_customer_conversation_channel_id_customer_ref)"
    " WHERE channel_id = :channel_id AND state <> 'ai' ORDER BY id FOR UPDATE"
)
# By the group's index, so only the group's rows are locked; in its order, smallest id first.
_LOCK_IN_GROUP = sa.text(
    "SELECT * FROM customer_conversation FORCE INDEX (idx_customer_conversation_group_id)"
    " WHERE group_id = :group_id ORDER BY id FOR UPDATE"
)
_SHARE_QUEUED_IN_GROUP = sa.text(
    "SELECT id FROM customer_conversation FORCE INDEX (idx_customer_conversation_group_id)"
    " WHERE group_id = :group_id AND queued_at IS NOT NULL LIMIT 1 FOR SHARE"
)
_LOCK_GROUP = sa.text("SELECT id, tenant_id, deleted_at FROM agent_group WHERE id = :id FOR UPDATE")
_SHARE_CATEGORIES = sa.text(
    "SELECT id FROM conversation_category FORCE INDEX (idx_conversation_category_group_id)"
    " WHERE group_id = :group_id AND deleted_at IS NULL FOR SHARE"
)
_DELETE_GROUP = sa.text("UPDATE agent_group SET deleted_at = :now WHERE id = :id")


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


# -- the rules, without a database --------------------------------------------------------


def queue_expired(row: rounds.Conversation, now: datetime) -> bool:
    """A day in the queue and not yet ended by the loop (7.3 排队到期)."""
    return row.queued_at is not None and row.queued_at + QUEUE_LIMIT <= now


def _ended(row: rounds.Conversation, now: datetime) -> rounds.Outcome | None:
    """The round ended, when it is over or a day in the queue; None when it goes on."""
    if queue_expired(row, now):
        return rounds.end_round(row, now, actor_kind=rounds.SYSTEM, reason=QUEUE_EXPIRED)
    if rounds.lapsed(row, now):
        return rounds.end_round(row, now, actor_kind=rounds.SYSTEM, reason=IDLE_EXPIRED)
    return None


def switched_off(row: rounds.Conversation, now: datetime) -> rounds.Outcome:
    """A conversation with a round going on, its channel switched off (6.3 渠道关掉分配).

    Ended when over or a day in the queue; otherwise the bottom half cleared
    but the colleague before -- the round's last replier when there is one --
    `state` as it is, `expires_at` now plus `SWITCH_OFF_GRACE` unless held,
    and one `unassigned` record. A row with the AI is refused as `NO_ROUND`.
    """
    now = _moment(now)
    if row.state == rounds.AI:
        return rounds.Outcome(row, refused=rounds.NO_ROUND)
    ended = _ended(row, now)
    if ended is not None:
        return ended
    last_agent = row.last_agent_id if row.round_last_replier_id is None else row.round_last_replier_id
    cleared = rounds.Conversation(
        state=row.state,
        via=row.via,
        since=row.since,
        last_human_at=row.last_human_at,
        expires_at=row.expires_at if row.hold else now + SWITCH_OFF_GRACE,
        hold=row.hold,
        round_no=row.round_no,
        last_agent_id=last_agent,
    )
    event = rounds.Event(
        UNASSIGNED,
        row.round_no,
        rounds.SYSTEM,
        from_account_id=row.assignee_id,
        from_group_id=row.group_id,
        reason=SWITCH_OFF,
    )
    return rounds.Outcome(cleared, (event,))


def regrouped(
    row: rounds.Conversation, now: datetime, *, group_id: int, default_group_id: int, actor_id: int
) -> rounds.Outcome:
    """A conversation in `group_id`, the group deleted by supervisor `actor_id` (6.3 删除组, R-9.7).

    Ended when over or a day in the queue, its group as it was; otherwise in
    the default group, its queueing moment and whoever has it unchanged, and
    one `group_set` record.
    """
    now = _moment(now)
    ended = _ended(row, now)
    if ended is not None:
        return ended
    moved = replace(row, group_id=default_group_id)
    event = rounds.Event(
        rounds.GROUP_SET,
        row.round_no,
        rounds.SUPERVISOR,
        actor_id,
        from_group_id=group_id,
        to_group_id=default_group_id,
        reason=GROUP_DELETED,
    )
    return rounds.Outcome(moved, (event,))


# -- the results ------------------------------------------------------------------------------


@dataclass(frozen=True)
class SwitchedOff:
    """What `switch_off` came to.

    `refused`: None, or `CHANNEL_NOT_FOUND` and nothing was changed.
    `changed`: false when the channel was off already. `unassigned`: the
    conversations left with the colleagues; `ended`: those whose round was
    ended; each smallest id first. `freed_account_ids`: the colleagues who
    had one of them, whose room opened up.
    """

    channel_id: int
    refused: str | None = None
    changed: bool = False
    unassigned: tuple[int, ...] = ()
    ended: tuple[int, ...] = ()
    freed_account_ids: tuple[int, ...] = ()

    @property
    def done(self) -> bool:
        return self.refused is None


@dataclass(frozen=True)
class GroupDeleted:
    """What `delete_group` came to.

    `refused`: None, or one of `REASONS` and nothing was changed.
    `default_group_id`: where its conversations went. `moved`: the
    conversations moved there; `ended`: those whose round was ended instead;
    each smallest id first. `queued_moved`: how many of the moved were in the
    queue, and so joined the default group's; `default_queue_was_empty`:
    whether the default group's queue had none before (W-10's to tell the
    supervisors). `freed_account_ids`: the colleagues who had one of those
    ended.
    """

    group_id: int
    refused: str | None = None
    default_group_id: int | None = None
    moved: tuple[int, ...] = ()
    ended: tuple[int, ...] = ()
    queued_moved: int = 0
    default_queue_was_empty: bool = True
    freed_account_ids: tuple[int, ...] = ()

    @property
    def done(self) -> bool:
        return self.refused is None


def _freed(rows: list[dict[str, Any]], ended: set[int]) -> tuple[int, ...]:
    """Whoever had one of the conversations and no longer does."""
    return tuple(sorted({row["assignee_id"] for row in rows if row["id"] in ended and row["assignee_id"] is not None}))


# -- in the caller's transaction ------------------------------------------------------------


def _lock_settings(connection: Connection, tenant_id: int) -> sa.Row | None:
    """Steps 1 and 2 of the order: the settings row when there is one, then the tenant's, shared."""
    settings = None
    if connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one():
        settings = connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).first()
    connection.execute(_SHARE_TENANT, {"id": tenant_id}).first()
    return settings


def switch_off(connection: Connection, *, tenant_id: int, channel_id: int, now: datetime) -> SwitchedOff:
    """Switch the channel's assignment off, and leave each conversation on it with the colleagues (6.3, R-9.32).

    In the caller's transaction, uncommitted; call it before locking or
    changing any other row, and never after locking the tenant's row (see
    the module). A channel that is not the tenant's, or not there, is
    `CHANNEL_NOT_FOUND`; one off already is done and not `changed`.
    """
    tenant_id = _id(tenant_id, "tenant")
    channel_id = _id(channel_id, "channel")
    now = _moment(now)
    # A plain read: a channel's tenant never changes.
    if connection.execute(_CHANNEL_TENANT, {"id": channel_id}).scalar() != tenant_id:
        return SwitchedOff(channel_id, refused=CHANNEL_NOT_FOUND)
    _lock_settings(connection, tenant_id)
    channel = connection.execute(_LOCK_CHANNEL, {"id": channel_id}).mappings().first()
    if channel is None or channel["tenant_id"] != tenant_id:  # pragma: no cover - a row's tenant never changes
        return SwitchedOff(channel_id, refused=CHANNEL_NOT_FOUND)
    if not channel["assignment_enabled"]:
        return SwitchedOff(channel_id)
    connection.execute(_SWITCH_OFF, {"id": channel_id, "now": now})

    rows = [dict(row) for row in connection.execute(_LOCK_ON_CHANNEL, {"channel_id": channel_id}).mappings()]
    unassigned, ended = [], set()
    for row in rows:
        outcome = switched_off(operations.rules_row(row), now)
        if outcome.refused is not None:  # pragma: no cover - only rows with a round are locked
            continue
        operations.write(connection, tenant_id=tenant_id, conversation_id=row["id"], outcome=outcome, now=now)
        if outcome.row.state == rounds.AI:
            ended.add(row["id"])
        else:
            unassigned.append(row["id"])
    return SwitchedOff(
        channel_id,
        changed=True,
        unassigned=tuple(unassigned),
        ended=tuple(sorted(ended)),
        freed_account_ids=tuple(sorted({row["assignee_id"] for row in rows if row["assignee_id"] is not None})),
    )


def delete_group(
    connection: Connection, *, tenant_id: int, group_id: int, actor_id: int, now: datetime
) -> GroupDeleted:
    """Delete the group, its conversations moved to the default group's (6.3, R-9.7); the members' rows stay.

    In the caller's transaction, uncommitted; call it before locking or
    changing any other row, and never after locking the tenant's row (see
    the module). `actor_id` is the supervisor the records name; whether they
    may is the caller's to check. Refused, as one of `REASONS`, with nothing
    written.
    """
    tenant_id = _id(tenant_id, "tenant")
    group_id = _id(group_id, "group")
    actor_id = _id(actor_id, "actor")
    now = _moment(now)
    # A plain read: a group's tenant never changes.
    if connection.execute(_GROUP_TENANT, {"id": group_id}).scalar() != tenant_id:
        return GroupDeleted(group_id, refused=GROUP_NOT_FOUND)
    settings = _lock_settings(connection, tenant_id)
    default_group = None if settings is None else settings.default_group_id

    rows = [dict(row) for row in connection.execute(_LOCK_IN_GROUP, {"group_id": group_id}).mappings()]
    default_queue_was_empty = True
    if rows and default_group is not None and default_group != group_id:
        queued = connection.execute(_SHARE_QUEUED_IN_GROUP, {"group_id": default_group}).first()
        default_queue_was_empty = queued is None
    group = connection.execute(_LOCK_GROUP, {"id": group_id}).mappings().first()
    categories = connection.execute(_SHARE_CATEGORIES, {"group_id": group_id}).all()

    def refuse(reason: str) -> GroupDeleted:
        return GroupDeleted(group_id, refused=reason, default_group_id=default_group)

    if group is None or group["tenant_id"] != tenant_id or group["deleted_at"] is not None:
        return refuse(GROUP_NOT_FOUND)
    if group_id == default_group:
        return refuse(DEFAULT_GROUP)
    if categories:
        return refuse(GROUP_HAS_CATEGORIES)
    if rows and default_group is None:
        return refuse(NO_DEFAULT_GROUP)

    moved, ended, queued_moved = [], set(), 0
    for row in rows:
        outcome = regrouped(
            operations.rules_row(row), now, group_id=group_id, default_group_id=default_group, actor_id=actor_id
        )
        operations.write(connection, tenant_id=tenant_id, conversation_id=row["id"], outcome=outcome, now=now)
        if outcome.row.state == rounds.AI:
            ended.add(row["id"])
            continue
        moved.append(row["id"])
        if outcome.row.queued_at is not None:
            queued_moved += 1
    connection.execute(_DELETE_GROUP, {"id": group_id, "now": now})
    return GroupDeleted(
        group_id,
        default_group_id=default_group,
        moved=tuple(moved),
        ended=tuple(sorted(ended)),
        queued_moved=queued_moved,
        default_queue_was_empty=default_queue_was_empty,
        freed_account_ids=_freed(rows, ended),
    )
