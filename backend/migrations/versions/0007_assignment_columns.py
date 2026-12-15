"""Assignment columns: the conversation's, the channel's switch, the sender and the notice's two.

DESIGN_WORKBENCH.md sections 5.7, 5.8 (bottom half), 5.10 and 5.12's
`chat_messages` column, the columns of task W-04 added to tables already there:

- `customer_conversation`: the eleven assignment columns, `round_origin` to
  `last_agent_id`, and the five constraints the design has the database keep,
  with the third's second sentence -- with the AI, no round origin -- a CHECK
  of its own;
- `channel.assignment_enabled`;
- `chat_messages.agent_account_id`, the colleague a workbench reply came from;
- `workbench_notice.customer_conversation_id` and `group_id`.

Every new column is empty or has a default, and every constraint holds of a row
none of them is set in: the code from before this migration writes the
conversation as it did, and every row already there meets them unchanged.

Of section 5.8's six indexes, the tenant with `updated_at` and `expires_at`
are 0004's and are left alone, up and down. This one adds the tenant with the
colleague, the tenant with the moment of queueing, `grouping_due_at` and
`reply_due_at`. Each new foreign key column leads an index written for it,
added before the key, so MySQL makes none of its own.

The models do not describe `chat_messages` (migrations/env.py); its column is
tests/test_assignment_columns_migration.py's to check.

MySQL commits each DDL statement on its own. Run again after failing part way,
it carries on: a column, index, foreign key or CHECK information_schema already
shows is skipped. A failing step raises `AssignmentColumnsMigrationError`
naming the step, the exception's type and MySQL's error number, and nothing
else, as 0004 does.

Downgrading drops, in turn, the CHECKs, the foreign keys, the indexes and the
columns this migration added (MySQL refuses to drop a column a CHECK names or
an index a foreign key uses), and no row. The assignments go with the columns,
so it is for CI and development databases only.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

CONVERSATION = "customer_conversation"
CHANNEL = "channel"
MESSAGES = "chat_messages"
NOTICE = "workbench_notice"
ACCOUNT = "workbench_account"
GROUP = "agent_group"

# (table, column, definition), in the order they are added, after every column
# the table already has.
COLUMNS = (
    (CHANNEL, "assignment_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
    (MESSAGES, "agent_account_id", "BIGINT UNSIGNED NULL"),
    (CONVERSATION, "round_origin", "VARCHAR(8) NULL"),
    (CONVERSATION, "group_id", "BIGINT UNSIGNED NULL"),
    (CONVERSATION, "grouping_due_at", "DATETIME(3) NULL"),
    (CONVERSATION, "menu_options", "JSON NULL"),
    (CONVERSATION, "queued_at", "DATETIME(3) NULL"),
    (CONVERSATION, "assignee_id", "BIGINT UNSIGNED NULL"),
    (CONVERSATION, "assigned_at", "DATETIME(3) NULL"),
    (CONVERSATION, "reply_due_at", "DATETIME(3) NULL"),
    (CONVERSATION, "phone_touched", "BOOLEAN NOT NULL DEFAULT 0"),
    (CONVERSATION, "round_last_replier_id", "BIGINT UNSIGNED NULL"),
    (CONVERSATION, "last_agent_id", "BIGINT UNSIGNED NULL"),
    (NOTICE, "customer_conversation_id", "BIGINT UNSIGNED NULL"),
    (NOTICE, "group_id", "BIGINT UNSIGNED NULL"),
)

# (table, index, columns), added before the foreign keys so each key uses the
# one written for it.
INDEXES = (
    (MESSAGES, f"idx_{MESSAGES}_agent_account_id", "agent_account_id"),
    # Counting a colleague's conversations.
    (CONVERSATION, f"idx_{CONVERSATION}_tenant_id_assignee_id", "tenant_id, assignee_id"),
    (CONVERSATION, f"idx_{CONVERSATION}_tenant_id_queued_at", "tenant_id, queued_at"),
    (CONVERSATION, f"idx_{CONVERSATION}_grouping_due_at", "grouping_due_at"),
    (CONVERSATION, f"idx_{CONVERSATION}_reply_due_at", "reply_due_at"),
    (CONVERSATION, f"idx_{CONVERSATION}_group_id", "group_id"),
    (CONVERSATION, f"idx_{CONVERSATION}_assignee_id", "assignee_id"),
    (CONVERSATION, f"idx_{CONVERSATION}_round_last_replier_id", "round_last_replier_id"),
    (CONVERSATION, f"idx_{CONVERSATION}_last_agent_id", "last_agent_id"),
    (NOTICE, f"idx_{NOTICE}_customer_conversation_id", "customer_conversation_id"),
    (NOTICE, f"idx_{NOTICE}_group_id", "group_id"),
)

# (table, column, the table it points at).
FOREIGN_KEYS = (
    (MESSAGES, "agent_account_id", ACCOUNT),
    (CONVERSATION, "group_id", GROUP),
    (CONVERSATION, "assignee_id", ACCOUNT),
    (CONVERSATION, "round_last_replier_id", ACCOUNT),
    (CONVERSATION, "last_agent_id", ACCOUNT),
    (NOTICE, "customer_conversation_id", CONVERSATION),
    (NOTICE, "group_id", GROUP),
)

# The CHECKs on the conversation, by section 5.8's numbering. The same bodies
# as app/tenancy/models.py's.
CHECKS = (
    (f"ck_{CONVERSATION}_round_origin", "round_origin IN ('customer', 'staff')"),
    # 1. Waiting for a group, queued or with a colleague: at most one; a menu
    # only while waiting for a group.
    (
        f"ck_{CONVERSATION}_one_place",
        "(grouping_due_at IS NOT NULL) + (queued_at IS NOT NULL) + (assignee_id IS NOT NULL) <= 1"
        " AND (menu_options IS NULL OR grouping_due_at IS NOT NULL)",
    ),
    # 2.
    (
        f"ck_{CONVERSATION}_assignment",
        "(assigned_at IS NULL) = (assignee_id IS NULL)"
        " AND (reply_due_at IS NULL OR assignee_id IS NOT NULL)",
    ),
    # 3, first sentence: a round not assigned (D-23) keeps nothing of assignment
    # but the colleague before.
    (
        f"ck_{CONVERSATION}_without_origin",
        "round_origin IS NOT NULL OR ("
        "group_id IS NULL AND grouping_due_at IS NULL AND menu_options IS NULL"
        " AND queued_at IS NULL AND assignee_id IS NULL AND assigned_at IS NULL"
        " AND reply_due_at IS NULL AND phone_touched = 0 AND round_last_replier_id IS NULL)",
    ),
    # 3, second sentence.
    (f"ck_{CONVERSATION}_ai_no_origin", "state <> 'ai' OR round_origin IS NULL"),
    # 4.
    (
        f"ck_{CONVERSATION}_phone_touched",
        "phone_touched = 0 OR (queued_at IS NULL AND grouping_due_at IS NULL AND reply_due_at IS NULL)",
    ),
    # 5. A round the customer asked for, no phone reply in it: exactly one place.
    (
        f"ck_{CONVERSATION}_customer_round",
        "round_origin IS NULL OR round_origin <> 'customer' OR phone_touched = 1"
        " OR (grouping_due_at IS NOT NULL) + (queued_at IS NOT NULL) + (assignee_id IS NOT NULL) = 1",
    ),
)


class AssignmentColumnsMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise AssignmentColumnsMigrationError(
            f"migration 0007 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def _has_constraint(table: str, name: str, kind: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table"
            " AND CONSTRAINT_NAME = :name AND CONSTRAINT_TYPE = :kind",
            table=table,
            name=name,
            kind=kind,
        ).scalar()
    )


def _foreign_key(table: str, column: str) -> str:
    return f"fk_{table}_{column}"


def upgrade() -> None:
    for table, column, definition in COLUMNS:
        with _step(f"add column {table}.{column}"):
            if not _has_column(table, column):
                _execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    for table, index, columns in INDEXES:
        with _step(f"add index {table}.{index}"):
            if not _has_index(table, index):
                _execute(f"ALTER TABLE {table} ADD INDEX {index} ({columns})")

    for table, column, target in FOREIGN_KEYS:
        name = _foreign_key(table, column)
        with _step(f"add foreign key {name}"):
            if not _has_constraint(table, name, "FOREIGN KEY"):
                _execute(
                    f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column})"
                    f" REFERENCES {target} (id) ON DELETE RESTRICT"
                )

    for name, body in CHECKS:
        with _step(f"add check {name}"):
            if not _has_constraint(CONVERSATION, name, "CHECK"):
                _execute(f"ALTER TABLE {CONVERSATION} ADD CONSTRAINT {name} CHECK ({body})")


def downgrade() -> None:
    # For CI and development databases only: the assignments go with the
    # columns. 0004's indexes, and every row, stay.
    for name, _body in reversed(CHECKS):
        with _step(f"drop check {name}"):
            if _has_constraint(CONVERSATION, name, "CHECK"):
                _execute(f"ALTER TABLE {CONVERSATION} DROP CHECK {name}")

    for table, column, _target in reversed(FOREIGN_KEYS):
        name = _foreign_key(table, column)
        with _step(f"drop foreign key {name}"):
            if _has_constraint(table, name, "FOREIGN KEY"):
                _execute(f"ALTER TABLE {table} DROP FOREIGN KEY {name}")

    for table, index, _columns in reversed(INDEXES):
        with _step(f"drop index {table}.{index}"):
            if _has_index(table, index):
                _execute(f"ALTER TABLE {table} DROP INDEX {index}")

    for table, column, _definition in reversed(COLUMNS):
        with _step(f"drop column {table}.{column}"):
            if _has_column(table, column):
                _execute(f"ALTER TABLE {table} DROP COLUMN {column}")
