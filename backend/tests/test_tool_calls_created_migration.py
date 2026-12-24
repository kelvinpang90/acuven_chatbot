"""Migration 0011 against a real MySQL: the tool calls by the moment they were made.

Each test builds a database at 0010 and upgrades to 0011 by name rather than to
head, so a later migration does not change what is checked here. The index is
read from information_schema against DESIGN_RETENTION.md section 4.1: on
`tool_calls`, `created_at` alone, not unique, named as `chat_messages`' is.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import json
import re

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.test_assignment_columns_migration import _columns, _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_last_customer_message_migration import _constraints, _with_an_assigned_conversation
from tests.test_migrations import (
    BACKEND,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    empty,
    insert,
    migrate,
    raw,
)

TARGET = "0011"
PREVIOUS = "0010"
ER_NO_SUCH_TABLE = 1146

TOOL_CALLS = "tool_calls"
INDEX = "idx_created"
# Not unique, and on this one column.
NEW_INDEX = (False, ["created_at"])
# Left as they were.
OTHERS = ("chat_messages", "model_usage")
# Where the table is put while a run is made to fail.
ASIDE = "tool_calls_aside"
CUSTOMER = "60100000001"
# A day after MOMENT: what the cleanup compares with.
DUE = "2026-12-07 00:00:00.000"


def _at_0010(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _with_audit_rows(url) -> None:
    """A row in every earlier table, and two messages, two tool calls and a model call of one customer."""
    _with_an_assigned_conversation(url)
    [(tenant, channel)] = _select(url, "SELECT DISTINCT tenant_id, channel_id FROM customer_conversation")
    head = {
        "conversation_id": "00000000-0000-4000-8000-000000000001",
        "key_id": f"whatsapp:{CUSTOMER}",
        "tenant_id": tenant,
        "channel_id": channel,
        "customer_ref": CUSTOMER,
    }
    conn = raw(url)
    try:
        message = insert(
            conn,
            "chat_messages",
            {**head, "channel": "whatsapp", "bot_id": "retail", "role": "user",
             "content": "Ada stok?", "source": "text", "created_at": MOMENT},
        )
        insert(
            conn,
            "chat_messages",
            {**head, "channel": "whatsapp", "bot_id": "retail", "role": "assistant",
             "content": "Ada, 12 unit.", "source": "text", "created_at": DUE},
        )
        for n, moment in enumerate((MOMENT, DUE), start=1):
            insert(
                conn,
                TOOL_CALLS,
                {**head, "message_id": message, "tool": "erp.stock", "tool_use_id": f"toolu_0{n}",
                 "input": json.dumps({"sku": "EB-01"}), "output": "12 in stock", "duration_ms": 42,
                 "status": "ok", "created_at": moment},
            )
        insert(
            conn,
            "model_usage",
            {**head, "message_id": message, "bot_id": "retail", "model": "claude-sonnet-5-5",
             "input_tokens": 1200, "output_tokens": 80, "cache_write_tokens": 0,
             "cache_read_tokens": 900, "cost_myr": 0.012345, "created_at": MOMENT},
        )
    finally:
        conn.close()


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


# --- the index ------------------------------------------------------------------------------


def test_the_migration_follows_0010():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.integration
def test_the_new_index_and_no_other_change_to_the_table(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    indexes, columns, constraints = _indexes(url, TOOL_CALLS), _columns(url, TOOL_CALLS), _constraints(url, TOOL_CALLS)
    assert INDEX not in indexes

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _indexes(url, TOOL_CALLS) == {**indexes, INDEX: NEW_INDEX}
    assert _columns(url, TOOL_CALLS) == columns
    # The foreign keys among them.
    assert _constraints(url, TOOL_CALLS) == constraints


@pytest.mark.integration
def test_chat_messages_and_model_usage_are_left_as_they_were(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    before = _structure(url, OTHERS)
    # The index of the same name was there already.
    assert _indexes(url, "chat_messages")[INDEX] == NEW_INDEX

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _structure(url, OTHERS) == before
    assert INDEX not in _indexes(url, "model_usage")


@pytest.mark.integration
def test_the_cleanup_can_find_the_tool_calls_past_their_time_by_it(migrated):
    _with_audit_rows(migrated)

    plan =_select(migrated, f"EXPLAIN SELECT id FROM {TOOL_CALLS} WHERE created_at < '{DUE}' ORDER BY created_at, id")

    [possible_keys] = [row[5] for row in plan]
    assert INDEX in possible_keys.split(",")


@pytest.mark.integration
def test_a_tool_call_written_as_before_the_migration_is_kept_as_written(migrated):
    columns = ("conversation_id", "key_id", "tool", "tool_use_id", "status", "created_at")
    row = ("00000000-0000-4000-8000-000000000002", f"whatsapp:{CUSTOMER}", "erp.stock", "toolu_09", "ok", MOMENT)
    conn = raw(migrated)
    try:
        insert(conn, TOOL_CALLS, dict(zip(columns, row)))
    finally:
        conn.close()

    [(conversation, key, tool, tool_use_id, status, created_at)] = _select(
        migrated, f"SELECT {', '.join(columns)} FROM {TOOL_CALLS}"
    )
    assert (conversation, key, tool, tool_use_id, status) == row[:5]
    assert created_at.isoformat(sep=" ", timespec="milliseconds") == MOMENT


# --- the rows from before 0011 --------------------------------------------------------------


@pytest.mark.integration
def test_every_row_is_left_as_it_was(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    _with_audit_rows(url)
    before = _snapshot(url)
    unchanged = set(before) - {TOOL_CALLS, VERSION_TABLE}
    # The earlier tables' helper wrote tool calls of its own; these two are this test's.
    assert _select(url, f"SELECT COUNT(*) FROM {TOOL_CALLS} WHERE key_id = 'whatsapp:{CUSTOMER}'") == [(2,)]
    assert len(before[TOOL_CALLS][1]) >= 2

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before)
    assert {table: after[table] for table in unchanged} == {table: before[table] for table in unchanged}
    assert after[TOOL_CALLS][1] == before[TOOL_CALLS][1]
    assert after[VERSION_TABLE][1] == [(TARGET,)]


# --- downgrading -------------------------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_and_downgrading_leave_every_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    _with_audit_rows(url)
    before = _snapshot(url)

    migrate(monkeypatch, url, "demo", target=TARGET)
    assert _version(url) == [(TARGET,)]
    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


@pytest.mark.integration
def test_upgrading_again_after_downgrading_ends_where_one_upgrade_does(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    _with_audit_rows(url)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)

    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- running again, and failing part way ------------------------------------------------------------


@pytest.mark.integration
def test_run_again_with_the_index_there_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated)
    # Stopped after adding the index, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
def test_downgrading_again_with_the_index_gone_changes_nothing(migrated, monkeypatch):
    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)
    expected = _structure(migrated)
    # Stopped after dropping the index, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert _structure(migrated) == expected
    assert _version(migrated) == [(PREVIOUS,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    url = _at_0010(mysql_url, monkeypatch)
    # With the table elsewhere, adding the index fails.
    _execute(url, f"RENAME TABLE {TOOL_CALLS} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "ToolCallsCreatedMigrationError"
    assert re.fullmatch(
        rf"migration 0011 failed at add index {TOOL_CALLS}\.{INDEX}: \w+, MySQL error {ER_NO_SUCH_TABLE}",
        str(error),
    ), str(error)
    # Raised `from None`: the driver's words, the table's name among them, are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__
    assert ASIDE not in str(error) and url not in str(error)
    assert _version(url) == [(PREVIOUS,)]
    assert INDEX not in _indexes(url, ASIDE)

    _execute(url, f"RENAME TABLE {ASIDE} TO {TOOL_CALLS}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _version(url) == [(TARGET,)]
    assert _indexes(url, TOOL_CALLS)[INDEX] == NEW_INDEX
