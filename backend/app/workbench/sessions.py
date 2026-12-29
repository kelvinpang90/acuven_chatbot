"""Logging in, the session a token stands for, logging out and changing one's password (CHAT-TASK-041).

DESIGN_WORKBENCH.md sections 4.1, 4.2 and 5.1 to 5.3, W-02's part that reads
and writes the tables, built on `auth` (CHAT-TASK-040). Opening, resetting and
disabling accounts are CHAT-TASK-043's; the endpoints, the cookie, where the
source address comes from and the limit of two digests at once are
CHAT-TASK-045's. Every function here is plain and synchronous.

An account bound to a CRM user has no password (DESIGN_CRM_LINK.md L-8, 6.2
step 6, CHAT-TASK-096): logging in to it with one is as for a username that
is not there, and changing its password is `NO_PASSWORD`; it logs in from the
CRM only (app.workbench.crm_login). A session carries its account's own
`crm_user_ref`, None for one not bound, read with the account's other
columns, never in a query of its own (DESIGN_CRM_LINK.md 6.2 and section 15,
rule 10; CHAT-TASK-126).

Locking out (section 4.1): a failure is a `bad_password`, an `unknown_user`
or a `disabled`, and a CRM token's `crm_token_invalid`, `crm_token_reused` or
`crm_user_unlinked`, whichever way the login came in; a `crm_token_expired`
is none (a person clicked too slowly), nor is a `locked`, and a `success`
clears nothing. Over the
60 minutes up to and including now, 30 failures from one source, or 10 from
one source for one tenant slug and username, lock that out: the attempt is
recorded as `locked` and neither the account is looked up nor any password
checked. It lifts by itself as the window slides on. The failures are counted
before the account's row is locked, so logins running side by side may each
add one past the limit, as Core accepts.

Every login writes exactly one row to `workbench_login_attempt`, holding only
digests of the source, slug and username, never the text. The caller learns
only success, locked or failed, never which failure.

`login`, `current_session`, `logout` and `change_password` each run one
transaction of their own through the runtime engine of app.tenancy.db, run
again on a deadlock. `revoke_account_sessions` runs on the caller's
Connection and neither commits nor rolls back, for CHAT-TASK-043 to call in
the transaction that changes the account.

The caller gives the moment; no clock is read here. Moments are naive
datetimes in the container's local time, as services/clock.py writes them, cut
to the millisecond as DATETIME(3) keeps them. Every comparison is with the
caller's moment, never the database's NOW().

No password, digest or token, in clear, goes into a log, an exception's
message, the login record or an object's repr: this module logs nothing, a
database error is raised as `SessionsUnavailable` naming only what was being
done, the exception's type and MySQL's error number, and the one object
holding a token hides it. Nor does a session's CRM user: `CurrentSession`'s
repr leaves it out.
"""
from __future__ import annotations

import hashlib
import ipaddress
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy import db as tenancy_db
from app.tenancy.models import Tenant
from app.workbench import auth

# A valid tenant slug, the same as app.tenancy.service's, which only its command line may import.
SLUG = re.compile(rf"[a-z0-9][a-z0-9-]{{0,{Tenant.__table__.c.slug.type.length - 1}}}")

# A session runs out 12 hours after the login, however much it is used.
SESSION_LIFETIME = timedelta(hours=12)
# The lockout window, and how many failures in it lock out.
LOCKOUT_WINDOW = timedelta(minutes=60)
SOURCE_FAILURE_LIMIT = 30
THROTTLE_FAILURE_LIMIT = 10
# Wrong current passwords in one session before changing the password revokes it.
CHANGE_PASSWORD_FAILURE_LIMIT = 5

# The source of a login whose source address is not a non-empty string.
UNKNOWN_SOURCE = "unknown"
# An IPv6 source counts as its /64: one machine usually holds a whole one.
IPV6_SOURCE_PREFIX = 64

