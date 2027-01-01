"""Migration 0019 against a real MySQL: the self-service content's draft, every version and every upload.

The tests of the migration build a database at 0018 and upgrade to 0019 by
name rather than to head, so a later migration does not change what is checked
here. Checked against DESIGN_SELF_SERVICE_CONTENT.md section 15.5: the three
new tables column for column, every table already there as it was, a run
again or after a failure ending where one run does, and downgrading refused
while any of the three has a row.

The CHECKs across columns and the unique keys are tested here too, at head,
each with rows it takes and rows it refuses; the CHECKs of one column's values
are test_tenancy_db's, which also makes sure every CHECK is tested somewhere.
So are the JSON written through the models, and a draft and a version as large
as the design lets them be.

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
from tests.test_business_systems_migration import (
    AT,
    ID,
    NULL_AT,
    PRIMARY,
    _add,
    _check_refused,
    _duplicate,
    _refused,
    _text,
)
from tests.test_capability_packs_migration import acceptance_row
from tests.test_last_customer_message_migration import _constraints
from tests.test_link_hosts_migration import HOSTS, _at_0017
from tests.test_migrations import (
    BACKEND,
    CONTENT_TABLES,
    LATER,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    at_head,
    bot_row,
    migrate,
    tenant_row,
)
from tests.test_webchat_channel_migration import _columns, _foreign_keys

TARGET = "0019"
PREVIOUS = "0018"
ER_BAD_NULL_ERROR = 1048
ER_CHECK_CONSTRAINT_DUP_NAME = 3822

TENANT = "tenant"
INTEGRATION = "integration"
CONTENT, VERSION, UPLOAD = CONTENT_TABLES
# The CHECKs across columns, tested below; test_tenancy_db counts them as tested.
CHECK_REVISION = "ck_bot_content_check_revision"
CHECK_REASON = "ck_bot_content_check_reason"
DRAFT_BY = "ck_bot_content_draft_by"
SOURCE_VERSION = "ck_bot_content_version_source_version"
TEMPLATE_VERSION = "ck_bot_content_version_template_version"
VERSION_CONTENT = "ck_bot_content_version_content"
READY = "ck_content_upload_ready"
ERROR_CODE = "ck_content_upload_error_code"
FINISHED_AT = "ck_content_upload_finished_at"
EXPIRES_AT = "ck_content_upload_expires_at"
CONTENT_CHECKS = (
    CHECK_REVISION,
    CHECK_REASON,
    DRAFT_BY,
    SOURCE_VERSION,
    TEMPLATE_VERSION,
    VERSION_CONTENT,
    READY,
    ERROR_CODE,
    FINISHED_AT,
    EXPIRES_AT,
)

# Section 15.2's document with nothing in it, and a `BotConfig` cut short.
EMPTY_DRAFT = {
    "company": {"name": "", "about": "", "addresses": [], "phone": "", "email": "", "website": "", "sources": {}},
    "hours": {"regular": "", "holidays": "", "sources": {}},
    "products": [],
    "faq": [],
    "policies": [],
    "voice": {"name": "", "tone": "warm", "handover_topics": []},
}
CONFIG = {"id": "retail", "name": "Kedai Bunga", "tools": ["request_human_help"]}
RESULT = json.dumps({"pages": 1, "per_page": [3], "scanned": False, "items": []})

COUNT = ("int unsigned", "NO", None, "", None)
NULL_COUNT = ("int unsigned", "YES", None, "", None)
FLAG = ("tinyint(1)", "NO", None, "", None)
NULL_FLAG = ("tinyint(1)", "YES", None, "", None)
# Looked up in the database rather than written here: the same as a column already there.
JSON_COLUMN = ("integration", "manifest")
REQUIRED_JSON_COLUMN = ("integration_acceptance", "checks")

# Section 15.5, table by table, in its order.
NEW_COLUMNS = {
    CONTENT: {
        "id": PRIMARY,
        "tenant_id": ID,
        "bot_key": _text(32),
        "managed_by": _text(16),
        "draft": REQUIRED_JSON_COLUMN,
        "revision": ("int unsigned", "NO", "0", "", None),
        "draft_by": _text(32, "YES"),
        "draft_by_staff": NULL_FLAG,
        "draft_at": NULL_AT,
        "live_version": NULL_COUNT,
        "check_state": _text(16, "YES"),
        "check_revision": NULL_COUNT,
        "check_reason": _text(32, "YES"),
        "checked_at": NULL_AT,
        "conflicts": JSON_COLUMN,
        "dismissed": JSON_COLUMN,
        "suspected": JSON_COLUMN,
        "seen": JSON_COLUMN,
        "restricted_sales": JSON_COLUMN,
        "created_at": AT,
        "updated_at": AT,
    },
    VERSION: {
        "id": PRIMARY,
        "tenant_id": ID,
        "version": COUNT,
        "content": JSON_COLUMN,
        "config": REQUIRED_JSON_COLUMN,
        "source": _text(16),
        "source_version": NULL_COUNT,
        "template_version": ("smallint unsigned", "YES", None, "", None),
        "username": _text(32, "YES"),
        "platform_staff": FLAG,
        "conflicts_checked": NULL_FLAG,
        "opened": REQUIRED_JSON_COLUMN,
        "created_at": AT,
    },
    UPLOAD: {
        "id": PRIMARY,
        "tenant_id": ID,
        "username": _text(32),
        "platform_staff": FLAG,
        "filename": _text(255),
        "kind": _text(16),
        "size_bytes": COUNT,
        "status": _text(16),
        "result": JSON_COLUMN,
        "closed": _text(16, "YES"),
        "error_code": _text(32, "YES"),
        "started_at": AT,
        "finished_at": NULL_AT,
        "expires_at": NULL_AT,
    },
}
NEW_INDEXES = {
    CONTENT: {"PRIMARY": (True, ["id"]), "uq_bot_content_tenant_id": (True, ["tenant_id"])},
    VERSION: {
        "PRIMARY": (True, ["id"]),
        "uq_bot_content_version_tenant_id_version": (True, ["tenant_id", "version"]),
    },
    UPLOAD: {
        "PRIMARY": (True, ["id"]),
        "idx_content_upload_started_at": (False, ["started_at"]),
        # MySQL's own, for the one foreign key no index begins with.
        "fk_content_upload_tenant_id": (False, ["tenant_id"]),
    },
}
NEW_FOREIGN_KEYS = {table: {(f"fk_{table}_tenant_id", "tenant_id", TENANT, "RESTRICT")} for table in CONTENT_TABLES}
NEW_CHECKS = {
    CONTENT: {"ck_bot_content_managed_by", "ck_bot_content_check_state", CHECK_REVISION, CHECK_REASON, DRAFT_BY},
    VERSION: {
        "ck_bot_content_version_source",
        "ck_bot_content_version_version",
        SOURCE_VERSION,
        TEMPLATE_VERSION,
        VERSION_CONTENT,
    },
    UPLOAD: {
        "ck_content_upload_kind",
        "ck_content_upload_status",
        "ck_content_upload_closed",
        READY,
        ERROR_CODE,
        FINISHED_AT,
        EXPIRES_AT,
    },
}


def content_row(tenant_id: int, bot_key: str = "retail", **overrides) -> dict:
    """A tenant's content as first handed to the page: an empty draft, never changed, checked or published."""
    row = {
        "tenant_id": tenant_id,
        "bot_key": bot_key,
        "managed_by": "page",
        "draft": json.dumps(EMPTY_DRAFT),
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    return {**row, **overrides}


def version_row(tenant_id: int, version: int = 1, **overrides) -> dict:
    """A version a supervisor published, checked for conflicts, with no restricted category open."""
    row = {
        "tenant_id": tenant_id,
        "version": version,
        "content": json.dumps(EMPTY_DRAFT),
        "config": json.dumps(CONFIG),
        "source": "publish",
        "template_version": 1,
        "username": "alice",
        "platform_staff": 0,
        "conflicts_checked": 1,
        "opened": "[]",
        "created_at": MOMENT,
    }
    return {**row, **overrides}


# A handover's version: no content, no template, made by a command.
HANDED_OVER = {
    "source": "handover",
    "content": None,
    "template_version": None,
    "username": None,
    "platform_staff": 1,
    "conflicts_checked": None,
}


def upload_row(tenant_id: int, **overrides) -> dict:
    """A supervisor's PDF, still being read."""
    row = {
        "tenant_id": tenant_id,
        "username": "alice",
        "platform_staff": 0,
        "filename": "menu-lotus-pond.pdf",
        "kind": "pdf",
        "size_bytes": 204800,
        "status": "processing",
        "started_at": MOMENT,
    }
    return {**row, **overrides}


def _at_0018(url, monkeypatch) -> str:
    """0017's test database at 0018, with an integration's hosts and a result of a pack beyond the first three."""
    _at_0017(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    [(shop,)] = _select(url, f"SELECT MIN(id) FROM {INTEGRATION}")
    _execute(url, f"UPDATE {INTEGRATION} SET link_hosts = '{HOSTS}' WHERE id = {shop}")
    _add(url, "integration_acceptance", acceptance_row(shop, "delivery"))
    return url


def _shapes(url) -> dict[str, dict[str, tuple]]:
    """NEW_COLUMNS with the columns looked up filled in."""
    looked_up = (JSON_COLUMN, REQUIRED_JSON_COLUMN)
    found = {table: _columns(url, table) for table, _ in looked_up}
    return {
        table: {
            column: found[shape[0]][shape[1]] if shape in looked_up else shape for column, shape in columns.items()
        }
        for table, columns in NEW_COLUMNS.items()
    }


def _tables(url) -> set[str]:
    return {table for (table,) in _select(url, "SHOW TABLES")}


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0018(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0018():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


def test_the_models_keep_the_designs_values():
    assert models.CONTENT_MANAGERS == ("page", "command")
    assert models.CHECK_STATES == ("waiting", "checking", "done", "unavailable")
    assert models.VERSION_SOURCES == ("publish", "restore", "handover", "rebuild")
    assert models.UPLOAD_KINDS == ("xlsx", "pdf", "docx")
    assert models.UPLOAD_STATUSES == ("processing", "ready", "failed")
    assert models.UPLOAD_CLOSED == ("applied", "discarded", "expired")


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
def test_the_new_tables_are_section_15_5s(migrated):
    shapes = _shapes(migrated)

    for table in CONTENT_TABLES:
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
    assert shapes[CONTENT]["conflicts"][:3] == ("json", "YES", None)
    assert shapes[CONTENT]["draft"][:3] == ("json", "NO", None)
    # The same as the bot's own.
    assert shapes[CONTENT]["bot_key"] == _columns(migrated, "bot")["bot_key"]


@pytest.mark.integration
def test_every_table_column_index_and_row_already_there_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    assert not set(CONTENT_TABLES) & set(snapshot)

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert _version(before) == [(TARGET,)]
    assert set(after) == set(snapshot) | set(CONTENT_TABLES)
    # SHOW CREATE TABLE and every row: each column, index, key and CHECK of each table.
    others = set(snapshot) - {VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    for table in CONTENT_TABLES:
        assert after[table][1] == [], table


@pytest.mark.integration
def test_the_code_from_before_writes_a_tenant_and_a_bot_as_it_did(migrated):
    tenant = _add(migrated, TENANT, tenant_row("third-shop"))
    _add(migrated, "bot", bot_row(tenant, "third-bot"))

    assert _select(migrated, "SELECT COUNT(*) FROM bot WHERE tenant_id = %s", (tenant,)) == [(1,)]
    for table in CONTENT_TABLES:
        assert _select(migrated, f"SELECT COUNT(*) FROM {table}") == [(0,)], table


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
def test_run_again_once_done_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _snapshot(migrated)
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _snapshot(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("taken", "made"),
    [
        # A CHECK name of each table in turn: the tables before it are made, and none after.
        ("ck_bot_content_managed_by", 0),
        ("ck_bot_content_version_source", 1),
        ("ck_content_upload_kind", 2),
    ],
    ids=CONTENT_TABLES,
)
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch, taken, made):
    url = _at_0018(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)
    url = _at_0018(mysql_url, monkeypatch)
    # CHECK names are one namespace per database. Not on `id`: MySQL lets no
    # CHECK name an AUTO_INCREMENT column.
    _execute(url, f"ALTER TABLE {TENANT} ADD CONSTRAINT {taken} CHECK (slug <> '')")
    structure = _structure(url)

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "BotContentMigrationError"
    assert re.fullmatch(
        rf"migration 0019 failed at create table {CONTENT_TABLES[made]}: \w+, MySQL error {ER_CHECK_CONSTRAINT_DUP_NAME}",
        str(error),
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    assert _tables(url) & set(CONTENT_TABLES) == set(CONTENT_TABLES[:made])
    assert {table: shape for table, shape in _structure(url).items() if table not in CONTENT_TABLES} == structure
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, f"ALTER TABLE {TENANT} DROP CHECK {taken}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- downgrading ---------------------------------------------------------------------------------


def _first_tenant(url) -> int:
    [(tenant,)] = _select(url, f"SELECT MIN(id) FROM {TENANT}")
    return tenant


def _a_content(url) -> tuple[str, list[int]]:
    return CONTENT, [_add(url, CONTENT, content_row(_first_tenant(url), live_version=2))]


def _two_versions(url) -> tuple[str, list[int]]:
    tenant = _first_tenant(url)
    return VERSION, [
        _add(url, VERSION, version_row(tenant, 1, **HANDED_OVER)),
        _add(url, VERSION, version_row(tenant, 2)),
    ]


def _an_upload(url) -> tuple[str, list[int]]:
    return UPLOAD, [_add(url, UPLOAD, upload_row(_first_tenant(url)))]


# In the order the refusal names them: the order the tables are built in.
ROWS = {"a-content": _a_content, "two-versions": _two_versions, "an-upload": _an_upload}


@pytest.mark.integration
@pytest.mark.parametrize("made", [[name] for name in ROWS] + [list(ROWS)], ids=[*ROWS, "all"])
def test_downgrading_is_refused_while_any_of_the_three_has_a_row(migrated, monkeypatch, made):
    found = [ROWS[name](migrated) for name in made]
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "BotContentDowngradeRefused"
    assert error.__cause__ is None
    assert _snapshot(migrated) == snapshot
    assert _version(migrated) == [(TARGET,)]
    assert str(error) == (
        "migration 0019 will not downgrade, and changed nothing: "
        + "; ".join(f"{table} id(s) {', '.join(map(str, ids))} are still there" for table, ids in found)
        + ", and 0018 has no place for them"
    )
    # The deployment log is public: nothing of a tenant, its content or its uploads but ids.
    private = (
        _select(migrated, f"SELECT slug, name FROM {TENANT}")
        + _select(migrated, f"SELECT bot_key, draft FROM {CONTENT}")
        + _select(migrated, f"SELECT content, config, username FROM {VERSION}")
        + _select(migrated, f"SELECT username, filename FROM {UPLOAD}")
    )
    for value in {value for row in private for value in row if isinstance(value, str)}:
        assert value not in str(error), value


@pytest.mark.integration
def test_downgrading_without_a_row_gives_0018_back_and_upgrading_again_0019(before, monkeypatch):
    at_0018 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0019 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0018
    assert _version(before) == [(PREVIOUS,)]

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0019


@pytest.mark.integration
def test_a_downgrade_run_again_once_done_ends_where_one_run_does(before, monkeypatch):
    at_0018 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0018


# --- the unique keys and the CHECKs across columns, at head ---------------------------------------------


@pytest.fixture
def world(mysql_url, monkeypatch) -> dict:
    """At head: a tenant."""
    at_head(monkeypatch, mysql_url, "demo")
    return {"url": mysql_url, "tenant": _add(mysql_url, TENANT, tenant_row("acuven"))}


def _tenant(url, n: int) -> int:
    return _add(url, TENANT, tenant_row(f"shop-{n}"))


@pytest.mark.integration
def test_one_content_row_for_each_tenant(world):
    url, tenant = world["url"], world["tenant"]
    _add(url, CONTENT, content_row(tenant))
    # Another tenant's, of the same bot key.
    _add(url, CONTENT, content_row(_tenant(url, 1)))

    _duplicate(_refused(url, CONTENT, content_row(tenant, "food")), "uq_bot_content_tenant_id")
    assert _select(url, f"SELECT COUNT(*) FROM {CONTENT}") == [(2,)]


@pytest.mark.integration
def test_each_version_number_once_in_a_tenant(world):
    url, tenant = world["url"], world["tenant"]
    _add(url, VERSION, version_row(tenant, 1))
    _add(url, VERSION, version_row(tenant, 2))
    _add(url, VERSION, version_row(_tenant(url, 1), 1))

    _duplicate(_refused(url, VERSION, version_row(tenant, 1, **HANDED_OVER)), "uq_bot_content_version_tenant_id_version")
    assert _select(url, f"SELECT COUNT(*) FROM {VERSION}") == [(3,)]


# Each of the content's CHECKs across columns: (rows it takes, rows it refuses).
CONTENT_CASES = {
    CHECK_REVISION: (
        [{}, {"check_state": "waiting", "check_revision": 0}, {"check_state": "checking", "check_revision": 4}],
        {
            "a-state-without-its-revision": {"check_state": "waiting"},
            "a-revision-without-a-state": {"check_revision": 3},
        },
    ),
    CHECK_REASON: (
        [
            {"check_state": "unavailable", "check_revision": 1, "check_reason": "not_built", "checked_at": MOMENT},
            {"check_state": "done", "check_revision": 1, "checked_at": MOMENT},
        ],
        {
            "unavailable-without-a-reason": {"check_state": "unavailable", "check_revision": 1},
            "done-with-a-reason": {"check_state": "done", "check_revision": 1, "check_reason": "not_built"},
            "waiting-with-a-reason": {"check_state": "waiting", "check_revision": 1, "check_reason": "not_built"},
            "a-reason-without-a-state": {"check_reason": "not_built"},
        },
    ),
    DRAFT_BY: (
        [
            {},
            {"draft_by": "alice", "draft_by_staff": 0, "draft_at": MOMENT, "revision": 1},
            {"draft_by": "acuven-ops", "draft_by_staff": 1, "draft_at": MOMENT, "revision": 2},
        ],
        {
            "only-who": {"draft_by": "alice"},
            "only-staff": {"draft_by_staff": 0},
            "only-when": {"draft_at": MOMENT},
            "without-when": {"draft_by": "alice", "draft_by_staff": 0},
            "without-staff": {"draft_by": "alice", "draft_at": MOMENT},
            "without-who": {"draft_by_staff": 1, "draft_at": MOMENT},
        },
    ),
}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("check", "refused"),
    [(check, refused) for check, (_, cases) in CONTENT_CASES.items() for refused in cases.values()],
    ids=[f"{check}-{name}" for check, (_, cases) in CONTENT_CASES.items() for name in cases],
)
def test_a_contents_check_takes_its_rows_and_refuses_the_rest(world, check, refused):
    url = world["url"]
    taken, _ = CONTENT_CASES[check]
    # One row a tenant: each taken one in a tenant of its own.
    for n, values in enumerate(taken):
        _add(url, CONTENT, content_row(_tenant(url, n), **values))

    _check_refused(_refused(url, CONTENT, content_row(world["tenant"], **refused)), check)
    assert _select(url, f"SELECT COUNT(*) FROM {CONTENT}") == [(len(taken),)]


VERSION_CASES = {
    SOURCE_VERSION: (
        [
            {"source": "restore", "source_version": 1},
            {"source": "restore", "source_version": 2, **{k: v for k, v in HANDED_OVER.items() if k != "source"}},
            {"source": "rebuild"},
        ],
        {
            "a-restore-from-nowhere": {"source": "restore"},
            "a-publish-from-a-version": {"source_version": 1},
            "a-rebuild-from-a-version": {"source": "rebuild", "source_version": 1},
            "a-handover-from-a-version": {**HANDED_OVER, "source_version": 1},
        },
    ),
    TEMPLATE_VERSION: (
        [{}, dict(HANDED_OVER), {"source": "restore", "source_version": 1, "content": None, "template_version": None}],
        {
            "content-without-its-template": {"template_version": None},
            "a-template-without-content": {"source": "restore", "source_version": 1, "content": None},
            # JSON's null is content there, not empty.
            "jsons-null-without-a-template": {
                "source": "restore", "source_version": 1, "content": "null", "template_version": None,
            },
        },
    ),
    VERSION_CONTENT: (
        [dict(HANDED_OVER), {"source": "restore", "source_version": 1}, {"source": "rebuild"}],
        {
            "a-handover-with-content": {**HANDED_OVER, "content": json.dumps(EMPTY_DRAFT), "template_version": 1},
            "a-publish-without": {"content": None, "template_version": None},
            "a-rebuild-without": {"source": "rebuild", "content": None, "template_version": None},
        },
    ),
}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("check", "refused"),
    [(check, refused) for check, (_, cases) in VERSION_CASES.items() for refused in cases.values()],
    ids=[f"{check}-{name}" for check, (_, cases) in VERSION_CASES.items() for name in cases],
)
def test_a_versions_check_takes_its_rows_and_refuses_the_rest(world, check, refused):
    url, tenant = world["url"], world["tenant"]
    taken, _ = VERSION_CASES[check]
    for number, values in enumerate(taken, start=1):
        _add(url, VERSION, version_row(tenant, number, **values))

    _check_refused(_refused(url, VERSION, version_row(tenant, 100, **refused)), check)
    assert _select(url, f"SELECT COUNT(*) FROM {VERSION}") == [(len(taken),)]


# An upload as it is at each point: read, being checked, applied, and failed.
PROCESSING = {}
TO_CHECK = {"status": "ready", "finished_at": MOMENT, "result": RESULT, "expires_at": LATER}
CLEARED = {"status": "ready", "finished_at": MOMENT, "closed": "applied"}
FAILED = {"status": "failed", "finished_at": MOMENT, "error_code": "scanned_too_large"}
EVERY_POINT = [
    PROCESSING,
    TO_CHECK,
    CLEARED,
    {**CLEARED, "closed": "discarded"},
    {**CLEARED, "closed": "expired"},
    FAILED,
]
UPLOAD_REFUSED = {
    READY: {
        "ready-with-neither": {"status": "ready", "finished_at": MOMENT},
        "ready-with-both": {**TO_CHECK, "closed": "applied"},
        "processing-with-a-result": {"result": RESULT, "expires_at": LATER},
        "processing-closed": {"closed": "discarded"},
        "failed-with-a-result": {**FAILED, "result": RESULT, "expires_at": LATER},
        "failed-closed": {**FAILED, "closed": "expired"},
    },
    ERROR_CODE: {
        "failed-without-one": {**FAILED, "error_code": None},
        "ready-with-one": {**TO_CHECK, "error_code": "unreadable"},
        "processing-with-one": {"error_code": "unreadable"},
    },
    FINISHED_AT: {
        "processing-finished": {"finished_at": MOMENT},
        "failed-unfinished": {**FAILED, "finished_at": None},
        "ready-unfinished": {**CLEARED, "finished_at": None},
    },
    EXPIRES_AT: {
        "a-result-that-never-expires": {**TO_CHECK, "expires_at": None},
        # JSON's null is a result there, not empty.
        "jsons-null-that-never-expires": {**TO_CHECK, "result": "null", "expires_at": None},
        "cleared-and-expiring": {**CLEARED, "expires_at": LATER},
        "processing-and-expiring": {"expires_at": LATER},
    },
}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("check", "refused"),
    [(check, refused) for check, cases in UPLOAD_REFUSED.items() for refused in cases.values()],
    ids=[f"{check}-{name}" for check, cases in UPLOAD_REFUSED.items() for name in cases],
)
def test_an_uploads_check_takes_every_point_and_refuses_the_rest(world, check, refused):
    url, tenant = world["url"], world["tenant"]
    for values in EVERY_POINT:
        _add(url, UPLOAD, upload_row(tenant, **values))

    _check_refused(_refused(url, UPLOAD, upload_row(tenant, **refused)), check)
    assert _select(url, f"SELECT COUNT(*) FROM {UPLOAD}") == [(len(EVERY_POINT),)]


# --- through the models, at head ---------------------------------------------------------------


def _engine(url):
    return db.engine_from_url(url, feature="the tests")


@pytest.mark.integration
def test_none_written_through_the_models_is_sqls_null_not_jsons(world):
    url, tenant = world["url"], world["tenant"]
    content, version, upload = (models.BotContent.__table__, models.BotContentVersion.__table__, models.ContentUpload.__table__)
    nullable = ("conflicts", "dismissed", "suspected", "seen", "restricted_sales")
    engine = _engine(url)
    try:
        with engine.begin() as connection:
            made = connection.execute(
                sa.insert(content).values(
                    **content_row(tenant, draft=EMPTY_DRAFT), **dict.fromkeys(nullable, None)
                )
            ).inserted_primary_key[0]
            handed = connection.execute(
                sa.insert(version).values(**version_row(tenant, 1, config=CONFIG, opened=[], **HANDED_OVER))
            ).inserted_primary_key[0]
            read = connection.execute(
                sa.insert(upload).values(**upload_row(tenant, result=None))
            ).inserted_primary_key[0]
            # Written, then cleared again, as a result is once applied.
            connection.execute(
                sa.update(content).where(content.c.id == made).values(**dict.fromkeys(nullable, {"a": 1}))
            )
            connection.execute(sa.update(content).where(content.c.id == made).values(**dict.fromkeys(nullable, None)))
            connection.execute(sa.update(upload).where(upload.c.id == read).values(**{**TO_CHECK, "result": {"pages": 1}}))
            connection.execute(sa.update(upload).where(upload.c.id == read).values(**CLEARED, result=None, expires_at=None))
    finally:
        engine.dispose()

    assert _select(url, f"SELECT {', '.join(f'{column} IS NULL' for column in nullable)} FROM {CONTENT}") == [
        (1,) * len(nullable)
    ]
    assert _select(url, f"SELECT content IS NULL FROM {VERSION} WHERE id = %s", (handed,)) == [(1,)]
    assert _select(url, f"SELECT result IS NULL, closed FROM {UPLOAD} WHERE id = %s", (read,)) == [(1, "applied")]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("table", "values"),
    [
        (CONTENT, {"draft": None}),
        (VERSION, {"config": None}),
        (VERSION, {"opened": None}),
    ],
    ids=["a-draft", "a-config", "the-categories-opened"],
)
def test_none_written_through_the_models_to_a_required_json_is_refused(world, table, values):
    url, tenant = world["url"], world["tenant"]
    rows = {
        CONTENT: content_row(tenant, draft=EMPTY_DRAFT),
        VERSION: version_row(tenant, 1, content=EMPTY_DRAFT, config=CONFIG, opened=[]),
    }
    engine = _engine(url)
    try:
        with pytest.raises(sa.exc.IntegrityError) as refused:
            with engine.begin() as connection:
                connection.execute(sa.insert(models.Base.metadata.tables[table]).values(**{**rows[table], **values}))
    finally:
        engine.dispose()

    assert refused.value.orig.args[0] == ER_BAD_NULL_ERROR
    assert _select(url, f"SELECT COUNT(*) FROM {table}") == [(0,)]


