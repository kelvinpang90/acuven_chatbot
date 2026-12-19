"""Opening, resetting, disabling and enabling workbench accounts; their expiry, role and notify number (CHAT-TASK-043).

DESIGN_WORKBENCH.md sections 4.2, 4.3, 5.1, 5.4, 5.10 and 10, W-02's account
services; and W-07's account part (CHAT-TASK-052): a disabled account's
conversations taken back (6.3 账号停用或到期, R-9.25), `expire_account` for the
background loop (7.3), and the last supervisor's rule (R-9.5). Seven
operations change an account, and `find_account` only reads, for a command to
ask before it prompts for a password. The operator commands are
CHAT-TASK-044's; the loop that calls `expire_account` is W-09's.

An eighth, `create_crm_account` (CHAT-TASK-102, DESIGN_CRM_LINK.md L-8, L-9
and section 5), opens an account bound to a CRM user: no password and no
temporary one, not Acuven staff's, no expiry; its user signs in from the CRM
only. It is opened as `create_account` opens one -- the same locks, refusals,
notices and record -- and further refused when the tenant has an account
bound to that CRM user already, enabled or disabled: a binding is never moved
(L-8), so that person coming back has the old account enabled again. Who
holds it is judged on step 6's rows, after the settings row's lock, so two
openings for one CRM user run one after the other and the second is refused
by name; a duplicate key the insert still meets is answered the same way,
never with the database's words. Whether the CRM has such a user is not
asked: the id is opaque here, and recorded as it is.

Every operation opens its own transaction on the Engine it is given, through
CHAT-TASK-049's `operations.transaction`, and commits it: the change, its
config_change record, the sessions revoked, the conversations taken back and
the notices are kept or dropped together, and on a deadlock the whole of it
is run again. A refusal rolls back everything, the settings row too.

The order the eight take their locks in, the same as assignment's (D-8):

1. The tenant's assignment_settings row: inserted with every default when it
   is not there, and when it is, the duplicate key turned into an update that
   changes nothing (INSERT ... ON DUPLICATE KEY UPDATE), so the row is locked
   exclusive at once and no gap is left locked; then read with a locking
   read. So operations on one tenant's accounts and its assignment run one
   after the other, and a tenant's first account leaves its settings row
   behind. (INSERT IGNORE on a row that is there takes a shared lock, and two
   operations upgrading theirs would deadlock.)
2. The tenant's row, under a shared lock, never an exclusive one: a login
   writing its session and its login record takes a shared lock on it for
   the foreign key checks, and an exclusive one here would deadlock with it.
3. The tenant's channel rows, shared: whether any of them assigns, or is
   linked to the CRM.
4. Disabling only: the conversations in the account's hands, locked, smallest
   id first. A locking read after the settings row's lock finds them as
   committed: everything that gives a conversation to someone holds that
   lock first. The account's id is a plain read before step 1; a row's id
   never changes.
5. The account's row, locked.
6. Only when something changes: every account row of the tenant, under a
   shared lock, before any session is revoked. Revoking locks a range of
   workbench_session's account index, and another account's login, holding
   its own account row, can be waiting to insert into that range; the
   notices' foreign keys then wait on that account row. Locking the rows
   first makes this operation wait for such a login before it revokes, never
   after. The notices and the last supervisor's rule are judged on these
   rows too, so they are the rows as committed, not an earlier snapshot.

A call that would change nothing -- disabling a disabled account, enabling an
enabled one, the role or number it already has -- writes nothing, sends no
notice and says so in its result, before the last supervisor's rule is
judged. A closed tenant refuses only a new account.

Disabling, and an account expiring, write the account disabled and away (so
it is not enabled again with its old presence), then take back each
conversation in its hands as CHAT-TASK-048's `rounds.reclaim` does, reason
`account_disabled`, `actor_kind` `system`: one a phone replied to this round
is left with no one; the customer's round goes to its group (the default
group when it had none) and is chosen for there in the same transaction, the
queue when no one is a candidate; a round not the customer's ends; a round
already over that the loop has not ended yet is ended as `idle_expired`, not
given to anyone. The account is written disabled first, so the choice never
falls on it. A conversation on a channel that does not assign is no one's,
and is not touched. Afterwards nothing is in the account's hands. Telling
the supervisors that a queue is no longer empty is W-10's; enabling an
account or going online chooses nothing here, the loop does.

The last supervisor (R-9.5, section 4.3): while a channel of the tenant
assigns, or is linked to the CRM (DESIGN_CRM_LINK.md section 5, CHAT-TASK-094:
there only a supervisor sees a conversation with no owner), disabling an
enabled supervisor who is not Acuven staff's, or making one an agent, is
refused as `LAST_SUPERVISOR` unless another such supervisor remains. Acuven staff's supervisors do not count, nor are they held by it;
disabling an agent is not either. Two supervisors disabled at once run one
after the other on the settings row's lock: the second is refused.

Every change writes one config_change row: the actor as given, the columns as
`{"from": ..., "to": ...}`, and `reason` the operator's words as given. A
digest and a notify number are only ever "changed". Each enabled supervisor of
the tenant not past their expiry, judged after the change, gets one
`account_changed` notice about the account, so a new supervisor gets their own.

`expire_account` is no one's operation: it writes no config_change and
notifies no supervisor (section 10 lists Acuven staff's operations only). It
takes the account's id, and in a transaction of its own, under the same
locks, checks again that the account is past its expiry and not disabled;
then it writes the moment it was disabled at, revokes every session and takes
the conversations back as disabling does. Once done, it does nothing again.
Such an account comes back as 4.3 has it: its expiry set again, then enabled.

A refusal raises `AccountRefused`, one of app.tenancy.service's refusals, with
one of the fixed kinds below for the command to word its hint by, and nothing
is written. No password or digest goes into a refusal, a result or a record,
no notify number into a refusal or a record, and no customer's number into
either.

The caller gives the moment; no clock is read here. Moments are naive
datetimes in the container's local time, cut to the millisecond as
DATETIME(3) keeps them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.tenancy import service
from app.tenancy.models import WORKBENCH_ROLES, ConfigChange, WorkbenchAccount
from app.workbench import assignment, auth, operations, rounds, sessions

ACCOUNT = WorkbenchAccount.__table__
CONFIG_CHANGE = ConfigChange.__table__

AGENT, SUPERVISOR = WORKBENCH_ROLES
CLOSED = "closed"
# A new account's presence (R-9.24).
AWAY = "away"
NOTICE_KIND = "account_changed"
# What a digest or a notify number records in `changes`, in place of any value.
CHANGED = service.CHANGED
# The key of `changes` the operator's reason goes under; workbench_account has no such column.
REASON = "reason"
# An Acuven staff account's expiry, in whole days from now (D-5).
MIN_EXPIRY_DAYS = 1
MAX_EXPIRY_DAYS = 30
NUMBER = "notify number"
# assignment_event.reason of a conversation taken back from a disabled or expired account (5.9).
ACCOUNT_DISABLED = "account_disabled"

# What an AccountRefused is about, for the command to word its hint by.
INVALID_ACTOR = "invalid_actor"
INVALID_REASON = "invalid_reason"
INVALID_SLUG = "invalid_slug"
INVALID_USERNAME = "invalid_username"
INVALID_ROLE = "invalid_role"
INVALID_PASSWORD = "invalid_password"
INVALID_PLATFORM_STAFF = "invalid_platform_staff"
INVALID_EXPIRY = "invalid_expiry"
INVALID_NUMBER = "invalid_number"
TENANT_NOT_FOUND = "tenant_not_found"
TENANT_CLOSED = "tenant_closed"
ACCOUNT_NOT_FOUND = "account_not_found"
USERNAME_TAKEN = "username_taken"
NOT_PLATFORM_STAFF = "not_platform_staff"
ACCOUNT_EXPIRED = "account_expired"
NOT_SUPERVISOR = "not_supervisor"
LAST_SUPERVISOR = "last_supervisor"
# Bound to a CRM user: no password to reset (DESIGN_CRM_LINK.md L-8, 6.2 step 6).
CRM_BOUND = "crm_bound"
# A CRM user's id not as section 5 keeps one, or one an account of the tenant is bound to already (L-8).
INVALID_CRM_USER_REF = "invalid_crm_user_ref"
CRM_USER_TAKEN = "crm_user_taken"
KINDS = (
    INVALID_ACTOR,
    INVALID_REASON,
    INVALID_SLUG,
    INVALID_USERNAME,
    INVALID_ROLE,
    INVALID_PASSWORD,
    INVALID_PLATFORM_STAFF,
    INVALID_EXPIRY,
    INVALID_NUMBER,
    TENANT_NOT_FOUND,
    TENANT_CLOSED,
    ACCOUNT_NOT_FOUND,
    USERNAME_TAKEN,
    NOT_PLATFORM_STAFF,
    ACCOUNT_EXPIRED,
    NOT_SUPERVISOR,
    LAST_SUPERVISOR,
    CRM_BOUND,
    INVALID_CRM_USER_REF,
    CRM_USER_TAKEN,
)

ER_DUP_ENTRY = 1062
# A CRM user's id: what workbench_account.crm_user_ref holds, each character visible ASCII, no space.
MAX_CRM_USER_REF = ACCOUNT.c.crm_user_ref.type.length
FIRST_VISIBLE, LAST_VISIBLE = "\x21", "\x7e"

_TENANT = sa.text("SELECT id, status FROM tenant WHERE slug = :slug")
# Every column but the tenant and the moment left to its default (section 5.4); a row there is only locked.
_ADD_SETTINGS = sa.text(
    "INSERT INTO assignment_settings (tenant_id, updated_at) VALUES (:tenant_id, :now)"
    " ON DUPLICATE KEY UPDATE tenant_id = tenant_id"
)
_LOCK_SETTINGS = sa.text(
    "SELECT tenant_id, default_group_id FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE"
)
_SHARE_TENANT = sa.text("SELECT id, status FROM tenant WHERE id = :id FOR SHARE")
_SHARE_CHANNELS = sa.text(
    "SELECT id, assignment_enabled, crm_linked FROM channel WHERE tenant_id = :tenant_id ORDER BY id FOR SHARE"
)
# By the (tenant, assignee) index, so only those rows are locked; in its order, smallest id first.
_LOCK_HELD = sa.text(
    "SELECT * FROM customer_conversation FORCE INDEX (idx_customer_conversation_tenant_id_assignee_id)"
    " WHERE tenant_id = :tenant_id AND assignee_id = :account_id ORDER BY id FOR UPDATE"
)
# Never the digest: nothing here needs to read it, only whether there is one.
_ACCOUNT_COLUMNS = (
    "id, tenant_id, username, temp_password_expires_at, role, platform_staff, expires_at, notify_number,"
    " password_updated_at, disabled_at, password_hash IS NULL AS passwordless"
)
_LOCK_ACCOUNT = sa.text(
    f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE tenant_id = :tenant_id AND username = :username"
    " FOR UPDATE"
)
_LOCK_ACCOUNT_BY_ID = sa.text(f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE id = :id FOR UPDATE")
_SHARE_ACCOUNTS = sa.text(
    "SELECT id, username, role, platform_staff, expires_at, disabled_at, crm_user_ref FROM workbench_account"
    " WHERE tenant_id = :tenant_id FOR SHARE"
)
# The id first: `_lock` takes it alone, as a scalar.
_FIND_ACCOUNT = sa.text(
    "SELECT id, password_hash IS NULL AS passwordless FROM workbench_account"
    " WHERE tenant_id = :tenant_id AND username = :username"
)
_ACCOUNT_TENANT = sa.text("SELECT tenant_id FROM workbench_account WHERE id = :id")
_NOTICE = sa.text(
    "INSERT INTO workbench_notice (tenant_id, account_id, kind, subject_account_id, created_at)"
    " VALUES (:tenant_id, :account_id, :kind, :subject_account_id, :created_at)"
)


class AccountRefused(service.Refused):
    """The operation was refused and nothing was written: `kind` is one of `KINDS`, the message says what is wrong."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class AccountChange:
    """What an operation did: the account, whether it changed (and so was recorded), and what followed.

    `sessions_revoked` the sessions it revoked, `notices` the supervisors' notices it wrote,
    `reclaimed` the conversations it took back from the account, smallest id first.
    """

    account_id: int
    changed: bool
    sessions_revoked: int = 0
    notices: int = 0
    reclaimed: tuple[int, ...] = ()


