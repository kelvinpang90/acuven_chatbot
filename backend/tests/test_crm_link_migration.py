"""Migration 0010 against a real MySQL: the columns and constraints linking to the CRM.

Each test builds a database at 0009 and upgrades to 0010 by name rather than to
head, so a later migration does not change what is checked here. Structures are
read from information_schema against DESIGN_CRM_LINK.md section 5's first four
rows and section 15's first two rules. The CHECK on the bound account is shown
to refuse each wrong combination and let the right ones through; that the
models say the same is tests/test_tenancy_db.py's autogenerate comparison.

Runs in CI's integration job (see conftest's `mysql_url`), but for the first
test, which reads only the migration scripts.
"""
import re

import pymysql
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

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
    LATER,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    account_row,
    channel_row,
    conversation_row,
    empty,
    insert,
    login_attempt_row,
    meta_app_row,
    migrate,
    raw,
    tenant_row,
)

TARGET = "0010"
PREVIOUS = "0009"
ER_DUP_ENTRY = 1062
ER_CHECK_CONSTRAINT_VIOLATED = 3819

CHANNEL = "channel"
ACCOUNT = "workbench_account"
CONVERSATION = "customer_conversation"
LOGIN_ATTEMPT = "workbench_login_attempt"
TABLES = (CHANNEL, ACCOUNT, CONVERSATION, LOGIN_ATTEMPT)

CRM_USER_UNIQUE = "uq_workbench_account_tenant_id_crm_user_ref"
CRM_USER_CHECK = "ck_workbench_account_crm_user_ref"
OUTCOME_CHECK = "ck_workbench_login_attempt_outcome"

OLD_OUTCOMES = ("success", "bad_password", "unknown_user", "disabled", "locked")
NEW_OUTCOMES = ("crm_token_invalid", "crm_token_reused", "crm_token_expired", "crm_user_unlinked")

# Type, nullable, default, extra.
FALSE = ["tinyint(1)", "NO", "0", ""]
CRM_REF = ["varchar(64)", "YES", None, ""]
# What this migration adds to each table, in order, after every column it had.
NEW_COLUMNS = {
    CHANNEL: {"crm_linked": FALSE},
    ACCOUNT: {"crm_user_ref": CRM_REF},
    CONVERSATION: {
        "crm_owner_ref": CRM_REF,
        "crm_owner_set_at": ["datetime(3)", "YES", None, ""],
        "crm_pushed": FALSE,
    },
    LOGIN_ATTEMPT: {},
}
# The columns already there that it changes.
CHANGED_COLUMNS = {
    CHANNEL: {},
    ACCOUNT: {"password_hash": ["varchar(255)", "YES", None, ""]},
    CONVERSATION: {},
    LOGIN_ATTEMPT: {"outcome": ["varchar(32)", "NO", None, ""]},
}
COLLATIONS = {
    (ACCOUNT, "crm_user_ref"): "utf8mb4_bin",
    (CONVERSATION, "crm_owner_ref"): "utf8mb4_bin",
    # Left with the table's.
    (ACCOUNT, "password_hash"): "utf8mb4_unicode_ci",
    (LOGIN_ATTEMPT, "outcome"): "utf8mb4_unicode_ci",
}
NEW_CONSTRAINTS = {
    CHANNEL: set(),
    ACCOUNT: {(CRM_USER_UNIQUE, "UNIQUE"), (CRM_USER_CHECK, "CHECK")},
    CONVERSATION: set(),
    # The outcome CHECK keeps its name.
    LOGIN_ATTEMPT: set(),
}

OLD_OUTCOME_CHECK_BODY = "outcome IN ('success', 'bad_password', 'unknown_user', 'disabled', 'locked')"

