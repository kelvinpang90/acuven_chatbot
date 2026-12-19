"""The Demo's reset of the workbench's assignment, between two demos (CHAT-TASK-089).

DESIGN_WORKBENCH.md 0.5 D-20, section 12 (Demo 实例) and the second half of
W-16: on the industry demo tenant, every round going on on a channel that
assigns is ended, the assignment records and the notices are cleared, and
every colleague is away; the accounts, groups, members, categories, settings
and templates stay, so the next demo opens on an empty queue without anything
made again. tasks/cleanup.py, run by hand, calls `reset` as its last step;
whether this is the Demo instance, and which tenant, are the caller's: it
checks CHATBOT_ENV and the instance record, and gives the slug from
bots/registry.py's `demo_tenant`. Only the tenant of that slug is touched;
another tenant, a demo one included, is not.

One transaction, through CHAT-TASK-049's `operations.transaction` (the whole
of it again on a deadlock), committed. The tenant's id and whether it has a
settings row are read before it begins, so that the transaction's first
statement is a lock: its snapshot, which the plain reads below see, is then
from after the settings row was got, with every round begun and channel
switched on while this waited for it. The locks, in CHAT-TASK-049's order:

1. The tenant's assignment_settings row, exclusive; the read before says
   whether it is there, as `operations.lock`'s does, so a tenant without one
   has no gap locked.
2. The tenant's row, shared.
3. The tenant's channels that assign, all of them shared, smallest id first,
   before any conversation: picked by a plain read and the switch judged
   again on the row as locked.
4. On those channels, the conversations whose `state` is not `ai`,
   exclusive, smallest id first across the channels. Their ids come from a
   plain read through the channel's index, as bulk.py's `_LOCK_ON_CHANNEL`
   goes; each is then locked by its primary key, one row and nothing else,
   and judged again as locked. A locking read by channel would lock in the
   index's order, not the ids', and on a small table the optimiser would scan
   the primary key, locking every row (bulk.py's reason). No conversation
   leaves `ai` meanwhile: that takes the settings row, held since 1.
5. The tenant's accounts, exclusive, smallest id first, picked by a plain
   read: an account made since is away already.

Then each of those conversations has its round ended with `rounds.end_round`,
`actor_kind` `system`, reason `demo_reset` -- one waiting for its group,
queued, with a colleague, left with no one, begun before the channel assigned
(D-23), held (`#hold`), or over and not yet ended by the loop alike -- and
written with `operations.write`, its `round_ended` record too, deleted with
the rest below. `last_agent_id` is kept as ending a round keeps it: the round's
last replier, else the colleague before. Then every `assignment_event` and
`workbench_notice` row of the tenant is deleted, each by a locking read
through the tenant's index and a DELETE by those ids (retention.py's reason:
a DELETE by tenant would lock every row), and every account of the tenant
online is written away. A tenant without a settings row has no channel that
assigns (section 5.4): its notices are deleted and its accounts written away,
and nothing else.

Kept, to the row: the accounts but their `presence`, the groups and members,
the categories, the settings, the templates, the conversations' rows
themselves, `chat_messages`, `agent_outbound` and `config_change`; on a
channel that does not assign, the conversations too (D-20 names only those
that do). The customers are told nothing, the supervisors are not noticed and
nothing is chosen from the queues. A second run finds nothing to do and
counts zeros. An error is raised as it is, with nothing written. The caller
gives the moment; no clock is read here. Moments are naive datetimes in the
container's local time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import partial

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.workbench import operations, rounds

# assignment_event.reason of the rounds ended here (5.9).
DEMO_RESET = "demo_reset"
ONLINE = "online"
AWAY = "away"

_TENANT = sa.text("SELECT id FROM tenant WHERE slug = :slug")
_HAS_SETTINGS = sa.text("SELECT COUNT(*) FROM assignment_settings WHERE tenant_id = :tenant_id")
_LOCK_SETTINGS = sa.text("SELECT tenant_id FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE")
_SHARE_TENANT = sa.text("SELECT id FROM tenant WHERE id = :id FOR SHARE")
# Plain reads: which rows to lock. A channel's or an account's tenant never changes.
_ASSIGNING_CHANNELS = sa.text(
    "SELECT id FROM channel WHERE tenant_id = :tenant_id AND assignment_enabled = 1 ORDER BY id"
)
_ACCOUNTS = sa.text("SELECT id FROM workbench_account WHERE tenant_id = :tenant_id ORDER BY id")
_SHARE_CHANNEL = sa.text("SELECT id, tenant_id, assignment_enabled FROM channel WHERE id = :id FOR SHARE")
# A plain read by the (channel, customer) index, as bulk.py's `_LOCK_ON_CHANNEL`
# goes, of the ids to lock; then each locked by its primary key, smallest first
# across the channels, so only those rows are locked and in the agreed order.
_ON_CHANNELS = sa.text(
    "SELECT id FROM customer_conversation FORCE INDEX (uq_customer_conversation_channel_id_customer_ref)"
    " WHERE channel_id IN :channel_ids AND state <> 'ai' ORDER BY id"
).bindparams(sa.bindparam("channel_ids", expanding=True))
_LOCK_CONVERSATION = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
_LOCK_ACCOUNT = sa.text("SELECT id, tenant_id, presence FROM workbench_account WHERE id = :id FOR UPDATE")
# The tenant's records, each by the tenant's index, so only its own rows are locked.
_RECORDS = {
    table: (
        sa.text(f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE tenant_id = :tenant_id ORDER BY id FOR UPDATE"),
        sa.text(f"DELETE FROM {table} WHERE id IN :ids").bindparams(sa.bindparam("ids", expanding=True)),
    )
    for table, index in (
        ("assignment_event", "idx_assignment_event_tenant_id_created_at"),
        ("workbench_notice", "idx_workbench_notice_tenant_id"),
    )
}
_AWAY = sa.text("UPDATE workbench_account SET presence = :away WHERE id IN :ids").bindparams(
    sa.bindparam("ids", expanding=True)
)


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


@dataclass(frozen=True)
class Reset:
    """What `reset` came to.

    `found`: false when no tenant has the slug, and then nothing was done.
    `rounds_ended`: the conversations whose round was ended. `events_deleted`,
    `notices_deleted`: the rows deleted, the records just written included.
    `went_away`: the colleagues who were online.
    """

    found: bool = True
    rounds_ended: int = 0
    events_deleted: int = 0
    notices_deleted: int = 0
    went_away: int = 0


def _delete(connection: Connection, table: str, tenant_id: int) -> int:
    select, delete = _RECORDS[table]
    ids = list(connection.execute(select, {"tenant_id": tenant_id}).scalars())
    if not ids:
        return 0
    return connection.execute(delete, {"ids": ids}).rowcount


def _reset(connection: Connection, *, tenant_id: int, has_settings: bool, now: datetime) -> Reset:
    # No plain read before these locks: it would fix the snapshot from before the wait.
    if has_settings:
        has_settings = connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).first() is not None
    connection.execute(_SHARE_TENANT, {"id": tenant_id}).first()

    channels = []
    if has_settings:
        for channel_id in connection.execute(_ASSIGNING_CHANNELS, {"tenant_id": tenant_id}).scalars().all():
            channel = connection.execute(_SHARE_CHANNEL, {"id": channel_id}).mappings().first()
            if channel is not None and channel["tenant_id"] == tenant_id and channel["assignment_enabled"]:
                channels.append(channel_id)
    rows = []
    if channels:
        for conversation_id in connection.execute(_ON_CHANNELS, {"channel_ids": channels}).scalars().all():
            row = connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().first()
            if row is not None and row["channel_id"] in channels and row["state"] != rounds.AI:
                rows.append(dict(row))
    online = []
    for account_id in connection.execute(_ACCOUNTS, {"tenant_id": tenant_id}).scalars().all():
        account = connection.execute(_LOCK_ACCOUNT, {"id": account_id}).mappings().first()
        if account is not None and account["tenant_id"] == tenant_id and account["presence"] == ONLINE:
            online.append(account_id)

    ended = 0
    for row in rows:
        outcome = rounds.end_round(operations.rules_row(row), now, actor_kind=rounds.SYSTEM, reason=DEMO_RESET)
        if outcome.refused is not None:  # pragma: no cover - only rows with a round are locked
            continue
        operations.write(connection, tenant_id=tenant_id, conversation_id=row["id"], outcome=outcome, now=now)
        ended += 1
    events = _delete(connection, "assignment_event", tenant_id) if has_settings else 0
    notices = _delete(connection, "workbench_notice", tenant_id)
    if online:
        connection.execute(_AWAY, {"ids": online, "away": AWAY})
    return Reset(rounds_ended=ended, events_deleted=events, notices_deleted=notices, went_away=len(online))


def reset(engine: Engine, *, slug: str, now: datetime) -> Reset:
    """Reset the assignment of the tenant `slug` (D-20), in one transaction, committed.

    No tenant has the slug: `found` false, nothing done. Any error is raised
    as it is, with nothing written.
    """
    if not isinstance(slug, str) or not slug:
        raise ValueError("the demo tenant's slug must be a non-empty string")
    now = _moment(now)
    with engine.connect() as connection:
        tenant_id = connection.execute(_TENANT, {"slug": slug}).scalar()
        if tenant_id is None:
            return Reset(found=False)
        has_settings = bool(connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one())
    return operations.transaction(engine, partial(_reset, tenant_id=tenant_id, has_settings=has_settings, now=now))