# workbench_login_attempt.outcome (section 5.3).
SUCCESS = "success"
BAD_PASSWORD = "bad_password"
UNKNOWN_USER = "unknown_user"
DISABLED = "disabled"
LOCKED = "locked"
# A login with a CRM token (DESIGN_CRM_LINK.md sections 5 and 15, rule 1).
CRM_TOKEN_INVALID = "crm_token_invalid"
CRM_TOKEN_REUSED = "crm_token_reused"
CRM_TOKEN_EXPIRED = "crm_token_expired"
CRM_USER_UNLINKED = "crm_user_unlinked"
FAILURES = (BAD_PASSWORD, UNKNOWN_USER, DISABLED, CRM_TOKEN_INVALID, CRM_TOKEN_REUSED, CRM_USER_UNLINKED)

# What the caller of `login` learns: nothing more.
LOGGED_IN = "success"
LOCKED_OUT = "locked"
FAILED = "failed"

# What `change_password` answers.
CHANGED = "changed"
NO_SESSION = "no_session"
WRONG_PASSWORD = "wrong_password"
WRONG_PASSWORD_REVOKED = "wrong_password_revoked"
NEW_PASSWORD_REFUSED = "new_password_refused"
NO_PASSWORD = "no_password"

# A tenant in this status cannot be logged in to, nor its sessions used.
CLOSED = "closed"

# MySQL's error number for a deadlock, and how many more times a transaction that hit one is run.
ER_LOCK_DEADLOCK = 1213
DEADLOCK_RETRIES = 2

_FAILURES_SQL = ", ".join(f"'{outcome}'" for outcome in FAILURES)
_COUNT_BY_SOURCE = sa.text(
    "SELECT COUNT(*) FROM workbench_login_attempt"
    f" WHERE source_key = :key AND occurred_at > :since AND occurred_at <= :now AND outcome IN ({_FAILURES_SQL})"
)
_COUNT_BY_THROTTLE = sa.text(
    "SELECT COUNT(*) FROM workbench_login_attempt"
    f" WHERE throttle_key = :key AND occurred_at > :since AND occurred_at <= :now AND outcome IN ({_FAILURES_SQL})"
)
_RECORD = sa.text(
    "INSERT INTO workbench_login_attempt (occurred_at, throttle_key, source_key, tenant_id, account_id, outcome)"
    " VALUES (:occurred_at, :throttle_key, :source_key, :tenant_id, :account_id, :outcome)"
)
_TENANT = sa.text("SELECT id, status FROM tenant WHERE slug = :slug")
_TENANT_STATUS_LOCKED = sa.text("SELECT status FROM tenant WHERE id = :id FOR SHARE")
_ACCOUNT_COLUMNS = (
    "id, tenant_id, username, password_hash, temp_password_expires_at, role, expires_at, disabled_at, crm_user_ref"
)
_LOCK_ACCOUNT = sa.text(
    f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE tenant_id = :tenant_id AND username = :username"
    " FOR UPDATE"
)
_LOCK_ACCOUNT_BY_ID = sa.text(f"SELECT {_ACCOUNT_COLUMNS} FROM workbench_account WHERE id = :id FOR UPDATE")
_SESSION_COLUMNS = "id, tenant_id, account_id, expires_at, revoked_at, bad_password_count"
_SESSION = sa.text(f"SELECT {_SESSION_COLUMNS} FROM workbench_session WHERE token_hash = :token_hash")
_LOCK_SESSION = sa.text(f"SELECT {_SESSION_COLUMNS} FROM workbench_session WHERE id = :id FOR UPDATE")
_CURRENT = sa.text(
    "SELECT s.id, s.tenant_id, s.account_id, s.expires_at, s.revoked_at,"
    " a.username, a.role, a.temp_password_expires_at, a.expires_at AS account_expires_at, a.disabled_at,"
    " a.crm_user_ref, t.status AS tenant_status"
    " FROM workbench_session s"
    " JOIN workbench_account a ON a.id = s.account_id"
    " JOIN tenant t ON t.id = s.tenant_id"
    " WHERE s.token_hash = :token_hash"
)
_NEW_SESSION = sa.text(
    "INSERT INTO workbench_session (tenant_id, account_id, token_hash, created_at, expires_at)"
    " VALUES (:tenant_id, :account_id, :token_hash, :created_at, :expires_at)"
)
_REVOKE = sa.text(
    "UPDATE workbench_session SET revoked_at = :now WHERE token_hash = :token_hash AND revoked_at IS NULL"
)
_REVOKE_ACCOUNT = sa.text(
    "UPDATE workbench_session SET revoked_at = :now WHERE account_id = :account_id AND revoked_at IS NULL"
)
_REVOKE_ACCOUNT_BUT = sa.text(
    "UPDATE workbench_session SET revoked_at = :now"
    " WHERE account_id = :account_id AND revoked_at IS NULL AND id <> :keep"
)
_COUNT_BAD_PASSWORD = sa.text(
    "UPDATE workbench_session SET bad_password_count = :count, revoked_at = :revoked_at WHERE id = :id"
)
_NEW_PASSWORD = sa.text(
    "UPDATE workbench_account SET password_hash = :password_hash, temp_password_expires_at = NULL,"
    " password_updated_at = :now WHERE id = :id"
)
_CLEAR_BAD_PASSWORD = sa.text("UPDATE workbench_session SET bad_password_count = 0 WHERE id = :id")