# The migration's steps in its order, each with what undoes it: what a database
# that stopped after a step lacks of the ones after.
STEPS = (
    ("crm_linked", (f"ALTER TABLE {CHANNEL} DROP COLUMN crm_linked",)),
    ("crm_user_ref", (f"ALTER TABLE {ACCOUNT} DROP COLUMN crm_user_ref",)),
    ("unique", (f"ALTER TABLE {ACCOUNT} DROP INDEX {CRM_USER_UNIQUE}",)),
    ("password_hash", (f"ALTER TABLE {ACCOUNT} MODIFY COLUMN password_hash VARCHAR(255) NOT NULL",)),
    ("check", (f"ALTER TABLE {ACCOUNT} DROP CHECK {CRM_USER_CHECK}",)),
    ("crm_owner_ref", (f"ALTER TABLE {CONVERSATION} DROP COLUMN crm_owner_ref",)),
    ("crm_owner_set_at", (f"ALTER TABLE {CONVERSATION} DROP COLUMN crm_owner_set_at",)),
    ("crm_pushed", (f"ALTER TABLE {CONVERSATION} DROP COLUMN crm_pushed",)),
    ("mark", (f"UPDATE {CONVERSATION} SET crm_pushed = 0",)),
    (
        "outcome",
        (
            f"ALTER TABLE {LOGIN_ATTEMPT} MODIFY COLUMN outcome VARCHAR(16) NOT NULL,"
            f" DROP CHECK {OUTCOME_CHECK}, ADD CONSTRAINT {OUTCOME_CHECK} CHECK ({OLD_OUTCOME_CHECK_BODY})",
        ),
    ),
)
# The downgrade's steps, in its order: the upgrade's backwards, but for the mark,
# which goes with its column.
DOWNGRADE_STEPS = tuple(step for step in reversed(STEPS) if step[0] != "mark")


def _at_0009(url, monkeypatch) -> str:
    empty(url)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    return url


def _undo(url, steps) -> None:
    _execute(url, *(statement for _, statements in steps for statement in statements))


def _collation(url, table: str, column: str) -> str:
    [(collation,)] = _select(
        url,
        "SELECT COLLATION_NAME FROM information_schema.COLUMNS"
        " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
        (table, column),
    )
    return collation


def _on_every_handover(url) -> dict[str, int]:
    """A database at 0009 with a row in every earlier table, and a conversation on a channel of each handover.

    The conversations' ids, by how their channel hands over. The first tenant's
    default is `crm_inbox`, the second's `workbench`.
    """
    _with_an_assigned_conversation(url)
    [(first, follows_crm_inbox)] = _select(url, f"SELECT tenant_id, id FROM {CHANNEL}")
    # Its tenant is the earlier helper's: at 0009 the column still holds `crm_inbox`, so it is written straight in.
    _execute(url, f"UPDATE tenant SET default_handover = 'crm_inbox' WHERE id = {first}")
    [(app,)] = _select(url, "SELECT id FROM meta_app")
    conn = raw(url)
    try:
        second = insert(conn, "tenant", tenant_row("second-example", default_handover="workbench"))
        channels = {
            "own-workbench-under-crm-inbox": (
                first, insert(conn, CHANNEL, channel_row(first, app, "100000000000002", handover="workbench"))
            ),
            "own-phone-app-under-crm-inbox": (
                first, insert(conn, CHANNEL, channel_row(first, app, "100000000000003", handover="phone_app"))
            ),
            "own-crm-inbox-under-workbench": (
                second, insert(conn, CHANNEL, channel_row(second, app, "100000000000004", handover="crm_inbox"))
            ),
            "follows-workbench": (second, insert(conn, CHANNEL, channel_row(second, app, "100000000000005"))),
        }
        conversations = {
            name: insert(conn, CONVERSATION, conversation_row(tenant, channel, "60100000011", round_no=2,
                                                              last_message_at=MOMENT))
            for name, (tenant, channel) in channels.items()
        }
    finally:
        conn.close()
    # The earlier helpers' conversations, all on the channel following its tenant's `crm_inbox`.
    [(earlier,)] = _select(
        url, f"SELECT MIN(id) FROM {CONVERSATION} WHERE channel_id = %s", (follows_crm_inbox,)
    )
    return {"follows-crm-inbox": earlier, **conversations}


