"""Migration 0005 against a real MySQL: the workbench accounts, sessions, login record and notices.

Each test builds a database at 0004 and upgrades to 0005 by name rather than to
head, so a later migration does not change what is checked here. Structures are
read from information_schema, column by column, against DESIGN_WORKBENCH.md
sections 5.1, 5.2, 5.3 and 5.10. That every CHECK refuses what it should is
tests/test_tenancy_db.py's, with the others.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import json

import pymysql
import pytest

from tests.test_audit_tenant_migration import _execute, _old_rows, _select, _tenant_with_channels
from tests.test_migrations import (
    AUDIT_TABLES,
    MOMENT,
    WORKBENCH_TABLES,
    _snapshot,
    _structure,
    account_row,
    bot_row,
    conversation_row,
    empty,
    insert,
    login_attempt_row,
    migrate,
    notice_row,
    raw,
    session_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

TARGET = "0005"
PREVIOUS = "0004"
ER_DUP_ENTRY = 1062
ER_ROW_IS_REFERENCED_2 = 1451

# The moments the writer gives: no default, as services/clock.py has it.
NOT_NULL_MOMENT = ["datetime(3)", "NO", None, ""]
NULL_MOMENT = ["datetime(3)", "YES", None, ""]
ID = ["bigint unsigned", "NO", None, ""]
NULL_ID = ["bigint unsigned", "YES", None, ""]
PRIMARY = ["bigint unsigned", "NO", None, "auto_increment"]

COLUMNS = {
    "workbench_account": {
        "id": PRIMARY,
        "tenant_id": ID,
        "username": ["varchar(32)", "NO", None, ""],
        "password_hash": ["varchar(255)", "NO", None, ""],
        "temp_password_expires_at": NULL_MOMENT,
        "role": ["varchar(16)", "NO", None, ""],
        "platform_staff": ["tinyint(1)", "NO", "0", ""],
        "expires_at": NULL_MOMENT,
        "notify_number": ["varchar(20)", "YES", None, ""],
        "presence": ["varchar(8)", "NO", "away", ""],
        "idle_due_at": NULL_MOMENT,
        "last_seen_at": NULL_MOMENT,
        "last_auto_assigned_at": NULL_MOMENT,
        "created_at": NOT_NULL_MOMENT,
        "password_updated_at": NOT_NULL_MOMENT,
        "disabled_at": NULL_MOMENT,
    },
    "workbench_session": {
        "id": PRIMARY,
        "tenant_id": ID,
        "account_id": ID,
        "token_hash": ["char(64)", "NO", None, ""],
        "created_at": NOT_NULL_MOMENT,
        "expires_at": NOT_NULL_MOMENT,
        "revoked_at": NULL_MOMENT,
        "bad_password_count": ["tinyint", "NO", "0", ""],
    },
    "workbench_login_attempt": {
        "id": PRIMARY,
        "occurred_at": NOT_NULL_MOMENT,
        "throttle_key": ["char(64)", "NO", None, ""],
        "source_key": ["char(64)", "NO", None, ""],
        "tenant_id": NULL_ID,
        "account_id": NULL_ID,
        "outcome": ["varchar(16)", "NO", None, ""],
    },
    # No conversation or group column yet: W-04 adds them.
    "workbench_notice": {
        "id": PRIMARY,
        "tenant_id": ID,
        "account_id": ID,
        "kind": ["varchar(32)", "NO", None, ""],
        "subject_account_id": NULL_ID,
        "created_at": NOT_NULL_MOMENT,
        "read_at": NULL_MOMENT,
        "whatsapp_sent_at": NULL_MOMENT,
    },
}

# name -> (unique, columns). No index of MySQL's own making for a foreign key:
# the ones written serve.
INDEXES = {
    "workbench_account": {
        "PRIMARY": (True, ["id"]),
        "uq_workbench_account_tenant_id_username": (True, ["tenant_id", "username"]),
    },
    "workbench_session": {
        "PRIMARY": (True, ["id"]),
        "uq_workbench_session_token_hash": (True, ["token_hash"]),
        "idx_workbench_session_tenant_id": (False, ["tenant_id"]),
        "idx_workbench_session_account_id": (False, ["account_id"]),
    },
    "workbench_login_attempt": {
        "PRIMARY": (True, ["id"]),
        "idx_workbench_login_attempt_throttle_key_occurred_at": (False, ["throttle_key", "occurred_at"]),
        "idx_workbench_login_attempt_source_key_occurred_at": (False, ["source_key", "occurred_at"]),
        "idx_workbench_login_attempt_tenant_id": (False, ["tenant_id"]),
        "idx_workbench_login_attempt_account_id": (False, ["account_id"]),
    },
    "workbench_notice": {
        "PRIMARY": (True, ["id"]),
        "idx_workbench_notice_tenant_id": (False, ["tenant_id"]),
        "idx_workbench_notice_account_id": (False, ["account_id"]),
        "idx_workbench_notice_subject_account_id": (False, ["subject_account_id"]),
    },
}

FOREIGN_KEYS = {
    "workbench_account": {("tenant_id", "tenant")},
    "workbench_session": {("tenant_id", "tenant"), ("account_id", "workbench_account")},
    "workbench_login_attempt": {("tenant_id", "tenant"), ("account_id", "workbench_account")},
    "workbench_notice": {
        ("tenant_id", "tenant"),
        ("account_id", "workbench_account"),
        ("subject_account_id", "workbench_account"),
    },
}

CHECKS = {
    "workbench_account": {
        "ck_workbench_account_role",
        "ck_workbench_account_presence",
        "ck_workbench_account_platform_staff_expires_at",
    },
    "workbench_session": {"ck_workbench_session_expires_after_created"},
    "workbench_login_attempt": {"ck_workbench_login_attempt_outcome"},
    "workbench_notice": {"ck_workbench_notice_kind"},
}


def _at_0004(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _tables(url) -> set[str]:
    return {row[0] for row in _select(url, "SHOW TABLES")}


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0004(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


@pytest.fixture
def tenant(migrated) -> int:
    conn = raw(migrated)
    try:
        return insert(conn, "tenant", tenant_row("acuven"))
    finally:
        conn.close()


# --- the tables -----------------------------------------------------------------------


@pytest.mark.parametrize("table", WORKBENCH_TABLES)
def test_the_columns(migrated, table):
    columns = _select(
        migrated,
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )

    assert {name: rest for name, *rest in columns} == COLUMNS[table]


@pytest.mark.parametrize("table", WORKBENCH_TABLES)
def test_the_keys_and_indexes(migrated, table):
    indexes = {}
    for name, non_unique, column in _select(
        migrated,
        "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME FROM information_schema.STATISTICS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY INDEX_NAME, SEQ_IN_INDEX",
        (table,),
    ):
        indexes.setdefault(name, (not non_unique, []))[1].append(column)

    assert indexes == INDEXES[table]


@pytest.mark.parametrize("table", WORKBENCH_TABLES)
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


@pytest.mark.parametrize("table", WORKBENCH_TABLES)
def test_the_checks(migrated, table):
    checks = _select(
        migrated,
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND CONSTRAINT_TYPE = 'CHECK'",
        (table,),
    )

    assert {row[0] for row in checks} == CHECKS[table]


@pytest.mark.parametrize("table", WORKBENCH_TABLES)
def test_the_table_options(migrated, table):
    [(engine, collation)] = _select(
        migrated,
        "SELECT ENGINE, TABLE_COLLATION FROM information_schema.TABLES"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )

    assert (engine, collation) == ("InnoDB", "utf8mb4_unicode_ci")


def test_the_defaults_a_new_account_and_session_get(migrated, tenant):
    conn = raw(migrated)
    try:
        account = insert(conn, "workbench_account", account_row(tenant))
        insert(conn, "workbench_session", session_row(tenant, account))
    finally:
        conn.close()

    assert _select(migrated, "SELECT platform_staff, expires_at, presence FROM workbench_account") == [
        (0, None, "away")
    ]
    assert _select(migrated, "SELECT bad_password_count, revoked_at FROM workbench_session") == [(0, None)]


# --- the unique keys --------------------------------------------------------------------


def test_a_username_is_taken_once_in_a_tenant(migrated, tenant):
    conn = raw(migrated)
    try:
        insert(conn, "workbench_account", account_row(tenant, "alice"))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "workbench_account", account_row(tenant, "alice", role="supervisor"))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert "uq_workbench_account_tenant_id_username" in str(refused.value)


def test_the_same_username_in_two_tenants_is_two_accounts(migrated, tenant):
    conn = raw(migrated)
    try:
        other = insert(conn, "tenant", tenant_row("other"))
        for owner in (tenant, other):
            insert(conn, "workbench_account", account_row(owner, "alice"))
    finally:
        conn.close()

    assert _select(migrated, "SELECT tenant_id, username FROM workbench_account ORDER BY id") == [
        (tenant, "alice"),
        (other, "alice"),
    ]


def test_a_token_digest_belongs_to_one_session_in_the_instance(migrated, tenant):
    conn = raw(migrated)
    try:
        other = insert(conn, "tenant", tenant_row("other"))
        first = insert(conn, "workbench_account", account_row(tenant))
        second = insert(conn, "workbench_account", account_row(other))
        insert(conn, "workbench_session", session_row(tenant, first, "a" * 64))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "workbench_session", session_row(other, second, "a" * 64))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert "uq_workbench_session_token_hash" in str(refused.value)


# --- deleting what is pointed at --------------------------------------------------------


def test_a_tenant_with_an_account_cannot_be_deleted(migrated, tenant):
    conn = raw(migrated)
    try:
        insert(conn, "workbench_account", account_row(tenant))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM tenant WHERE id = %s", (tenant,))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    assert "fk_workbench_account_tenant_id" in str(refused.value)


@pytest.mark.parametrize(
    ("table", "row", "key"),
    [
        ("workbench_session", lambda tenant, account: session_row(tenant, account), "fk_workbench_session_account_id"),
        (
            "workbench_login_attempt",
            lambda tenant, account: login_attempt_row(tenant_id=tenant, account_id=account, outcome="success"),
            "fk_workbench_login_attempt_account_id",
        ),
        ("workbench_notice", lambda tenant, account: notice_row(tenant, account), "fk_workbench_notice_account_id"),
    ],
    ids=["session", "login-attempt", "notice"],
)
def test_an_account_pointed_at_cannot_be_deleted(migrated, tenant, table, row, key):
    conn = raw(migrated)
    try:
        account = insert(conn, "workbench_account", account_row(tenant))
        insert(conn, table, row(tenant, account))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM workbench_account WHERE id = %s", (account,))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    assert key in str(refused.value)


def test_the_account_a_notice_is_about_cannot_be_deleted(migrated, tenant):
    conn = raw(migrated)
    try:
        supervisor = insert(conn, "workbench_account", account_row(tenant, "boss", role="supervisor"))
        colleague = insert(conn, "workbench_account", account_row(tenant, "alice"))
        insert(conn, "workbench_notice", notice_row(tenant, supervisor, subject_account_id=colleague))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM workbench_account WHERE id = %s", (colleague,))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    assert "fk_workbench_notice_subject_account_id" in str(refused.value)


# --- the tables from before 0005 ---------------------------------------------------------


def _with_a_row_in_every_table(url) -> None:
    """A database at 0004 with something in every table 0001 to 0004 built."""
    tenant, [channel] = _tenant_with_channels(url, "first-example", "100000000000001")
    _old_rows(url)
    conn = raw(url)
    try:
        insert(conn, "bot", bot_row(tenant))
        insert(
            conn,
            "config_change",
            {"tenant_id": tenant, "actor": "ops", "action": "create", "target_type": "tenant",
             "target_id": tenant, "changes": json.dumps({"slug": {"from": None, "to": "first-example"}}),
             "created_at": MOMENT},
        )
        insert(
            conn,
            "customer_conversation",
            conversation_row(tenant, channel, state="requested", via="customer", since=MOMENT, expires_at=MOMENT),
        )
    finally:
        conn.close()


def test_upgrading_and_downgrading_leave_every_earlier_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0004(mysql_url, monkeypatch)
    _with_a_row_in_every_table(url)
    before = _snapshot(url)
    assert all(rows for _, rows in before.values()), "every table should have a row"
    earlier = set(before) - {"alembic_version"}

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before) | set(WORKBENCH_TABLES)
    assert {table: after[table] for table in earlier} == {table: before[table] for table in earlier}
    assert after["alembic_version"][1] == [(TARGET,)]

    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


def test_the_writes_from_before_0005_still_go_in(migrated):
    """The container from before this migration runs on during the switch."""
    tenant, [channel] = _tenant_with_channels(migrated, "first-example", "100000000000001")
    _old_rows(migrated)
    conn = raw(migrated)
    try:
        insert(conn, "customer_conversation", conversation_row(tenant, channel))
    finally:
        conn.close()

    for table in AUDIT_TABLES:
        assert _select(migrated, f"SELECT COUNT(*) FROM {table}")[0][0] > 0, table


def test_downgrading_with_accounts_in_place_drops_only_the_new_tables(migrated, tenant, monkeypatch):
    conn = raw(migrated)
    try:
        account = insert(conn, "workbench_account", account_row(tenant))
        insert(conn, "workbench_session", session_row(tenant, account))
        insert(conn, "workbench_login_attempt", login_attempt_row(tenant_id=tenant, account_id=account, outcome="success"))
        insert(conn, "workbench_notice", notice_row(tenant, account, subject_account_id=account))
    finally:
        conn.close()

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert not _tables(migrated) & set(WORKBENCH_TABLES)
    assert _select(migrated, "SELECT id, slug FROM tenant") == [(tenant, "acuven")]
    assert _select(migrated, "SELECT version_num FROM alembic_version") == [(PREVIOUS,)]


# --- failing part way --------------------------------------------------------------------


def test_run_again_after_some_tables_were_built_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated, WORKBENCH_TABLES)

    # Stopped after the first two tables: the version still 0004.
    _execute(
        migrated,
        "DROP TABLE workbench_notice",
        "DROP TABLE workbench_login_attempt",
        f"UPDATE alembic_version SET version_num = '{PREVIOUS}'",
    )

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated, WORKBENCH_TABLES) == expected
    assert _select(migrated, "SELECT version_num FROM alembic_version") == [(TARGET,)]
