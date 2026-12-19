"""Linking to the CRM: the channel's switch, the bound account, the owner, the login outcomes.

DESIGN_CRM_LINK.md section 5's first four rows and task L-T1, with section 15's
first two rules:

- `channel.crm_linked`;
- `workbench_account.crm_user_ref`, unique with the tenant, and
  `password_hash` made nullable, with a CHECK: an account not bound to a CRM
  user has a password; one bound has none and is not Acuven staff's;
- `customer_conversation.crm_owner_ref`, `crm_owner_set_at` and `crm_pushed`,
  no index on any of them;
- `workbench_login_attempt.outcome` widened from 16 characters to 32, which
  three of the new values need, and its CHECK given the four new ones,
  `crm_token_expired` among them: an expired token is not counted towards the
  lock, and the lock counts outcomes (section 15, rule 1). `throttle_key`
  stays NOT NULL; the writer gives the empty string (rule 2).

The two CRM references are `utf8mb4_bin`: one person is the same bytes on both
sides, and the table's own collation ignores case.

The conversations already there on a channel whose handover -- its own, or else
its tenant's default -- is `crm_inbox` were pushed to the CRM under J-04, and
are marked `crm_pushed`. Nothing else of those rows is written, `updated_at`
included. Only rows already there: CHAT-TASK-098 makes the row of a customer
pushed before without one, and marks a row made after this migration, the next
time it pushes (section 15, rule 7).

Every new column is empty or has a default, and the code from before this
migration always gives an account a password, so it writes these tables as it
did while an upgrade goes on.

MySQL commits each DDL statement on its own. Run again after failing part way,
it carries on: a column, index or CHECK information_schema already shows is
skipped; `password_hash` is left alone once nullable. The outcome CHECK keeps
its name, so the name cannot tell whether it was replaced: the column is
widened and the CHECK replaced in one ALTER, done once the column is 32
characters. The mark on the conversations is made again on every run, to the
same result. A failing step raises `CrmLinkMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else, as 0009 does.

Downgrading drops what this migration added and puts `outcome` and
`password_hash` back as they were. It refuses, raising `CrmLinkDowngradeRefused`
before changing anything, and deletes nothing for anyone, while there is an
account bound to a CRM user, a login attempt with one of the new outcomes, a
channel linked to the CRM, or a conversation marked `crm_pushed` on a channel
whose handover is not `crm_inbox`: upgrading again would not mark it back.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-19
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

CHANNEL = "channel"
ACCOUNT = "workbench_account"
CONVERSATION = "customer_conversation"
LOGIN_ATTEMPT = "workbench_login_attempt"
TENANT = "tenant"

# Compared byte for byte.
CRM_REF = "VARCHAR(64) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL"

# (table, column, definition), in the order they are added, after every column
# the table already has.
ACCOUNT_COLUMNS = ((ACCOUNT, "crm_user_ref", CRM_REF),)
CONVERSATION_COLUMNS = (
    (CONVERSATION, "crm_owner_ref", CRM_REF),
    # The CRM's UTC moment, compared only with the CRM's.
    (CONVERSATION, "crm_owner_set_at", "DATETIME(3) NULL"),
    (CONVERSATION, "crm_pushed", "BOOLEAN NOT NULL DEFAULT 0"),
)
CHANNEL_COLUMNS = ((CHANNEL, "crm_linked", "BOOLEAN NOT NULL DEFAULT 0"),)

CRM_USER_UNIQUE = f"uq_{ACCOUNT}_tenant_id_crm_user_ref"
# The same body as app/tenancy/models.py's.
CRM_USER_CHECK = (
    f"ck_{ACCOUNT}_crm_user_ref",
    "(crm_user_ref IS NULL AND password_hash IS NOT NULL)"
    " OR (crm_user_ref IS NOT NULL AND password_hash IS NULL AND platform_staff = 0)",
)

PASSWORD_HASH = "password_hash"
PASSWORD_TYPE = "VARCHAR(255)"

OUTCOME = "outcome"
OUTCOME_CHECK = f"ck_{LOGIN_ATTEMPT}_outcome"
OLD_OUTCOMES = ("success", "bad_password", "unknown_user", "disabled", "locked")
NEW_OUTCOMES = ("crm_token_invalid", "crm_token_reused", "crm_token_expired", "crm_user_unlinked")
OLD_OUTCOME_LENGTH = 16
OUTCOME_LENGTH = 32

# The handover a conversation's channel actually has: its own, or else its tenant's default.
HANDOVER = "COALESCE(channel.handover, tenant.default_handover)"
CRM_INBOX = "crm_inbox"


class CrmLinkMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class CrmLinkDowngradeRefused(CrmLinkMigrationError):
    """Downgrading would lose what upgrading again cannot give back; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise CrmLinkMigrationError(
            f"migration 0010 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _column(table: str, column: str):
    """The column's nullability and length, or None if the table has no such column."""
    return _execute(
        "SELECT IS_NULLABLE, CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
        table=table,
        column=column,
    ).first()


def _has_column(table: str, column: str) -> bool:
    return _column(table, column) is not None


def _has_index(table: str, index: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.STATISTICS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND INDEX_NAME = :index",
            table=table,
            index=index,
        ).scalar()
    )