class SessionsUnavailable(RuntimeError):
    """The database could not be read or written; nothing was changed.

    The message names what was being done, the exception's type and MySQL's
    error number, and never a password, token, digest or MySQL's own words.
    """


@dataclass(frozen=True)
class CurrentSession:
    """A session in force, as `current_session` reads it and a successful `login` makes it.

    The role is the account row's at the read, so a changed role holds at once.
    `crm_user_ref` is the account's own, as stored, None when it is bound to
    no CRM user; it has no default, so no maker can leave it out, and the
    repr does not name it.
    """

    session_id: int
    account_id: int
    tenant_id: int
    username: str
    role: str
    temporary_password: bool
    expires_at: datetime
    crm_user_ref: str | None = field(repr=False)


@dataclass(frozen=True)
class LoginResult:
    """`LOGGED_IN`, `LOCKED_OUT` or `FAILED`; on success the token, for the cookie, and the session.

    Its repr does not name the token.
    """

    outcome: str
    token: str | None = field(default=None, repr=False)
    session: CurrentSession | None = None


@dataclass(frozen=True)
class PasswordChange:
    """What `change_password` did: one of `CHANGED`, `NO_SESSION`, `WRONG_PASSWORD`,
    `WRONG_PASSWORD_REVOKED`, `NEW_PASSWORD_REFUSED` or `NO_PASSWORD`; for
    `NEW_PASSWORD_REFUSED`, auth's reason.
    """

    outcome: str
    problem: str | None = None


# -- the source and the keys ----------------------------------------------------


def normalize_source(raw: object) -> str:
    """The source address as the keys count it.

    A valid IPv4 address in its canonical text; an IPv4-mapped IPv6 address
    as the IPv4 address in it; any other valid IPv6 address as its /64, in
    canonical text with the `/64`. One with a zone and anything else that is
    not an address is kept as it is; anything not a non-empty string is
    `UNKNOWN_SOURCE`. Never raises.
    """
    if not isinstance(raw, str) or not raw:
        return UNKNOWN_SOURCE
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return raw
    if isinstance(address, ipaddress.IPv4Address):
        return str(address)
    if address.scope_id is not None:
        return raw
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ipaddress.IPv6Network((address, IPV6_SOURCE_PREFIX), strict=False))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _lowered(raw: object) -> str:
    return raw.lower() if isinstance(raw, str) else ""


def source_key(source: str) -> str:
    """The SHA-256, in hex, of a normalized source: all the login record keeps of it."""
    return _sha256(source)


def throttle_key(source: str, slug: object, username: object) -> str:
    """The SHA-256, in hex, of the normalized source, the lowercased slug and the lowercased username.

    Joined by newlines, whether or not the slug and username are valid ones;
    anything not text counts as empty.
    """
    return _sha256("\n".join((source, _lowered(slug), _lowered(username))))


def normalize_slug(raw: object) -> str | None:
    """The tenant slug lowercased, or None when it is no valid one (section 4.2). Never raises."""
    if not isinstance(raw, str):
        return None
    slug = raw.lower()
    if SLUG.fullmatch(slug) is None:
        return None
    return slug


