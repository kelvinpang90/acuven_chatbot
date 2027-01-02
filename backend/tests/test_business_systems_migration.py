"""Migration 0016 against a real MySQL: the business systems' tables, and the channel's identity keys.

The tests of the migration build a database at 0015 and upgrade to 0016 by
name rather than to head, so a later migration does not change what is checked
here. Checked against DESIGN_INTEGRATION.md sections 4 and 15.1: the four new
tables column for column, the channels already there keeping every value and
the two new columns empty, every other table as it was, a run again or after a
failure ending where one run does, and downgrading refused while an
integration or an identity key is there.

The CHECKs across columns and the unique keys are tested here too, at head;
the CHECKs of one column's values are test_tenancy_db's, which also makes sure
every CHECK is tested somewhere.

Stand-in ciphertexts, ids and keys are made of plain words. Runs in CI's
integration job (see conftest's `mysql_url`), but for the first test, which
reads only the migration scripts.
"""
import json
import re

import pymysql
import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy import db, models
from tests.test_assignment_columns_migration import _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_last_customer_message_migration import _column_names, _constraints
from tests.test_migrations import (
    BACKEND,
    BUSINESS_TABLES,
    LATER,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    at_head,
    bot_row,
    channel_row,
    insert,
    meta_app_row,
    migrate,
    raw,
    tenant_row,
)
from tests.test_webchat_channel_migration import (
    _at_0014,
    _columns,
    _foreign_keys,
    _tenant_and_bot,
    webchat_row,
)

TARGET = "0016"
PREVIOUS = "0015"
ER_DUP_ENTRY = 1062
ER_CHECK_CONSTRAINT_VIOLATED = 3819
ER_CHECK_CONSTRAINT_DUP_NAME = 3822

TENANT = "tenant"
CHANNEL = "channel"
INTEGRATION, KEY, CAPABILITY, ACTION = BUSINESS_TABLES
IDENTITY_CHECK = "ck_channel_identity_keys"
# The CHECKs across columns, tested below; test_tenancy_db counts them as tested.
MANIFEST_CHECK = "ck_integration_manifest"
SECRET_CHECK = "ck_integration_key_secret_enc"
ENABLED_CHECK = "ck_integration_capability_enabled"
SENT_CHECK = "ck_business_action_sent_at"
BUSINESS_CHECKS = (MANIFEST_CHECK, SECRET_CHECK, ENABLED_CHECK, SENT_CHECK, IDENTITY_CHECK)

# Stand-ins, plainly not real.
CIPHERTEXT = b"\x00not-a-ciphertext"
PUBLIC_ID = "ig_orange_river"
OTHER_PUBLIC_ID = "ig_paper_window"
INVOCATION_ID = "invocation-apple-pear"
CONVERSATION_ID = "conversation-maple-leaf"
MANIFEST = json.dumps({"contract_version": "1.1", "capabilities": []})

UNICODE = "utf8mb4_unicode_ci"
BIN = "utf8mb4_bin"
# Information_schema's view of a column, as `_columns` reads it: type, nullable, default, extra, collation.
PRIMARY = ("bigint unsigned", "NO", None, "auto_increment", None)
ID = ("bigint unsigned", "NO", None, "", None)
AT = ("datetime(3)", "NO", None, "", None)
NULL_AT = ("datetime(3)", "YES", None, "", None)
FALSE = ("tinyint(1)", "NO", "0", "", None)
# Looked up in the database rather than written here: the same as a column already there.
JSON_COLUMN = ("channel", "allowed_origins")
SECRET_COLUMN = ("channel", "business_token_enc")


def _text(length: int, nullable: str = "NO", default=None, collation: str = UNICODE) -> tuple:
    return (f"varchar({length})", nullable, default, "", collation)


