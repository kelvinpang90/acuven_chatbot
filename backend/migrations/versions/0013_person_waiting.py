"""Telling a colleague on WhatsApp that a customer asked for a person.

DESIGN_WAITING_NOTICE.md section 4, two changes:

- `customer_conversation.person_noticed_at`: DATETIME(3), empty, no default.
  The moment the conversation's latest notice was taken up. No index: the rows
  are found by their round, and this is read with them.
- `channel_template.purpose` takes `person_waiting`, a reminder as the two
  before it are: at most one active on a channel. Its CHECK and the generated
  `active_reminder` both name the purposes, and are changed in one ALTER, so
  neither is ever there without the other.

The code from before this migration names neither, and reads and writes both
tables as it did while an upgrade goes on.

MySQL commits each DDL statement on its own. Run again after failing part way,
it carries on: the column, once information_schema shows it, is skipped, and so
is the ALTER of the template table once `active_reminder` names the new
purpose. A failing step raises `PersonWaitingMigrationError` naming the step,
the exception's type and MySQL's error number, and nothing else, as 0010 does.

Downgrading puts both back. It refuses, raising
`PersonWaitingDowngradeRefused` before changing anything, while a template with
the new purpose is registered, active or not: the CHECK before this migration
has no place for it, and nothing is deleted for anyone.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-26
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

CONVERSATION = "customer_conversation"
COLUMN = "person_noticed_at"
# After every column the table already has.
DEFINITION = "DATETIME(3) NULL"

TEMPLATE = "channel_template"
PURPOSE_CHECK = f"ck_{TEMPLATE}_purpose"
GENERATED = "active_reminder"
PERSON_WAITING = "person_waiting"
AGENT_REPLY = "agent_reply"
OLD_REMINDERS = ("queue_reminder", "timeout_reminder")


class PersonWaitingMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class PersonWaitingDowngradeRefused(PersonWaitingMigrationError):
    """Downgrading would leave rows the schema before has no place for; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise PersonWaitingMigrationError(
            f"migration 0013 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def _takes_person_waiting() -> bool:
    """Whether the template table's generated column names the new purpose already."""
    expression = _execute(
        "SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
        table=TEMPLATE,
        column=GENERATED,
    ).scalar()
    return PERSON_WAITING in (expression or "")


def _replace_purposes(reminders: tuple[str, ...]) -> None:
    """The purposes and which of them are reminders, in one statement: both or neither."""
    named = ", ".join(f"'{purpose}'" for purpose in reminders)
    _execute(
        f"ALTER TABLE {TEMPLATE} DROP CHECK {PURPOSE_CHECK},"
        f" ADD CONSTRAINT {PURPOSE_CHECK} CHECK (purpose IN ('{AGENT_REPLY}', {named})),"
        f" MODIFY COLUMN {GENERATED} VARCHAR(16) GENERATED ALWAYS AS ("
        f"CASE WHEN status = 'active' AND purpose IN ({named}) THEN purpose END) VIRTUAL"
    )


def upgrade() -> None:
    with _step(f"add column {CONVERSATION}.{COLUMN}"):
        if not _has_column(CONVERSATION, COLUMN):
            _execute(f"ALTER TABLE {CONVERSATION} ADD COLUMN {COLUMN} {DEFINITION}")
    with _step(f"take {PERSON_WAITING} in {TEMPLATE}"):
        if not _takes_person_waiting():
            _replace_purposes((*OLD_REMINDERS, PERSON_WAITING))


def downgrade() -> None:
    with _step("look for what downgrading would lose"):
        count = _execute(
            f"SELECT COUNT(*) FROM {TEMPLATE} WHERE purpose = :purpose", purpose=PERSON_WAITING
        ).scalar()
    if count:
        raise PersonWaitingDowngradeRefused(
            f"migration 0013 will not downgrade, and changed nothing: {count} {PERSON_WAITING} template(s) registered"
        )
    with _step(f"take {PERSON_WAITING} out of {TEMPLATE}"):
        if _takes_person_waiting():
            _replace_purposes(OLD_REMINDERS)
    # The moments go with the column; every row stays.
    with _step(f"drop column {CONVERSATION}.{COLUMN}"):
        if _has_column(CONVERSATION, COLUMN):
            _execute(f"ALTER TABLE {CONVERSATION} DROP COLUMN {COLUMN}")
