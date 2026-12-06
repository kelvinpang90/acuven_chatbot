"""The instance record and the phase-0 tenant tables, column for column.

docs/product/SCHEMA_PHASE0.md sections 2 and 3 are the source; migration 0002
builds the same tables, and tests/test_tenancy_db.py compares the two with
Alembic's autogenerate so neither can drift from the other unnoticed. The
migration does not import this module: a migration is frozen once it has run,
and these classes will keep changing with later ones.

Every constraint is named, and every CHECK carries its table's name: MySQL keeps
CHECK names in one namespace per database, and four of these tables have a
`status` column.

The three audit tables are not here. Migration 0001 owns them, but until
CHAT-017 moves the audit log onto them, `services/audit.py` is what describes
them.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    VARBINARY,
    Boolean,
    CheckConstraint,
    ForeignKey,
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
