"""Migration 0003 against a real MySQL: whose tenant, channel and customer each audit row is.

Each test builds a database at 0002 -- the audit tables as 0001 made them, the
tenant tables beside them -- writes rows the way the code before 0003 did, and
upgrades to 0003 by name rather than to head, so a later migration does not
change what is checked here. Only 0003's own printed lines are looked at.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import json

import pytest

from app.services.audit import AuditStore, Turn
from tests.test_migrations import (
    AUDIT_TABLES,
    MOMENT,
    _structure,
    channel_row,
    empty,
    insert,
    meta_app_row,
    migrate,
    raw,
    tenant_row,
)

pytestmark = pytest.mark.integration

TARGET = "0003"
DEMO_SLUG = "industry-demo"
# Obviously example numbers: two customers of the industry demo.
CUSTOMERS = ("60100000001", "60100000002")
NEW_COLUMNS = ("tenant_id", "channel_id", "customer_ref")


def _at_0002(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target="0002")
    return url


def _execute(url, *statements) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            for statement in statements:
                cursor.execute(statement)
    finally:
        conn.close()


def _select(url, sql: str, params: tuple = ()) -> list[tuple]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _tenant_with_channels(url, slug: str, *phone_number_ids: str, **tenant) -> tuple[int, list[int]]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id FROM meta_app WHERE app_id = '1000000001'")
            found = cursor.fetchone()
        app_id = found[0] if found else insert(conn, "meta_app", meta_app_row())
        tenant_id = insert(conn, "tenant", tenant_row(slug, **tenant))
        channels = [
            insert(conn, "channel", channel_row(tenant_id, app_id, number, **({"status": "disabled"} if i else {})))
            for i, number in enumerate(phone_number_ids)
        ]
    finally:
        conn.close()
    return tenant_id, channels


def _old_rows(url) -> None:
    """Two customers' exchanges, written with the INSERTs from before 0003."""
    conn = raw(url)
    try:
        for n, customer in enumerate(CUSTOMERS):
            head = {"conversation_id": f"00000000-0000-4000-8000-00000000000{n}", "key_id": customer}
            message_id = None
            for role, content in (("user", "ada stok?"), ("assistant", "Ada, 12 unit.")):
                row_id = insert(
                    conn,
                    "chat_messages",
                    {**head, "channel": "whatsapp", "bot_id": "retail", "role": role,
                     "content": content, "created_at": MOMENT},
                )
                message_id = message_id or row_id
            insert(
                conn,
                "tool_calls",
                {**head, "message_id": message_id, "tool": "erp.stock", "tool_use_id": f"toolu_0{n}",
                 "input": json.dumps({"sku": "EB-01"}), "output": "12 in stock", "duration_ms": 42,
                 "status": "ok", "created_at": MOMENT},
            )
            insert(
                conn,
                "model_usage",
                {**head, "message_id": message_id, "bot_id": "retail", "model": "claude-sonnet-5-5",
                 "input_tokens": 1200, "output_tokens": 80, "cost_myr": 0.012345, "created_at": MOMENT},
            )
    finally:
        conn.close()