# What the design lets in: a draft of 200 KB, a published version of 120 KB.
KB = 1024
NAME = "花开 Kedai Bunga 🌸"


def _size(document: dict) -> int:
    return len(json.dumps(document, ensure_ascii=False).encode("utf-8"))


def _document(size: int) -> dict:
    """Section 15.2's document, in Chinese, Malay and emoji, of at least `size` bytes as UTF-8 JSON."""
    document = json.loads(json.dumps(EMPTY_DRAFT))
    document["company"].update(name=NAME, about="我们在怡保卖鲜花 💐 sejak 1998.\n欢迎光临！", addresses=["怡保旧街场 12 号"])
    document["company"]["sources"] = {"name": {"kind": "typed", "by": "alice"}}
    document["hours"].update(regular="星期一至六 9am–7pm ⏰", holidays="公众假期休息")
    document["faq"].append(
        {"id": "a" * 12, "question": "可以送货吗？🚚", "answer": "Boleh, RM 10 dalam Ipoh.", "source": {"kind": "typed", "by": "alice"}}
    )
    n = 0
    while _size(document) < size:
        n += 1
        document["products"].append(
            {
                "id": f"{n:012x}",
                "name": f"玫瑰花束 {n} 号 🌹",
                "category": "花束 Jambangan",
                "price": f"RM {n}.90 起",
                "description": "每一束都是当天早上从金马仑送来的，配送到府 🚚💐。" * 8,
                "restricted": None,
                "source": {"kind": "file", "name": "价目表.pdf", "page": n % 20 + 1, "edited_by": "alice"},
            }
        )
    return document


