"""The migrations against a real MySQL: SCHEMA_PHASE0.md section 4.2, examples 1 to 7.

Each test starts from a database with no tables at all and drives Alembic the
way a deployment does -- the same alembic.ini, MYSQL_URL and CHATBOT_ENV from
the environment -- only in-process. Structures are compared as SHOW CREATE TABLE
prints them, which is what the design asks for and what a person would check.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import json
import os
import re
import runpy
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pymysql
import pytest
from alembic import command
from alembic.config import Config

from app.services import audit
from app.services.mysql_url import connect, dsn
from app.tenancy.db import InstanceError

pytestmark = pytest.mark.integration

BACKEND = Path(__file__).resolve().parents[1]
AUDIT_TABLES = ("chat_messages", "tool_calls", "model_usage")
# What migration 0003 adds to each audit table.
OWNER_COLUMNS = ("tenant_id", "channel_id", "customer_ref")
# What migration 0007 adds to an audit table (`chat_messages`).
SENDER_COLUMNS = ("agent_account_id",)
HEAD = "0020"
TENANCY_TABLES = ("chatbot_instance", "tenant", "meta_app", "bot", "channel", "config_change")
# Migration 0004's.
CONVERSATION_TABLE = "customer_conversation"
# Migration 0005's.
WORKBENCH_TABLES = ("workbench_account", "workbench_session", "workbench_login_attempt", "workbench_notice")
# Migration 0006's, in the order it builds them.
ASSIGNMENT_TABLES = (
    "agent_group",
    "agent_group_member",
    "conversation_category",
    "assignment_settings",
    "assignment_event",
    "agent_outbound",
    "channel_template",
)
# Migration 0012's, which no model describes.
MEDIA_TABLE = "message_media"
# Migration 0016's, in the order it builds them.
BUSINESS_TABLES = ("integration", "integration_key", "integration_capability", "business_action")
# Migration 0017's.
ACCEPTANCE_TABLE = "integration_acceptance"
# Migration 0019's, in the order it builds them.
CONTENT_TABLES = ("bot_content", "bot_content_version", "content_upload")
# Migration 0020's.
CONTACT_TABLE = "action_contact"
VERSION_TABLE = "alembic_version"
MOMENT = "2026-12-06 10:00:00.000"
# Twelve hours on: when a session that began at MOMENT ends.
LATER = "2026-12-06 22:00:00.000"


# Shared with test_tenancy_db.py, which imports these helpers (not fixtures).


def raw(url):
    return connect(dsn(url, feature="the migration tests"))


def empty(url) -> str:
    """Drop every table in the test database, whoever made it.

    For a test that starts from no tables or from an older version. One that
    starts at head takes `at_head`, which is much quicker.
    """
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            tables = [row[0] for row in cursor.fetchall()]
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            if tables:
                cursor.execute("DROP TABLE " + ", ".join(f"`{table}`" for table in tables))
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
    finally:
        conn.close()
    return url


# What upgrading an empty database made, by CHATBOT_ENV and target: each table's
# CREATE TABLE, and the rows of those that have any -- tables and rows only, so a
# migration that adds a trigger or a routine has to have it recorded here too,
# and looked for in `_clear`. Filled by this process's first such upgrade.
_MADE: dict[tuple[str, str], tuple[list[str], dict[str, list[tuple]]]] = {}


def _statement(structure: str) -> str:
    """A CREATE TABLE as printed, as the statement that makes the same table again.

    Without the counter; and a column takes its table's collation, as in the
    migrations: written out, MySQL would print the column with a CHARACTER SET
    it did not have.
    """
    return re.sub(r" AUTO_INCREMENT=\d+", "", structure).replace(" COLLATE utf8mb4_unicode_ci", "")


def _recorded(url) -> tuple[list[str], dict[str, list[tuple]]]:
    snapshot = _snapshot(url)
    return (
        [_statement(structure) for structure, _ in snapshot.values()],
        {table: rows for table, (_, rows) in snapshot.items() if rows},
    )


def _replay(url, structures: list[str], rows_of: dict[str, list[tuple]]) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            # The tables come in name order, not a foreign key's target first.
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            for structure in structures:
                cursor.execute(structure)
            for table, rows in rows_of.items():
                marks = ", ".join(["%s"] * len(rows[0]))
                cursor.executemany(f"INSERT INTO `{table}` VALUES ({marks})", rows)
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
    finally:
        conn.close()


def migrate(monkeypatch, url, env, action="upgrade", target="head", *, real=False) -> None:
    """`alembic upgrade head` (or `action target`) as a deployment runs it.

    `env` None runs it with CHATBOT_ENV unset, which conftest has set for the
    whole suite. Logging is left alone: this is the suite's process, and
    fileConfig would replace the root logger's handlers under every later test.

    An empty database is brought to a target by the migrations only once per
    process and instance; after that the tables and rows they made are written
    back directly. `real` runs the migrations whatever was recorded, for the
    tests about them. A test that only needs a database at head takes `at_head`.
    """
    monkeypatch.setenv("MYSQL_URL", url)
    if env is None:
        monkeypatch.delenv("CHATBOT_ENV", raising=False)
    else:
        monkeypatch.setenv("CHATBOT_ENV", env)
    from_empty = not real and env is not None and action == "upgrade" and not _tables(url)
    if from_empty and (env, target) in _MADE:
        _replay(url, *_MADE[env, target])
        return
    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["configure_logger"] = False
    getattr(command, action)(config, target)
    if from_empty:
        _MADE[env, target] = _recorded(url)


def _clear(url, structures: list[str]) -> bool:
    """Remove every row and restart every counter, if the tables are exactly `structures`.

    False, and nothing touched, if a test left any table missing, added or altered.
    """
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            found = {}
            for (table,) in cursor.fetchall():
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = cursor.fetchone()[1]
            if [_statement(structure) for structure in found.values()] != structures:
                return False
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            for table, structure in found.items():
                cursor.execute(f"DELETE FROM `{table}`")
                if " AUTO_INCREMENT=" in structure:
                    cursor.execute(f"ALTER TABLE `{table}` AUTO_INCREMENT = 1")
            return True
    finally:
        conn.close()


def at_head(monkeypatch, url, env) -> None:
    """The database as `empty` and then `migrate` to head leave it, for a test that starts there.

    The tables the test before left are kept when they are head's to the letter,
    and only their rows are replaced: making every table again for each test was
    more than half of the integration job. Otherwise it is `empty` and `migrate`.
    """
    made = _MADE.get((env, "head"))
    if made is None or not _clear(url, made[0]):
        empty(url)
        migrate(monkeypatch, url, env)
        return
    monkeypatch.setenv("MYSQL_URL", url)
    monkeypatch.setenv("CHATBOT_ENV", env)
    _replay(url, [], made[1])


def insert(conn, table: str, values: dict) -> int:
    columns = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    with conn.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values())
        )
        return cursor.lastrowid


def tenant_row(slug: str, **overrides) -> dict:
    row = {
        "slug": slug,
        "name": f"Tenant {slug}",
        "kind": "customer",
        "default_handover": "workbench",
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def meta_app_row(app_id: str = "1000000001", **overrides) -> dict:
    # Stand-in bytes: the columns only ever hold CHAT-008's ciphertext.
    row = {
        "app_id": app_id,
        "name": "Acuven",
        "app_secret_enc": b"\x00not-a-ciphertext",
        "verify_token_enc": b"\x00not-a-ciphertext",
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def bot_row(tenant_id: int, bot_key: str = "retail", **overrides) -> dict:
    row = {
        "tenant_id": tenant_id,
        "bot_key": bot_key,
        "config": json.dumps({"id": bot_key}),
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def channel_row(tenant_id: int, meta_app_id: int, phone_number_id: str, **overrides) -> dict:
    row = {
        "tenant_id": tenant_id,
        "kind": "whatsapp",
        "meta_app_id": meta_app_id,
        "phone_number_id": phone_number_id,
        "waba_id": "2000000001",
        "display_number": "60123456789",
        "business_token_enc": b"\x00not-a-ciphertext",
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def conversation_row(tenant_id: int, channel_id: int, customer_ref: str = "60100000001", **overrides) -> dict:
    """A conversation with the AI, as nothing has yet happened to it."""
    row = {
        "tenant_id": tenant_id,
        "channel_id": channel_id,
        "customer_ref": customer_ref,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def account_row(tenant_id: int, username: str = "alice", **overrides) -> dict:
    """A colleague's account, not Acuven staff's, away, with a password of its own."""
    row = {
        "tenant_id": tenant_id,
        "username": username,
        # Stand-in text: the column only ever holds a scrypt digest.
        "password_hash": "scrypt$not-a-digest",
        "role": "agent",
        "created_at": MOMENT,
        "password_updated_at": MOMENT,
    }
    return {**row, **overrides}


def session_row(tenant_id: int, account_id: int, token_hash: str = "a" * 64, **overrides) -> dict:
    row = {
        "tenant_id": tenant_id,
        "account_id": account_id,
        "token_hash": token_hash,
        "created_at": MOMENT,
        "expires_at": LATER,
    }
    return {**row, **overrides}


def login_attempt_row(**overrides) -> dict:
    """An attempt that named no tenant or account it could be told apart by."""
    row = {
        "occurred_at": MOMENT,
        "throttle_key": "c" * 64,
        "source_key": "d" * 64,
        "outcome": "unknown_user",
    }
    return {**row, **overrides}


def notice_row(tenant_id: int, account_id: int, **overrides) -> dict:
    row = {
        "tenant_id": tenant_id,
        "account_id": account_id,
        "kind": "account_changed",
        "created_at": MOMENT,
    }
    return {**row, **overrides}


def group_row(tenant_id: int, name: str = "Sales", **overrides) -> dict:
    row = {"tenant_id": tenant_id, "name": name, "created_at": MOMENT}
    return {**row, **overrides}


def member_row(group_id: int, account_id: int, **overrides) -> dict:
    row = {"group_id": group_id, "account_id": account_id, "created_at": MOMENT}
    return {**row, **overrides}


def category_row(tenant_id: int, group_id: int, name: str = "Orders", **overrides) -> dict:
    row = {"tenant_id": tenant_id, "name": name, "group_id": group_id, "position": 1}
    return {**row, **overrides}


def settings_row(tenant_id: int, **overrides) -> dict:
    """A tenant's settings, every one at its default."""
    row = {"tenant_id": tenant_id, "updated_at": MOMENT}
    return {**row, **overrides}


