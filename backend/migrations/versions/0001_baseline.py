"""Baseline: take over the three audit tables.

The Demo database has had these since the audit log started creating them at
run time, with no `alembic_version` beside them. So every statement is CREATE
TABLE IF NOT EXISTS: over a database that has them, this migration changes
nothing, not a table and not a row.

The statements are a frozen copy of `services/audit.py`'s SCHEMA as it stood
when this baseline was written, not an import of it. A migration has to build
the same tables whatever the app later becomes, and an import would also make
the test comparing the two structures compare the code with itself.

Revision ID: 0001
Revises:
Create Date: 2026-12-06
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS chat_messages (
        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        conversation_id CHAR(36) NOT NULL,
        key_id VARCHAR(64) NOT NULL,
        channel VARCHAR(16) NOT NULL,
        bot_id VARCHAR(32) NOT NULL,
        role VARCHAR(16) NOT NULL,
        content MEDIUMTEXT NOT NULL,
        source VARCHAR(16) NOT NULL DEFAULT 'text',
        created_at DATETIME(3) NOT NULL,
        PRIMARY KEY (id),
        KEY idx_key (key_id, id),
        KEY idx_conversation (conversation_id, id),
        KEY idx_created (created_at)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS tool_calls (
        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        conversation_id CHAR(36) NOT NULL,
        key_id VARCHAR(64) NOT NULL,
        message_id BIGINT UNSIGNED NULL,
        tool VARCHAR(64) NOT NULL,
        tool_use_id VARCHAR(64) NOT NULL,
        input JSON NULL,
        output MEDIUMTEXT NULL,
        duration_ms INT NULL,
        status VARCHAR(16) NOT NULL,
        created_at DATETIME(3) NOT NULL,
        PRIMARY KEY (id),
        KEY idx_conversation (conversation_id, id),
        KEY idx_message (message_id),
        KEY idx_tool (tool, id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS model_usage (
        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        conversation_id CHAR(36) NOT NULL,
        key_id VARCHAR(64) NOT NULL,
        message_id BIGINT UNSIGNED NULL,
        bot_id VARCHAR(32) NOT NULL,
        model VARCHAR(64) NOT NULL,
        input_tokens INT NOT NULL DEFAULT 0,
        output_tokens INT NOT NULL DEFAULT 0,
        cache_write_tokens INT NOT NULL DEFAULT 0,
        cache_read_tokens INT NOT NULL DEFAULT 0,
        -- What this one call cost, priced by app/console/cost.py at the moment
        -- it happened. Stored despite the rule that rates change, because that
        -- is exactly why: re-pricing a two-month-old call at today's rate and
        -- today's exchange rate would answer a question nobody asked. The token
        -- counts beside it are what to re-price from if that is ever wanted.
        cost_myr DECIMAL(12, 6) NOT NULL DEFAULT 0,
        created_at DATETIME(3) NOT NULL,
        PRIMARY KEY (id),
        KEY idx_conversation (conversation_id, id),
        KEY idx_message (message_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
)


def upgrade() -> None:
    for statement in SCHEMA:
        op.execute(statement)


def downgrade() -> None:
    # Nothing to undo: the tables may be older than Alembic, and dropping them
    # would take the audit log's rows with them.
    pass
