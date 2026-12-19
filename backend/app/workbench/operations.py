"""The manual operations on a conversation, written to the database (CHAT-TASK-049).

DESIGN_WORKBENCH.md 0.4 sections 6.3 and 6.4, D-8 and W-06: claiming (taking
over included), transferring to a colleague, a supervisor's assignment,
transferring to a group and handing back, each CHAT-TASK-048's rule
(app.workbench.rounds) in a transaction of its own that it commits; and the
ground those and the later tasks stand on: `transaction`, which opens one and
runs it again on a deadlock, and `lock`, which takes the locks in their order.

The order of the locks (6.3, D-8):

1. The tenant's assignment_settings row, exclusive. A plain read first says
   whether it is there: a tenant without one has no channel that assigns, and
   is answered as one that does not, with nothing inserted and no gap locked.
2. The tenant's row, shared.
3. The channel's row, shared. After the tenant's, never before: the commands
   that change a channel lock the tenant's row exclusive, then the channel's,
   and the other way round the two would deadlock.
4. The conversations' rows, exclusive, smallest id first.
5. The accounts' rows: shared for those only read, exclusive for those
   written, smallest id first; then the groups' rows, shared.

Every read from step 1 on is a locking read, so it is the latest committed
row, not the transaction's snapshot from before the settings row was locked:
an operation that began first and got the lock second sees the assignment
just committed, the account just disabled, the channel just switched off.
Switching a channel off (CHAT-TASK-053) locks the settings row first in the
same way, then clears the switch and the conversations, so nothing here can
fall between the two. Rows of another tenant are not locked at all: a plain
read of ids by tenant picks the rows to lock, and the rest are treated as not
there (a row's tenant never changes, so the snapshot is enough for that).

An operation, in its transaction: the conversation must be the tenant's; the
channel must assign, and a round going on must not be one from before it did
(`round_origin` empty, D-23) -- either way transferring, assigning and
transferring to a group are `NOT_ASSIGNING`, nothing changed, and claiming
and handing back are done as below; the operator must be the tenant's,
enabled and not past their expiry; the colleague or group it goes to the
tenant's, enabled or not deleted. Then the rule. Refused, nothing is written and the result carries
the fixed reason and who has it now (the API's 409). Done, the row is written
with `updated_at` (which only moves later: a later moment a message left is
kept), the rule's records in order, and when the rule says to
choose, `assignment.assign` is called in the same transaction -- with
`just_queued` when the rule has just queued it, as transferring to a group
does.

After the commit, when the colleague who had it has one fewer (handing back,
a transfer or assignment away from them, a transfer to a group, or a claim
that first ended a lapsed round of theirs), `assignment.fill_openings` is
called: the earliest in the queue goes to whoever has room. Its failure is
logged in one line, with no customer's number, and the operation still
succeeded; the background loop fills them too.

Claiming and handing back where the channel does not assign, the tenant has
no settings row, or the round going on is one from before it did (section
8, D-23, W-13): as R-4.5, any of the tenant's accounts, enabled and not past
their expiry, does it, with conversations/rules.py's rules and the
handover's idle time (settings.handover_idle_seconds), as replies.py does.
Claiming is `act`: with no round going on one starts (via `workbench`, the
round's number one more), one going on is renewed, `human`. Handing back is
`end`, a held round's too; one with the AI already is `NO_ROUND`. Only the
top half and `updated_at` are written -- not the bottom half, not
`last_message_at`, no record -- and the customer is told nothing, no one's
room opens up. A channel that does not assign with a row whose
`round_origin` is set (switching it off clears that) is `NOT_ASSIGNING`,
nothing changed. Which way it goes is judged under the locks, in the same
transaction it is written in: `hold` takes them as a plain read says, the
settings row's way or (not assigning) the tenant's row shared, the
channel's shared, the conversation's; a switch that turned out the other
way under the lock rolls it back and `switching` starts it again, at most
`SWITCH_TRIES` times, then `SwitchKeptTurning`. The supervisors are not told.
Whether the channel is linked to the CRM is in a result done, read off the
channel's row as locked, so that the caller pushes the change to the CRM
(app.workbench.crm_copy, CHAT-TASK-099) without reading it again.

On a channel linked to the CRM (DESIGN_CRM_LINK.md L-4, 6.3), who may act is
narrowed as `views.visible` narrows who sees: a supervisor any conversation,
a colleague one whose `crm_owner_ref` is their `crm_user_ref`. `in_reach`
judges it on the rows as locked -- the channel's `crm_linked`, the account's
role and `crm_user_ref`, the conversation's owner -- so it is the owner at
that moment, not as the page read it. It comes first, after the conversation
is found and before every other check (`NOT_ASSIGNING` included, so that one
not seen cannot be told from one not there); an operator who is no account
of the tenant's skips it and is `ACTOR_NOT_FOUND` as before. Out of reach is
`CONVERSATION_NOT_FOUND`, as another tenant's: nothing written, and the
result says nothing of who has it. A tenant with no settings row is
`NOT_ASSIGNING` for transferring, assigning and transferring to a group
before anything is locked: it has no accounts, so no one gets that far.

Sending the customer anything, the supervisors' notices and moving the
operator's idle time on are the callers'. The caller gives the moment; no
clock is read here. Moments are naive datetimes in the container's local
time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.config import settings as app_settings
from app.conversations import rules as handover_rules
from app.conversations import store
from app.tenancy.models import AssignmentEvent
from app.workbench import assignment, rounds

logger = logging.getLogger(__name__)

EVENT = AssignmentEvent.__table__
T = TypeVar("T")

# Why nothing was done: the rule's reasons, and these.
NOT_ASSIGNING = rounds.NOT_ASSIGNING  # the channel does not assign, or a round from before it did (D-23)
CONVERSATION_NOT_FOUND = "conversation_not_found"
ACTOR_NOT_FOUND = "actor_not_found"
ACTOR_DISABLED = "actor_disabled"
ACTOR_EXPIRED = "actor_expired"
TARGET_NOT_FOUND = "target_not_found"
GROUP_NOT_FOUND = "group_not_found"
REASONS = (
    CONVERSATION_NOT_FOUND,
    ACTOR_NOT_FOUND,
    ACTOR_DISABLED,
    ACTOR_EXPIRED,
    TARGET_NOT_FOUND,
    GROUP_NOT_FOUND,
) + rounds.REASONS

# What the customer is told once it is committed (section 11).
TELL_NOTHING = rounds.TELL_NOTHING
TELL_ASSIGNED = rounds.TELL_ASSIGNED  # 「已为您转给同事，请稍等」
TELL_QUEUED = "queued"  # 「同事现在不在线……」
TELLS = (TELL_NOTHING, TELL_ASSIGNED, TELL_QUEUED)

# How many times a transaction starts again the other way when the channel's switch turned.
SWITCH_TRIES = 3

_CONVERSATION_PLACE = sa.text("SELECT tenant_id, channel_id FROM customer_conversation WHERE id = :id")
_HAS_SETTINGS = sa.text("SELECT COUNT(*) FROM assignment_settings WHERE tenant_id = :tenant_id")
_CHANNEL_ASSIGNS = sa.text("SELECT assignment_enabled FROM channel WHERE id = :id")
_LOCK_SETTINGS = sa.text(
    "SELECT tenant_id, strategy, default_group_id, menu_wait_seconds, idle_away_seconds, reply_timeout_seconds,"
    " max_auto_assigned FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE"
)
_SHARE_TENANT = sa.text("SELECT id, status FROM tenant WHERE id = :id FOR SHARE")
_SHARE_CHANNEL = sa.text(
    "SELECT id, tenant_id, assignment_enabled, crm_linked FROM channel WHERE id = :id FOR SHARE"
)
_LOCK_CONVERSATION = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
_ACCOUNT_COLUMNS = "id, tenant_id, role, presence, disabled_at, expires_at, crm_user_ref"
_SHARE_ACCOUNT = sa.text(f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE id = :id FOR SHARE")
_LOCK_ACCOUNT = sa.text(f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE id = :id FOR UPDATE")
_SHARE_GROUP = sa.text("SELECT id, tenant_id, name, deleted_at FROM agent_group WHERE id = :id FOR SHARE")
# Plain reads: which of the ids are the tenant's, before anything of them is locked.
_OF_TENANT = {
    table: sa.text(f"SELECT id FROM {table} WHERE tenant_id = :tenant_id AND id IN :ids").bindparams(
        sa.bindparam("ids", expanding=True)
    )
    for table in ("channel", "customer_conversation", "workbench_account", "agent_group")
}
_WRITE = sa.text(
    "UPDATE customer_conversation SET state = :state, via = :via, since = :since, last_human_at = :last_human_at,"
    " expires_at = :expires_at, hold = :hold, round_no = :round_no, round_origin = :round_origin,"
    " group_id = :group_id, grouping_due_at = :grouping_due_at, menu_options = :menu_options,"
    " queued_at = :queued_at, assignee_id = :assignee_id, assigned_at = :assigned_at,"
    " reply_due_at = :reply_due_at, phone_touched = :phone_touched,"
    " round_last_replier_id = :round_last_replier_id, last_agent_id = :last_agent_id,"
    " updated_at = GREATEST(updated_at, :now) WHERE id = :id"
)
# Claiming or handing back a round not assigned (section 8, D-23): the top half alone.
_WRITE_TOP = sa.text(
    "UPDATE customer_conversation SET state = :state, via = :via, since = :since, last_human_at = :last_human_at,"
    " expires_at = :expires_at, hold = :hold, round_no = :round_no, updated_at = GREATEST(updated_at, :now)"
    " WHERE id = :id"
)


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


# -- the transaction ----------------------------------------------------------------------


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def transaction(engine: Engine, work: Callable[[Connection], T]) -> T:
    """`work` in one transaction, committed; the whole of it run again on a deadlock.

    At most `store.DEADLOCK_RETRIES` more times, as the conversation store
    does; `work` must start from nothing each time. Any other error, and the
    last deadlock, is raised as it is, with nothing written.
    """
    for attempt in range(1 + store.DEADLOCK_RETRIES):
        try:
            with engine.begin() as connection:
                return work(connection)
        except sa.exc.SQLAlchemyError as error:
            if _error_code(error) == store.ER_LOCK_DEADLOCK and attempt < store.DEADLOCK_RETRIES:
                continue
            raise
    raise AssertionError("unreachable")  # pragma: no cover


class Switched(Exception):
    """The channel's switch is not what the plain read said: roll back and start again."""


