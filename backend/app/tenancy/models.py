"""The instance record and the phase-0 tenant tables, column for column.

docs/product/SCHEMA_PHASE0.md sections 2 and 3 are the source; migration 0002
builds the same tables (and 0004 `customer_conversation`, from
DESIGN_WORKBENCH.md section 5.8; 0005 the workbench accounts, sessions, login
record and notices, from sections 5.1 to 5.3 and 5.10), and
tests/test_tenancy_db.py compares them with Alembic's autogenerate so neither
can drift from the other unnoticed. The
migration does not import this module: a migration is frozen once it has run,
and these classes will keep changing with later ones.

Every constraint is named, and every CHECK carries its table's name: MySQL keeps
CHECK names in one namespace per database, and four of these tables have a
`status` column.

The three audit tables are not here. Migrations 0001 and 0003 build them, and
`services/audit.py` writes them with SQL of its own.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    JSON,
    VARBINARY,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# The values CHATBOT_ENV may take. The same two as `app.instance.INSTANCES`,
# copied rather than imported because that module pulls in every router, and the
# migrations import this package; tests/test_tenancy_db.py keeps them equal.
INSTANCES = ("demo", "production")

TENANT_KINDS = ("internal", "customer", "demo")
TENANT_STATUSES = ("active", "suspended", "closed")
HANDOVERS = ("phone_app", "crm_inbox", "workbench")
CHANNEL_KINDS = ("whatsapp",)
REPLY_SCOPES = ("nobody", "listed", "everyone")
BOT_SELECTIONS = ("single", "menu")
ON_OFF = ("active", "disabled")
CONVERSATION_STATES = ("ai", "requested", "human")
# Who started the current round (DESIGN.md section 8.1).
CONVERSATION_VIAS = ("customer", "tool", "phone_app", "crm", "workbench", "console", "admin")
WORKBENCH_ROLES = ("agent", "supervisor")
PRESENCES = ("online", "away")
# An expired temporary password is a `bad_password`; an expired account, `disabled`.
LOGIN_OUTCOMES = ("success", "bad_password", "unknown_user", "disabled", "locked")
NOTICE_KINDS = ("queue_waiting", "reply_timeout", "reclaimed_from_you", "account_changed")

ID = mysql.BIGINT(unsigned=True)
# Written in the container's local time, as the audit tables are (services/clock.py).
MOMENT = mysql.DATETIME(fsp=3)
# Only ever CHAT-008's ciphertext; the plaintext is never stored.
SECRET = VARBINARY(2048)
# MySQL 8 takes an expression default only in parentheses.
EMPTY_JSON_ARRAY = text("(JSON_ARRAY())")

TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


def one_of(column: str, values: tuple[str, ...]) -> str:
    """The body of a CHECK limiting `column` to `values`."""
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class Base(DeclarativeBase):
    pass


class ChatbotInstance(Base):
    """Which instance this database belongs to (DESIGN.md section 4). One row, ever."""

    __tablename__ = "chatbot_instance"
    __table_args__ = (
        CheckConstraint("singleton = 1", name="ck_chatbot_instance_singleton"),
        CheckConstraint(one_of("env", INSTANCES), name="ck_chatbot_instance_env"),
        TABLE_OPTIONS,
    )

    singleton: Mapped[int] = mapped_column(mysql.TINYINT, primary_key=True, autoincrement=False)
    env: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(MOMENT)


class Tenant(Base):
    __tablename__ = "tenant"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_tenant_slug"),
        CheckConstraint(one_of("kind", TENANT_KINDS), name="ck_tenant_kind"),
        CheckConstraint(one_of("status", TENANT_STATUSES), name="ck_tenant_status"),
        CheckConstraint(
            one_of("default_handover", HANDOVERS), name="ck_tenant_default_handover"
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    slug: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    default_handover: Mapped[str] = mapped_column(String(16))
    retention_months: Mapped[int] = mapped_column(
        mysql.SMALLINT(unsigned=True), server_default="12"
    )
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class MetaApp(Base):
    __tablename__ = "meta_app"
    __table_args__ = (
        UniqueConstraint("app_id", name="uq_meta_app_app_id"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    app_id: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(128))
    app_secret_enc: Mapped[bytes] = mapped_column(SECRET)
    verify_token_enc: Mapped[bytes] = mapped_column(SECRET)
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class Channel(Base):
    __tablename__ = "channel"
    __table_args__ = (
        # The inbound routing key (DESIGN.md section 5.2): unique across the
        # instance, not per tenant.
        UniqueConstraint("phone_number_id", name="uq_channel_phone_number_id"),
        CheckConstraint(one_of("kind", CHANNEL_KINDS), name="ck_channel_kind"),
        CheckConstraint(one_of("reply_scope", REPLY_SCOPES), name="ck_channel_reply_scope"),
        CheckConstraint(one_of("handover", HANDOVERS), name="ck_channel_handover"),
        CheckConstraint(
            one_of("bot_selection", BOT_SELECTIONS), name="ck_channel_bot_selection"
        ),
        CheckConstraint(one_of("status", ON_OFF), name="ck_channel_status"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_channel_tenant_id", ondelete="RESTRICT")
    )
    kind: Mapped[str] = mapped_column(String(16))
    meta_app_id: Mapped[int] = mapped_column(
        ID, ForeignKey("meta_app.id", name="fk_channel_meta_app_id", ondelete="RESTRICT")
    )
    phone_number_id: Mapped[str] = mapped_column(String(32))
    waba_id: Mapped[str] = mapped_column(String(32))
    display_number: Mapped[str] = mapped_column(String(20))
    business_token_enc: Mapped[bytes] = mapped_column(SECRET)
    # "0" rather than false(): MySQL reports the default of a BOOLEAN back as
    # '0', and the two have to read the same to the autogenerate comparison.
    coexistence: Mapped[bool] = mapped_column(Boolean, server_default="0")
    reply_scope: Mapped[str] = mapped_column(String(16), server_default="nobody")
    reply_numbers: Mapped[list[str]] = mapped_column(JSON, server_default=EMPTY_JSON_ARRAY)
    admin_numbers: Mapped[list[str]] = mapped_column(JSON, server_default=EMPTY_JSON_ARRAY)
    daily_limit: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True), server_default="100")
    handover: Mapped[str | None] = mapped_column(String(16))
    verification: Mapped[str | None] = mapped_column(String(64))
    bot_selection: Mapped[str] = mapped_column(String(16), server_default="single")
    bot_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("bot.id", name="fk_channel_bot_id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class Bot(Base):
    __tablename__ = "bot"
    __table_args__ = (
        UniqueConstraint("tenant_id", "bot_key", name="uq_bot_tenant_id_bot_key"),
        CheckConstraint(one_of("status", ON_OFF), name="ck_bot_status"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_bot_tenant_id", ondelete="RESTRICT")
    )
    bot_key: Mapped[str] = mapped_column(String(32))
    # Every field of a `BotConfig` (bots/registry.py), as it is.
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class ConfigChange(Base):
    """Who changed what (R-3.5). Insert-only: the service layer neither updates nor deletes."""

    __tablename__ = "config_change"
    __table_args__ = (TABLE_OPTIONS,)

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    # Empty for changes that belong to no tenant, such as a Meta App's.
    tenant_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_config_change_tenant_id", ondelete="RESTRICT")
    )
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[int] = mapped_column(ID)
    # {"column": {"from": ..., "to": ...}}; an encrypted column only ever "changed".
    changes: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(MOMENT)


class CustomerConversation(Base):
    """One conversation: one customer on one channel, and its handover state.

    DESIGN_WORKBENCH.md section 5.8, top half (D-1). Not the audit tables'
    `conversation_id`, which counts a demo or a restart; the two meet on
    `channel_id` and `customer_ref`. That `tenant_id` is the channel's tenant is
    the writer's to keep: no constraint checks it.
    """

    __tablename__ = "customer_conversation"
    __table_args__ = (
        UniqueConstraint(
            "channel_id", "customer_ref", name="uq_customer_conversation_channel_id_customer_ref"
        ),
        Index("idx_customer_conversation_tenant_id_updated_at", "tenant_id", "updated_at"),
        Index("idx_customer_conversation_expires_at", "expires_at"),
        CheckConstraint(
            one_of("state", CONVERSATION_STATES), name="ck_customer_conversation_state"
        ),
        # A NULL passes an IN check, so `via` may also be empty.
        CheckConstraint(one_of("via", CONVERSATION_VIAS), name="ck_customer_conversation_via"),
        # With the AI, no round: nothing of one is left over.
        CheckConstraint(
            "state <> 'ai' OR (via IS NULL AND since IS NULL AND last_human_at IS NULL"
            " AND expires_at IS NULL AND hold = 0)",
            name="ck_customer_conversation_ai_no_round",
        ),
        # In a round, it began and will end: the expiry is always there to wait for.
        CheckConstraint(
            "state = 'ai' OR (since IS NOT NULL AND expires_at IS NOT NULL)",
            name="ck_customer_conversation_round_times",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID,
        ForeignKey("tenant.id", name="fk_customer_conversation_tenant_id", ondelete="RESTRICT"),
    )
    channel_id: Mapped[int] = mapped_column(
        ID,
        ForeignKey("channel.id", name="fk_customer_conversation_channel_id", ondelete="RESTRICT"),
    )
    # The number or BSUID, as the audit tables' column of the same name.
    customer_ref: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), server_default="ai")
    via: Mapped[str | None] = mapped_column(String(16))
    since: Mapped[datetime | None] = mapped_column(MOMENT)
    last_human_at: Mapped[datetime | None] = mapped_column(MOMENT)
    expires_at: Mapped[datetime | None] = mapped_column(MOMENT)
    hold: Mapped[bool] = mapped_column(Boolean, server_default="0")
    round_no: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True), server_default="0")
    last_message_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # No database default: services/clock.py says why the writer gives it.
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class WorkbenchAccount(Base):
    """A colleague's workbench account (DESIGN_WORKBENCH.md section 5.1). Disabled, never deleted."""

    __tablename__ = "workbench_account"
    __table_args__ = (
        # Unique within the tenant, not the instance (D-3).
        UniqueConstraint("tenant_id", "username", name="uq_workbench_account_tenant_id_username"),
        CheckConstraint(one_of("role", WORKBENCH_ROLES), name="ck_workbench_account_role"),
        CheckConstraint(one_of("presence", PRESENCES), name="ck_workbench_account_presence"),
        # An Acuven staff account always expires, and no other account does (D-5).
        CheckConstraint(
            "(platform_staff = 1 AND expires_at IS NOT NULL)"
            " OR (platform_staff = 0 AND expires_at IS NULL)",
            name="ck_workbench_account_platform_staff_expires_at",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_workbench_account_tenant_id", ondelete="RESTRICT")
    )
    username: Mapped[str] = mapped_column(String(32))
    password_hash: Mapped[str] = mapped_column(String(255))
    # Set: the password is a temporary one, good until then.
    temp_password_expires_at: Mapped[datetime | None] = mapped_column(MOMENT)
    role: Mapped[str] = mapped_column(String(16))
    platform_staff: Mapped[bool] = mapped_column(Boolean, server_default="0")
    expires_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # Digits only, as every number here.
    notify_number: Mapped[str | None] = mapped_column(String(20))
    presence: Mapped[str] = mapped_column(String(8), server_default="away")
    idle_due_at: Mapped[datetime | None] = mapped_column(MOMENT)
    last_seen_at: Mapped[datetime | None] = mapped_column(MOMENT)
    last_auto_assigned_at: Mapped[datetime | None] = mapped_column(MOMENT)
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    password_updated_at: Mapped[datetime] = mapped_column(MOMENT)
    disabled_at: Mapped[datetime | None] = mapped_column(MOMENT)


class WorkbenchSession(Base):
    """A signed-in session (section 5.2). Only the token's SHA-256 is kept."""

    __tablename__ = "workbench_session"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_workbench_session_token_hash"),
        Index("idx_workbench_session_tenant_id", "tenant_id"),
        Index("idx_workbench_session_account_id", "account_id"),
        CheckConstraint("expires_at > created_at", name="ck_workbench_session_expires_after_created"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_workbench_session_tenant_id", ondelete="RESTRICT")
    )
    account_id: Mapped[int] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id", name="fk_workbench_session_account_id", ondelete="RESTRICT"
        ),
    )
    token_hash: Mapped[str] = mapped_column(CHAR(64))
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    expires_at: Mapped[datetime] = mapped_column(MOMENT)
    revoked_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # Wrong current passwords given to change the password in this session.
    bad_password_count: Mapped[int] = mapped_column(mysql.TINYINT, server_default="0")