@dataclass(frozen=True)
class AccountLookup:
    """Whether the tenant is there, whether it is closed, and whether it has the account.

    `passwordless`: the account is there and has no password, being bound to a CRM user.
    """

    tenant_found: bool
    tenant_closed: bool
    account_found: bool
    passwordless: bool = False


# -- checks, without a database ------------------------------------------------------


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _translated(kind: str, check, *args) -> Any:
    """`check(*args)`, its refusal raised again as an AccountRefused of `kind`, saying the same."""
    try:
        return check(*args)
    except AccountRefused:
        raise
    except service.Refused as error:
        raise AccountRefused(kind, str(error)) from None


def check_reason(reason: object) -> str:
    """The operator's reason, as given; it must say something."""
    if not isinstance(reason, str) or not reason.strip():
        raise AccountRefused(INVALID_REASON, "the reason is required: say why this change is made")
    return reason


def check_username(username: object) -> str:
    """The username as stored, lowercased (section 4.1)."""
    name = auth.normalize_username(username)
    if name is None:
        raise AccountRefused(
            INVALID_USERNAME,
            "a username is 3 to 32 lowercase letters, digits, dots, underscores and hyphens, "
            "starting with a letter or a digit",
        )
    return name


def check_role(role: object) -> str:
    if not isinstance(role, str) or role not in WORKBENCH_ROLES:
        raise AccountRefused(INVALID_ROLE, f"the role must be one of {', '.join(WORKBENCH_ROLES)}")
    return role


