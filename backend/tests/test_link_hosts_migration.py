"""Migration 0018 against a real MySQL: the ordering links' hosts, and every pack an acceptance result may be of.

The tests of the migration build a database at 0017 and upgrade to 0018 by
name rather than to head, so a later migration does not change what is checked
here. Checked against DESIGN_MORE_PACKS.md section 12.3: the integrations and
acceptance results already there keeping every value and the new column
empty, every other table as it was, a run again or after a failure ending where
one run does, and downgrading refused while a value 0017 has no place for, or
does not know, is there.

The 15 packs going in, a name beyond them refused by the CHECK, and the JSON
written through the model are tested here too, at head.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import json
import re

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy import db, models
from tests.test_assignment_columns_migration import _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_business_systems_migration import OTHER_PUBLIC_ID, _add, _refused, integration_row
from tests.test_capability_packs_migration import _at_0016, acceptance_row
from tests.test_last_customer_message_migration import _column_names, _constraints
from tests.test_migrations import (
    ACCEPTANCE_TABLE,
    BACKEND,
    BUSINESS_TABLES,
    VERSION_TABLE,
    _snapshot,
    _structure,
    _tables,
    at_head,
    migrate,
    tenant_row,
)
from tests.test_webchat_channel_migration import _columns, _foreign_keys

TARGET = "0018"
PREVIOUS = "0017"
ER_CHECK_CONSTRAINT_VIOLATED = 3819
ER_NO_SUCH_TABLE = 1146

TENANT = "tenant"
INTEGRATION = BUSINESS_TABLES[0]
ACCEPTANCE = ACCEPTANCE_TABLE
COLUMN = "link_hosts"
PACK_CHECK = "ck_integration_acceptance_pack"
CHANGED = (INTEGRATION, ACCEPTANCE)
ASIDE = "aside_for_the_test"

# The design's section 2, written out here rather than read from the models.
DESIGN_PACKS = (
    "catalog", "orders", "refunds", "delivery", "outlets", "ordering", "ordering_direct", "enquiry",
    "quotes", "service", "documents", "billing", "membership", "booking", "stay",
)
HOSTS = json.dumps(["shop.example.com"])


def _at_0017(url, monkeypatch) -> str:
    """0017's test database at 0017, with two results of the first three packs and packs expected."""
    _at_0016(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    shop, crm = (row for (row,) in _select(url, f"SELECT id FROM {INTEGRATION} ORDER BY id"))
    _add(url, ACCEPTANCE, acceptance_row(shop, "catalog"))
    _add(url, ACCEPTANCE, acceptance_row(shop, "orders", result="failed"))
    _execute(
        url,
        f"UPDATE {INTEGRATION} SET expected_packs = '{json.dumps(['catalog', 'orders', 'refunds'])}',"
        f" allowed_restricted = '[\"alcohol\"]' WHERE id = {shop}",
        # An empty list names no pack beyond the three.
        f"UPDATE {INTEGRATION} SET expected_packs = '[]' WHERE id = {crm}",
    )
    return url


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0017(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0017():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("table", CHANGED)
def test_every_integration_and_result_keeps_its_values_and_the_new_column_is_empty(before, monkeypatch, table):
    old_columns = _column_names(before, table)
    rows = _select(before, f"SELECT {', '.join(old_columns)} FROM {table} ORDER BY id")
    shape = _columns(before, table)
    assert len(rows) == 2

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _select(before, f"SELECT {', '.join(old_columns)} FROM {table} ORDER BY id") == rows
    after = _columns(before, table)
    new = [COLUMN] if table == INTEGRATION else []
    assert list(after) == [*old_columns, *new]
    for column in old_columns:
        assert after[column] == shape[column], column
    if new:
        assert _select(before, f"SELECT {COLUMN} FROM {table}") == [(None,)] * len(rows)
        # Empty JSON, the same as the manifest's column.
        assert after[COLUMN] == after["manifest"]


@pytest.mark.integration
def test_every_other_table_column_index_and_row_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    kept = {table: (_indexes(before, table), _constraints(before, table), _foreign_keys(before, table)) for table in CHANGED}

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot)
    others = set(snapshot) - {INTEGRATION, VERSION_TABLE}
    # The results' rows too; their table differs in the CHECK alone, tested below.
    assert {table: after[table][1] for table in others} == {table: snapshot[table][1] for table in others}
    assert {table: after[table] for table in others - {ACCEPTANCE}} == {
        table: snapshot[table] for table in others - {ACCEPTANCE}
    }
    for table in CHANGED:
        assert (_indexes(before, table), _constraints(before, table), _foreign_keys(before, table)) == kept[table]
    # The results' table: the pack's CHECK alone is another, and it names the 15.
    assert _without_the_check(after[ACCEPTANCE][0]) == _without_the_check(snapshot[ACCEPTANCE][0])
    assert after[ACCEPTANCE][0] != snapshot[ACCEPTANCE][0]
    assert _checked(before) == set(DESIGN_PACKS)


def _without_the_check(structure: str) -> list[str]:
    return [line for line in structure.splitlines() if PACK_CHECK not in line]


def _checked(url) -> set[str]:
    return set(_named(url))


def _named(url) -> list[str]:
    """The packs the CHECK names, in its order."""
    [(clause,)] = _select(
        url,
        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS"
        " WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = %s",
        (PACK_CHECK,),
    )
    # MySQL shows the literals with their quotes escaped: `_utf8mb4\'catalog\'`.
    return re.findall(r"'(\w+)'", clause.replace("\\'", "'"))


def _check_naming(url, packs) -> None:
    named = ", ".join(f"'{pack}'" for pack in packs)
    _execute(url, f"ALTER TABLE {ACCEPTANCE} DROP CHECK {PACK_CHECK}, ADD CONSTRAINT {PACK_CHECK} CHECK (pack IN ({named}))")


@pytest.mark.integration
def test_the_code_from_before_writes_an_integration_and_a_result_as_it_did(migrated):
    third = _add(migrated, TENANT, tenant_row("third-shop"))
    made = _add(migrated, INTEGRATION, integration_row(third, "ig_third_stone"))
    _add(migrated, ACCEPTANCE, acceptance_row(made, "refunds"))

    assert _select(migrated, f"SELECT COUNT(*) FROM {INTEGRATION} WHERE {COLUMN} IS NULL") == [(3,)]
    assert _select(migrated, f"SELECT pack FROM {ACCEPTANCE} WHERE integration_id = %s", (made,)) == [("refunds",)]


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
def test_run_again_once_done_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _snapshot(migrated)
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _snapshot(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
def test_run_again_a_check_naming_every_pack_is_left_as_it_is(migrated, monkeypatch):
    # Every pack, in an order the migration does not write: replaced, it would be in the design's.
    _check_naming(migrated, DESIGN_PACKS[::-1])
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _named(migrated) == list(DESIGN_PACKS[::-1])
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("table", "step", "column_added"),
    [
        # With the integrations elsewhere, nothing is changed.
        (INTEGRATION, f"add {COLUMN} to {INTEGRATION}", False),
        # With the results elsewhere, the column is added and the CHECK left as it was.
        (ACCEPTANCE, f"let {PACK_CHECK} take every pack", True),
    ],
    ids=["the-column", "the-check"],
)
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch, table, step, column_added):
    url = _at_0017(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)
    url = _at_0017(mysql_url, monkeypatch)
    check = _structure(url, [ACCEPTANCE])[ACCEPTANCE]
    _execute(url, f"RENAME TABLE {table} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "LinkHostsMigrationError"
    assert re.fullmatch(rf"migration 0018 failed at {step}: \w+, MySQL error {ER_NO_SUCH_TABLE}", str(error)), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, f"RENAME TABLE {ASIDE} TO {table}")
    assert (COLUMN in _columns(url, INTEGRATION)) is column_added
    assert _structure(url, [ACCEPTANCE])[ACCEPTANCE] == check
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected
    assert ASIDE not in _tables(url)


