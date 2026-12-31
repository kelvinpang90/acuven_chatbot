"""Migration 0017 against a real MySQL: the packs an integration should have, its acceptance results, the role opened.

The tests of the migration build a database at 0016 and upgrade to 0017 by
name rather than to head, so a later migration does not change what is checked
here. Checked against DESIGN_CAPABILITY_PACKS.md section 13.3: the new table
column for column, the integrations and capabilities already there keeping
every value and the three new columns empty, every other table as it was, a run
again or after a failure ending where one run does, and downgrading refused
while an acceptance result or a value in a new column is there.

The values each pack and result take, the unique key and the JSON written
through the models are tested here too, at head; the CHECKs refusing a pack or
a result are test_tenancy_db's, which also makes sure every CHECK is tested
somewhere.

Stand-in ids, keys and fingerprints are made of plain words. Runs in CI's
integration job (see conftest's `mysql_url`), but for the first test, which
reads only the migration scripts.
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
from tests.test_business_systems_migration import (
    AT,
    BIN,
    ER_CHECK_CONSTRAINT_DUP_NAME,
    ID,
    MANIFEST,
    OTHER_PUBLIC_ID,
    PRIMARY,
    UNICODE,
    _add,
    _at_0015,
    _duplicate,
    _refused,
    _tables,
    _text,
    action_row,
    capability_row,
    integration_row,
    key_row,
)
from tests.test_last_customer_message_migration import _column_names, _constraints
from tests.test_migrations import (
    ACCEPTANCE_TABLE,
    BACKEND,
    BUSINESS_TABLES,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    at_head,
    insert,
    migrate,
    raw,
    tenant_row,
)
from tests.test_webchat_channel_migration import _columns, _foreign_keys

TARGET = "0017"
PREVIOUS = "0016"
ER_BAD_NULL_ERROR = 1048
ER_DUP_FIELDNAME = 1060

TENANT = "tenant"
CHANNEL = "channel"
INTEGRATION, KEY, CAPABILITY, ACTION = BUSINESS_TABLES
ACCEPTANCE = ACCEPTANCE_TABLE
# Section 13.3's new columns of the tables already there, in its order.
NEW_COLUMNS = {INTEGRATION: ("expected_packs", "allowed_restricted"), CAPABILITY: ("opened_role",)}
ACCEPTANCE_UNIQUE = "uq_integration_acceptance_integration_id_pack"

# Stand-ins, plainly not real.
DEFINITION = "ab" * 32
CHECKS = json.dumps([{"check": "2", "result": "passed"}])


def acceptance_row(integration_id: int, pack: str = "catalog", **overrides) -> dict:
    """A pack's run that passed."""
    row = {
        "integration_id": integration_id,
        "pack": pack,
        "result": "passed",
        "checks": CHECKS,
        "base_url": "https://shop.example.com",
        "tenant_ref": "tenant-apple",
        "definition": DEFINITION,
        "ran_by": "operator-stone",
        "ran_at": MOMENT,
    }
    return {**row, **overrides}


