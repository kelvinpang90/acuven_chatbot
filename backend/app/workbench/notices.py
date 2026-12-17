"""Page notices: a queue no longer empty, a reply timed out, a conversation taken back (CHAT-TASK-059).

DESIGN_WORKBENCH.md 0.4 sections 5.10 and 10, and the page half of W-10.
Three kinds of `workbench_notice` are written here; `account_changed` is
accounts.py's (CHAT-TASK-043) and is not touched.

- `queue_waiting`: a group's queue went from empty to having a conversation.
  Each supervisor of the tenant gets one, about the group and, when the
  caller names one, the conversation. Whether the queue was empty before is
  the caller's to judge, from the result it already has: `group_deleted`
  reads CHAT-TASK-053's `bulk.GroupDeleted` (its `default_queue_was_empty`
  and `queued_moved`); for anything else the caller calls `queue_waiting`
  once it knows. After an assignment is committed, followup.py
  (CHAT-TASK-061) judges it itself and writes these rows by
  `queue_waiting_rows` and `reclaimed_rows`.
- `reply_timeout` and `reclaimed_from_you`: one conversation taken back on
  time, as CHAT-TASK-056's `timers.Reclaimed` tells of it. Each supervisor
  gets `reply_timeout` about the conversation, its group and the colleague
  it was taken from (`subject_account_id`); the colleague gets
  `reclaimed_from_you` about the conversation and its group, and only that,
  a supervisor too. The group is the result's: where the conversation went,
  or for a round that ended the group it had, None when none.

"Each supervisor" is each account of the tenant whose role is supervisor,
enabled, and not past its expiry at the caller's moment -- from the moment
itself on, as section 4.2 has it -- Acuven staff's included. The colleague
is told whatever their account is now, as long as it is the tenant's. With
no one to tell, nothing is written.

Every function runs on the caller's Connection, in the caller's
transaction, and neither commits nor rolls back: a rollback leaves no
notice behind. The tenant's account rows are read under a shared lock, so
they are the rows as committed, not the transaction's earlier snapshot;
the caller calls these after every other lock it takes (D-8's order ends
with the accounts). A group or a conversation that is not the tenant's is
the caller's mistake, raised as ValueError before anything is written.

A notice holds ids and moments only: never a customer's number, a name or
what anyone said. Notices stay until read, for a colleague who is not on
the page to see when next logged in (R-9.28); nothing is deleted here. The
WhatsApp reminders and their limit (D-15) are the other half of W-10 and
not here, nor the loop, the API or the database's structure. The caller
gives the moment; no clock is read here. Moments are naive datetimes in the
container's local time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy.models import NOTICE_KINDS, WORKBENCH_ROLES, WorkbenchNotice

if TYPE_CHECKING:
    from app.workbench.bulk import GroupDeleted
    from app.workbench.timers import Reclaimed

NOTICE = WorkbenchNotice.__table__

QUEUE_WAITING, REPLY_TIMEOUT, RECLAIMED_FROM_YOU, ACCOUNT_CHANGED = NOTICE_KINDS
KINDS = (QUEUE_WAITING, REPLY_TIMEOUT, RECLAIMED_FROM_YOU)
SUPERVISOR = WORKBENCH_ROLES[1]

_SHARE_ACCOUNTS = sa.text(
    "SELECT id, role, expires_at, disabled_at FROM workbench_account WHERE tenant_id = :tenant_id ORDER BY id"
    " FOR SHARE"
)
_GROUP_TENANT = sa.text("SELECT tenant_id FROM agent_group WHERE id = :id")
_CONVERSATION_TENANT = sa.text("SELECT tenant_id FROM customer_conversation WHERE id = :id")


class Account(NamedTuple):
    """An account as choosing whom to tell needs it."""

    id: int
    role: str
    expires_at: datetime | None = None
    disabled_at: datetime | None = None


class Notice(NamedTuple):
    """One notice written: to whom, and of which kind."""

    account_id: int
    kind: str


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


# -- the rules, without a database ----------------------------------------------------------


def notified(account: Account, now: datetime) -> bool:
    """A supervisor the notices go to: enabled, and not past their expiry (from the moment itself on)."""
    expired = account.expires_at is not None and account.expires_at <= now
    return account.role == SUPERVISOR and account.disabled_at is None and not expired


def supervisors(accounts: Iterable[Account], now: datetime, *, excluding: int | None = None) -> tuple[int, ...]:
    """The ids of the supervisors `notified` judges, smallest first; `excluding` left out."""
    return tuple(sorted(account.id for account in accounts if account.id != excluding and notified(account, now)))


def queue_became_waiting(result: GroupDeleted) -> bool:
    """Whether deleting the group took the default group's queue from empty to having a conversation."""
    return (
        result.refused is None
        and result.default_group_id is not None
        and result.queued_moved > 0
        and result.default_queue_was_empty
    )


def _row(
    tenant_id: int,
    account_id: int,
    kind: str,
    now: datetime,
    *,
    conversation_id: int | None = None,
    group_id: int | None = None,
    subject_account_id: int | None = None,
) -> dict[str, Any]:
    return {
        "tenant_id": tenant_id,
        "account_id": account_id,
        "kind": kind,
        "customer_conversation_id": conversation_id,
        "group_id": group_id,
        "subject_account_id": subject_account_id,
        "created_at": now,
    }


