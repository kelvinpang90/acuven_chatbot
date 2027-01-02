"""The instance record and the phase-0 tenant tables, column for column.

docs/product/SCHEMA_PHASE0.md sections 2 and 3 are the source; migration 0002
builds the same tables (and 0004 `customer_conversation`, from
DESIGN_WORKBENCH.md section 5.8; 0005 the workbench accounts, sessions, login
record and notices, from sections 5.1 to 5.3 and 5.10; 0006 the assignment
settings, groups, members, categories, record, replies and templates, from
sections 5.4 to 5.6, 5.9, 5.11 and 5.12; 0007 the columns those sections add to
tables already there, from sections 5.7, 5.8's bottom half and 5.10; 0008 the
moment the customer last wrote, from section 5.8 and D-30; 0009 the day the
daily cleanup last ran, from section 7.3 and D-22; 0010 the columns linking to
the CRM, from DESIGN_CRM_LINK.md section 5; 0014 the handovers without
`crm_inbox`, from that section's last row; 0015 the web chat channel, from
DESIGN_WEB_CHAT.md section 4.1 and section 13, rule 1; 0016 the business
systems' integrations, keys, capabilities and writes, and the channel's
identity keys, from DESIGN_INTEGRATION.md sections 4 and 15.1; 0017 the
packs an integration should have, its acceptance results and the role a
capability was opened with, from DESIGN_CAPABILITY_PACKS.md section 13.3;
0018 the ordering links' hosts and every pack an acceptance result may be
of, from DESIGN_MORE_PACKS.md section 12.3; 0019 the self-service content's
draft, every version published and every upload, from
DESIGN_SELF_SERVICE_CONTENT.md section 15.5; 0020 the contact form's
`form` cards, address rules, daily limit and the details filled in, from
DESIGN_CONTACT_FORM.md section 12.5), and
tests/test_tenancy_db.py compares them with Alembic's autogenerate so neither
can drift from the other unnoticed. The
migration does not import this module: a migration is frozen once it has run,
and these classes will keep changing with later ones.

Every constraint is named, and every CHECK carries its table's name: MySQL keeps
CHECK names in one namespace per database, and many of these tables have a
`status` column.

The three audit tables are not here. Migrations 0001 and 0003 build them (and
0007 adds `chat_messages.agent_account_id`), and `services/audit.py` writes
them with SQL of its own.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    JSON,
    TEXT,
    VARBINARY,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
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
HANDOVERS = ("phone_app", "workbench")
# A web chat channel hands over to no one and only gives the WhatsApp link
# (DESIGN_WEB_CHAT.md D-3). Only `channel.handover`'s CHECK takes it: a tenant's
# default and a WhatsApp channel's are one of `HANDOVERS`.
WHATSAPP_LINK = "whatsapp_link"
CHANNEL_HANDOVERS = (*HANDOVERS, WHATSAPP_LINK)
CHANNEL_KINDS = ("whatsapp", "webchat")
# The columns only a WhatsApp channel has, and those only a web chat channel has (D-1, D-2).
META_COLUMNS = ("meta_app_id", "phone_number_id", "waba_id", "display_number", "business_token_enc")
WEBCHAT_COLUMNS = ("site_key", "allowed_origins", "contact_number", "privacy_url", "site_daily_limit")
REPLY_SCOPES = ("nobody", "listed", "everyone")
BOT_SELECTIONS = ("single", "menu")
ON_OFF = ("active", "disabled")
CONVERSATION_STATES = ("ai", "requested", "human")
# Who started the current round (DESIGN.md section 8.1).
CONVERSATION_VIAS = ("customer", "tool", "phone_app", "crm", "workbench", "console", "admin")
# What began a round that is assigned (R-9.15).
ROUND_ORIGINS = ("customer", "staff")
WORKBENCH_ROLES = ("agent", "supervisor")
PRESENCES = ("online", "away")
# An expired temporary password is a `bad_password`; an expired account, `disabled`.
# The CRM token's four (DESIGN_CRM_LINK.md section 6.2), added by migration 0010:
# an expired one, signed right, is not counted towards the lock, so it has an
# outcome of its own (section 15, rule 1).
LOGIN_OUTCOMES = (
    "success",
    "bad_password",
    "unknown_user",
    "disabled",
    "locked",
    "crm_token_invalid",
    "crm_token_reused",
    "crm_token_expired",
    "crm_user_unlinked",
)
NOTICE_KINDS = ("queue_waiting", "reply_timeout", "reclaimed_from_you", "account_changed")
# The base way of choosing a colleague (R-9.21).
STRATEGIES = ("round_robin", "least_busy")
ASSIGNMENT_EVENT_KINDS = (
    "round_started",
    "menu_sent",
    "group_set",
    "assigned",
    "queued",
    "transferred",
    "reclaimed",
    "unassigned",
    "phone_reply",
    "origin_changed",
    "round_ended",
)
ACTOR_KINDS = ("agent", "supervisor", "auto", "timeout", "admin_number", "system")
# `failed` only when Meta said no; no answer at all is `unknown` (D-18).
OUTBOUND_STATUSES = ("pending", "sent", "failed", "unknown")
TEMPLATE_PURPOSES = ("agent_reply", "queue_reminder", "timeout_reminder", "person_waiting")
# The purposes a channel has at most one active template for.
REMINDER_PURPOSES = ("queue_reminder", "timeout_reminder", "person_waiting")
# A web chat channel's identity token keys (DESIGN_INTEGRATION.md section 4),
# the current and the previous one; both empty: it knows no members.
IDENTITY_KEY_COLUMNS = ("identity_key_enc", "identity_key_previous_enc")
# An integration starts disabled (section 3.1).
INTEGRATION_STATUSES = ON_OFF
# `outbound`: we sign with it; `inbound`: the business system does (I-7).
KEY_DIRECTIONS = ("outbound", "inbound")
KEY_STATUSES = ("next", "current", "previous", "revoked")
# A revoked key keeps its row and loses its ciphertext.
REVOKED = "revoked"
# From the lowest to the highest (section 15.3).
RISKS = ("read", "write_low", "write_confirm")
# What a write may be: a read is never a `business_action`.
WRITE_RISKS = ("write_low", "write_confirm")
# Section 7.2's, in its order, after DESIGN_CONTACT_FORM.md's `form` (5.1),
# added by migration 0020: waiting for the customer to fill the form in.
FORM = "form"
ACTION_STATUSES = (
    FORM,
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
# Never sent: these have no `sent_at`, and every other one has.
UNSENT_ACTION_STATUSES = (FORM, "draft", "cancelled", "expired")
# Whether a business system wants the customer's address (DESIGN_CONTACT_FORM.md
# G-3). The same three as `app.integrations.contacts.ADDRESS_RULES`, copied for
# the reason `INSTANCES` is; tests/test_tenancy_db.py keeps them equal.
ADDRESS_RULES = ("none", "optional", "required")
# An integration's contacts a day (section 12.5); empty is the code's 200.
CONTACT_DAILY_LIMITS = (1, 10000)
# The packs `integration_acceptance.pack`'s CHECK takes, since migration 0018:
# all of DESIGN_MORE_PACKS.md section 2's, in its order, so that no later
# batch has to change the database. Only that CHECK reads it. Which packs the
# code takes is `app.integrations.packs.PACKS`'s alone, never this list's.
STORABLE_PACKS = (
    "catalog",
    "orders",
    "refunds",
    "delivery",
    "outlets",
    "ordering",
    "ordering_direct",
    "enquiry",
    "quotes",
    "service",
    "documents",
    "billing",
    "membership",
    "booking",
    "stay",
)
# An acceptance run's result for a pack (section 13.6).
ACCEPTANCE_RESULTS = ("passed", "failed", "unverified")
# The restricted categories a tenant may open (section 13.5), as
# `app.integrations.answers.OPENABLE` has them; the only values of
# `integration.allowed_restricted`.
OPENABLE_RESTRICTED = ("alcohol", "otc_medicine")
# Who manages a bot's content (DESIGN_SELF_SERVICE_CONTENT.md section 15.5):
# the page, or Acuven's commands.
CONTENT_MANAGERS = ("page", "command")
PAGE_MANAGED = "page"
# The conflict check of a draft's revision; only `unavailable` has a reason.
CHECK_STATES = ("waiting", "checking", "done", "unavailable")
CHECK_UNAVAILABLE = "unavailable"
# What made a version. Only a `restore` has the version it came from; a
# `handover` has no content, and the `CONTENT_BUILT` always have.
VERSION_SOURCES = ("publish", "restore", "handover", "rebuild")
RESTORE_SOURCE = "restore"
HANDOVER_SOURCE = "handover"
CONTENT_BUILT = ("publish", "rebuild")
# An upload's file, as its first bytes say, and how far it got.
UPLOAD_KINDS = ("xlsx", "pdf", "docx")
UPLOAD_STATUSES = ("processing", "ready", "failed")
UPLOAD_PROCESSING = "processing"
UPLOAD_READY = "ready"
UPLOAD_FAILED = "failed"
# Why a ready upload's result was cleared.
UPLOAD_CLOSED = ("applied", "discarded", "expired")

ID =mysql.BIGINT(unsigned=True)
# Written in the container's local time, as the audit tables are (services/clock.py).
MOMENT = mysql.DATETIME(fsp=3)
# Only ever CHAT-008's ciphertext; the plaintext is never stored.
SECRET = VARBINARY(2048)
# A CRM user's reference (DESIGN_CRM_LINK.md section 5): the same person only
# byte for byte, where the tables' own collation ignores case.
CRM_REF = String(64, collation="utf8mb4_bin")
# "Case-sensitive" in DESIGN_INTEGRATION.md section 15.1.
CASE_SENSITIVE = "utf8mb4_bin"
# A JSON column that may be empty: None is stored as SQL's NULL, not JSON's
# null, which neither an IS NULL in a CHECK nor a reader would take for empty.
NULLABLE_JSON = JSON(none_as_null=True)
# The same for a JSON column that may not be empty: None is sent as SQL's
# NULL, which the column refuses, rather than stored as JSON's null.
REQUIRED_JSON = JSON(none_as_null=True)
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


def all_are(condition: str, columns: tuple[str, ...]) -> str:
    """`condition` (such as "IS NULL") of every one of `columns`, joined by AND."""
    return " AND ".join(f"{column} {condition}" for column in columns)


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
    # The day the daily cleanup last ran (DESIGN_WORKBENCH.md section 7.3, D-22),
    # added by migration 0009. Empty: it has not run yet.
    daily_cleanup_on: Mapped[date | None] = mapped_column(Date)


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
        # Any number of web chat channels, which have none, share no value.
        UniqueConstraint("phone_number_id", name="uq_channel_phone_number_id"),
        # The web chat's public identifier, unique across the instance too.
        UniqueConstraint("site_key", name="uq_channel_site_key"),
        CheckConstraint(one_of("kind", CHANNEL_KINDS), name="ck_channel_kind"),
        CheckConstraint(one_of("reply_scope", REPLY_SCOPES), name="ck_channel_reply_scope"),
        CheckConstraint(one_of("handover", CHANNEL_HANDOVERS), name="ck_channel_handover"),
        CheckConstraint(
            one_of("bot_selection", BOT_SELECTIONS), name="ck_channel_bot_selection"
        ),
        CheckConstraint(one_of("status", ON_OFF), name="ck_channel_status"),
        # By kind, as "not this kind, or all of these" (DESIGN_WEB_CHAT.md section
        # 13, rule 1). A NULL compared makes a CHECK pass, so each comparison of a
        # column that may be empty says first whether it is.
        CheckConstraint(
            f"kind <> 'whatsapp' OR ({all_are('IS NOT NULL', META_COLUMNS)}"
            f" AND {all_are('IS NULL', WEBCHAT_COLUMNS)}"
            f" AND (handover IS NULL OR handover <> '{WHATSAPP_LINK}'))",
            name="ck_channel_whatsapp_fields",
        ),
        CheckConstraint(
            f"kind <> 'webchat' OR ({all_are('IS NULL', META_COLUMNS)}"
            f" AND {all_are('IS NOT NULL', WEBCHAT_COLUMNS)}"
            f" AND handover IS NOT NULL AND handover = '{WHATSAPP_LINK}'"
            " AND bot_selection = 'single' AND bot_id IS NOT NULL"
            " AND coexistence = 0 AND assignment_enabled = 0 AND crm_linked = 0)",
            name="ck_channel_webchat_fields",
        ),
        # Only a web chat channel knows members, and a previous key only beside
        # a current one (DESIGN_INTEGRATION.md section 15.1).
        CheckConstraint(
            f"(kind = 'webchat' OR ({all_are('IS NULL', IDENTITY_KEY_COLUMNS)}))"
            " AND (identity_key_previous_enc IS NULL OR identity_key_enc IS NOT NULL)",
            name="ck_channel_identity_keys",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_channel_tenant_id", ondelete="RESTRICT")
    )
    kind: Mapped[str] = mapped_column(String(16))
    # The five Meta columns: a WhatsApp channel's, empty on a web chat channel
    # since migration 0015.
    meta_app_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("meta_app.id", name="fk_channel_meta_app_id", ondelete="RESTRICT")
    )
    phone_number_id: Mapped[str | None] = mapped_column(String(32))
    waba_id: Mapped[str | None] = mapped_column(String(32))
    display_number: Mapped[str | None] = mapped_column(String(20))
    business_token_enc: Mapped[bytes | None] = mapped_column(SECRET)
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
    # Whether conversations on the channel are assigned (R-9.1).
    assignment_enabled: Mapped[bool] = mapped_column(Boolean, server_default="0")
    # Linked to the CRM (DESIGN_CRM_LINK.md section 5), added by migration 0010.
    crm_linked: Mapped[bool] = mapped_column(Boolean, server_default="0")
    # A web chat channel's (DESIGN_WEB_CHAT.md section 4.1), added by migration
    # 0015, empty on a WhatsApp channel. No database default: the daily limit's
    # is in the code, or every WhatsApp channel would get one too.
    site_key: Mapped[str | None] = mapped_column(String(32))
    # The sites that may embed the window.
    allowed_origins: Mapped[list[str] | None] = mapped_column(JSON)
    # Where "continue on WhatsApp" goes: digits only, as `display_number`.
    contact_number: Mapped[str | None] = mapped_column(String(20))
    privacy_url: Mapped[str | None] = mapped_column(String(512))
    site_daily_limit: Mapped[int | None] = mapped_column(mysql.INTEGER(unsigned=True))
    # The keys a web chat channel's identity tokens are signed with
    # (DESIGN_INTEGRATION.md section 4), added by migration 0016. Empty: the
    # channel knows no members. The previous one is still taken while the site
    # moves to the current one (I-7).
    identity_key_enc: Mapped[bytes | None] = mapped_column(SECRET)
    identity_key_previous_enc: Mapped[bytes | None] = mapped_column(SECRET)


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

    DESIGN_WORKBENCH.md section 5.8: the top half (D-1), and the bottom half's
    assignment, set only on a channel that assigns. Not the audit tables'
    `conversation_id`, which counts a demo or a restart; the two meet on
    `channel_id` and `customer_ref`. That `tenant_id` is the channel's tenant,
    and the group's and colleagues' too, is the writer's to keep: no
    constraint checks it.
    """

    __tablename__ = "customer_conversation"
    __table_args__ = (
        UniqueConstraint(
            "channel_id", "customer_ref", name="uq_customer_conversation_channel_id_customer_ref"
        ),
        Index("idx_customer_conversation_tenant_id_updated_at", "tenant_id", "updated_at"),
        Index("idx_customer_conversation_expires_at", "expires_at"),
        # Counting a colleague's conversations.
        Index("idx_customer_conversation_tenant_id_assignee_id", "tenant_id", "assignee_id"),
        Index("idx_customer_conversation_tenant_id_queued_at", "tenant_id", "queued_at"),
        Index("idx_customer_conversation_grouping_due_at", "grouping_due_at"),
        Index("idx_customer_conversation_reply_due_at", "reply_due_at"),
        # One for each foreign key, so MySQL makes none of its own.
        Index("idx_customer_conversation_group_id", "group_id"),
        Index("idx_customer_conversation_assignee_id", "assignee_id"),
        Index("idx_customer_conversation_round_last_replier_id", "round_last_replier_id"),
        Index("idx_customer_conversation_last_agent_id", "last_agent_id"),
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
        # The assignment, by section 5.8's numbering. A NULL passes an IN check.
        CheckConstraint(
            one_of("round_origin", ROUND_ORIGINS), name="ck_customer_conversation_round_origin"
        ),
        # 1. Waiting for a group, queued or with a colleague: at most one; a menu
        # only while waiting for a group.
        CheckConstraint(
            "(grouping_due_at IS NOT NULL) + (queued_at IS NOT NULL) + (assignee_id IS NOT NULL) <= 1"
            " AND (menu_options IS NULL OR grouping_due_at IS NOT NULL)",
            name="ck_customer_conversation_one_place",
        ),
        # 2.
        CheckConstraint(
            "(assigned_at IS NULL) = (assignee_id IS NULL)"
            " AND (reply_due_at IS NULL OR assignee_id IS NOT NULL)",
            name="ck_customer_conversation_assignment",
        ),
        # 3, first sentence: a round not assigned (D-23) keeps nothing of
        # assignment but the colleague before.
        CheckConstraint(
            "round_origin IS NOT NULL OR ("
            "group_id IS NULL AND grouping_due_at IS NULL AND menu_options IS NULL"
            " AND queued_at IS NULL AND assignee_id IS NULL AND assigned_at IS NULL"
            " AND reply_due_at IS NULL AND phone_touched = 0 AND round_last_replier_id IS NULL)",
            name="ck_customer_conversation_without_origin",
        ),
        # 3, second sentence.
        CheckConstraint(
            "state <> 'ai' OR round_origin IS NULL", name="ck_customer_conversation_ai_no_origin"
        ),
        # 4.
        CheckConstraint(
            "phone_touched = 0 OR (queued_at IS NULL AND grouping_due_at IS NULL AND reply_due_at IS NULL)",
            name="ck_customer_conversation_phone_touched",
        ),
        # 5. A round the customer asked for, no phone reply in it: exactly one place.
        CheckConstraint(
            "round_origin IS NULL OR round_origin <> 'customer' OR phone_touched = 1"
            " OR (grouping_due_at IS NOT NULL) + (queued_at IS NOT NULL) + (assignee_id IS NOT NULL) = 1",
            name="ck_customer_conversation_customer_round",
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
    # Empty while a round goes on: the round is not assigned (D-23).
    round_origin: Mapped[str | None] = mapped_column(String(8))
    group_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey("agent_group.id", name="fk_customer_conversation_group_id", ondelete="RESTRICT"),
    )
    # Set: no group yet; when it goes to the default group.
    grouping_due_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # The categories of the menu sent, in its order.
    menu_options: Mapped[list[int] | None] = mapped_column(JSON)
    # Set: in the queue, since then (R-9.27).
    queued_at: Mapped[datetime | None] = mapped_column(MOMENT)
    assignee_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id", name="fk_customer_conversation_assignee_id", ondelete="RESTRICT"
        ),
    )
    assigned_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # Set: waiting for the first reply; when it is taken back (R-9.26).
    reply_due_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # A phone reply or `#hold` in this round (R-9.29).
    phone_touched: Mapped[bool] = mapped_column(Boolean, server_default="0")
    round_last_replier_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id",
            name="fk_customer_conversation_round_last_replier_id",
            ondelete="RESTRICT",
        ),
    )
    # The colleague before (R-9.17), kept from round to round.
    last_agent_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey(
            "workbench_account.id", name="fk_customer_conversation_last_agent_id", ondelete="RESTRICT"
        ),
    )
    # When the customer last wrote (D-30), added by migration 0008. Empty reads
    # as the 24-hour window closed. No index: read with the row, never to find one.
    last_customer_message_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # The CRM's owner of the conversation and when the CRM set it
    # (DESIGN_CRM_LINK.md section 6.1), added by migration 0010. The moment is
    # the CRM's, in UTC, not the container's local time of the other moments
    # here: compared only with the CRM's moments, never with this database's.
    crm_owner_ref: Mapped[str | None] = mapped_column(CRM_REF)
    crm_owner_set_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # Anything of it was pushed to the CRM; never cleared (section 6.5).
    crm_pushed: Mapped[bool] = mapped_column(Boolean, server_default="0")
    # When the colleagues' latest WhatsApp notice that this customer waits was
    # taken up (DESIGN_WAITING_NOTICE.md), added by migration 0013. Kept after
    # the round; one from before `since` is an earlier round's.
    person_noticed_at: Mapped[datetime | None] = mapped_column(MOMENT)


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
        # One account for a CRM user in a tenant; any number not bound to one.
        UniqueConstraint(
            "tenant_id", "crm_user_ref", name="uq_workbench_account_tenant_id_crm_user_ref"
        ),
        # Not bound to a CRM user: a password. Bound: none, and not Acuven staff's
        # (DESIGN_CRM_LINK.md section 5).
        CheckConstraint(
            "(crm_user_ref IS NULL AND password_hash IS NOT NULL)"
            " OR (crm_user_ref IS NOT NULL AND password_hash IS NULL AND platform_staff = 0)",
            name="ck_workbench_account_crm_user_ref",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(
        ID, ForeignKey("tenant.id", name="fk_workbench_account_tenant_id", ondelete="RESTRICT")
    )
    username: Mapped[str] = mapped_column(String(32))
    # Empty only for an account bound to a CRM user, who signs in from the CRM.
    password_hash: Mapped[str | None] = mapped_column(String(255))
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
    # The CRM user the account is bound to, added by migration 0010.
    crm_user_ref: Mapped[str | None] = mapped_column(CRM_REF)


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
    # 32 characters since migration 0010: three of the CRM token's outcomes need more than 16.
    outcome: Mapped[str] = mapped_column(String(32))


class WorkbenchNotice(Base):
    """A notice on the workbench page (section 5.10)."""

    __tablename__ = "workbench_notice"
    __table_args__ = (
        Index("idx_workbench_notice_tenant_id", "tenant_id"),
        Index("idx_workbench_notice_account_id", "account_id"),
        Index("idx_workbench_notice_subject_account_id", "subject_account_id"),
        Index("idx_workbench_notice_customer_conversation_id", "customer_conversation_id"),
        Index("idx_workbench_notice_group_id", "group_id"),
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
    # The conversation and the group a notice is about, added by migration 0007.
    customer_conversation_id: Mapped[int | None] = mapped_column(
        ID,
        ForeignKey(
            "customer_conversation.id",
            name="fk_workbench_notice_customer_conversation_id",
            ondelete="RESTRICT",
        ),
    )
    group_id: Mapped[int | None] = mapped_column(
        ID, ForeignKey("agent_group.id", name="fk_workbench_notice_group_id", ondelete="RESTRICT")
    )


def _fk(target: str, table: str, column: str) -> ForeignKey:
    return ForeignKey(f"{target}.id", name=f"fk_{table}_{column}", ondelete="RESTRICT")


class AgentGroup(Base):
    """A group of colleagues (section 5.5). Deleted by marking, so the record still names it.

    That no two groups of a tenant not deleted share a name is the service
    layer's to keep, under the tenant's lock.
    """

    __tablename__ = "agent_group"
    __table_args__ = (
        Index("idx_agent_group_tenant_id", "tenant_id"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    name: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    deleted_at: Mapped[datetime | None] = mapped_column(MOMENT)


class AgentGroupMember(Base):
    """A colleague in a group (section 5.5).

    The tenant is the group's; that the account's is the same is the service
    layer's to keep.
    """

    __tablename__ = "agent_group_member"
    __table_args__ = (
        Index("idx_agent_group_member_account_id", "account_id"),
        TABLE_OPTIONS,
    )

    group_id: Mapped[int] = mapped_column(
        ID, _fk("agent_group", __tablename__, "group_id"), primary_key=True, autoincrement=False
    )
    account_id: Mapped[int] = mapped_column(
        ID, _fk("workbench_account", __tablename__, "account_id"), primary_key=True, autoincrement=False
    )
    created_at: Mapped[datetime] = mapped_column(MOMENT)


class ConversationCategory(Base):
    """A kind of conversation and the group it goes to (section 5.6).

    At most ten not deleted in a tenant: the service layer's to keep, under the
    tenant's lock.
    """

    __tablename__ = "conversation_category"
    __table_args__ = (
        Index("idx_conversation_category_tenant_id_position", "tenant_id", "position"),
        Index("idx_conversation_category_group_id", "group_id"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    # Shown in the category menu (D-13).
    name: Mapped[str] = mapped_column(String(24))
    # One sentence for the model.
    description: Mapped[str | None] = mapped_column(String(255))
    group_id: Mapped[int] = mapped_column(ID, _fk("agent_group", __tablename__, "group_id"))
    # The place in the menu.
    position: Mapped[int] = mapped_column(mysql.SMALLINT)
    deleted_at: Mapped[datetime | None] = mapped_column(MOMENT)


class AssignmentSettings(Base):
    """A tenant's assignment settings (section 5.4): one row, also the lock its assignments queue on (D-8)."""

    __tablename__ = "assignment_settings"
    __table_args__ = (
        Index("idx_assignment_settings_default_group_id", "default_group_id"),
        CheckConstraint(one_of("strategy", STRATEGIES), name="ck_assignment_settings_strategy"),
        TABLE_OPTIONS,
    )

    tenant_id: Mapped[int] = mapped_column(
        ID, _fk("tenant", __tablename__, "tenant_id"), primary_key=True, autoincrement=False
    )
    strategy: Mapped[str] = mapped_column(String(16), server_default="round_robin")
    # Set by the service layer while any channel of the tenant assigns.
    default_group_id: Mapped[int | None] = mapped_column(
        ID, _fk("agent_group", __tablename__, "default_group_id")
    )
    menu_wait_seconds: Mapped[int] = mapped_column(mysql.SMALLINT(unsigned=True), server_default="120")
    idle_away_seconds: Mapped[int] = mapped_column(mysql.SMALLINT(unsigned=True), server_default="900")
    reply_timeout_seconds: Mapped[int] = mapped_column(mysql.SMALLINT(unsigned=True), server_default="300")
    max_auto_assigned: Mapped[int] = mapped_column(mysql.SMALLINT(unsigned=True), server_default="5")
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class AssignmentEvent(Base):
    """One step of a conversation's assignment (section 5.9, R-9.30). Insert-only."""

    __tablename__ = "assignment_event"
    __table_args__ = (
        Index("idx_assignment_event_tenant_id_created_at", "tenant_id", "created_at"),
        Index(
            "idx_assignment_event_customer_conversation_id_round_no",
            "customer_conversation_id",
            "round_no",
        ),
        Index("idx_assignment_event_from_account_id", "from_account_id"),
        Index("idx_assignment_event_to_account_id", "to_account_id"),
        Index("idx_assignment_event_from_group_id", "from_group_id"),
        Index("idx_assignment_event_to_group_id", "to_group_id"),
        Index("idx_assignment_event_actor_account_id", "actor_account_id"),
        Index("idx_assignment_event_category_id", "category_id"),
        CheckConstraint(one_of("kind", ASSIGNMENT_EVENT_KINDS), name="ck_assignment_event_kind"),
        CheckConstraint(one_of("actor_kind", ACTOR_KINDS), name="ck_assignment_event_actor_kind"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    customer_conversation_id: Mapped[int] = mapped_column(
        ID, _fk("customer_conversation", __tablename__, "customer_conversation_id")
    )
    round_no: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True))
    kind: Mapped[str] = mapped_column(String(16))
    from_account_id: Mapped[int | None] = mapped_column(
        ID, _fk("workbench_account", __tablename__, "from_account_id")
    )
    to_account_id: Mapped[int | None] = mapped_column(
        ID, _fk("workbench_account", __tablename__, "to_account_id")
    )
    from_group_id: Mapped[int | None] = mapped_column(
        ID, _fk("agent_group", __tablename__, "from_group_id")
    )
    to_group_id: Mapped[int | None] = mapped_column(ID, _fk("agent_group", __tablename__, "to_group_id"))
    actor_kind: Mapped[str] = mapped_column(String(16))
    # Set when the actor is a colleague or a supervisor.
    actor_account_id: Mapped[int | None] = mapped_column(
        ID, _fk("workbench_account", __tablename__, "actor_account_id")
    )
    reason: Mapped[str | None] = mapped_column(String(32))
    category_id: Mapped[int | None] = mapped_column(
        ID, _fk("conversation_category", __tablename__, "category_id")
    )
    created_at: Mapped[datetime] = mapped_column(MOMENT)


class AgentOutbound(Base):
    """A colleague's reply, kept until it is sent (section 5.11, D-18).

    The text moves to `chat_messages` once sent, and `body` is emptied.
    """

    __tablename__ = "agent_outbound"
    __table_args__ = (
        UniqueConstraint(
            "customer_conversation_id",
            "idempotency_key",
            name="uq_agent_outbound_customer_conversation_id_idempotency_key",
        ),
        Index("idx_agent_outbound_tenant_id", "tenant_id"),
        Index("idx_agent_outbound_account_id", "account_id"),
        CheckConstraint(one_of("status", OUTBOUND_STATUSES), name="ck_agent_outbound_status"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    customer_conversation_id: Mapped[int] = mapped_column(
        ID, _fk("customer_conversation", __tablename__, "customer_conversation_id")
    )
    account_id: Mapped[int] = mapped_column(ID, _fk("workbench_account", __tablename__, "account_id"))
    idempotency_key: Mapped[str] = mapped_column(String(64))
    body: Mapped[str | None] = mapped_column(TEXT)
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    # The round it was written in.
    round_no: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True))
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    sent_at: Mapped[datetime | None] = mapped_column(MOMENT)


class ChannelTemplate(Base):
    """A template Meta approved for a channel (section 5.12), registered by Acuven staff.

    The tenant is the channel's. MySQL has no partial unique index, so
    `active_reminder` -- the purpose while the template is an active reminder,
    empty otherwise -- is generated, and unique with the channel: at most one
    active template for each reminder, any number of the rest.
    """

    __tablename__ = "channel_template"
    __table_args__ = (
        UniqueConstraint(
            "channel_id", "name", "language", name="uq_channel_template_channel_id_name_language"
        ),
        UniqueConstraint(
            "channel_id", "active_reminder", name="uq_channel_template_channel_id_active_reminder"
        ),
        CheckConstraint(one_of("purpose", TEMPLATE_PURPOSES), name="ck_channel_template_purpose"),
        CheckConstraint(one_of("status", ON_OFF), name="ck_channel_template_status"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    channel_id: Mapped[int] = mapped_column(ID, _fk("channel", __tablename__, "channel_id"))
    purpose: Mapped[str] = mapped_column(String(16))
    # Meta's name for it, up to Meta's 512 characters.
    name: Mapped[str] = mapped_column(String(512))
    language: Mapped[str] = mapped_column(String(16))
    # The approved text, written into the conversation as sent.
    body: Mapped[str] = mapped_column(TEXT)
    slot_count: Mapped[int] = mapped_column(mysql.TINYINT(unsigned=True), server_default="0")
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    active_reminder: Mapped[str | None] = mapped_column(
        String(16),
        Computed(
            f"CASE WHEN status = 'active' AND {one_of('purpose', REMINDER_PURPOSES)} THEN purpose END",
            persisted=False,
        ),
    )


class Integration(Base):
    """A business system a tenant is connected to (DESIGN_INTEGRATION.md section 4, 15.1).

    One of each kind in a tenant (I-1). Disabled until an operator enables it.
    """

    __tablename__ = "integration"
    __table_args__ = (
        # The key id in the signature's headers (section 15.2), unique across the instance.
        UniqueConstraint("public_id", name="uq_integration_public_id"),
        UniqueConstraint("tenant_id", "kind", name="uq_integration_tenant_id_kind"),
        CheckConstraint(one_of("status", INTEGRATION_STATUSES), name="ck_integration_status"),
        # The last good manifest and when it came: both, or neither.
        CheckConstraint("(manifest IS NULL) = (manifest_at IS NULL)", name="ck_integration_manifest"),
        CheckConstraint(
            f"contact_daily_limit BETWEEN {CONTACT_DAILY_LIMITS[0]} AND {CONTACT_DAILY_LIMITS[1]}",
            name="ck_integration_contact_daily_limit",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    # `ig_` and random characters.
    public_id: Mapped[str] = mapped_column(String(32, collation=CASE_SENSITIVE))
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(128))
    base_url: Mapped[str] = mapped_column(String(512))
    # What the business system calls this tenant.
    tenant_ref: Mapped[str] = mapped_column(String(64, collation=CASE_SENSITIVE))
    status: Mapped[str] = mapped_column(String(16), server_default="disabled")
    manifest: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    manifest_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # The last check and its error code (I-4).
    checked_at: Mapped[datetime | None] = mapped_column(MOMENT)
    check_error: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)
    # The packs it should have, and the restricted categories opened
    # (DESIGN_CAPABILITY_PACKS.md section 13.3), added by migration 0017: lists
    # of `app.integrations.packs.PACKS` and `OPENABLE_RESTRICTED`. Empty: not
    # written yet.
    expected_packs: Mapped[list[str] | None] = mapped_column(NULLABLE_JSON)
    allowed_restricted: Mapped[list[str] | None] = mapped_column(NULLABLE_JSON)
    # The hosts an ordering link may be on (DESIGN_MORE_PACKS.md section 12.3),
    # added by migration 0018: a list of text. Empty: none registered, or
    # cleared; never an empty list.
    link_hosts: Mapped[list[str] | None] = mapped_column(NULLABLE_JSON)
    # Its contacts a day (DESIGN_CONTACT_FORM.md section 12.5), added by
    # migration 0020. Empty: the code's 200.
    contact_daily_limit: Mapped[int | None] = mapped_column(mysql.INTEGER(unsigned=True))


class IntegrationKey(Base):
    """One of an integration's signing keys, one direction and version (I-6, I-7).

    A revoked key keeps its row and loses its ciphertext.
    """

    __tablename__ = "integration_key"
    __table_args__ = (
        UniqueConstraint(
            "integration_id",
            "direction",
            "key_version",
            name="uq_integration_key_integration_id_direction_key_version",
        ),
        CheckConstraint(one_of("direction", KEY_DIRECTIONS), name="ck_integration_key_direction"),
        CheckConstraint(one_of("status", KEY_STATUSES), name="ck_integration_key_status"),
        CheckConstraint(
            f"(status = '{REVOKED}') = (secret_enc IS NULL)", name="ck_integration_key_secret_enc"
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    integration_id: Mapped[int] = mapped_column(ID, _fk("integration", __tablename__, "integration_id"))
    direction: Mapped[str] = mapped_column(String(16))
    key_version: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True))
    secret_enc: Mapped[bytes | None] = mapped_column(SECRET)
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class IntegrationCapability(Base):
    """A capability of an integration, and whether the tenant has opened it (I-2, I-3)."""

    __tablename__ = "integration_capability"
    __table_args__ = (
        UniqueConstraint("integration_id", "name", name="uq_integration_capability_integration_id_name"),
        CheckConstraint(one_of("opened_risk", RISKS), name="ck_integration_capability_opened_risk"),
        # One that is on remembers what it was opened as, and is not suspended.
        CheckConstraint(
            "enabled = 0 OR (opened_risk IS NOT NULL AND opened_requires_customer IS NOT NULL"
            " AND suspended_at IS NULL)",
            name="ck_integration_capability_enabled",
        ),
        CheckConstraint(
            one_of("opened_address", ADDRESS_RULES), name="ck_integration_capability_opened_address"
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    integration_id: Mapped[int] = mapped_column(ID, _fk("integration", __tablename__, "integration_id"))
    name: Mapped[str] = mapped_column(String(48))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="0")
    tightened: Mapped[bool] = mapped_column(Boolean, server_default="0")
    # The risk in effect when it was opened, kept up as it is tightened or let go.
    opened_risk: Mapped[str | None] = mapped_column(String(16))
    opened_requires_customer: Mapped[bool | None] = mapped_column(Boolean)
    # When it was stopped for growing looser (I-3); cleared as it is opened again.
    suspended_at: Mapped[datetime | None] = mapped_column(MOMENT)
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)
    # The role it took when it was opened (DESIGN_CAPABILITY_PACKS.md section
    # 3.2), added by migration 0017. Empty: opened without one, or before this column.
    opened_role: Mapped[str | None] = mapped_column(String(32))
    # Whether it wanted the customer's address when it was opened
    # (DESIGN_CONTACT_FORM.md section 12.5), added by migration 0020. Empty:
    # opened without a contact form, or before this column.
    opened_address: Mapped[str | None] = mapped_column(String(8))


class IntegrationAcceptance(Base):
    """An integration's latest acceptance run of one pack (DESIGN_CAPABILITY_PACKS.md section 13.3).

    Only numbers and fixed words in `checks`: no name, order or answer.
    """

    __tablename__ = "integration_acceptance"
    __table_args__ = (
        UniqueConstraint("integration_id", "pack", name="uq_integration_acceptance_integration_id_pack"),
        CheckConstraint(one_of("pack", STORABLE_PACKS), name="ck_integration_acceptance_pack"),
        CheckConstraint(one_of("result", ACCEPTANCE_RESULTS), name="ck_integration_acceptance_result"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    integration_id: Mapped[int] = mapped_column(ID, _fk("integration", __tablename__, "integration_id"))
    pack: Mapped[str] = mapped_column(String(16))
    result: Mapped[str] = mapped_column(String(16))
    # Each check's number, result and figures (section 13.6). None is sent as
    # SQL's NULL, which the column refuses, rather than stored as JSON's null.
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSON(none_as_null=True))
    # The integration's, as they were when it ran.
    base_url: Mapped[str] = mapped_column(String(512))
    tenant_ref: Mapped[str] = mapped_column(String(64, collation=CASE_SENSITIVE))
    # The pack's definition fingerprint (section 13.1), only ever compared in code.
    definition: Mapped[str] = mapped_column(CHAR(64))
    # As `config_change.actor` and `created_at`.
    ran_by: Mapped[str] = mapped_column(String(64))
    ran_at: Mapped[datetime] = mapped_column(MOMENT)


class BusinessAction(Base):
    """One write to a business system (DESIGN_INTEGRATION.md section 7), from its card on.

    `input` and `preview_token` are only kept to send it, and are emptied once
    it has a final result or has expired.
    """

    __tablename__ = "business_action"
    __table_args__ = (
        # Also the card's id in the window's interface.
        UniqueConstraint("invocation_id", name="uq_business_action_invocation_id"),
        Index("idx_business_action_conversation_id_id", "conversation_id", "id"),
        Index("idx_business_action_channel_id_subject_id", "channel_id", "subject", "id"),
        Index("idx_business_action_tenant_id_created_at", "tenant_id", "created_at"),
        CheckConstraint(one_of("risk", WRITE_RISKS), name="ck_business_action_risk"),
        CheckConstraint(one_of("status", ACTION_STATUSES), name="ck_business_action_status"),
        CheckConstraint(
            f"({one_of('status', UNSENT_ACTION_STATUSES)}) = (sent_at IS NULL)",
            name="ck_business_action_sent_at",
        ),
        CheckConstraint(one_of("address_rule", ADDRESS_RULES), name="ck_business_action_address_rule"),
        # A form always knows which form it is.
        CheckConstraint(f"status <> '{FORM}' OR address_rule IS NOT NULL", name="ck_business_action_form"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    integration_id: Mapped[int] = mapped_column(ID, _fk("integration", __tablename__, "integration_id"))
    channel_id: Mapped[int] = mapped_column(ID, _fk("channel", __tablename__, "channel_id"))
    # As the audit tables' columns of the same names.
    conversation_id: Mapped[str] = mapped_column(CHAR(36))
    customer_ref: Mapped[str] = mapped_column(String(64))
    # The customer as the business system knows them; empty for an anonymous visitor.
    subject: Mapped[str | None] = mapped_column(String(128, collation=CASE_SENSITIVE))
    capability: Mapped[str] = mapped_column(String(48))
    # The risk in effect when the card was made.
    risk: Mapped[str] = mapped_column(String(16))
    invocation_id: Mapped[str] = mapped_column(String(36, collation=CASE_SENSITIVE))
    status: Mapped[str] = mapped_column(String(16))
    input: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    preview_token: Mapped[str | None] = mapped_column(String(512, collation=CASE_SENSITIVE))
    # What the customer saw on the card, as the business system wrote it.
    summary: Mapped[str] = mapped_column(String(500))
    # The business system's own number for it.
    pending_id: Mapped[str | None] = mapped_column(String(128, collation=CASE_SENSITIVE))
    result_text: Mapped[str | None] = mapped_column(String(1000))
    error_code: Mapped[str | None] = mapped_column(String(32))
    callback_id: Mapped[str | None] = mapped_column(String(64, collation=CASE_SENSITIVE))
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)
    # When the card expires.
    expires_at: Mapped[datetime] = mapped_column(MOMENT)
    # First sent, given a final result, and reported seen by the window.
    sent_at: Mapped[datetime | None] = mapped_column(MOMENT)
    finished_at: Mapped[datetime | None] = mapped_column(MOMENT)
    seen_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # Whether the business system wanted an address when the form was made
    # (DESIGN_CONTACT_FORM.md 5.1), added by migration 0020. Empty: no form.
    address_rule: Mapped[str | None] = mapped_column(String(8))


class ActionContact(Base):
    """The details a customer filled in for one card (DESIGN_CONTACT_FORM.md sections 7 and 12.5).

    `invocation_id` is the card's, but not a foreign key: the card is deleted
    at its retention, this row is not. Only `contact_enc` holds the details,
    encrypted.
    """

    __tablename__ = "action_contact"
    __table_args__ = (
        UniqueConstraint("invocation_id", name="uq_action_contact_invocation_id"),
        Index("idx_action_contact_tenant_id_ref", "tenant_id", "ref"),
        Index("idx_action_contact_tenant_id_subject", "tenant_id", "subject"),
        Index("idx_action_contact_tenant_id_sent_at", "tenant_id", "sent_at"),
        # 32 lowercase hexadecimal digits, whatever the column's collation.
        CheckConstraint("REGEXP_LIKE(version, '^[0-9a-f]{32}$', 'c')", name="ck_action_contact_version"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    integration_id: Mapped[int] = mapped_column(ID, _fk("integration", __tablename__, "integration_id"))
    channel_id: Mapped[int] = mapped_column(ID, _fk("channel", __tablename__, "channel_id"))
    # As `business_action`'s columns of the same names.
    conversation_id: Mapped[str] = mapped_column(CHAR(36))
    subject: Mapped[str | None] = mapped_column(String(128, collation=CASE_SENSITIVE))
    capability: Mapped[str] = mapped_column(String(48))
    invocation_id: Mapped[str] = mapped_column(String(36, collation=CASE_SENSITIVE))
    # Random, new at each write (C-5).
    version: Mapped[str] = mapped_column(CHAR(32))
    # The business system's number for it, once it has one.
    ref: Mapped[str | None] = mapped_column(String(100, collation=CASE_SENSITIVE))
    # The name, phone, email and address, as `app.integrations.contacts.dumps` writes them.
    contact_enc: Mapped[bytes] = mapped_column(SECRET)
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    # Empty until sent.
    sent_at: Mapped[datetime | None] = mapped_column(MOMENT)


class BotContent(Base):
    """A tenant's self-service content (DESIGN_SELF_SERVICE_CONTENT.md section 15.5): one row per tenant.

    The draft, who last changed it, the version in use, the conflict check and
    the restricted categories' switches. A NULL compared makes a CHECK pass, so
    each comparison of a column that may be empty says first whether it is.
    """

    __tablename__ = "bot_content"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_bot_content_tenant_id"),
        CheckConstraint(one_of("managed_by", CONTENT_MANAGERS), name="ck_bot_content_managed_by"),
        CheckConstraint(one_of("check_state", CHECK_STATES), name="ck_bot_content_check_state"),
        # A check's state and the revision it is of: both, or neither.
        CheckConstraint(
            "(check_state IS NULL) = (check_revision IS NULL)", name="ck_bot_content_check_revision"
        ),
        # A reason only when it could not be checked, and always then.
        CheckConstraint(
            f"(check_state IS NOT NULL AND check_state = '{CHECK_UNAVAILABLE}') = (check_reason IS NOT NULL)",
            name="ck_bot_content_check_reason",
        ),
        # Who last changed the draft, whether Acuven staff, and when: all, or none.
        CheckConstraint(
            "(draft_by IS NULL) = (draft_by_staff IS NULL) AND (draft_by IS NULL) = (draft_at IS NULL)",
            name="ck_bot_content_draft_by",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    # Not a foreign key: the bot is made at the first publish.
    bot_key: Mapped[str] = mapped_column(String(32))
    managed_by: Mapped[str] = mapped_column(String(16))
    # Section 15.2's document.
    draft: Mapped[dict[str, Any]] = mapped_column(REQUIRED_JSON)
    revision: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True), server_default="0")
    # Empty until someone changes the draft.
    draft_by: Mapped[str | None] = mapped_column(String(32))
    draft_by_staff: Mapped[bool | None] = mapped_column(Boolean)
    draft_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # `bot_content_version.version`; empty: never published.
    live_version: Mapped[int | None] = mapped_column(mysql.INTEGER(unsigned=True))
    check_state: Mapped[str | None] = mapped_column(String(16))
    check_revision: Mapped[int | None] = mapped_column(mysql.INTEGER(unsigned=True))
    check_reason: Mapped[str | None] = mapped_column(String(32))
    checked_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # The conflicts found; the ids and fingerprints of those dismissed.
    conflicts: Mapped[list[dict[str, Any]] | None] = mapped_column(NULLABLE_JSON)
    dismissed: Mapped[list[dict[str, Any]] | None] = mapped_column(NULLABLE_JSON)
    # The items the AI took for restricted; the ids and fingerprints seen.
    suspected: Mapped[list[dict[str, Any]] | None] = mapped_column(NULLABLE_JSON)
    seen: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    # Alcohol's and over-the-counter medicine's switches: open only when `open`
    # is true and `blocked` false; missing or unreadable, closed.
    restricted_sales: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    created_at: Mapped[datetime] = mapped_column(MOMENT)
    updated_at: Mapped[datetime] = mapped_column(MOMENT)


class BotContentVersion(Base):
    """One version of a tenant's content: each publish, restore, handover or rebuild (section 15.5)."""

    __tablename__ = "bot_content_version"
    __table_args__ = (
        UniqueConstraint("tenant_id", "version", name="uq_bot_content_version_tenant_id_version"),
        CheckConstraint(one_of("source", VERSION_SOURCES), name="ck_bot_content_version_source"),
        # Numbered from 1.
        CheckConstraint("version <> 0", name="ck_bot_content_version_version"),
        # The version restored from, on a restore alone and always on one.
        CheckConstraint(
            f"(source = '{RESTORE_SOURCE}') = (source_version IS NOT NULL)",
            name="ck_bot_content_version_source_version",
        ),
        # The content and the template it was built with: both, or neither.
        CheckConstraint(
            "(content IS NULL) = (template_version IS NULL)", name="ck_bot_content_version_template_version"
        ),
        CheckConstraint(
            f"(source <> '{HANDOVER_SOURCE}' OR content IS NULL)"
            f" AND (source NOT IN ({', '.join(repr(value) for value in CONTENT_BUILT)}) OR content IS NOT NULL)",
            name="ck_bot_content_version_content",
        ),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    version: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True))
    # Section 15.2's document; empty for one handed over, or restored to one.
    content: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    # The `BotConfig` built.
    config: Mapped[dict[str, Any]] = mapped_column(REQUIRED_JSON)
    source: Mapped[str] = mapped_column(String(16))
    # Not a foreign key: that version is deleted later.
    source_version: Mapped[int | None] = mapped_column(mysql.INTEGER(unsigned=True))
    template_version: Mapped[int | None] = mapped_column(mysql.SMALLINT(unsigned=True))
    # Empty for a command's, which is Acuven staff's.
    username: Mapped[str | None] = mapped_column(String(32))
    platform_staff: Mapped[bool] = mapped_column(Boolean)
    # Empty for one handed over.
    conflicts_checked: Mapped[bool | None] = mapped_column(Boolean)
    # The restricted categories open: a list, empty when none is.
    opened: Mapped[list[str]] = mapped_column(REQUIRED_JSON)
    created_at: Mapped[datetime] = mapped_column(MOMENT)


class ContentUpload(Base):
    """One upload of a file to the content (section 15.5). The file itself is never kept.

    The row stays for 30 days; the result is cleared once applied, discarded or expired.
    """

    __tablename__ = "content_upload"
    __table_args__ = (
        # For the daily cleanup.
        Index("idx_content_upload_started_at", "started_at"),
        CheckConstraint(one_of("kind", UPLOAD_KINDS), name="ck_content_upload_kind"),
        CheckConstraint(one_of("status", UPLOAD_STATUSES), name="ck_content_upload_status"),
        CheckConstraint(one_of("closed", UPLOAD_CLOSED), name="ck_content_upload_closed"),
        # A result, or the reason it was cleared, on a ready one alone: exactly one of the two.
        CheckConstraint(
            f"(status = '{UPLOAD_READY}' AND (result IS NULL) <> (closed IS NULL))"
            f" OR (status <> '{UPLOAD_READY}' AND result IS NULL AND closed IS NULL)",
            name="ck_content_upload_ready",
        ),
        CheckConstraint(
            f"(status = '{UPLOAD_FAILED}') = (error_code IS NOT NULL)", name="ck_content_upload_error_code"
        ),
        CheckConstraint(
            f"(status = '{UPLOAD_PROCESSING}') = (finished_at IS NULL)", name="ck_content_upload_finished_at"
        ),
        CheckConstraint("(result IS NULL) = (expires_at IS NULL)", name="ck_content_upload_expires_at"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(ID, primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ID, _fk("tenant", __tablename__, "tenant_id"))
    username: Mapped[str] = mapped_column(String(32))
    platform_staff: Mapped[bool] = mapped_column(Boolean)
    filename: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16))
    size_bytes: Mapped[int] = mapped_column(mysql.INTEGER(unsigned=True))
    status: Mapped[str] = mapped_column(String(16))
    # What the AI found, to be checked by the supervisor.
    result: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSON)
    closed: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(MOMENT)
    finished_at: Mapped[datetime | None] = mapped_column(MOMENT)
    # Only while the result is there.
    expires_at: Mapped[datetime | None] = mapped_column(MOMENT)