def _has_check(table: str, name: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table"
            " AND CONSTRAINT_NAME = :name AND CONSTRAINT_TYPE = 'CHECK'",
            table=table,
            name=name,
        ).scalar()
    )


def _outcome_length() -> int:
    return int(_column(LOGIN_ATTEMPT, OUTCOME)[1])


def _replace_outcome(length: int, outcomes: tuple[str, ...]) -> None:
    """The column's width and its CHECK, in one statement: both or neither."""
    values = ", ".join(f"'{value}'" for value in outcomes)
    _execute(
        f"ALTER TABLE {LOGIN_ATTEMPT} MODIFY COLUMN {OUTCOME} VARCHAR({length}) NOT NULL,"
        f" DROP CHECK {OUTCOME_CHECK},"
        f" ADD CONSTRAINT {OUTCOME_CHECK} CHECK ({OUTCOME} IN ({values}))"
    )


def _add_columns(columns) -> None:
    for table, column, definition in columns:
        with _step(f"add column {table}.{column}"):
            if not _has_column(table, column):
                _execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _drop_columns(columns) -> None:
    for table, column, _definition in reversed(columns):
        with _step(f"drop column {table}.{column}"):
            if _has_column(table, column):
                _execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def upgrade() -> None:
    _add_columns(CHANNEL_COLUMNS)

    _add_columns(ACCOUNT_COLUMNS)
    with _step(f"add unique key {CRM_USER_UNIQUE}"):
        if not _has_index(ACCOUNT, CRM_USER_UNIQUE):
            _execute(f"ALTER TABLE {ACCOUNT} ADD CONSTRAINT {CRM_USER_UNIQUE} UNIQUE (tenant_id, crm_user_ref)")
    with _step(f"make {ACCOUNT}.{PASSWORD_HASH} nullable"):
        if _column(ACCOUNT, PASSWORD_HASH)[0] == "NO":
            _execute(f"ALTER TABLE {ACCOUNT} MODIFY COLUMN {PASSWORD_HASH} {PASSWORD_TYPE} NULL")
    name, body = CRM_USER_CHECK
    with _step(f"add check {name}"):
        if not _has_check(ACCOUNT, name):
            _execute(f"ALTER TABLE {ACCOUNT} ADD CONSTRAINT {name} CHECK ({body})")

    _add_columns(CONVERSATION_COLUMNS)
    # Made again on every run: the rows it marks are the same each time.
    with _step(f"mark {CONVERSATION}.crm_pushed"):
        _execute(
            f"UPDATE {CONVERSATION} AS conversation"
            f" JOIN {CHANNEL} AS channel ON channel.id = conversation.channel_id"
            f" JOIN {TENANT} AS tenant ON tenant.id = channel.tenant_id"
            f" SET conversation.crm_pushed = 1"
            f" WHERE conversation.crm_pushed = 0 AND {HANDOVER} = :crm_inbox",
            crm_inbox=CRM_INBOX,
        )

    with _step(f"widen {LOGIN_ATTEMPT}.{OUTCOME} and replace {OUTCOME_CHECK}"):
        if _outcome_length() < OUTCOME_LENGTH:
            _replace_outcome(OUTCOME_LENGTH, OLD_OUTCOMES + NEW_OUTCOMES)


