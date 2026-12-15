"""Opening, resetting, disabling and enabling workbench accounts; their expiry, role and notify number (CHAT-TASK-043).

DESIGN_WORKBENCH.md sections 4.2, 4.3, 5.1, 5.4, 5.10 and 10, W-02's account
services. Seven operations change an account, and `find_account` only reads,
for a command to ask before it prompts for a password. The operator commands
are CHAT-TASK-044's; taking a disabled account's conversations back (R-9.25),
the last supervisor's rule (R-9.5) and expiring accounts in bulk are W-07's.

Every operation runs on the caller's Connection, in the caller's transaction,
and neither commits nor rolls back, as app.tenancy.service does: the change,
its config_change record, the sessions revoked and the notices are kept or
dropped together. No deadlock is retried here; by the order below none is
expected.

The order the seven take their locks in, the same as assignment's (D-8):

1. The tenant's assignment_settings row, inserted first with every default
   when it is not there (INSERT IGNORE), then locked. So operations on one
   tenant's accounts run one after the other, and a tenant's first account
   leaves its settings row behind. A plain read decides whether to insert:
   INSERT IGNORE on a row that is there takes a shared lock, and two
   operations upgrading theirs would deadlock.
2. The tenant's row, under a shared lock, never an exclusive one: a login
   writing its session and its login record takes a shared lock on it for
   the foreign key checks, and an exclusive one here would deadlock with it.
3. The account's row, locked.
4. Only when something changes: every account row of the tenant, under a
   shared lock, before any session is revoked. Revoking locks a range of
   workbench_session's account index, and another account's login, holding
   its own account row, can be waiting to insert into that range; the
   notices' foreign keys then wait on that account row. Locking the rows
   first makes this operation wait for such a login before it revokes, never
   after. The notices are judged on these rows too, so they are the rows as
   committed, not an earlier snapshot.

A call that would change nothing -- disabling a disabled account, enabling an
enabled one, the role or number it already has -- writes nothing, sends no
notice and says so in its result. A closed tenant refuses only a new account.

Every change writes one config_change row: the actor as given, the columns as
`{"from": ..., "to": ...}`, and `reason` the operator's words as given. A
digest and a notify number are only ever "changed". Each enabled supervisor of
the tenant not past their expiry, judged after the change, gets one
`account_changed` notice about the account, so a new supervisor gets their own.

A refusal raises `AccountRefused`, one of app.tenancy.service's refusals, with
one of the fixed kinds below for the command to word its hint by, before
anything is written. No password or digest goes into a refusal, a result or a
record, and no notify number into a refusal or a record.

The caller gives the moment; no clock is read here. Moments are naive
datetimes in the container's local time, cut to the millisecond as
DATETIME(3) keeps them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy import service
from app.tenancy.models import WORKBENCH_ROLES, ConfigChange, WorkbenchAccount
from app.workbench import auth, sessions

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
)

ER_DUP_ENTRY = 1062

_TENANT = sa.text("SELECT id, status FROM tenant WHERE slug = :slug")
_HAS_SETTINGS = sa.text("SELECT COUNT(*) FROM assignment_settings WHERE tenant_id = :tenant_id")
# Every column but the tenant and the moment left to its default (section 5.4).
_ADD_SETTINGS = sa.text("INSERT IGNORE INTO assignment_settings (tenant_id, updated_at) VALUES (:tenant_id, :now)")
_LOCK_SETTINGS = sa.text("SELECT tenant_id FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE")
_SHARE_TENANT = sa.text("SELECT id, status FROM tenant WHERE id = :id FOR SHARE")
# Never the digest: nothing here needs to read it.
_ACCOUNT_COLUMNS = (
    "id, username, temp_password_expires_at, role, platform_staff, expires_at, notify_number,"
    " password_updated_at, disabled_at"
)
_LOCK_ACCOUNT = sa.text(
    f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE tenant_id = :tenant_id AND username = :username"
    " FOR UPDATE"
)
_SHARE_ACCOUNTS = sa.text(
    "SELECT id, role, expires_at, disabled_at FROM workbench_account WHERE tenant_id = :tenant_id FOR SHARE"
)
_FIND_ACCOUNT = sa.text("SELECT id FROM workbench_account WHERE tenant_id = :tenant_id AND username = :username")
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

    `sessions_revoked` the sessions it revoked, `notices` the supervisors' notices it wrote.
    """

    account_id: int
    changed: bool
    sessions_revoked: int = 0
    notices: int = 0


