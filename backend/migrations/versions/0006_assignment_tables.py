"""Assignment: the settings, groups, members, categories, record, replies and templates.

DESIGN_WORKBENCH.md sections 5.4, 5.5, 5.6, 5.9, 5.11 and 5.12's
`channel_template`, the new tables of task W-04. Seven new tables and nothing
else: no table already there is touched, so the container from before this
migration runs on as it did. The columns W-04 adds to tables already there
(the conversation's assignment columns, `channel`'s, `chat_messages`' and the
notice's two) come with a migration of their own.

Each table is written out as one CREATE TABLE rather than built from
`app/tenancy/models.py`, for 0004's reasons: the models move on with later
migrations, and one statement lets the foreign keys use the indexes written
beside them. tests/test_tenancy_db.py compares the two.

Where the design leaves a column's type, emptiness or default open, it follows
SCHEMA_PHASE0.md section 2 and the like columns already there: a column of few
values is a VARCHAR with a CHECK and never empty; a reply starts `pending` and
a template `active`; names and languages are never empty; `round_no` is 0004's
INT UNSIGNED, given by the writer; `agent_outbound.sent_at` is empty until the
reply is sent. A member and a template carry no tenant of their own: theirs is
their group's or their channel's.

What the design leaves to the service layer, under the tenant's lock, is not
checked here: that no two groups of a tenant not deleted share a name, that a
tenant has at most ten categories not deleted, that a group and its members
are of one tenant, that the default group is set while a channel assigns.

A channel has at most one active template for each of the two reminders. MySQL
has no partial unique index, so `active_reminder` -- the purpose while the
template is an active reminder, empty otherwise -- is generated from the row,
and unique with the channel. Empty values do not collide: disabled templates
and `agent_reply` ones are not limited.

`created_at` and the other moments have no database default: the writer gives
them, by the rule in `services/clock.py`.

Run again after failing part way, it carries on: a table information_schema
already shows is not built again. A failing step raises
`AssignmentMigrationError` naming the step, the exception's type and MySQL's
error number, and nothing else, as 0004 does.

Downgrading drops the seven tables and nothing else. The settings, groups and
record go with them, so it is for CI and development databases only.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


def _fk(column: str, target: str, table: str) -> str:
    return (
        f"CONSTRAINT fk_{table}_{column} FOREIGN KEY ({column})"
        f" REFERENCES {target} (id) ON DELETE RESTRICT"
    )


ACCOUNT = "workbench_account"
CONVERSATION = "customer_conversation"
GROUP = "agent_group"
MEMBER = "agent_group_member"
CATEGORY = "conversation_category"
SETTINGS = "assignment_settings"
EVENT = "assignment_event"
OUTBOUND = "agent_outbound"
TEMPLATE = "channel_template"

# In the order they are built; dropped in the reverse.
CREATE_TABLES = {
    GROUP: f"""
CREATE TABLE {GROUP} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    name VARCHAR(64) NOT NULL,
    created_at DATETIME(3) NOT NULL,
    deleted_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    INDEX idx_{GROUP}_tenant_id (tenant_id),
    {_fk("tenant_id", "tenant", GROUP)}
) {TABLE_OPTIONS}
""",
    MEMBER: f"""
CREATE TABLE {MEMBER} (
    group_id BIGINT UNSIGNED NOT NULL,
    account_id BIGINT UNSIGNED NOT NULL,
    created_at DATETIME(3) NOT NULL,
    PRIMARY KEY (group_id, account_id),
    INDEX idx_{MEMBER}_account_id (account_id),
    {_fk("group_id", GROUP, MEMBER)},
    {_fk("account_id", ACCOUNT, MEMBER)}
) {TABLE_OPTIONS}
""",
    CATEGORY: f"""
CREATE TABLE {CATEGORY} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    name VARCHAR(24) NOT NULL,
    description VARCHAR(255) NULL,
    group_id BIGINT UNSIGNED NOT NULL,
    position SMALLINT NOT NULL,
    deleted_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    INDEX idx_{CATEGORY}_tenant_id_position (tenant_id, position),
    INDEX idx_{CATEGORY}_group_id (group_id),
    {_fk("tenant_id", "tenant", CATEGORY)},
    {_fk("group_id", GROUP, CATEGORY)}
) {TABLE_OPTIONS}
""",
    SETTINGS: f"""
CREATE TABLE {SETTINGS} (
    tenant_id BIGINT UNSIGNED NOT NULL,
    strategy VARCHAR(16) NOT NULL DEFAULT 'round_robin',
    default_group_id BIGINT UNSIGNED NULL,
    menu_wait_seconds SMALLINT UNSIGNED NOT NULL DEFAULT 120,
    idle_away_seconds SMALLINT UNSIGNED NOT NULL DEFAULT 900,
    reply_timeout_seconds SMALLINT UNSIGNED NOT NULL DEFAULT 300,
    max_auto_assigned SMALLINT UNSIGNED NOT NULL DEFAULT 5,
    updated_at DATETIME(3) NOT NULL,
    PRIMARY KEY (tenant_id),
    INDEX idx_{SETTINGS}_default_group_id (default_group_id),
    {_fk("tenant_id", "tenant", SETTINGS)},
    {_fk("default_group_id", GROUP, SETTINGS)},
    CONSTRAINT ck_{SETTINGS}_strategy CHECK (strategy IN ('round_robin', 'least_busy'))
) {TABLE_OPTIONS}
""",
    EVENT: f"""