def event_row(tenant_id: int, conversation_id: int, **overrides) -> dict:
    """The first round of a conversation, begun by the customer."""
    row = {
        "tenant_id": tenant_id,
        "customer_conversation_id": conversation_id,
        "round_no": 1,
        "kind": "round_started",
        "actor_kind": "system",
        "created_at": MOMENT,
    }
    return {**row, **overrides}


def outbound_row(tenant_id: int, conversation_id: int, account_id: int, key: str = "k-1", **overrides) -> dict:
    row = {
        "tenant_id": tenant_id,
        "customer_conversation_id": conversation_id,
        "account_id": account_id,
        "idempotency_key": key,
        "body": "Hello, this is Alice.",
        "round_no": 1,
        "created_at": MOMENT,
    }
    return {**row, **overrides}


def template_row(channel_id: int, name: str = "agent_followup", purpose: str = "agent_reply", **overrides) -> dict:
    row = {
        "channel_id": channel_id,
        "purpose": purpose,
        "name": name,
        "language": "en",
        "body": "Hello {{1}}, we are following up.",
        "slot_count": 1,
    }
    return {**row, **overrides}


# This module's own.


@pytest.fixture
def database(mysql_url):
    return empty(mysql_url)


def _tables(url) -> set[str]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            return {row[0] for row in cursor.fetchall()}
    finally:
        conn.close()