# -- moments and transactions ------------------------------------------------------


def moment(at: datetime) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def transaction(what: str, work: Callable[[Connection], object]):
    """`work` in one transaction, run again on a deadlock; any database error as SessionsUnavailable."""
    for attempt in range(1 + DEADLOCK_RETRIES):
        try:
            with tenancy_db.runtime_engine().begin() as connection:
                return work(connection)
        except tenancy_db.InstanceError:
            raise SessionsUnavailable(f"cannot {what}: no usable database is configured") from None
        except sa.exc.SQLAlchemyError as error:
            code = _error_code(error)
            if code == ER_LOCK_DEADLOCK and attempt < DEADLOCK_RETRIES:
                continue
            cause = type(getattr(error, "orig", None) or error).__name__
            raise SessionsUnavailable(f"cannot {what} ({cause}, MySQL error {code})") from None


def _token_hash(token: object) -> str | None:
    """The SHA-256 of a token that is a non-empty string; None for anything else."""
    if not isinstance(token, str) or not token:
        return None
    return auth.session_token_hash(token)


@dataclass(frozen=True)
class _AccountView:
    """The account's columns a session's standing depends on, out of a joined row."""

    temp_password_expires_at: datetime | None
    expires_at: datetime | None
    disabled_at: datetime | None


def account_usable(account, now: datetime) -> bool:
    """Not disabled, and not past its expiry (section 4.2: an expired account is a disabled one)."""
    if account.disabled_at is not None:
        return False
    return account.expires_at is None or account.expires_at > now


def _session_in_force(session, account, tenant_status: str, now: datetime) -> bool:
    """Whether a session still counts at `now`.

    Not revoked and not run out; its account usable and its temporary
    password, if any, not run out -- a session made with one goes with it --;
    its tenant not closed.
    """
    if session.revoked_at is not None or not session.expires_at > now:
        return False
    if not account_usable(account, now):
        return False
    if auth.temp_password_expired(account.temp_password_expires_at, now):
        return False
    return tenant_status != CLOSED


# -- logging in --------------------------------------------------------------------


def _failures(connection: Connection, statement, key: str, now: datetime) -> int:
    return connection.execute(statement, {"key": key, "since": now - LOCKOUT_WINDOW, "now": now}).scalar_one()


def source_locked(connection: Connection, key: str, now: datetime) -> bool:
    """Whether the source key has `SOURCE_FAILURE_LIMIT` failures in the window up to `now`."""
    return _failures(connection, _COUNT_BY_SOURCE, key, now) >= SOURCE_FAILURE_LIMIT


def throttle_locked(connection: Connection, key: str, now: datetime) -> bool:
    """Whether the throttle key has `THROTTLE_FAILURE_LIMIT` failures in the window up to `now`."""
    return _failures(connection, _COUNT_BY_THROTTLE, key, now) >= THROTTLE_FAILURE_LIMIT


def record_attempt(
    connection: Connection,
    *,
    now: datetime,
    throttle_key: str,
    source_key: str,
    outcome: str,
    tenant_id: int | None = None,
    account_id: int | None = None,
) -> None:
    """The one row of workbench_login_attempt a login writes."""
    connection.execute(
        _RECORD,
        {
            "occurred_at": now,
            "throttle_key": throttle_key,
            "source_key": source_key,
            "tenant_id": tenant_id,
            "account_id": account_id,
            "outcome": outcome,
        },
    )


def open_session(connection: Connection, tenant_id: int, account, now: datetime) -> LoginResult:
    """A new session for the account, whose row the caller has locked: 12 hours from `now`, never longer.

    `account` is that locked row, with the account's id, username, role,
    temp_password_expires_at and crm_user_ref: the session's CRM user is the
    row's, not read again.
    """
    issued = auth.new_session()
    expires_at = now + SESSION_LIFETIME
    made = connection.execute(
        _NEW_SESSION,
        {
            "tenant_id": tenant_id,
            "account_id": account.id,
            "token_hash": issued.token_hash,
            "created_at": now,
            "expires_at": expires_at,
        },
    )
    return LoginResult(
        LOGGED_IN,
        token=issued.token,
        session=CurrentSession(
            session_id=made.lastrowid,
            account_id=account.id,
            tenant_id=tenant_id,
            username=account.username,
            role=account.role,
            temporary_password=account.temp_password_expires_at is not None,
            expires_at=expires_at,
            crm_user_ref=account.crm_user_ref,
        ),
    )