def queue_waiting_rows(
    accounts: Iterable[Account], *, tenant_id: int, group_id: int, now: datetime, conversation_id: int | None = None
) -> list[dict[str, Any]]:
    """The `queue_waiting` notices: one to each supervisor, about the group and the conversation if named."""
    now = _moment(now)
    return [
        _row(tenant_id, account_id, QUEUE_WAITING, now, conversation_id=conversation_id, group_id=group_id)
        for account_id in supervisors(accounts, now)
    ]


def reclaimed_rows(accounts: Iterable[Account], result: Reclaimed, now: datetime) -> list[dict[str, Any]]:
    """The notices of one conversation taken back on time: `reply_timeout` to each supervisor, then the colleague's.

    The colleague, a supervisor or not, gets `reclaimed_from_you` alone, and
    only when the account is among the tenant's `accounts`.
    """
    now = _moment(now)
    accounts = list(accounts)
    about = {"conversation_id": result.conversation_id, "group_id": result.group_id}
    rows = [
        _row(result.tenant_id, account_id, REPLY_TIMEOUT, now, subject_account_id=result.account_id, **about)
        for account_id in supervisors(accounts, now, excluding=result.account_id)
    ]
    if any(account.id == result.account_id for account in accounts):
        rows.append(_row(result.tenant_id, result.account_id, RECLAIMED_FROM_YOU, now, **about))
    return rows


# -- in the caller's transaction ------------------------------------------------------------


def tenant_accounts(connection: Connection, tenant_id: int) -> list[Account]:
    """Every account of the tenant, under a shared lock: whom `queue_waiting_rows` and `reclaimed_rows` choose from."""
    rows = connection.execute(_SHARE_ACCOUNTS, {"tenant_id": tenant_id}).all()
    return [Account(row.id, row.role, row.expires_at, row.disabled_at) for row in rows]


def _check_tenant(connection: Connection, statement: sa.TextClause, value: int | None, tenant_id: int, what: str):
    """Raise ValueError when `value` names a row that is not the tenant's. A plain read: a row's tenant never changes."""
    if value is not None and connection.execute(statement, {"id": value}).scalar() != tenant_id:
        raise ValueError(f"the {what} {value} is not the tenant {tenant_id}'s")


def _write(connection: Connection, rows: list[dict[str, Any]]) -> tuple[Notice, ...]:
    if rows:
        connection.execute(NOTICE.insert(), rows)
    return tuple(Notice(row["account_id"], row["kind"]) for row in rows)


def queue_waiting(
    connection: Connection, *, tenant_id: int, group_id: int, now: datetime, conversation_id: int | None = None
) -> tuple[Notice, ...]:
    """Tell each supervisor that the group's queue, empty before, now has a conversation (`queue_waiting`).

    The caller has judged that it was empty; `conversation_id` the one that
    came into it, when there is one to name. Returns the notices written,
    none when the tenant has no supervisor to tell.
    """
    tenant_id = _id(tenant_id, "tenant")
    group_id = _id(group_id, "group")
    conversation_id = _optional_id(conversation_id, "conversation")
    now = _moment(now)
    _check_tenant(connection, _GROUP_TENANT, group_id, tenant_id, "group")
    _check_tenant(connection, _CONVERSATION_TENANT, conversation_id, tenant_id, "conversation")
    rows = queue_waiting_rows(
        tenant_accounts(connection, tenant_id),
        tenant_id=tenant_id,
        group_id=group_id,
        now=now,
        conversation_id=conversation_id,
    )
    return _write(connection, rows)


def group_deleted(
    connection: Connection, result: GroupDeleted, *, tenant_id: int, now: datetime
) -> tuple[Notice, ...]:
    """`queue_waiting` about the default group, when deleting a group took its queue from empty to not.

    `result` is `bulk.delete_group`'s, for `tenant_id`, in this same
    transaction. It does not say which of the moved conversations were
    queued, so the notices name the group alone. A refusal, a deletion that
    queued nothing there, or a queue that had conversations already, writes
    nothing.
    """
    tenant_id = _id(tenant_id, "tenant")
    now = _moment(now)
    if not queue_became_waiting(result):
        return ()
    return queue_waiting(connection, tenant_id=tenant_id, group_id=result.default_group_id, now=now)


def reclaimed(connection: Connection, result: Reclaimed, *, now: datetime) -> tuple[Notice, ...]:
    """Tell of a conversation taken back on time: `reply_timeout` to supervisors, `reclaimed_from_you` to the colleague.

    `result` is one of `timers.reclaim_due`'s. Whether its group's queue was
    empty before is not in it: a `queue_waiting` for it is the caller's, by
    `queue_waiting`, once it knows.
    """
    tenant_id = _id(result.tenant_id, "tenant")
    _id(result.account_id, "colleague")
    _id(result.conversation_id, "conversation")
    _optional_id(result.group_id, "group")
    now = _moment(now)
    _check_tenant(connection, _CONVERSATION_TENANT, result.conversation_id, tenant_id, "conversation")
    _check_tenant(connection, _GROUP_TENANT, result.group_id, tenant_id, "group")
    return _write(connection, reclaimed_rows(tenant_accounts(connection, tenant_id), result, now))
