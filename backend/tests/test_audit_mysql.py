"""The audit log against a real MySQL, not a stand-in.

test_audit.py covers the store's logic with a fake connection; what only a real
server can say is whether the three CREATE TABLE statements and the hand-written
INSERTs are valid MySQL, and whether what goes in comes back out -- utf8mb4
text, JSON input, DECIMAL cost. Runs in CI's integration job (see conftest's
`mysql_url`).

It also pins the state CHAT-006's baseline migration has to take over: a
database where the store has already created these tables at run time.
"""
import json
from datetime import datetime
from decimal import Decimal

import pytest

from app.services import audit
from app.services.audit import AuditStore, Turn
from app.services.mysql_url import connect, dsn

pytestmark = pytest.mark.integration

TABLES = ("chat_messages", "tool_calls", "model_usage")
# A moment with milliseconds in it, the part a plain DATETIME would drop.
AT = 1789000000.938


def _raw(url):
    return connect(dsn(url, feature="the integration tests"))


@pytest.fixture
def empty_database(mysql_url):
    """No audit tables, so the store has to create them itself."""
    conn = _raw(mysql_url)
    try:
        with conn.cursor() as cursor:
            for table in TABLES:
                cursor.execute(f"DROP TABLE IF EXISTS {table}")
    finally:
        conn.close()
    return mysql_url


def _turn(**overrides) -> Turn:
    values = {
        "conversation_id": audit.new_conversation_id(),
        "key_id": "whatsapp:60120000001",
        "channel": audit.WHATSAPP,
        "bot_id": "retail",
    }
    values.update(overrides)
    return Turn(**values)


def _tables(url) -> set[str]:
    conn = _raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            return {row[0] for row in cursor.fetchall()}
    finally:
        conn.close()


def test_the_first_write_creates_the_three_tables(empty_database):
    assert not _tables(empty_database) & set(TABLES)

    row_id = AuditStore(empty_database).record_message(
        turn=_turn(), role="user", content="ada stock?"
    )

    assert isinstance(row_id, int)
    assert set(TABLES) <= _tables(empty_database)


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


def test_tables_already_there_are_left_as_they_are(empty_database):
    """A restart runs the CREATE TABLE statements again over live tables."""
    first = _turn()
    AuditStore(empty_database).record_message(turn=first, role="user", content="before")

    # A fresh store has not checked the schema yet, as after a container restart.
    second = _turn()
    AuditStore(empty_database).record_message(turn=second, role="user", content="after")

    rows = AuditStore(empty_database).query(
        "SELECT conversation_id, content FROM chat_messages ORDER BY id"
    )
    assert [(r["conversation_id"], r["content"]) for r in rows] == [
        (first.conversation_id, "before"),
        (second.conversation_id, "after"),
    ]
