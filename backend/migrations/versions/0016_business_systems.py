"""Business systems: the integrations, their keys and capabilities, and every write.

DESIGN_INTEGRATION.md section 4 and section 15.1, column for column: four new
tables, and two columns and one CHECK on `channel`.

- `integration`: one per tenant and kind (I-1), its public id unique and
  case-sensitive; disabled at first; the last good manifest and its moment
  both there or both empty.
- `integration_key`: one per integration, direction and version; a revoked key
  has no ciphertext left, and every other one has its ciphertext.
- `integration_capability`: one per integration and name, off at first; one
  that is on keeps the risk it was opened at and whether it needed the
  customer (I-3), and is not suspended.
- `business_action`: one row per write (section 7), its `invocation_id`
  unique and case-sensitive; one never sent (`draft`, `cancelled`, `expired`)
  has no `sent_at`, and every other one has.
- `channel.identity_key_enc` and `identity_key_previous_enc`, empty: only a web
  chat channel may have them, and a previous key only beside a current one.

Every moment is DATETIME(3), every key and foreign key column BIGINT UNSIGNED,
every foreign key RESTRICT; "case-sensitive" is `utf8mb4_bin`. A column the
design does not call empty is NOT NULL, and one it gives no default has none.
Only the three indexes of section 15.1 are written: the foreign keys that no
unique key or index begins with get one MySQL makes of its own.

The code from before this migration reads and writes no new table, and names
the columns it writes to `channel`, so it runs on as it did while an upgrade
goes on, and after.

Each table is one CREATE TABLE, built in this order and skipped once
information_schema shows it. The channel's change is one ALTER, which MySQL
makes all or nothing, skipped once `identity_key_enc` is there. Run again
after failing part way, it carries on. A failing step raises
`BusinessSystemsMigrationError` naming the step, the exception's type and
MySQL's error number, and nothing else, as 0015 does: the deployment log is
public.

Downgrading refuses, raising `BusinessSystemsDowngradeRefused` before any DDL,
while an integration is in the table or a channel has an identity key: the
tables before have no place for them, and nothing is deleted for anyone. The
refusal names each by its id in this database, and nothing else. Otherwise it
takes the channel's change back in one ALTER and drops the four tables, each
skipped once gone, as safely run again; every table is then as 0015 made it.
An integration is what any row of the other three tables hangs from, so none
of them has rows by then.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-27
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
# The same as every `_enc` column already there.
SECRET = "VARBINARY(2048)"
CASE_SENSITIVE = "CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"

CHANNEL = "channel"
INTEGRATION = "integration"
KEY = "integration_key"
CAPABILITY = "integration_capability"
ACTION = "business_action"
IDENTITY_KEY = "identity_key_enc"
IDENTITY_COLUMNS = (IDENTITY_KEY, "identity_key_previous_enc")
IDENTITY_CHECK = f"ck_{CHANNEL}_identity_keys"
WEBCHAT = "webchat"

# In app/tenancy/models.py's order.
ON_OFF = ("active", "disabled")
DIRECTIONS = ("outbound", "inbound")
KEY_STATUSES = ("next", "current", "previous", "revoked")
RISKS = ("read", "write_low", "write_confirm")
WRITE_RISKS = ("write_low", "write_confirm")
ACTION_STATUSES = (
    "draft",
    "sending",
    "unknown",
    "pending",
    "done",
    "failed",
    "approved",
    "rejected",
    "lapsed",
    "cancelled",
    "expired",
)
# Never sent (section 7.2).
UNSENT = ("draft", "cancelled", "expired")


def _named(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _fk(column: str, target: str, table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_{column} FOREIGN KEY ({column})"
        f" REFERENCES {target} (id) ON DELETE RESTRICT"
    )


# In the order they are built; dropped in the reverse.
CREATE_TABLES = {
    INTEGRATION: f"""