def check_password(password: object, username: str) -> str:
    """A temporary password auth takes for `username`. The messages never quote it."""
    problem = auth.password_problem(password, username)
    if problem == auth.TOO_SHORT:
        raise AccountRefused(
            INVALID_PASSWORD, f"the temporary password must be at least {auth.PASSWORD_MIN_LENGTH} characters"
        )
    if problem == auth.TOO_LONG:
        raise AccountRefused(
            INVALID_PASSWORD, f"the temporary password must be at most {auth.PASSWORD_MAX_LENGTH} characters"
        )
    if problem is not None:
        raise AccountRefused(INVALID_PASSWORD, "the temporary password must not be the username")
    return password


def check_expiry_days(days: object) -> int:
    # bool is an int to Python, and True is not a number of days.
    whole = isinstance(days, int) and not isinstance(days, bool)
    if not whole or not MIN_EXPIRY_DAYS <= days <= MAX_EXPIRY_DAYS:
        raise AccountRefused(
            INVALID_EXPIRY,
            f"the expiry must be a whole number of days from now, {MIN_EXPIRY_DAYS} to {MAX_EXPIRY_DAYS}",
        )
    return days


def check_crm_user_ref(crm_user_ref: object) -> str:
    """A CRM user's id exactly as given: 1 to 64 visible ASCII characters, no space. Opaque, so never changed."""
    if (
        not isinstance(crm_user_ref, str)
        or not 1 <= len(crm_user_ref) <= MAX_CRM_USER_REF
        or any(not FIRST_VISIBLE <= char <= LAST_VISIBLE for char in crm_user_ref)
    ):
        raise AccountRefused(
            INVALID_CRM_USER_REF,
            f"a CRM user id is 1 to {MAX_CRM_USER_REF} visible ASCII characters, without spaces",
        )
    return crm_user_ref