def _structure(url, tables=None) -> dict[str, str]:
    """SHOW CREATE TABLE of each table, without the AUTO_INCREMENT counter."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            if tables is None:
                cursor.execute("SHOW TABLES")
                tables = [row[0] for row in cursor.fetchall()]
            found = {}
            for table in tables:
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                found[table] = re.sub(r" AUTO_INCREMENT=\d+", "", cursor.fetchone()[1])
            return found
    finally:
        conn.close()


def _snapshot(url) -> dict[str, tuple[str, list]]:
    """Every table's structure and every row in it: what "the database is unchanged" means."""
    structure = _structure(url)
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            rows = {}
            for table in structure:
                cursor.execute(f"SELECT * FROM `{table}` ORDER BY 1")
                rows[table] = list(cursor.fetchall())
    finally:
        conn.close()
    return {table: (structure[table], rows[table]) for table in structure}


def _rows(url, table: str) -> list[tuple]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT * FROM `{table}` ORDER BY 1")
            return list(cursor.fetchall())
    finally:
        conn.close()


def _rows_before_0003(url, table: str) -> list[tuple]:
    """Every row of an audit table, in the columns it had before migration 0003 (and 0007)."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT * FROM `{table}` ORDER BY 1")
            names = [column[0] for column in cursor.description]
            kept = [i for i, name in enumerate(names) if name not in (*OWNER_COLUMNS, *SENDER_COLUMNS)]
            return [tuple(row[i] for i in kept) for row in cursor.fetchall()]
    finally:
        conn.close()


def _baseline_tables(url) -> None:
    """The audit tables as the running app made them before 006: 0001's frozen statements, run by hand."""
    schema = runpy.run_path(str(BACKEND / "migrations" / "versions" / "0001_baseline.py"))["SCHEMA"]
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            for statement in schema:
                cursor.execute(statement)
    finally:
        conn.close()