class SwitchKeptTurning(RuntimeError):
    """The channel's switch turned under the lock every time it was tried; nothing was changed."""


def switching(engine: Engine, work: Callable[[Connection], T]) -> T:
    """`work` in `transaction`, again from nothing when it raised `Switched`; at most `SWITCH_TRIES` times.

    Any other error is raised as it is, with nothing written.
    """
    for _ in range(SWITCH_TRIES):
        try:
            return transaction(engine, work)
        except Switched:
            continue
    raise SwitchKeptTurning("the channel's assignment switch kept turning")


# -- the locks ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Locked:
    """What `lock` locked, each row as committed: only the tenant's, by id.

    `channel` is None when none was asked for or it is not the tenant's.
    """

    tenant_id: int
    settings: Mapping[str, Any]
    tenant: Mapping[str, Any]
    channel: Mapping[str, Any] | None
    conversations: dict[int, dict[str, Any]]
    accounts: dict[int, Mapping[str, Any]]
    groups: dict[int, Mapping[str, Any]]


def _of_tenant(connection: Connection, table: str, tenant_id: int, ids: Iterable[int]) -> list[int]:
    """Those of `ids` that are the tenant's, smallest first. A plain read: nothing is locked."""
    wanted = sorted({id_ for id_ in ids if id_ is not None})
    if not wanted:
        return []
    found = connection.execute(_OF_TENANT[table], {"tenant_id": tenant_id, "ids": wanted}).scalars()
    return sorted(found)