def check_number(number: object) -> str:
    """A notify number's digits, by the tenant services' rule. The messages never quote it."""
    return _translated(INVALID_NUMBER, service.check_number, number, NUMBER)


def _common(actor: object, reason: object, slug: object, username: object) -> tuple[str, str, str, str]:
    return (
        _translated(INVALID_ACTOR, service.check_actor, actor),
        check_reason(reason),
        _translated(INVALID_SLUG, service.check_slug, slug),
        check_username(username),
    )


def _expired(expires_at: datetime | None, now: datetime) -> bool:
    """Past its expiry: from the moment itself on (section 4.2)."""
    return expires_at is not None and expires_at <= now


def _notified(role: str, disabled_at: datetime | None, expires_at: datetime | None, now: datetime) -> bool:
    """A supervisor's notices go to: enabled, and not past their expiry."""
    return role == SUPERVISOR and disabled_at is None and not _expired(expires_at, now)


def _counted_supervisor(row: Any) -> bool:
    """A supervisor R-9.5 counts: enabled, and not Acuven staff's (section 4.3)."""
    return row.role == SUPERVISOR and row.disabled_at is None and not row.platform_staff


def _last_supervisor(account: Any, others: list[Any], *, assigning: bool, linked: bool = False) -> bool:
    """Whether disabling `account`, or making it an agent, leaves the tenant no supervisor R-9.5 counts.

    Only while a channel of the tenant assigns (`assigning`) or is linked to
    the CRM (`linked`), and only for an account that is such a supervisor
    itself. `others` are the tenant's accounts; the account itself among them
    is skipped.
    """
    if not (assigning or linked) or not _counted_supervisor(account):
        return False
    return not any(row.id != account.id and _counted_supervisor(row) for row in others)


def _recorded(value: Any) -> Any:
    """A value as `changes` keeps it: a moment spelled as services/clock.py spells one."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return value


def _change(before: Any, after: Any) -> dict[str, Any]:
    return {"from": _recorded(before), "to": _recorded(after)}


# -- locking -------------------------------------------------------------------------


@dataclass(frozen=True)
class _Locked:
    """What steps 1 to 5 locked: the settings row, whether a channel assigns or is linked, the conversations, the account."""

    tenant_id: int
    settings: sa.Row
    assigning: bool
    held: list[dict[str, Any]]
    account: sa.Row | None
    linked: bool = False


def _lock_tenant(
    connection: Connection,
    tenant_id: int,
    now: datetime,
    *,
    lock_account: sa.TextClause,
    account_key: dict[str, Any],
    reclaiming: bool = False,
    holder_id: int | None = None,
    refuse_closed: str | None = None,
) -> _Locked:
    """Steps 1 to 5 of the order.

    `lock_account` and `account_key`: the account's row. `reclaiming`: the
    conversations in its hands are locked too, by `holder_id`, its id as the
    plain read before found it (None: not there). `refuse_closed`: the
    tenant's slug, when a closed tenant is refused, as only a new account is.
    """
    connection.execute(_ADD_SETTINGS, {"tenant_id": tenant_id, "now": now})
    settings = connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).one()
    tenant = connection.execute(_SHARE_TENANT, {"id": tenant_id}).one()
    if refuse_closed is not None and tenant.status == CLOSED:
        raise AccountRefused(TENANT_CLOSED, f"the tenant {refuse_closed!r} is {CLOSED}: no account is opened in it")
    channels = connection.execute(_SHARE_CHANNELS, {"tenant_id": tenant_id}).all()
    assigning = any(channel.assignment_enabled for channel in channels)
    linked = any(channel.crm_linked for channel in channels)
    held = _lock_held(connection, tenant_id, holder_id) if reclaiming else []
    account = connection.execute(lock_account, account_key).first()
    if account is not None and account.tenant_id != tenant_id:
        account = None
    if reclaiming and account is not None and account.id != holder_id:
        # Opened after the plain read, which found none: whatever it has is locked now.
        held = _lock_held(connection, tenant_id, account.id)
    return _Locked(tenant_id, settings, assigning, held, account, linked)


def _lock_held(connection: Connection, tenant_id: int, account_id: int | None) -> list[dict[str, Any]]:
    """Step 4 of the order: the conversations in the account's hands, locked, smallest id first."""
    if account_id is None:
        return []
    rows = connection.execute(_LOCK_HELD, {"tenant_id": tenant_id, "account_id": account_id}).mappings()
    return [dict(row) for row in rows]