def _old_columns(url, table: str) -> list[tuple]:
    """Every row in the columns the table had before 0003."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT * FROM {table} ORDER BY id")
            names = [column[0] for column in cursor.description]
            kept = [i for i, name in enumerate(names) if name not in NEW_COLUMNS]
            return [tuple(row[i] for i in kept) for row in cursor.fetchall()]
    finally:
        conn.close()


def _owners(url, table: str) -> list[tuple]:
    return _select(url, f"SELECT key_id, tenant_id, channel_id, customer_ref FROM {table} ORDER BY id")


def _printed(capsys) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith("0003:")]


def _audit_state(url) -> dict:
    return {table: (_structure(url, [table])[table], _select(url, f"SELECT * FROM {table} ORDER BY id"))
            for table in AUDIT_TABLES}


# --- filling in the rows already there -----------------------------------------


def test_every_row_is_filed_under_the_industry_demo_channel(mysql_url, monkeypatch, capsys):
    url = _at_0002(mysql_url, monkeypatch)
    # Neither status is looked at: the rows were written while both were active.
    demo, [channel] = _tenant_with_channels(url, DEMO_SLUG, "100000000000001", kind="demo", status="suspended")
    _execute(url, f"UPDATE channel SET status = 'disabled' WHERE id = {channel}")
    _tenant_with_channels(url, "someone-else", "100000000000002")
    _old_rows(url)
    before = {table: _old_columns(url, table) for table in AUDIT_TABLES}
    capsys.readouterr()

    migrate(monkeypatch, url, "demo", target=TARGET)

    for table in AUDIT_TABLES:
        assert _old_columns(url, table) == before[table], f"{table} changed"
        owners = _owners(url, table)
        assert owners and all(row == (row[0], demo, channel, row[0]) for row in owners), table
    assert _printed(capsys) == []


@pytest.mark.parametrize(
    "channels",
    [None, (), ("100000000000001", "100000000000003")],
    ids=["no industry demo tenant", "a tenant with no channel", "two channels"],
)
def test_without_exactly_one_channel_the_rows_keep_only_their_customer(mysql_url, monkeypatch, capsys, channels):
    url = _at_0002(mysql_url, monkeypatch)
    if channels is not None:
        _tenant_with_channels(url, DEMO_SLUG, *channels, kind="demo")
    _tenant_with_channels(url, "someone-else", "100000000000002")
    _old_rows(url)
    before = {table: _old_columns(url, table) for table in AUDIT_TABLES}
    capsys.readouterr()

    migrate(monkeypatch, url, "demo", target=TARGET)

    for table in AUDIT_TABLES:
        assert _old_columns(url, table) == before[table], f"{table} changed"
        owners = _owners(url, table)
        assert owners and all(row == (row[0], None, None, row[0]) for row in owners), table
    [line] = _printed(capsys)
    assert "chat_messages 4" in line and "tool_calls 2" in line and "model_usage 2" in line
    assert not any(customer in line for customer in CUSTOMERS)


def test_the_columns_keys_and_index(mysql_url, monkeypatch):
    url = _at_0002(mysql_url, monkeypatch)

    migrate(monkeypatch, url, "demo", target=TARGET)

    columns = _select(
        url,
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND COLUMN_NAME IN ('tenant_id', 'channel_id', 'customer_ref')"
        " AND TABLE_NAME IN ('chat_messages', 'tool_calls', 'model_usage')",
    )
    assert set(columns) == {
        (table, column, kind, "YES")
        for table in AUDIT_TABLES
        for column, kind in (
            ("tenant_id", "bigint unsigned"),
            ("channel_id", "bigint unsigned"),
            ("customer_ref", "varchar(64)"),
        )
    }
    keys = _select(
        url,
        "SELECT k.TABLE_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, r.DELETE_RULE"
        " FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r"
        " ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME"
        " WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME IN ('chat_messages', 'tool_calls', 'model_usage')",
    )
    assert set(keys) == {
        (table, column, target, "id", "RESTRICT")
        for table in AUDIT_TABLES
        for column, target in (("tenant_id", "tenant"), ("channel_id", "channel"))
    }
    index = _select(
        url,
        "SELECT COLUMN_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE()"
        " AND TABLE_NAME = 'chat_messages' AND INDEX_NAME = 'idx_channel_customer' ORDER BY SEQ_IN_INDEX",
    )
    assert [row[0] for row in index] == ["channel_id", "customer_ref", "id"]


# --- the code before 0003 --------------------------------------------------------


def test_the_inserts_from_before_0003_still_write(mysql_url, monkeypatch):
    url = _at_0002(mysql_url, monkeypatch)
    _tenant_with_channels(url, DEMO_SLUG, "100000000000001", kind="demo")
    migrate(monkeypatch, url, "demo", target=TARGET)

    _old_rows(url)

    for table in AUDIT_TABLES:
        owners = _owners(url, table)
        assert owners and all(row[1:] == (None, None, None) for row in owners), table


# --- failing part way --------------------------------------------------------------


def _demo_at_0002(url, monkeypatch) -> str:
    """A database at 0002 with the industry demo channel and the old rows."""
    _at_0002(url, monkeypatch)
    _tenant_with_channels(url, DEMO_SLUG, "100000000000001", kind="demo")
    _old_rows(url)
    return url


def test_run_again_after_the_columns_were_added_it_ends_where_one_run_does(mysql_url, monkeypatch):
    url = _demo_at_0002(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _audit_state(url)

    url = _demo_at_0002(mysql_url, monkeypatch)
    # Stopped after model_usage.tenant_id: every column before it added, no row filled.
    added = [(table, column) for table in AUDIT_TABLES for column in NEW_COLUMNS]
    added = added[: added.index(("model_usage", "tenant_id")) + 1]
    types = {"tenant_id": "BIGINT UNSIGNED NULL", "channel_id": "BIGINT UNSIGNED NULL", "customer_ref": "VARCHAR(64) NULL"}
    _execute(url, *(f"ALTER TABLE {table} ADD COLUMN {column} {types[column]}" for table, column in added))

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _audit_state(url) == expected


def test_a_failed_step_says_which_and_quotes_no_customer(mysql_url, monkeypatch):
    url = _demo_at_0002(mysql_url, monkeypatch)
    # A unique index the customer's two messages collide on: MySQL's own
    # message quotes the duplicate value, which is the customer's number.
    _execute(
        url,
        "ALTER TABLE chat_messages ADD COLUMN customer_ref VARCHAR(64) NULL",
        "ALTER TABLE chat_messages ADD UNIQUE INDEX uq_example (customer_ref)",
    )

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "AuditTenantMigrationError"
    message = str(error)
    assert "fill chat_messages.customer_ref" in message
    assert "IntegrityError" in message and "1062" in message
    assert not any(customer in message for customer in CUSTOMERS)
    assert not any(customer in repr(error.args) for customer in CUSTOMERS)
    # Raised `from None`: the driver's words are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__


# --- reading by tenant -----------------------------------------------------------------


def test_each_tenant_reads_only_its_own_rows(mysql_url, monkeypatch):
    url = _at_0002(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    first, [first_channel] = _tenant_with_channels(url, "first-example", "100000000000001")
    second, [second_channel] = _tenant_with_channels(url, "second-example", "100000000000002")
    store = AuditStore(url)
    written = {first: [], second: []}
    for tenant, channel, customers in (
        (first, first_channel, ("60100000001", "60100000002")),
        (second, second_channel, ("60100000003",)),
    ):
        for customer in customers:
            turn = Turn(
                conversation_id=f"conversation-{customer}",
                key_id=customer,
                channel="whatsapp",
                bot_id="retail",
                tenant_id=tenant,
                channel_id=channel,
            )
            for content in ("hi", "ada stok?"):
                assert store.record_message(turn=turn, role="user", content=content) is not None
                written[tenant].append(customer)

    for tenant, customers in written.items():
        found = store.query("SELECT customer_ref FROM chat_messages WHERE tenant_id = %s ORDER BY id", (tenant,))
        assert [row["customer_ref"] for row in found] == customers
    one_customer = store.query(
        "SELECT content FROM chat_messages WHERE channel_id = %s AND customer_ref = %s ORDER BY id",
        (first_channel, "60100000002"),
    )
    assert [row["content"] for row in one_customer] == ["hi", "ada stok?"]


# --- downgrading ------------------------------------------------------------------------


def test_downgrading_takes_the_columns_and_keeps_every_row(mysql_url, monkeypatch):
    url = _demo_at_0002(mysql_url, monkeypatch)
    structure = _structure(url, AUDIT_TABLES)
    rows = {table: _select(url, f"SELECT * FROM {table} ORDER BY id") for table in AUDIT_TABLES}
    migrate(monkeypatch, url, "demo", target=TARGET)

    migrate(monkeypatch, url, "demo", action="downgrade", target="0002")

    assert _structure(url, AUDIT_TABLES) == structure
    assert {table: _select(url, f"SELECT * FROM {table} ORDER BY id") for table in AUDIT_TABLES} == rows