# Section 15.1, table by table, in its order.
NEW_COLUMNS = {
    INTEGRATION: {
        "id": PRIMARY,
        "tenant_id": ID,
        "public_id": _text(32, collation=BIN),
        "kind": _text(16),
        "name": _text(128),
        "base_url": _text(512),
        "tenant_ref": _text(64, collation=BIN),
        "status": _text(16, default="disabled"),
        "manifest": JSON_COLUMN,
        "manifest_at": NULL_AT,
        "checked_at": NULL_AT,
        "check_error": _text(64, "YES"),
        "created_at": AT,
        "updated_at": AT,
    },
    KEY: {
        "id": PRIMARY,
        "integration_id": ID,
        "direction": _text(16),
        "key_version": ("int unsigned", "NO", None, "", None),
        "secret_enc": SECRET_COLUMN,
        "status": _text(16),
        "created_at": AT,
        "updated_at": AT,
    },
    CAPABILITY: {
        "id": PRIMARY,
        "integration_id": ID,
        "name": _text(48),
        "enabled": FALSE,
        "tightened": FALSE,
        "opened_risk": _text(16, "YES"),
        "opened_requires_customer": ("tinyint(1)", "YES", None, "", None),
        "suspended_at": NULL_AT,
        "created_at": AT,
        "updated_at": AT,
    },
    ACTION: {
        "id": PRIMARY,
        "tenant_id": ID,
        "integration_id": ID,
        "channel_id": ID,
        # The same types as chat_messages' columns of these names.
        "conversation_id": ("char(36)", "NO", None, "", UNICODE),
        "customer_ref": _text(64),
        "subject": _text(128, "YES", collation=BIN),
        "capability": _text(48),
        "risk": _text(16),
        "invocation_id": _text(36, collation=BIN),
        "status": _text(16),
        "input": JSON_COLUMN,
        "preview_token": _text(512, "YES", collation=BIN),
        "summary": _text(500),
        "pending_id": _text(128, "YES", collation=BIN),
        "result_text": _text(1000, "YES"),
        "error_code": _text(32, "YES"),
        "callback_id": _text(64, "YES", collation=BIN),
        "created_at": AT,
        "updated_at": AT,
        "expires_at": AT,
        "sent_at": NULL_AT,
        "finished_at": NULL_AT,
        "seen_at": NULL_AT,
    },
}
NEW_INDEXES = {
    INTEGRATION: {
        "PRIMARY": (True, ["id"]),
        "uq_integration_public_id": (True, ["public_id"]),
        "uq_integration_tenant_id_kind": (True, ["tenant_id", "kind"]),
    },
    KEY: {
        "PRIMARY": (True, ["id"]),
        "uq_integration_key_integration_id_direction_key_version": (
            True,
            ["integration_id", "direction", "key_version"],
        ),
    },
    CAPABILITY: {
        "PRIMARY": (True, ["id"]),
        "uq_integration_capability_integration_id_name": (True, ["integration_id", "name"]),
    },
    ACTION: {
        "PRIMARY": (True, ["id"]),
        "uq_business_action_invocation_id": (True, ["invocation_id"]),
        "idx_business_action_conversation_id_id": (False, ["conversation_id", "id"]),
        "idx_business_action_channel_id_subject_id": (False, ["channel_id", "subject", "id"]),
        "idx_business_action_tenant_id_created_at": (False, ["tenant_id", "created_at"]),
        # MySQL's own, for the one foreign key no index begins with.
        "fk_business_action_integration_id": (False, ["integration_id"]),
    },
}
NEW_FOREIGN_KEYS = {
    INTEGRATION: {("fk_integration_tenant_id", "tenant_id", TENANT, "RESTRICT")},
    KEY: {("fk_integration_key_integration_id", "integration_id", INTEGRATION, "RESTRICT")},
    CAPABILITY: {("fk_integration_capability_integration_id", "integration_id", INTEGRATION, "RESTRICT")},
    ACTION: {
        ("fk_business_action_tenant_id", "tenant_id", TENANT, "RESTRICT"),
        ("fk_business_action_integration_id", "integration_id", INTEGRATION, "RESTRICT"),
        ("fk_business_action_channel_id", "channel_id", CHANNEL, "RESTRICT"),
    },
}
NEW_CHECKS = {
    INTEGRATION: {"ck_integration_status", MANIFEST_CHECK},
    KEY: {"ck_integration_key_direction", "ck_integration_key_status", SECRET_CHECK},
    CAPABILITY: {"ck_integration_capability_opened_risk", ENABLED_CHECK},
    ACTION: {"ck_business_action_risk", "ck_business_action_status", SENT_CHECK},
}