# --- downgrading ---------------------------------------------------------------------------------


def _ids(url) -> tuple[int, int]:
    shop, crm = (row for (row,) in _select(url, f"SELECT id FROM {INTEGRATION} ORDER BY id"))
    return shop, crm


def _hosts(url) -> tuple[str, int]:
    shop, _ = _ids(url)
    _execute(url, f"UPDATE {INTEGRATION} SET {COLUMN} = '{HOSTS}' WHERE id = {shop}")
    return "hosts", shop


def _a_new_pack_result(url) -> tuple[str, int]:
    shop, _ = _ids(url)
    return "result", _add(url, ACCEPTANCE, acceptance_row(shop, "delivery"))


def _a_new_pack_expected(url) -> tuple[str, int]:
    _, crm = _ids(url)
    _execute(url, f"UPDATE {INTEGRATION} SET expected_packs = '{json.dumps(['catalog', 'ordering'])}' WHERE id = {crm}")
    return "expected", crm


# Each in the order the refusal names them.
VALUES = {"link-hosts": _hosts, "a-new-pack-result": _a_new_pack_result, "a-new-pack-expected": _a_new_pack_expected}
SAID = {
    "hosts": f"{INTEGRATION} id(s) {{id}} still have {COLUMN}",
    "result": f"{ACCEPTANCE} id(s) {{id}} are of a pack beyond the first three",
    "expected": f"{INTEGRATION} id(s) {{id}} expect a pack beyond the first three",
}


