"""Self-service content: the draft, every version published and every upload.

DESIGN_SELF_SERVICE_CONTENT.md section 15.5, column for column: three new
tables, and no table already there changed.

- `bot_content`: one per tenant, its `bot_key` no foreign key (the bot may not
  be made yet); managed by the page or by commands. Who last changed the draft,
  whether Acuven staff, and when: all three there or none. A check's state and
  the revision it checked both there or neither; a reason only for
  `unavailable`, and always for it.
- `bot_content_version`: one per publish, restore, handover or rebuild, its
  number from 1 and once in a tenant. The version restored from only on a
  restore, and always on one; not a foreign key, as that version is deleted
  later. The content and its template's version both there or neither; a
  handover has no content, a publish and a rebuild always have.
- `content_upload`: one per upload. A result and the reason it was cleared
  only on one `ready`, and exactly one of the two on it; an error code on one
  `failed` alone, and always on it; a moment finished on all but one
  `processing`; a result and the moment it expires both there or neither.

Every moment is DATETIME(3), every key and foreign key column BIGINT UNSIGNED,
every foreign key RESTRICT. A column the design does not call empty is NOT
NULL, and one it gives no default has none. Only the unique keys, the foreign
keys and `content_upload.started_at`'s index, for the daily cleanup, are
written: the foreign key no unique key begins with gets one MySQL makes of its
own.

The code from before this migration reads and writes no new table, so it runs
on as it did while an upgrade goes on, and after.

Each table is one CREATE TABLE, built in this order and skipped once
information_schema shows it. Run again after failing part way, it carries on.
A failing step raises `BotContentMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else, as 0016 does: the
deployment log is public.

Downgrading refuses, raising `BotContentDowngradeRefused` before any DDL, while
any of the three tables has a row: 0018 has no place for them, and nothing is
deleted for anyone. The refusal names each table and the ids in it, and
nothing else. Otherwise it drops the three tables, in the reverse order, each
skipped once gone, as safely run again; every table is then as 0018 made it.

Revision ID: 0019
Revises: 0018
Create Date: 2027-01-02
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"

CONTENT = "bot_content"
VERSION = "bot_content_version"
UPLOAD = "content_upload"

# In app/tenancy/models.py's order.
MANAGERS = ("page", "command")
CHECK_STATES = ("waiting", "checking", "done", "unavailable")
SOURCES = ("publish", "restore", "handover", "rebuild")
# With content always.
BUILT = ("publish", "rebuild")
KINDS = ("xlsx", "pdf", "docx")
UPLOAD_STATUSES = ("processing", "ready", "failed")
CLOSED = ("applied", "discarded", "expired")


def _named(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _fk(column: str, target: str, table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_{column} FOREIGN KEY ({column})"
        f" REFERENCES {target} (id) ON DELETE RESTRICT"
    )


# In the order they are built; dropped in the reverse. A NULL compared makes a
# CHECK pass, so a column that may be empty says first whether it is.
CREATE_TABLES = {
    CONTENT: f"""
CREATE TABLE {CONTENT} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    bot_key VARCHAR(32) NOT NULL,
    managed_by VARCHAR(16) NOT NULL,
    draft JSON NOT NULL,
    revision INT UNSIGNED NOT NULL DEFAULT 0,
    draft_by VARCHAR(32) NULL,
    draft_by_staff BOOLEAN NULL,
    draft_at DATETIME(3) NULL,
    live_version INT UNSIGNED NULL,
    check_state VARCHAR(16) NULL,
    check_revision INT UNSIGNED NULL,
    check_reason VARCHAR(32) NULL,
    checked_at DATETIME(3) NULL,
    conflicts JSON NULL,
    dismissed JSON NULL,
    suspected JSON NULL,
    seen JSON NULL,
    restricted_sales JSON NULL,
    created_at DATETIME(3) NOT NULL,
    updated_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{CONTENT}_tenant_id UNIQUE (tenant_id),
    {_fk("tenant_id", "tenant", CONTENT)},
    CONSTRAINT ck_{CONTENT}_managed_by CHECK (managed_by IN ({_named(MANAGERS)})),
    CONSTRAINT ck_{CONTENT}_check_state CHECK (check_state IN ({_named(CHECK_STATES)})),
    CONSTRAINT ck_{CONTENT}_check_revision CHECK ((check_state IS NULL) = (check_revision IS NULL)),
    CONSTRAINT ck_{CONTENT}_check_reason CHECK (
        (check_state IS NOT NULL AND check_state = 'unavailable') = (check_reason IS NOT NULL)
    ),
    CONSTRAINT ck_{CONTENT}_draft_by CHECK (
        (draft_by IS NULL) = (draft_by_staff IS NULL) AND (draft_by IS NULL) = (draft_at IS NULL)
    )
) {TABLE_OPTIONS}
""",
    VERSION: f"""