def _demo_database_today(url) -> None:
    """The Demo database as it is before 006: the audit log made the tables, and wrote to them.

    Written with the INSERTs of that time, which name none of 0003's columns.
    """
    _baseline_tables(url)
    conversation_id = audit.new_conversation_id()
    head = {"conversation_id": conversation_id, "key_id": "whatsapp:60100000001"}
    conn = raw(url)
    try:
        message_id = insert(
            conn,
            "chat_messages",
            {**head, "channel": audit.WHATSAPP, "bot_id": "retail", "role": "user",
             "content": "Ada stok? 有货吗", "source": audit.TEXT, "created_at": MOMENT},
        )
        insert(
            conn,
            "chat_messages",
            {**head, "channel": audit.WHATSAPP, "bot_id": "retail", "role": "assistant",
             "content": "Ada, 12 unit.", "source": audit.TEXT, "created_at": MOMENT},
        )
        insert(
            conn,
            "tool_calls",
            {**head, "message_id": message_id, "tool": "erp.stock", "tool_use_id": "toolu_01",
             "input": json.dumps({"sku": "EB-01"}), "output": "12 in stock", "duration_ms": 42,
             "status": "ok", "created_at": MOMENT},
        )
        insert(
            conn,
            "model_usage",
            {**head, "message_id": message_id, "bot_id": "retail", "model": "claude-sonnet-5-5",
             "input_tokens": 1200, "output_tokens": 80, "cache_write_tokens": 0,
             "cache_read_tokens": 900, "cost_myr": 0.012345, "created_at": MOMENT},
        )
    finally:
        conn.close()
    for table in AUDIT_TABLES:
        assert _rows(url, table), f"{table} should have rows"


@pytest.fixture
def example_1(database, monkeypatch):
    """Example 1's result: today's Demo database, upgraded as demo."""
    _demo_database_today(database)
    migrate(monkeypatch, database, "demo")
    return database


@pytest.fixture
def example_2(database, monkeypatch):
    """Example 2's result: an empty database, upgraded as production."""
    migrate(monkeypatch, database, "production", real=True)
    return database


def test_example_1_the_demo_database_keeps_every_audit_row(database, monkeypatch):
    _demo_database_today(database)
    before = _snapshot(database)
    assert set(before) == set(AUDIT_TABLES)
    rows_before = {table: _rows_before_0003(database, table) for table in AUDIT_TABLES}

    migrate(monkeypatch, database, "demo")

    after = _snapshot(database)
    for table in AUDIT_TABLES:
        assert _rows_before_0003(database, table) == rows_before[table], f"{table} changed"
        # A database with no industry demo tenant yet: each row's customer, and no channel.
        conn = raw(database)
        try:
            with conn.cursor() as cursor:
                cursor.execute(f"SELECT tenant_id, channel_id, customer_ref FROM {table}")
                assert set(cursor.fetchall()) == {(None, None, "whatsapp:60100000001")}, table
        finally:
            conn.close()
    assert after[VERSION_TABLE][1] == [(HEAD,)]
    assert [(row[0], row[1]) for row in after["chatbot_instance"][1]] == [(1, "demo")]
    for table in (
        *TENANCY_TABLES, CONVERSATION_TABLE, *WORKBENCH_TABLES, *ASSIGNMENT_TABLES, MEDIA_TABLE, *BUSINESS_TABLES,
        ACCEPTANCE_TABLE, *CONTENT_TABLES, CONTACT_TABLE,
    ):
        if table != "chatbot_instance":
            assert after[table][1] == [], f"{table} should be empty"