def lock(
    connection: Connection,
    *,
    tenant_id: int,
    channel_id: int | None = None,
    conversation_ids: Iterable[int] = (),
    read_account_ids: Iterable[int] = (),
    write_account_ids: Iterable[int] = (),
    group_ids: Iterable[int] = (),
) -> Locked | None:
    """The tenant's locks in their order, in the caller's transaction; None when it has no settings row.

    None takes no lock at all: the tenant has no channel that assigns. An id
    that is not the tenant's (or not there) is neither locked nor returned.
    An account in both `read_account_ids` and `write_account_ids` is locked
    exclusive. Groups are returned deleted or not; that is the caller's to judge.
    """
    if not connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one():
        return None
    conversation_ids = _of_tenant(connection, "customer_conversation", tenant_id, conversation_ids)
    written = set(_of_tenant(connection, "workbench_account", tenant_id, write_account_ids))
    account_ids = sorted(written | set(_of_tenant(connection, "workbench_account", tenant_id, read_account_ids)))
    group_ids = _of_tenant(connection, "agent_group", tenant_id, group_ids)
    channel_ids = _of_tenant(connection, "channel", tenant_id, () if channel_id is None else (channel_id,))

    settings = connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).mappings().first()
    if settings is None:
        return None
    tenant = connection.execute(_SHARE_TENANT, {"id": tenant_id}).mappings().one()
    channel = None
    if channel_ids:
        channel = connection.execute(_SHARE_CHANNEL, {"id": channel_ids[0]}).mappings().first()
    conversations = {}
    for conversation_id in conversation_ids:
        row = connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().first()
        if row is not None:
            conversations[conversation_id] = dict(row)
    accounts = {}
    for account_id in account_ids:
        statement = _LOCK_ACCOUNT if account_id in written else _SHARE_ACCOUNT
        row = connection.execute(statement, {"id": account_id}).mappings().first()
        if row is not None:
            accounts[account_id] = row
    groups = {}
    for group_id in group_ids:
        row = connection.execute(_SHARE_GROUP, {"id": group_id}).mappings().first()
        if row is not None:
            groups[group_id] = row
    return Locked(tenant_id, settings, tenant, channel, conversations, accounts, groups)


