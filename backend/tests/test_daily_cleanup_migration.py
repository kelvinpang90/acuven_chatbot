"""Migration 0009 against a real MySQL: the day the daily cleanup last ran.

Each test builds a database at 0008 and upgrades to 0009 by name rather than to
head, so a later migration does not change what is checked here. The column is
read from information_schema against DESIGN_WORKBENCH.md section 7.3 and D-22:
DATE, empty, no default, no index. That the model says the same is
tests/test_tenancy_db.py's autogenerate comparison.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import re

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy import db
from tests.test_assignment_columns_migration import _columns, _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_last_customer_message_migration import (
    _column_names,
    _constraints,
    _with_an_assigned_conversation,
)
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

TARGET = "0009"
PREVIOUS = "0008"
ER_NO_SUCH_TABLE = 1146

INSTANCE = "chatbot_instance"
COLUMN = "daily_cleanup_on"
# Type, nullable, default, extra.
NEW_COLUMN = ["date", "YES", None, ""]
# Where the table is put while a run is made to fail.
ASIDE = "chatbot_instance_aside"
DAY = "2026-12-06"


def _at_0008(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


# --- the column ---------------------------------------------------------------------------


def test_the_migration_follows_0008():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.integration
def test_the_new_column_and_no_other_change_to_the_old_ones(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    before = _columns(url, INSTANCE)
    names = _column_names(url, INSTANCE)
    assert COLUMN not in before

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _columns(url, INSTANCE) == {**before, COLUMN: NEW_COLUMN}
    # After every column the table already had.
    assert _column_names(url, INSTANCE) == [*names, COLUMN]


@pytest.mark.integration
def test_the_indexes_and_constraints_are_left_as_they_were(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    indexes, constraints = _indexes(url, INSTANCE), _constraints(url, INSTANCE)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _indexes(url, INSTANCE) == indexes
    assert not any(COLUMN in columns for _, columns in indexes.values())
    assert _constraints(url, INSTANCE) == constraints


@pytest.mark.integration
def test_a_record_written_without_the_column_gets_no_day(migrated):
    conn = raw(migrated)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"DELETE FROM {INSTANCE}")
        # As migration 0002 writes it: the column not named.
        insert(conn, INSTANCE, {"singleton": 1, "env": "demo", "created_at": MOMENT})
    finally:
        conn.close()

    assert _select(migrated, f"SELECT {COLUMN} FROM {INSTANCE}") == [(None,)]


@pytest.mark.integration
def test_the_startup_check_reads_the_record_as_it_did(migrated):
    """The code from before this migration reads the table it adds to, unchanged."""
    assert db.check_database(migrated, "demo") == "demo"


# --- the row from before 0009 ---------------------------------------------------------------


@pytest.mark.integration
def test_the_record_already_there_keeps_every_column_and_gets_no_day(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    names = _column_names(url, INSTANCE)
    before = _select(url, f"SELECT * FROM {INSTANCE}")
    assert [row[:2] for row in before] == [(1, "demo")]

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _select(url, f"SELECT {', '.join(names)} FROM {INSTANCE}") == before
    # Not filled in: empty is a cleanup that has not run yet.
    assert _select(url, f"SELECT {COLUMN} FROM {INSTANCE}") == [(None,)]


@pytest.mark.integration
def test_every_other_table_and_row_is_left_as_it_was(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    _with_an_assigned_conversation(url)
    before = _snapshot(url)
    others = set(before) - {INSTANCE, VERSION_TABLE}

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before)
    assert {table: after[table] for table in others} == {table: before[table] for table in others}
    assert after[VERSION_TABLE][1] == [(TARGET,)]


# --- downgrading -------------------------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_and_downgrading_leave_every_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    _with_an_assigned_conversation(url)
    before = _snapshot(url)

    migrate(monkeypatch, url, "demo", target=TARGET)
    assert _version(url) == [(TARGET,)]
    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


@pytest.mark.integration
def test_downgrading_with_the_day_set_drops_only_the_column(migrated, monkeypatch):
    _execute(migrated, f"UPDATE {INSTANCE} SET {COLUMN} = '{DAY}'")
    names = [name for name in _column_names(migrated, INSTANCE) if name != COLUMN]
    rows = _select(migrated, f"SELECT {', '.join(names)} FROM {INSTANCE}")
    indexes, constraints = _indexes(migrated, INSTANCE), _constraints(migrated, INSTANCE)
    assert [row[:2] for row in rows] == [(1, "demo")]

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert _column_names(migrated, INSTANCE) == names
    # The row stays.
    assert _select(migrated, f"SELECT * FROM {INSTANCE}") == rows
    assert _indexes(migrated, INSTANCE) == indexes
    assert _constraints(migrated, INSTANCE) == constraints
    assert _version(migrated) == [(PREVIOUS,)]


# --- running again, and failing part way ------------------------------------------------------------


@pytest.mark.integration
def test_run_again_with_the_column_there_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated, [INSTANCE])
    # Stopped after adding the column, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated, [INSTANCE]) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
def test_downgrading_again_with_the_column_gone_changes_nothing(migrated, monkeypatch):
    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)
    expected = _structure(migrated, [INSTANCE])
    # Stopped after dropping the column, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert _structure(migrated, [INSTANCE]) == expected
    assert _version(migrated) == [(PREVIOUS,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    url = _at_0008(mysql_url, monkeypatch)
    # With the table elsewhere, adding the column fails. Without the table the
    # instance check reads the database as one from before 0002, and lets it by.
    _execute(url, f"RENAME TABLE {INSTANCE} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "DailyCleanupMigrationError"
    assert re.fullmatch(
        rf"migration 0009 failed at add column {INSTANCE}\.{COLUMN}: \w+, MySQL error {ER_NO_SUCH_TABLE}",
        str(error),
    ), str(error)
    # Raised `from None`: the driver's words, the table's name among them, are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__
    assert ASIDE not in str(error) and url not in str(error)
    assert _version(url) == [(PREVIOUS,)]
    assert COLUMN not in _columns(url, ASIDE)

    _execute(url, f"RENAME TABLE {ASIDE} TO {INSTANCE}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _version(url) == [(TARGET,)]
    assert _columns(url, INSTANCE)[COLUMN] == NEW_COLUMN