def test_example_2_an_empty_database_gets_every_table(database, monkeypatch):
    started = datetime.now() - timedelta(seconds=1)
    migrate(monkeypatch, database, "production", real=True)
    finished = datetime.now()

    assert _tables(database) == {
        *AUDIT_TABLES, *TENANCY_TABLES, CONVERSATION_TABLE, *WORKBENCH_TABLES, *ASSIGNMENT_TABLES,
        MEDIA_TABLE, *BUSINESS_TABLES, ACCEPTANCE_TABLE, *CONTENT_TABLES, CONTACT_TABLE, VERSION_TABLE,
    }
    [(singleton, env, created_at, daily_cleanup_on)] = _rows(database, "chatbot_instance")
    assert (singleton, env, daily_cleanup_on) == (1, "production", None)
    # The migrating process's local time, to the millisecond, as the audit rows are.
    assert started <= created_at <= finished
    assert created_at.microsecond % 1000 == 0
    for table, structure in _structure(database, AUDIT_TABLES).items():
        for column in OWNER_COLUMNS:
            assert f"`{column}`" in structure, (table, column)


@pytest.mark.parametrize("target", [*(f"{n:04}" for n in range(1, int(HEAD))), "head"])
def test_a_replayed_upgrade_is_what_the_migrations_make(database, monkeypatch, target):
    migrate(monkeypatch, database, "demo", target=target, real=True)
    made = _snapshot(database)
    monkeypatch.setitem(_MADE, ("demo", target), _recorded(database))

    empty(database)
    with _no_migrations(monkeypatch):
        migrate(monkeypatch, database, "demo", target=target)

    assert _snapshot(database) == made