def _lock(
    connection: Connection,
    slug: str,
    username: str,
    now: datetime,
    *,
    creating: bool = False,
    reclaiming: bool = False,
) -> _Locked:
    """Steps 1 to 5 of the order, the tenant and the account found by slug and username.

    `creating`: a closed tenant is refused, as only a new account is.
    `reclaiming`: the conversations in the account's hands are locked too.
    """
    found = connection.execute(_TENANT, {"slug": slug}).first()
    if found is None:
        raise AccountRefused(TENANT_NOT_FOUND, f"no tenant has the slug {slug!r}")
    tenant_id = found.id
    key = {"tenant_id": tenant_id, "username": username}
    return _lock_tenant(
        connection,
        tenant_id,
        now,
        lock_account=_LOCK_ACCOUNT,
        account_key=key,
        reclaiming=reclaiming,
        holder_id=connection.execute(_FIND_ACCOUNT, key).scalar() if reclaiming else None,
        refuse_closed=slug if creating else None,
    )


def _lock_account(connection: Connection, slug: str, username: str, now: datetime, **more) -> _Locked:
    locked = _lock(connection, slug, username, now, **more)
    if locked.account is None:
        raise AccountRefused(ACCOUNT_NOT_FOUND, f"the tenant {slug!r} has no account {username!r}")
    return locked


def _share_accounts(connection: Connection, tenant_id: int) -> list[sa.Row]:
    """Step 6 of the order: every account row of the tenant, under a shared lock."""
    return connection.execute(_SHARE_ACCOUNTS, {"tenant_id": tenant_id}).all()


# -- writing -------------------------------------------------------------------------


def _update(connection: Connection, account_id: int, values: dict[str, Any]) -> None:
    connection.execute(ACCOUNT.update().where(ACCOUNT.c.id == account_id).values(**values))


def _notify(
    connection: Connection,
    tenant_id: int,
    accounts: list[sa.Row],
    subject: tuple[int, str, datetime | None, datetime | None],
    now: datetime,
) -> int:
    """One notice about the subject to each supervisor `_notified` judges, the subject as it is after the change."""
    subject_id, role, disabled_at, expires_at = subject
    recipients = {
        row.id for row in accounts if row.id != subject_id and _notified(row.role, row.disabled_at, row.expires_at, now)
    }
    if _notified(role, disabled_at, expires_at, now):
        recipients.add(subject_id)
    for recipient in sorted(recipients):
        connection.execute(
            _NOTICE,
            {
                "tenant_id": tenant_id,
                "account_id": recipient,
                "kind": NOTICE_KIND,
                "subject_account_id": subject_id,
                "created_at": now,
            },
        )
    return len(recipients)


def _record(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    operation: str,
    tenant_id: int,
    account_id: int,
    changes: dict[str, Any],
    now: datetime,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=f"{ACCOUNT.name}.{operation}",
            target_type=ACCOUNT.name,
            target_id=account_id,
            changes={**changes, REASON: reason},
            created_at=now,
        )
    )


def _reclaim(connection: Connection, locked: _Locked, now: datetime) -> tuple[int, ...]:
    """Each conversation in the account's hands taken back, as `rounds.reclaim` has it, and chosen for when it says.

    The account is written disabled already, so the choice never falls on it.
    """
    for row in locked.held:
        outcome = rounds.reclaim(
            operations.rules_row(row),
            now,
            actor_kind=rounds.SYSTEM,
            reason=ACCOUNT_DISABLED,
            default_group_id=locked.settings.default_group_id,
        )
        if outcome.refused is not None:  # pragma: no cover - locked as the account's, so it has one
            continue
        operations.write(connection, tenant_id=locked.tenant_id, conversation_id=row["id"], outcome=outcome, now=now)
        if outcome.choose:
            assignment.assign(connection, conversation_id=row["id"], now=now, just_queued=True)
    return tuple(row["id"] for row in locked.held)


def _disabled(connection: Connection, locked: _Locked, now: datetime) -> tuple[int, tuple[int, ...]]:
    """The account disabled and away, its conversations taken back, its sessions revoked; after step 6.

    Returns the sessions revoked and the conversations taken back.
    """
    account = locked.account
    _update(connection, account.id, {"disabled_at": now, "presence": AWAY})
    reclaimed = _reclaim(connection, locked, now)
    return sessions.revoke_account_sessions(connection, account.id, now), reclaimed


def _changed(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    operation: str,
    locked: _Locked,
    values: dict[str, Any],
    changes: dict[str, Any],
    now: datetime,
    revoke: bool = False,
    disable: bool = False,
    keep_a_supervisor: bool = False,
) -> AccountChange:
    """Step 6, then the account's columns set to `values`, its sessions revoked if asked, the notices and the record.

    `disable`: `values` are `disabled_at` alone, and the account is disabled
    as `_disabled` does. `keep_a_supervisor`: refused as `LAST_SUPERVISOR`
    when the change leaves the tenant no supervisor R-9.5 counts.
    """
    tenant_id, account = locked.tenant_id, locked.account
    accounts = _share_accounts(connection, tenant_id)
    if keep_a_supervisor and _last_supervisor(account, accounts, assigning=locked.assigning, linked=locked.linked):
        why = [
            what
            for what, holds in (
                ("a channel of the tenant assigns conversations", locked.assigning),
                ("a channel of the tenant is linked to the CRM", locked.linked),
            )
            if holds
        ]
        raise AccountRefused(
            LAST_SUPERVISOR,
            f"the account {account.username!r} is the last enabled supervisor of its tenant who is not Acuven "
            f"staff's, and {' and '.join(why)}",
        )
    reclaimed: tuple[int, ...] = ()
    if disable:
        revoked, reclaimed = _disabled(connection, locked, now)
    else:
        _update(connection, account.id, values)
        revoked = sessions.revoke_account_sessions(connection, account.id, now) if revoke else 0
    after = {
        "role": account.role,
        "disabled_at": account.disabled_at,
        "expires_at": account.expires_at,
        **values,
    }
    notices = _notify(
        connection, tenant_id, accounts, (account.id, after["role"], after["disabled_at"], after["expires_at"]), now
    )
    _record(
        connection,
        actor=actor,
        reason=reason,
        operation=operation,
        tenant_id=tenant_id,
        account_id=account.id,
        changes=changes,
        now=now,
    )
    return AccountChange(account.id, True, revoked, notices, reclaimed)


