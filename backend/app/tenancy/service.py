"""Configuring tenants: what Acuven staff do, one function per operation (CHAT-TASK-009).

DESIGN.md section 5.4 and SCHEMA_PHASE0.md sections 2 and 3. The operator
commands (CHAT-010), the Demo tenant's migration (011), the onboarding script
(024) and, later, the customers' own back office all call these, and keep no
rules of their own. This module is the common part -- the actor, the one
refusal, the config_change record -- with the tenant, the Meta App and the
re-encryption of the credentials; the bots and channels are CHAT-027's, built
on the same common part.

Every write runs on the caller's Connection, in the caller's transaction, and
neither commits nor rolls back: the change and its config_change record are
kept or dropped together. A row about to change is read under a row lock
(SELECT ... FOR UPDATE) in the same operation, so what it is compared with is
the row as it is now, not a snapshot the caller's transaction took earlier.
config_change is only ever inserted into.

A value that fails its check, or a rule broken, raises `Refused` (or one of its
subclasses) before anything is written, naming what is wrong. The vault's own
errors -- no key configured, a value no key opens -- are not refusals and pass
through as they are.

A credential arrives as a plaintext argument, goes to the vault, and only its
ciphertext is written. No record, message or return value here carries one: in
config_change an encrypted column is only ever the string "changed".
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.services.clock import sql_timestamp
from app.tenancy import db, vault
from app.tenancy.models import (
    HANDOVERS,
    TENANT_KINDS,
    TENANT_STATUSES,
    ChatbotInstance,
    ConfigChange,
    MetaApp,
    Tenant,
)

TENANT = Tenant.__table__
META_APP = MetaApp.__table__
CONFIG_CHANGE = ConfigChange.__table__
INSTANCE_TABLE = ChatbotInstance.__tablename__
# The instance record's one row (its CHECK allows no other), which re-encrypting
# is recorded against: the credentials it moves belong to the whole instance.
INSTANCE_ROW = 1

ACTOR_CHARS = CONFIG_CHANGE.c.actor.type.length
SLUG_CHARS = TENANT.c.slug.type.length
TENANT_NAME_CHARS = TENANT.c.name.type.length
APP_ID_CHARS = META_APP.c.app_id.type.length
APP_NAME_CHARS = META_APP.c.name.type.length
DEFAULT_RETENTION_MONTHS = 12
# What SMALLINT UNSIGNED holds; no tighter limit is set here.
MAX_RETENTION_MONTHS = 65535
# A new tenant's status: always this, never an argument.
ACTIVE = "active"
# The tenant kind that only the demo instance may have, and that instance's name.
DEMO = "demo"
DEFAULT_RECENT = 50
MAX_RECENT = 500
# What an encrypted column records in `changes`, in place of any value.
CHANGED = "changed"
ER_DUP_ENTRY = 1062

# ASCII only: `[a-z0-9]` rather than `\w` or `\d`, which take other scripts' letters and digits.
SLUG = re.compile(rf"[a-z0-9][a-z0-9-]{{0,{SLUG_CHARS - 1}}}")
APP_ID = re.compile(rf"[0-9]{{1,{APP_ID_CHARS}}}")
# Control, format (zero-width and the like) and lone surrogates.
REFUSED_CATEGORIES = ("Cc", "Cf", "Cs")


class Refused(Exception):
    """The operation was refused and nothing was written; the message names what is wrong."""


class NotFound(Refused):
    """No row has the slug or app_id given."""


class AlreadyExists(Refused):
    """A row already has the slug or app_id given."""


@dataclass(frozen=True)
class Outcome:
    """What a write did: the row's primary key, and whether it changed (and so was recorded)."""

    id: int
    changed: bool


@dataclass(frozen=True)
class Reencrypted:
    """For each `table.column`, rows re-encrypted and rows already on the current key."""

    columns: dict[str, vault.Tally]
    changed: bool