@contextmanager
def _no_migrations(monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(command, "upgrade", lambda *args: pytest.fail("ran the migrations"))
        yield


def _printed(url) -> dict[str, str]:
    """SHOW CREATE TABLE of each table, its AUTO_INCREMENT counter included."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            printed = {}
            for table in _tables(url):
                cursor.execute(f"SHOW CREATE TABLE `{table}`")
                printed[table] = cursor.fetchone()[1]
            return printed
    finally:
        conn.close()


@pytest.fixture
def made_at_head(database, monkeypatch):
    """The url of a database the migrations themselves brought to head, recorded as such."""
    migrate(monkeypatch, database, "demo", real=True)
    monkeypatch.setitem(_MADE, ("demo", "head"), _recorded(database))
    return database


def test_at_head_leaves_nothing_of_the_test_before(made_at_head, monkeypatch):
    url = made_at_head
    rows, printed = _snapshot(url), _printed(url)
    conn = raw(url)
    try:
        tenant = insert(conn, "tenant", tenant_row("first-example"))
        insert(conn, "workbench_account", account_row(tenant))
        # A row gone again leaves its table empty, but not its counter at the start.
        insert(conn, "meta_app", meta_app_row())
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM meta_app")
            cursor.execute("UPDATE chatbot_instance SET env = 'production'")
    finally:
        conn.close()
    assert _snapshot(url) != rows and _printed(url) != printed

    with _no_migrations(monkeypatch), monkeypatch.context() as patched:
        patched.setitem(globals(), "empty", lambda url: pytest.fail("dropped the tables"))
        at_head(monkeypatch, url, "demo")

    assert _snapshot(url) == rows
    assert _printed(url) == printed


@pytest.mark.parametrize(
    "altered",
    [
        "ALTER TABLE tenant ADD COLUMN extra INT NULL",
        "ALTER TABLE tenant ALTER COLUMN kind SET DEFAULT 'demo'",
        "CREATE TABLE extra (id INT PRIMARY KEY)",
        "DROP TABLE workbench_notice",
    ],
)
def test_at_head_makes_the_tables_again_if_one_is_not_heads(made_at_head, monkeypatch, altered):
    url = made_at_head
    rows, printed = _snapshot(url), _printed(url)
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(altered)
    finally:
        conn.close()
    assert _printed(url) != printed

    at_head(monkeypatch, url, "demo")

    assert _snapshot(url) == rows
    assert _printed(url) == printed


def test_at_head_goes_from_one_instance_to_the_other(made_at_head, monkeypatch):
    at_head(monkeypatch, made_at_head, "production")
    assert [row[1] for row in _rows(made_at_head, "chatbot_instance")] == ["production"]

    monkeypatch.delenv("MYSQL_URL")
    with _no_migrations(monkeypatch):
        at_head(monkeypatch, made_at_head, "demo")
    assert [row[1] for row in _rows(made_at_head, "chatbot_instance")] == ["demo"]
    # As `migrate` leaves them: the code under test reads both.
    assert (os.environ["MYSQL_URL"], os.environ["CHATBOT_ENV"]) == (made_at_head, "demo")


def test_example_3_the_other_instance_is_refused_and_nothing_changes(example_1, monkeypatch):
    before = _snapshot(example_1)

    with pytest.raises(InstanceError) as refused:
        migrate(monkeypatch, example_1, "production")

    message = str(refused.value)
    assert "demo" in message and "production" in message
    assert example_1 not in message
    assert _snapshot(example_1) == before


def test_example_4_no_chatbot_env_is_refused_and_nothing_changes(example_1, monkeypatch):
    before = _snapshot(example_1)

    with pytest.raises(InstanceError) as refused:
        migrate(monkeypatch, example_1, None)

    assert "CHATBOT_ENV" in str(refused.value)
    assert example_1 not in str(refused.value)
    assert _snapshot(example_1) == before


def test_example_5_upgrading_again_changes_nothing(example_1, monkeypatch):
    before = _snapshot(example_1)

    migrate(monkeypatch, example_1, "demo")

    assert _snapshot(example_1) == before


def test_example_6_down_to_the_base_and_back_up(example_2, monkeypatch):
    before = _structure(example_2)

    migrate(monkeypatch, example_2, "production", action="downgrade", target="base")

    assert _tables(example_2) == {*AUDIT_TABLES, VERSION_TABLE}
    assert _rows(example_2, VERSION_TABLE) == []

    migrate(monkeypatch, example_2, "production")

    assert _structure(example_2) == before
    assert [(row[0], row[1]) for row in _rows(example_2, "chatbot_instance")] == [
        (1, "production")
    ]


def test_example_7_a_phone_number_id_belongs_to_one_channel_in_the_instance(example_2):
    conn = raw(example_2)
    try:
        first = insert(conn, "tenant", tenant_row("first"))
        second = insert(conn, "tenant", tenant_row("second"))
        app = insert(conn, "meta_app", meta_app_row())
        insert(conn, "channel", channel_row(first, app, "111"))

        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, "channel", channel_row(second, app, "111", waba_id="2000000002"))
    finally:
        conn.close()

    assert refused.value.args[0] == 1062  # ER_DUP_ENTRY
    assert "uq_channel_phone_number_id" in str(refused.value)


def test_an_unknown_chatbot_env_runs_not_even_the_baseline(database, monkeypatch):
    with pytest.raises(InstanceError) as refused:
        migrate(monkeypatch, database, "staging")

    assert "CHATBOT_ENV" in str(refused.value)
    assert _tables(database) == set()


def test_an_instance_table_without_its_row_is_refused(example_2, monkeypatch):
    conn = raw(example_2)
    try:
        with conn.cursor() as cursor:
            cursor.execute("DELETE FROM chatbot_instance")
    finally:
        conn.close()
    before = _snapshot(example_2)

    with pytest.raises(InstanceError) as refused:
        migrate(monkeypatch, example_2, "production")

    assert "no row" in str(refused.value)
    assert _snapshot(example_2) == before


def test_a_database_before_0002_is_upgraded_without_a_record_to_check(database, monkeypatch):
    migrate(monkeypatch, database, "demo", target="0001")
    assert _tables(database) == {*AUDIT_TABLES, VERSION_TABLE}

    migrate(monkeypatch, database, "production")

    assert [(row[0], row[1]) for row in _rows(database, "chatbot_instance")] == [
        (1, "production")
    ]


def test_downgrading_the_baseline_keeps_the_audit_tables_and_their_rows(example_1, monkeypatch):
    before = {table: _rows_before_0003(example_1, table) for table in AUDIT_TABLES}

    migrate(monkeypatch, example_1, "demo", action="downgrade", target="base")

    # 0003's columns go; every row, in every column it had before, stays.
    assert {table: _rows(example_1, table) for table in AUDIT_TABLES} == before
