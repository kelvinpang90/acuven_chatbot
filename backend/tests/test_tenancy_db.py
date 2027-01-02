"""The tenant models, the instance check, and the constraints autogenerate cannot see.

The instance check and the shape of the metadata are unit tests. The rest is
marked integration and runs against the migrated database: the models compared
with it by Alembic's own autogenerate, and every CHECK -- which autogenerate
does not compare -- shown to refuse a value outside it.
"""
import socket
import threading
import traceback
from unittest.mock import patch

import pymysql
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint

from app import instance
from app.integrations import answers, contacts, packs
from app.tenancy import db
from app.tenancy.models import (
    ADDRESS_RULES,
    INSTANCES,
    META_COLUMNS,
    OPENABLE_RESTRICTED,
    STORABLE_PACKS,
    WEBCHAT_COLUMNS,
    Base,
)
from tests.test_migrations import (
    AUDIT_TABLES,
    LATER,
    MEDIA_TABLE,
    MOMENT,
    VERSION_TABLE,
    account_row,
    at_head,
    bot_row,
    channel_row,
    conversation_row,
    empty,
    event_row,
    insert,
    login_attempt_row,
    meta_app_row,
    migrate,
    notice_row,
    outbound_row,
    raw,
    session_row,
    settings_row,
    template_row,
    tenant_row,
)
from tests.test_assignment_columns_migration import ASSIGNMENT_CHECKS
from tests.test_business_systems_migration import (
    BUSINESS_CHECKS,
    action_row,
    capability_row,
    integration_row,
    key_row,
)
from tests.test_bot_content_migration import CONTENT_CHECKS, content_row, upload_row, version_row
from tests.test_capability_packs_migration import acceptance_row
from tests.test_contact_form_migration import CONTACT_CHECKS, contact_row
from tests.test_crm_link_migration import CRM_USER_CHECK
from tests.test_webchat_channel_migration import OTHER_SITE_KEY, webchat_row

ER_DUP_ENTRY = 1062
ER_CHECK_CONSTRAINT_VIOLATED = 3819

# (table, column, a value its CHECK refuses). The instance record's two are
# tested on their own below, since that table already has its one row.
REFUSED = [
    ("tenant", "kind", "reseller"),
    ("tenant", "status", "deleted"),
    ("tenant", "default_handover", "email"),
    # A web chat channel's own handover is no tenant's default (DESIGN_WEB_CHAT.md D-3).
    ("tenant", "default_handover", "whatsapp_link"),
    ("channel", "kind", "wecom"),
    ("channel", "reply_scope", "some"),
    ("channel", "handover", "email"),
    ("channel", "handover", "crm_inbox"),
    ("channel", "bot_selection", "random"),
    ("channel", "status", "suspended"),
    ("bot", "status", "closed"),
    ("customer_conversation", "state", "closed"),
    ("customer_conversation", "via", "email"),
    ("customer_conversation", "round_origin", "robot"),
    ("workbench_account", "role", "admin"),
    ("workbench_account", "presence", "busy"),
    ("workbench_login_attempt", "outcome", "expired"),
    ("workbench_notice", "kind", "group_deleted"),
    ("assignment_settings", "strategy", "random"),
    ("assignment_event", "kind", "closed"),
    ("assignment_event", "actor_kind", "customer"),
    ("agent_outbound", "status", "queued"),
    ("channel_template", "purpose", "marketing"),
    ("channel_template", "status", "pending"),
    # DESIGN_INTEGRATION.md section 15.1's.
    ("integration", "status", "paused"),
    ("integration_key", "direction", "both"),
    ("integration_key", "status", "expired"),
    ("integration_capability", "opened_risk", "admin"),
    # A read is never a write.
    ("business_action", "risk", "read"),
    ("business_action", "status", "queued"),
    # DESIGN_CAPABILITY_PACKS.md section 13.3's, as DESIGN_MORE_PACKS.md section
    # 12.3 widens it: a name none of the 15 packs has, and a check's own result.
    ("integration_acceptance", "pack", "loyalty"),
    ("integration_acceptance", "result", "slow"),
    # DESIGN_SELF_SERVICE_CONTENT.md section 15.5's.
    ("bot_content", "managed_by", "both"),
    ("bot_content", "check_state", "failed"),
    ("bot_content_version", "source", "import"),
    ("bot_content_version", "version", 0),
    ("content_upload", "kind", "xlsm"),
    ("content_upload", "status", "done"),
    ("content_upload", "closed", "deleted"),
    # DESIGN_CONTACT_FORM.md section 12.5's.
    ("business_action", "address_rule", "always"),
    ("integration_capability", "opened_address", "always"),
    ("integration", "contact_daily_limit", 0),
    ("action_contact", "version", "A" * 32),
]
# What keeps a refused value clear of its table's CHECKs across columns, where
# the row it is tried in is not: an upload of no known status has nothing of a
# ready one.
BESIDE = {("content_upload", "status"): {"closed": None}}
# What keeps a second active reminder of a channel out: no CHECK, so autogenerate
# does not see what it holds.
ONE_ACTIVE_REMINDER = "uq_channel_template_channel_id_active_reminder"
# The CHECKs across columns, tested on their own below.
AI_NO_ROUND = "ck_customer_conversation_ai_no_round"
ROUND_TIMES = "ck_customer_conversation_round_times"
STAFF_EXPIRY = "ck_workbench_account_platform_staff_expires_at"
SESSION_TIMES = "ck_workbench_session_expires_after_created"
WHATSAPP_FIELDS = "ck_channel_whatsapp_fields"
WEBCHAT_FIELDS = "ck_channel_webchat_fields"
# A conversation in a round: what keeps a refused `state` or `via` clear of the two above.
IN_A_ROUND = {"state": "requested", "via": "customer", "since": MOMENT, "expires_at": MOMENT}