@dataclass
class KeyCount:
    """One column's rows by the key that opens them; `unreadable`: neither configured key does."""

    current: int = 0
    previous: int = 0
    unreadable: int = 0


@dataclass(frozen=True)
class TenantView:
    id: int
    slug: str
    name: str
    kind: str
    status: str
    default_handover: str
    retention_months: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MetaAppView:
    """A Meta App without its credentials: only whether each one is there."""

    id: int
    app_id: str
    name: str
    has_app_secret: bool
    has_verify_token: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ChangeView:
    id: int
    tenant_id: int | None
    actor: str
    action: str
    target_type: str
    target_id: int
    changes: dict[str, Any]
    created_at: datetime


# --- checks, without a database


def check_actor(actor: object) -> str:
    """Who is making the change, without surrounding whitespace."""
    if not isinstance(actor, str) or not actor.strip():
        raise Refused("the actor is required: say who is making this change")
    actor = actor.strip()
    if len(actor) > ACTOR_CHARS:
        raise Refused(f"the actor is at most {ACTOR_CHARS} characters; this one is {len(actor)}")
    return actor


def check_slug(slug: object) -> str:
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise Refused(
            f"the slug must be 1 to {SLUG_CHARS} lowercase letters, digits and hyphens, "
            f"starting with a letter or a digit; got {slug!r}"
        )
    return slug


def check_name(name: object, what: str, limit: int) -> str:
    """`name` without surrounding whitespace, which is what is stored."""
    if not isinstance(name, str):
        raise Refused(f"the {what} must be text")
    name = name.strip()
    if not 1 <= len(name) <= limit:
        raise Refused(
            f"the {what} must be 1 to {limit} characters without surrounding whitespace; "
            f"it is {len(name)}"
        )
    return name


def check_choice(value: object, choices: tuple[str, ...], what: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise Refused(f"the {what} must be one of {', '.join(choices)}; got {value!r}")
    return value


def check_retention_months(months: object) -> int:
    # bool is an int to Python, and True is not a number of months.
    whole = isinstance(months, int) and not isinstance(months, bool)
    if not whole or not 1 <= months <= MAX_RETENTION_MONTHS:
        raise Refused(
            f"the retention must be a whole number of months from 1 to {MAX_RETENTION_MONTHS}; "
            f"got {months!r}"
        )
    return months


def check_app_id(app_id: object) -> str:
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id):
        raise Refused(f"a Meta app_id is 1 to {APP_ID_CHARS} digits; got {app_id!r}")
    return app_id


def check_credential(value: object, what: str) -> str:
    """A credential the vault will take. The messages never quote it."""
    if not isinstance(value, str):
        raise Refused(f"the {what} must be text")
    if not value:
        raise Refused(f"the {what} cannot be empty")
    for char in value:
        if char.isspace():
            raise Refused(f"the {what} cannot contain whitespace")
        if unicodedata.category(char) in REFUSED_CATEGORIES:
            raise Refused(f"the {what} cannot contain control or invisible characters")
    size = len(value.encode("utf-8"))
    if size > vault.MAX_PLAINTEXT_BYTES:
        raise Refused(
            f"the {what} is at most {vault.MAX_PLAINTEXT_BYTES} bytes in UTF-8; this one is {size}"
        )
    return value


def check_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RECENT:
        raise Refused(f"the number of changes to list must be 1 to {MAX_RECENT}; got {limit!r}")
    return limit


# --- writing


def _is_encrypted(column: str) -> bool:
    return column.endswith(vault.ENC_SUFFIX)


def _created(values: dict[str, Any]) -> dict[str, Any]:
    """`changes` for a new row: every column this operation wrote, from nothing."""
    return {
        column: CHANGED if _is_encrypted(column) else {"from": None, "to": value}
        for column, value in values.items()
    }


def _differences(row: sa.Row, values: dict[str, Any]) -> dict[str, Any]:
    """`changes` for the columns of `values` whose value is not what `row` has."""
    current = row._mapping
    return {
        column: {"from": current[column], "to": value}
        for column, value in values.items()
        if current[column] != value
    }