@dataclass(frozen=True)
class AccountLookup:
    """Whether the tenant is there, whether it is closed, and whether it has the account."""

    tenant_found: bool
    tenant_closed: bool
    account_found: bool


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
    tenant_id: int
    account: sa.Row | None


def _lock(connection: Connection, slug: str, username: str, now: datetime, *, creating: bool = False) -> _Locked:
    """Steps 1 to 3 of the order: the settings row, the tenant's row shared, the account's row.

    `creating`: a closed tenant is refused, as only a new account is.
    """
    found = connection.execute(_TENANT, {"slug": slug}).first()
    if found is None:
        raise AccountRefused(TENANT_NOT_FOUND, f"no tenant has the slug {slug!r}")
    tenant_id = found.id
    if not connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one():
        connection.execute(_ADD_SETTINGS, {"tenant_id": tenant_id, "now": now})
    connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).one()
    tenant = connection.execute(_SHARE_TENANT, {"id": tenant_id}).one()
    if creating and tenant.status == CLOSED:
        raise AccountRefused(TENANT_CLOSED, f"the tenant {slug!r} is {CLOSED}: no account is opened in it")
    account = connection.execute(_LOCK_ACCOUNT, {"tenant_id": tenant_id, "username": username}).first()
    return _Locked(tenant_id, account)


def _lock_account(connection: Connection, slug: str, username: str, now: datetime) -> tuple[int, sa.Row]:
    locked = _lock(connection, slug, username, now)
    if locked.account is None:
        raise AccountRefused(ACCOUNT_NOT_FOUND, f"the tenant {slug!r} has no account {username!r}")
    return locked.tenant_id, locked.account


def _share_accounts(connection: Connection, tenant_id: int) -> list[sa.Row]:
    """Step 4 of the order: every account row of the tenant, under a shared lock."""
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


def _changed(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    operation: str,
    tenant_id: int,
    account: sa.Row,
    values: dict[str, Any],
    changes: dict[str, Any],
    now: datetime,
    revoke: bool = False,
) -> AccountChange:
    """Step 4, then the account's columns set to `values`, its sessions revoked if asked, the notices and the record."""
    accounts = _share_accounts(connection, tenant_id)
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
    return AccountChange(account.id, True, revoked, notices)


# -- the seven operations ----------------------------------------------------------------


def create_account(
    connection: Connection,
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
            raise AccountRefused(USERNAME_TAKEN, f"the tenant {slug!r} already has an account {username!r}") from None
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


def reset_password(
    connection: Connection, *, actor: str, reason: str, slug: str, username: str, password: str, now: datetime
) -> AccountChange:
    """A new temporary password, good for 72 hours, and every session of the account revoked. Always a change."""
    actor, reason, slug, username = _common(actor, reason, slug, username)
    check_password(password, username)
    now = _moment(now)
    digest = auth.hash_password(password)
    tenant_id, account = _lock_account(connection, slug, username, now)
    temp_expires_at = auth.temp_password_expires_at(now)
    return _changed(
        connection,
        actor=actor,
        reason=reason,
        operation="reset_password",
        tenant_id=tenant_id,
        account=account,
        values={"password_hash": digest, "temp_password_expires_at": temp_expires_at, "password_updated_at": now},
        changes={
            "password_hash": CHANGED,
            "temp_password_expires_at": _change(account.temp_password_expires_at, temp_expires_at),
            "password_updated_at": _change(account.password_updated_at, now),
        },
        now=now,
        revoke=True,
    )


def disable_account(
    connection: Connection, *, actor: str, reason: str, slug: str, username: str, now: datetime
) -> AccountChange:
    """Disabled from now, every session revoked. One already disabled keeps the moment it was disabled at."""
    actor, reason, slug, username = _common(actor, reason, slug, username)
    now = _moment(now)
    tenant_id, account = _lock_account(connection, slug, username, now)
    if account.disabled_at is not None:
        return AccountChange(account.id, False)
    return _changed(
        connection,
        actor=actor,
        reason=reason,
        operation="disable",
        tenant_id=tenant_id,
        account=account,
        values={"disabled_at": now},
        changes={"disabled_at": _change(None, now)},
        now=now,
        revoke=True,
    )


def enable_account(
    connection: Connection, *, actor: str, reason: str, slug: str, username: str, now: datetime
) -> AccountChange:
    """Enabled again. Refused for an account past its expiry, disabled or not: set its expiry first (section 4.3)."""
    actor, reason, slug, username = _common(actor, reason, slug, username)
    now = _moment(now)
    tenant_id, account = _lock_account(connection, slug, username, now)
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
        tenant_id=tenant_id,
        account=account,
        values={"disabled_at": None},
        changes={"disabled_at": _change(account.disabled_at, None)},
        now=now,
    )


