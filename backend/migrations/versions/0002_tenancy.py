"""Tenancy: the instance record and the phase-0 tenant tables.

docs/product/SCHEMA_PHASE0.md section 3, column for column. Written out here
rather than built from `app/tenancy/models.py`: the models move on with later
migrations, and this one has to keep building what it built on the day it ran.
tests/test_tenancy_db.py compares the two.

The one row written is the instance record, from the CHATBOT_ENV of the process
running the migration; migrations/env.py has already refused any other value.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-06
"""
import os
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}
# In the order they can be created; dropped in reverse, children first.
TABLES = ("chatbot_instance", "tenant", "meta_app", "bot", "channel", "config_change")

HANDOVERS = "('phone_app', 'crm_inbox', 'workbench')"
ON_OFF = "('active', 'disabled')"


# Every key, and every column pointing at one: a foreign key's type has to match.
ID = mysql.BIGINT(unsigned=True)


def _id() -> sa.Column:
    return sa.Column("id", ID, primary_key=True, autoincrement=True)


def _moment(name: str) -> sa.Column:
    return sa.Column(name, mysql.DATETIME(fsp=3), nullable=False)


def _secret(name: str) -> sa.Column:
    return sa.Column(name, sa.VARBINARY(2048), nullable=False)


def _fk(column: str, target: str, table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=f"fk_{table}_{column}", ondelete="RESTRICT"
    )


def _now() -> datetime:
    """The local time, to the millisecond, as the audit tables are written.

    The same rule as `services/clock.py`, restated rather than imported: the
    container's TZ decides, and DATETIME(3) keeps milliseconds, truncated.
    """
    now = datetime.now()
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def upgrade() -> None:
    instance = op.create_table(
        "chatbot_instance",
        sa.Column("singleton", mysql.TINYINT(), primary_key=True, autoincrement=False),
        sa.Column("env", sa.String(16), nullable=False),
        _moment("created_at"),
        sa.CheckConstraint("singleton = 1", name="ck_chatbot_instance_singleton"),
        sa.CheckConstraint("env IN ('demo', 'production')", name="ck_chatbot_instance_env"),
        **TABLE_OPTIONS,
    )

    op.create_table(
        "tenant",
        _id(),
        sa.Column("slug", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("default_handover", sa.String(16), nullable=False),
        sa.Column(
            "retention_months",
            mysql.SMALLINT(unsigned=True),
            nullable=False,
            server_default="12",
        ),
        _moment("created_at"),
        _moment("updated_at"),
        sa.UniqueConstraint("slug", name="uq_tenant_slug"),
        sa.CheckConstraint("kind IN ('internal', 'customer', 'demo')", name="ck_tenant_kind"),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'closed')", name="ck_tenant_status"
        ),
        sa.CheckConstraint(
            f"default_handover IN {HANDOVERS}", name="ck_tenant_default_handover"
        ),
        **TABLE_OPTIONS,
    )

    op.create_table(
        "meta_app",
        _id(),
        sa.Column("app_id", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        _secret("app_secret_enc"),
        _secret("verify_token_enc"),
        _moment("created_at"),
        _moment("updated_at"),
        sa.UniqueConstraint("app_id", name="uq_meta_app_app_id"),
        **TABLE_OPTIONS,
    )

    op.create_table(
        "bot",
        _id(),
        sa.Column("tenant_id", ID, nullable=False),
        sa.Column("bot_key", sa.String(32), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        _moment("created_at"),
        _moment("updated_at"),
        _fk("tenant_id", "tenant", "bot"),
        sa.UniqueConstraint("tenant_id", "bot_key", name="uq_bot_tenant_id_bot_key"),
        sa.CheckConstraint(f"status IN {ON_OFF}", name="ck_bot_status"),
        **TABLE_OPTIONS,
    )

    op.create_table(
        "channel",
        _id(),
        sa.Column("tenant_id", ID, nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("meta_app_id", ID, nullable=False),
        sa.Column("phone_number_id", sa.String(32), nullable=False),
        sa.Column("waba_id", sa.String(32), nullable=False),
        sa.Column("display_number", sa.String(20), nullable=False),
        _secret("business_token_enc"),
        sa.Column("coexistence", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("reply_scope", sa.String(16), nullable=False, server_default="nobody"),
        sa.Column(
            "reply_numbers", sa.JSON(), nullable=False, server_default=sa.text("(JSON_ARRAY())")
        ),
        sa.Column(
            "admin_numbers", sa.JSON(), nullable=False, server_default=sa.text("(JSON_ARRAY())")
        ),
        sa.Column(
            "daily_limit", mysql.INTEGER(unsigned=True), nullable=False, server_default="100"
        ),
        sa.Column("handover", sa.String(16), nullable=True),
        sa.Column("verification", sa.String(64), nullable=True),
        sa.Column("bot_selection", sa.String(16), nullable=False, server_default="single"),
        sa.Column("bot_id", ID, nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        _moment("created_at"),
        _moment("updated_at"),
        _fk("tenant_id", "tenant", "channel"),
        _fk("meta_app_id", "meta_app", "channel"),
        _fk("bot_id", "bot", "channel"),
        sa.UniqueConstraint("phone_number_id", name="uq_channel_phone_number_id"),
        sa.CheckConstraint("kind IN ('whatsapp')", name="ck_channel_kind"),
        sa.CheckConstraint(
            "reply_scope IN ('nobody', 'listed', 'everyone')", name="ck_channel_reply_scope"
        ),
        sa.CheckConstraint(f"handover IN {HANDOVERS}", name="ck_channel_handover"),
        sa.CheckConstraint(
            "bot_selection IN ('single', 'menu')", name="ck_channel_bot_selection"
        ),
        sa.CheckConstraint(f"status IN {ON_OFF}", name="ck_channel_status"),
        **TABLE_OPTIONS,
    )

    op.create_table(
        "config_change",
        _id(),
        sa.Column("tenant_id", ID, nullable=True),
        sa.Column("actor", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_type", sa.String(32), nullable=False),
        sa.Column("target_id", ID, nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        _moment("created_at"),
        _fk("tenant_id", "tenant", "config_change"),
        **TABLE_OPTIONS,
    )

    op.bulk_insert(
        instance,
        [{"singleton": 1, "env": os.environ["CHATBOT_ENV"], "created_at": _now()}],
    )


def downgrade() -> None:
    # For CI and development databases only: this takes the tenants with it.
    for table in reversed(TABLES):
        op.drop_table(table)