def _record(
    connection: Connection,
    *,
    actor: str,
    action: str,
    target_type: str,
    target_id: int,
    tenant_id: int | None,
    changes: dict[str, Any],
    at: str,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            changes=changes,
            created_at=at,
        )
    )


def _insert(connection: Connection, table: sa.Table, values: dict[str, Any], unique: str, taken: str) -> int:
    """The new row's id; AlreadyExists, saying `taken`, when `unique` refuses it."""
    try:
        return connection.execute(table.insert().values(**values)).inserted_primary_key[0]
    except sa.exc.IntegrityError as error:
        # MySQL's message quotes the duplicate and the statement would carry
        # every value: neither is passed on, so `from None`.
        if error.orig.args[:1] == (ER_DUP_ENTRY,) and unique in str(error.orig):
            raise AlreadyExists(taken) from None
        raise


def _seal(plaintext: str, column: sa.Column) -> bytes:
    return vault.encrypt(plaintext, table=column.table.name, column=column.name)


def _lock_tenant(connection: Connection, slug: str) -> sa.Row:
    row = connection.execute(sa.select(TENANT).where(TENANT.c.slug == slug).with_for_update()).first()
    if row is None:
        raise NotFound(f"no tenant has the slug {slug!r}")
    return row


def _lock_meta_app(connection: Connection, app_id: str) -> int:
    found = connection.execute(
        sa.select(META_APP.c.id).where(META_APP.c.app_id == app_id).with_for_update()
    ).scalar()
    if found is None:
        raise NotFound(f"no Meta App has the app_id {app_id!r}")
    return found


def _require_demo_instance(connection: Connection) -> None:
    """The database's own instance record says demo; the process's CHATBOT_ENV is not asked."""
    recorded = db.recorded_env(connection) if db.has_instance_table(connection) else None
    if recorded != DEMO:
        where = (
            f"this database has no {INSTANCE_TABLE} record" if recorded is None
            else f"this database is the {recorded} instance's"
        )
        raise Refused(f"a {DEMO} tenant can only be created in the {DEMO} instance; {where}")


def create_tenant(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    name: str,
    kind: str,
    default_handover: str,
    retention_months: int = DEFAULT_RETENTION_MONTHS,
) -> Outcome:
    """A new tenant, always active. Every column is written here, none left to its default."""
    actor = check_actor(actor)
    values = {
        "slug": check_slug(slug),
        "name": check_name(name, "tenant name", TENANT_NAME_CHARS),
        "kind": check_choice(kind, TENANT_KINDS, "tenant kind"),
        "status": ACTIVE,
        "default_handover": check_choice(default_handover, HANDOVERS, "default handover"),
        "retention_months": check_retention_months(retention_months),
    }
    if values["kind"] == DEMO:
        _require_demo_instance(connection)
    at = sql_timestamp()
    tenant_id = _insert(
        connection,
        TENANT,
        {**values, "created_at": at, "updated_at": at},
        "uq_tenant_slug",
        f"a tenant with the slug {slug!r} already exists",
    )
    _record(
        connection,
        actor=actor,
        action="tenant.create",
        target_type=TENANT.name,
        target_id=tenant_id,
        tenant_id=tenant_id,
        changes=_created(values),
        at=at,
    )
    return Outcome(tenant_id, True)


def _change_tenant(connection: Connection, actor: str, slug: str, operation: str, values: dict[str, Any]) -> Outcome:
    row = _lock_tenant(connection, slug)
    changes = _differences(row, values)
    if not changes:
        return Outcome(row.id, False)
    at = sql_timestamp()
    connection.execute(
        TENANT.update()
        .where(TENANT.c.id == row.id)
        .values(**{column: values[column] for column in changes}, updated_at=at)
    )
    _record(
        connection,
        actor=actor,
        action=f"{TENANT.name}.{operation}",
        target_type=TENANT.name,
        target_id=row.id,
        tenant_id=row.id,
        changes=changes,
        at=at,
    )
    return Outcome(row.id, True)