@pytest.mark.integration
def test_a_draft_of_200_kb_and_a_version_of_120_kb_come_back_as_they_went_in(world):
    url, tenant = world["url"], world["tenant"]
    draft, published = _document(200 * KB), _document(120 * KB)
    assert _size(draft) >= 200 * KB and _size(published) >= 120 * KB
    content, version = models.BotContent.__table__, models.BotContentVersion.__table__
    engine = _engine(url)
    try:
        with engine.begin() as connection:
            made = connection.execute(sa.insert(content).values(**content_row(tenant, draft=draft))).inserted_primary_key[0]
            published_id = connection.execute(
                sa.insert(version).values(**version_row(tenant, 1, content=published, config=CONFIG, opened=[]))
            ).inserted_primary_key[0]
        with engine.connect() as connection:
            [read_draft] = connection.execute(sa.select(content.c.draft).where(content.c.id == made)).scalars()
            [read_content] = connection.execute(sa.select(version.c.content).where(version.c.id == published_id)).scalars()
    finally:
        engine.dispose()

    assert read_draft == draft
    assert read_content == published
    # As MySQL itself holds them: the characters of four bytes are not replaced.
    assert _select(url, f"SELECT draft->>'$.company.name' FROM {CONTENT}") == [(NAME,)]
    assert _select(url, f"SELECT content->>'$.products[0].name' FROM {VERSION}") == [("玫瑰花束 1 号 🌹",)]