# -- the eight operations ----------------------------------------------------------------


def create_account(
    engine: Engine,
    *,
    actor: str,
    reason: str,
    slug: str,
    username: str,
    role: str,
    password: str,
    now: datetime,
    platform_staff: bool = False,
    expires_in_days: int | None = None,
) -> AccountChange:
    """A new account, away, its password a temporary one good for 72 hours.

    Acuven staff's (`platform_staff`) must expire in 1 to 30 days from now, and
    no one else's may. The tenant must be there and not closed; the username,
    lowercased, not taken in it.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    role = check_role(role)
    check_password(password, username)
    if not isinstance(platform_staff, bool):
        raise AccountRefused(INVALID_PLATFORM_STAFF, "whether the account is Acuven staff's must be true or false")
    if platform_staff:
        if expires_in_days is None:
            raise AccountRefused(
                INVALID_EXPIRY,
                f"an Acuven staff account must expire: give {MIN_EXPIRY_DAYS} to {MAX_EXPIRY_DAYS} days",
            )
        days = check_expiry_days(expires_in_days)
    elif expires_in_days is not None:
        raise AccountRefused(INVALID_EXPIRY, "only an Acuven staff account expires: give no expiry")
    now = _moment(now)
    # Computed before any lock is taken: it costs a noticeable fraction of a second.
    digest = auth.hash_password(password)

    def work(connection: Connection) -> AccountChange:
        locked = _lock(connection, slug, username, now, creating=True)
        if locked.account is not None:
            raise AccountRefused(USERNAME_TAKEN, f"the tenant {slug!r} already has an account {username!r}")
        tenant_id = locked.tenant_id
        accounts = _share_accounts(connection, tenant_id)

        values = {
            "tenant_id": tenant_id,
            "username": username,
            "password_hash": digest,
            "temp_password_expires_at": auth.temp_password_expires_at(now),
            "role": role,
            "platform_staff": platform_staff,
            "expires_at": now + timedelta(days=days) if platform_staff else None,
            "presence": AWAY,
        }
        try:
            account_id = connection.execute(
                ACCOUNT.insert().values(**values, created_at=now, password_updated_at=now)
            ).inserted_primary_key[0]
        except sa.exc.IntegrityError as error:
            # MySQL's message quotes the duplicate: not passed on, so `from None`.
            if error.orig.args[:1] == (ER_DUP_ENTRY,):
                raise AccountRefused(
                    USERNAME_TAKEN, f"the tenant {slug!r} already has an account {username!r}"
                ) from None
            raise
        notices = _notify(connection, tenant_id, accounts, (account_id, role, None, values["expires_at"]), now)
        changes = {
            column: CHANGED if column == "password_hash" else _change(None, value) for column, value in values.items()
        }
        _record(
            connection,
            actor=actor,
            reason=reason,
            operation="create",
            tenant_id=tenant_id,
            account_id=account_id,
            changes=changes,
            now=now,
        )
        return AccountChange(account_id, True, 0, notices)

    return operations.transaction(engine, work)


def _username_taken(slug: str, username: str) -> AccountRefused:
    return AccountRefused(USERNAME_TAKEN, f"the tenant {slug!r} already has an account {username!r}")


def _refuse_bound(accounts: list[sa.Row], slug: str, crm_user_ref: str) -> None:
    """CRM_USER_TAKEN, naming the account, when one of `accounts` is bound to the CRM user, disabled or not."""
    for row in accounts:
        if row.crm_user_ref == crm_user_ref:
            state = "enabled" if row.disabled_at is None else "disabled"
            raise AccountRefused(
                CRM_USER_TAKEN,
                f"the CRM user {crm_user_ref!r} is bound already to the account {row.username!r} of the tenant "
                f"{slug!r}, {state}: a CRM user is bound to one account, and never bound anew",
            )


def create_crm_account(
    engine: Engine,
    *,
    actor: str,
    reason: str,
    slug: str,
    username: str,
    role: str,
    crm_user_ref: str,
    now: datetime,
) -> AccountChange:
    """A new account, away, bound to the CRM user `crm_user_ref`: no password, not Acuven staff's, no expiry.

    As `create_account`, the tenant must be there and not closed and the
    username not taken in it; and no account of the tenant, enabled or
    disabled, may be bound to the CRM user already (L-8).
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    role = check_role(role)
    crm_user_ref = check_crm_user_ref(crm_user_ref)
    now = _moment(now)

    def work(connection: Connection) -> AccountChange:
        locked = _lock(connection, slug, username, now, creating=True)
        if locked.account is not None:
            raise _username_taken(slug, username)
        tenant_id = locked.tenant_id
        accounts = _share_accounts(connection, tenant_id)
        _refuse_bound(accounts, slug, crm_user_ref)

        values = {
            "tenant_id": tenant_id,
            "username": username,
            "password_hash": None,
            "temp_password_expires_at": None,
            "role": role,
            "platform_staff": False,
            "expires_at": None,
            "presence": AWAY,
            "crm_user_ref": crm_user_ref,
        }
        account_id = None
        try:
            account_id = connection.execute(
                ACCOUNT.insert().values(**values, created_at=now, password_updated_at=now)
            ).inserted_primary_key[0]
        except sa.exc.IntegrityError as error:
            # MySQL's message quotes the duplicate: never passed on.
            if error.orig.args[:1] != (ER_DUP_ENTRY,):
                raise
        if account_id is None:
            # Outside the except block, so no refusal carries the database's error along.
            _refuse_bound(_share_accounts(connection, tenant_id), slug, crm_user_ref)
            raise _username_taken(slug, username)
        notices = _notify(connection, tenant_id, accounts, (account_id, role, None, None), now)
        _record(
            connection,
            actor=actor,
            reason=reason,
            operation="create",
            tenant_id=tenant_id,
            account_id=account_id,
            # Every column as it is, the digest's included: there is none, and the CRM user's id is opaque.
            changes={column: _change(None, value) for column, value in values.items()},
            now=now,
        )
        return AccountChange(account_id, True, 0, notices)

    return operations.transaction(engine, work)