CREATE TABLE {INTEGRATION} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    public_id VARCHAR(32) {CASE_SENSITIVE} NOT NULL,
    kind VARCHAR(16) NOT NULL,
    name VARCHAR(128) NOT NULL,
    base_url VARCHAR(512) NOT NULL,
    tenant_ref VARCHAR(64) {CASE_SENSITIVE} NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'disabled',
    manifest JSON NULL,
    manifest_at DATETIME(3) NULL,
    checked_at DATETIME(3) NULL,
    check_error VARCHAR(64) NULL,
    created_at DATETIME(3) NOT NULL,
    updated_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{INTEGRATION}_public_id UNIQUE (public_id),
    CONSTRAINT uq_{INTEGRATION}_tenant_id_kind UNIQUE (tenant_id, kind),
    {_fk("tenant_id", "tenant", INTEGRATION)},
    CONSTRAINT ck_{INTEGRATION}_status CHECK (status IN ({_named(ON_OFF)})),
    CONSTRAINT ck_{INTEGRATION}_manifest CHECK ((manifest IS NULL) = (manifest_at IS NULL))
) {TABLE_OPTIONS}
""",
    KEY: f"""
CREATE TABLE {KEY} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    integration_id BIGINT UNSIGNED NOT NULL,
    direction VARCHAR(16) NOT NULL,
    key_version INT UNSIGNED NOT NULL,
    secret_enc {SECRET} NULL,
    status VARCHAR(16) NOT NULL,
    created_at DATETIME(3) NOT NULL,
    updated_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{KEY}_integration_id_direction_key_version UNIQUE (integration_id, direction, key_version),
    {_fk("integration_id", INTEGRATION, KEY)},
    CONSTRAINT ck_{KEY}_direction CHECK (direction IN ({_named(DIRECTIONS)})),
    CONSTRAINT ck_{KEY}_status CHECK (status IN ({_named(KEY_STATUSES)})),
    CONSTRAINT ck_{KEY}_secret_enc CHECK ((status = 'revoked') = (secret_enc IS NULL))
) {TABLE_OPTIONS}
""",
    CAPABILITY: f"""
CREATE TABLE {CAPABILITY} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    integration_id BIGINT UNSIGNED NOT NULL,
    name VARCHAR(48) NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT 0,
    tightened BOOLEAN NOT NULL DEFAULT 0,
    opened_risk VARCHAR(16) NULL,
    opened_requires_customer BOOLEAN NULL,
    suspended_at DATETIME(3) NULL,
    created_at DATETIME(3) NOT NULL,
    updated_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{CAPABILITY}_integration_id_name UNIQUE (integration_id, name),
    {_fk("integration_id", INTEGRATION, CAPABILITY)},
    CONSTRAINT ck_{CAPABILITY}_opened_risk CHECK (opened_risk IN ({_named(RISKS)})),
    CONSTRAINT ck_{CAPABILITY}_enabled CHECK (
        enabled = 0 OR (opened_risk IS NOT NULL AND opened_requires_customer IS NOT NULL AND suspended_at IS NULL)
    )
) {TABLE_OPTIONS}
""",
    ACTION: f"""