# The conversations marked as pushed: those whose channel's handover is `crm_inbox`.
PUSHED = {"follows-crm-inbox", "own-crm-inbox-under-workbench"}


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    url = _at_0009(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url


@pytest.fixture
def world(mysql_url, monkeypatch) -> tuple[str, dict[str, int]]:
    """A database upgraded to 0010 with a conversation on a channel of each handover."""
    url = _at_0009(mysql_url, monkeypatch)
    conversations = _on_every_handover(url)
    migrate(monkeypatch, url, "demo", target=TARGET)
    return url, conversations


@pytest.fixture
def tenants(migrated) -> tuple[int, int]:
    conn = raw(migrated)
    try:
        return insert(conn, "tenant", tenant_row("acuven")), insert(conn, "tenant", tenant_row("other"))
    finally:
        conn.close()


# --- the columns and constraints ----------------------------------------------------------


def test_the_migration_follows_0009():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


@pytest.mark.integration
@pytest.mark.parametrize("table", TABLES)
def test_the_new_and_changed_columns_and_no_other_change(mysql_url, monkeypatch, table):
    url = _at_0009(mysql_url, monkeypatch)
    before = _columns(url, table)
    names = _column_names(url, table)
    assert not set(before) & set(NEW_COLUMNS[table])
    assert set(CHANGED_COLUMNS[table]) <= set(before)

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _columns(url, table) == {**before, **CHANGED_COLUMNS[table], **NEW_COLUMNS[table]}
    # After every column the table already had, in place for the changed ones.
    assert _column_names(url, table) == [*names, *NEW_COLUMNS[table]]


@pytest.mark.integration
@pytest.mark.parametrize(("table", "column"), sorted(COLLATIONS))
def test_the_crm_references_compare_byte_for_byte(migrated, table, column):
    assert _collation(migrated, table, column) == COLLATIONS[table, column]


@pytest.mark.integration
@pytest.mark.parametrize("table", TABLES)
def test_the_new_constraints_and_indexes_and_no_other_change(mysql_url, monkeypatch, table):
    url = _at_0009(mysql_url, monkeypatch)
    indexes, constraints = _indexes(url, table), _constraints(url, table)

    migrate(monkeypatch, url, "demo", target=TARGET)

    expected = {**indexes}
    if table == ACCOUNT:
        expected[CRM_USER_UNIQUE] = (True, ["tenant_id", "crm_user_ref"])
    assert _indexes(url, table) == expected
    assert _constraints(url, table) == constraints | NEW_CONSTRAINTS[table]


@pytest.mark.integration
def test_no_index_on_the_conversations_new_columns(migrated):
    indexed = {column for _, columns in _indexes(migrated, CONVERSATION).values() for column in columns}

    assert not indexed & set(NEW_COLUMNS[CONVERSATION])


@pytest.mark.integration
def test_the_writes_from_before_0010_still_go_in_with_the_defaults(migrated):
    """The container from before this migration runs on during the switch, naming none of its columns."""
    conn = raw(migrated)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven", default_handover="crm_inbox"))
        app = insert(conn, "meta_app", meta_app_row())
        # Following the tenant's `crm_inbox`: a row made after the migration is not marked.
        channel = insert(conn, CHANNEL, channel_row(tenant, app, "111"))
        account = insert(conn, ACCOUNT, account_row(tenant))
        insert(conn, CONVERSATION, conversation_row(tenant, channel))
        for outcome in OLD_OUTCOMES:
            insert(conn, LOGIN_ATTEMPT, login_attempt_row(tenant_id=tenant, account_id=account, outcome=outcome))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT crm_linked FROM {CHANNEL}") == [(0,)]
    assert _select(migrated, f"SELECT crm_user_ref FROM {ACCOUNT}") == [(None,)]
    assert _select(migrated, f"SELECT crm_owner_ref, crm_owner_set_at, crm_pushed FROM {CONVERSATION}") == [
        (None, None, 0)
    ]
    assert _select(migrated, f"SELECT COUNT(*) FROM {LOGIN_ATTEMPT}") == [(len(OLD_OUTCOMES),)]


# --- the bound account ----------------------------------------------------------------------

# (id, the account's columns): each a combination the design allows.
ALLOWED = [
    ("not-bound-with-a-password", {}),
    ("bound-without-a-password", {"crm_user_ref": "crm-1", "password_hash": None}),
]
# Each breaks the bound account's CHECK and nothing else: Acuven staff's account has its expiry.
REFUSED = [
    ("not-bound-without-a-password", {"password_hash": None}),
    ("bound-with-a-password", {"crm_user_ref": "crm-1"}),
    (
        "bound-acuven-staff",
        {"crm_user_ref": "crm-1", "password_hash": None, "platform_staff": 1, "expires_at": LATER},
    ),
    ("bound-acuven-staff-with-a-password", {"crm_user_ref": "crm-1", "platform_staff": 1, "expires_at": LATER}),
]


@pytest.mark.integration
@pytest.mark.parametrize("columns", [columns for _, columns in ALLOWED], ids=[name for name, _ in ALLOWED])
def test_an_account_the_design_allows_goes_in(migrated, tenants, columns):
    conn = raw(migrated)
    try:
        insert(conn, ACCOUNT, account_row(tenants[0], **columns))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT COUNT(*) FROM {ACCOUNT}") == [(1,)]


@pytest.mark.integration
@pytest.mark.parametrize("columns", [columns for _, columns in REFUSED], ids=[name for name, _ in REFUSED])
def test_an_account_breaking_the_check_is_refused(migrated, tenants, columns):
    conn = raw(migrated)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, ACCOUNT, account_row(tenants[0], **columns))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert CRM_USER_CHECK in str(refused.value)
    assert _select(migrated, f"SELECT COUNT(*) FROM {ACCOUNT}") == [(0,)]


