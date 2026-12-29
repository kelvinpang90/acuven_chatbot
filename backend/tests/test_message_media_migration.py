"""Migration 0012 against a real MySQL: where each message's original is kept.

Each test builds a database at 0011 and upgrades to 0012 by name rather than to
head, so a later migration does not change what is checked here. The table is
read from information_schema, column by column, against DESIGN_FULL_RECORD.md
section 4.1's `message_media` and the first point after it. It has no model,
so the CHECKs are shown to refuse here rather than in tests/test_tenancy_db.py.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import re

import pymysql
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from tests.test_assignment_columns_migration import _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_migrations import (
    BACKEND,
    MEDIA_TABLE,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    _tables,
    channel_row,
    empty,
    insert,
    meta_app_row,
    migrate,
    raw,
    tenant_row,
)
from tests.test_tool_calls_created_migration import _with_audit_rows

TARGET = "0012"
PREVIOUS = "0011"
ER_DUP_ENTRY = 1062
ER_ROW_IS_REFERENCED_2 = 1451
ER_FK_CANNOT_OPEN_PARENT = 1824
ER_CHECK_CONSTRAINT_VIOLATED = 3819

MEDIA = MEDIA_TABLE
MESSAGES = "chat_messages"
# Where the messages are put while a run is made to fail.
ASIDE = "chat_messages_aside"
CUSTOMER = "60100000001"

ID = ["bigint unsigned", "NO", None, "", None, None]
MOMENT_COLUMN = ["datetime(3)", "NO", None, "", None, None]
NULL_MOMENT = ["datetime(3)", "YES", None, "", None, None]
# Type, nullable, default, extra, character set, collation; in the table's order.
COLUMNS = {
    "id": ["bigint unsigned", "NO", None, "auto_increment", None, None],
    "tenant_id": ID,
    "channel_id": ID,
    "chat_message_id": ID,
    "kind": ["varchar(16)", "NO", None, "", "utf8mb4", "utf8mb4_unicode_ci"],
    "mime_type": ["varchar(127)", "NO", None, "", "utf8mb4", "utf8mb4_unicode_ci"],
    "filename": ["varchar(255)", "YES", None, "", "utf8mb4", "utf8mb4_unicode_ci"],
    "bytes": ["bigint unsigned", "YES", None, "", None, None],
    "storage_name": ["varchar(64)", "NO", None, "", "ascii", "ascii_bin"],
    "meta_media_id": ["varchar(255)", "NO", None, "", "ascii", "ascii_bin"],
    "status": ["varchar(16)", "NO", None, "", "utf8mb4", "utf8mb4_unicode_ci"],
    "attempts": ["int unsigned", "NO", "0", "", None, None],
    "next_try_at": NULL_MOMENT,
    "created_at": MOMENT_COLUMN,
    "stored_at": NULL_MOMENT,
}
# name -> (unique, columns). No index of MySQL's own making for a foreign key.
INDEXES = {
    "PRIMARY": (True, ["id"]),
    f"uq_{MEDIA}_chat_message_id": (True, ["chat_message_id"]),
    f"uq_{MEDIA}_storage_name": (True, ["storage_name"]),
    f"idx_{MEDIA}_status_next_try_at": (False, ["status", "next_try_at"]),
    f"idx_{MEDIA}_status_created_at": (False, ["status", "created_at"]),
    f"idx_{MEDIA}_tenant_id": (False, ["tenant_id"]),
    f"idx_{MEDIA}_channel_id": (False, ["channel_id"]),
}
# column -> (target, on delete).
FOREIGN_KEYS = {
    "tenant_id": ("tenant", "RESTRICT"),
    "channel_id": ("channel", "RESTRICT"),
    "chat_message_id": (MESSAGES, "CASCADE"),
}
CHECKS = {f"ck_{MEDIA}_kind", f"ck_{MEDIA}_status"}


def _at_0011(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _message(conn, tenant: int, channel: int, content: str = "[image]") -> int:
    return insert(
        conn,
        MESSAGES,
        {"conversation_id": "00000000-0000-4000-8000-000000000001", "key_id": f"whatsapp:{CUSTOMER}",
         "tenant_id": tenant, "channel_id": channel, "customer_ref": CUSTOMER, "channel": "whatsapp",
         "bot_id": "retail", "role": "user", "content": content, "source": "image", "created_at": MOMENT},
    )


def media_row(tenant: int, channel: int, message: int, storage_name: str = "a1b2c3", **overrides) -> dict:
    """A photo just registered, not yet fetched: the attempts left at their default."""
    row = {
        "tenant_id": tenant,
        "channel_id": channel,
        "chat_message_id": message,
        "kind": "image",
        "mime_type": "image/jpeg",
        "storage_name": storage_name,
        "meta_media_id": "1234567890",
        "status": "pending",
        "next_try_at": MOMENT,
        "created_at": MOMENT,
    }
    return {**row, **overrides}


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0011(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


@pytest.fixture
def world(migrated) -> dict[str, int]:
    """A tenant with a channel and two messages; and a tenant and a channel nothing else points at."""
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        channel = insert(conn, "channel", channel_row(tenant, app, "111"))
        return {
            "tenant": tenant,
            "channel": channel,
            "message": _message(conn, tenant, channel),
            "other_message": _message(conn, tenant, channel, "[document]"),
            "lonely_tenant": insert(conn, "tenant", tenant_row("lonely")),
            "lonely_channel": insert(conn, "channel", channel_row(tenant, app, "222", waba_id="2000000002")),
        }
    finally:
        conn.close()


def _insert(url, row: dict) -> int:
    conn = raw(url)
    try:
        return insert(conn, MEDIA, row)
    finally:
        conn.close()


def _refused(url, row: dict) -> pymysql.err.MySQLError:
    conn = raw(url)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, MEDIA, row)
    finally:
        conn.close()
    return refused.value


# --- the table ------------------------------------------------------------------------------


def test_the_migration_follows_0011():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.integration
def test_an_empty_database_is_upgraded_to_it(mysql_url, monkeypatch):
    url = empty(mysql_url)

    migrate(monkeypatch, url, "demo", target=TARGET, real=True)

    assert MEDIA in _tables(url)
    assert _version(url) == [(TARGET,)]


@pytest.mark.integration
def test_the_columns(migrated):
    columns = _select(
        migrated,
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA, CHARACTER_SET_NAME, COLLATION_NAME"
        " FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s"
        " ORDER BY ORDINAL_POSITION",
        (MEDIA,),
    )

    assert [(name, rest) for name, *rest in columns] == list(COLUMNS.items())


@pytest.mark.integration
def test_the_keys_and_indexes(migrated):
    assert _indexes(migrated, MEDIA) == INDEXES


@pytest.mark.integration
def test_the_foreign_keys(migrated):
    keys = _select(
        migrated,
        "SELECT k.CONSTRAINT_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, r.DELETE_RULE"
        " FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r"
        " ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME"
        " WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME = %s",
        (MEDIA,),
    )

    assert set(keys) == {
        (f"fk_{MEDIA}_{column}", column, target, "id", rule) for column, (target, rule) in FOREIGN_KEYS.items()
    }


@pytest.mark.integration
def test_the_checks_and_the_table_options(migrated):
    checks = _select(
        migrated,
        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND CONSTRAINT_TYPE = 'CHECK'",
        (MEDIA,),
    )
    [(engine, collation)] = _select(
        migrated,
        "SELECT ENGINE, TABLE_COLLATION FROM information_schema.TABLES"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (MEDIA,),
    )

    assert {row[0] for row in checks} == CHECKS
    assert (engine, collation) == ("InnoDB", "utf8mb4_unicode_ci")


@pytest.mark.integration
def test_a_new_row_has_had_no_attempt_and_nothing_stored(migrated, world):
    _insert(migrated, media_row(world["tenant"], world["channel"], world["message"]))

    assert _select(migrated, f"SELECT attempts, filename, bytes, stored_at FROM {MEDIA}") == [(0, None, None, None)]


# --- what is refused ------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize(
    ("column", "value"),
    [("kind", "location"), ("kind", ""), ("status", "deleted"), ("status", "")],
)
def test_a_value_outside_the_list_is_refused(migrated, world, column, value):
    refused = _refused(migrated, media_row(world["tenant"], world["channel"], world["message"], **{column: value}))

    assert refused.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert f"ck_{MEDIA}_{column}" in str(refused)
    assert _select(migrated, f"SELECT COUNT(*) FROM {MEDIA}") == [(0,)]


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["image", "video", "audio", "document", "sticker"])
def test_every_kind_goes_in(migrated, world, kind):
    _insert(migrated, media_row(world["tenant"], world["channel"], world["message"], kind=kind))


@pytest.mark.integration
@pytest.mark.parametrize("status", ["pending", "stored", "failed", "too_large", "expired"])
def test_every_status_goes_in(migrated, world, status):
    _insert(migrated, media_row(world["tenant"], world["channel"], world["message"], status=status))


@pytest.mark.integration
def test_a_message_has_one_row(migrated, world):
    _insert(migrated, media_row(world["tenant"], world["channel"], world["message"], "first"))

    refused = _refused(migrated, media_row(world["tenant"], world["channel"], world["message"], "second"))

    assert refused.args[0] == ER_DUP_ENTRY
    assert f"uq_{MEDIA}_chat_message_id" in str(refused)


@pytest.mark.integration
def test_a_storage_name_is_taken_once(migrated, world):
    _insert(migrated, media_row(world["tenant"], world["channel"], world["message"], "same"))

    refused = _refused(migrated, media_row(world["tenant"], world["channel"], world["other_message"], "same"))

    assert refused.args[0] == ER_DUP_ENTRY
    assert f"uq_{MEDIA}_storage_name" in str(refused)


@pytest.mark.integration
def test_names_apart_only_in_case_are_two(migrated, world):
    tenant, channel = world["tenant"], world["channel"]
    _insert(migrated, media_row(tenant, channel, world["message"], "aBc123", meta_media_id="MediaX"))
    _insert(migrated, media_row(tenant, channel, world["other_message"], "abc123", meta_media_id="mediax"))

    assert _select(migrated, f"SELECT storage_name, meta_media_id FROM {MEDIA} ORDER BY id") == [
        ("aBc123", "MediaX"),
        ("abc123", "mediax"),
    ]
    assert _select(migrated, f"SELECT chat_message_id FROM {MEDIA} WHERE storage_name = 'abc123'") == [
        (world["other_message"],)
    ]
    assert _select(migrated, f"SELECT chat_message_id FROM {MEDIA} WHERE meta_media_id = 'MediaX'") == [
        (world["message"],)
    ]


# --- deleting -------------------------------------------------------------------------------


@pytest.mark.integration
def test_deleting_a_message_deletes_its_row_and_nothing_else(migrated, world):
    tenant, channel = world["tenant"], world["channel"]
    _insert(migrated, media_row(tenant, channel, world["message"], "first"))
    kept = _insert(migrated, media_row(tenant, channel, world["other_message"], "second"))

    _execute(migrated, f"DELETE FROM {MESSAGES} WHERE id = {world['message']}")

    assert _select(migrated, f"SELECT id, chat_message_id, storage_name FROM {MEDIA}") == [
        (kept, world["other_message"], "second")
    ]
    assert _select(migrated, f"SELECT id FROM {MESSAGES}") == [(world["other_message"],)]
    assert _select(migrated, "SELECT COUNT(*) FROM channel") == [(2,)]
    assert _select(migrated, "SELECT COUNT(*) FROM tenant") == [(2,)]


@pytest.mark.integration
@pytest.mark.parametrize(("table", "owner"), [("channel", "lonely_channel"), ("tenant", "lonely_tenant")])
def test_a_channel_or_tenant_a_row_points_at_cannot_be_deleted(migrated, world, table, owner):
    # Only this row points at the lonely tenant and channel.
    _insert(migrated, media_row(world["lonely_tenant"], world["lonely_channel"], world["message"]))
    conn = raw(migrated)
    try:
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute(f"DELETE FROM {table} WHERE id = %s", (world[owner],))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    assert f"fk_{MEDIA}_{table}_id" in str(refused.value)
    assert _select(migrated, f"SELECT COUNT(*) FROM {table} WHERE id = %s", (world[owner],)) == [(1,)]


# --- the rows from before 0012 --------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_with_messages_leaves_every_row_as_it_was_and_again_changes_nothing(mysql_url, monkeypatch):
    url = _at_0011(mysql_url, monkeypatch)
    _with_audit_rows(url)
    before = _snapshot(url)
    assert before[MESSAGES][1], "there should be messages"
    earlier = set(before) - {VERSION_TABLE}

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before) | {MEDIA}
    assert {table: after[table] for table in earlier} == {table: before[table] for table in earlier}
    assert after[MEDIA][1] == []
    assert after[VERSION_TABLE][1] == [(TARGET,)]

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == after


# --- downgrading ----------------------------------------------------------------------------


@pytest.mark.integration
def test_downgrading_drops_only_the_table_and_upgrading_brings_it_back(mysql_url, monkeypatch):
    url = _at_0011(mysql_url, monkeypatch)
    _with_audit_rows(url)
    before = _snapshot(url)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)
    # The row goes with the table.
    [(tenant, channel, message)] = _select(
        url,
        f"SELECT tenant_id, channel_id, id FROM {MESSAGES}"
        f" WHERE key_id = 'whatsapp:{CUSTOMER}' AND channel_id IS NOT NULL ORDER BY id LIMIT 1",
    )
    _insert(url, media_row(tenant, channel, message))

    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- running again, and failing part way ----------------------------------------------------


@pytest.mark.integration
def test_run_again_with_the_table_there_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated)
    # Stopped after building the table, before the version moved.
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    url = _at_0011(mysql_url, monkeypatch)
    # With the messages elsewhere, the foreign key to them cannot be made.
    _execute(url, f"RENAME TABLE {MESSAGES} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "MessageMediaMigrationError"
    assert re.fullmatch(
        rf"migration 0012 failed at create table {MEDIA}: \w+, MySQL error {ER_FK_CANNOT_OPEN_PARENT}",
        str(error),
    ), str(error)
    # Raised `from None`: the driver's words, the table's name among them, are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__
    assert ASIDE not in str(error) and MESSAGES not in str(error) and url not in str(error)
    assert _version(url) == [(PREVIOUS,)]
    assert MEDIA not in _tables(url)

    _execute(url, f"RENAME TABLE {ASIDE} TO {MESSAGES}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _version(url) == [(TARGET,)]
    assert _indexes(url, MEDIA) == INDEXES