def _count(sql: str, **params) -> int:
    return int(_execute(sql, **params).scalar())


def _refusals() -> list[str]:
    """What downgrading would lose, each as a count of rows; empty if nothing."""
    found = []
    if _has_column(ACCOUNT, "crm_user_ref"):
        count = _count(f"SELECT COUNT(*) FROM {ACCOUNT} WHERE crm_user_ref IS NOT NULL")
        if count:
            found.append(f"{count} account(s) bound to a CRM user")
    values = ", ".join(f"'{value}'" for value in NEW_OUTCOMES)
    count = _count(f"SELECT COUNT(*) FROM {LOGIN_ATTEMPT} WHERE {OUTCOME} IN ({values})")
    if count:
        found.append(f"{count} login attempt(s) with an outcome 0009 does not know")
    if _has_column(CHANNEL, "crm_linked"):
        count = _count(f"SELECT COUNT(*) FROM {CHANNEL} WHERE crm_linked = 1")
        if count:
            found.append(f"{count} channel(s) linked to the CRM")
    if _has_column(CONVERSATION, "crm_pushed"):
        count = _count(
            f"SELECT COUNT(*) FROM {CONVERSATION} AS conversation"
            f" JOIN {CHANNEL} AS channel ON channel.id = conversation.channel_id"
            f" JOIN {TENANT} AS tenant ON tenant.id = channel.tenant_id"
            f" WHERE conversation.crm_pushed = 1 AND {HANDOVER} <> :crm_inbox",
            crm_inbox=CRM_INBOX,
        )
        if count:
            found.append(f"{count} conversation(s) pushed to the CRM on a channel not handed over to crm_inbox")
    return found


def downgrade() -> None:
    with _step("look for what downgrading would lose"):
        refusals = _refusals()
    if refusals:
        raise CrmLinkDowngradeRefused(
            f"migration 0010 will not downgrade, and changed nothing: {'; '.join(refusals)}"
        )

    with _step(f"narrow {LOGIN_ATTEMPT}.{OUTCOME} and replace {OUTCOME_CHECK}"):
        if _outcome_length() > OLD_OUTCOME_LENGTH:
            _replace_outcome(OLD_OUTCOME_LENGTH, OLD_OUTCOMES)

    _drop_columns(CONVERSATION_COLUMNS)

    # The CHECK first: MySQL refuses to drop a column a CHECK names.
    name, _body = CRM_USER_CHECK
    with _step(f"drop check {name}"):
        if _has_check(ACCOUNT, name):
            _execute(f"ALTER TABLE {ACCOUNT} DROP CHECK {name}")
    with _step(f"make {ACCOUNT}.{PASSWORD_HASH} not nullable"):
        if _column(ACCOUNT, PASSWORD_HASH)[0] == "YES":
            _execute(f"ALTER TABLE {ACCOUNT} MODIFY COLUMN {PASSWORD_HASH} {PASSWORD_TYPE} NOT NULL")
    with _step(f"drop unique key {CRM_USER_UNIQUE}"):
        if _has_index(ACCOUNT, CRM_USER_UNIQUE):
            _execute(f"ALTER TABLE {ACCOUNT} DROP INDEX {CRM_USER_UNIQUE}")
    _drop_columns(ACCOUNT_COLUMNS)

    _drop_columns(CHANNEL_COLUMNS)