def _checks() -> dict[str, str]:
    """Every CHECK in the models: constraint name -> table name."""
    return {
        constraint.name: table.name
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }


# --- the instance check, without a database


def test_a_matching_record_is_accepted():
    assert db.check_instance("demo", "demo") == "demo"
    assert db.check_instance("production", "production") == "production"


def test_a_table_without_its_row_is_refused():
    with pytest.raises(db.InstanceError, match="no row"):
        db.check_instance(None, "demo")


def test_the_other_instance_is_refused_naming_both():
    with pytest.raises(db.InstanceError) as refused:
        db.check_instance("demo", "production")

    assert "demo instance" in str(refused.value)
    assert "CHATBOT_ENV=production" in str(refused.value)


@pytest.mark.parametrize("value", [None, "", "staging", "Demo"])
def test_chatbot_env_must_name_an_instance(value):
    with pytest.raises(db.InstanceError, match="CHATBOT_ENV must be set"):
        db.require_env(value)


def test_the_instances_are_the_ones_the_app_knows():
    assert INSTANCES == instance.INSTANCES


def test_the_restricted_categories_are_the_ones_the_integrations_know():
    assert set(OPENABLE_RESTRICTED) == answers.OPENABLE
    assert len(OPENABLE_RESTRICTED) == len(answers.OPENABLE)


def test_the_address_rules_are_the_ones_the_contacts_know():
    assert ADDRESS_RULES == contacts.ADDRESS_RULES


def test_every_pack_the_integrations_know_may_be_stored():
    """The CHECK's list is wider than the code's, never narrower (DESIGN_MORE_PACKS.md section 12.3)."""
    assert set(packs.PACKS) <= set(STORABLE_PACKS)
    assert len(set(STORABLE_PACKS)) == len(STORABLE_PACKS) == 15


@pytest.mark.parametrize("url", [None, "", "postgres://user:s3cret%21@host/db", "mysql://user:s3cret@host"])
def test_an_unusable_url_is_refused_without_repeating_it(url):
    with pytest.raises(db.InstanceError, match="MYSQL_URL") as refused:
        db.engine_from_url(url, feature="the tests")

    assert "s3cret" not in str(refused.value)


def test_a_password_with_a_raw_slash_is_refused_without_quoting_it():
    """urlparse reads `s3cret` as the port, and its error says so in full."""
    url = "mysql://app:s3cret/tail9@dbhost:3306/chatbot"

    with pytest.raises(db.InstanceError, match="percent-encoded") as refused:
        db.engine_from_url(url, feature="the tests")

    # As the deploy's log would show it: the message and anything chained to it.
    assert "s3cret" not in "".join(traceback.format_exception(refused.value))