@pytest.mark.integration
@pytest.mark.parametrize("made", [[name] for name in VALUES] + [list(VALUES)], ids=[*VALUES, "all"])
def test_downgrading_is_refused_while_a_value_0017_has_no_place_for_is_there(migrated, monkeypatch, made):
    found = [VALUES[name](migrated) for name in made]
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "LinkHostsDowngradeRefused"
    assert error.__cause__ is None
    assert _snapshot(migrated) == snapshot
    assert _version(migrated) == [(TARGET,)]
    assert str(error) == (
        "migration 0018 will not downgrade, and changed nothing: "
        + "; ".join(SAID[kind].format(id=row) for kind, row in found)
        + ", and 0017 has no place for them"
    )
    # The deployment log is public: nothing of a tenant, an integration or a run but ids.
    private = (
        _select(migrated, f"SELECT slug, name FROM {TENANT}")
        + _select(migrated, f"SELECT public_id, name, base_url, tenant_ref, expected_packs, {COLUMN} FROM {INTEGRATION}")
        + _select(migrated, f"SELECT pack, base_url, tenant_ref, definition, ran_by FROM {ACCEPTANCE}")
    )
    for value in {value for row in private for value in row if isinstance(value, str)} | {"shop.example.com"}:
        assert value not in str(error), value


@pytest.mark.integration
def test_downgrading_without_one_gives_0017_back_and_upgrading_again_0018(before, monkeypatch):
    at_0017 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0018 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0017
    assert _version(before) == [(PREVIOUS,)]

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0018


@pytest.mark.integration
def test_a_downgrade_run_again_once_done_ends_where_one_run_does(before, monkeypatch):
    at_0017 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0017


@pytest.mark.integration
def test_a_downgrade_run_again_leaves_a_check_naming_the_three_as_it_is(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    assert _named(before) == list(DESIGN_PACKS[:3])
    # The three, in an order the migration does not write: replaced, they would be in 0017's.
    _check_naming(before, DESIGN_PACKS[2::-1])
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _named(before) == list(DESIGN_PACKS[2::-1])
    assert _version(before) == [(PREVIOUS,)]


# --- the packs and the JSON, at head ---------------------------------------------------------------


@pytest.fixture
def world(mysql_url, monkeypatch) -> dict:
    """At head: a tenant with a shop."""
    at_head(monkeypatch, mysql_url, "demo")
    tenant = _add(mysql_url, TENANT, tenant_row("acuven"))
    return {"url": mysql_url, "integration": _add(mysql_url, INTEGRATION, integration_row(tenant))}


def test_the_models_store_the_designs_15_packs():
    assert models.STORABLE_PACKS == DESIGN_PACKS


@pytest.mark.integration
def test_every_one_of_the_15_packs_goes_in(world):
    url, integration = world["url"], world["integration"]

    for pack in DESIGN_PACKS:
        _add(url, ACCEPTANCE, acceptance_row(integration, pack))

    assert _select(url, f"SELECT pack FROM {ACCEPTANCE} ORDER BY id") == [(pack,) for pack in DESIGN_PACKS]


@pytest.mark.integration
@pytest.mark.parametrize("pack", ["loyalty", "ordering_link", "stays", ""])
def test_a_name_beyond_them_is_refused_by_the_check(world, pack):
    url, integration = world["url"], world["integration"]

    error = _refused(url, ACCEPTANCE, acceptance_row(integration, pack))

    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED, error
    assert PACK_CHECK in str(error)
    assert _select(url, f"SELECT COUNT(*) FROM {ACCEPTANCE}") == [(0,)]


@pytest.mark.integration
def test_none_written_through_the_model_is_sqls_null_not_jsons(world):
    url = world["url"]
    integration = models.Integration.__table__
    engine = db.engine_from_url(url, feature="the tests")
    try:
        with engine.begin() as connection:
            other = connection.execute(sa.insert(models.Tenant.__table__).values(**tenant_row("other"))).inserted_primary_key[0]
            made = connection.execute(
                sa.insert(integration).values(**integration_row(other, OTHER_PUBLIC_ID), link_hosts=None)
            ).inserted_primary_key[0]
            # Written, then cleared again.
            connection.execute(sa.update(integration).where(integration.c.id == world["integration"]).values(link_hosts=["shop.example.com"]))
            connection.execute(sa.update(integration).where(integration.c.id == world["integration"]).values(link_hosts=None))
    finally:
        engine.dispose()

    assert _select(url, f"SELECT id, {COLUMN} IS NULL FROM {INTEGRATION} ORDER BY id") == [
        (world["integration"], 1),
        (made, 1),
    ]
