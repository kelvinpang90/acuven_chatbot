"""Customer conversation: the handover state, one row per conversation.

DESIGN_WORKBENCH.md section 5.8, top half, and D-1: the handover state moves out
of the customer record in Redis into MySQL, one row per conversation -- one
customer identity on one channel. Not called `conversation`: the audit tables'
`conversation_id` is another thing (one demo, or one restart); the two meet on
`channel_id` and `customer_ref`, which means here what it means there. The
assignment columns of the bottom half come with a migration of their own.

The table is written out as one CREATE TABLE rather than built from
`app/tenancy/models.py`: the models move on with later migrations, and this one
has to keep building what it built on the day it ran. tests/test_tenancy_db.py
compares the two. One statement, too, so that the foreign keys use the indexes
written beside them instead of MySQL making one of its own for each.

`updated_at` has no database default: the writer gives it, by the rule in
`services/clock.py`, which says why the database's clock will not do. Whether a
row's tenant is its channel's tenant is the writer's to keep; nothing here checks.

The same migration files the audit rows again, by 0003's rule: the old
container goes on writing rows without a channel between 0003 and the switch of
containers. `customer_ref` is filled from `key_id`; and when the industry demo
tenant has exactly one WhatsApp channel, `tenant_id` and `channel_id` from it.
No such channel, or more than one, leaves both empty, and the migration prints
how many rows of each table it left so. No other column is touched.

Run again after failing part way, it carries on: a table information_schema
already shows is not built again, and the filling only touches empty columns. A
failing step raises `ConversationMigrationError` naming the step, the
exception's type and MySQL's error number, and nothing else: MySQL's own words
can quote a row -- a customer's number -- and the deployment log is public.

Downgrading drops `customer_conversation` and nothing else; the audit rows keep
their attribution. The handover state goes with the table, so it is for CI and
development databases only.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLE = "customer_conversation"
AUDIT_TABLES = ("chat_messages", "tool_calls", "model_usage")
# The industry demo tenant, as app/tenancy/seed_demo.py writes it.
DEMO_SLUG = "industry-demo"


def _fk(column: str, target: str, table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_{column} FOREIGN KEY ({column})"
        f" REFERENCES {target} (id) ON DELETE RESTRICT"
    )


CREATE_TABLE = f"""
CREATE TABLE {TABLE} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL,
    customer_ref VARCHAR(64) NOT NULL,
    state VARCHAR(16) NOT NULL DEFAULT 'ai',
    via VARCHAR(16) NULL,
    since DATETIME(3) NULL,
    last_human_at DATETIME(3) NULL,
    expires_at DATETIME(3) NULL,
    hold BOOLEAN NOT NULL DEFAULT 0,
    round_no INT UNSIGNED NOT NULL DEFAULT 0,
    last_message_at DATETIME(3) NULL,
    updated_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{TABLE}_channel_id_customer_ref UNIQUE (channel_id, customer_ref),
    INDEX idx_{TABLE}_tenant_id_updated_at (tenant_id, updated_at),
    INDEX idx_{TABLE}_expires_at (expires_at),
    {_fk("tenant_id", "tenant", TABLE)},
    {_fk("channel_id", "channel", TABLE)},
    CONSTRAINT ck_{TABLE}_state CHECK (state IN ('ai', 'requested', 'human')),
    CONSTRAINT ck_{TABLE}_via CHECK (
        via IN ('customer', 'tool', 'phone_app', 'crm', 'workbench', 'console', 'admin')
    ),
    CONSTRAINT ck_{TABLE}_ai_no_round CHECK (
        state <> 'ai' OR (
            via IS NULL AND since IS NULL AND last_human_at IS NULL
            AND expires_at IS NULL AND hold = 0
        )
    ),
    CONSTRAINT ck_{TABLE}_round_times CHECK (
        state = 'ai' OR (since IS NOT NULL AND expires_at IS NOT NULL)
    )
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
"""


class ConversationMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise ConversationMigrationError(
            f"migration 0004 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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


def upgrade() -> None:
    with _step(f"create table {TABLE}"):
        if not _has_table(TABLE):
            _execute(CREATE_TABLE)

    # 0003's rule, word for word: the rows the old container wrote since.
    for table in AUDIT_TABLES:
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
        for table in AUDIT_TABLES:
            with _step(f"fill {table}.tenant_id and {table}.channel_id"):
                _execute(
                    f"UPDATE {table} SET tenant_id = :tenant_id, channel_id = :channel_id"
                    " WHERE channel_id IS NULL",
                    tenant_id=tenant_id,
                    channel_id=channel_id,
                )
    else:
        left = []
        for table in AUDIT_TABLES:
            with _step(f"count {table} rows without a channel"):
                count = _execute(f"SELECT COUNT(*) FROM {table} WHERE channel_id IS NULL").scalar()
            left.append(f"{table} {count}")
        # Table names and counts only: this goes to the deployment log.
        print(f"0004: rows left without a tenant and channel: {', '.join(left)}")


def downgrade() -> None:
    # For CI and development databases only: the handover state goes with the
    # table. The audit rows, and whose they are, stay as they are.
    with _step(f"drop table {TABLE}"):
        if _has_table(TABLE):
            _execute(f"DROP TABLE {TABLE}")