def test_a_failed_statement_is_reported_without_its_values():
    engine = db.engine_from_url("mysql://app:pw@dbhost:3306/chatbot", feature="the tests")

    assert engine.hide_parameters is True


def _connect_kwargs(engine) -> dict:
    """What the driver is asked to connect with, without connecting."""
    with patch.object(pymysql, "connect", side_effect=RuntimeError("not connecting")) as connect:
        with pytest.raises(RuntimeError, match="not connecting"):
            engine.connect()
    return connect.call_args.kwargs


def test_only_a_caller_that_asks_gets_a_read_timeout():
    """The migrations do not ask: a migration may rightly take longer than any check."""
    url = "mysql://app:p%40ss@dbhost:3306/chatbot"

    plain = _connect_kwargs(db.engine_from_url(url, feature="the tests"))
    bounded = _connect_kwargs(db.engine_from_url(url, feature="the tests", read_timeout=5.0))

    assert "read_timeout" not in plain
    assert bounded == {**plain, "read_timeout": 5.0}
    assert plain["password"] == "p@ss"


# --- the models' constraints, without a database


def test_every_check_is_named_after_its_table():
    """MySQL keeps CHECK names in one namespace per database; four tables have `status`."""
    for name, table in _checks().items():
        assert name.startswith(f"ck_{table}_"), name


def test_every_check_is_exercised_below():
    exercised = {f"ck_{table}_{column}" for table, column, _ in REFUSED}
    exercised |= {"ck_chatbot_instance_singleton", "ck_chatbot_instance_env"}
    exercised |= {AI_NO_ROUND, ROUND_TIMES, STAFF_EXPIRY, SESSION_TIMES, WHATSAPP_FIELDS, WEBCHAT_FIELDS}
    # The conversation's assignment, across columns: test_assignment_columns_migration's.
    exercised |= set(ASSIGNMENT_CHECKS)
    # The bound account's password and staff, across columns: test_crm_link_migration's.
    exercised.add(CRM_USER_CHECK)
    # The business systems' and the channel's identity keys, across columns:
    # test_business_systems_migration's.
    exercised |= set(BUSINESS_CHECKS)
    # The self-service content's, across columns: test_bot_content_migration's.
    exercised |= set(CONTENT_CHECKS)
    # The contact form's, across columns: test_contact_form_migration's.
    exercised |= set(CONTACT_CHECKS)
    assert set(_checks()) == exercised


# --- against the migrated database


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


def _modelled(name, type_, parent_names) -> bool:
    """Everything but the audit tables, which 0001 owns and no model describes yet, 0012's
    `message_media`, which no model describes for its foreign key to `chat_messages`, and Alembic's own."""
    return not (type_ == "table" and name in {*AUDIT_TABLES, MEDIA_TABLE, VERSION_TABLE})


def _not_computed(object_, name, type_, reflected, compare_to) -> bool:
    """Generated columns, whose expression Alembic only warns about and whose server default its
    user comparator cannot read; test_assignment_migration pins them instead."""
    return not (type_ == "column" and object_.computed is not None)


def _normal(default: str | None) -> str | None:
    """A server default as text, minus the quotes and parentheses MySQL adds or drops."""
    if default is None:
        return None
    text = default.strip()
    while len(text) >= 2 and (text[0], text[-1]) in {("'", "'"), ("(", ")")}:
        text = text[1:-1]
    return text.lower()


def _defaults_differ(context, inspected_column, metadata_column, inspected, metadata, rendered):
    return _normal(inspected) != _normal(rendered)


@pytest.mark.integration
def test_the_models_match_the_migrated_database(migrated):
    engine = db.engine_from_url(migrated, feature="the tests")
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "compare_type": True,
                    "compare_server_default": _defaults_differ,
                    "include_name": _modelled,
                    "include_object": _not_computed,
                },
            )
            differences = compare_metadata(context, Base.metadata)
    finally:
        engine.dispose()

    assert differences == []