def reset_password(
    engine: Engine, *, actor: str, reason: str, slug: str, username: str, password: str, now: datetime
) -> AccountChange:
    """A new temporary password, good for 72 hours, and every session of the account revoked. Always a change.

    Refused as `CRM_BOUND` for an account bound to a CRM user, which has no
    password and signs in from the CRM only.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    check_password(password, username)
    now = _moment(now)
    digest = auth.hash_password(password)

    def work(connection: Connection) -> AccountChange:
        locked = _lock_account(connection, slug, username, now)
        account = locked.account
        if account.passwordless:
            raise AccountRefused(
                CRM_BOUND,
                f"the account {username!r} of the tenant {slug!r} is bound to a CRM user and has no password: "
                "it signs in from the CRM only",
            )
        temp_expires_at = auth.temp_password_expires_at(now)
        return _changed(
            connection,
            actor=actor,
            reason=reason,
            operation="reset_password",
            locked=locked,
            values={"password_hash": digest, "temp_password_expires_at": temp_expires_at, "password_updated_at": now},
            changes={
                "password_hash": CHANGED,
                "temp_password_expires_at": _change(account.temp_password_expires_at, temp_expires_at),
                "password_updated_at": _change(account.password_updated_at, now),
            },
            now=now,
            revoke=True,
        )

    return operations.transaction(engine, work)


def disable_account(
    engine: Engine, *, actor: str, reason: str, slug: str, username: str, now: datetime
) -> AccountChange:
    """Disabled from now and away, every session revoked, every conversation in its hands taken back (R-9.25).

    One already disabled keeps the moment it was disabled at. Refused as
    `LAST_SUPERVISOR` when it is the last supervisor R-9.5 counts.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    now = _moment(now)

    def work(connection: Connection) -> AccountChange:
        locked = _lock_account(connection, slug, username, now, reclaiming=True)
        account = locked.account
        if account.disabled_at is not None:
            return AccountChange(account.id, False)
        return _changed(
            connection,
            actor=actor,
            reason=reason,
            operation="disable",
            locked=locked,
            values={"disabled_at": now},
            changes={"disabled_at": _change(None, now)},
            now=now,
            disable=True,
            keep_a_supervisor=True,
        )

    return operations.transaction(engine, work)


def enable_account(
    engine: Engine, *, actor: str, reason: str, slug: str, username: str, now: datetime
) -> AccountChange:
    """Enabled again. Refused for an account past its expiry, disabled or not: set its expiry first (section 4.3).

    Away, as it was left disabled; nothing is chosen for it here.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    now = _moment(now)

    def work(connection: Connection) -> AccountChange:
        locked = _lock_account(connection, slug, username, now)
        account = locked.account
        if _expired(account.expires_at, now):
            raise AccountRefused(
                ACCOUNT_EXPIRED,
                f"the account {username!r} of the tenant {slug!r} is past its expiry: set its expiry again first",
            )
        if account.disabled_at is None:
            return AccountChange(account.id, False)
        return _changed(
            connection,
            actor=actor,
            reason=reason,
            operation="enable",
            locked=locked,
            values={"disabled_at": None},
            changes={"disabled_at": _change(account.disabled_at, None)},
            now=now,
        )

    return operations.transaction(engine, work)


def set_expiry(
    engine: Engine, *, actor: str, reason: str, slug: str, username: str, expires_in_days: int, now: datetime
) -> AccountChange:
    """An Acuven staff account's expiry, set to 1 to 30 whole days from now.

    Refused for anyone else's. An account already past its expiry has every
    session revoked too, so none from before it expired comes back; not
    disabled, it can log in again at once. One the loop has disabled as
    expired is enabled after this, as section 4.3 has it.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    days = check_expiry_days(expires_in_days)
    now = _moment(now)

    def work(connection: Connection) -> AccountChange:
        locked = _lock_account(connection, slug, username, now)
        account = locked.account
        if not account.platform_staff:
            raise AccountRefused(
                NOT_PLATFORM_STAFF,
                f"the account {username!r} of the tenant {slug!r} is not Acuven staff's, and has no expiry",
            )
        expires_at = now + timedelta(days=days)
        if expires_at == account.expires_at:
            return AccountChange(account.id, False)
        return _changed(
            connection,
            actor=actor,
            reason=reason,
            operation="set_expiry",
            locked=locked,
            values={"expires_at": expires_at},
            changes={"expires_at": _change(account.expires_at, expires_at)},
            now=now,
            revoke=_expired(account.expires_at, now),
        )

    return operations.transaction(engine, work)