CREATE TABLE {ACTION} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    integration_id BIGINT UNSIGNED NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL,
    conversation_id CHAR(36) NOT NULL,
    customer_ref VARCHAR(64) NOT NULL,
    subject VARCHAR(128) {CASE_SENSITIVE} NULL,
    capability VARCHAR(48) NOT NULL,
    risk VARCHAR(16) NOT NULL,
    invocation_id VARCHAR(36) {CASE_SENSITIVE} NOT NULL,
    status VARCHAR(16) NOT NULL,
    input JSON NULL,
    preview_token VARCHAR(512) {CASE_SENSITIVE} NULL,
    summary VARCHAR(500) NOT NULL,
    pending_id VARCHAR(128) {CASE_SENSITIVE} NULL,
    result_text VARCHAR(1000) NULL,
    error_code VARCHAR(32) NULL,
    callback_id VARCHAR(64) {CASE_SENSITIVE} NULL,
    created_at DATETIME(3) NOT NULL,
    updated_at DATETIME(3) NOT NULL,
    expires_at DATETIME(3) NOT NULL,
    sent_at DATETIME(3) NULL,
    finished_at DATETIME(3) NULL,
    seen_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{ACTION}_invocation_id UNIQUE (invocation_id),
    INDEX idx_{ACTION}_conversation_id_id (conversation_id, id),
    INDEX idx_{ACTION}_channel_id_subject_id (channel_id, subject, id),
    INDEX idx_{ACTION}_tenant_id_created_at (tenant_id, created_at),
    {_fk("tenant_id", "tenant", ACTION)},
    {_fk("integration_id", INTEGRATION, ACTION)},
    {_fk("channel_id", CHANNEL, ACTION)},
    CONSTRAINT ck_{ACTION}_risk CHECK (risk IN ({_named(WRITE_RISKS)})),
    CONSTRAINT ck_{ACTION}_status CHECK (status IN ({_named(ACTION_STATUSES)})),
    CONSTRAINT ck_{ACTION}_sent_at CHECK ((status IN ({_named(UNSENT)})) = (sent_at IS NULL))
) {TABLE_OPTIONS}
""",
}

IDENTITY_KEYS = (
    f"(kind = '{WEBCHAT}' OR (identity_key_enc IS NULL AND identity_key_previous_enc IS NULL))"
    " AND (identity_key_previous_enc IS NULL OR identity_key_enc IS NOT NULL)"
)


class BusinessSystemsMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class BusinessSystemsDowngradeRefused(BusinessSystemsMigrationError):
    """Downgrading would leave rows the tables before have no place for; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise BusinessSystemsMigrationError(
            f"migration 0016 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _has_table(table: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.TABLES"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table",
            table=table,
        ).scalar()
    )


def _has_identity_key() -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
            table=CHANNEL,
            column=IDENTITY_KEY,
        ).scalar()
    )


def _ids(sql: str) -> list[int]:
    return [row[0] for row in _execute(sql)]


def upgrade() -> None:
    for table, create in CREATE_TABLES.items():
        with _step(f"create table {table}"):
            if not _has_table(table):
                _execute(create)
    with _step(f"add the identity keys to {CHANNEL}"):
        if _has_identity_key():
            return
        clauses = [
            *(f"ADD COLUMN {column} {SECRET} NULL" for column in IDENTITY_COLUMNS),
            f"ADD CONSTRAINT {IDENTITY_CHECK} CHECK ({IDENTITY_KEYS})",
        ]
        _execute(f"ALTER TABLE {CHANNEL} " + ", ".join(clauses))


def downgrade() -> None:
    with _step(f"look for {INTEGRATION} rows and identity keys"):
        integrations = _ids(f"SELECT id FROM {INTEGRATION} ORDER BY id") if _has_table(INTEGRATION) else []
        channels = (
            _ids(
                f"SELECT id FROM {CHANNEL}"
                f" WHERE {' OR '.join(f'{column} IS NOT NULL' for column in IDENTITY_COLUMNS)} ORDER BY id"
            )
            if _has_identity_key()
            else []
        )
    if integrations or channels:
        found = []
        if integrations:
            found.append(f"{INTEGRATION} id(s) {', '.join(map(str, integrations))} are still there")
        if channels:
            found.append(f"{CHANNEL} id(s) {', '.join(map(str, channels))} still have an identity key")
        raise BusinessSystemsDowngradeRefused(
            "migration 0016 will not downgrade, and changed nothing: "
            + "; ".join(found)
            + ", and the tables before have no place for them"
        )
    with _step(f"take the identity keys out of {CHANNEL}"):
        if _has_identity_key():
            # The CHECK naming the columns goes before them, in the same statement.
            clauses = [f"DROP CHECK {IDENTITY_CHECK}", *(f"DROP COLUMN {column}" for column in IDENTITY_COLUMNS)]
            _execute(f"ALTER TABLE {CHANNEL} " + ", ".join(clauses))
    for table in reversed(CREATE_TABLES):
        with _step(f"drop table {table}"):
            if _has_table(table):
                _execute(f"DROP TABLE {table}")