@pytest.mark.integration
def test_the_instance_check_reads_the_record_the_migration_wrote(migrated):
    engine = db.engine_from_url(migrated, feature="the tests")
    try:
        with engine.connect() as connection:
            assert db.has_instance_table(connection)
            assert db.recorded_env(connection) == "demo"
    finally:
        engine.dispose()


def _refused(conn, table: str, values: dict):
    with pytest.raises(pymysql.err.MySQLError) as refused:
        insert(conn, table, values)
    return refused.value


@pytest.mark.integration
@pytest.mark.parametrize(("table", "column", "value"), REFUSED)
def test_a_value_outside_a_check_is_refused(migrated, table, column, value):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        channel = insert(conn, "channel", channel_row(tenant, app, "333"))
        account = insert(conn, "workbench_account", account_row(tenant, "alice"))
        conversation = insert(conn, "customer_conversation", conversation_row(tenant, channel, "60100000009"))
        # A second tenant for a second settings row, whose key the tenant is.
        beta = insert(conn, "tenant", tenant_row("beta"))
        # The other tenant's shop, for the key, capability and write.
        shop = insert(conn, "integration", integration_row(beta, "ig_setup_shop"))
        rows = {
            "tenant": tenant_row("other"),
            "channel": channel_row(tenant, app, "111"),
            "bot": bot_row(tenant),
            "customer_conversation": conversation_row(tenant, channel, **IN_A_ROUND),
            "workbench_account": account_row(tenant, "bob"),
            "workbench_login_attempt": login_attempt_row(),
            "workbench_notice": notice_row(tenant, account),
            "assignment_settings": settings_row(tenant),
            "assignment_event": event_row(tenant, conversation),
            "agent_outbound": outbound_row(tenant, conversation, account),
            "channel_template": template_row(channel),
            "integration": integration_row(tenant, "ig_first_shop"),
            "integration_key": key_row(shop),
            "integration_capability": capability_row(shop),
            # Sent, so a status refused is clear of ck_business_action_sent_at.
            "business_action": action_row(tenant, shop, channel, status="sending", sent_at=MOMENT),
            "integration_acceptance": acceptance_row(shop),
            # Waiting for a check, so a state refused is clear of ck_bot_content_check_revision.
            "bot_content": content_row(tenant, check_state="waiting", check_revision=0),
            "bot_content_version": version_row(tenant),
            # Ready and cleared, so a reason refused is clear of ck_content_upload_ready.
            "content_upload": upload_row(tenant, status="ready", finished_at=MOMENT, closed="applied"),
            "action_contact": contact_row(tenant, shop, channel),
        }
        # What keeps a second row clear of the first one's unique key.
        second = {
            "tenant": {"slug": "another"},
            "channel": {"phone_number_id": "222"},
            "bot": {"bot_key": "food"},
            "customer_conversation": {"customer_ref": "60100000002"},
            "workbench_account": {"username": "carol"},
            "workbench_login_attempt": {},
            "workbench_notice": {},
            "assignment_settings": {"tenant_id": beta},
            "assignment_event": {},
            "agent_outbound": {"idempotency_key": "k-2"},
            "channel_template": {"name": "agent_second"},
            "integration": {"public_id": "ig_second_shop", "kind": "crm"},
            "integration_key": {"key_version": 2},
            "integration_capability": {"name": "shop_second"},
            "business_action": {"invocation_id": "invocation-second"},
            "integration_acceptance": {"pack": "orders"},
            "bot_content": {"tenant_id": beta},
            "bot_content_version": {"version": 2},
            "content_upload": {},
            "action_contact": {"invocation_id": "invocation-second"},
        }
        # The row with a value the CHECK allows goes in, so the refusal below
        # is the CHECK's and nothing else's.
        insert(conn, table, rows[table])
        error = _refused(
            conn, table, {**rows[table], **second[table], **BESIDE.get((table, column), {}), column: value}
        )
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert f"ck_{table}_{column}" in str(error)


def _a_channel(conn) -> tuple[int, int]:
    tenant = insert(conn, "tenant", tenant_row("acuven"))
    app = insert(conn, "meta_app", meta_app_row())
    return tenant, insert(conn, "channel", channel_row(tenant, app, "111"))


