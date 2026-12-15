"""Migration 0007 against a real MySQL: the assignment columns added to tables already there.

Each test builds a database at 0006 and upgrades to 0007 by name rather than to
head, so a later migration does not change what is checked here. Structures are
read from information_schema against DESIGN_WORKBENCH.md sections 5.7, 5.8's
bottom half, 5.10 and 5.12's `chat_messages` column. Every CHECK across the
conversation's columns is shown to refuse a row that breaks it and to let
through rows that keep it; the one limiting `round_origin` to its values is
tests/test_tenancy_db.py's, with the others of its kind. `chat_messages` has no
model (migrations/env.py), so its column is checked here alone.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import re
from datetime import datetime, timedelta

import pymysql
import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.conversations import store
from app.tenancy import db
from tests.test_assignment_migration import _indexes, _with_a_row_in_every_earlier_table
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_migrations import (
    BACKEND,
    LATER,
    MOMENT,
    _snapshot,
    _structure,
    account_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    insert,
    meta_app_row,
    migrate,
    notice_row,
    raw,
    tenant_row,
)

TARGET = "0007"
PREVIOUS = "0006"
ER_CHECK_CONSTRAINT_VIOLATED = 3819
ER_ROW_IS_REFERENCED_2 = 1451

CONVERSATION = "customer_conversation"
TABLES = (CONVERSATION, "channel", "chat_messages", "workbench_notice")

# The CHECKs across the conversation's assignment columns, by section 5.8's numbering.
ONE_PLACE = "ck_customer_conversation_one_place"  # 1
ASSIGNMENT = "ck_customer_conversation_assignment"  # 2
WITHOUT_ORIGIN = "ck_customer_conversation_without_origin"  # 3, first sentence
AI_NO_ORIGIN = "ck_customer_conversation_ai_no_origin"  # 3, second sentence
PHONE_TOUCHED = "ck_customer_conversation_phone_touched"  # 4
CUSTOMER_ROUND = "ck_customer_conversation_customer_round"  # 5
ASSIGNMENT_CHECKS = (ONE_PLACE, ASSIGNMENT, WITHOUT_ORIGIN, AI_NO_ORIGIN, PHONE_TOUCHED, CUSTOMER_ROUND)
# The one limiting a column to its values.
ROUND_ORIGIN = "ck_customer_conversation_round_origin"

NULL_MOMENT = ["datetime(3)", "YES", None, ""]
NULL_ID = ["bigint unsigned", "YES", None, ""]
FALSE = ["tinyint(1)", "NO", "0", ""]

# What this migration adds to each table, column by column.
NEW_COLUMNS = {
    CONVERSATION: {
        "round_origin": ["varchar(8)", "YES", None, ""],
        "group_id": NULL_ID,
        "grouping_due_at": NULL_MOMENT,
        "menu_options": ["json", "YES", None, ""],
        "queued_at": NULL_MOMENT,
        "assignee_id": NULL_ID,
        "assigned_at": NULL_MOMENT,
        "reply_due_at": NULL_MOMENT,
        "phone_touched": FALSE,
        "round_last_replier_id": NULL_ID,
        "last_agent_id": NULL_ID,
    },
    "channel": {"assignment_enabled": FALSE},
    "chat_messages": {"agent_account_id": NULL_ID},
    "workbench_notice": {"customer_conversation_id": NULL_ID, "group_id": NULL_ID},
}

# name -> (unique, columns): what this migration adds to each table.
NEW_INDEXES = {
    CONVERSATION: {
        "idx_customer_conversation_tenant_id_assignee_id": (False, ["tenant_id", "assignee_id"]),
        "idx_customer_conversation_tenant_id_queued_at": (False, ["tenant_id", "queued_at"]),
        "idx_customer_conversation_grouping_due_at": (False, ["grouping_due_at"]),
        "idx_customer_conversation_reply_due_at": (False, ["reply_due_at"]),
        "idx_customer_conversation_group_id": (False, ["group_id"]),
        "idx_customer_conversation_assignee_id": (False, ["assignee_id"]),
        "idx_customer_conversation_round_last_replier_id": (False, ["round_last_replier_id"]),
        "idx_customer_conversation_last_agent_id": (False, ["last_agent_id"]),
    },
    "channel": {},
    "chat_messages": {"idx_chat_messages_agent_account_id": (False, ["agent_account_id"])},
    "workbench_notice": {
        "idx_workbench_notice_customer_conversation_id": (False, ["customer_conversation_id"]),
        "idx_workbench_notice_group_id": (False, ["group_id"]),
    },
}

# Every index of the two tables that are the models', as they are after this migration.
INDEXES = {
    CONVERSATION: {
        "PRIMARY": (True, ["id"]),
        "uq_customer_conversation_channel_id_customer_ref": (True, ["channel_id", "customer_ref"]),
        # 0004's two of section 5.8's six, left as they were.
        "idx_customer_conversation_tenant_id_updated_at": (False, ["tenant_id", "updated_at"]),
        "idx_customer_conversation_expires_at": (False, ["expires_at"]),
        **NEW_INDEXES[CONVERSATION],
    },
    "workbench_notice": {
        "PRIMARY": (True, ["id"]),
        "idx_workbench_notice_tenant_id": (False, ["tenant_id"]),
        "idx_workbench_notice_account_id": (False, ["account_id"]),
        "idx_workbench_notice_subject_account_id": (False, ["subject_account_id"]),
        **NEW_INDEXES["workbench_notice"],
    },
}

# (table, column, the table it points at).
NEW_FOREIGN_KEYS = (
    (CONVERSATION, "group_id", "agent_group"),
    (CONVERSATION, "assignee_id", "workbench_account"),
    (CONVERSATION, "round_last_replier_id", "workbench_account"),
    (CONVERSATION, "last_agent_id", "workbench_account"),
    ("chat_messages", "agent_account_id", "workbench_account"),
    ("workbench_notice", "customer_conversation_id", CONVERSATION),
    ("workbench_notice", "group_id", "agent_group"),
)

CHECKS = {
    # 0004's.
    "ck_customer_conversation_state",
    "ck_customer_conversation_via",
    "ck_customer_conversation_ai_no_round",
    "ck_customer_conversation_round_times",
    ROUND_ORIGIN,
    *ASSIGNMENT_CHECKS,
}

# The handover columns 0004 built: what an upgrade leaves exactly as it was.
HANDOVER_COLUMNS = (
    "id, tenant_id, channel_id, customer_ref, state, via, since, last_human_at, expires_at,"
    " hold, round_no, last_message_at, updated_at"
)
ASSIGNMENT_COLUMNS = ", ".join(NEW_COLUMNS[CONVERSATION])
# A row none of the assignment columns is set in.
NOTHING_ASSIGNED = (None, None, None, None, None, None, None, None, 0, None, None)

# A round the customer began, with no colleague yet; and one a colleague is in.
REQUESTED = {"state": "requested", "via": "customer", "since": MOMENT, "expires_at": LATER}
HUMAN = {"state": "human", "via": "workbench", "since": MOMENT, "last_human_at": MOMENT, "expires_at": LATER}


def _at_0006(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _columns(url, table: str) -> dict[str, list]:
    columns = _select(
        url,
        "SELECT COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
        (table,),
    )
    return {name: rest for name, *rest in columns}


def _checks(url, table: str) -> set[str]:
    return {
        row[0]
        for row in _select(
            url,
            "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND CONSTRAINT_TYPE = 'CHECK'",
            (table,),
        )
    }


def _version(url) -> list[tuple]:
    return _select(url, "SELECT version_num FROM alembic_version")


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0006(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


@pytest.fixture
def world(migrated) -> dict[str, int]:
    """A tenant with a channel, a colleague and a group."""
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        app = insert(conn, "meta_app", meta_app_row())
        return {
            "tenant": tenant,
            "channel": insert(conn, "channel", channel_row(tenant, app, "111")),
            "account": insert(conn, "workbench_account", account_row(tenant)),
            "group": insert(conn, "agent_group", group_row(tenant)),
        }
    finally:
        conn.close()


def _message_row(**overrides) -> dict:
    row = {
        "conversation_id": "00000000-0000-4000-8000-000000000001",
        "key_id": "60100000001",
        "channel": "whatsapp",
        "bot_id": "retail",
        "role": "assistant",
        "content": "Hello, this is Alice.",
        "created_at": MOMENT,
    }
    return {**row, **overrides}


# --- the columns, indexes and keys -----------------------------------------------------


def test_the_migration_follows_0006():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.integration
@pytest.mark.parametrize("table", TABLES)
def test_the_new_columns_and_no_other_change_to_the_old_ones(mysql_url, monkeypatch, table):
    url = _at_0006(mysql_url, monkeypatch)
    before = _columns(url, table)
    assert not set(before) & set(NEW_COLUMNS[table])

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _columns(url, table) == {**before, **NEW_COLUMNS[table]}


@pytest.mark.integration
@pytest.mark.parametrize("table", TABLES)
def test_the_new_indexes_and_no_other_change_to_the_old_ones(mysql_url, monkeypatch, table):
    url = _at_0006(mysql_url, monkeypatch)
    before = _indexes(url, table)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _indexes(url, table) == {**before, **NEW_INDEXES[table]}


@pytest.mark.integration
@pytest.mark.parametrize("table", sorted(INDEXES))
def test_every_index(migrated, table):
    assert _indexes(migrated, table) == INDEXES[table]


@pytest.mark.integration
@pytest.mark.parametrize(("table", "column", "target"), NEW_FOREIGN_KEYS)
def test_every_new_foreign_key_restricts_and_leads_an_index_written_for_it(migrated, table, column, target):
    """MySQL makes an index of its own, named after the key, only when none leads with the column."""
    name = f"fk_{table}_{column}"
    keys = _select(
        migrated,
        "SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME, r.DELETE_RULE"
        " FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r"
        " ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME"
        " WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME = %s AND k.CONSTRAINT_NAME = %s",
        (table, name),
    )
    indexes = _indexes(migrated, table)

    assert keys == [(column, target, "id", "RESTRICT")]
    assert indexes[f"idx_{table}_{column}"] == (False, [column])
    assert name not in indexes


@pytest.mark.integration
def test_the_checks_on_the_conversation(migrated):
    assert _checks(migrated, CONVERSATION) == CHECKS


@pytest.mark.integration
@pytest.mark.parametrize("table", ["channel", "chat_messages", "workbench_notice"])
def test_no_check_on_the_other_tables_changes(mysql_url, monkeypatch, table):
    url = _at_0006(mysql_url, monkeypatch)
    before = _checks(url, table)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _checks(url, table) == before


@pytest.mark.integration
def test_the_defaults_a_new_channel_and_conversation_get(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, CONVERSATION, conversation_row(world["tenant"], world["channel"]))
    finally:
        conn.close()

    assert _select(migrated, "SELECT assignment_enabled FROM channel") == [(0,)]
    assert _select(migrated, f"SELECT {ASSIGNMENT_COLUMNS} FROM {CONVERSATION}") == [NOTHING_ASSIGNED]


# --- the constraints ---------------------------------------------------------------------

# (id, the row's assignment given the world): each a row the design allows.
ALLOWED = [
    ("ai-with-the-colleague-before", lambda w: {"last_agent_id": w["account"]}),
    # Begun before the switch was on (D-23): not assigned.
    ("round-not-assigned", lambda w: {**HUMAN, "last_agent_id": w["account"]}),
    (
        "waiting-for-a-group-with-a-menu",
        lambda w: {**REQUESTED, "round_origin": "customer", "grouping_due_at": LATER, "menu_options": "[3, 1]"},
    ),
    (
        "queued",
        lambda w: {**REQUESTED, "round_origin": "customer", "group_id": w["group"], "queued_at": MOMENT},
    ),
    (
        "assigned-waiting-for-the-first-reply",
        lambda w: {**REQUESTED, "round_origin": "customer", "group_id": w["group"],
                   "assignee_id": w["account"], "assigned_at": MOMENT, "reply_due_at": LATER},
    ),
    (
        "assigned-and-replied",
        lambda w: {**HUMAN, "round_origin": "customer", "assignee_id": w["account"], "assigned_at": MOMENT,
                   "round_last_replier_id": w["account"]},
    ),
    ("phone-reply-set-aside", lambda w: {**HUMAN, "round_origin": "customer", "phone_touched": 1}),
    (
        "phone-reply-then-claimed",
        lambda w: {**HUMAN, "round_origin": "staff", "phone_touched": 1, "assignee_id": w["account"],
                   "assigned_at": MOMENT},
    ),
    (
        "claimed-by-a-colleague",
        lambda w: {**HUMAN, "round_origin": "staff", "assignee_id": w["account"], "assigned_at": MOMENT,
                   "reply_due_at": LATER},
    ),
]

# (id, the row given the world, the one CHECK it breaks). Each breaks that one
# and no other, so the refusal is that CHECK's.
REFUSED = [
    ("waiting-and-queued", lambda w: {**HUMAN, "round_origin": "staff", "grouping_due_at": LATER,
                                      "queued_at": MOMENT}, ONE_PLACE),
    ("queued-and-assigned", lambda w: {**HUMAN, "round_origin": "staff", "queued_at": MOMENT,
                                       "assignee_id": w["account"], "assigned_at": MOMENT}, ONE_PLACE),
    ("menu-without-waiting", lambda w: {**HUMAN, "round_origin": "staff", "menu_options": "[1]"}, ONE_PLACE),
    ("assignee-without-moment", lambda w: {**HUMAN, "round_origin": "staff", "assignee_id": w["account"]},
     ASSIGNMENT),
    ("moment-without-assignee", lambda w: {**HUMAN, "round_origin": "staff", "assigned_at": MOMENT}, ASSIGNMENT),
    ("reply-due-without-assignee", lambda w: {**HUMAN, "round_origin": "staff", "reply_due_at": LATER},
     ASSIGNMENT),
    ("no-origin-with-a-group", lambda w: {**HUMAN, "group_id": w["group"]}, WITHOUT_ORIGIN),
    ("no-origin-waiting", lambda w: {**HUMAN, "grouping_due_at": LATER}, WITHOUT_ORIGIN),
    ("no-origin-with-a-menu", lambda w: {**HUMAN, "grouping_due_at": LATER, "menu_options": "[1]"},
     WITHOUT_ORIGIN),
    ("no-origin-queued", lambda w: {**HUMAN, "queued_at": MOMENT}, WITHOUT_ORIGIN),
    ("no-origin-assigned", lambda w: {**HUMAN, "assignee_id": w["account"], "assigned_at": MOMENT},
     WITHOUT_ORIGIN),
    ("no-origin-phone-touched", lambda w: {**HUMAN, "phone_touched": 1}, WITHOUT_ORIGIN),
    ("no-origin-last-replier", lambda w: {**HUMAN, "round_last_replier_id": w["account"]}, WITHOUT_ORIGIN),
    ("ai-with-an-origin", lambda w: {"round_origin": "staff"}, AI_NO_ORIGIN),
    ("phone-touched-queued", lambda w: {**HUMAN, "round_origin": "staff", "phone_touched": 1,
                                        "queued_at": MOMENT}, PHONE_TOUCHED),
    ("phone-touched-waiting", lambda w: {**HUMAN, "round_origin": "staff", "phone_touched": 1,
                                         "grouping_due_at": LATER}, PHONE_TOUCHED),
    ("phone-touched-reply-due", lambda w: {**HUMAN, "round_origin": "staff", "phone_touched": 1,
                                           "assignee_id": w["account"], "assigned_at": MOMENT,
                                           "reply_due_at": LATER}, PHONE_TOUCHED),
    ("customer-round-nowhere", lambda w: {**REQUESTED, "round_origin": "customer"}, CUSTOMER_ROUND),
]


def test_every_assignment_check_is_refused_below():
    assert {check for _, _, check in REFUSED} == set(ASSIGNMENT_CHECKS)


@pytest.mark.integration
@pytest.mark.parametrize("row", [row for _, row in ALLOWED], ids=[name for name, _ in ALLOWED])
def test_a_row_the_design_allows_goes_in(migrated, world, row):
    conn = raw(migrated)
    try:
        insert(conn, CONVERSATION, conversation_row(world["tenant"], world["channel"], **row(world)))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT COUNT(*) FROM {CONVERSATION}") == [(1,)]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("row", "check"), [(row, check) for _, row, check in REFUSED], ids=[name for name, _, _ in REFUSED]
)
def test_a_row_breaking_a_check_is_refused(migrated, world, row, check):
    conn = raw(migrated)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, CONVERSATION, conversation_row(world["tenant"], world["channel"], **row(world)))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert check in str(refused.value)
    assert _select(migrated, f"SELECT COUNT(*) FROM {CONVERSATION}") == [(0,)]


@pytest.mark.integration
def test_ending_a_round_without_clearing_its_origin_is_refused(migrated, world):
    """An update is held to the same CHECKs as an insert."""
    conn = raw(migrated)
    try:
        conversation = insert(
            conn,
            CONVERSATION,
            conversation_row(world["tenant"], world["channel"], **HUMAN, round_origin="staff",
                             phone_touched=1),
        )
        with pytest.raises(pymysql.err.MySQLError) as refused:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"UPDATE {CONVERSATION} SET state = 'ai', via = NULL, since = NULL, last_human_at = NULL,"
                    " expires_at = NULL, phone_touched = 0 WHERE id = %s",
                    (conversation,),
                )
    finally:
        conn.close()

    assert refused.value.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert AI_NO_ORIGIN in str(refused.value)


# --- what the new keys point at ------------------------------------------------------------


def _deleting_is_refused(url, table: str, row_id: int) -> str:
    conn = raw(url)
    try:
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            with conn.cursor() as cursor:
                cursor.execute(f"DELETE FROM {table} WHERE id = %s", (row_id,))
    finally:
        conn.close()
    assert refused.value.args[0] == ER_ROW_IS_REFERENCED_2
    return str(refused.value)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("column", "key"),
    [
        ("assignee_id", "fk_customer_conversation_assignee_id"),
        ("round_last_replier_id", "fk_customer_conversation_round_last_replier_id"),
        ("last_agent_id", "fk_customer_conversation_last_agent_id"),
    ],
)
def test_a_colleague_a_conversation_names_cannot_be_deleted(migrated, world, column, key):
    account = world["account"]
    row = {
        "assignee_id": {**HUMAN, "round_origin": "staff", "assignee_id": account, "assigned_at": MOMENT},
        "round_last_replier_id": {**HUMAN, "round_origin": "staff", "phone_touched": 1,
                                  "round_last_replier_id": account},
        "last_agent_id": {"last_agent_id": account},
    }[column]
    conn = raw(migrated)
    try:
        insert(conn, CONVERSATION, conversation_row(world["tenant"], world["channel"], **row))
    finally:
        conn.close()

    assert key in _deleting_is_refused(migrated, "workbench_account", account)


@pytest.mark.integration
def test_a_group_a_conversation_or_a_notice_names_cannot_be_deleted(migrated, world):
    tenant, group = world["tenant"], world["group"]
    conn = raw(migrated)
    try:
        conversation = insert(
            conn,
            CONVERSATION,
            conversation_row(tenant, world["channel"], **REQUESTED, round_origin="customer", group_id=group,
                             queued_at=MOMENT),
        )
    finally:
        conn.close()
    assert "fk_customer_conversation_group_id" in _deleting_is_refused(migrated, "agent_group", group)

    conn = raw(migrated)
    try:
        insert(
            conn,
            "workbench_notice",
            notice_row(tenant, world["account"], kind="queue_waiting", customer_conversation_id=conversation),
        )
        other = insert(conn, "agent_group", group_row(tenant, "Support"))
        insert(conn, "workbench_notice", notice_row(tenant, world["account"], kind="queue_waiting", group_id=other))
    finally:
        conn.close()
    assert "fk_workbench_notice_customer_conversation_id" in _deleting_is_refused(
        migrated, CONVERSATION, conversation
    )
    assert "fk_workbench_notice_group_id" in _deleting_is_refused(migrated, "agent_group", other)


@pytest.mark.integration
def test_a_colleague_who_sent_a_message_cannot_be_deleted(migrated, world):
    conn = raw(migrated)
    try:
        insert(conn, "chat_messages", _message_row(agent_account_id=world["account"]))
        # A message no colleague sent, as every one so far.
        insert(conn, "chat_messages", _message_row(role="user", content="Hi"))
    finally:
        conn.close()

    assert "fk_chat_messages_agent_account_id" in _deleting_is_refused(
        migrated, "workbench_account", world["account"]
    )
    assert _select(migrated, "SELECT agent_account_id FROM chat_messages ORDER BY id") == [
        (world["account"],),
        (None,),
    ]


# --- the rows from before 0007 -------------------------------------------------------------


def _with_conversations_in_every_state(url) -> None:
    """A database at 0006 with a row in every table 0001 to 0005 built, and a conversation in each state."""
    _with_a_row_in_every_earlier_table(url)
    [(tenant, channel)] = _select(url, "SELECT tenant_id, channel_id FROM customer_conversation")
    conn = raw(url)
    try:
        insert(
            conn,
            CONVERSATION,
            conversation_row(tenant, channel, "60100000002", round_no=3, last_message_at=MOMENT),
        )
        insert(
            conn,
            CONVERSATION,
            # Held by `#hold`: thirty days.
            conversation_row(tenant, channel, "60100000003", **{**HUMAN, "expires_at": "2027-01-05 10:00:00.000"},
                             hold=1, round_no=1, last_message_at=MOMENT),
        )
    finally:
        conn.close()


@pytest.mark.integration
def test_the_conversations_already_there_keep_their_handover_and_are_assigned_nothing(mysql_url, monkeypatch):
    url = _at_0006(mysql_url, monkeypatch)
    _with_conversations_in_every_state(url)
    before = _select(url, f"SELECT {HANDOVER_COLUMNS} FROM {CONVERSATION} ORDER BY id")
    assert {row[4] for row in before} == {"ai", "requested", "human"}

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _select(url, f"SELECT {HANDOVER_COLUMNS} FROM {CONVERSATION} ORDER BY id") == before
    assert _select(url, f"SELECT {ASSIGNMENT_COLUMNS} FROM {CONVERSATION} ORDER BY id") == [
        NOTHING_ASSIGNED
    ] * len(before)
    assert _select(url, "SELECT DISTINCT assignment_enabled FROM channel") == [(0,)]
    assert _select(url, "SELECT DISTINCT agent_account_id FROM chat_messages") == [(None,)]
    assert _select(url, "SELECT DISTINCT customer_conversation_id, group_id FROM workbench_notice") == [
        (None, None)
    ]


@pytest.mark.integration
def test_the_conversation_store_writes_as_it_did(migrated, world):
    """The handover's own statements, unchanged, meet every new constraint."""
    tenant, channel = world["tenant"], world["channel"]
    now = datetime(2026, 12, 6, 10, 0)
    key = {"tenant_id": tenant, "channel_id": channel}
    engine = db.engine_from_url(migrated, feature="the tests")
    try:
        with engine.begin() as connection:
            connection.execute(store._ENSURE, {**key, "customer_ref": "60100000001", "updated_at": now})
            connection.execute(
                store._INSERT,
                {**key, "customer_ref": "60100000002", "state": "requested", "via": "customer", "since": now,
                 "last_human_at": None, "expires_at": now + timedelta(hours=24), "hold": False, "round_no": 1,
                 "updated_at": now},
            )
            [(first,), (second,)] = connection.execute(
                sa.text(f"SELECT id FROM {CONVERSATION} ORDER BY id")
            ).all()
            # A colleague takes it, then the round ends.
            for state, via, last_human_at, expires_at in (
                ("human", "workbench", now, now + timedelta(hours=24)),
                ("ai", None, None, None),
            ):
                connection.execute(
                    store._UPDATE,
                    {"state": state, "via": via, "since": now if state != "ai" else None,
                     "last_human_at": last_human_at, "expires_at": expires_at, "hold": False, "round_no": 1,
                     "updated_at": now, "id": second},
                )
    finally:
        engine.dispose()

    assert _select(migrated, f"SELECT id, state, round_no FROM {CONVERSATION} ORDER BY id") == [
        (first, "ai", 0),
        (second, "ai", 1),
    ]
    assert _select(migrated, f"SELECT {ASSIGNMENT_COLUMNS} FROM {CONVERSATION} ORDER BY id") == [
        NOTHING_ASSIGNED,
        NOTHING_ASSIGNED,
    ]