@dataclass(frozen=True)
class Held:
    """What `hold` locked: whether the channel assigns, the rows, and whether the channel is linked to the CRM."""

    assigning: bool
    settings: Mapping[str, Any] | None
    conversation: dict[str, Any] | None
    accounts: dict[int, Mapping[str, Any]]
    linked: bool


def _assigns(connection: Connection, tenant_id: int, channel_id: int) -> bool:
    """Whether the channel assigns, by a plain read: it is switched on, and the tenant has settings."""
    enabled = connection.execute(_CHANNEL_ASSIGNS, {"id": channel_id}).scalar()
    return bool(enabled) and bool(connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one())


def hold(
    connection: Connection, *, tenant_id: int, channel_id: int, conversation_id: int, account_ids: Iterable[int]
) -> Held:
    """The locks, in their order for the way the plain read says; `Switched` when the lock says otherwise.

    Assigning, they are `lock`'s. Not, the settings row is not locked: the
    tenant's row (shared), the channel's (shared, its switch checked again),
    the conversation's, then the accounts (shared), the tenant's alone returned.
    """
    if _assigns(connection, tenant_id, channel_id):
        locked = lock(
            connection,
            tenant_id=tenant_id,
            channel_id=channel_id,
            conversation_ids=(conversation_id,),
            read_account_ids=account_ids,
        )
        if locked is None or locked.channel is None or not locked.channel["assignment_enabled"]:
            raise Switched()
        linked = bool(locked.channel["crm_linked"])
        return Held(True, locked.settings, locked.conversations.get(conversation_id), locked.accounts, linked)
    connection.execute(_SHARE_TENANT, {"id": tenant_id}).one()
    channel = connection.execute(_SHARE_CHANNEL, {"id": channel_id}).mappings().one()
    if channel["assignment_enabled"] and connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one():
        raise Switched()
    row = connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().first()
    accounts = {}
    for account_id in sorted({id_ for id_ in account_ids if id_ is not None}):
        account = connection.execute(_SHARE_ACCOUNT, {"id": account_id}).mappings().first()
        if account is not None and account["tenant_id"] == tenant_id:
            accounts[account_id] = account
    return Held(False, None, None if row is None else dict(row), accounts, bool(channel["crm_linked"]))