@pytest.mark.integration
def test_binding_an_account_without_clearing_its_password_is_refused(migrated, tenants):
    """An update is held to the same CHECK as an insert."""
    conn = raw(migrated)
    try:
        account = insert(conn, ACCOUNT, account_row(tenants[0]))
        with pytest.raises(pymysql.err.MySQLError) as refused:
            with conn.cursor() as cursor:
                cursor.execute(f"UPDATE {ACCOUNT} SET crm_user_ref = 'crm-1' WHERE id = %s", (account,))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert CRM_USER_CHECK in str(refused.value)


def _bound(tenant: int, username: str, ref: str) -> dict:
    return account_row(tenant, username, crm_user_ref=ref, password_hash=None)


@pytest.mark.integration
def test_a_crm_user_is_bound_to_one_account_in_a_tenant(migrated, tenants):
    conn = raw(migrated)
    try:
        insert(conn, ACCOUNT, _bound(tenants[0], "alice", "crm-1"))
        with pytest.raises(pymysql.err.IntegrityError) as refused:
            insert(conn, ACCOUNT, _bound(tenants[0], "bob", "crm-1"))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_DUP_ENTRY
    assert CRM_USER_UNIQUE in str(refused.value)


@pytest.mark.integration
def test_the_same_crm_user_in_two_tenants_is_two_accounts(migrated, tenants):
    conn = raw(migrated)
    try:
        for tenant in tenants:
            insert(conn, ACCOUNT, _bound(tenant, "alice", "crm-1"))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT tenant_id, crm_user_ref FROM {ACCOUNT} ORDER BY id") == [
        (tenants[0], "crm-1"),
        (tenants[1], "crm-1"),
    ]


@pytest.mark.integration
def test_any_number_of_accounts_are_not_bound(migrated, tenants):
    conn = raw(migrated)
    try:
        for username in ("alice", "bob", "carol"):
            insert(conn, ACCOUNT, account_row(tenants[0], username))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT COUNT(*) FROM {ACCOUNT} WHERE crm_user_ref IS NULL") == [(3,)]


@pytest.mark.integration
def test_two_references_apart_only_in_case_are_two_crm_users(migrated, tenants):
    conn = raw(migrated)
    try:
        insert(conn, ACCOUNT, _bound(tenants[0], "alice", "crm-a"))
        insert(conn, ACCOUNT, _bound(tenants[0], "bob", "CRM-A"))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT username FROM {ACCOUNT} WHERE crm_user_ref = 'crm-a'") == [("alice",)]
    assert _select(migrated, f"SELECT username FROM {ACCOUNT} WHERE crm_user_ref = 'CRM-A'") == [("bob",)]


# --- the login outcomes -------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("outcome", [*OLD_OUTCOMES, *NEW_OUTCOMES])
def test_every_outcome_goes_in(migrated, outcome):
    conn = raw(migrated)
    try:
        insert(conn, LOGIN_ATTEMPT, login_attempt_row(outcome=outcome))
    finally:
        conn.close()

    assert _select(migrated, f"SELECT outcome FROM {LOGIN_ATTEMPT}") == [(outcome,)]


