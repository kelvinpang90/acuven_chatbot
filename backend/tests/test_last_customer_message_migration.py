"""Migration 0008 against a real MySQL: the moment the customer last wrote.

Each test builds a database at 0007 and upgrades to 0008 by name rather than to
head, so a later migration does not change what is checked here. The column is
read from information_schema against DESIGN_WORKBENCH.md section 5.8 and D-30:
DATETIME(3), empty, no default, no index. That the model says the same is
tests/test_tenancy_db.py's autogenerate comparison.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import re

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.test_assignment_columns_migration import (
    HUMAN,
    _columns,
    _version,
    _with_conversations_in_every_state,
)
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_migrations import (
    BACKEND,
    LATER,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    channel_row,
    conversation_row,
    empty,
    group_row,
    insert,
    meta_app_row,
    migrate,
    raw,
    tenant_row,
)

TARGET = "0008"
PREVIOUS = "0007"
ER_NO_SUCH_TABLE = 1146

CONVERSATION = "customer_conversation"
COLUMN = "last_customer_message_at"
# Type, nullable, default, extra.
NEW_COLUMN = ["datetime(3)", "YES", None, ""]
# Where the table is put while a run is made to fail.
ASIDE = "customer_conversation_aside"


def _at_0007(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _constraints(url, table: str) -> set[tuple[str, str]]:
    """Every constraint of the table, by name and kind: primary, unique, foreign key and CHECK."""
    return set(
        _select(
            url,
            "SELECT CONSTRAINT_NAME, CONSTRAINT_TYPE FROM information_schema.TABLE_CONSTRAINTS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
            (table,),
        )
    )


def _column_names(url, table: str) -> list[str]:
    return [
        row[0]
        for row in _select(
            url,
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION",
            (table,),
        )
    ]


def _with_an_assigned_conversation(url) -> None:
    """A database at 0007 with a row in every earlier table, and conversations in every state, one assigned."""
    _with_conversations_in_every_state(url)
    [(tenant, channel)] = _select(url, f"SELECT DISTINCT tenant_id, channel_id FROM {CONVERSATION}")
    [(account,)] = _select(url, "SELECT id FROM workbench_account")
    conn = raw(url)
    try:
        group = insert(conn, "agent_group", group_row(tenant))
        insert(
            conn,
            CONVERSATION,
            conversation_row(tenant, channel, "60100000004", **HUMAN, round_origin="staff", group_id=group,
                             assignee_id=account, assigned_at=MOMENT, reply_due_at=LATER, last_agent_id=account,
                             round_no=2, last_message_at=MOMENT),
        )
    finally:
        conn.close()


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


# --- the column ---------------------------------------------------------------------------


def test_the_migration_follows_0007():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.integration
def test_the_new_column_and_no_other_change_to_the_old_ones(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    before = _columns(url, CONVERSATION)
    names = _column_names(url, CONVERSATION)
    assert COLUMN not in before

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _columns(url, CONVERSATION) == {**before, COLUMN: NEW_COLUMN}
    # After every column the table already had.
    assert _column_names(url, CONVERSATION) == [*names, COLUMN]


@pytest.mark.integration
def test_the_indexes_and_constraints_are_left_as_they_were(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    indexes, constraints = _indexes(url, CONVERSATION), _constraints(url, CONVERSATION)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _indexes(url, CONVERSATION) == indexes
    assert not any(COLUMN in columns for _, columns in indexes.values())
    assert _constraints(url, CONVERSATION) == constraints


@pytest.mark.integration
def test_a_new_conversation_gets_no_moment(migrated):
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        channel = insert(conn, "channel", channel_row(tenant, app, "111"))
        # As the code from before this migration writes it: the column not named.
        insert(conn, CONVERSATION, conversation_row(tenant, channel))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT {COLUMN} FROM {CONVERSATION}") == [(None,)]


# --- the rows from before 0008 ---------------------------------------------------------------


@pytest.mark.integration
def test_the_conversations_already_there_keep_every_column_and_get_no_moment(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    _with_an_assigned_conversation(url)
    names = _column_names(url, CONVERSATION)
    before = _select(url, f"SELECT * FROM {CONVERSATION} ORDER BY id")
    assert {row[names.index("state")] for row in before} == {"ai", "requested", "human"}
    assert any(row[names.index("assignee_id")] is not None for row in before)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _select(url, f"SELECT {', '.join(names)} FROM {CONVERSATION} ORDER BY id") == before
    # Not filled in: empty reads as the window closed (section 5.8).
    assert _select(url, f"SELECT {COLUMN} FROM {CONVERSATION} ORDER BY id") == [(None,)] * len(before)


@pytest.mark.integration
def test_every_other_table_and_row_is_left_as_it_was(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    _with_an_assigned_conversation(url)
    before = _snapshot(url)
    others = set(before) - {CONVERSATION, VERSION_TABLE}

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before)
    assert {table: after[table] for table in others} == {table: before[table] for table in others}
    assert after[VERSION_TABLE][1] == [(TARGET,)]


# --- downgrading -------------------------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_and_downgrading_leave_every_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    _with_an_assigned_conversation(url)
    before = _snapshot(url)

    migrate(monkeypatch, url, "demo", target=TARGET)
    assert _version(url) == [(TARGET,)]
    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


@pytest.mark.integration
def test_downgrading_with_the_moment_set_drops_only_the_column(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    _with_an_assigned_conversation(url)
    migrate(monkeypatch, url, "demo", target=TARGET)
    _execute(url, f"UPDATE {CONVERSATION} SET {COLUMN} = '{MOMENT}'")
    names = [name for name in _column_names(url, CONVERSATION) if name != COLUMN]
    rows = _select(url, f"SELECT {', '.join(names)} FROM {CONVERSATION} ORDER BY id")
    indexes, constraints = _indexes(url, CONVERSATION), _constraints(url, CONVERSATION)
    assert rows

    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _column_names(url, CONVERSATION) == names
    assert _select(url, f"SELECT * FROM {CONVERSATION} ORDER BY id") == rows
    assert _indexes(url, CONVERSATION) == indexes
    assert _constraints(url, CONVERSATION) == constraints
    assert _version(url) == [(PREVIOUS,)]


# --- running again, and failing part way ------------------------------------------------------------


@pytest.mark.integration
def test_run_again_with_the_column_there_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated, [CONVERSATION])
    # Stopped after adding the column, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated, [CONVERSATION]) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
def test_downgrading_again_with_the_column_gone_changes_nothing(migrated, monkeypatch):
    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)
    expected = _structure(migrated, [CONVERSATION])
    # Stopped after dropping the column, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert _structure(migrated, [CONVERSATION]) == expected
    assert _version(migrated) == [(PREVIOUS,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    url = _at_0007(mysql_url, monkeypatch)
    # With the table elsewhere, adding the column fails. The foreign keys go with it.
    _execute(url, f"RENAME TABLE {CONVERSATION} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "LastCustomerMessageMigrationError"
    assert re.fullmatch(
        rf"migration 0008 failed at add column {CONVERSATION}\.{COLUMN}: \w+, MySQL error {ER_NO_SUCH_TABLE}",
        str(error),
    ), str(error)
    # Raised `from None`: the driver's words, the table's name among them, are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__
    assert ASIDE not in str(error) and url not in str(error)
    assert _version(url) == [(PREVIOUS,)]
    assert COLUMN not in _columns(url, ASIDE)

    _execute(url, f"RENAME TABLE {ASIDE} TO {CONVERSATION}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _version(url) == [(TARGET,)]
    assert _columns(url, CONVERSATION)[COLUMN] == NEW_COLUMN
