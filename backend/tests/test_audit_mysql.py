"""The audit log against a real MySQL, not a stand-in.

test_audit.py covers the store's logic with a fake connection; what only a real
server can say is whether the hand-written INSERTs are valid MySQL against the
tables the migrations build, and whether what goes in comes back out -- utf8mb4
text, JSON input, DECIMAL cost, the tenant and channel a row is filed under.
Runs in CI's integration job (see conftest's `mysql_url`).

The store creates no table (Q-15): a database the migrations have not run on
loses the row, the way any failed write does.
"""
import json
import logging
from datetime import datetime
from decimal import Decimal

import pytest

from app.services import audit
from app.services.audit import AuditStore, Turn
from tests.test_migrations import (
    AUDIT_TABLES,
    channel_row,
    empty,
    insert,
    meta_app_row,
    migrate,
    raw,
    tenant_row,
)

pytestmark = pytest.mark.integration

# A moment with milliseconds in it, the part a plain DATETIME would drop.
AT = 1789000000.938


@pytest.fixture
def empty_database(mysql_url, monkeypatch):
    """The audit tables as the migrations build them, with nothing in them.

    The whole database is emptied first: with alembic_version left behind, the
    migrations would take it for up to date and build nothing.
    """
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo", target="0003")
    return mysql_url


def _turn(**overrides) -> Turn:
    values = {
        "conversation_id": audit.new_conversation_id(),
        "key_id": "60100000001",
        "channel": audit.WHATSAPP,
        "bot_id": "retail",
    }
    values.update(overrides)
    return Turn(**values)


def _tables(url) -> set[str]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            return {row[0] for row in cursor.fetchall()}
    finally:
        conn.close()


def test_without_the_tables_a_row_is_dropped_and_none_is_created(mysql_url, caplog):
    empty(mysql_url)
    store = AuditStore(mysql_url)

    with caplog.at_level(logging.WARNING, logger="app.services.audit"):
        assert store.record_message(turn=_turn(), role="user", content="ada stock?") is None
        # The circuit is open: the next row is dropped without another try.
        assert store.record_message(turn=_turn(), role="user", content="again") is None

    assert not _tables(mysql_url) & set(AUDIT_TABLES)
    warnings = [r for r in caplog.records if r.name == "app.services.audit"]
    assert len(warnings) == 1
    assert "write failed" in warnings[0].getMessage()


def test_a_turn_reads_back_from_a_second_connection(empty_database):
    turn = _turn()
    writer = AuditStore(empty_database)
    content = "Ada stok? 有货吗 👍"
    turn.message_id = writer.record_message(
        turn=turn, role="user", content=content, source=audit.VOICE, at=AT
    )
    writer.record_tool_call(
        turn=turn,
        tool="erp.stock",
        tool_use_id="toolu_01",
        input={"sku": "EB-01", "说明": "耳机"},
        output="12 in stock",
        duration_ms=42,
        status="ok",
    )
    writer.record_usage(
        turn=turn,
        model="claude-sonnet-5-5",
        input_tokens=1200,
        output_tokens=80,
        cache_write_tokens=0,
        cache_read_tokens=900,
        cost_myr=0.012345,
    )

    # A store of its own, so the rows have to have been committed to be seen.
    reader = AuditStore(empty_database)
    params = (turn.conversation_id,)
    messages = reader.query(
        "SELECT * FROM chat_messages WHERE conversation_id = %s", params
    )
    calls = reader.query("SELECT * FROM tool_calls WHERE conversation_id = %s", params)
    usage = reader.query("SELECT * FROM model_usage WHERE conversation_id = %s", params)

    assert [(m["content"], m["source"], m["role"]) for m in messages] == [
        (content, audit.VOICE, "user")
    ]
    # DATETIME(3) keeps the milliseconds sql_timestamp writes.
    assert messages[0]["created_at"] == datetime.fromisoformat(audit._timestamp(AT))
    assert messages[0]["created_at"].microsecond == 938_000
    assert len(calls) == 1
    assert calls[0]["message_id"] == turn.message_id
    assert json.loads(calls[0]["input"]) == {"sku": "EB-01", "说明": "耳机"}
    assert calls[0]["status"] == "ok"
    assert len(usage) == 1
    assert usage[0]["message_id"] == turn.message_id
    assert usage[0]["cost_myr"] == Decimal("0.012345")
    assert usage[0]["cache_read_tokens"] == 900
    # A turn on no channel is written all the same, with only its customer.
    for row in (*messages, *calls, *usage):
        assert (row["tenant_id"], row["channel_id"], row["customer_ref"]) == (None, None, "60100000001")


def test_a_turn_on_a_channel_is_filed_under_it(empty_database):
    conn = raw(empty_database)
    try:
        tenant_id = insert(conn, "tenant", tenant_row("industry-demo", kind="demo"))
        app_id = insert(conn, "meta_app", meta_app_row())
        channel_id = insert(conn, "channel", channel_row(tenant_id, app_id, "100000000000001"))
    finally:
        conn.close()
    turn = _turn(tenant_id=tenant_id, channel_id=channel_id)
    store = AuditStore(empty_database)

    turn.message_id = store.record_message(turn=turn, role="user", content="ada stock?")
    store.record_tool_call(
        turn=turn, tool="t", tool_use_id="tu", input=None, output=None, duration_ms=None, status="ok"
    )
    store.record_usage(
        turn=turn,
        model="m",
        input_tokens=1,
        output_tokens=1,
        cache_write_tokens=0,
        cache_read_tokens=0,
        cost_myr=0.0,
    )

    for table in AUDIT_TABLES:
        rows = store.query(f"SELECT tenant_id, channel_id, customer_ref FROM {table}")
        assert rows == [
            {"tenant_id": tenant_id, "channel_id": channel_id, "customer_ref": "60100000001"}
        ], table


def test_a_channel_that_does_not_exist_is_refused_and_the_row_dropped(empty_database):
    """The foreign keys hold: a row cannot claim a channel the instance has not got."""
    store = AuditStore(empty_database)
    assert store.record_message(turn=_turn(channel_id=999), role="user", content="hi") is None
    assert AuditStore(empty_database).query("SELECT id FROM chat_messages") == []