@pytest.mark.integration
@pytest.mark.parametrize("outcome", ["expired", "crm_token", "crm_token_revoked", "crm_user_unknown"])
def test_any_other_outcome_is_refused(migrated, outcome):
    conn = raw(migrated)
    try:
        with pytest.raises(pymysql.err.MySQLError) as refused:
            insert(conn, LOGIN_ATTEMPT, login_attempt_row(outcome=outcome))
    finally:
        conn.close()

    assert refused.value.args[0] == ER_CHECK_CONSTRAINT_VIOLATED
    assert OUTCOME_CHECK in str(refused.value)


# --- the rows from before 0010 ------------------------------------------------------------------


@pytest.mark.integration
def test_the_rows_already_there_keep_every_column(mysql_url, monkeypatch):
    url = _at_0009(mysql_url, monkeypatch)
    _on_every_handover(url)
    names = {table: _column_names(url, table) for table in TABLES}
    before = {table: _select(url, f"SELECT * FROM {table} ORDER BY id") for table in TABLES}
    assert all(before.values())

    migrate(monkeypatch, url, "demo", target=TARGET)

    for table in TABLES:
        assert _select(url, f"SELECT {', '.join(names[table])} FROM {table} ORDER BY id") == before[table], table
    assert _select(url, f"SELECT DISTINCT crm_linked FROM {CHANNEL}") == [(0,)]
    assert _select(url, f"SELECT DISTINCT crm_user_ref FROM {ACCOUNT}") == [(None,)]
    assert _select(url, f"SELECT DISTINCT crm_owner_ref, crm_owner_set_at FROM {CONVERSATION}") == [(None, None)]


@pytest.mark.integration
def test_only_the_conversations_on_a_crm_inbox_channel_are_marked_pushed(world):
    url, conversations = world
    marked = dict(_select(url, f"SELECT id, crm_pushed FROM {CONVERSATION}"))

    assert {name: marked[conversation] for name, conversation in conversations.items()} == {
        name: int(name in PUSHED) for name in conversations
    }
    # Every conversation of the earlier helpers is on the channel following `crm_inbox`.
    [(channel,)] = _select(url, f"SELECT channel_id FROM {CONVERSATION} WHERE id = %s",
                           (conversations["follows-crm-inbox"],))
    assert _select(url, f"SELECT DISTINCT crm_pushed FROM {CONVERSATION} WHERE channel_id = %s", (channel,)) == [
        (1,)
    ]


@pytest.mark.integration
def test_every_other_table_and_row_is_left_as_it_was(mysql_url, monkeypatch):
    url = _at_0009(mysql_url, monkeypatch)
    _on_every_handover(url)
    before = _snapshot(url)
    others = set(before) - {*TABLES, VERSION_TABLE}

    migrate(monkeypatch, url, "demo", target=TARGET)

    after = _snapshot(url)
    assert set(after) == set(before)
    assert {table: after[table] for table in others} == {table: before[table] for table in others}
    assert after[VERSION_TABLE][1] == [(TARGET,)]