CREATE TABLE {EVENT} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    customer_conversation_id BIGINT UNSIGNED NOT NULL,
    round_no INT UNSIGNED NOT NULL,
    kind VARCHAR(16) NOT NULL,
    from_account_id BIGINT UNSIGNED NULL,
    to_account_id BIGINT UNSIGNED NULL,
    from_group_id BIGINT UNSIGNED NULL,
    to_group_id BIGINT UNSIGNED NULL,
    actor_kind VARCHAR(16) NOT NULL,
    actor_account_id BIGINT UNSIGNED NULL,
    reason VARCHAR(32) NULL,
    category_id BIGINT UNSIGNED NULL,
    created_at DATETIME(3) NOT NULL,
    PRIMARY KEY (id),
    INDEX idx_{EVENT}_tenant_id_created_at (tenant_id, created_at),
    INDEX idx_{EVENT}_customer_conversation_id_round_no (customer_conversation_id, round_no),
    INDEX idx_{EVENT}_from_account_id (from_account_id),
    INDEX idx_{EVENT}_to_account_id (to_account_id),
    INDEX idx_{EVENT}_from_group_id (from_group_id),
    INDEX idx_{EVENT}_to_group_id (to_group_id),
    INDEX idx_{EVENT}_actor_account_id (actor_account_id),
    INDEX idx_{EVENT}_category_id (category_id),
    {_fk("tenant_id", "tenant", EVENT)},
    {_fk("customer_conversation_id", CONVERSATION, EVENT)},
    {_fk("from_account_id", ACCOUNT, EVENT)},
    {_fk("to_account_id", ACCOUNT, EVENT)},
    {_fk("from_group_id", GROUP, EVENT)},
    {_fk("to_group_id", GROUP, EVENT)},
    {_fk("actor_account_id", ACCOUNT, EVENT)},
    {_fk("category_id", CATEGORY, EVENT)},
    CONSTRAINT ck_{EVENT}_kind CHECK (
        kind IN ('round_started', 'menu_sent', 'group_set', 'assigned', 'queued', 'transferred',
                 'reclaimed', 'unassigned', 'phone_reply', 'origin_changed', 'round_ended')
    ),
    CONSTRAINT ck_{EVENT}_actor_kind CHECK (
        actor_kind IN ('agent', 'supervisor', 'auto', 'timeout', 'admin_number', 'system')
    )
) {TABLE_OPTIONS}
""",
    OUTBOUND: f"""
CREATE TABLE {OUTBOUND} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    customer_conversation_id BIGINT UNSIGNED NOT NULL,
    account_id BIGINT UNSIGNED NOT NULL,
    idempotency_key VARCHAR(64) NOT NULL,
    body TEXT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'pending',
    round_no INT UNSIGNED NOT NULL,
    created_at DATETIME(3) NOT NULL,
    sent_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{OUTBOUND}_customer_conversation_id_idempotency_key
        UNIQUE (customer_conversation_id, idempotency_key),
    INDEX idx_{OUTBOUND}_tenant_id (tenant_id),
    INDEX idx_{OUTBOUND}_account_id (account_id),
    {_fk("tenant_id", "tenant", OUTBOUND)},
    {_fk("customer_conversation_id", CONVERSATION, OUTBOUND)},
    {_fk("account_id", ACCOUNT, OUTBOUND)},
    CONSTRAINT ck_{OUTBOUND}_status CHECK (status IN ('pending', 'sent', 'failed', 'unknown'))
) {TABLE_OPTIONS}
""",
    TEMPLATE: f"""
CREATE TABLE {TEMPLATE} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    channel_id BIGINT UNSIGNED NOT NULL,
    purpose VARCHAR(16) NOT NULL,
    name VARCHAR(512) NOT NULL,
    language VARCHAR(16) NOT NULL,
    body TEXT NOT NULL,
    slot_count TINYINT UNSIGNED NOT NULL DEFAULT 0,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    active_reminder VARCHAR(16) GENERATED ALWAYS AS (
        CASE WHEN status = 'active' AND purpose IN ('queue_reminder', 'timeout_reminder')
        THEN purpose END
    ) VIRTUAL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{TEMPLATE}_channel_id_name_language UNIQUE (channel_id, name, language),
    CONSTRAINT uq_{TEMPLATE}_channel_id_active_reminder UNIQUE (channel_id, active_reminder),
    {_fk("channel_id", "channel", TEMPLATE)},
    CONSTRAINT ck_{TEMPLATE}_purpose CHECK (
        purpose IN ('agent_reply', 'queue_reminder', 'timeout_reminder')
    ),
    CONSTRAINT ck_{TEMPLATE}_status CHECK (status IN ('active', 'disabled'))
) {TABLE_OPTIONS}
""",
}


class AssignmentMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise AssignmentMigrationError(
            f"migration 0006 failed at {name}: {type(cause).__name__}, MySQL error {code}"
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
    for table, create in CREATE_TABLES.items():
        with _step(f"create table {table}"):
            if not _has_table(table):
                _execute(create)


def downgrade() -> None:
    # For CI and development databases only: the settings, groups and record go
    # with the tables. Every table from before 0006 stays as it is.
    for table in reversed(CREATE_TABLES):
        with _step(f"drop table {table}"):
            if _has_table(table):
                _execute(f"DROP TABLE {table}")
