"""Audit tenant: whose tenant, channel and customer each audit row is.

DESIGN.md section 9: the conversation record in MySQL is the one authoritative
copy, and has to be read by tenant, by channel and by customer. So the three
audit tables each get `tenant_id`, `channel_id` (foreign keys onto `tenant` and
`channel`, ON DELETE RESTRICT) and `customer_ref`, the number or BSUID that
DESIGN_WORKBENCH.md section 5.8 names the same way; and chat_messages gets an
index to read one customer of one channel by.

All three are nullable, for good: the code before this migration does not write
them, and it still has to insert between the migration and the switch of
containers, and after a rollback (the 007 rule in docs/TODO.md: migrations only
add). Rows those few minutes write are left without a channel; CHAT-020's
migration files them again.

The rows already there are filled in: `customer_ref` from `key_id`, and, when
the industry demo tenant has exactly one WhatsApp channel, `tenant_id` and
`channel_id` from it -- every row so far was written by the industry demo. The
slug is written here rather than imported, and neither status is looked at: a
migration answers for the rows as they were written, not for today's state. No
such channel, or more than one, leaves both empty, and the migration prints how
many rows of each table it left so. No other column is touched.

Run again after failing part way, it carries on: a column, index or foreign key
information_schema already shows is skipped. A failing step raises
`AuditTenantMigrationError` naming the step, the exception's type and MySQL's
error number, and nothing else: MySQL's own words can quote a row -- a
customer's number -- and the deployment log is public.

Downgrading drops the foreign keys, then the indexes, then the columns (MySQL
refuses to drop an index a foreign key still uses), and neither a table nor a
row. The attribution goes with the columns, so it is for CI and development
databases only.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLES = ("chat_messages", "tool_calls", "model_usage")
# In the order they are added, after every column the table already has.
COLUMNS = (
    ("tenant_id", "BIGINT UNSIGNED NULL"),
    ("channel_id", "BIGINT UNSIGNED NULL"),
    ("customer_ref", "VARCHAR(64) NULL"),
)
# Each foreign key's column and the table it points at.
FOREIGN_KEYS = (("tenant_id", "tenant"), ("channel_id", "channel"))
CUSTOMER_INDEX = "idx_channel_customer"
# The industry demo tenant, as app/tenancy/seed_demo.py writes it.
DEMO_SLUG = "industry-demo"


class AuditTenantMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise AuditTenantMigrationError(
            f"migration 0003 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _has_column(table: str, column: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
            table=table,
            column=column,
        ).scalar()
    )


def _has_index(table: str, index: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.STATISTICS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND INDEX_NAME = :index",
            table=table,
            index=index,
        ).scalar()
    )


def _has_foreign_key(table: str, name: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table"
            " AND CONSTRAINT_NAME = :name AND CONSTRAINT_TYPE = 'FOREIGN KEY'",
            table=table,
            name=name,
        ).scalar()
    )


def _foreign_key(table: str, column: str) -> str:
    return f"fk_{table}_{column}"


def upgrade() -> None:
    for table in TABLES:
        for column, definition in COLUMNS:
            with _step(f"add column {table}.{column}"):
                if not _has_column(table, column):
                    _execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    for table in TABLES:
        with _step(f"fill {table}.customer_ref"):
            _execute(f"UPDATE {table} SET customer_ref = key_id WHERE customer_ref IS NULL")

    with _step("find the industry demo channel"):
        channels = _execute(
            "SELECT channel.id, channel.tenant_id FROM channel"
            " JOIN tenant ON tenant.id = channel.tenant_id"
            " WHERE tenant.slug = :slug AND channel.kind = 'whatsapp'",
            slug=DEMO_SLUG,
        ).all()
    if len(channels) == 1:
        [(channel_id, tenant_id)] = channels
        for table in TABLES:
            with _step(f"fill {table}.tenant_id and {table}.channel_id"):
                _execute(
                    f"UPDATE {table} SET tenant_id = :tenant_id, channel_id = :channel_id"
                    " WHERE channel_id IS NULL",
                    tenant_id=tenant_id,
                    channel_id=channel_id,
                )
    else:
        left = []
        for table in TABLES:
            with _step(f"count {table} rows without a channel"):
                count = _execute(f"SELECT COUNT(*) FROM {table} WHERE channel_id IS NULL").scalar()
            left.append(f"{table} {count}")
        # Table names and counts only: this goes to the deployment log.
        print(f"0003: rows left without a tenant and channel: {', '.join(left)}")

    # Before the foreign keys, so the one on chat_messages.channel_id uses this
    # index rather than making one of its own.
    with _step(f"add index chat_messages.{CUSTOMER_INDEX}"):
        if not _has_index("chat_messages", CUSTOMER_INDEX):
            _execute(
                f"ALTER TABLE chat_messages ADD INDEX {CUSTOMER_INDEX} (channel_id, customer_ref, id)"
            )

    for table in TABLES:
        for column, target in FOREIGN_KEYS:
            name = _foreign_key(table, column)
            with _step(f"add foreign key {name}"):
                if not _has_foreign_key(table, name):
                    _execute(
                        f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column})"
                        f" REFERENCES {target} (id) ON DELETE RESTRICT"
                    )


def downgrade() -> None:
    # For CI and development databases only: the attribution goes with the columns.
    for table in TABLES:
        for column, _target in FOREIGN_KEYS:
            name = _foreign_key(table, column)
            with _step(f"drop foreign key {name}"):
                if _has_foreign_key(table, name):
                    _execute(f"ALTER TABLE {table} DROP FOREIGN KEY {name}")

    # The index above, and the ones MySQL made for the foreign keys, which
    # outlive them under their names.
    indexes = [("chat_messages", CUSTOMER_INDEX)]
    indexes += [(table, _foreign_key(table, column)) for table in TABLES for column, _ in FOREIGN_KEYS]
    for table, index in indexes:
        with _step(f"drop index {table}.{index}"):
            if _has_index(table, index):
                _execute(f"ALTER TABLE {table} DROP INDEX {index}")

    for table in TABLES:
        for column, _definition in reversed(COLUMNS):
            with _step(f"drop column {table}.{column}"):
                if _has_column(table, column):
                    _execute(f"ALTER TABLE {table} DROP COLUMN {column}")