def in_reach(linked: bool, account: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Whether `account` may see and act on the conversation `row` (DESIGN_CRM_LINK.md L-4, 6.3).

    Not linked, anyone may. Linked, a supervisor may; a colleague only when the
    row's `crm_owner_ref` is their `crm_user_ref`, byte for byte, neither
    empty. The account's role and reference are its row's as locked.
    `views.visible` is the same rule in SQL.
    """
    if not linked or account["role"] == rounds.SUPERVISOR:
        return True
    owner, own = row["crm_owner_ref"], account["crm_user_ref"]
    return owner is not None and own is not None and owner == own


# -- between the rows and the rules ---------------------------------------------------------


def rules_row(row: Mapping[str, Any]) -> rounds.Conversation:
    """A `customer_conversation` row as the rules see it."""
    options = row["menu_options"]
    if isinstance(options, (str, bytes)):
        options = json.loads(options)
    return rounds.Conversation(
        state=row["state"],
        via=row["via"],
        since=row["since"],
        last_human_at=row["last_human_at"],
        expires_at=row["expires_at"],
        hold=bool(row["hold"]),
        round_no=row["round_no"],
        round_origin=row["round_origin"],
        group_id=row["group_id"],
        grouping_due_at=row["grouping_due_at"],
        menu_options=None if options is None else tuple(options),
        queued_at=row["queued_at"],
        assignee_id=row["assignee_id"],
        assigned_at=row["assigned_at"],
        reply_due_at=row["reply_due_at"],
        phone_touched=bool(row["phone_touched"]),
        round_last_replier_id=row["round_last_replier_id"],
        last_agent_id=row["last_agent_id"],
    )


def handover_row(row: Mapping[str, Any]) -> handover_rules.Handover:
    """The top half of a `customer_conversation` row, as conversations/rules.py sees it."""
    return handover_rules.Handover(
        state=row["state"],
        via=row["via"],
        since=row["since"],
        last_human_at=row["last_human_at"],
        expires_at=row["expires_at"],
        hold=bool(row["hold"]),
        round_no=row["round_no"],
    )


def rules_account(row: Mapping[str, Any]) -> rounds.Account:
    return rounds.Account(id=row["id"], role=row["role"], disabled_at=row["disabled_at"], expires_at=row["expires_at"])


def rules_settings(settings: Mapping[str, Any]) -> rounds.Settings:
    """The times a round is written with: the handover's idle time, the tenant's other two."""
    return rounds.Settings(
        idle_seconds=app_settings.handover_idle_seconds,
        reply_timeout_seconds=settings["reply_timeout_seconds"],
        menu_wait_seconds=settings["menu_wait_seconds"],
    )


def write(connection: Connection, *, tenant_id: int, conversation_id: int, outcome: rounds.Outcome, now: datetime) -> None:
    """The rule's row, with `updated_at` moved on, and its records in order, all at `now`."""
    row = outcome.row
    connection.execute(
        _WRITE,
        {
            "id": conversation_id,
            "now": now,
            "state": row.state,
            "via": row.via,
            "since": row.since,
            "last_human_at": row.last_human_at,
            "expires_at": row.expires_at,
            "hold": row.hold,
            "round_no": row.round_no,
            "round_origin": row.round_origin,
            "group_id": row.group_id,
            "grouping_due_at": row.grouping_due_at,
            "menu_options": None if row.menu_options is None else json.dumps(list(row.menu_options)),
            "queued_at": row.queued_at,
            "assignee_id": row.assignee_id,
            "assigned_at": row.assigned_at,
            "reply_due_at": row.reply_due_at,
            "phone_touched": row.phone_touched,
            "round_last_replier_id": row.round_last_replier_id,
            "last_agent_id": row.last_agent_id,
        },
    )
    for event in outcome.events:
        connection.execute(
            EVENT.insert().values(
                tenant_id=tenant_id,
                customer_conversation_id=conversation_id,
                round_no=event.round_no,
                kind=event.kind,
                from_account_id=event.from_account_id,
                to_account_id=event.to_account_id,
                from_group_id=event.from_group_id,
                to_group_id=event.to_group_id,
                actor_kind=event.actor_kind,
                actor_account_id=event.actor_account_id,
                reason=event.reason,
                created_at=now,
            )
        )


def told(tell: str, after: Mapping[str, Any]) -> str:
    """What the customer is told: the rule's, or for `TELL_BY_CHOICE` as the choice came out."""
    if tell != rounds.TELL_BY_CHOICE:
        return tell
    if after["assignee_id"] is not None:
        return TELL_ASSIGNED
    if after["queued_at"] is not None:
        return TELL_QUEUED
    return TELL_NOTHING


def freed(before: Mapping[str, Any], after: Mapping[str, Any]) -> int | None:
    """The colleague who had it and no longer does, whose room opened up."""
    previous = before["assignee_id"]
    return previous if previous is not None and previous != after["assignee_id"] else None


def fill_openings(engine: Engine, *, tenant_id: int, conversation_id: int, now: datetime):
    """`assignment.fill_openings` after the commit; its failure logged in one line and None returned.

    The line names the conversation by id and the error by its type only:
    the error's own words could quote a customer's number.
    """
    try:
        return tuple(assignment.fill_openings(engine, tenant_id=tenant_id, now=now))
    except Exception as error:  # the operation is committed; the loop fills the queue too
        logger.warning(
            "filling openings after an operation on conversation %s of tenant %s failed (%s); left to the loop",
            conversation_id,
            tenant_id,
            type(error).__name__,
        )
        return None


# -- the operations -----------------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    """What an operation came to.

    `refused`: None when it was done, else one of `REASONS` and nothing was
    changed. `before` and `after`: the conversation's row as locked and as
    committed (the same when refused; None when it is not the tenant's).
    `assignee_id`: who has it now; `queued_group_id`: the group whose queue it
    is in now. `tell`: one of `TELLS`, for the caller to send after the
    commit. `selection`: what choosing did, when the rule chose.
    `freed_account_id`: the colleague who no longer has it; `openings`: what
    filling the queue then did, None when it was not tried or failed.
    `linked`: done, whether the channel's row as locked says it is linked to
    the CRM; False when refused.
    """

    conversation_id: int
    refused: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    assignee_id: int | None = None
    queued_group_id: int | None = None
    tell: str = TELL_NOTHING
    selection: assignment.Selection | None = None
    freed_account_id: int | None = None
    openings: tuple[assignment.Selection, ...] | None = None
    linked: bool = False

    @property
    def done(self) -> bool:
        return self.refused is None


def _result(conversation_id: int, before: dict[str, Any], after: dict[str, Any], **more) -> Result:
    queued_group = after["group_id"] if after["queued_at"] is not None else None
    return Result(
        conversation_id,
        before=before,
        after=after,
        assignee_id=after["assignee_id"],
        queued_group_id=queued_group,
        **more,
    )


def unassigned_round(row: rounds.Conversation, now: datetime) -> bool:
    """A round going on that began before the channel assigned (D-23); replies.py's too."""
    return row.state != rounds.AI and row.round_origin is None and rounds.in_progress(row, now)


def _expired(account: Mapping[str, Any], now: datetime) -> bool:
    return account["expires_at"] is not None and account["expires_at"] <= now


# The rule as `_operate` applies it: the row, the moment, the operator, the colleague, the group, the times.
_Rule = Callable[
    [rounds.Conversation, datetime, rounds.Account, rounds.Account | None, int | None, rounds.Settings],
    rounds.Outcome,
]
# The top half's rule where it is not assigned (section 8, D-23): the row's top half and the moment; None when
# there is nothing to do (`NO_ROUND`).
_TopRule = Callable[[handover_rules.Handover, datetime], handover_rules.Handover | None]


def _not_assigned_claim(top: handover_rules.Handover, now: datetime) -> handover_rules.Handover:
    """R-4.5: a round begun (via `workbench`) when none is going on, one going on renewed."""
    return handover_rules.act(top, now, rounds.VIA_WORKBENCH, app_settings.handover_idle_seconds)


def _not_assigned_handback(top: handover_rules.Handover, now: datetime) -> handover_rules.Handover | None:
    """R-4.5: the round ends, a held one too; None with the AI already."""
    if top.state == handover_rules.AI:
        return None
    return handover_rules.end(top, now)


def _top_half(
    connection: Connection, rule: _TopRule, conversation_id: int, before: dict[str, Any], now: datetime
) -> Result:
    """`rule` on the top half alone, written with `updated_at`; no record, nothing told, no one's room opened."""
    top = rule(handover_row(before), now)
    if top is None:
        return _result(conversation_id, before, before, refused=rounds.NO_ROUND)
    connection.execute(
        _WRITE_TOP,
        {
            "id": conversation_id,
            "now": now,
            "state": top.state,
            "via": top.via,
            "since": top.since,
            "last_human_at": top.last_human_at,
            "expires_at": top.expires_at,
            "hold": top.hold,
            "round_no": top.round_no,
        },
    )
    after = dict(connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().one())
    return _result(conversation_id, before, after)


def _operate(
    engine: Engine,
    rule: _Rule,
    *,
    tenant_id: int,
    conversation_id: int,
    actor_id: int,
    now: datetime,
    target_id: int | None = None,
    group_id: int | None = None,
    not_assigned: _TopRule | None = None,
) -> Result:
    """The operation in its transaction; `not_assigned`, given, is done where it is not assigned (section 8, D-23)."""
    now = _moment(now)

    def work(connection: Connection) -> Result:
        place = connection.execute(_CONVERSATION_PLACE, {"id": conversation_id}).first()
        if place is None or place.tenant_id != tenant_id:
            return Result(conversation_id, refused=CONVERSATION_NOT_FOUND)
        if not_assigned is None:
            locked = lock(
                connection,
                tenant_id=tenant_id,
                channel_id=place.channel_id,
                conversation_ids=(conversation_id,),
                read_account_ids=(actor_id, target_id),
                group_ids=(group_id,),
            )
            if locked is None:
                return Result(conversation_id, refused=NOT_ASSIGNING)
            before = locked.conversations.get(conversation_id)
            assigning = locked.channel is not None and bool(locked.channel["assignment_enabled"])
            linked = locked.channel is not None and bool(locked.channel["crm_linked"])
            settings, accounts, groups = locked.settings, locked.accounts, locked.groups
        else:
            held = hold(
                connection,
                tenant_id=tenant_id,
                channel_id=place.channel_id,
                conversation_id=conversation_id,
                account_ids=(actor_id,),
            )
            before = held.conversation
            assigning, linked = held.assigning, held.linked
            settings, accounts, groups = held.settings, held.accounts, {}
        if before is None:
            return Result(conversation_id, refused=CONVERSATION_NOT_FOUND)
        actor = accounts.get(actor_id)
        # Before anything else: one the operator does not see is not there to them, and says nothing of who has it.
        if actor is not None and not in_reach(linked, actor, before):
            return Result(conversation_id, refused=CONVERSATION_NOT_FOUND)

        def refuse(reason: str) -> Result:
            return _result(conversation_id, before, before, refused=reason)

        row = rules_row(before)
        assigned = assigning and not unassigned_round(row, now)
        # Where it does not assign, a row with an origin should not be: switching off clears it.
        if not assigned and (not_assigned is None or row.round_origin is not None):
            return refuse(NOT_ASSIGNING)
        if actor is None:
            return refuse(ACTOR_NOT_FOUND)
        if actor["disabled_at"] is not None:
            return refuse(ACTOR_DISABLED)
        if _expired(actor, now):
            return refuse(ACTOR_EXPIRED)
        if not assigned:
            done = _top_half(connection, not_assigned, conversation_id, before, now)
            return done if not done.done else replace(done, linked=linked)
        target = None
        if target_id is not None:
            if target_id not in accounts:
                return refuse(TARGET_NOT_FOUND)
            target = rules_account(accounts[target_id])
        if group_id is not None:
            group = groups.get(group_id)
            if group is None or group["deleted_at"] is not None:
                return refuse(GROUP_NOT_FOUND)

        outcome = rule(row, now, rules_account(actor), target, group_id, rules_settings(settings))
        if outcome.refused is not None:
            return refuse(outcome.refused)
        write(connection, tenant_id=tenant_id, conversation_id=conversation_id, outcome=outcome, now=now)
        selection = None
        if outcome.choose:
            selection = assignment.assign(
                connection,
                conversation_id=conversation_id,
                now=now,
                just_queued=outcome.row.queued_at is not None,
            )
        after = dict(connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().one())
        return _result(
            conversation_id,
            before,
            after,
            tell=told(outcome.tell, after),
            selection=selection,
            freed_account_id=freed(before, after),
            linked=linked,
        )

    result = transaction(engine, work) if not_assigned is None else switching(engine, work)
    if result.freed_account_id is not None:
        openings = fill_openings(engine, tenant_id=tenant_id, conversation_id=conversation_id, now=now)
        result = replace(result, openings=openings)
    return result


def claim(engine: Engine, *, tenant_id: int, conversation_id: int, actor_id: int, now: datetime) -> Result:
    """The operator takes a conversation that is no one's: claiming, or taking over one with the AI (6.3 认领、主动接手).

    Claimed while it waits for its group, the customer is told it went to a
    colleague (D-26). Two at once: the second is `ALREADY_ASSIGNED`, with
    whoever got it (6.4, example 6). Where it is not assigned (section 8,
    D-23): `human` for anyone, a round begun or the one going on renewed.
    """
    return _operate(
        engine,
        lambda row, at, actor, target, group, times: rounds.claim(row, at, actor, times),
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        actor_id=actor_id,
        now=now,
        not_assigned=_not_assigned_claim,
    )


def transfer(
    engine: Engine, *, tenant_id: int, conversation_id: int, actor_id: int, target_id: int, now: datetime
) -> Result:
    """The colleague who has it, or a supervisor, gives it to `target_id` (6.3 转给同事); away is allowed."""
    return _operate(
        engine,
        lambda row, at, actor, target, group, times: rounds.transfer(row, at, actor, target, times),
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        actor_id=actor_id,
        now=now,
        target_id=target_id,
    )


def assign(
    engine: Engine, *, tenant_id: int, conversation_id: int, actor_id: int, target_id: int, now: datetime
) -> Result:
    """A supervisor gives it to `target_id`, whatever it is doing (6.3 主管指定); away is allowed (R-9.13)."""
    return _operate(
        engine,
        lambda row, at, actor, target, group, times: rounds.assign(row, at, actor, target, times),
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        actor_id=actor_id,
        now=now,
        target_id=target_id,
    )


def transfer_to_group(
    engine: Engine, *, tenant_id: int, conversation_id: int, actor_id: int, group_id: int, now: datetime
) -> Result:
    """The colleague who has it, or a supervisor, puts it in `group_id`'s queue and chooses there (6.3 转给组).

    No candidate, it stays in that group's queue. Put there while it waited
    for its group, the customer is told as the choice came out.
    """
    return _operate(
        engine,
        lambda row, at, actor, target, group, times: rounds.transfer_to_group(row, at, actor, group, times),
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        actor_id=actor_id,
        now=now,
        group_id=group_id,
    )


def handback(engine: Engine, *, tenant_id: int, conversation_id: int, actor_id: int, now: datetime) -> Result:
    """The colleague who has it, or a supervisor, gives it back to the AI: the round ends (6.3 交还).

    Where it is not assigned (section 8, D-23), anyone does, a held round too.
    """
    return _operate(
        engine,
        lambda row, at, actor, target, group, times: rounds.handback(row, at, actor),
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        actor_id=actor_id,
        now=now,
        not_assigned=_not_assigned_handback,
    )