# --- downgrading -----------------------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_and_downgrading_leave_every_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0006(mysql_url, monkeypatch)
    _with_conversations_in_every_state(url)
    before = _snapshot(url)

    migrate(monkeypatch, url, "demo", target=TARGET)
    assert _version(url) == [(TARGET,)]
    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    # 0004's indexes among them: the structure, every index and every row as before.
    assert _snapshot(url) == before


@pytest.mark.integration
def test_downgrading_with_the_new_columns_set_drops_only_them(migrated, world, monkeypatch):
    tenant, account, group = world["tenant"], world["account"], world["group"]
    conn = raw(migrated)
    try:
        conversation = insert(
            conn,
            CONVERSATION,
            conversation_row(tenant, world["channel"], **REQUESTED, round_origin="customer", group_id=group,
                             assignee_id=account, assigned_at=MOMENT, reply_due_at=LATER,
                             last_agent_id=account),
        )
        notice = insert(
            conn,
            "workbench_notice",
            notice_row(tenant, account, kind="reply_timeout", customer_conversation_id=conversation,
                       group_id=group),
        )
        message = insert(conn, "chat_messages", _message_row(agent_account_id=account))
        _execute(migrated, f"UPDATE channel SET assignment_enabled = 1 WHERE id = {world['channel']}")
    finally:
        conn.close()
    handover = _select(migrated, f"SELECT {HANDOVER_COLUMNS} FROM {CONVERSATION}")

    migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    for table, columns in NEW_COLUMNS.items():
        assert not set(_columns(migrated, table)) & set(columns), table
        assert not set(_indexes(migrated, table)) & set(NEW_INDEXES[table]), table
    assert _checks(migrated, CONVERSATION) == CHECKS - {ROUND_ORIGIN, *ASSIGNMENT_CHECKS}
    assert {
        name: _indexes(migrated, CONVERSATION)[name]
        for name in ("idx_customer_conversation_tenant_id_updated_at", "idx_customer_conversation_expires_at")
    } == {
        "idx_customer_conversation_tenant_id_updated_at": (False, ["tenant_id", "updated_at"]),
        "idx_customer_conversation_expires_at": (False, ["expires_at"]),
    }
    assert _select(migrated, f"SELECT {HANDOVER_COLUMNS} FROM {CONVERSATION}") == handover
    assert _select(migrated, "SELECT id FROM workbench_notice") == [(notice,)]
    assert _select(migrated, "SELECT id FROM chat_messages") == [(message,)]
    assert _select(migrated, "SELECT id FROM channel") == [(world["channel"],)]
    assert _version(migrated) == [(PREVIOUS,)]


