"""Migration 0013 against a real MySQL: telling a colleague that a customer waits.

Each test builds a database at 0012 and upgrades to 0013 by name rather than to
head, so a later migration does not change what is checked here. Checked
against DESIGN_WAITING_NOTICE.md section 4: one empty column on the
conversation, and one more purpose a template may have, a reminder. That the
model has the column is tests/test_tenancy_db.py's autogenerate comparison; that
it has the purposes is checked here, as autogenerate compares no CHECK and no
generated column.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import re

import pymysql
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy.models import REMINDER_PURPOSES, TEMPLATE_PURPOSES
from tests.test_assignment_columns_migration import _columns, _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_last_customer_message_migration import (
    ASIDE,
    ER_NO_SUCH_TABLE,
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
    template_row,
)

TARGET = "0013"
PREVIOUS = "0012"
ER_DUP_ENTRY = 1062
ER_CHECK_CONSTRAINT_VIOLATED = 3819

CONVERSATION = "customer_conversation"
COLUMN = "person_noticed_at"
# Type, nullable, default, extra.
NEW_COLUMN = ["datetime(3)", "YES", None, ""]
TEMPLATE = "channel_template"
PURPOSE = "person_waiting"
OLD_PURPOSES = ("agent_reply", "queue_reminder", "timeout_reminder")


def _at_0012(url, monkeypatch) -> str:
    """A database at 0012 with a row in the earlier tables, and a template of each purpose, one disabled."""
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    _with_an_assigned_conversation(url)
    conn = raw(url)
    try:
        for purpose in OLD_PURPOSES:
            insert(conn, TEMPLATE, template_row(_channel(url), f"{purpose}_now", purpose))
        insert(conn, TEMPLATE, template_row(_channel(url), "queue_old", "queue_reminder", status="disabled"))
    finally:
        conn.close()
    return url


def _channel(url) -> int:
    return _select(url, "SELECT MIN(channel_id) FROM customer_conversation")[0][0]


def _add(url, name: str, purpose: str, **overrides) -> int:
    conn = raw(url)
    try:
        return insert(conn, TEMPLATE, template_row(_channel(url), name, purpose, **overrides))
    finally:
        conn.close()


def _refused(url, name: str, purpose: str) -> tuple[int, str]:
    with pytest.raises(pymysql.err.MySQLError) as refused:
        _add(url, name, purpose)
    return refused.value.args[0], str(refused.value)


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0012(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0012():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


# --- the conversation's column ---------------------------------------------------------------


@pytest.mark.integration
def test_the_new_column_is_last_empty_and_the_rest_as_it_was(before, monkeypatch):
    columns, names = _columns(before, CONVERSATION), _column_names(before, CONVERSATION)
    indexes, constraints = _indexes(before, CONVERSATION), _constraints(before, CONVERSATION)
    rows = _select(before, f"SELECT * FROM {CONVERSATION} ORDER BY id")
    assert rows and COLUMN not in columns

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _columns(before, CONVERSATION) == {**columns, COLUMN: NEW_COLUMN}
    assert _column_names(before, CONVERSATION) == [*names, COLUMN]
    assert _indexes(before, CONVERSATION) == indexes
    assert _constraints(before, CONVERSATION) == constraints
    # No one is told of a round from before: nothing is filled in.
    assert _select(before, f"SELECT * FROM {CONVERSATION} ORDER BY id") == [(*row, None) for row in rows]


# --- the template's purpose --------------------------------------------------------------------


@pytest.mark.integration
def test_the_purpose_goes_in_only_after_the_migration(before, monkeypatch):
    code, words = _refused(before, "waiting_one", PURPOSE)
    assert code == ER_CHECK_CONSTRAINT_VIOLATED and "ck_channel_template_purpose" in words

    migrate(monkeypatch, before, "demo", target=TARGET)
    added = _add(before, "waiting_one", PURPOSE)

    assert _select(before, f"SELECT active_reminder FROM {TEMPLATE} WHERE id = {added}") == [(PURPOSE,)]
    code, _ = _refused(before, "another", "marketing")
    assert code == ER_CHECK_CONSTRAINT_VIOLATED


@pytest.mark.integration
@pytest.mark.parametrize("purpose", ["queue_reminder", "timeout_reminder", PURPOSE])
def test_a_channel_has_one_active_template_of_each_reminder(migrated, purpose):
    if purpose == PURPOSE:
        _add(migrated, "waiting_one", PURPOSE)

    code, words = _refused(migrated, "a_second", purpose)

    assert code == ER_DUP_ENTRY
    assert "uq_channel_template_channel_id_active_reminder" in words
    _add(migrated, "a_disabled_one", purpose, status="disabled")


@pytest.mark.integration
def test_the_templates_already_there_and_every_other_table_are_as_they_were(before, monkeypatch):
    snapshot = _snapshot(before)
    columns, indexes = _column_names(before, TEMPLATE), _indexes(before, TEMPLATE)
    constraints = _constraints(before, TEMPLATE)

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot)
    others = set(snapshot) - {CONVERSATION, TEMPLATE, VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    assert after[TEMPLATE][1] == snapshot[TEMPLATE][1] and len(after[TEMPLATE][1]) == 4
    assert _column_names(before, TEMPLATE) == columns
    assert _indexes(before, TEMPLATE) == indexes
    assert _constraints(before, TEMPLATE) == constraints
    # Those two and nothing else of the table changed.
    old, new = snapshot[TEMPLATE][0].splitlines(), after[TEMPLATE][0].splitlines()
    assert len(old) == len(new)
    changed = [line for was, line in zip(old, new) if was != line]
    assert len(changed) == 2 and all(PURPOSE in line for line in changed)


@pytest.mark.integration
def test_the_models_name_the_purposes_the_table_takes(migrated):
    [(check,)] = _select(
        migrated,
        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS"
        " WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'ck_channel_template_purpose'",
    )
    [(generated,)] = _select(
        migrated,
        "SELECT GENERATION_EXPRESSION FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()"
        f" AND TABLE_NAME = '{TEMPLATE}' AND COLUMN_NAME = 'active_reminder'",
    )
    named = re.compile(r"[a-z]+_[a-z]+")

    assert set(named.findall(check)) == set(TEMPLATE_PURPOSES)
    assert set(named.findall(generated)) == set(REMINDER_PURPOSES)


# --- downgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_and_downgrading_leave_every_table_and_row_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    _execute(before, f"UPDATE {CONVERSATION} SET {COLUMN} = '{MOMENT}'")
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == snapshot


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_downgrading_is_refused_while_a_template_has_the_purpose(migrated, monkeypatch, status):
    _add(migrated, "waiting_one", PURPOSE, status=status)
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    assert type(refused.value).__name__ == "PersonWaitingDowngradeRefused"
    assert "1 person_waiting template(s)" in str(refused.value)
    assert _snapshot(migrated) == snapshot


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("done", ["the column alone", "both"])
def test_run_again_part_way_it_ends_where_one_run_does(mysql_url, monkeypatch, done):
    url = _at_0012(mysql_url, monkeypatch)
    if done == "both":
        migrate(monkeypatch, url, "demo", target=TARGET)
        expected = _structure(url)
        _execute(url, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")
    else:
        migrate(monkeypatch, url, "demo", target=TARGET)
        expected = _structure(url)
        migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)
        _execute(url, f"ALTER TABLE {CONVERSATION} ADD COLUMN {COLUMN} DATETIME(3) NULL")

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _structure(url) == expected
    assert _version(url) == [(TARGET,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(before, monkeypatch):
    # With the table elsewhere, changing it fails; the column before it stays.
    _execute(before, f"RENAME TABLE {TEMPLATE} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, before, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "PersonWaitingMigrationError"
    assert re.fullmatch(
        rf"migration 0013 failed at take {PURPOSE} in {TEMPLATE}: \w+, MySQL error {ER_NO_SUCH_TABLE}", str(error)
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert _version(before) == [(PREVIOUS,)]

    _execute(before, f"RENAME TABLE {ASIDE} TO {TEMPLATE}")
    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _columns(before, CONVERSATION)[COLUMN] == NEW_COLUMN
    _add(before, "waiting_one", PURPOSE)