def set_role(
    engine: Engine, *, actor: str, reason: str, slug: str, username: str, role: str, now: datetime
) -> AccountChange:
    """Agent or supervisor. Made an agent, the account's notify number, only a supervisor's, is cleared with it.

    Made an agent, refused as `LAST_SUPERVISOR` when it is the last
    supervisor R-9.5 counts.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    role = check_role(role)
    now = _moment(now)

    def work(connection: Connection) -> AccountChange:
        locked = _lock_account(connection, slug, username, now)
        account = locked.account
        if account.role == role:
            return AccountChange(account.id, False)
        values: dict[str, Any] = {"role": role}
        changes: dict[str, Any] = {"role": _change(account.role, role)}
        if role == AGENT and account.notify_number is not None:
            values["notify_number"] = None
            changes["notify_number"] = CHANGED
        return _changed(
            connection,
            actor=actor,
            reason=reason,
            operation="set_role",
            locked=locked,
            values=values,
            changes=changes,
            now=now,
            keep_a_supervisor=True,
        )

    return operations.transaction(engine, work)


def set_notify_number(
    engine: Engine, *, actor: str, reason: str, slug: str, username: str, number: str | None, now: datetime
) -> AccountChange:
    """A supervisor's notify number, its digits only; None clears it.

    Refused to give an agent one. Clearing an account that has none is no
    change, whatever its role.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    digits = None if number is None else check_number(number)
    now = _moment(now)

    def work(connection: Connection) -> AccountChange:
        locked = _lock_account(connection, slug, username, now)
        account = locked.account
        if digits is not None and account.role != SUPERVISOR:
            raise AccountRefused(
                NOT_SUPERVISOR,
                f"the account {username!r} of the tenant {slug!r} is not a supervisor's: "
                f"only a supervisor has a {NUMBER}",
            )
        if account.notify_number == digits:
            return AccountChange(account.id, False)
        return _changed(
            connection,
            actor=actor,
            reason=reason,
            operation="set_notify_number",
            locked=locked,
            values={"notify_number": digits},
            changes={"notify_number": CHANGED},
            now=now,
        )

    return operations.transaction(engine, work)


# -- an account past its expiry (7.3) ----------------------------------------------------


def expire_account(engine: Engine, *, account_id: int, now: datetime) -> AccountChange:
    """Disable an account past its expiry, for the background loop: as `disable_account`, but no one's operation.

    In a transaction of its own, under the same locks, it checks again that
    the account is past its expiry at `now` and not disabled; when it is not
    -- or is not there -- nothing is done and `changed` is false. Otherwise it
    is disabled at `now` and away, every session revoked and every
    conversation in its hands taken back. No config_change, no notice.
    """
    now = _moment(now)
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        raise TypeError("the account's id must be an int")

    def work(connection: Connection) -> AccountChange:
        tenant_id = connection.execute(_ACCOUNT_TENANT, {"id": account_id}).scalar()
        if tenant_id is None:
            return AccountChange(account_id, False)
        locked = _lock_tenant(
            connection,
            tenant_id,
            now,
            lock_account=_LOCK_ACCOUNT_BY_ID,
            account_key={"id": account_id},
            reclaiming=True,
            holder_id=account_id,
        )
        account = locked.account
        if account is None or account.disabled_at is not None or not _expired(account.expires_at, now):
            return AccountChange(account_id, False)
        _share_accounts(connection, tenant_id)
        revoked, reclaimed = _disabled(connection, locked, now)
        return AccountChange(account_id, True, revoked, 0, reclaimed)

    return operations.transaction(engine, work)


# -- reading -------------------------------------------------------------------------


def find_account(connection: Connection, *, slug: str, username: str) -> AccountLookup:
    """Whether the tenant `slug` is there and closed, and has the account `username`, and it no password.

    Plain reads, no lock.
    """
    slug = _translated(INVALID_SLUG, service.check_slug, slug)
    username = check_username(username)
    tenant = connection.execute(_TENANT, {"slug": slug}).first()
    if tenant is None:
        return AccountLookup(False, False, False)
    found = connection.execute(_FIND_ACCOUNT, {"tenant_id": tenant.id, "username": username}).first()
    if found is None:
        return AccountLookup(True, tenant.status == CLOSED, False)
    return AccountLookup(True, tenant.status == CLOSED, True, bool(found.passwordless))
