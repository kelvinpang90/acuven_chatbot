"""The contact form: a card waiting for the customer to fill it in, and the details they filled in.

DESIGN_CONTACT_FORM.md section 12.5, and nothing more: one new table, three
new columns, and two CHECKs let wider.

- `business_action.status` takes `form`, waiting for the customer to fill the
  form in; it is never sent, so it is one of those with no `sent_at`.
  `address_rule`, empty: whether the business system wanted an address when
  the form was made, `none`, `optional` or `required`; empty for a card with no
  form. A `form` always has one.
- `integration_capability.opened_address`, empty, of the same three: what it
  wanted when the capability was opened.
- `integration.contact_daily_limit`, empty, from 1 to 10,000: the integration's
  contacts a day. Empty is 200, in the code.
- `action_contact`: one per card given the customer's details, its
  `invocation_id` the card's and unique, but not a foreign key (the card is
  deleted at its retention, this row is not). `version` is 32 lowercase hex
  digits, new at each write; `ref` the business system's number,
  case-sensitive; `contact_enc` encrypted as every other `_enc` column.

Every moment is DATETIME(3), every key and foreign key column BIGINT UNSIGNED,
every foreign key RESTRICT; "case-sensitive" is `utf8mb4_bin`. The columns
`action_contact` shares with `business_action` are as that table has them. A
column the design does not call empty is NOT NULL, and none has a default.
Only the unique key and the three indexes of section 12.5 are written: the
foreign keys no index begins with get one MySQL makes of its own.

The code from before this migration reads and writes no new table, names the
columns it writes, and writes no `form`, so it runs on as it did while an
upgrade goes on, and after.

The table is one CREATE TABLE, skipped once information_schema shows it. Each
table's change is one ALTER, which MySQL makes all or nothing: on
`business_action`, the new column with its two CHECKs, and the two CHECKs it
lets wider dropped and added again, so the table is never without them. Each
ALTER is skipped once its column is there. Run again after failing part way,
it carries on. A failing step raises `ContactFormMigrationError` naming the
step, the exception's type and MySQL's error number, and nothing else, as 0016
does: the deployment log is public.

Downgrading refuses, raising `ContactFormDowngradeRefused` before any DDL,
while `action_contact` has a row, a card is a `form`, or any of the three new
columns has a value: 0019 has no place for them, and nothing is deleted for
anyone. The refusal names each table and the ids in it, and nothing else.
Otherwise it takes each table's change back in one ALTER, the two CHECKs put
back as 0016 wrote them, and drops the table, each skipped once done, as
safely run again; every table is then as 0019 made it.

Revision ID: 0020
Revises: 0019
Create Date: 2027-01-02
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
# The same as every `_enc` column already there.
SECRET = "VARBINARY(2048)"
CASE_SENSITIVE = "CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"

INTEGRATION = "integration"
CAPABILITY = "integration_capability"
ACTION = "business_action"
CONTACT = "action_contact"
FORM = "form"

# 0016's, in its order.
OLD_STATUSES = (
    "draft",
    "sending",
    "unknown",
    "pending",
    "done",
    "failed",
    "approved",
    "rejected",
    "lapsed",
    "cancelled",
    "expired",
)
OLD_UNSENT = ("draft", "cancelled", "expired")
# In app/tenancy/models.py's order: `form` first.
STATUSES = (FORM, *OLD_STATUSES)
UNSENT = (FORM, *OLD_UNSENT)
ADDRESS_RULES = ("none", "optional", "required")
LIMITS = (1, 10000)


def _named(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _fk(column: str, target: str) -> str:
    return (
        f"CONSTRAINT fk_{CONTACT}_{column} FOREIGN KEY ({column})"
        f" REFERENCES {target} (id) ON DELETE RESTRICT"
    )


CREATE_CONTACT = f"""
CREATE TABLE {CONTACT} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    integration_id BIGINT UNSIGNED NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL,
    conversation_id CHAR(36) NOT NULL,
    subject VARCHAR(128) {CASE_SENSITIVE} NULL,
    capability VARCHAR(48) NOT NULL,
    invocation_id VARCHAR(36) {CASE_SENSITIVE} NOT NULL,
    version CHAR(32) NOT NULL,
    ref VARCHAR(100) {CASE_SENSITIVE} NULL,
    contact_enc {SECRET} NOT NULL,
    created_at DATETIME(3) NOT NULL,
    sent_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{CONTACT}_invocation_id UNIQUE (invocation_id),
    INDEX idx_{CONTACT}_tenant_id_ref (tenant_id, ref),
    INDEX idx_{CONTACT}_tenant_id_subject (tenant_id, subject),
    INDEX idx_{CONTACT}_tenant_id_sent_at (tenant_id, sent_at),
    {_fk("tenant_id", "tenant")},
    {_fk("integration_id", INTEGRATION)},
    {_fk("channel_id", "channel")},
    CONSTRAINT ck_{CONTACT}_version CHECK (REGEXP_LIKE(version, '^[0-9a-f]{{32}}$', 'c'))
) {TABLE_OPTIONS}
"""

STATUS_CHECK = f"ck_{ACTION}_status"
SENT_CHECK = f"ck_{ACTION}_sent_at"


def _status_checks(statuses: tuple[str, ...], unsent: tuple[str, ...]) -> list[str]:
    """The two CHECKs this migration lets wider, dropped and added again in the same statement."""
    return [
        f"DROP CHECK {STATUS_CHECK}",
        f"ADD CONSTRAINT {STATUS_CHECK} CHECK (status IN ({_named(statuses)}))",
        f"DROP CHECK {SENT_CHECK}",
        f"ADD CONSTRAINT {SENT_CHECK} CHECK ((status IN ({_named(unsent)})) = (sent_at IS NULL))",
    ]


# Each table's new column and the CHECKs on it, added in this order and taken
# back in the reverse. A NULL compared makes a CHECK pass, so each new column
# may be empty.
NEW_COLUMNS = {
    ACTION: (
        "address_rule",
        "VARCHAR(8) NULL",
        {
            f"ck_{ACTION}_address_rule": f"address_rule IN ({_named(ADDRESS_RULES)})",
            f"ck_{ACTION}_form": f"status <> '{FORM}' OR address_rule IS NOT NULL",
        },
    ),
    CAPABILITY: (
        "opened_address",
        "VARCHAR(8) NULL",
        {f"ck_{CAPABILITY}_opened_address": f"opened_address IN ({_named(ADDRESS_RULES)})"},
    ),
    INTEGRATION: (
        "contact_daily_limit",
        "INT UNSIGNED NULL",
        {f"ck_{INTEGRATION}_contact_daily_limit": f"contact_daily_limit BETWEEN {LIMITS[0]} AND {LIMITS[1]}"},
    ),
}


class ContactFormMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class ContactFormDowngradeRefused(ContactFormMigrationError):
    """Downgrading would leave rows or values 0019 has no place for; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise ContactFormMigrationError(
            f"migration 0020 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def _ids(sql: str) -> list[int]:
    return [row[0] for row in _execute(sql)]


def upgrade() -> None:
    with _step(f"create table {CONTACT}"):
        if not _has_table(CONTACT):
            _execute(CREATE_CONTACT)
    for table, (column, shape, checks) in NEW_COLUMNS.items():
        with _step(f"add {column} to {table}"):
            if _has_column(table, column):
                continue
            clauses = [
                f"ADD COLUMN {column} {shape}",
                *(f"ADD CONSTRAINT {name} CHECK ({body})" for name, body in checks.items()),
            ]
            if table == ACTION:
                clauses += _status_checks(STATUSES, UNSENT)
            _execute(f"ALTER TABLE {table} " + ", ".join(clauses))


def downgrade() -> None:
    found = []
    with _step(f"look for {CONTACT} rows, {FORM} cards and values in the new columns"):
        if _has_table(CONTACT):
            rows = _ids(f"SELECT id FROM {CONTACT} ORDER BY id")
            if rows:
                found.append(f"{CONTACT} id(s) {', '.join(map(str, rows))} are still there")
        rows = _ids(f"SELECT id FROM {ACTION} WHERE status = '{FORM}' ORDER BY id")
        if rows:
            found.append(f"{ACTION} id(s) {', '.join(map(str, rows))} are a {FORM}")
        for table, (column, _, _) in NEW_COLUMNS.items():
            if not _has_column(table, column):
                continue
            rows = _ids(f"SELECT id FROM {table} WHERE {column} IS NOT NULL ORDER BY id")
            if rows:
                found.append(f"{table} id(s) {', '.join(map(str, rows))} still have {column}")
    if found:
        raise ContactFormDowngradeRefused(
            "migration 0020 will not downgrade, and changed nothing: "
            + "; ".join(found)
            + ", and 0019 has no place for them"
        )
    for table, (column, _, checks) in reversed(NEW_COLUMNS.items()):
        with _step(f"take {column} out of {table}"):
            if not _has_column(table, column):
                continue
            # The CHECKs naming the column go before it, in the same statement.
            clauses = [*(f"DROP CHECK {name}" for name in reversed(checks)), f"DROP COLUMN {column}"]
            if table == ACTION:
                clauses += _status_checks(OLD_STATUSES, OLD_UNSENT)
            _execute(f"ALTER TABLE {table} " + ", ".join(clauses))
    with _step(f"drop table {CONTACT}"):
        if _has_table(CONTACT):
            _execute(f"DROP TABLE {CONTACT}")