def set_tenant_status(connection: Connection, *, actor: str, slug: str, status: str) -> Outcome:
    """Any of the three statuses from any other. What a status does at run time is not decided here."""
    actor = check_actor(actor)
    values = {"status": check_choice(status, TENANT_STATUSES, "tenant status")}
    return _change_tenant(connection, actor, check_slug(slug), "set_status", values)


def set_tenant_default_handover(
    connection: Connection, *, actor: str, slug: str, default_handover: str
) -> Outcome:
    actor = check_actor(actor)
    values = {"default_handover": check_choice(default_handover, HANDOVERS, "default handover")}
    return _change_tenant(connection, actor, check_slug(slug), "set_default_handover", values)


def set_tenant_retention_months(
    connection: Connection, *, actor: str, slug: str, retention_months: int
) -> Outcome:
    actor = check_actor(actor)
    values = {"retention_months": check_retention_months(retention_months)}
    return _change_tenant(connection, actor, check_slug(slug), "set_retention_months", values)


def create_meta_app(
    connection: Connection, *, actor: str, app_id: str, name: str, app_secret: str, verify_token: str
) -> Outcome:
    """A new Meta App, its two credentials encrypted by the vault."""
    actor = check_actor(actor)
    app_id = check_app_id(app_id)
    name = check_name(name, "Meta App name", APP_NAME_CHARS)
    app_secret = check_credential(app_secret, "app secret")
    verify_token = check_credential(verify_token, "verify token")
    values = {
        "app_id": app_id,
        "name": name,
        "app_secret_enc": _seal(app_secret, META_APP.c.app_secret_enc),
        "verify_token_enc": _seal(verify_token, META_APP.c.verify_token_enc),
    }
    at = sql_timestamp()
    app = _insert(
        connection,
        META_APP,
        {**values, "created_at": at, "updated_at": at},
        "uq_meta_app_app_id",
        f"a Meta App with the app_id {app_id!r} already exists",
    )
    _record(
        connection,
        actor=actor,
        action="meta_app.create",
        target_type=META_APP.name,
        target_id=app,
        tenant_id=None,
        changes=_created(values),
        at=at,
    )
    return Outcome(app, True)


def _replace_credential(
    connection: Connection, actor: str, app_id: str, column: sa.Column, plaintext: str, operation: str
) -> Outcome:
    """Always a change: the old value is not decrypted to compare."""
    app = _lock_meta_app(connection, app_id)
    sealed = _seal(plaintext, column)
    at = sql_timestamp()
    connection.execute(
        META_APP.update().where(META_APP.c.id == app).values(**{column.name: sealed}, updated_at=at)
    )
    _record(
        connection,
        actor=actor,
        action=f"{META_APP.name}.{operation}",
        target_type=META_APP.name,
        target_id=app,
        tenant_id=None,
        changes={column.name: CHANGED},
        at=at,
    )
    return Outcome(app, True)


def set_meta_app_secret(connection: Connection, *, actor: str, app_id: str, app_secret: str) -> Outcome:
    actor = check_actor(actor)
    app_id = check_app_id(app_id)
    app_secret = check_credential(app_secret, "app secret")
    return _replace_credential(
        connection, actor, app_id, META_APP.c.app_secret_enc, app_secret, "set_app_secret"
    )


def set_meta_app_verify_token(
    connection: Connection, *, actor: str, app_id: str, verify_token: str
) -> Outcome:
    actor = check_actor(actor)
    app_id = check_app_id(app_id)
    verify_token = check_credential(verify_token, "verify token")
    return _replace_credential(
        connection, actor, app_id, META_APP.c.verify_token_enc, verify_token, "set_verify_token"
    )


