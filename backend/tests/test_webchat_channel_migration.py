"""Migration 0015 against a real MySQL: the channel table takes web chat channels.

Each test builds a database at 0014 and upgrades to 0015 by name rather than to
head, so a later migration does not change what is checked here. Checked
against DESIGN_WEB_CHAT.md section 4.1, D-1 to D-3 and its table of new
columns, and section 13, rule 1: the five Meta columns may be empty, five new
ones are added empty, a web chat channel goes in and its site key is unique,
the channels already there keep every value, and downgrading is refused while a
web chat channel is in the table. What the two CHECKs by kind refuse, one
column at a time, is test_tenancy_db's.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import json
import re

import pymysql
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy.models import META_COLUMNS, WEBCHAT_COLUMNS, WHATSAPP_LINK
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
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    bot_row,
    channel_row,
    empty,
    insert,
    migrate,
    raw,
    tenant_row,
)

TARGET = "0015"
PREVIOUS = "0014"
ER_DUP_ENTRY = 1062
ER_CHECK_CONSTRAINT_DUP_NAME = 3822

TENANT = "tenant"
CHANNEL = "channel"
WEBCHAT = "webchat"
WHATSAPP_CHECK = "ck_channel_whatsapp_fields"
WEBCHAT_CHECK = "ck_channel_webchat_fields"
SITE_KEY_UNIQUE = "uq_channel_site_key"
# Where the channel table is put while a run is made to fail.
ASIDE = "channel_aside"

CLOSED_SLUG = "shut-down"
PHONE_PNID = "100000000000002"
DISABLED_PNID = "100000000000003"
SITE_KEY = "ws_" + "0123456789abcdef01234567"
OTHER_SITE_KEY = "ws_" + "fedcba9876543210fedcba98"
# Information_schema's view of a column: type, nullable, default, extra, collation.
COLUMN_SHAPE = "COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA, COLLATION_NAME"
# Each new column is of the same type as a column the table had (the design's
# table and the task), or but for its length; every one empty, with no default.
NEW_COLUMNS = {
    "site_key": ("waba_id", None),
    "allowed_origins": ("reply_numbers", None),
    "contact_number": ("display_number", None),
    "privacy_url": ("waba_id", "varchar(512)"),
    "site_daily_limit": ("daily_limit", None),
}


def webchat_row(tenant_id: int, bot_id: int, site_key: str = SITE_KEY, **overrides) -> dict:
    """A web chat channel as D-1 to D-3 have it: no Meta column, every new one, one fixed bot."""
    row = {
        "tenant_id": tenant_id,
        "kind": WEBCHAT,
        "site_key": site_key,
        "allowed_origins": json.dumps(["https://www.example.com"]),
        "contact_number": "60123456780",
        "privacy_url": "https://www.example.com/privacy",
        "site_daily_limit": 1000,
        "handover": WHATSAPP_LINK,
        "bot_selection": "single",
        "bot_id": bot_id,
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def _at_0014(url, monkeypatch) -> str:
    """A database at 0014 with a row in the earlier tables, and channels of every handover, one disabled.

    The earlier helpers' tenant and channel follow the default; a closed tenant
    has a channel of the phone app's, and a disabled one of the workbench's
    answering with a bot, with coexistence on.
    """
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    _with_an_assigned_conversation(url)
    [(app,)] = _select(url, "SELECT MIN(id) FROM meta_app")
    conn = raw(url)
    try:
        closed = insert(conn, TENANT, tenant_row(CLOSED_SLUG, status="closed", default_handover="phone_app"))
        bot = insert(conn, "bot", bot_row(closed, "shut-bot"))
        insert(conn, CHANNEL, channel_row(closed, app, PHONE_PNID, waba_id="2000000002", handover="phone_app"))
        insert(
            conn,
            CHANNEL,
            channel_row(
                closed, app, DISABLED_PNID, waba_id="2000000003", handover="workbench", status="disabled",
                bot_id=bot, coexistence=1,
            ),
        )
    finally:
        conn.close()
    return url


def _tenant_and_bot(url) -> tuple[int, int]:
    """The open tenant, and a bot of its own for a web chat channel."""
    [(tenant,)] = _select(url, f"SELECT id FROM {TENANT} WHERE slug <> %s", (CLOSED_SLUG,))
    return tenant, _add(url, "bot", bot_row(tenant, "web-bot"))


def _add(url, table: str, values: dict) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _refused(url, table: str, values: dict) -> tuple[int, str]:
    conn = raw(url)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, table, values)
    finally:
        conn.close()
    return refused.value.args[0], str(refused.value)


def _columns(url, table: str) -> dict[str, tuple]:
    return {
        name: tuple(shape)
        for name, *shape in _select(
            url,
            f"SELECT COLUMN_NAME, {COLUMN_SHAPE} FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION",
            (table,),
        )
    }


def _foreign_keys(url, table: str) -> set[tuple]:
    return set(
        _select(
            url,
            "SELECT k.CONSTRAINT_NAME, k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, r.DELETE_RULE"
            " FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r"
            " ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME"
            " WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME = %s",
            (table,),
        )
    )


def _channel_rows(url, columns: list[str]) -> list[tuple]:
    return _select(url, f"SELECT {', '.join(columns)} FROM {CHANNEL} ORDER BY id")


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0014(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0014():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
def test_every_channel_keeps_its_values_and_the_new_columns_are_empty(before, monkeypatch):
    old_columns = _column_names(before, CHANNEL)
    rows = _channel_rows(before, old_columns)
    shape = _columns(before, CHANNEL)
    assert len(rows) == 3

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _channel_rows(before, old_columns) == rows
    assert _channel_rows(before, list(WEBCHAT_COLUMNS)) == [(None,) * len(WEBCHAT_COLUMNS)] * len(rows)
    after = _columns(before, CHANNEL)
    # The new columns come after every column the table had, in the design's order.
    assert list(after) == [*old_columns, *WEBCHAT_COLUMNS]
    assert list(NEW_COLUMNS) == list(WEBCHAT_COLUMNS)
    # The site key is at most 32 characters, as `waba_id` is.
    assert shape["waba_id"][0] == "varchar(32)"
    for column, (like, type_) in NEW_COLUMNS.items():
        assert after[column] == (type_ or shape[like][0], "YES", None, "", shape[like][4]), column
    for column in old_columns:
        was = shape[column]
        if column in META_COLUMNS:
            # The same type, only empty allowed.
            assert was[1] == "NO" and after[column] == (was[0], "YES", *was[2:]), column
        else:
            assert after[column] == was, column


@pytest.mark.integration
def test_every_other_table_column_index_and_row_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    indexes = _indexes(before, CHANNEL)
    constraints = _constraints(before, CHANNEL)
    foreign_keys = _foreign_keys(before, CHANNEL)

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot)
    others = set(snapshot) - {CHANNEL, VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    # The channel table: one unique key more, two CHECKs more, the same foreign keys.
    assert _indexes(before, CHANNEL) == {**indexes, SITE_KEY_UNIQUE: (True, ["site_key"])}
    assert _constraints(before, CHANNEL) == constraints | {
        (SITE_KEY_UNIQUE, "UNIQUE"),
        (WHATSAPP_CHECK, "CHECK"),
        (WEBCHAT_CHECK, "CHECK"),
    }
    assert _foreign_keys(before, CHANNEL) == foreign_keys
    assert {("fk_channel_meta_app_id", "meta_app_id", "meta_app", "RESTRICT")} <= foreign_keys


@pytest.mark.integration
def test_a_web_chat_channel_goes_in_and_a_whatsapp_channel_as_before(migrated):
    tenant, bot = _tenant_and_bot(migrated)
    [(app,)] = _select(migrated, "SELECT MIN(id) FROM meta_app")

    webchat = _add(migrated, CHANNEL, webchat_row(tenant, bot))
    # The code from before this migration writes a WhatsApp channel the way it did.
    _add(migrated, CHANNEL, channel_row(tenant, app, "100000000000009", waba_id="2000000009"))

    [row] = _select(
        migrated,
        f"SELECT {', '.join(META_COLUMNS)}, handover, site_daily_limit FROM {CHANNEL} WHERE id = %s",
        (webchat,),
    )
    assert row == (None,) * len(META_COLUMNS) + (WHATSAPP_LINK, 1000)


@pytest.mark.integration
def test_no_two_web_chat_channels_share_a_site_key_and_none_shares_a_missing_number(migrated):
    tenant, bot = _tenant_and_bot(migrated)
    _add(migrated, CHANNEL, webchat_row(tenant, bot))
    # A second web chat channel: no phone_number_id either, which the unique key lets through.
    _add(migrated, CHANNEL, webchat_row(tenant, bot, OTHER_SITE_KEY))
    [(empty_numbers,)] = _select(migrated, f"SELECT COUNT(*) FROM {CHANNEL} WHERE phone_number_id IS NULL")
    assert empty_numbers == 2

    [(other,)] = _select(migrated, f"SELECT id FROM {TENANT} WHERE slug = %s", (CLOSED_SLUG,))
    other_bot = _add(migrated, "bot", bot_row(other, "other-web"))
    code, words = _refused(migrated, CHANNEL, webchat_row(other, other_bot, SITE_KEY))

    assert code == ER_DUP_ENTRY and SITE_KEY_UNIQUE in words


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
def test_run_again_once_done_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _snapshot(migrated)
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _snapshot(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


def _one_run(mysql_url, monkeypatch) -> dict:
    url = _at_0014(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return _snapshot(url)


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    expected = _one_run(mysql_url, monkeypatch)
    url = _at_0014(mysql_url, monkeypatch)
    # With the table elsewhere, the ALTER fails and nothing is changed.
    _execute(url, f"RENAME TABLE {CHANNEL} TO {ASIDE}")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "WebchatMigrationError"
    assert re.fullmatch(
        rf"migration 0015 failed at make {CHANNEL} take {WEBCHAT} channels: \w+, MySQL error {ER_NO_SUCH_TABLE}",
        str(error),
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, f"RENAME TABLE {ASIDE} TO {CHANNEL}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


@pytest.mark.integration
def test_the_alter_is_all_or_nothing(mysql_url, monkeypatch):
    expected = _one_run(mysql_url, monkeypatch)
    url = _at_0014(mysql_url, monkeypatch)
    channel = _structure(url, [CHANNEL])
    # CHECK names are one namespace per database: the last clause of the ALTER cannot be added.
    # Not on `id`: MySQL lets no CHECK name an AUTO_INCREMENT column.
    _execute(url, f"ALTER TABLE {TENANT} ADD CONSTRAINT {WEBCHAT_CHECK} CHECK (slug <> '')")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "WebchatMigrationError"
    assert re.fullmatch(
        rf"migration 0015 failed at make {CHANNEL} take {WEBCHAT} channels: \w+, MySQL error {ER_CHECK_CONSTRAINT_DUP_NAME}",
        str(error),
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    # No column, key or CHECK of it was made.
    assert _structure(url, [CHANNEL]) == channel
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, f"ALTER TABLE {TENANT} DROP CHECK {WEBCHAT_CHECK}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- downgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("statuses", [("active",), ("disabled",), ("active", "disabled")])
def test_downgrading_is_refused_while_a_web_chat_channel_is_there(migrated, monkeypatch, statuses):
    tenant, bot = _tenant_and_bot(migrated)
    keys = (SITE_KEY, OTHER_SITE_KEY)
    channels = [
        _add(migrated, CHANNEL, webchat_row(tenant, bot, keys[n], status=status)) for n, status in enumerate(statuses)
    ]
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "WebchatDowngradeRefused"
    assert error.__cause__ is None
    assert _snapshot(migrated) == snapshot
    assert _version(migrated) == [(TARGET,)]
    assert str(error) == (
        f"migration 0015 will not downgrade, and changed nothing: {WEBCHAT} channel id(s) "
        + ", ".join(f"{channel} (tenant id {tenant})" for channel in channels)
        + " are still there, and the table before has no place for them"
    )
    # The deployment log is public: nothing of a tenant or a channel but ids.
    private = _select(migrated, f"SELECT slug, name FROM {TENANT}") + _select(
        migrated, f"SELECT site_key, contact_number, privacy_url FROM {CHANNEL} WHERE kind = %s", (WEBCHAT,)
    )
    for value in {value for row in private for value in row}:
        assert value not in str(error), value


@pytest.mark.integration
def test_downgrading_without_one_gives_0014_back_and_upgrading_again_0015(before, monkeypatch):
    at_0014 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0015 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0014

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0015


@pytest.mark.integration
def test_a_downgrade_run_again_once_done_ends_where_one_run_does(before, monkeypatch):
    at_0014 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0014
