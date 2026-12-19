"""The day the daily cleanup last ran: `chatbot_instance.daily_cleanup_on`.

DESIGN_WORKBENCH.md section 7.3, D-22 and task W-16: one column on the
instance record's one row, DATE, empty, with no default. Empty is a cleanup
that has not run yet. No index: the table has one row. No table of its own:
the instance record has exactly that one row on both instances, and the
startup check has already read it.

The code from before this migration neither writes nor names the column, so it
reads the table as it did while an upgrade goes on.

MySQL commits each DDL statement on its own. Run again after failing part way,
it carries on: the column, once information_schema shows it, is skipped. A
failing step raises `DailyCleanupMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else, as 0008 does.

Downgrading drops the column and nothing else, and not the row.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-19
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

INSTANCE = "chatbot_instance"
COLUMN = "daily_cleanup_on"
# After every column the table already has.
DEFINITION = "DATE NULL"


class DailyCleanupMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise DailyCleanupMigrationError(
            f"migration 0009 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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
    with _step(f"add column {INSTANCE}.{COLUMN}"):
        if not _has_column(INSTANCE, COLUMN):
            _execute(f"ALTER TABLE {INSTANCE} ADD COLUMN {COLUMN} {DEFINITION}")


def downgrade() -> None:
    # The day goes with the column; the row stays.
    with _step(f"drop column {INSTANCE}.{COLUMN}"):
        if _has_column(INSTANCE, COLUMN):
            _execute(f"ALTER TABLE {INSTANCE} DROP COLUMN {COLUMN}")