CREATE TABLE {VERSION} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    version INT UNSIGNED NOT NULL,
    content JSON NULL,
    config JSON NOT NULL,
    source VARCHAR(16) NOT NULL,
    source_version INT UNSIGNED NULL,
    template_version SMALLINT UNSIGNED NULL,
    username VARCHAR(32) NULL,
    platform_staff BOOLEAN NOT NULL,
    conflicts_checked BOOLEAN NULL,
    opened JSON NOT NULL,
    created_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{VERSION}_tenant_id_version UNIQUE (tenant_id, version),
    {_fk("tenant_id", "tenant", VERSION)},
    CONSTRAINT ck_{VERSION}_source CHECK (source IN ({_named(SOURCES)})),
    CONSTRAINT ck_{VERSION}_version CHECK (version <> 0),
    CONSTRAINT ck_{VERSION}_source_version CHECK ((source = 'restore') = (source_version IS NOT NULL)),
    CONSTRAINT ck_{VERSION}_template_version CHECK ((content IS NULL) = (template_version IS NULL)),
    CONSTRAINT ck_{VERSION}_content CHECK (
        (source <> 'handover' OR content IS NULL) AND (source NOT IN ({_named(BUILT)}) OR content IS NOT NULL)
    )
) {TABLE_OPTIONS}
""",
    UPLOAD: f"""
CREATE TABLE {UPLOAD} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    username VARCHAR(32) NOT NULL,
    platform_staff BOOLEAN NOT NULL,
    filename VARCHAR(255) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    size_bytes INT UNSIGNED NOT NULL,
    status VARCHAR(16) NOT NULL,
    result JSON NULL,
    closed VARCHAR(16) NULL,
    error_code VARCHAR(32) NULL,
    started_at DATETIME(3) NOT NULL,
    finished_at DATETIME(3) NULL,
    expires_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    INDEX idx_{UPLOAD}_started_at (started_at),
    {_fk("tenant_id", "tenant", UPLOAD)},
    CONSTRAINT ck_{UPLOAD}_kind CHECK (kind IN ({_named(KINDS)})),
    CONSTRAINT ck_{UPLOAD}_status CHECK (status IN ({_named(UPLOAD_STATUSES)})),
    CONSTRAINT ck_{UPLOAD}_closed CHECK (closed IN ({_named(CLOSED)})),
    CONSTRAINT ck_{UPLOAD}_ready CHECK (
        (status = 'ready' AND (result IS NULL) <> (closed IS NULL))
        OR (status <> 'ready' AND result IS NULL AND closed IS NULL)
    ),
    CONSTRAINT ck_{UPLOAD}_error_code CHECK ((status = 'failed') = (error_code IS NOT NULL)),
    CONSTRAINT ck_{UPLOAD}_finished_at CHECK ((status = 'processing') = (finished_at IS NULL)),
    CONSTRAINT ck_{UPLOAD}_expires_at CHECK ((result IS NULL) = (expires_at IS NULL))
) {TABLE_OPTIONS}
""",
}


class BotContentMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class BotContentDowngradeRefused(BotContentMigrationError):
    """Downgrading would leave rows 0018 has no place for; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise BotContentMigrationError(
            f"migration 0019 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def _ids(sql: str) -> list[int]:
    return [row[0] for row in _execute(sql)]


def upgrade() -> None:
    for table, create in CREATE_TABLES.items():
        with _step(f"create table {table}"):
            if not _has_table(table):
                _execute(create)


def downgrade() -> None:
    found = []
    with _step("look for rows in the content tables"):
        for table in CREATE_TABLES:
            rows = _ids(f"SELECT id FROM {table} ORDER BY id") if _has_table(table) else []
            if rows:
                found.append(f"{table} id(s) {', '.join(map(str, rows))} are still there")
    if found:
        raise BotContentDowngradeRefused(
            "migration 0019 will not downgrade, and changed nothing: "
            + "; ".join(found)
            + ", and 0018 has no place for them"
        )
    for table in reversed(CREATE_TABLES):
        with _step(f"drop table {table}"):
            if _has_table(table):
                _execute(f"DROP TABLE {table}")