# --- failing part way --------------------------------------------------------------------------


@pytest.mark.integration
def test_run_again_after_some_steps_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _structure(migrated, TABLES)

    # Stopped after the conversation's foreign keys: none of its CHECKs, and
    # nothing yet on the notice; the version still 0006.
    _execute(
        migrated,
        *(f"ALTER TABLE {CONVERSATION} DROP CHECK {name}" for name in (ROUND_ORIGIN, *ASSIGNMENT_CHECKS)),
        "ALTER TABLE workbench_notice DROP FOREIGN KEY fk_workbench_notice_customer_conversation_id",
        "ALTER TABLE workbench_notice DROP FOREIGN KEY fk_workbench_notice_group_id",
        "ALTER TABLE workbench_notice DROP INDEX idx_workbench_notice_customer_conversation_id",
        "ALTER TABLE workbench_notice DROP INDEX idx_workbench_notice_group_id",
        "ALTER TABLE workbench_notice DROP COLUMN group_id",
        "ALTER TABLE workbench_notice DROP COLUMN customer_conversation_id",
        f"UPDATE alembic_version SET version_num = '{PREVIOUS}'",
    )

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _structure(migrated, TABLES) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    url = _at_0006(mysql_url, monkeypatch)
    # MySQL keeps CHECK names in one namespace per database: one of the
    # conversation's, taken on another table, stops the migration there.
    _execute(url, f"ALTER TABLE channel ADD CONSTRAINT {ONE_PLACE} CHECK (daily_limit >= 0)")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "AssignmentColumnsMigrationError"
    assert re.fullmatch(
        rf"migration 0007 failed at add check {ONE_PLACE}: \w+, MySQL error \d+", str(error)
    ), str(error)
    # Raised `from None`: the driver's words are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__
    # Every step before it stays done; the version does not move.
    assert _version(url) == [(PREVIOUS,)]
    assert set(NEW_COLUMNS[CONVERSATION]) <= set(_columns(url, CONVERSATION))
    assert _checks(url, CONVERSATION) & set(ASSIGNMENT_CHECKS) == set()
    assert ROUND_ORIGIN in _checks(url, CONVERSATION)

    _execute(url, f"ALTER TABLE channel DROP CHECK {ONE_PLACE}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _version(url) == [(TARGET,)]
    assert _checks(url, CONVERSATION) == CHECKS
    for table in TABLES:
        assert set(NEW_COLUMNS[table]) <= set(_columns(url, table)), table
    for table, indexes in INDEXES.items():
        assert _indexes(url, table) == indexes, table