class WorkbenchLoginAttempt(Base):
    """One login attempt (section 5.3). Insert-only; the keys are digests, never the source or name."""

    __tablename__ = "workbench_login_attempt"
    __table_args__ = (
        Index("idx_workbench_login_attempt_throttle_key_occurred_at", "throttle_key", "occurred_at"),
        Index("idx_workbench_login_attempt_source_key_occurred_at", "source_key", "occurred_at"),
        Index("idx_workbench_login_attempt_tenant_id", "tenant_id"),
        Index("idx_workbench_login_attempt_account_id", "account_id"),
        CheckConstraint(one_of("outcome", LOGIN_OUTCOMES), name="ck_workbench_login_attempt_outcome"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(MOMENT)
    throttle_key: Mapped[str] = mapped_column(CHAR(64))
    source_key: Mapped[str] = mapped_column(CHAR(64))
    # Empty when the attempt names no tenant or account that could be told apart.
    tenant_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey("tenant.id", name="fk_workbench_login_attempt_tenant_id", ondelete="RESTRICT"),
    )
    account_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id",
            name="fk_workbench_login_attempt_account_id",
            ondelete="RESTRICT",
        ),
    )
    outcome: Mapped[str] = mapped_column(String(16))


class WorkbenchNotice(Base):
    """A notice on the workbench page (section 5.10).

    Without its conversation and group columns for now: W-04 adds them with the
    tables they point at.
    """

    __tablename__ = "workbench_notice"
    __table_args__ = (
        Index("idx_workbench_notice_tenant_id", "tenant_id"),
        Index("idx_workbench_notice_account_id", "account_id"),
        Index("idx_workbench_notice_subject_account_id", "subject_account_id"),
        CheckConstraint(one_of("kind", NOTICE_KINDS), name="ck_workbench_notice_kind"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_workbench_notice_tenant_id", ondelete="RESTRICT")
    )
    # Who the notice is for.
    account_id: Mapped[int] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id", name="fk_workbench_notice_account_id", ondelete="RESTRICT"
        ),
    )
    kind: Mapped[str] = mapped_column(String(32))
    # The account a notice is about, such as one whose password was reset.
    subject_account_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id",
            name="fk_workbench_notice_subject_account_id",
            ondelete="RESTRICT",
        ),
    )
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    read_at: Mapped[datetime | None] = mapped_column(MOMENT)
    whatsapp_sent_at: Mapped[datetime | None] = mapped_column(MOMENT)
