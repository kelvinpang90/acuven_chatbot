"""The tool calls by the moment they were made: `tool_calls.idx_created`.

DESIGN_RETENTION.md section 4.1 and section 8, task 1: one index on
`tool_calls`, on `created_at` alone and not unique, named as the one
`chat_messages` has had since 0001. The daily cleanup (CHAT-TASK-135) looks
for the tool calls past their time every day; without it each look reads the
whole table. `chat_messages` already has its index and is left alone;
`model_usage` is never deleted by age and gets none. No row is written, and no
other index, column or table is touched. The three audit tables have no model,
and the autogenerate comparison leaves them out, so app/tenancy/models.py is
not changed.

The index is built in place with no lock, so the code from before this
migration reads and writes the table as it did while an upgrade goes on; were
MySQL unable to, the step fails rather than block it.

MySQL commits each DDL statement on its own. Run again after failing part way,
it carries on: the index, once information_schema shows it, is skipped. A
failing step raises `ToolCallsCreatedMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else, as 0010 does.

Downgrading drops this index and nothing else, and no row; an index already
gone is skipped.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-24
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TOOL_CALLS = "tool_calls"
# The name chat_messages' has.
INDEX = "idx_created"
COLUMN = "created_at"
# Reads and writes go on while it is built or dropped.
ONLINE = "ALGORITHM=INPLACE, LOCK=NONE"


class ToolCallsCreatedMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise ToolCallsCreatedMigrationError(
            f"migration 0011 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _has_index(table: str, index: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.STATISTICS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND INDEX_NAME = :index",
            table=table,
            index=index,
        ).scalar()
    )


def upgrade() -> None:
    with _step(f"add index {TOOL_CALLS}.{INDEX}"):
        if not _has_index(TOOL_CALLS, INDEX):
            _execute(f"ALTER TABLE {TOOL_CALLS} ADD INDEX {INDEX} ({COLUMN}), {ONLINE}")


def downgrade() -> None:
    with _step(f"drop index {TOOL_CALLS}.{INDEX}"):
        if _has_index(TOOL_CALLS, INDEX):
            _execute(f"ALTER TABLE {TOOL_CALLS} DROP INDEX {INDEX}, {ONLINE}")
