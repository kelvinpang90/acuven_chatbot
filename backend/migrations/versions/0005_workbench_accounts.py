"""Workbench accounts: the account, its sessions, the login record and the notices.

DESIGN_WORKBENCH.md sections 5.1, 5.2, 5.3 and 5.10, task W-01. Four new
tables and nothing else: no table already there is touched, so the container
from before this migration runs on as it did. The notice table comes without
its two columns pointing at a conversation and a group; W-04 adds them with the
tables they point at.

Each table is written out as one CREATE TABLE rather than built from
`app/tenancy/models.py`, for 0004's reasons: the models move on with later
migrations, and one statement lets the foreign keys use the indexes written
beside them. tests/test_tenancy_db.py compares the two.

`created_at` and the other moments have no database default: the writer gives
them, by the rule in `services/clock.py`. That a session's or a notice's tenant
is its account's tenant is the writer's to keep; nothing here checks.

Run again after failing part way, it carries on: a table information_schema
already shows is not built again. A failing step raises
`WorkbenchMigrationError` naming the step, the exception's type and MySQL's
error number, and nothing else, as 0004 does.

Downgrading drops the four tables and nothing else. The accounts go with them,
so it is for CI and development databases only.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def _fk(column: str, target: str, table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_{column} FOREIGN KEY ({column})"
        f" REFERENCES {target} (id) ON DELETE RESTRICT"
    )


ACCOUNT = "workbench_account"
SESSION = "workbench_session"
LOGIN_ATTEMPT = "workbench_login_attempt"
NOTICE = "workbench_notice"

# In the order they are built; dropped in the reverse.
CREATE_TABLES = {
    ACCOUNT: f"""
CREATE TABLE {ACCOUNT} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    username VARCHAR(32) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    temp_password_expires_at DATETIME(3) NULL,
    role VARCHAR(16) NOT NULL,
    platform_staff BOOLEAN NOT NULL DEFAULT 0,
    expires_at DATETIME(3) NULL,
    notify_number VARCHAR(20) NULL,
    presence VARCHAR(8) NOT NULL DEFAULT 'away',
    idle_due_at DATETIME(3) NULL,
    last_seen_at DATETIME(3) NULL,
    last_auto_assigned_at DATETIME(3) NULL,
    created_at DATETIME(3) NOT NULL,
    password_updated_at DATETIME(3) NOT NULL,
    disabled_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{ACCOUNT}_tenant_id_username UNIQUE (tenant_id, username),
    {_fk("tenant_id", "tenant", ACCOUNT)},
    CONSTRAINT ck_{ACCOUNT}_role CHECK (role IN ('agent', 'supervisor')),
    CONSTRAINT ck_{ACCOUNT}_presence CHECK (presence IN ('online', 'away')),
    CONSTRAINT ck_{ACCOUNT}_platform_staff_expires_at CHECK (
        (platform_staff = 1 AND expires_at IS NOT NULL)
        OR (platform_staff = 0 AND expires_at IS NULL)
    )
) {TABLE_OPTIONS}
""",
    SESSION: f"""
CREATE TABLE {SESSION} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    account_id BIGINT UNSIGNED NOT NULL,
    token_hash CHAR(64) NOT NULL,
    created_at DATETIME(3) NOT NULL,
    expires_at DATETIME(3) NOT NULL,
    revoked_at DATETIME(3) NULL,
    bad_password_count TINYINT NOT NULL DEFAULT 0,
    PRIMARY KEY (id),
    CONSTRAINT uq_{SESSION}_token_hash UNIQUE (token_hash),
    INDEX idx_{SESSION}_tenant_id (tenant_id),
    INDEX idx_{SESSION}_account_id (account_id),
    {_fk("tenant_id", "tenant", SESSION)},
    {_fk("account_id", ACCOUNT, SESSION)},
    CONSTRAINT ck_{SESSION}_expires_after_created CHECK (expires_at > created_at)
) {TABLE_OPTIONS}
""",
    LOGIN_ATTEMPT: f"""
CREATE TABLE {LOGIN_ATTEMPT} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    occurred_at DATETIME(3) NOT NULL,
    throttle_key CHAR(64) NOT NULL,
    source_key CHAR(64) NOT NULL,
    tenant_id BIGINT UNSIGNED NULL,
    account_id BIGINT UNSIGNED NULL,
    outcome VARCHAR(16) NOT NULL,
    PRIMARY KEY (id),
    INDEX idx_{LOGIN_ATTEMPT}_throttle_key_occurred_at (throttle_key, occurred_at),
    INDEX idx_{LOGIN_ATTEMPT}_source_key_occurred_at (source_key, occurred_at),
    INDEX idx_{LOGIN_ATTEMPT}_tenant_id (tenant_id),
    INDEX idx_{LOGIN_ATTEMPT}_account_id (account_id),
    {_fk("tenant_id", "tenant", LOGIN_ATTEMPT)},
    {_fk("account_id", ACCOUNT, LOGIN_ATTEMPT)},
    CONSTRAINT ck_{LOGIN_ATTEMPT}_outcome CHECK (
        outcome IN ('success', 'bad_password', 'unknown_user', 'disabled', 'locked')
    )
) {TABLE_OPTIONS}
""",
    NOTICE: f"""
CREATE TABLE {NOTICE} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    account_id BIGINT UNSIGNED NOT NULL,
    kind VARCHAR(32) NOT NULL,
    subject_account_id BIGINT UNSIGNED NULL,
    created_at DATETIME(3) NOT NULL,
    read_at DATETIME(3) NULL,
    whatsapp_sent_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    INDEX idx_{NOTICE}_tenant_id (tenant_id),
    INDEX idx_{NOTICE}_account_id (account_id),
    INDEX idx_{NOTICE}_subject_account_id (subject_account_id),
    {_fk("tenant_id", "tenant", NOTICE)},
    {_fk("account_id", ACCOUNT, NOTICE)},
    {_fk("subject_account_id", ACCOUNT, NOTICE)},
    CONSTRAINT ck_{NOTICE}_kind CHECK (
        kind IN ('queue_waiting', 'reply_timeout', 'reclaimed_from_you', 'account_changed')
    )
) {TABLE_OPTIONS}
""",
}


class WorkbenchMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise WorkbenchMigrationError(
            f"migration 0005 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def upgrade() -> None:
    for table, create in CREATE_TABLES.items():
        with _step(f"create table {table}"):
            if not _has_table(table):
                _execute(create)


def downgrade() -> None:
    # For CI and development databases only: the accounts go with the tables.
    # Every table from before 0005 stays as it is.
    for table in reversed(CREATE_TABLES):
        with _step(f"drop table {table}"):
            if _has_table(table):
                _execute(f"DROP TABLE {table}")