@pytest.mark.integration
def test_a_conversation_with_the_ai_keeps_nothing_of_a_round(migrated):
    conn = raw(migrated)
    try:
        tenant, channel = _a_channel(conn)
        # With the AI and nothing else set: accepted, so the refusal below is the CHECK's.
        insert(conn, "customer_conversation", conversation_row(tenant, channel, "60100000001"))
        error = _refused(
            conn, "customer_conversation", conversation_row(tenant, channel, "60100000002", via="customer")
        )
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert AI_NO_ROUND in str(error)


@pytest.mark.integration
def test_a_round_has_a_start_and_an_end(migrated):
    conn = raw(migrated)
    try:
        tenant, channel = _a_channel(conn)
        insert(conn, "customer_conversation", conversation_row(tenant, channel, "60100000001", **IN_A_ROUND))
        error = _refused(
            conn,
            "customer_conversation",
            conversation_row(tenant, channel, "60100000002", **{**IN_A_ROUND, "expires_at": None}),
        )
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert ROUND_TIMES in str(error)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("allowed", "refused"),
    [
        # Acuven staff's account without an expiry.
        ({"platform_staff": True, "expires_at": LATER}, {"platform_staff": True, "expires_at": None}),
        # A colleague's account with one.
        ({"platform_staff": False, "expires_at": None}, {"platform_staff": False, "expires_at": LATER}),
    ],
    ids=["staff-without-expiry", "colleague-with-expiry"],
)
def test_only_acuven_staff_accounts_expire_and_they_always_do(migrated, allowed, refused):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        insert(conn, "workbench_account", account_row(tenant, "alice", **allowed))
        error = _refused(conn, "workbench_account", account_row(tenant, "bob", **refused))
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert STAFF_EXPIRY in str(error)


@pytest.mark.integration
@pytest.mark.parametrize("expires_at", [MOMENT, "2026-12-06 09:59:59.999"], ids=["at-start", "before-start"])
def test_a_session_ends_after_it_begins(migrated, expires_at):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        account = insert(conn, "workbench_account", account_row(tenant))
        insert(conn, "workbench_session", session_row(tenant, account, "a" * 64))
        error = _refused(
            conn, "workbench_session", session_row(tenant, account, "b" * 64, expires_at=expires_at)
        )
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert SESSION_TIMES in str(error)


# What a WhatsApp channel and a web chat channel are given of the other kind's
# columns. The Meta App's id is the one the test makes.
APP = "the test's Meta App"
META_VALUES = {
    "meta_app_id": APP,
    "phone_number_id": "444",
    "waba_id": "2000000004",
    "display_number": "60123456781",
    "business_token_enc": b"\x00not-a-ciphertext",
}
WEBCHAT_VALUES = {column: webchat_row(0, 0)[column] for column in WEBCHAT_COLUMNS}
# DESIGN_WEB_CHAT.md D-2 and D-3, one column at a time: each refused by its kind's CHECK alone.
WHATSAPP_REFUSED = {
    **{f"without-{column}": {column: None} for column in META_COLUMNS},
    **{f"with-{column}": {column: WEBCHAT_VALUES[column]} for column in WEBCHAT_COLUMNS},
    "handed-to-the-whatsapp-link": {"handover": "whatsapp_link"},
}
WEBCHAT_REFUSED = {
    **{f"with-{column}": {column: META_VALUES[column]} for column in META_COLUMNS},
    **{f"without-{column}": {column: None} for column in WEBCHAT_COLUMNS},
    # Empty would follow the tenant's default: it has to say whatsapp_link.
    **{f"handed-to-{handover}": {"handover": handover} for handover in ("phone_app", "workbench", None)},
    "coexistence": {"coexistence": 1},
    "assigning": {"assignment_enabled": 1},
    "linked-to-the-crm": {"crm_linked": 1},
    "bot-menu": {"bot_selection": "menu"},
    "bot-menu-without-bot": {"bot_selection": "menu", "bot_id": None},
    "without-bot": {"bot_id": None},
}


def _with_app(overrides: dict, app: int) -> dict:
    return {column: app if value == APP else value for column, value in overrides.items()}