def login(*, slug: object, username: object, password: object, source: object, now: datetime) -> LoginResult:
    """Log in to `slug`'s workbench as `username` with `password`, from `source` as given.

    In order: locked out, the attempt is recorded and nothing more is done.
    A slug or username that is no valid one, a tenant unknown or closed, an
    account unknown, or one bound to a CRM user and so without a password,
    cost one dummy digest and are an `unknown_user` naming no account. A found
    account's row stays locked until the transaction commits; a wrong
    password, or a temporary one run out, is a `bad_password`; then a
    disabled or expired account is a `disabled`. Otherwise a session is made
    and the login is a `success`. One row is recorded, whatever happened.
    """
    now = moment(now)
    normalized_source = normalize_source(source)
    keys = {
        "source_key": source_key(normalized_source),
        "throttle_key": throttle_key(normalized_source, slug, username),
    }

    def work(connection: Connection) -> LoginResult:
        def record(outcome: str, tenant_id: int | None = None, account_id: int | None = None) -> None:
            record_attempt(connection, now=now, outcome=outcome, tenant_id=tenant_id, account_id=account_id, **keys)

        if source_locked(connection, keys["source_key"], now) or throttle_locked(connection, keys["throttle_key"], now):
            record(LOCKED)
            return LoginResult(LOCKED_OUT)

        tenant_slug = normalize_slug(slug)
        name = auth.normalize_username(username)
        if tenant_slug is None or name is None:
            auth.dummy_verify(password)
            record(UNKNOWN_USER)
            return LoginResult(FAILED)

        tenant = connection.execute(_TENANT, {"slug": tenant_slug}).first()
        if tenant is None:
            auth.dummy_verify(password)
            record(UNKNOWN_USER)
            return LoginResult(FAILED)
        if tenant.status == CLOSED:
            auth.dummy_verify(password)
            record(UNKNOWN_USER, tenant.id)
            return LoginResult(FAILED)

        account = connection.execute(_LOCK_ACCOUNT, {"tenant_id": tenant.id, "username": name}).first()
        if account is None or account.password_hash is None:
            # Bound to a CRM user: no password to check, as for no account at all (L-8).
            auth.dummy_verify(password)
            record(UNKNOWN_USER, tenant.id)
            return LoginResult(FAILED)
        if not auth.password_accepted(password, account.password_hash, account.temp_password_expires_at, now):
            record(BAD_PASSWORD, tenant.id, account.id)
            return LoginResult(FAILED)
        if not account_usable(account, now):
            record(DISABLED, tenant.id, account.id)
            return LoginResult(FAILED)

        result = open_session(connection, tenant.id, account, now)
        record(SUCCESS, tenant.id, account.id)
        return result

    return transaction("log in", work)


# -- sessions ----------------------------------------------------------------------


def current_session(token: object, now: datetime) -> CurrentSession | None:
    """The session `token` stands for at `now`, or None when it stands for none in force.

    None for a token that is not a non-empty string, unknown, revoked or run
    out; for an account disabled or expired, or whose temporary password has
    run out; for a closed tenant. Never raises for the token.
    """
    now = moment(now)
    token_hash = _token_hash(token)
    if token_hash is None:
        return None

    def work(connection: Connection) -> CurrentSession | None:
        row = connection.execute(_CURRENT, {"token_hash": token_hash}).first()
        if row is None:
            return None
        account = _AccountView(row.temp_password_expires_at, row.account_expires_at, row.disabled_at)
        if not _session_in_force(row, account, row.tenant_status, now):
            return None
        return CurrentSession(
            session_id=row.id,
            account_id=row.account_id,
            tenant_id=row.tenant_id,
            username=row.username,
            role=row.role,
            temporary_password=row.temp_password_expires_at is not None,
            expires_at=row.expires_at,
            crm_user_ref=row.crm_user_ref,
        )

    return transaction("read the session", work)


