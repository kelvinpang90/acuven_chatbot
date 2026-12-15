"""Migration 0006 against a real MySQL: the assignment settings, groups, members,
categories, record, replies and templates.

Each test builds a database at 0005 and upgrades to 0006 by name rather than to
head, so a later migration does not change what is checked here. Structures are
read from information_schema, column by column, against DESIGN_WORKBENCH.md
sections 5.4, 5.5, 5.6, 5.9, 5.11 and 5.12. That every CHECK refuses what it
should, and that a channel keeps one active template for each reminder, is
tests/test_tenancy_db.py's, with the others.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import pymysql
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.test_audit_tenant_migration import _execute, _select
from tests.test_migrations import (
    ASSIGNMENT_TABLES,
    BACKEND,
    WORKBENCH_TABLES,
    _snapshot,
    _structure,
    account_row,
    category_row,
    channel_row,
    conversation_row,
    empty,
    event_row,
    group_row,
    insert,
    login_attempt_row,
    member_row,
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
from tests.test_workbench_migration import _with_a_row_in_every_table

pytestmark = pytest.mark.integration

TARGET = "0006"
PREVIOUS = "0005"
ER_DUP_ENTRY = 1062
ER_ROW_IS_REFERENCED_2 = 1451

# The moments the writer gives: no default, as services/clock.py has it.
NOT_NULL_MOMENT = ["datetime(3)", "NO", None, ""]
NULL_MOMENT = ["datetime(3)", "YES", None, ""]
ID = ["bigint unsigned", "NO", None, ""]
NULL_ID = ["bigint unsigned", "YES", None, ""]
PRIMARY = ["bigint unsigned", "NO", None, "auto_increment"]
# 0004's `customer_conversation.round_no`, without its default: the writer gives the round.
ROUND_NO = ["int unsigned", "NO", None, ""]

COLUMNS = {
    "agent_group": {
        "id": PRIMARY,
        "tenant_id": ID,
        "name": ["varchar(64)", "NO", None, ""],
        "created_at": NOT_NULL_MOMENT,
        "deleted_at": NULL_MOMENT,
    },
    # No tenant of its own: the group's.
    "agent_group_member": {
        "group_id": ID,
        "account_id": ID,
        "created_at": NOT_NULL_MOMENT,
    },
    "conversation_category": {
        "id": PRIMARY,
        "tenant_id": ID,
        "name": ["varchar(24)", "NO", None, ""],
        "description": ["varchar(255)", "YES", None, ""],
        "group_id": ID,
        "position": ["smallint", "NO", None, ""],
        "deleted_at": NULL_MOMENT,
    },
    "assignment_settings": {
        "tenant_id": ID,
        "strategy": ["varchar(16)", "NO", "round_robin", ""],
        "default_group_id": NULL_ID,
        "menu_wait_seconds": ["smallint unsigned", "NO", "120", ""],
        "idle_away_seconds": ["smallint unsigned", "NO", "900", ""],
        "reply_timeout_seconds": ["smallint unsigned", "NO", "300", ""],
        "max_auto_assigned": ["smallint unsigned", "NO", "5", ""],
        "updated_at": NOT_NULL_MOMENT,
    },
    "assignment_event": {
        "id": PRIMARY,
        "tenant_id": ID,
        "customer_conversation_id": ID,
        "round_no": ROUND_NO,
        "kind": ["varchar(16)", "NO", None, ""],
        "from_account_id": NULL_ID,
        "to_account_id": NULL_ID,
        "from_group_id": NULL_ID,
        "to_group_id": NULL_ID,
        "actor_kind": ["varchar(16)", "NO", None, ""],
        "actor_account_id": NULL_ID,
        "reason": ["varchar(32)", "YES", None, ""],
        "category_id": NULL_ID,
        "created_at": NOT_NULL_MOMENT,
    },
    "agent_outbound": {
        "id": PRIMARY,
        "tenant_id": ID,
        "customer_conversation_id": ID,
        "account_id": ID,
        "idempotency_key": ["varchar(64)", "NO", None, ""],
        "body": ["text", "YES", None, ""],
        "status": ["varchar(16)", "NO", "pending", ""],
        "round_no": ROUND_NO,
        "created_at": NOT_NULL_MOMENT,
        "sent_at": NULL_MOMENT,
    },
    # No tenant of its own: the channel's.
    "channel_template": {
        "id": PRIMARY,
        "channel_id": ID,
        "purpose": ["varchar(16)", "NO", None, ""],
        "name": ["varchar(512)", "NO", None, ""],
        "language": ["varchar(16)", "NO", None, ""],
        "body": ["text", "NO", None, ""],
        "slot_count": ["tinyint unsigned", "NO", "0", ""],
        "status": ["varchar(16)", "NO", "active", ""],
        "active_reminder": ["varchar(16)", "YES", None, "VIRTUAL GENERATED"],
    },
}

# name -> (unique, columns). No index of MySQL's own making for a foreign key:
# the ones written serve.
INDEXES = {
    "agent_group": {
        "PRIMARY": (True, ["id"]),
        "idx_agent_group_tenant_id": (False, ["tenant_id"]),
    },
    "agent_group_member": {
        "PRIMARY": (True, ["group_id", "account_id"]),
        "idx_agent_group_member_account_id": (False, ["account_id"]),
    },
    "conversation_category": {
        "PRIMARY": (True, ["id"]),
        "idx_conversation_category_tenant_id_position": (False, ["tenant_id", "position"]),
        "idx_conversation_category_group_id": (False, ["group_id"]),
    },
    "assignment_settings": {
        "PRIMARY": (True, ["tenant_id"]),
        "idx_assignment_settings_default_group_id": (False, ["default_group_id"]),
    },
    "assignment_event": {
        "PRIMARY": (True, ["id"]),
        "idx_assignment_event_tenant_id_created_at": (False, ["tenant_id", "created_at"]),
        "idx_assignment_event_customer_conversation_id_round_no": (
            False,
            ["customer_conversation_id", "round_no"],
        ),
        "idx_assignment_event_from_account_id": (False, ["from_account_id"]),
        "idx_assignment_event_to_account_id": (False, ["to_account_id"]),
        "idx_assignment_event_from_group_id": (False, ["from_group_id"]),
        "idx_assignment_event_to_group_id": (False, ["to_group_id"]),
        "idx_assignment_event_actor_account_id": (False, ["actor_account_id"]),
        "idx_assignment_event_category_id": (False, ["category_id"]),
    },
    "agent_outbound": {
        "PRIMARY": (True, ["id"]),
        "uq_agent_outbound_customer_conversation_id_idempotency_key": (
            True,
            ["customer_conversation_id", "idempotency_key"],
        ),
        "idx_agent_outbound_tenant_id": (False, ["tenant_id"]),
        "idx_agent_outbound_account_id": (False, ["account_id"]),
    },
    "channel_template": {
        "PRIMARY": (True, ["id"]),
        "uq_channel_template_channel_id_name_language": (True, ["channel_id", "name", "language"]),
        "uq_channel_template_channel_id_active_reminder": (True, ["channel_id", "active_reminder"]),
    },
}

FOREIGN_KEYS = {
    "agent_group": {("tenant_id", "tenant")},
    "agent_group_member": {("group_id", "agent_group"), ("account_id", "workbench_account")},
    "conversation_category": {("tenant_id", "tenant"), ("group_id", "agent_group")},
    "assignment_settings": {("tenant_id", "tenant"), ("default_group_id", "agent_group")},
    "assignment_event": {
        ("tenant_id", "tenant"),
        ("customer_conversation_id", "customer_conversation"),
        ("from_account_id", "workbench_account"),
        ("to_account_id", "workbench_account"),
        ("from_group_id", "agent_group"),
        ("to_group_id", "agent_group"),
        ("actor_account_id", "workbench_account"),
        ("category_id", "conversation_category"),
    },
    "agent_outbound": {
        ("tenant_id", "tenant"),
        ("customer_conversation_id", "customer_conversation"),
        ("account_id", "workbench_account"),
    },
    "channel_template": {("channel_id", "channel")},
}

CHECKS = {
    "agent_group": set(),
    "agent_group_member": set(),
    "conversation_category": set(),
    "assignment_settings": {"ck_assignment_settings_strategy"},
    "assignment_event": {"ck_assignment_event_kind", "ck_assignment_event_actor_kind"},
    "agent_outbound": {"ck_agent_outbound_status"},
    "channel_template": {"ck_channel_template_purpose", "ck_channel_template_status"},
}


def _at_0005(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _tables(url) -> set[str]:
    return {row[0] for row in _select(url, "SHOW TABLES")}


def _indexes(url, table: str) -> dict[str, tuple[bool, list[str]]]:
    indexes = {}
    for name, non_unique, column in _select(
        url,
        "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME FROM information_schema.STATISTICS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY INDEX_NAME, SEQ_IN_INDEX",
        (table,),
    ):
        indexes.setdefault(name, (not non_unique, []))[1].append(column)
    return indexes


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0005(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


@pytest.fixture
def world(migrated) -> dict[str, int]:
    """A tenant with a channel, a colleague, a conversation and a group."""
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        channel = insert(conn, "channel", channel_row(tenant, app, "111"))
        return {
            "tenant": tenant,
            "app": app,
            "channel": channel,
            "account": insert(conn, "workbench_account", account_row(tenant)),
            "conversation": insert(conn, "customer_conversation", conversation_row(tenant, channel)),
            "group": insert(conn, "agent_group", group_row(tenant)),
        }
    finally:
        conn.close()


# --- the tables -----------------------------------------------------------------------


def test_the_migration_follows_0005():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.parametrize("table", ASSIGNMENT_TABLES)
def test_the_columns(migrated, table):
    columns = _select(
        migrated,
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )

    assert {name: rest for name, *rest in columns} == COLUMNS[table]


@pytest.mark.parametrize("table", ASSIGNMENT_TABLES)
def test_the_keys_and_indexes(migrated, table):
    assert _indexes(migrated, table) == INDEXES[table]


@pytest.mark.parametrize("table", ASSIGNMENT_TABLES)
def test_every_foreign_key_leads_an_index_written_for_it(migrated, table):
    """MySQL makes an index of its own, named after the key, only when none leads with the column."""
    indexes = _indexes(migrated, table)
    leading = {columns[0] for _, columns in indexes.values()}

    for column, _ in FOREIGN_KEYS[table]:
        assert column in leading, column
        assert f"fk_{table}_{column}" not in indexes, column


@pytest.mark.parametrize("table", ASSIGNMENT_TABLES)
def test_every_foreign_key_restricts(migrated, table):
    keys = _select(
        migrated,
        "SELECT k.CONSTRAINT_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, r.DELETE_RULE"
        " FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r"
        " ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME"
        " WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME = %s",
        (table,),
    )

    assert set(keys) == {
        (f"fk_{table}_{column}", column, target, "id", "RESTRICT") for column, target in FOREIGN_KEYS[table]
    }


@pytest.mark.parametrize("table", ASSIGNMENT_TABLES)
def test_the_checks(migrated, table):
    checks = _select(
        migrated,
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND CONSTRAINT_TYPE = 'CHECK'",
        (table,),
    )

    assert {row[0] for row in checks} == CHECKS[table]


@pytest.mark.parametrize("table", ASSIGNMENT_TABLES)
def test_the_table_options(migrated, table):
    [(engine, collation)] = _select(
        migrated,
        "SELECT ENGINE, TABLE_COLLATION FROM information_schema.TABLES"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )

    assert (engine, collation) == ("InnoDB", "utf8mb4_unicode_ci")


def test_the_defaults_new_settings_a_reply_and_a_template_get(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, "assignment_settings", settings_row(world["tenant"]))
        insert(conn, "agent_outbound", outbound_row(world["tenant"], world["conversation"], world["account"]))
        template = template_row(world["channel"])
        del template["slot_count"]
        insert(conn, "channel_template", template)
    finally:
        conn.close()

    assert _select(
        migrated,
        "SELECT strategy, default_group_id, menu_wait_seconds, idle_away_seconds,"
        " reply_timeout_seconds, max_auto_assigned FROM assignment_settings",
    ) == [("round_robin", None, 120, 900, 300, 5)]
    assert _select(migrated, "SELECT status, sent_at FROM agent_outbound") == [("pending", None)]
    assert _select(migrated, "SELECT status, slot_count, active_reminder FROM channel_template") == [
        ("active", 0, None)
    ]


def test_an_active_reminder_carries_its_purpose_and_a_disabled_one_none(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, "channel_template", template_row(world["channel"], "queue_now", "queue_reminder"))
        insert(
            conn,
            "channel_template",
            template_row(world["channel"], "queue_old", "queue_reminder", status="disabled"),
        )
    finally:
        conn.close()

    assert _select(migrated, "SELECT name, active_reminder FROM channel_template ORDER BY id") == [
        ("queue_now", "queue_reminder"),
        ("queue_old", None),
    ]


# --- the unique keys --------------------------------------------------------------------


def test_the_settings_are_one_row_for_each_tenant(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, "assignment_settings", settings_row(world["tenant"]))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "assignment_settings", settings_row(world["tenant"], strategy="least_busy"))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY


def test_a_colleague_is_in_a_group_once(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, "agent_group_member", member_row(world["group"], world["account"]))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "agent_group_member", member_row(world["group"], world["account"]))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY


def test_an_idempotency_key_is_taken_once_in_a_conversation(migrated, world):
    tenant, account = world["tenant"], world["account"]
    conn = raw(migrated)
    try:
        other = insert(conn, "customer_conversation", conversation_row(tenant, world["channel"], "60100000002"))
        insert(conn, "agent_outbound", outbound_row(tenant, world["conversation"], account, "k-1"))
        # The same key in another conversation is that conversation's own.
        insert(conn, "agent_outbound", outbound_row(tenant, other, account, "k-1"))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "agent_outbound", outbound_row(tenant, world["conversation"], account, "k-1", status="sent"))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert "uq_agent_outbound_customer_conversation_id_idempotency_key" in str(refused.value)


def test_a_template_name_and_language_are_taken_once_on_a_channel(migrated, world):
    channel = world["channel"]
    conn = raw(migrated)
    try:
        insert(conn, "channel_template", template_row(channel, "followup"))
        # The same name in another language is another template.
        insert(conn, "channel_template", template_row(channel, "followup", language="ms"))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "channel_template", template_row(channel, "followup", status="disabled"))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert "uq_channel_template_channel_id_name_language" in str(refused.value)


# --- deleting what is pointed at --------------------------------------------------------


def _deleting_is_refused(url, table: str, row_id: int) -> pymysql.err.MySQLError:
    conn = raw(url)
    try:
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute(f"DELETE FROM {table} WHERE id = %s", (row_id,))
    finally:
        conn.close()
    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    return refused.value


@pytest.mark.parametrize(
    ("table", "row", "key"),
    [
        ("agent_group_member", lambda w: member_row(w["group"], w["account"]), "fk_agent_group_member_group_id"),
        (
            "conversation_category",
            lambda w: category_row(w["tenant"], w["group"]),
            "fk_conversation_category_group_id",
        ),
        (
            "assignment_settings",
            lambda w: settings_row(w["tenant"], default_group_id=w["group"]),
            "fk_assignment_settings_default_group_id",
        ),
        (
            "assignment_event",
            lambda w: event_row(w["tenant"], w["conversation"], kind="group_set", to_group_id=w["group"]),
            "fk_assignment_event_to_group_id",
        ),
    ],
    ids=["member", "category", "settings", "event"],
)
def test_a_group_pointed_at_cannot_be_deleted(migrated, world, table, row, key):
    conn = raw(migrated)
    try:
        insert(conn, table, row(world))
    finally:
        conn.close()

    assert key in str(_deleting_is_refused(migrated, "agent_group", world["group"]))


@pytest.mark.parametrize(
    ("table", "row", "key"),
    [
        (
            "assignment_event",
            lambda w: event_row(w["tenant"], w["conversation"]),
            "fk_assignment_event_customer_conversation_id",
        ),
        (
            "agent_outbound",
            lambda w: outbound_row(w["tenant"], w["conversation"], w["account"]),
            "fk_agent_outbound_customer_conversation_id",
        ),
    ],
    ids=["event", "reply"],
)
def test_a_conversation_pointed_at_cannot_be_deleted(migrated, world, table, row, key):
    conn = raw(migrated)
    try:
        insert(conn, table, row(world))
    finally:
        conn.close()

    assert key in str(_deleting_is_refused(migrated, "customer_conversation", world["conversation"]))


@pytest.mark.parametrize(
    ("table", "row", "key"),
    [
        ("agent_group_member", lambda w: member_row(w["group"], w["account"]), "fk_agent_group_member_account_id"),
        (
            "agent_outbound",
            lambda w: outbound_row(w["tenant"], w["conversation"], w["account"]),
            "fk_agent_outbound_account_id",
        ),
        (
            "assignment_event",
            lambda w: event_row(
                w["tenant"], w["conversation"], kind="assigned", actor_kind="supervisor",
                actor_account_id=w["account"],
            ),
            "fk_assignment_event_actor_account_id",
        ),
    ],
    ids=["member", "reply", "event"],
)
def test_an_account_pointed_at_cannot_be_deleted(migrated, world, table, row, key):
    conn = raw(migrated)
    try:
        insert(conn, table, row(world))
    finally:
        conn.close()

    assert key in str(_deleting_is_refused(migrated, "workbench_account", world["account"]))


def test_a_category_in_the_record_cannot_be_deleted(migrated, world):
    conn = raw(migrated)
    try:
        category = insert(conn, "conversation_category", category_row(world["tenant"], world["group"]))
        insert(
            conn,
            "assignment_event",
            event_row(world["tenant"], world["conversation"], kind="group_set", category_id=category),
        )
    finally:
        conn.close()

    assert "fk_assignment_event_category_id" in str(
        _deleting_is_refused(migrated, "conversation_category", category)
    )


def test_a_channel_with_a_template_cannot_be_deleted(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, "channel_template", template_row(world["channel"]))
    finally:
        conn.close()

    assert "fk_channel_template_channel_id" in str(_deleting_is_refused(migrated, "channel", world["channel"]))


def test_a_tenant_with_only_settings_cannot_be_deleted(migrated):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("lonely"))
        insert(conn, "assignment_settings", settings_row(tenant))
    finally:
        conn.close()

    assert "fk_assignment_settings_tenant_id" in str(_deleting_is_refused(migrated, "tenant", tenant))


# --- the tables from before 0006 ---------------------------------------------------------


def _with_a_row_in_every_earlier_table(url) -> None:
    """A database at 0005 with something in every table 0001 to 0005 built."""
    _with_a_row_in_every_table(url)
    [(tenant,)] = _select(url, "SELECT id FROM tenant")
    conn = raw(url)
    try:
        account = insert(conn, "workbench_account", account_row(tenant))
        insert(conn, "workbench_session", session_row(tenant, account))
        insert(conn, "workbench_login_attempt", login_attempt_row(tenant_id=tenant, account_id=account, outcome="success"))
        insert(conn, "workbench_notice", notice_row(tenant, account))
    finally:
        conn.close()


def test_upgrading_and_downgrading_leave_every_earlier_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0005(mysql_url, monkeypatch)
    _with_a_row_in_every_earlier_table(url)
    before = _snapshot(url)
    assert all(rows for _, rows in before.values()), "every table should have a row"
    assert set(WORKBENCH_TABLES) <= set(before)
    earlier = set(before) - {"alembic_version"}

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before) | set(ASSIGNMENT_TABLES)
    assert {table: after[table] for table in earlier} == {table: before[table] for table in earlier}
    assert after["alembic_version"][1] == [(TARGET,)]

    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


def test_the_writes_from_before_0006_still_go_in(migrated):
    """The container from before this migration runs on during the switch."""
    _with_a_row_in_every_earlier_table(migrated)

    for table in WORKBENCH_TABLES:
        assert _select(migrated, f"SELECT COUNT(*) FROM {table}")[0][0] == 1, table


def test_downgrading_with_rows_in_place_drops_only_the_new_tables(migrated, world, monkeypatch):
    tenant, conversation, account, group = world["tenant"], world["conversation"], world["account"], world["group"]
    conn = raw(migrated)
    try:
        insert(conn, "agent_group_member", member_row(group, account))
        category = insert(conn, "conversation_category", category_row(tenant, group))
        insert(conn, "assignment_settings", settings_row(tenant, default_group_id=group))
        insert(
            conn,
            "assignment_event",
            event_row(tenant, conversation, kind="assigned", actor_kind="auto", to_account_id=account,
                      to_group_id=group, category_id=category, reason="round_robin"),
        )
        insert(conn, "agent_outbound", outbound_row(tenant, conversation, account))
        insert(conn, "channel_template", template_row(world["channel"], "queue_now", "queue_reminder"))
    finally:
        conn.close()

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert not _tables(migrated) & set(ASSIGNMENT_TABLES)
    assert _select(migrated, "SELECT id, slug FROM tenant") == [(tenant, "acuven")]
    assert _select(migrated, "SELECT id FROM workbench_account") == [(account,)]
    assert _select(migrated, "SELECT id FROM customer_conversation") == [(conversation,)]
    assert _select(migrated, "SELECT version_num FROM alembic_version") == [(PREVIOUS,)]


# --- failing part way --------------------------------------------------------------------


def test_run_again_after_some_tables_were_built_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated, ASSIGNMENT_TABLES)

    # Stopped after the first five tables: the version still 0005.
    _execute(
        migrated,
        "DROP TABLE channel_template",
        "DROP TABLE agent_outbound",
        f"UPDATE alembic_version SET version_num = '{PREVIOUS}'",
    )

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated, ASSIGNMENT_TABLES) == expected
    assert _select(migrated, "SELECT version_num FROM alembic_version") == [(TARGET,)]