def _at_0016(url, monkeypatch) -> str:
    """0016's test database at 0016, with two integrations, a key, capabilities on, off and suspended, and a write."""
    _at_0015(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    [(tenant, channel)] = _select(url, f"SELECT tenant_id, id FROM {CHANNEL} WHERE kind = 'webchat'")
    other = _add(url, TENANT, tenant_row("second-shop"))
    shop = _add(
        url,
        INTEGRATION,
        integration_row(tenant, status="active", manifest=MANIFEST, manifest_at=MOMENT, checked_at=MOMENT),
    )
    crm = _add(url, INTEGRATION, integration_row(other, OTHER_PUBLIC_ID, kind="crm", check_error="unreachable"))
    _add(url, KEY, key_row(shop))
    _add(url, CAPABILITY, capability_row(shop, "shop_browse", enabled=1, opened_risk="read", opened_requires_customer=0))
    _add(
        url,
        CAPABILITY,
        capability_row(
            shop, "shop_refund", tightened=1, opened_risk="write_confirm", opened_requires_customer=1, suspended_at=MOMENT
        ),
    )
    _add(url, CAPABILITY, capability_row(crm, "crm_lookup"))
    _add(url, ACTION, action_row(tenant, shop, channel))
    return url


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0016(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0016():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("table", list(NEW_COLUMNS))
def test_every_integration_and_capability_keeps_its_values_and_the_new_columns_are_empty(before, monkeypatch, table):
    old_columns = _column_names(before, table)
    rows = _select(before, f"SELECT {', '.join(old_columns)} FROM {table} ORDER BY id")
    shape = _columns(before, table)
    assert len(rows) == {INTEGRATION: 2, CAPABILITY: 3}[table]

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _select(before, f"SELECT {', '.join(old_columns)} FROM {table} ORDER BY id") == rows
    new = NEW_COLUMNS[table]
    assert _select(before, f"SELECT {', '.join(new)} FROM {table}") == [(None,) * len(new)] * len(rows)
    after = _columns(before, table)
    assert list(after) == [*old_columns, *new]
    for column in old_columns:
        assert after[column] == shape[column], column


@pytest.mark.integration
def test_the_new_columns_are_section_13_3s(migrated):
    integration = _columns(migrated, INTEGRATION)
    capability = _columns(migrated, CAPABILITY)

    # Empty JSON, the same as the manifest's column.
    assert integration["manifest"][:2] == ("json", "YES")
    assert integration["expected_packs"] == integration["manifest"]
    assert integration["allowed_restricted"] == integration["manifest"]
    assert capability["opened_role"] == _text(32, "YES")


@pytest.mark.integration
def test_the_new_table_is_section_13_3s(migrated):
    integration = _columns(migrated, INTEGRATION)
    change = _columns(migrated, "config_change")
    manifest = integration["manifest"]

    assert _columns(migrated, ACCEPTANCE) == {
        "id": PRIMARY,
        "integration_id": ID,
        "pack": _text(16),
        "result": _text(16),
        # JSON as the manifest's, but not empty.
        "checks": (manifest[0], "NO", *manifest[2:]),
        "base_url": _text(512),
        "tenant_ref": _text(64, collation=BIN),
        # The table's own character set.
        "definition": ("char(64)", "NO", None, "", UNICODE),
        "ran_by": _text(64),
        "ran_at": AT,
    }
    shapes = _columns(migrated, ACCEPTANCE)
    # The same types as the integration's columns, and config_change's `actor` and `created_at`.
    for column in ("base_url", "tenant_ref"):
        assert shapes[column] == integration[column], column
    assert shapes["ran_by"][0] == change["actor"][0]
    assert shapes["ran_at"][0] == change["created_at"][0]
    # The unique key begins with the foreign key's column: MySQL makes no index of its own.
    assert _indexes(migrated, ACCEPTANCE) == {
        "PRIMARY": (True, ["id"]),
        ACCEPTANCE_UNIQUE: (True, ["integration_id", "pack"]),
    }
    foreign_keys = {("fk_integration_acceptance_integration_id", "integration_id", INTEGRATION, "RESTRICT")}
    assert _foreign_keys(migrated, ACCEPTANCE) == foreign_keys
    assert _constraints(migrated, ACCEPTANCE) == {
        ("PRIMARY", "PRIMARY KEY"),
        (ACCEPTANCE_UNIQUE, "UNIQUE"),
        ("fk_integration_acceptance_integration_id", "FOREIGN KEY"),
        ("ck_integration_acceptance_pack", "CHECK"),
        ("ck_integration_acceptance_result", "CHECK"),
    }


@pytest.mark.integration
def test_every_other_table_column_index_and_row_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    kept = {
        table: (_indexes(before, table), _constraints(before, table), _foreign_keys(before, table))
        for table in NEW_COLUMNS
    }

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot) | {ACCEPTANCE}
    others = set(snapshot) - {*NEW_COLUMNS, VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    assert after[ACCEPTANCE][1] == []
    # The integration's and the capability's: new columns only, the same keys, indexes and foreign keys.
    for table in NEW_COLUMNS:
        assert (_indexes(before, table), _constraints(before, table), _foreign_keys(before, table)) == kept[table]


@pytest.mark.integration
def test_the_code_from_before_writes_an_integration_and_a_capability_as_it_did(migrated):
    third = _add(migrated, TENANT, tenant_row("third-shop"))
    made = _add(migrated, INTEGRATION, integration_row(third, "ig_third_stone"))
    _add(migrated, CAPABILITY, capability_row(made, enabled=1, opened_risk="read", opened_requires_customer=0))
    _execute(migrated, f"UPDATE {CAPABILITY} SET enabled = 0 WHERE name = 'shop_browse'")

    assert _select(migrated, f"SELECT COUNT(*) FROM {INTEGRATION} WHERE expected_packs IS NULL") == [(3,)]
    assert _select(migrated, f"SELECT COUNT(*) FROM {CAPABILITY} WHERE opened_role IS NULL") == [(4,)]


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
def test_run_again_once_done_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _snapshot(migrated)
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _snapshot(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


def _one_run(mysql_url, monkeypatch) -> dict:
    url = _at_0016(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return _snapshot(url)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("block", "unblock", "step", "code", "table_made"),
    [
        # The table's CHECK name is taken: nothing is made.
        (
            f"ALTER TABLE {TENANT} ADD CONSTRAINT ck_integration_acceptance_result CHECK (slug <> '')",
            f"ALTER TABLE {TENANT} DROP CHECK ck_integration_acceptance_result",
            f"create table {ACCEPTANCE}",
            ER_CHECK_CONSTRAINT_DUP_NAME,
            False,
        ),
        # The integration's second column is there before the first: the table
        # is made, and nothing of either ALTER.
        (
            f"ALTER TABLE {INTEGRATION} ADD COLUMN allowed_restricted JSON NULL",
            f"ALTER TABLE {INTEGRATION} DROP COLUMN allowed_restricted",
            f"add the new columns to {INTEGRATION}",
            ER_DUP_FIELDNAME,
            True,
        ),
    ],
    ids=["the-table", "the-integration"],
)
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(
    mysql_url, monkeypatch, block, unblock, step, code, table_made
):
    expected = _one_run(mysql_url, monkeypatch)
    url = _at_0016(mysql_url, monkeypatch)
    _execute(url, block)
    altered = _structure(url, list(NEW_COLUMNS))

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "CapabilityPacksMigrationError"
    assert re.fullmatch(rf"migration 0017 failed at {step}: \w+, MySQL error {code}", str(error)), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert (ACCEPTANCE in _tables(url)) is table_made
    assert _structure(url, list(NEW_COLUMNS)) == altered
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, unblock)
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- downgrading ---------------------------------------------------------------------------------


def _first(url, table: str) -> int:
    [(found,)] = _select(url, f"SELECT MIN(id) FROM {table}")
    return found


def _an_acceptance_result(url) -> tuple[str, int]:
    return ACCEPTANCE, _add(url, ACCEPTANCE, acceptance_row(_first(url, INTEGRATION)))


def _set(table: str, column: str, value: str):
    def made(url) -> tuple[str, int]:
        row = _first(url, table)
        conn = raw(url)
        try:
            with conn.cursor() as cursor:
                cursor.execute(f"UPDATE {table} SET {column} = %s WHERE id = %s", (value, row))
        finally:
            conn.close()
        return f"{table}.{column}", row

    return made


# Each in the order the refusal names them. An empty list is written, so it is a value.
VALUES = {
    "an-acceptance-result": _an_acceptance_result,
    "expected-packs": _set(INTEGRATION, "expected_packs", json.dumps(["catalog"])),
    "allowed-restricted": _set(INTEGRATION, "allowed_restricted", json.dumps([])),
    "an-opened-role": _set(CAPABILITY, "opened_role", "catalog.browse"),
}
SAID = {
    ACCEPTANCE: "{table} id(s) {ids} are still there",
    **{
        f"{table}.{column}": "{table} id(s) {ids} still have " + column
        for table, columns in NEW_COLUMNS.items()
        for column in columns
    },
}


@pytest.mark.integration
@pytest.mark.parametrize(
    "made", [[name] for name in VALUES] + [list(VALUES)], ids=[*VALUES, "all"]
)
def test_downgrading_is_refused_while_a_result_or_a_new_value_is_there(migrated, monkeypatch, made):
    found = [VALUES[name](migrated) for name in made]
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "CapabilityPacksDowngradeRefused"
    assert error.__cause__ is None
    assert _snapshot(migrated) == snapshot
    assert _version(migrated) == [(TARGET,)]
    said = [SAID[where].format(table=where.split(".")[0], ids=row) for where, row in found]
    assert str(error) == (
        "migration 0017 will not downgrade, and changed nothing: "
        + "; ".join(said)
        + ", and the tables before have no place for them"
    )
    # The deployment log is public: nothing of a tenant, an integration, a capability or a run but ids.
    private = (
        _select(migrated, f"SELECT slug, name FROM {TENANT}")
        + _select(
            migrated,
            f"SELECT public_id, name, base_url, tenant_ref, expected_packs, allowed_restricted FROM {INTEGRATION}",
        )
        + _select(migrated, f"SELECT name, opened_role FROM {CAPABILITY}")
        + _select(migrated, f"SELECT pack, result, base_url, tenant_ref, definition, ran_by FROM {ACCEPTANCE}")
    )
    for value in {value for row in private for value in row if isinstance(value, str)}:
        assert value not in str(error), value


@pytest.mark.integration
def test_downgrading_without_one_gives_0016_back_and_upgrading_again_0017(before, monkeypatch):
    at_0016 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0017 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0016
    assert _version(before) == [(PREVIOUS,)]

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0017


@pytest.mark.integration
def test_a_downgrade_run_again_once_done_ends_where_one_run_does(before, monkeypatch):
    at_0016 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0016


# --- the values, the unique key and the JSON, at head ---------------------------------------------------------------


@pytest.fixture
def world(mysql_url, monkeypatch) -> dict:
    """At head: two tenants, each with a shop."""
    at_head(monkeypatch, mysql_url, "demo")
    conn = raw(mysql_url)
    try:
        tenant = insert(conn, TENANT, tenant_row("acuven"))
        other = insert(conn, TENANT, tenant_row("other"))
        return {
            "url": mysql_url,
            "tenant": tenant,
            "integration": insert(conn, INTEGRATION, integration_row(tenant)),
            "other": insert(conn, INTEGRATION, integration_row(other, OTHER_PUBLIC_ID)),
        }
    finally:
        conn.close()


@pytest.mark.integration
def test_every_pack_and_every_result_goes_in(world):
    url, integration = world["url"], world["integration"]

    packs = ("catalog", "orders", "refunds")
    for pack, result in zip(packs, models.ACCEPTANCE_RESULTS, strict=True):
        _add(url, ACCEPTANCE, acceptance_row(integration, pack, result=result))
    for result in models.ACCEPTANCE_RESULTS:
        _execute(url, f"UPDATE {ACCEPTANCE} SET result = '{result}'")

    assert _select(url, f"SELECT pack FROM {ACCEPTANCE} ORDER BY id") == [(pack,) for pack in packs]


@pytest.mark.integration
def test_one_result_for_each_pack_of_an_integration(world):
    url, integration, other = world["url"], world["integration"], world["other"]
    # The same pack of another integration; another pack of the same one.
    _add(url, ACCEPTANCE, acceptance_row(integration, "catalog"))
    _add(url, ACCEPTANCE, acceptance_row(other, "catalog"))
    _add(url, ACCEPTANCE, acceptance_row(integration, "orders", result="failed"))

    _duplicate(_refused(url, ACCEPTANCE, acceptance_row(integration, "catalog", result="failed")), ACCEPTANCE_UNIQUE)
    assert len(_select(url, f"SELECT id FROM {ACCEPTANCE}")) == 3


@pytest.mark.integration
def test_none_written_through_the_models_is_sqls_null_not_jsons(world):
    url = world["url"]
    integration = models.Integration.__table__
    capability = models.IntegrationCapability.__table__
    engine = db.engine_from_url(url, feature="the tests")
    try:
        with engine.begin() as connection:
            third = connection.execute(sa.insert(models.Tenant.__table__).values(**tenant_row("third"))).inserted_primary_key[0]
            made = connection.execute(
                sa.insert(integration).values(
                    **integration_row(third, "ig_third_stone"), expected_packs=None, allowed_restricted=None
                )
            ).inserted_primary_key[0]
            opened = connection.execute(
                sa.insert(capability).values(**capability_row(made), opened_role=None)
            ).inserted_primary_key[0]
            # Written, then emptied again.
            connection.execute(
                sa.update(integration).where(integration.c.id == made).values(expected_packs=["catalog"], allowed_restricted=[])
            )
            connection.execute(
                sa.update(integration).where(integration.c.id == made).values(expected_packs=None, allowed_restricted=None)
            )
    finally:
        engine.dispose()

    assert _select(
        url, f"SELECT expected_packs IS NULL, allowed_restricted IS NULL FROM {INTEGRATION} WHERE id = %s", (made,)
    ) == [(1, 1)]
    assert _select(url, f"SELECT opened_role IS NULL FROM {CAPABILITY} WHERE id = %s", (opened,)) == [(1,)]


@pytest.mark.integration
def test_checks_written_as_none_through_the_model_are_refused_not_stored_as_jsons_null(world):
    url, integration = world["url"], world["integration"]
    acceptance = models.IntegrationAcceptance.__table__
    engine = db.engine_from_url(url, feature="the tests")
    try:
        with engine.begin() as connection:
            kept = connection.execute(
                sa.insert(acceptance).values(**{**acceptance_row(integration), "checks": [{"check": "2", "result": "passed"}]})
            ).inserted_primary_key[0]
        with pytest.raises(sa.exc.IntegrityError) as refused:
            with engine.begin() as connection:
                connection.execute(sa.insert(acceptance).values(**{**acceptance_row(integration, "orders"), "checks": None}))
    finally:
        engine.dispose()

    error = refused.value.orig
    assert error.args[0] == ER_BAD_NULL_ERROR, error
    assert "'checks'" in str(error)
    assert _select(url, f"SELECT id, JSON_TYPE(checks) FROM {ACCEPTANCE}") == [(kept, "ARRAY")]
