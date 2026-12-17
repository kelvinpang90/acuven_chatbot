"""The moment the customer last wrote: `customer_conversation.last_customer_message_at`.

DESIGN_WORKBENCH.md section 5.8, D-30 and task W-22: one column, DATETIME(3),
empty, with no default. No index: it is read with the conversation's row, never
used to find one.

The rows already there are not filled in. Empty reads as the 24-hour window
closed, and the customer's next message sets it (section 5.8, accepted on
purpose). The code from before this migration neither writes nor names the
column, so it reads and writes the table as it did while an upgrade goes on.

MySQL commits each DDL statement on its own. Run again after failing part way,
it carries on: the column, once information_schema shows it, is skipped. A
failing step raises `LastCustomerMessageMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else, as 0007 does.

Downgrading drops the column and nothing else, and no row.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

CONVERSATION = "customer_conversation"
COLUMN = "last_customer_message_at"
# After every column the table already has.
DEFINITION = "DATETIME(3) NULL"


class LastCustomerMessageMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise LastCustomerMessageMigrationError(
            f"migration 0008 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def upgrade() -> None:
    with _step(f"add column {CONVERSATION}.{COLUMN}"):
        if not _has_column(CONVERSATION, COLUMN):
            _execute(f"ALTER TABLE {CONVERSATION} ADD COLUMN {COLUMN} {DEFINITION}")


def downgrade() -> None:
    # The moments go with the column; every row stays.
    with _step(f"drop column {CONVERSATION}.{COLUMN}"):
        if _has_column(CONVERSATION, COLUMN):
            _execute(f"ALTER TABLE {CONVERSATION} DROP COLUMN {COLUMN}")