@pytest.mark.integration
@pytest.mark.parametrize("overrides", WHATSAPP_REFUSED.values(), ids=WHATSAPP_REFUSED.keys())
def test_a_whatsapp_channel_has_the_meta_columns_alone(migrated, overrides):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        # Every handover a WhatsApp channel may have goes in.
        for n, handover in enumerate(("phone_app", "workbench", None)):
            insert(conn, "channel", channel_row(tenant, app, f"11{n}", handover=handover))
        error = _refused(conn, "channel", {**channel_row(tenant, app, "222"), **_with_app(overrides, app)})
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert WHATSAPP_FIELDS in str(error)


@pytest.mark.integration
@pytest.mark.parametrize("overrides", WEBCHAT_REFUSED.values(), ids=WEBCHAT_REFUSED.keys())
def test_a_web_chat_channel_has_its_own_columns_alone_and_one_fixed_bot(migrated, overrides):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        bot = insert(conn, "bot", bot_row(tenant))
        # A web chat channel as it should be goes in, so the refusal below is the CHECK's.
        insert(conn, "channel", webchat_row(tenant, bot))
        error = _refused(conn, "channel", {**webchat_row(tenant, bot, OTHER_SITE_KEY), **_with_app(overrides, app)})
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert WEBCHAT_FIELDS in str(error)


@pytest.mark.integration
@pytest.mark.parametrize("purpose", ["queue_reminder", "timeout_reminder"])
def test_a_channel_has_one_active_template_for_each_reminder(migrated, purpose):
    conn = raw(migrated)
    try:
        _, channel = _a_channel(conn)
        insert(conn, "channel_template", template_row(channel, "reminder_one", purpose))
        error = _refused(conn, "channel_template", template_row(channel, "reminder_two", purpose))
    finally:
        conn.close()

    assert error.args[0] == ER_DUP_ENTRY
    assert ONE_ACTIVE_REMINDER in str(error)


@pytest.mark.integration
def test_disabled_reminders_agent_replies_and_other_channels_are_not_limited(migrated):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        channel = insert(conn, "channel", channel_row(tenant, app, "111"))
        other = insert(conn, "channel", channel_row(tenant, app, "222"))
        for purpose in ("queue_reminder", "timeout_reminder"):
            # One active of each, beside one another, and any number disabled.
            insert(conn, "channel_template", template_row(channel, f"{purpose}_now", purpose))
            for n in range(2):
                insert(
                    conn,
                    "channel_template",
                    template_row(channel, f"{purpose}_old_{n}", purpose, status="disabled"),
                )
            # The same purpose on another channel is that channel's own.
            insert(conn, "channel_template", template_row(other, f"{purpose}_now", purpose))
        for n in range(2):
            insert(conn, "channel_template", template_row(channel, f"agent_reply_{n}"))
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT channel_id, purpose, status, COUNT(*) FROM channel_template"
                " GROUP BY channel_id, purpose, status ORDER BY channel_id, purpose, status"
            )
            counts = list(cursor.fetchall())
    finally:
        conn.close()

    assert counts == [
        (channel, "agent_reply", "active", 2),
        (channel, "queue_reminder", "active", 1),
        (channel, "queue_reminder", "disabled", 2),
        (channel, "timeout_reminder", "active", 1),
        (channel, "timeout_reminder", "disabled", 2),
        (other, "queue_reminder", "active", 1),
        (other, "timeout_reminder", "active", 1),
    ]


@pytest.mark.integration
def test_a_disabled_reminder_cannot_be_made_a_second_active_one(migrated):
    conn = raw(migrated)
    try:
        _, channel = _a_channel(conn)
        insert(conn, "channel_template", template_row(channel, "reminder_one", "queue_reminder"))
        old = insert(
            conn, "channel_template", template_row(channel, "reminder_two", "queue_reminder", status="disabled")
        )
        with pytest.raises(pymysql.err.MySQLError) as refused:
            with conn.cursor() as cursor:
                cursor.execute("UPDATE channel_template SET status = 'active' WHERE id = %s", (old,))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert ONE_ACTIVE_REMINDER in str(refused.value)