# --- running again, and failing part way --------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("done", range(len(STEPS) + 1), ids=["nothing", *(f"after-{name}" for name, _ in STEPS)])
def test_stopped_after_any_step_a_run_again_ends_where_one_run_does(world, monkeypatch, done):
    url, _ = world
    expected = _snapshot(url)
    # Stopped after `done` steps, before the version moved.
    _undo(url, reversed(STEPS[done:]))
    _execute(url, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")
    if done < len(STEPS):
        assert _snapshot(url) != expected

    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


@pytest.mark.integration
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch):
    url = _at_0009(mysql_url, monkeypatch)
    _on_every_handover(url)
    # MySQL keeps CHECK names in one namespace per database: the account's,
    # taken on another table, stops the migration there.
    _execute(url, f"ALTER TABLE {CHANNEL} ADD CONSTRAINT {CRM_USER_CHECK} CHECK (daily_limit >= 0)")

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "CrmLinkMigrationError"
    assert re.fullmatch(
        rf"migration 0010 failed at add check {CRM_USER_CHECK}: \w+, MySQL error \d+", str(error)
    ), str(error)
    # Raised `from None`: the driver's words are not printed beneath it.
    assert error.__cause__ is None and error.__suppress_context__
    assert url not in str(error)
    # Every step before it stays done; none after it is; the version does not move.
    assert _version(url) == [(PREVIOUS,)]
    assert "crm_user_ref" in _columns(url, ACCOUNT)
    assert (CRM_USER_CHECK, "CHECK") not in _constraints(url, ACCOUNT)
    assert not set(NEW_COLUMNS[CONVERSATION]) & set(_columns(url, CONVERSATION))

    _execute(url, f"ALTER TABLE {CHANNEL} DROP CHECK {CRM_USER_CHECK}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _version(url) == [(TARGET,)]
    assert (CRM_USER_CHECK, "CHECK") in _constraints(url, ACCOUNT)
    assert _columns(url, LOGIN_ATTEMPT)["outcome"] == CHANGED_COLUMNS[LOGIN_ATTEMPT]["outcome"]
    assert _select(url, f"SELECT COUNT(*) FROM {CONVERSATION} WHERE crm_pushed = 1")[0][0] > 0


# --- downgrading ----------------------------------------------------------------------------------


@pytest.mark.integration
def test_upgrading_and_downgrading_leave_every_table_and_row_as_it_was(mysql_url, monkeypatch):
    url = _at_0009(mysql_url, monkeypatch)
    conversations = _on_every_handover(url)
    before = _snapshot(url)

    migrate(monkeypatch, url, "demo", target=TARGET)
    assert _version(url) == [(TARGET,)]
    # What is lost going down, and given back by nothing: an owner, and the marks.
    _execute(
        url,
        f"UPDATE {CONVERSATION} SET crm_owner_ref = 'crm-1', crm_owner_set_at = '{MOMENT}'"
        f" WHERE id = {conversations['follows-crm-inbox']}",
    )
    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    "done", range(1, len(DOWNGRADE_STEPS) + 1), ids=[f"after-{name}" for name, _ in DOWNGRADE_STEPS]
)
def test_a_downgrade_stopped_after_any_step_ends_where_one_run_does(mysql_url, monkeypatch, done):
    url = _at_0009(mysql_url, monkeypatch)
    _on_every_handover(url)
    before = _snapshot(url)
    migrate(monkeypatch, url, "demo", target=TARGET)
    # Stopped after `done` steps, before the version moved.
    _undo(url, DOWNGRADE_STEPS[:done])

    migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(url) == before


def _bind_an_account(url, conversations) -> None:
    [(tenant,)] = _select(url, "SELECT MIN(id) FROM tenant")
    conn = raw(url)
    try:
        insert(conn, ACCOUNT, _bound(tenant, "carol", "crm-7"))
    finally:
        conn.close()


def _log_a_new_outcome(url, conversations) -> None:
    conn = raw(url)
    try:
        insert(conn, LOGIN_ATTEMPT, login_attempt_row(outcome="crm_token_expired"))
    finally:
        conn.close()


def _link_a_channel(url, conversations) -> None:
    _execute(
        url,
        f"UPDATE {CHANNEL} SET crm_linked = 1 WHERE id ="
        f" (SELECT channel_id FROM {CONVERSATION} WHERE id = {conversations['follows-workbench']})",
    )


def _push_off_the_crm_inbox(url, conversations) -> None:
    _execute(
        url,
        f"UPDATE {CONVERSATION} SET crm_pushed = 1 WHERE id = {conversations['own-workbench-under-crm-inbox']}",
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("write", "said"),
    [
        (_bind_an_account, "bound to a CRM user"),
        (_log_a_new_outcome, "login attempt"),
        (_link_a_channel, "linked to the CRM"),
        (_push_off_the_crm_inbox, "pushed to the CRM"),
    ],
    ids=["bound-account", "new-outcome", "linked-channel", "pushed-off-the-crm-inbox"],
)
def test_downgrading_is_refused_with_nothing_changed(world, monkeypatch, write, said):
    url, conversations = world
    write(url, conversations)
    before = _snapshot(url)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, url, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "CrmLinkDowngradeRefused"
    assert str(error).startswith("migration 0010 will not downgrade, and changed nothing: 1 ")
    assert said in str(error)
    # Counted, not shown.
    assert "crm-7" not in str(error) and url not in str(error)
    assert _snapshot(url) == before
    assert _version(url) == [(TARGET,)]