def reencrypt_credentials(connection: Connection, *, actor: str) -> Reencrypted:
    """Every credential the previous key opens, moved onto the current one (`vault.reencrypt`).

    Refused unless a previous key is configured: without one there is nothing
    to move, and a run would report every row current -- exactly what a
    finished rotation reports, when in fact the new setting never reached the
    process. Recorded once, against the instance, listing only the columns
    that had rows re-encrypted; how many is returned, not recorded.
    """
    actor = check_actor(actor)
    if not vault.previous_key_configured():
        raise Refused(
            f"{vault.PREVIOUS_KEY_VAR} is not set in this process: set it to the old key and "
            "recreate the container so the process reads it, then re-encrypt"
        )
    report = vault.reencrypt(connection)
    changes = {name: CHANGED for name, tally in report.items() if tally.reencrypted}
    if changes:
        _record(
            connection,
            actor=actor,
            action=f"{INSTANCE_TABLE}.reencrypt",
            target_type=INSTANCE_TABLE,
            target_id=INSTANCE_ROW,
            tenant_id=None,
            changes=changes,
            at=sql_timestamp(),
        )
    return Reencrypted(report, bool(changes))


# --- reading


def check_credentials(connection: Connection) -> dict[str, KeyCount]:
    """For each `table.column`, how many rows each configured key opens. Reads only."""
    # Asked first, so a missing key is said even when there are no rows to open.
    vault.load_keys()
    report: dict[str, KeyCount] = {}
    for column in vault.encrypted_columns():
        table = column.table.name
        count = report[f"{table}.{column.name}"] = KeyCount()
        for data in connection.execute(sa.select(column).where(column.is_not(None))).scalars():
            try:
                opened = vault.decrypt(data, table=table, column=column.name)
            except vault.CannotDecrypt:
                count.unreadable += 1
                continue
            if opened.key == vault.CURRENT:
                count.current += 1
            else:
                count.previous += 1
    return report


def list_tenants(connection: Connection) -> list[TenantView]:
    rows = connection.execute(sa.select(TENANT).order_by(TENANT.c.id))
    return [TenantView(**row._mapping) for row in rows]


def get_tenant(connection: Connection, slug: str) -> TenantView:
    slug = check_slug(slug)
    row = connection.execute(sa.select(TENANT).where(TENANT.c.slug == slug)).first()
    if row is None:
        raise NotFound(f"no tenant has the slug {slug!r}")
    return TenantView(**row._mapping)


def _present(column: sa.Column) -> sa.ColumnElement[bool]:
    """Whether `column` holds anything, without reading what."""
    return sa.func.coalesce(sa.func.length(column), 0) > 0


def list_meta_apps(connection: Connection) -> list[MetaAppView]:
    rows = connection.execute(
        sa.select(
            META_APP.c.id,
            META_APP.c.app_id,
            META_APP.c.name,
            _present(META_APP.c.app_secret_enc).label("has_app_secret"),
            _present(META_APP.c.verify_token_enc).label("has_verify_token"),
            META_APP.c.created_at,
            META_APP.c.updated_at,
        ).order_by(META_APP.c.id)
    )
    views = []
    for row in rows:
        found = dict(row._mapping)
        # MySQL answers a comparison with 1 or 0.
        found["has_app_secret"] = bool(found["has_app_secret"])
        found["has_verify_token"] = bool(found["has_verify_token"])
        views.append(MetaAppView(**found))
    return views


def recent_changes(
    connection: Connection, *, slug: str | None = None, limit: int = DEFAULT_RECENT
) -> list[ChangeView]:
    """The newest changes first: the tenant's with `slug`, or with none those of no tenant."""
    limit = check_limit(limit)
    query = sa.select(CONFIG_CHANGE)
    if slug is None:
        query = query.where(CONFIG_CHANGE.c.tenant_id.is_(None))
    else:
        tenant = get_tenant(connection, slug)
        query = query.where(CONFIG_CHANGE.c.tenant_id == tenant.id)
    rows = connection.execute(query.order_by(CONFIG_CHANGE.c.id.desc()).limit(limit))
    return [ChangeView(**row._mapping) for row in rows]