@pytest.mark.integration
def test_the_instance_record_takes_no_second_row(migrated):
    conn = raw(migrated)
    try:
        same_key = _refused(
            conn, "chatbot_instance", {"singleton": 1, "env": "demo", "created_at": MOMENT}
        )
        other_key = _refused(
            conn, "chatbot_instance", {"singleton": 2, "env": "demo", "created_at": MOMENT}
        )
    finally:
        conn.close()

    assert same_key.args[0] == ER_DUP_ENTRY
    assert other_key.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert "ck_chatbot_instance_singleton" in str(other_key)


@pytest.mark.integration
def test_the_instance_record_names_an_instance(migrated):
    conn = raw(migrated)
    try:
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM chatbot_instance")
        error = _refused(
            conn, "chatbot_instance", {"singleton": 1, "env": "staging", "created_at": MOMENT}
        )
    finally:
        conn.close()

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert "ck_chatbot_instance_env" in str(error)


# --- the app's startup check (CHAT-007)


@pytest.mark.database_check
def test_a_database_that_cannot_be_reached_is_refused_without_its_password():
    # A port nothing listens on: taken from the system, then given back.
    with socket.socket() as placeholder:
        placeholder.bind(("127.0.0.1", 0))
        port = placeholder.getsockname()[1]

    with pytest.raises(db.InstanceError, match="cannot read the instance record") as refused:
        db.check_database(f"mysql://app:s3cret%21@127.0.0.1:{port}/chatbot", "demo")

    assert "MYSQL_URL" in str(refused.value)
    for shown in (str(refused.value), str(refused.value.__cause__)):
        assert "s3cret" not in shown


@pytest.mark.database_check
def test_a_server_that_takes_the_connection_and_says_nothing_is_refused(monkeypatch):
    """Not waited on for ever: a process stuck there is up, serves nothing and is never restarted."""
    monkeypatch.setattr(db, "CHECK_READ_TIMEOUT_SECONDS", 0.5)
    outcome = []

    def check(url):
        try:
            db.check_database(url, "demo")
        except Exception as error:  # handed to the assertions below
            outcome.append(error)

    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(1)
        url = f"mysql://app:pw@127.0.0.1:{silent.getsockname()[1]}/chatbot"
        # On a thread, so that a check that does wait for ever fails this test
        # instead of hanging the suite.
        thread = threading.Thread(target=check, args=(url,), daemon=True)
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive(), "the check is still waiting on a server that says nothing"

    [error] = outcome
    assert isinstance(error, db.InstanceError)
    assert "cannot read the instance record" in str(error)
    # The read timing out, not the connection: the server did take it.
    assert "2013" in str(error.__cause__)


@pytest.mark.database_check
@pytest.mark.parametrize("url", [None, "", "mysql://user:s3cret@host", "mysql://app:s3cret/tail9@host:3306/db"])
def test_the_startup_check_refuses_an_unusable_url(url):
    with pytest.raises(db.InstanceError, match="MYSQL_URL") as refused:
        db.check_database(url, "demo")

    assert "s3cret" not in str(refused.value)


@pytest.mark.integration
def test_the_startup_check_accepts_the_database_the_migrations_wrote(migrated):
    assert db.check_database(migrated, "demo") == "demo"


@pytest.mark.integration
def test_the_startup_check_refuses_the_other_instance(migrated):
    with pytest.raises(db.InstanceError) as refused:
        db.check_database(migrated, "production")

    assert "demo instance" in str(refused.value)
    assert "CHATBOT_ENV=production" in str(refused.value)
    assert migrated not in str(refused.value)


@pytest.mark.integration
@pytest.mark.parametrize("target", [None, "0001"])
def test_the_startup_check_refuses_a_database_without_the_instance_table(
    mysql_url, monkeypatch, target
):
    """Unlike the migrations, which take it for a database from before 0002."""
    empty(mysql_url)
    if target:
        migrate(monkeypatch, mysql_url, "demo", target=target)

    with pytest.raises(db.InstanceError, match="migrations have not run"):
        db.check_database(mysql_url, "demo")


@pytest.mark.integration
def test_the_startup_check_refuses_a_table_without_its_row(migrated):
    conn = raw(migrated)
    try:
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM chatbot_instance")
    finally:
        conn.close()

    with pytest.raises(db.InstanceError, match="no row"):
        db.check_database(migrated, "demo")