def integration_row(tenant_id: int, public_id: str = PUBLIC_ID, **overrides) -> dict:
    """A shop as first made: disabled, never checked, no manifest."""
    row = {
        "tenant_id": tenant_id,
        "public_id": public_id,
        "kind": "shop",
        "name": "Example shop",
        "base_url": "https://shop.example.com",
        "tenant_ref": "tenant-apple",
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def key_row(integration_id: int, key_version: int = 1, **overrides) -> dict:
    row = {
        "integration_id": integration_id,
        "direction": "outbound",
        "key_version": key_version,
        "secret_enc": CIPHERTEXT,
        "status": "current",
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def capability_row(integration_id: int, name: str = "shop_search_products", **overrides) -> dict:
    """A capability the manifest listed, not opened."""
    row = {"integration_id": integration_id, "name": name, "created_at": MOMENT, "updated_at": MOMENT}
    return {**row, **overrides}


def action_row(tenant_id: int, integration_id: int, channel_id: int, invocation_id: str = INVOCATION_ID, **overrides) -> dict:
    """A card waiting for the customer to press it."""
    row = {
        "tenant_id": tenant_id,
        "integration_id": integration_id,
        "channel_id": channel_id,
        "conversation_id": CONVERSATION_ID,
        "customer_ref": "visitor-blue-door",
        "subject": "member-green-tree",
        "capability": "shop_request_refund",
        "risk": "write_confirm",
        "invocation_id": invocation_id,
        "status": "draft",
        "input": json.dumps({"order": "order-one"}),
        "summary": "Return one blue T-shirt (M), refund RM 59.00",
        "created_at": MOMENT,
        "updated_at": MOMENT,
        "expires_at": LATER,
    }
    return {**row, **overrides}


def _add(url, table: str, values: dict) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _refused(url, table: str, values: dict) -> pymysql.err.MySQLError:
    conn = raw(url)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, table, values)
    finally:
        conn.close()
    return refused.value


def _at_0015(url, monkeypatch) -> str:
    """0015's test database at 0015, with a web chat channel beside its WhatsApp ones."""
    _at_0014(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    tenant, bot = _tenant_and_bot(url)
    _add(url, CHANNEL, webchat_row(tenant, bot))
    return url


def _shapes(url) -> dict[str, dict[str, tuple]]:
    """NEW_COLUMNS with the columns looked up filled in."""
    found = {table: _columns(url, table) for table in {JSON_COLUMN[0], SECRET_COLUMN[0]}}
    return {
        table: {
            column: found[shape[0]][shape[1]] if shape in (JSON_COLUMN, SECRET_COLUMN) else shape
            for column, shape in columns.items()
        }
        for table, columns in NEW_COLUMNS.items()
    }


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0015(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0015():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
def test_every_channel_keeps_its_values_and_the_identity_keys_are_empty(before, monkeypatch):
    old_columns = _column_names(before, CHANNEL)
    rows = _select(before, f"SELECT {', '.join(old_columns)} FROM {CHANNEL} ORDER BY id")
    shape = _columns(before, CHANNEL)
    assert len(rows) == 4

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _select(before, f"SELECT {', '.join(old_columns)} FROM {CHANNEL} ORDER BY id") == rows
    new = ", ".join(models.IDENTITY_KEY_COLUMNS)
    assert _select(before, f"SELECT {new} FROM {CHANNEL}") == [(None, None)] * len(rows)
    after = _columns(before, CHANNEL)
    assert list(after) == [*old_columns, *models.IDENTITY_KEY_COLUMNS]
    for column in old_columns:
        assert after[column] == shape[column], column
    # The same type as every other encrypted column, and empty.
    for column in models.IDENTITY_KEY_COLUMNS:
        assert after[column] == shape["business_token_enc"], column
        assert after[column][1] == "YES"


@pytest.mark.integration
def test_the_new_tables_are_section_15_1s(migrated):
    shapes = _shapes(migrated)

    for table in BUSINESS_TABLES:
        assert _columns(migrated, table) == shapes[table], table
        assert list(_columns(migrated, table)) == list(NEW_COLUMNS[table]), table
        assert _indexes(migrated, table) == NEW_INDEXES[table], table
        assert _foreign_keys(migrated, table) == NEW_FOREIGN_KEYS[table], table
        assert _constraints(migrated, table) == {
            ("PRIMARY", "PRIMARY KEY"),
            *((name, "UNIQUE") for name in NEW_INDEXES[table] if name.startswith("uq_")),
            *((name, "FOREIGN KEY") for name, *_ in NEW_FOREIGN_KEYS[table]),
            *((name, "CHECK") for name in NEW_CHECKS[table]),
        }, table
    assert shapes[INTEGRATION]["manifest"][:3] == ("json", "YES", None)
    assert shapes[KEY]["secret_enc"][:3] == ("varbinary(2048)", "YES", None)
    # The same as the audit table's columns of these names.
    audit = _columns(migrated, "chat_messages")
    assert shapes[ACTION]["conversation_id"][0] == audit["conversation_id"][0]
    assert shapes[ACTION]["customer_ref"][0] == audit["customer_ref"][0]


@pytest.mark.integration
def test_every_other_table_column_index_and_row_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    indexes = _indexes(before, CHANNEL)
    constraints = _constraints(before, CHANNEL)
    foreign_keys = _foreign_keys(before, CHANNEL)

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot) | set(BUSINESS_TABLES)
    others = set(snapshot) - {CHANNEL, VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    for table in BUSINESS_TABLES:
        assert after[table][1] == [], table
    # The channel table: one CHECK more, the same keys, indexes and foreign keys.
    assert _indexes(before, CHANNEL) == indexes
    assert _constraints(before, CHANNEL) == constraints | {(IDENTITY_CHECK, "CHECK")}
    assert _foreign_keys(before, CHANNEL) == foreign_keys


@pytest.mark.integration
def test_the_code_from_before_writes_a_channel_as_it_did(migrated):
    [(tenant, bot)] = _select(migrated, f"SELECT tenant_id, bot_id FROM {CHANNEL} WHERE kind = 'webchat'")
    [(app,)] = _select(migrated, "SELECT MIN(id) FROM meta_app")

    _add(migrated, CHANNEL, channel_row(tenant, app, "100000000000009", waba_id="2000000009"))
    _add(migrated, CHANNEL, webchat_row(tenant, bot, "ws_" + "second-window-key"))

    assert _select(migrated, f"SELECT COUNT(*) FROM {CHANNEL} WHERE identity_key_enc IS NULL") == [(6,)]


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
def test_run_again_once_done_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _snapshot(migrated)
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _snapshot(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


def _one_run(mysql_url, monkeypatch) -> dict:
    url = _at_0015(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return _snapshot(url)


def _tables(url) -> set[str]:
    return {table for (table,) in _select(url, "SHOW TABLES")}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("taken", "step", "made"),
    [
        # The last table's CHECK name: the three before it are made, and not the channel's change.
        ("ck_business_action_status", f"create table {ACTION}", BUSINESS_TABLES[:3]),
        # The channel's CHECK name: every table is made, and nothing of the ALTER.
        (IDENTITY_CHECK, f"add the identity keys to {CHANNEL}", BUSINESS_TABLES),
    ],
    ids=["a-table", "the-channel"],
)
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch, taken, step, made):
    expected = _one_run(mysql_url, monkeypatch)
    url = _at_0015(mysql_url, monkeypatch)
    channel = _structure(url, [CHANNEL])
    # CHECK names are one namespace per database. Not on `id`: MySQL lets no
    # CHECK name an AUTO_INCREMENT column.
    _execute(url, f"ALTER TABLE {TENANT} ADD CONSTRAINT {taken} CHECK (slug <> '')")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "BusinessSystemsMigrationError"
    assert re.fullmatch(
        rf"migration 0016 failed at {step}: \w+, MySQL error {ER_CHECK_CONSTRAINT_DUP_NAME}", str(error)
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert _tables(url) & set(BUSINESS_TABLES) == set(made)
    assert _structure(url, [CHANNEL]) == channel
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, f"ALTER TABLE {TENANT} DROP CHECK {taken}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- downgrading ---------------------------------------------------------------------------------


def _webchat_channel(url) -> int:
    [(channel,)] = _select(url, f"SELECT id FROM {CHANNEL} WHERE kind = 'webchat'")
    return channel


def _an_integration(url, public_id: str = PUBLIC_ID, slug: str | None = None) -> int:
    if slug is None:
        [(tenant,)] = _select(url, f"SELECT MIN(id) FROM {TENANT}")
    else:
        tenant = _add(url, TENANT, tenant_row(slug))
    return _add(url, INTEGRATION, integration_row(tenant, public_id))


def _an_identity_key(url) -> int:
    channel = _webchat_channel(url)
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"UPDATE {CHANNEL} SET identity_key_enc = %s WHERE id = %s", (CIPHERTEXT, channel))
    finally:
        conn.close()
    return channel


@pytest.mark.integration
@pytest.mark.parametrize(
    ("integrations", "identity_key"), [(1, False), (2, False), (0, True), (2, True)],
    ids=["an-integration", "two-integrations", "an-identity-key", "both"],
)
def test_downgrading_is_refused_while_an_integration_or_an_identity_key_is_there(
    migrated, monkeypatch, integrations, identity_key
):
    made = [
        _an_integration(migrated, public_id, slug)
        for public_id, slug in [(PUBLIC_ID, None), (OTHER_PUBLIC_ID, "second-shop")][:integrations]
    ]
    channel = _an_identity_key(migrated) if identity_key else None
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "BusinessSystemsDowngradeRefused"
    assert error.__cause__ is None
    assert _snapshot(migrated) == snapshot
    assert _version(migrated) == [(TARGET,)]
    found = []
    if made:
        found.append(f"{INTEGRATION} id(s) {', '.join(map(str, made))} are still there")
    if channel:
        found.append(f"{CHANNEL} id(s) {channel} still have an identity key")
    assert str(error) == (
        "migration 0016 will not downgrade, and changed nothing: "
        + "; ".join(found)
        + ", and the tables before have no place for them"
    )
    # The deployment log is public: nothing of a tenant, an integration or a channel but ids.
    private = (
        _select(migrated, f"SELECT slug, name FROM {TENANT}")
        + _select(migrated, f"SELECT public_id, name, base_url, tenant_ref FROM {INTEGRATION}")
        + _select(migrated, f"SELECT site_key, privacy_url FROM {CHANNEL} WHERE kind = 'webchat'")
    )
    for value in {value for row in private for value in row}:
        assert value not in str(error), value


@pytest.mark.integration
def test_downgrading_without_one_gives_0015_back_and_upgrading_again_0016(before, monkeypatch):
    at_0015 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0016 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0015
    assert _version(before) == [(PREVIOUS,)]

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0016


@pytest.mark.integration
def test_a_downgrade_run_again_once_done_ends_where_one_run_does(before, monkeypatch):
    at_0015 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0015


# --- the CHECKs across columns, at head ---------------------------------------------------------------


@pytest.fixture
def world(mysql_url, monkeypatch) -> dict:
    """At head: a tenant with a WhatsApp channel, a web chat channel and a shop."""
    at_head(monkeypatch, mysql_url, "demo")
    conn = raw(mysql_url)
    try:
        tenant = insert(conn, TENANT, tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        bot = insert(conn, "bot", bot_row(tenant))
        return {
            "url": mysql_url,
            "tenant": tenant,
            "app": app,
            "bot": bot,
            "whatsapp": insert(conn, CHANNEL, channel_row(tenant, app, "111")),
            "webchat": insert(conn, CHANNEL, webchat_row(tenant, bot)),
            "integration": insert(conn, INTEGRATION, integration_row(tenant)),
        }
    finally:
        conn.close()


def _check_refused(error, check: str) -> None:
    assert error.args[0] == ER_CHECK_CONSTRAINT_VIOLATED, error
    assert check in str(error)


@pytest.mark.integration
@pytest.mark.parametrize(
    "refused",
    [{"manifest": MANIFEST}, {"manifest_at": MOMENT}, {"manifest": "null"}],
    ids=["manifest-without-moment", "moment-without-manifest", "json-null-without-moment"],
)
def test_a_manifest_and_its_moment_are_both_there_or_neither(world, refused):
    url = world["url"]
    # Neither is the first integration's; both, another tenant's.
    other = _add(url, TENANT, tenant_row("other"))
    _add(url, INTEGRATION, integration_row(other, OTHER_PUBLIC_ID, manifest=MANIFEST, manifest_at=MOMENT))
    third = _add(url, TENANT, tenant_row("third"))

    _check_refused(_refused(url, INTEGRATION, integration_row(third, "ig_third_stone", **refused)), MANIFEST_CHECK)


@pytest.mark.integration
def test_none_written_through_the_models_is_sqls_null_not_jsons(world):
    url = world["url"]
    integration = models.Integration.__table__
    action = models.BusinessAction.__table__
    engine = db.engine_from_url(url, feature="the tests")
    try:
        with engine.begin() as connection:
            other = connection.execute(sa.insert(models.Tenant.__table__).values(**tenant_row("other"))).inserted_primary_key[0]
            made = connection.execute(
                sa.insert(integration).values(**integration_row(other, OTHER_PUBLIC_ID), manifest=None, manifest_at=None)
            ).inserted_primary_key[0]
            card = connection.execute(
                sa.insert(action).values(**{**action_row(world["tenant"], made, world["webchat"]), "input": None})
            ).inserted_primary_key[0]
            # Given a manifest, then emptied again, as the business system's input is once sent.
            connection.execute(
                sa.update(integration).where(integration.c.id == made).values(manifest={"capabilities": []}, manifest_at=MOMENT)
            )
            connection.execute(
                sa.update(integration).where(integration.c.id == made).values(manifest=None, manifest_at=None)
            )
    finally:
        engine.dispose()

    assert _select(url, f"SELECT manifest IS NULL FROM {INTEGRATION} WHERE id = %s", (made,)) == [(1,)]
    assert _select(url, f"SELECT input IS NULL FROM {ACTION} WHERE id = %s", (card,)) == [(1,)]


@pytest.mark.integration
@pytest.mark.parametrize(
    "refused",
    [
        {"status": "revoked"},
        {"status": "current", "secret_enc": None},
        {"status": "next", "secret_enc": None},
        {"status": "previous", "secret_enc": None},
    ],
    ids=["revoked-with-ciphertext", "current-without", "next-without", "previous-without"],
)
def test_a_revoked_key_has_no_ciphertext_and_every_other_has_one(world, refused):
    url, integration = world["url"], world["integration"]
    for version, status in enumerate(("next", "current", "previous"), start=1):
        _add(url, KEY, key_row(integration, version, status=status))
    _add(url, KEY, key_row(integration, 4, status="revoked", secret_enc=None))

    _check_refused(_refused(url, KEY, key_row(integration, 5, **refused)), SECRET_CHECK)


@pytest.mark.integration
@pytest.mark.parametrize(
    "refused",
    [
        {"opened_risk": None, "opened_requires_customer": 0},
        {"opened_risk": "read", "opened_requires_customer": None},
        {"opened_risk": "read", "opened_requires_customer": 0, "suspended_at": MOMENT},
    ],
    ids=["without-its-risk", "without-its-customer", "suspended"],
)
def test_a_capability_that_is_on_keeps_what_it_was_opened_as(world, refused):
    url, integration = world["url"], world["integration"]
    # Off and never opened; off, suspended; on, as it was opened.
    _add(url, CAPABILITY, capability_row(integration, "shop_one"))
    _add(
        url,
        CAPABILITY,
        capability_row(
            integration, "shop_two", opened_risk="write_low", opened_requires_customer=1, suspended_at=MOMENT
        ),
    )
    _add(
        url,
        CAPABILITY,
        capability_row(integration, "shop_three", enabled=1, tightened=1, opened_risk="write_confirm", opened_requires_customer=1),
    )

    _check_refused(_refused(url, CAPABILITY, capability_row(integration, "shop_four", enabled=1, **refused)), ENABLED_CHECK)


# Section 7.2's, as 0016 wrote them: the models' list has grown since (0020's
# `form`, test_contact_form_migration's).
STATUSES_0016 = (
    "draft", "sending", "unknown", "pending", "done", "failed", "approved", "rejected", "lapsed", "cancelled", "expired",
)
UNSENT_0016 = ("draft", "cancelled", "expired")
SENT = [status for status in STATUSES_0016 if status not in UNSENT_0016]


@pytest.mark.integration
@pytest.mark.parametrize(
    "refused",
    [
        *({"status": status, "sent_at": MOMENT} for status in UNSENT_0016),
        *({"status": status, "sent_at": None} for status in SENT),
    ],
    ids=[*(f"{status}-sent" for status in UNSENT_0016), *(f"{status}-unsent" for status in SENT)],
)
def test_only_a_write_sent_has_a_moment_it_was_sent(world, refused):
    url = world["url"]
    where = (world["tenant"], world["integration"], world["webchat"])
    # Every status as it should be goes in.
    for status in STATUSES_0016:
        sent = None if status in UNSENT_0016 else MOMENT
        _add(url, ACTION, action_row(*where, f"invocation-{status}", status=status, sent_at=sent))

    _check_refused(_refused(url, ACTION, action_row(*where, "invocation-refused", **refused)), SENT_CHECK)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kind", "keys"),
    [
        ("whatsapp", {"identity_key_enc": CIPHERTEXT}),
        ("whatsapp", {"identity_key_previous_enc": CIPHERTEXT}),
        ("whatsapp", {"identity_key_enc": CIPHERTEXT, "identity_key_previous_enc": CIPHERTEXT}),
        ("webchat", {"identity_key_previous_enc": CIPHERTEXT}),
    ],
    ids=["whatsapp-current", "whatsapp-previous", "whatsapp-both", "webchat-previous-alone"],
)
def test_only_a_web_chat_channel_has_identity_keys_and_a_previous_one_beside_a_current(world, kind, keys):
    url, tenant, app, bot = world["url"], world["tenant"], world["app"], world["bot"]
    # A web chat channel with none, a current one, or both; a WhatsApp channel with none.
    _add(url, CHANNEL, webchat_row(tenant, bot, "ws_current-key", identity_key_enc=CIPHERTEXT))
    _add(
        url,
        CHANNEL,
        webchat_row(tenant, bot, "ws_both-keys", identity_key_enc=CIPHERTEXT, identity_key_previous_enc=CIPHERTEXT),
    )
    _add(url, CHANNEL, channel_row(tenant, app, "222"))
    row = channel_row(tenant, app, "333") if kind == "whatsapp" else webchat_row(tenant, bot, "ws_refused-key")

    _check_refused(_refused(url, CHANNEL, {**row, **keys}), IDENTITY_CHECK)


# --- the unique keys, at head ---------------------------------------------------------------


def _duplicate(error, key: str) -> None:
    assert error.args[0] == ER_DUP_ENTRY, error
    assert key in str(error)


@pytest.mark.integration
def test_one_integration_of_a_kind_in_a_tenant_and_each_public_id_once(world):
    url, tenant = world["url"], world["tenant"]
    other = _add(url, TENANT, tenant_row("other"))
    # The same kind in another tenant; another kind in the same tenant; a public id differing only in case.
    _add(url, INTEGRATION, integration_row(other, OTHER_PUBLIC_ID))
    _add(url, INTEGRATION, integration_row(tenant, "ig_crm_stone", kind="crm"))
    _add(url, INTEGRATION, integration_row(tenant, PUBLIC_ID.upper(), kind="erp"))

    _duplicate(_refused(url, INTEGRATION, integration_row(tenant, "ig_second_shop")), "uq_integration_tenant_id_kind")
    third = _add(url, TENANT, tenant_row("third"))
    _duplicate(_refused(url, INTEGRATION, integration_row(third, PUBLIC_ID)), "uq_integration_public_id")
    assert len(_select(url, f"SELECT id FROM {INTEGRATION}")) == 4


@pytest.mark.integration
def test_one_key_of_a_version_in_each_direction(world):
    url, integration = world["url"], world["integration"]
    _add(url, KEY, key_row(integration, 1))
    _add(url, KEY, key_row(integration, 1, direction="inbound"))
    _add(url, KEY, key_row(integration, 2, status="next"))

    _duplicate(
        _refused(url, KEY, key_row(integration, 1, status="next")),
        "uq_integration_key_integration_id_direction_key_version",
    )


@pytest.mark.integration
def test_one_row_for_each_capability_of_an_integration(world):
    url, tenant, integration = world["url"], world["tenant"], world["integration"]
    other = _add(url, INTEGRATION, integration_row(tenant, OTHER_PUBLIC_ID, kind="crm"))
    _add(url, CAPABILITY, capability_row(integration))
    _add(url, CAPABILITY, capability_row(other))

    _duplicate(_refused(url, CAPABILITY, capability_row(integration)), "uq_integration_capability_integration_id_name")


@pytest.mark.integration
def test_each_invocation_id_once_and_case_tells_two_apart(world):
    url = world["url"]
    where = (world["tenant"], world["integration"], world["webchat"])
    _add(url, ACTION, action_row(*where))
    _add(url, ACTION, action_row(*where, INVOCATION_ID.upper()))

    _duplicate(_refused(url, ACTION, action_row(*where)), "uq_business_action_invocation_id")
    assert sorted(row[0] for row in _select(url, f"SELECT invocation_id FROM {ACTION}")) == sorted(
        [INVOCATION_ID, INVOCATION_ID.upper()]
    )
