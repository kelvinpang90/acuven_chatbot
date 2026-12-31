"""Capability packs: the packs an integration should have, its acceptance results, and the role opened.

DESIGN_CAPABILITY_PACKS.md section 13.3, column for column: one new table, two
columns on `integration` and one on `integration_capability`.

- `integration_acceptance`: one per integration and pack, only the latest run
  kept; the pack one of `catalog`, `orders`, `refunds`, the result one of
  `passed`, `failed`, `unverified`. The address, `tenant_ref`, the pack's
  definition and who ran it when, as they were at the run.
- `integration.expected_packs` and `allowed_restricted`, JSON, empty: not yet
  written.
- `integration_capability.opened_role`, empty: opened without a role, or
  before this column.

Every moment is DATETIME(3), every key and foreign key column BIGINT UNSIGNED,
every foreign key RESTRICT; `tenant_ref` is `utf8mb4_bin`, as the
integration's. A column the design does not call empty is NOT NULL, and none
has a default. No index is written but the unique key, which the foreign key
begins with, so MySQL makes none of its own.

The code from before this migration reads and writes no new table, and names
the columns it writes to `integration` and `integration_capability`, so it
runs on as it did while an upgrade goes on, and after.

The table is one CREATE TABLE, skipped once information_schema shows it. Each
table's new columns are one ALTER, which MySQL makes all or nothing, skipped
once the first of them is there. Run again after failing part way, it carries
on. A failing step raises `CapabilityPacksMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else, as 0016 does: the
deployment log is public.

Downgrading refuses, raising `CapabilityPacksDowngradeRefused` before any DDL,
while an acceptance result is in the table or any of the three new columns
has a value: the tables before have no place for them, and nothing is deleted
for anyone. The refusal names each by its id in this database, and nothing
else. Otherwise it takes each table's columns back in one ALTER and drops the
table, each skipped once gone, as safely run again; every table is then as
0016 made it.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-31
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
CASE_SENSITIVE = "CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"

INTEGRATION = "integration"
CAPABILITY = "integration_capability"
ACCEPTANCE = "integration_acceptance"

# In app/tenancy/models.py's order.
PACKS = ("catalog", "orders", "refunds")
RESULTS = ("passed", "failed", "unverified")

# Each table's new columns, added in this order and taken back in the reverse.
NEW_COLUMNS = {
    INTEGRATION: {"expected_packs": "JSON NULL", "allowed_restricted": "JSON NULL"},
    CAPABILITY: {"opened_role": "VARCHAR(32) NULL"},
}


def _named(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


CREATE_ACCEPTANCE = f"""
CREATE TABLE {ACCEPTANCE} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    integration_id BIGINT UNSIGNED NOT NULL,
    pack VARCHAR(16) NOT NULL,
    result VARCHAR(16) NOT NULL,
    checks JSON NOT NULL,
    base_url VARCHAR(512) NOT NULL,
    tenant_ref VARCHAR(64) {CASE_SENSITIVE} NOT NULL,
    definition CHAR(64) NOT NULL,
    ran_by VARCHAR(64) NOT NULL,
    ran_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{ACCEPTANCE}_integration_id_pack UNIQUE (integration_id, pack),
    CONSTRAINT fk_{ACCEPTANCE}_integration_id FOREIGN KEY (integration_id)
        REFERENCES {INTEGRATION} (id) ON DELETE RESTRICT,
    CONSTRAINT ck_{ACCEPTANCE}_pack CHECK (pack IN ({_named(PACKS)})),
    CONSTRAINT ck_{ACCEPTANCE}_result CHECK (result IN ({_named(RESULTS)}))
) {TABLE_OPTIONS}
"""


class CapabilityPacksMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class CapabilityPacksDowngradeRefused(CapabilityPacksMigrationError):
    """Downgrading would leave values the tables before have no place for; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise CapabilityPacksMigrationError(
            f"migration 0017 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def _has_column(table: str, column: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
            table=table,
            column=column,
        ).scalar()
    )


def _first(table: str) -> str:
    return next(iter(NEW_COLUMNS[table]))


def _ids(sql: str) -> list[int]:
    return [row[0] for row in _execute(sql)]


def upgrade() -> None:
    with _step(f"create table {ACCEPTANCE}"):
        if not _has_table(ACCEPTANCE):
            _execute(CREATE_ACCEPTANCE)
    for table, columns in NEW_COLUMNS.items():
        with _step(f"add the new columns to {table}"):
            if not _has_column(table, _first(table)):
                clauses = [f"ADD COLUMN {column} {shape}" for column, shape in columns.items()]
                _execute(f"ALTER TABLE {table} " + ", ".join(clauses))


def downgrade() -> None:
    found = []
    with _step(f"look for {ACCEPTANCE} rows and values in the new columns"):
        if _has_table(ACCEPTANCE):
            rows = _ids(f"SELECT id FROM {ACCEPTANCE} ORDER BY id")
            if rows:
                found.append(f"{ACCEPTANCE} id(s) {', '.join(map(str, rows))} are still there")
        for table, columns in NEW_COLUMNS.items():
            for column in columns:
                if not _has_column(table, column):
                    continue
                rows = _ids(f"SELECT id FROM {table} WHERE {column} IS NOT NULL ORDER BY id")
                if rows:
                    found.append(f"{table} id(s) {', '.join(map(str, rows))} still have {column}")
    if found:
        raise CapabilityPacksDowngradeRefused(
            "migration 0017 will not downgrade, and changed nothing: "
            + "; ".join(found)
            + ", and the tables before have no place for them"
        )
    for table, columns in reversed(NEW_COLUMNS.items()):
        with _step(f"take the new columns out of {table}"):
            if _has_column(table, _first(table)):
                _execute(f"ALTER TABLE {table} " + ", ".join(f"DROP COLUMN {column}" for column in reversed(columns)))
    with _step(f"drop table {ACCEPTANCE}"):
        if _has_table(ACCEPTANCE):
            _execute(f"DROP TABLE {ACCEPTANCE}")
