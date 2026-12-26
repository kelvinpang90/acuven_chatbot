"""Migration 0014 against a real MySQL: `crm_inbox` taken out of the handovers.

Each test builds a database at 0013 and upgrades to 0014 by name rather than to
head, so a later migration does not change what is checked here. Checked
against DESIGN_CRM_LINK.md section 5's last row and section 15, rules 21 and
22: the two CHECKs take `phone_app` and `workbench` only, a row still holding
`crm_inbox` makes the upgrade refuse, and downgrading puts the value back. That
the models name the same handovers is checked here, as autogenerate compares no
CHECK.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import re

import pymysql
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy.models import HANDOVERS
from tests.test_assignment_columns_migration import _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_last_customer_message_migration import (
    ER_NO_SUCH_TABLE,
    _column_names,
    _constraints,
    _with_an_assigned_conversation,
)
from tests.test_migrations import (
    BACKEND,
    VERSION_TABLE,
    _snapshot,
    channel_row,
    empty,
    insert,
    migrate,
    raw,
    tenant_row,
)

TARGET = "0014"
PREVIOUS = "0013"
ER_CHECK_CONSTRAINT_VIOLATED = 3819

TENANT = "tenant"
CHANNEL = "channel"
TENANT_CHECK = "ck_tenant_default_handover"
CHANNEL_CHECK = "ck_channel_handover"
CRM_INBOX = "crm_inbox"
OLD_HANDOVERS = "'phone_app', 'crm_inbox', 'workbench'"
# Where the channel table is put while a run is made to fail.
ASIDE = "channel_aside"

CLOSED_SLUG = "shut-down"
PHONE_PNID = "100000000000002"
DISABLED_PNID = "100000000000003"


def _at_0013(url, monkeypatch) -> str:
    """A database at 0013 with a row in the earlier tables, and channels of every handover, one disabled.

    The earlier helpers' tenant and channel follow the default, the workbench;
    a closed tenant hands over to the phone app, and has a disabled channel of
    the workbench's and an active one of the phone app's.
    """
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    _with_an_assigned_conversation(url)
    [(app,)] = _select(url, "SELECT MIN(id) FROM meta_app")
    conn = raw(url)
    try:
        closed = insert(conn, TENANT, tenant_row(CLOSED_SLUG, status="closed", default_handover="phone_app"))
        insert(conn, CHANNEL, channel_row(closed, app, PHONE_PNID, waba_id="2000000002", handover="phone_app"))
        insert(
            conn,
            CHANNEL,
            channel_row(closed, app, DISABLED_PNID, waba_id="2000000003", handover="workbench", status="disabled"),
        )
    finally:
        conn.close()
    return url


def _ids(url) -> dict[str, int]:
    """The open tenant and its channel, the closed tenant and its two channels, by their ids."""
    [(tenant,)] = _select(url, f"SELECT id FROM {TENANT} WHERE slug <> %s", (CLOSED_SLUG,))
    [(closed,)] = _select(url, f"SELECT id FROM {TENANT} WHERE slug = %s", (CLOSED_SLUG,))
    [(channel,)] = _select(url, f"SELECT id FROM {CHANNEL} WHERE tenant_id = %s", (tenant,))
    [(phone,)] = _select(url, f"SELECT id FROM {CHANNEL} WHERE phone_number_id = %s", (PHONE_PNID,))
    [(disabled,)] = _select(url, f"SELECT id FROM {CHANNEL} WHERE phone_number_id = %s", (DISABLED_PNID,))
    return {"tenant": tenant, "closed": closed, "channel": channel, "phone": phone, "disabled": disabled}


def _clause(url, check: str) -> str:
    [(clause,)] = _select(
        url,
        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS"
        " WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = %s",
        (check,),
    )
    return clause


def _taken(clause: str) -> tuple[str, ...]:
    # MySQL 8 keeps the quotes backslash-escaped, e.g. _utf8mb4\'phone_app\'.
    return tuple(re.findall(r"'([a-z_]+)'", clause.replace("\\'", "'")))


def _refused(url, table: str, values: dict) -> tuple[int, str]:
    conn = raw(url)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, table, values)
    finally:
        conn.close()
    return refused.value.args[0], str(refused.value)


def _add(url, table: str, values: dict) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0013(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0013():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
def test_the_two_checks_take_the_phone_app_and_the_workbench_alone(before, monkeypatch):
    assert _taken(_clause(before, TENANT_CHECK)) == _taken(_clause(before, CHANNEL_CHECK)) == (
        "phone_app", CRM_INBOX, "workbench"
    )

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _taken(_clause(before, TENANT_CHECK)) == _taken(_clause(before, CHANNEL_CHECK)) == (
        "phone_app", "workbench"
    )
    assert _version(before) == [(TARGET,)]


@pytest.mark.integration
def test_crm_inbox_goes_in_no_more_and_a_channel_may_still_follow_its_tenant(migrated):
    ids = _ids(migrated)
    [(app,)] = _select(migrated, "SELECT MIN(id) FROM meta_app")

    code, words = _refused(migrated, TENANT, tenant_row("inbox", default_handover=CRM_INBOX))
    assert code == ER_CHECK_CONSTRAINT_VIOLATED and TENANT_CHECK in words
    code, words = _refused(
        migrated, CHANNEL, channel_row(ids["tenant"], app, "100000000000009", waba_id="2000000009", handover=CRM_INBOX)
    )
    assert code == ER_CHECK_CONSTRAINT_VIOLATED and CHANNEL_CHECK in words
    with pytest.raises(pymysql.err.MySQLError) as refused:
        _execute(migrated, f"UPDATE {CHANNEL} SET handover = '{CRM_INBOX}' WHERE id = {ids['phone']}")
    assert refused.value.args[0] == ER_CHECK_CONSTRAINT_VIOLATED

    for n, handover in enumerate((*HANDOVERS, None)):
        _add(migrated, CHANNEL, channel_row(ids["tenant"], app, f"10000000000001{n}", handover=handover))
    for handover in HANDOVERS:
        _add(migrated, TENANT, tenant_row(f"t-{handover.replace('_', '-')}", default_handover=handover))


@pytest.mark.integration
def test_every_other_table_column_index_and_row_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    shape = {
        table: (_column_names(before, table), _indexes(before, table), _constraints(before, table))
        for table in (TENANT, CHANNEL)
    }

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot)
    others = set(snapshot) - {TENANT, CHANNEL, VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    for table, check in ((TENANT, TENANT_CHECK), (CHANNEL, CHANNEL_CHECK)):
        assert after[table][1] == snapshot[table][1] and after[table][1], table
        assert (_column_names(before, table), _indexes(before, table), _constraints(before, table)) == shape[table]
        # The CHECK and nothing else of the table changed.
        old, new = snapshot[table][0].splitlines(), after[table][0].splitlines()
        assert len(old) == len(new)
        changed = [line for was, line in zip(old, new) if was != line]
        assert len(changed) == 1 and check in changed[0] and CRM_INBOX not in changed[0], table


@pytest.mark.integration
def test_the_models_name_the_handovers_the_tables_take(migrated):
    assert HANDOVERS == ("phone_app", "workbench")
    assert _taken(_clause(migrated, TENANT_CHECK)) == HANDOVERS
    assert _taken(_clause(migrated, CHANNEL_CHECK)) == HANDOVERS


# --- refused while crm_inbox is there ----------------------------------------------------------------


# Which rows hold crm_inbox: tenants by their default, channels by their own handover.
HOLDERS = {
    "an open tenant's default": (("tenant",), ()),
    "a closed tenant's default": (("closed",), ()),
    "an active channel's own": ((), ("phone",)),
    "a disabled channel's own": ((), ("disabled",)),
    "all four": (("tenant", "closed"), ("phone", "disabled")),
}


@pytest.mark.integration
@pytest.mark.parametrize("holders", HOLDERS.values(), ids=HOLDERS.keys())
def test_upgrading_is_refused_while_a_row_holds_crm_inbox_and_carries_on_once_it_is_changed(
    before, monkeypatch, holders
):
    tenants, channels = holders
    ids = _ids(before)
    for name in tenants:
        _execute(before, f"UPDATE {TENANT} SET default_handover = '{CRM_INBOX}' WHERE id = {ids[name]}")
    for name in channels:
        _execute(before, f"UPDATE {CHANNEL} SET handover = '{CRM_INBOX}' WHERE id = {ids[name]}")
    snapshot = _snapshot(before)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, before, "demo", target=TARGET)

    error = refused.value
    assert type(error).__name__ == "HandoverMigrationRefused"
    assert error.__cause__ is None
    assert _snapshot(before) == snapshot
    assert _version(before) == [(PREVIOUS,)]
    words = str(error)
    assert words.startswith("migration 0014 will not upgrade, and changed nothing: crm_inbox is still")
    if tenants:
        assert f"tenant id(s) {', '.join(str(ids[name]) for name in tenants)}" in words
    if channels:
        [(of,)] = _select(before, f"SELECT DISTINCT tenant_id FROM {CHANNEL} WHERE id = {ids[channels[0]]}")
        assert f"channel id(s) {', '.join(f'{ids[name]} (tenant id {of})' for name in channels)}" in words
    for command in ("tenant list", "tenant show", "tenant set-default-handover", "channel set-handover"):
        assert command in words
    # The deployment log is public: no slug, name, number or phone_number_id.
    private = _select(before, f"SELECT slug, name FROM {TENANT}") + _select(
        before, f"SELECT phone_number_id, waba_id, display_number FROM {CHANNEL}"
    )
    for value in {value for row in private for value in row}:
        assert value not in words, value

    for name in tenants:
        _execute(before, f"UPDATE {TENANT} SET default_handover = 'workbench' WHERE id = {ids[name]}")
    for name in channels:
        _execute(before, f"UPDATE {CHANNEL} SET handover = 'phone_app' WHERE id = {ids[name]}")
    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _taken(_clause(before, TENANT_CHECK)) == _taken(_clause(before, CHANNEL_CHECK)) == HANDOVERS


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("done", ["the tenant's alone", "both"])
def test_run_again_part_way_it_ends_where_one_run_does(mysql_url, monkeypatch, done):
    url = _at_0013(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)
    _execute(url, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")
    if done == "the tenant's alone":
        _execute(
            url,
            f"ALTER TABLE {CHANNEL} DROP CHECK {CHANNEL_CHECK},"
            f" ADD CONSTRAINT {CHANNEL_CHECK} CHECK (handover IN ({OLD_HANDOVERS}))",
        )
        assert CRM_INBOX in _clause(url, CHANNEL_CHECK) and CRM_INBOX not in _clause(url, TENANT_CHECK)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected
    assert _version(url) == [(TARGET,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(before, monkeypatch):
    # With the table elsewhere, looking for the value fails before anything is changed.
    _execute(before, f"RENAME TABLE {CHANNEL} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, before, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "HandoverMigrationError"
    assert re.fullmatch(
        rf"migration 0014 failed at look for {CRM_INBOX}: \w+, MySQL error {ER_NO_SUCH_TABLE}", str(error)
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert _version(before) == [(PREVIOUS,)]

    _execute(before, f"RENAME TABLE {ASIDE} TO {CHANNEL}")
    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _taken(_clause(before, CHANNEL_CHECK)) == HANDOVERS


@pytest.mark.integration
def test_a_check_not_there_is_not_taken_for_one_replaced(mysql_url, monkeypatch):
    url = _at_0013(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)
    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)
    _execute(url, f"ALTER TABLE {CHANNEL} DROP CHECK {CHANNEL_CHECK}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "HandoverMigrationError"
    assert str(error) == f"migration 0014 failed at take {CRM_INBOX} out of {CHANNEL_CHECK}: CheckNotFound, MySQL error None"
    assert error.__cause__ is None and error.__suppress_context__
    assert _version(url) == [(PREVIOUS,)]
    # The step before it was done, and stays done.
    assert _taken(_clause(url, TENANT_CHECK)) == HANDOVERS

    _execute(url, f"ALTER TABLE {CHANNEL} ADD CONSTRAINT {CHANNEL_CHECK} CHECK (handover IN ({OLD_HANDOVERS}))")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- downgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
def test_downgrading_puts_both_checks_back_and_upgrading_again_takes_them_out(before, monkeypatch):
    at_0013 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0014 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0013

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0014


@pytest.mark.integration
def test_downgraded_crm_inbox_goes_in_again(migrated, monkeypatch):
    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    _add(migrated, TENANT, tenant_row("inbox", default_handover=CRM_INBOX))
    assert _version(migrated) == [(PREVIOUS,)]


@pytest.mark.integration
def test_a_downgrade_run_again_part_way_ends_where_one_run_does(before, monkeypatch):
    at_0013 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    # The channel's CHECK, the first downgrading changes, already put back.
    _execute(
        before,
        f"ALTER TABLE {CHANNEL} DROP CHECK {CHANNEL_CHECK},"
        f" ADD CONSTRAINT {CHANNEL_CHECK} CHECK (handover IN ({OLD_HANDOVERS}))",
    )

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0013
