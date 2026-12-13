"""Migration 0004 against a real MySQL: the conversation table, and the audit rows filed again.

Each test builds a database at 0003 and upgrades to 0004 by name rather than to
head, so a later migration does not change what is checked here. The audit rows
are written the way the container from before 0003 still writes them during a
deployment -- without a tenant, a channel or a customer. Only 0004's own printed
lines are looked at.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import pymysql
import pytest

from tests.test_audit_tenant_migration import (
    CUSTOMERS,
    DEMO_SLUG,
    _execute,
    _old_columns,
    _old_rows,
    _owners,
    _select,
    _tenant_with_channels,
)
from tests.test_migrations import (
    AUDIT_TABLES,
    MOMENT,
    _structure,
    conversation_row,
    empty,
    insert,
    migrate,
    raw,
)

pytestmark = pytest.mark.integration

TARGET = "0004"
TABLE = "customer_conversation"
ER_DUP_ENTRY = 1062
ER_ROW_IS_REFERENCED_2 = 1451


def _at_0003(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target="0003")
    return url


def _demo_at_0003(url, monkeypatch) -> tuple[int, int]:
    """A database at 0003 with the industry demo channel, and rows the old container wrote since."""
    _at_0003(url, monkeypatch)
    demo, [channel] = _tenant_with_channels(url, DEMO_SLUG, "100000000000001", kind="demo")
    _old_rows(url)
    return demo, channel


def _printed(capsys) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("0004:")]


def _audit_rows(url) -> dict[str, list[tuple]]:
    return {table: _select(url, f"SELECT * FROM {table} ORDER BY id") for table in AUDIT_TABLES}


def _tables(url) -> set[str]:
    return {row[0] for row in _select(url, "SHOW TABLES")}


# --- the table ------------------------------------------------------------------------


def test_the_columns_keys_indexes_and_checks(mysql_url, monkeypatch):
    url = _at_0003(mysql_url, monkeypatch)

    migrate(monkeypatch, url, "demo", target=TARGET)

    columns = _select(
        url,
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (TABLE,),
    )
    assert {name: rest for name, *rest in columns} == {
        "id": ["bigint unsigned", "NO", None, "auto_increment"],
        "tenant_id": ["bigint unsigned", "NO", None, ""],
        "channel_id": ["bigint unsigned", "NO", None, ""],
        "customer_ref": ["varchar(64)", "NO", None, ""],
        "state": ["varchar(16)", "NO", "ai", ""],
        "via": ["varchar(16)", "YES", None, ""],
        "since": ["datetime(3)", "YES", None, ""],
        "last_human_at": ["datetime(3)", "YES", None, ""],
        "expires_at": ["datetime(3)", "YES", None, ""],
        "hold": ["tinyint(1)", "NO", "0", ""],
        "round_no": ["int unsigned", "NO", "0", ""],
        "last_message_at": ["datetime(3)", "YES", None, ""],
        # No default: the writer gives it (services/clock.py).
        "updated_at": ["datetime(3)", "NO", None, ""],
    }

    indexes = {}
    for name, non_unique, column in _select(
        url,
        "SELECT INDEX_NAME, NON_UNIQUE, COLUMN_NAME FROM information_schema.STATISTICS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY INDEX_NAME, SEQ_IN_INDEX",
        (TABLE,),
    ):
        indexes.setdefault(name, (not non_unique, []))[1].append(column)
    # No index of MySQL's own making for a foreign key: the ones written serve.
    assert indexes == {
        "PRIMARY": (True, ["id"]),
        "uq_customer_conversation_channel_id_customer_ref": (True, ["channel_id", "customer_ref"]),
        "idx_customer_conversation_tenant_id_updated_at": (False, ["tenant_id", "updated_at"]),
        "idx_customer_conversation_expires_at": (False, ["expires_at"]),
    }

    keys = _select(
        url,
        "SELECT k.CONSTRAINT_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, r.DELETE_RULE"
        " FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r"
        " ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME"
        " WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME = %s",
        (TABLE,),
    )
    assert set(keys) == {
        ("fk_customer_conversation_tenant_id", "tenant_id", "tenant", "id", "RESTRICT"),
        ("fk_customer_conversation_channel_id", "channel_id", "channel", "id", "RESTRICT"),
    }

    checks = _select(
        url,
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND CONSTRAINT_TYPE = 'CHECK'",
        (TABLE,),
    )
    assert {row[0] for row in checks} == {
        "ck_customer_conversation_state",
        "ck_customer_conversation_via",
        "ck_customer_conversation_ai_no_round",
        "ck_customer_conversation_round_times",
    }
    assert _select(url, f"SELECT * FROM {TABLE}") == []


@pytest.fixture
def two_channels(mysql_url, monkeypatch):
    url = _at_0003(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    tenant, channels = _tenant_with_channels(url, "first-example", "100000000000001", "100000000000002")
    return url, tenant, channels


def test_a_customer_has_one_conversation_on_a_channel(two_channels):
    url, tenant, [channel, _] = two_channels
    conn = raw(url)
    try:
        insert(conn, TABLE, conversation_row(tenant, channel, "60100000001"))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, TABLE, conversation_row(tenant, channel, "60100000001"))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert "uq_customer_conversation_channel_id_customer_ref" in str(refused.value)


def test_the_same_number_on_two_channels_is_two_conversations(two_channels):
    url, tenant, channels = two_channels
    conn = raw(url)
    try:
        for channel in channels:
            insert(conn, TABLE, conversation_row(tenant, channel, "60100000001"))
    finally:
        conn.close()

    assert _select(url, f"SELECT channel_id, customer_ref FROM {TABLE} ORDER BY id") == [
        (channel, "60100000001") for channel in channels
    ]


def test_a_channel_with_a_conversation_cannot_be_deleted(two_channels):
    url, tenant, [channel, _] = two_channels
    conn = raw(url)
    try:
        insert(conn, TABLE, conversation_row(tenant, channel, "60100000001"))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute("DELETE FROM channel WHERE id = %s", (channel,))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    assert "fk_customer_conversation_channel_id" in str(refused.value)
    assert _select(url, "SELECT id FROM channel WHERE id = %s", (channel,)) == [(channel,)]


# --- the audit rows written after 0003 ------------------------------------------------


def test_rows_written_after_0003_are_filed_under_the_industry_demo_channel(mysql_url, monkeypatch, capsys):
    url = _at_0003(mysql_url, monkeypatch)
    demo, [channel] = _tenant_with_channels(url, DEMO_SLUG, "100000000000001", kind="demo")
    other, [other_channel] = _tenant_with_channels(url, "someone-else", "100000000000002")
    # A row the new container filed under another channel is left as it is.
    filed = "60100000009"
    conn = raw(url)
    try:
        insert(
            conn,
            "chat_messages",
            {"conversation_id": "00000000-0000-4000-8000-000000000009", "key_id": filed,
             "channel": "whatsapp", "bot_id": "retail", "role": "user", "content": "hi",
             "created_at": MOMENT, "tenant_id": other, "channel_id": other_channel, "customer_ref": filed},
        )
    finally:
        conn.close()
    _old_rows(url)
    before = {table: _old_columns(url, table) for table in AUDIT_TABLES}
    capsys.readouterr()

    migrate(monkeypatch, url, "demo", target=TARGET)

    for table in AUDIT_TABLES:
        assert _old_columns(url, table) == before[table], f"{table} changed"
        owners = _owners(url, table)
        assert owners, table
        for key_id, *owner in owners:
            if key_id == filed:
                assert owner == [other, other_channel, filed]
            else:
                assert owner == [demo, channel, key_id], table
    assert _printed(capsys) == []


def test_without_the_industry_demo_tenant_the_upgrade_still_succeeds(mysql_url, monkeypatch, capsys):
    url = _at_0003(mysql_url, monkeypatch)
    _tenant_with_channels(url, "someone-else", "100000000000002")
    _old_rows(url)
    before = {table: _old_columns(url, table) for table in AUDIT_TABLES}
    capsys.readouterr()

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert TABLE in _tables(url)
    assert _select(url, "SELECT version_num FROM alembic_version") == [(TARGET,)]
    for table in AUDIT_TABLES:
        assert _old_columns(url, table) == before[table], f"{table} changed"
        owners = _owners(url, table)
        assert owners and all(row == (row[0], None, None, row[0]) for row in owners), table
    [line] = _printed(capsys)
    assert "chat_messages 4" in line and "tool_calls 2" in line and "model_usage 2" in line
    assert not any(customer in line for customer in CUSTOMERS)


# --- failing part way -------------------------------------------------------------------


def test_run_again_after_the_table_was_built_it_ends_where_one_run_does(mysql_url, monkeypatch):
    url = mysql_url
    _demo_at_0003(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = (_structure(url, [*AUDIT_TABLES, TABLE]), _audit_rows(url))

    # Stopped after the table was built: no audit row filed, the version still 0003.
    _execute(
        url,
        *(f"UPDATE {table} SET tenant_id = NULL, channel_id = NULL, customer_ref = NULL" for table in AUDIT_TABLES),
        "UPDATE alembic_version SET version_num = '0003'",
    )
    assert TABLE in _tables(url)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert (_structure(url, [*AUDIT_TABLES, TABLE]), _audit_rows(url)) == expected
    assert _select(url, "SELECT version_num FROM alembic_version") == [(TARGET,)]


def test_a_failed_step_says_which_and_quotes_no_customer(mysql_url, monkeypatch):
    url = mysql_url
    _demo_at_0003(url, monkeypatch)
    # A unique index the customer's two messages collide on once filled in:
    # MySQL's own message quotes the duplicate value, the customer's number.
    _execute(url, "ALTER TABLE chat_messages ADD UNIQUE INDEX uq_example (customer_ref)")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "ConversationMigrationError"
    message = str(error)
    assert "fill chat_messages.customer_ref" in message
    assert "IntegrityError" in message and "1062" in message
    assert not any(customer in message for customer in CUSTOMERS)
    assert not any(customer in repr(error.args) for customer in CUSTOMERS)
    # Raised `from None`: the driver's words are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__


# --- downgrading ------------------------------------------------------------------------


def test_down_and_up_again_leaves_the_table_empty_and_the_audit_rows_as_they_were(mysql_url, monkeypatch):
    url = mysql_url
    demo, channel = _demo_at_0003(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    filed = _audit_rows(url)
    conn = raw(url)
    try:
        insert(conn, TABLE, conversation_row(demo, channel, "60100000001"))
    finally:
        conn.close()

    migrate(monkeypatch, url, "demo", action="downgrade", target="0003")

    assert TABLE not in _tables(url)
    assert _audit_rows(url) == filed

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _select(url, f"SELECT * FROM {TABLE}") == []
    assert _audit_rows(url) == filed