def logout(token: object, now: datetime) -> bool:
    """Revoke the session `token` stands for; whether one not yet revoked was.

    A session already revoked keeps the moment it was revoked at. A token that
    is not a non-empty string revokes nothing.
    """
    now = moment(now)
    token_hash = _token_hash(token)
    if token_hash is None:
        return False

    def work(connection: Connection) -> bool:
        return connection.execute(_REVOKE, {"now": now, "token_hash": token_hash}).rowcount > 0

    return transaction("log out", work)


def revoke_account_sessions(
    connection: Connection, account_id: int, now: datetime, *, keep_session_id: int | None = None
) -> int:
    """Revoke every session of the account not yet revoked, but `keep_session_id`'s; how many were.

    On the caller's Connection, in the caller's transaction: neither commits
    nor rolls back. A session already revoked keeps the moment it was revoked at.
    """
    now = moment(now)
    if keep_session_id is None:
        result = connection.execute(_REVOKE_ACCOUNT, {"now": now, "account_id": account_id})
    else:
        result = connection.execute(
            _REVOKE_ACCOUNT_BUT, {"now": now, "account_id": account_id, "keep": keep_session_id}
        )
    return result.rowcount


# -- changing one's password -----------------------------------------------------------


def change_password(token: object, current_password: object, new_password: object, now: datetime) -> PasswordChange:
    """Change the password of the account whose session `token` is, giving its current one.

    The account's row is locked first, and then the session is checked to be
    still in force; one that is not is `NO_SESSION`. An account bound to a
    CRM user, which has no password, is `NO_PASSWORD`, nothing changed and
    nothing counted against the session. A wrong current password
    counts against the session, and the fifth revokes it. A right one, then
    a new password auth refuses, is `NEW_PASSWORD_REFUSED` with the reason.
    Otherwise the new digest is written, the password is no longer a
    temporary one, the session's count of wrong passwords is cleared, and
    every other session of the account is revoked; this one is kept.
    """
    now = moment(now)
    token_hash = _token_hash(token)
    if token_hash is None:
        return PasswordChange(NO_SESSION)

    def work(connection: Connection) -> PasswordChange:
        found = connection.execute(_SESSION, {"token_hash": token_hash}).first()
        if found is None:
            return PasswordChange(NO_SESSION)
        account = connection.execute(_LOCK_ACCOUNT_BY_ID, {"id": found.account_id}).one()
        session = connection.execute(_LOCK_SESSION, {"id": found.id}).one()
        tenant_status = connection.execute(_TENANT_STATUS_LOCKED, {"id": session.tenant_id}).scalar_one()
        if not _session_in_force(session, account, tenant_status, now):
            return PasswordChange(NO_SESSION)
        if account.password_hash is None:
            # Bound to a CRM user: there is no password to change, and asking is no wrong one (6.2 step 6).
            return PasswordChange(NO_PASSWORD)

        if not auth.verify_password(current_password, account.password_hash):
            count = session.bad_password_count + 1
            revoked = count >= CHANGE_PASSWORD_FAILURE_LIMIT
            connection.execute(
                _COUNT_BAD_PASSWORD, {"count": count, "revoked_at": now if revoked else None, "id": session.id}
            )
            return PasswordChange(WRONG_PASSWORD_REVOKED if revoked else WRONG_PASSWORD)

        problem = auth.password_problem(new_password, account.username)
        if problem is not None:
            return PasswordChange(NEW_PASSWORD_REFUSED, problem)

        connection.execute(
            _NEW_PASSWORD, {"password_hash": auth.hash_password(new_password), "now": now, "id": account.id}
        )
        connection.execute(_CLEAR_BAD_PASSWORD, {"id": session.id})
        revoke_account_sessions(connection, account.id, now, keep_session_id=session.id)
        return PasswordChange(CHANGED)

    return transaction("change the password", work)