def set_expiry(
    connection: Connection, *, actor: str, reason: str, slug: str, username: str, expires_in_days: int, now: datetime
) -> AccountChange:
    """An Acuven staff account's expiry, set to 1 to 30 whole days from now.

    Refused for anyone else's. An account already past its expiry has every
    session revoked too, so none from before it expired comes back; not
    disabled, it can log in again at once.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    days = check_expiry_days(expires_in_days)
    now = _moment(now)
    tenant_id, account = _lock_account(connection, slug, username, now)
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
        tenant_id=tenant_id,
        account=account,
        values={"expires_at": expires_at},
        changes={"expires_at": _change(account.expires_at, expires_at)},
        now=now,
        revoke=_expired(account.expires_at, now),
    )


def set_role(
    connection: Connection, *, actor: str, reason: str, slug: str, username: str, role: str, now: datetime
) -> AccountChange:
    """Agent or supervisor. Made an agent, the account's notify number, only a supervisor's, is cleared with it."""
    actor, reason, slug, username = _common(actor, reason, slug, username)
    role = check_role(role)
    now = _moment(now)
    tenant_id, account = _lock_account(connection, slug, username, now)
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
        tenant_id=tenant_id,
        account=account,
        values=values,
        changes=changes,
        now=now,
    )


def set_notify_number(
    connection: Connection, *, actor: str, reason: str, slug: str, username: str, number: str | None, now: datetime
) -> AccountChange:
    """A supervisor's notify number, its digits only; None clears it.

    Refused to give an agent one. Clearing an account that has none is no
    change, whatever its role.
    """
    actor, reason, slug, username = _common(actor, reason, slug, username)
    digits = None if number is None else check_number(number)
    now = _moment(now)
    tenant_id, account = _lock_account(connection, slug, username, now)
    if digits is not None and account.role != SUPERVISOR:
        raise AccountRefused(
            NOT_SUPERVISOR,
            f"the account {username!r} of the tenant {slug!r} is not a supervisor's: only a supervisor has a {NUMBER}",
        )
    if account.notify_number == digits:
        return AccountChange(account.id, False)
    return _changed(
        connection,
        actor=actor,
        reason=reason,
        operation="set_notify_number",
        tenant_id=tenant_id,
        account=account,
        values={"notify_number": digits},
        changes={"notify_number": CHANGED},
        now=now,
    )


# -- reading -------------------------------------------------------------------------


def find_account(connection: Connection, *, slug: str, username: str) -> AccountLookup:
    """Whether the tenant `slug` is there and closed, and has the account `username`. Plain reads, no lock."""
    slug = _translated(INVALID_SLUG, service.check_slug, slug)
    username = check_username(username)
    tenant = connection.execute(_TENANT, {"slug": slug}).first()
    if tenant is None:
        return AccountLookup(False, False, False)
    found = connection.execute(_FIND_ACCOUNT, {"tenant_id": tenant.id, "username": username}).first()
    return AccountLookup(True, tenant.status == CLOSED, found is not None)
