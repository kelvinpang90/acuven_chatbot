"""Opening, resetting, disabling and enabling workbench accounts; expiry, role and notify number (CHAT-TASK-043).

DESIGN_WORKBENCH.md sections 4.2, 4.3, 5.1, 5.4, 5.10 and 10. What is refused
before the database is touched is a unit test; the rest is marked
`integration` and starts from an empty database migrated to head, with a
tenant whose accounts are written straight in, their digest made once, since
each scrypt costs a noticeable fraction of a second. The tests of logins and
operations side by side run them in threads, one held at a known point while
the other is watched to wait. Addresses and numbers are plainly examples.
Taking back a disabled account's conversations, expiring accounts and the
last supervisor's rule (CHAT-TASK-052) are test_workbench_account_reclaim.py's;
here they are only the unit tests of the rule, without a database.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import ast
import json
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.tenancy import service
from app.workbench import accounts, auth, sessions
from tests.test_migrations import MOMENT, account_row, at_head, insert, raw, session_row, tenant_row

NOW = datetime(2026, 12, 13, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 13, 10, 0, 0, 123000)
LATER = NOW_MS + timedelta(minutes=1)
SEEDED = datetime.fromisoformat(MOMENT)
SLUG = "first-example"
OTHER_SLUG = "other-example"
ACTOR = "kelvin"
REASON = "Ticket 42: the customer's manager asked for it"
PASSWORD = "correct horse battery"
NEW_PASSWORD = "a brand new passphrase"
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"
OTHER_DIGITS = "60198765432"
SOURCE = "203.0.113.7"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


def _spelled(at: datetime) -> str:
    """A moment as config_change's `changes` spells it."""
    return at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _arguments(username="alice", now=NOW, **more) -> dict:
    return {"actor": ACTOR, "reason": REASON, "slug": SLUG, "username": username, "now": now, **more}


# -- refused before the database -----------------------------------------------------

OPERATIONS = [
    pytest.param(accounts.create_account, {"role": "agent", "password": PASSWORD}, id="create"),
    pytest.param(accounts.reset_password, {"password": PASSWORD}, id="reset_password"),
    pytest.param(accounts.disable_account, {}, id="disable"),
    pytest.param(accounts.enable_account, {}, id="enable"),
    pytest.param(accounts.set_expiry, {"expires_in_days": 7}, id="set_expiry"),
    pytest.param(accounts.set_role, {"role": "supervisor"}, id="set_role"),
    pytest.param(accounts.set_notify_number, {"number": NUMBER}, id="set_notify_number"),
]


@pytest.mark.parametrize("operation, specific", OPERATIONS)
@pytest.mark.parametrize(
    "common, kind",
    [
        ({"actor": ""}, accounts.INVALID_ACTOR),
        ({"actor": "k" * 65}, accounts.INVALID_ACTOR),
        ({"actor": None}, accounts.INVALID_ACTOR),
        ({"reason": ""}, accounts.INVALID_REASON),
        ({"reason": "  \n"}, accounts.INVALID_REASON),
        ({"reason": None}, accounts.INVALID_REASON),
        ({"slug": "First-Example"}, accounts.INVALID_SLUG),
        ({"slug": None}, accounts.INVALID_SLUG),
        ({"username": "a b"}, accounts.INVALID_USERNAME),
        ({"username": "ab"}, accounts.INVALID_USERNAME),
        ({"username": None}, accounts.INVALID_USERNAME),
    ],
)
def test_every_operation_checks_its_common_arguments_first(operation, specific, common, kind):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(accounts.AccountRefused) as refused:
        operation(None, **{**_arguments(), **specific, **common})
    assert refused.value.kind == kind


@pytest.mark.parametrize(
    "operation, arguments, kind",
    [
        (accounts.create_account, {"role": "admin", "password": PASSWORD}, accounts.INVALID_ROLE),
        (accounts.create_account, {"role": None, "password": PASSWORD}, accounts.INVALID_ROLE),
        (accounts.create_account, {"role": "agent", "password": "too short"}, accounts.INVALID_PASSWORD),
        (accounts.create_account, {"role": "agent", "password": "x" * 129}, accounts.INVALID_PASSWORD),
        (accounts.create_account, {"role": "agent", "password": None}, accounts.INVALID_PASSWORD),
        (
            accounts.create_account,
            {"username": "kelvin.tan.01", "role": "agent", "password": "KELVIN.TAN.01"},
            accounts.INVALID_PASSWORD,
        ),
        (accounts.create_account, {"role": "agent", "password": PASSWORD, "platform_staff": True}, accounts.INVALID_EXPIRY),
        *[
            (
                accounts.create_account,
                {"role": "agent", "password": PASSWORD, "platform_staff": True, "expires_in_days": days},
                accounts.INVALID_EXPIRY,
            )
            for days in (0, 31, -1, True, "7", 1.5)
        ],
        (accounts.create_account, {"role": "agent", "password": PASSWORD, "expires_in_days": 7}, accounts.INVALID_EXPIRY),
        (
            accounts.create_account,
            {"role": "agent", "password": PASSWORD, "platform_staff": "yes", "expires_in_days": 7},
            accounts.INVALID_PLATFORM_STAFF,
        ),
        (accounts.reset_password, {"password": "too short"}, accounts.INVALID_PASSWORD),
        *[(accounts.set_expiry, {"expires_in_days": days}, accounts.INVALID_EXPIRY) for days in (0, 31, True, None, "7")],
        (accounts.set_role, {"role": "Supervisor"}, accounts.INVALID_ROLE),
        *[
            (accounts.set_notify_number, {"number": number}, accounts.INVALID_NUMBER)
            for number in ("", "0123456789", "6012345", "6012345678901234", "60 12 abc 6789", 60123456789)
        ],
    ],
)
def test_what_an_operation_cannot_take_is_refused_with_its_kind(operation, arguments, kind):
    with pytest.raises(accounts.AccountRefused) as refused:
        operation(None, **{**_arguments(), **arguments})
    assert refused.value.kind == kind


@pytest.mark.parametrize("password", ["too short", "x" * 129, "KELVIN.TAN.01"])
def test_a_refused_password_is_not_quoted(password):
    with pytest.raises(accounts.AccountRefused) as refused:
        accounts.create_account(None, **_arguments(username="kelvin.tan.01", role="agent", password=password))
    for text in (str(refused.value), repr(refused.value)):
        assert password not in text and password.lower() not in text


@pytest.mark.parametrize("number", ["0123456789", "6012345", "60 12 abc 6789"])
def test_a_refused_number_is_not_quoted(number):
    with pytest.raises(accounts.AccountRefused) as refused:
        accounts.set_notify_number(None, **_arguments(number=number))
    message = str(refused.value)
    assert number not in message and re.sub(r"\D", "", number) not in message
    assert "notify number" in message


def test_a_moment_with_a_timezone_or_none_at_all_is_refused():
    with pytest.raises(ValueError):
        accounts.disable_account(None, **_arguments(now=NOW.replace(tzinfo=timezone.utc)))
    with pytest.raises(TypeError):
        accounts.disable_account(None, **_arguments(now="2026-12-13 10:00:00"))


def test_find_account_checks_the_slug_and_username_first():
    with pytest.raises(accounts.AccountRefused) as refused:
        accounts.find_account(None, slug="First Example", username="alice")
    assert refused.value.kind == accounts.INVALID_SLUG
    with pytest.raises(accounts.AccountRefused) as refused:
        accounts.find_account(None, slug=SLUG, username="a b")
    assert refused.value.kind == accounts.INVALID_USERNAME


def test_every_refusal_is_one_of_the_tenant_services_and_of_a_fixed_kind():
    assert issubclass(accounts.AccountRefused, service.Refused)
    assert len(set(accounts.KINDS)) == len(accounts.KINDS)
    assert accounts.INVALID_NUMBER == "invalid_number"
    assert accounts.LAST_SUPERVISOR == "last_supervisor" and accounts.LAST_SUPERVISOR in accounts.KINDS
    for kind in accounts.KINDS:
        assert re.fullmatch(r"[a-z_]+", kind)


def _someone(id_, role="supervisor", *, disabled=False, staff=False):
    return SimpleNamespace(id=id_, role=role, disabled_at=SEEDED if disabled else None, platform_staff=int(staff))


@pytest.mark.parametrize(
    "account, others, assigning, last",
    [
        pytest.param(_someone(1), [_someone(1)], True, True, id="alone"),
        pytest.param(_someone(1), [_someone(1), _someone(2)], True, False, id="another-supervisor"),
        pytest.param(_someone(1), [_someone(1)], False, False, id="no-channel-assigns"),
        pytest.param(_someone(1), [_someone(1), _someone(2, staff=True)], True, True, id="staff-do-not-count"),
        pytest.param(_someone(1), [_someone(1), _someone(2, disabled=True)], True, True, id="disabled-do-not-count"),
        pytest.param(_someone(1), [_someone(1), _someone(2, "agent")], True, True, id="agents-do-not-count"),
        pytest.param(_someone(1, staff=True), [_someone(1, staff=True)], True, False, id="staff-not-held"),
        pytest.param(_someone(1, "agent"), [_someone(1, "agent")], True, False, id="an-agent"),
        pytest.param(_someone(1, disabled=True), [_someone(1, disabled=True)], True, False, id="already-disabled"),
    ],
)
def test_the_last_supervisor_is_the_only_enabled_one_not_acuven_staffs_while_a_channel_assigns(
    account, others, assigning, last
):
    assert accounts._last_supervisor(account, others, assigning=assigning) is last


@pytest.mark.parametrize(
    "account, others, assigning, linked, last",
    [
        pytest.param(_someone(1), [_someone(1)], False, True, True, id="linked-alone"),
        pytest.param(_someone(1), [_someone(1)], True, True, True, id="assigning-and-linked"),
        pytest.param(_someone(1), [_someone(1), _someone(2)], False, True, False, id="linked-another-supervisor"),
        pytest.param(_someone(1), [_someone(1), _someone(2, staff=True)], False, True, True, id="linked-staff-do-not-count"),
        pytest.param(_someone(1, staff=True), [_someone(1, staff=True)], False, True, False, id="linked-staff-not-held"),
        pytest.param(_someone(1), [_someone(1)], False, False, False, id="neither"),
    ],
)
def test_a_channel_linked_to_the_crm_keeps_the_last_supervisor_as_one_that_assigns(
    account, others, assigning, linked, last
):
    assert accounts._last_supervisor(account, others, assigning=assigning, linked=linked) is last


def test_the_module_reads_no_clock():
    tree = ast.parse(Path(accounts.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}


def test_config_change_is_only_ever_inserted_into():
    source = Path(accounts.__file__).read_text(encoding="utf-8")
    assert "CONFIG_CHANGE.insert(" in source
    assert "CONFIG_CHANGE.update(" not in source and "CONFIG_CHANGE.delete(" not in source
    assert not re.search(r"(?i)\b(update|delete\s+from)\s+`?config_change\b", source)


def test_no_tenant_row_is_locked_exclusively():
    source = Path(accounts.__file__).read_text(encoding="utf-8")
    assert not re.search(r"(?is)FROM tenant\b[^\"]*FOR UPDATE", source)
    assert "with_for_update" not in source


# -- against a database --------------------------------------------------------------


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a command waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the account tests")
    yield engine
    engine.dispose()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _tenant(url, slug=SLUG, **overrides) -> int:
    return _insert(url, "tenant", tenant_row(slug, **overrides))


def _settings(url, tenant, **overrides) -> None:
    _insert(url, "assignment_settings", {"tenant_id": tenant, "updated_at": MOMENT, **overrides})


def _account(url, tenant, username, digest="scrypt$not-a-digest", **overrides) -> int:
    return _insert(url, "workbench_account", account_row(tenant, username, password_hash=digest, **overrides))


def _session(url, tenant, account, token_hash="a" * 64) -> int:
    return _insert(url, "workbench_session", session_row(tenant, account, token_hash))


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _account_of(url, account) -> dict:
    [row] = _rows(url, "SELECT * FROM workbench_account WHERE id = %s", (account,))
    return row


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _notices(url) -> list[tuple]:
    return [
        (row["tenant_id"], row["account_id"], row["kind"], row["subject_account_id"], row["created_at"], row["read_at"])
        for row in _rows(url, "SELECT * FROM workbench_notice ORDER BY id")
    ]


def _live_sessions(url, account) -> int:
    [row] = _rows(
        url, "SELECT COUNT(*) AS n FROM workbench_session WHERE account_id = %s AND revoked_at IS NULL", (account,)
    )
    return row["n"]


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("workbench_account", "id"),
            ("workbench_session", "id"),
            ("workbench_notice", "id"),
            ("config_change", "id"),
            ("assignment_settings", "tenant_id"),
        )
    }


def _run(engine, operation, **arguments):
    """One operation, in the transaction it opens: committed when it returns, rolled back when it raises."""
    return operation(engine, **arguments)


def _refused(engine, operation, kind, **arguments) -> accounts.AccountRefused:
    with pytest.raises(accounts.AccountRefused) as refused:
        _run(engine, operation, **arguments)
    assert refused.value.kind == kind
    return refused.value


def _login(password=PASSWORD, *, username="alice", now=NOW):
    return sessions.login(slug=SLUG, username=username, password=password, source=SOURCE, now=now)


@dataclass(frozen=True)
class Team:
    """A tenant's accounts, by name; `notified` are those a change notifies, in id order."""

    url: str
    tenant: int
    other_tenant: int
    ids: dict[str, int]

    def __getattr__(self, name):
        try:
            return self.ids[name]
        except KeyError:
            raise AttributeError(name) from None

    @property
    def notified(self) -> list[int]:
        return sorted((self.ids["sue"], self.ids["sky"], self.ids["vic"]))


def _team(url, digest, *, with_settings=True, status="active") -> Team:
    tenant = _tenant(url, status=status)
    other = _tenant(url, OTHER_SLUG)
    if with_settings:
        _settings(url, tenant)
    ids = {
        # In this order: alice's id is below sue's, so a range locked past
        # alice's sessions covers where sue's next one goes.
        "alice": _account(url, tenant, "alice", digest),
        "sue": _account(url, tenant, "sue", digest, role="supervisor"),
        "sam": _account(url, tenant, "sam", role="supervisor", disabled_at=SEEDED),
        "pat": _account(url, tenant, "pat", role="supervisor", platform_staff=1, expires_at=NOW_MS - timedelta(days=1)),
        "sky": _account(url, tenant, "sky", digest, role="supervisor", platform_staff=1, expires_at=NOW_MS + timedelta(days=10)),
        "vic": _account(url, tenant, "vic", role="supervisor", notify_number=DIGITS),
        "dan": _account(url, tenant, "dan", disabled_at=SEEDED),
        "olive": _account(url, other, "olive", role="supervisor"),
    }
    return Team(url, tenant, other, ids)


@pytest.fixture
def team(database, digest) -> Team:
    return _team(database, digest)


# -- opening an account --------------------------------------------------------------


@pytest.mark.integration
def test_a_new_account_is_away_with_a_temporary_password_and_recorded(database, engine):
    tenant = _tenant(database)

    result = _run(engine, accounts.create_account, **_arguments(username="Alice", role="agent", password=PASSWORD))

    row = _account_of(database, result.account_id)
    assert result == accounts.AccountChange(row["id"], True, 0, 0)
    temp_expires = NOW_MS + timedelta(hours=72)
    assert {key: row[key] for key in row if key not in ("id", "password_hash")} == {
        "tenant_id": tenant,
        "username": "alice",
        "temp_password_expires_at": temp_expires,
        "role": "agent",
        "platform_staff": 0,
        "expires_at": None,
        "notify_number": None,
        "presence": "away",
        "idle_due_at": None,
        "last_seen_at": None,
        "last_auto_assigned_at": None,
        "created_at": NOW_MS,
        "password_updated_at": NOW_MS,
        "disabled_at": None,
        # Migration 0010's: not bound to a CRM user.
        "crm_user_ref": None,
    }
    assert auth.verify_password(PASSWORD, row["password_hash"])
    [record] = _records(database)
    assert record == {
        "id": record["id"],
        "tenant_id": tenant,
        "actor": ACTOR,
        "action": "workbench_account.create",
        "target_type": "workbench_account",
        "target_id": row["id"],
        "changes": {
            "tenant_id": {"from": None, "to": tenant},
            "username": {"from": None, "to": "alice"},
            "password_hash": "changed",
            "temp_password_expires_at": {"from": None, "to": _spelled(temp_expires)},
            "role": {"from": None, "to": "agent"},
            "platform_staff": {"from": None, "to": False},
            "expires_at": {"from": None, "to": None},
            "presence": {"from": None, "to": "away"},
            "reason": REASON,
        },
        "created_at": NOW_MS,
    }
    login = _login()
    assert login.outcome == sessions.LOGGED_IN and login.session.temporary_password is True


@pytest.mark.integration
def test_the_first_account_makes_the_tenants_settings_row_with_every_default(database, engine):
    tenant = _tenant(database)

    _run(engine, accounts.create_account, **_arguments(role="agent", password=PASSWORD))

    assert _rows(database, "SELECT * FROM assignment_settings") == [
        {
            "tenant_id": tenant,
            "strategy": "round_robin",
            "default_group_id": None,
            "menu_wait_seconds": 120,
            "idle_away_seconds": 900,
            "reply_timeout_seconds": 300,
            "max_auto_assigned": 5,
            "updated_at": NOW_MS,
        }
    ]


@pytest.mark.integration
def test_a_settings_row_already_there_is_left_as_it_is(database, engine):
    tenant = _tenant(database)
    _settings(database, tenant, strategy="least_busy", max_auto_assigned=9)
    before = _rows(database, "SELECT * FROM assignment_settings")

    _run(engine, accounts.create_account, **_arguments(role="agent", password=PASSWORD))
    _run(engine, accounts.create_account, **_arguments(username="bob", role="agent", password=PASSWORD))

    assert _rows(database, "SELECT * FROM assignment_settings") == before


@pytest.mark.integration
def test_an_acuven_staff_account_expires_in_the_days_given(database, engine):
    _tenant(database)

    result = _run(
        engine,
        accounts.create_account,
        **_arguments(username="kelvin.acuven", role="supervisor", password=PASSWORD, platform_staff=True, expires_in_days=30),
    )

    row = _account_of(database, result.account_id)
    assert (row["platform_staff"], row["expires_at"]) == (1, NOW_MS + timedelta(days=30))
    changes = _records(database)[0]["changes"]
    assert changes["platform_staff"] == {"from": None, "to": True}
    assert changes["expires_at"] == {"from": None, "to": _spelled(NOW_MS + timedelta(days=30))}
    # A new supervisor gets the notice about themself.
    assert result.notices == 1
    assert _notices(database) == [
        (row["tenant_id"], row["id"], "account_changed", row["id"], NOW_MS, None)
    ]


@pytest.mark.integration
def test_a_new_account_notifies_the_supervisors(team, engine):
    result = _run(engine, accounts.create_account, **_arguments(username="bob", role="agent", password=PASSWORD))

    assert result.notices == 3
    assert _notices(team.url) == [
        (team.tenant, recipient, "account_changed", result.account_id, NOW_MS, None) for recipient in team.notified
    ]


@pytest.mark.integration
def test_a_username_taken_in_the_tenant_is_refused_but_not_in_another(team, engine):
    before = _everything(team.url)

    _refused(engine, accounts.create_account, accounts.USERNAME_TAKEN, **_arguments(username="ALICE", role="agent", password=PASSWORD))

    assert _everything(team.url) == before
    other = _run(
        engine, accounts.create_account, **{**_arguments(role="agent", password=PASSWORD), "slug": OTHER_SLUG}
    )
    assert _account_of(team.url, other.account_id)["tenant_id"] == team.other_tenant


@pytest.mark.integration
def test_no_account_is_opened_in_a_tenant_not_there_or_closed(database, engine):
    _tenant(database, status="closed")
    before = _everything(database)

    _refused(
        engine, accounts.create_account, accounts.TENANT_NOT_FOUND,
        **{**_arguments(role="agent", password=PASSWORD), "slug": "nobody"},
    )
    refused = _refused(engine, accounts.create_account, accounts.TENANT_CLOSED, **_arguments(role="agent", password=PASSWORD))

    assert "closed" in str(refused)
    # Rolled back with the refusal, the settings row too.
    assert _everything(database) == before


@pytest.mark.integration
@pytest.mark.parametrize("status", ["suspended", "closed"])
def test_on_a_tenant_not_active_every_other_operation_goes_on(database, digest, engine, status):
    team = _team(database, digest, status=status)

    for operation, arguments in (
        (accounts.reset_password, _arguments(password=NEW_PASSWORD)),
        (accounts.disable_account, _arguments()),
        (accounts.enable_account, _arguments()),
        (accounts.set_role, _arguments(role="supervisor")),
        (accounts.set_notify_number, _arguments(number=NUMBER)),
        (accounts.set_expiry, _arguments(username="sky", expires_in_days=3)),
    ):
        assert _run(engine, operation, **arguments).changed

    assert len(_records(team.url)) == 6


@pytest.mark.integration
@pytest.mark.parametrize("operation, specific", OPERATIONS[1:])
def test_an_account_not_there_is_not_found(team, engine, operation, specific):
    before = _everything(team.url)

    _refused(engine, operation, accounts.ACCOUNT_NOT_FOUND, **_arguments(username="nobody", **specific))
    _refused(engine, operation, accounts.TENANT_NOT_FOUND, **{**_arguments(**specific), "slug": "nobody"})
    # olive is the other tenant's.
    _refused(engine, operation, accounts.ACCOUNT_NOT_FOUND, **_arguments(username="olive", **specific))

    assert _everything(team.url) == before


# -- resetting the password ----------------------------------------------------------


@pytest.mark.integration
def test_resetting_the_password_revokes_every_session_and_notifies(team, engine):
    first, second = _login(), _login()
    sue = _login(username="sue")

    result = _run(engine, accounts.reset_password, **_arguments(password=NEW_PASSWORD, now=LATER))

    assert result == accounts.AccountChange(team.alice, True, 2, 3)
    row = _account_of(team.url, team.alice)
    assert auth.verify_password(NEW_PASSWORD, row["password_hash"])
    assert (row["temp_password_expires_at"], row["password_updated_at"]) == (LATER + timedelta(hours=72), LATER)
    assert sessions.current_session(first.token, LATER) is None
    assert sessions.current_session(second.token, LATER) is None
    assert sessions.current_session(sue.token, LATER) == sue.session
    assert _login(now=LATER).outcome == sessions.FAILED
    assert _login(NEW_PASSWORD, now=LATER).session.temporary_password is True
    [record] = _records(team.url)
    assert (record["action"], record["target_id"], record["created_at"]) == (
        "workbench_account.reset_password", team.alice, LATER,
    )
    assert record["changes"] == {
        "password_hash": "changed",
        "temp_password_expires_at": {"from": None, "to": _spelled(LATER + timedelta(hours=72))},
        "password_updated_at": {"from": MOMENT, "to": _spelled(LATER)},
        "reason": REASON,
    }
    assert [notice[1:4] for notice in _notices(team.url)] == [
        (recipient, "account_changed", team.alice) for recipient in team.notified
    ]


@pytest.mark.integration
def test_a_temporary_password_the_username_refuses_is_refused(database, engine):
    tenant = _tenant(database)
    _settings(database, tenant)
    _account(database, tenant, "kelvin.tan.01")
    before = _everything(database)

    _refused(
        engine, accounts.reset_password, accounts.INVALID_PASSWORD,
        **_arguments(username="kelvin.tan.01", password="Kelvin.Tan.01"),
    )

    assert _everything(database) == before


CRM_USER = "0b6a3f7e-2c1d-4e5f-8a9b-1c2d3e4f5a6b"


@pytest.mark.integration
@pytest.mark.parametrize("with_settings", [True, False], ids=["settings-there", "no-settings-yet"])
def test_an_account_bound_to_a_crm_user_has_no_password_to_reset(database, engine, with_settings):
    tenant = _tenant(database)
    if with_settings:
        _settings(database, tenant)
    carl = _account(database, tenant, "carl", None, crm_user_ref=CRM_USER)
    _session(database, tenant, carl)
    before = _everything(database)

    refused = _refused(engine, accounts.reset_password, accounts.CRM_BOUND, **_arguments(username="carl", password=NEW_PASSWORD))

    # Nothing written: no digest, no record, no notice, no session revoked, not even the settings row.
    assert _everything(database) == before
    assert _account_of(database, carl)["password_hash"] is None
    assert "CRM" in str(refused)
    for secret in (NEW_PASSWORD, CRM_USER):
        assert secret not in str(refused) and secret not in repr(refused)


def test_a_bound_account_is_a_kind_of_refusal_of_its_own():
    assert accounts.CRM_BOUND == "crm_bound" and accounts.CRM_BOUND in accounts.KINDS


# -- disabling and enabling ----------------------------------------------------------


@pytest.mark.integration
def test_disabling_revokes_every_session_and_disabling_again_changes_nothing(team, engine):
    login = _login()

    result = _run(engine, accounts.disable_account, **_arguments(now=LATER))

    assert result == accounts.AccountChange(team.alice, True, 1, 3)
    assert _account_of(team.url, team.alice)["disabled_at"] == LATER
    assert sessions.current_session(login.token, LATER) is None
    assert _login(now=LATER).outcome == sessions.FAILED
    [record] = _records(team.url)
    assert record["action"] == "workbench_account.disable"
    assert record["changes"] == {"disabled_at": {"from": None, "to": _spelled(LATER)}, "reason": REASON}
    before = _everything(team.url)

    again = _run(engine, accounts.disable_account, **_arguments(now=LATER + timedelta(hours=1)))

    assert again == accounts.AccountChange(team.alice, False)
    assert _everything(team.url) == before


@pytest.mark.integration
def test_enabling_clears_the_moment_it_was_disabled_at(team, engine, digest):
    result = _run(engine, accounts.enable_account, **_arguments(username="dan"))

    assert result == accounts.AccountChange(team.dan, True, 0, 3)
    assert _account_of(team.url, team.dan)["disabled_at"] is None
    [record] = _records(team.url)
    assert record["action"] == "workbench_account.enable"
    assert record["changes"] == {"disabled_at": {"from": MOMENT, "to": None}, "reason": REASON}


@pytest.mark.integration
def test_a_supervisor_enabled_again_gets_the_notice_about_themself(team, engine):
    result = _run(engine, accounts.enable_account, **_arguments(username="sam"))

    assert result.notices == 4
    assert [notice[1] for notice in _notices(team.url)] == sorted([*team.notified, team.sam])


@pytest.mark.integration
@pytest.mark.parametrize("disabled_at", [None, SEEDED], ids=["not-disabled", "disabled"])
@pytest.mark.parametrize("expires_at", [NOW_MS, NOW_MS - timedelta(days=1)], ids=["at-now", "before"])
def test_an_account_past_its_expiry_is_not_enabled(team, engine, disabled_at, expires_at):
    _account(team.url, team.tenant, "kelvin.acuven", platform_staff=1, expires_at=expires_at, disabled_at=disabled_at)
    before = _everything(team.url)

    refused = _refused(engine, accounts.enable_account, accounts.ACCOUNT_EXPIRED, **_arguments(username="kelvin.acuven"))

    assert "expiry" in str(refused)
    assert _everything(team.url) == before


# -- the expiry ----------------------------------------------------------------------


@pytest.mark.integration
def test_an_acuven_staff_accounts_expiry_is_set_from_now(team, engine, digest):
    login = _login(username="sky")

    result = _run(engine, accounts.set_expiry, **_arguments(username="sky", expires_in_days=1, now=LATER))

    # Not past its expiry: its sessions stay.
    assert result == accounts.AccountChange(team.sky, True, 0, 3)
    assert _account_of(team.url, team.sky)["expires_at"] == LATER + timedelta(days=1)
    assert sessions.current_session(login.token, LATER) == login.session
    [record] = _records(team.url)
    assert record["action"] == "workbench_account.set_expiry"
    assert record["changes"] == {
        "expires_at": {"from": _spelled(NOW_MS + timedelta(days=10)), "to": _spelled(LATER + timedelta(days=1))},
        "reason": REASON,
    }


@pytest.mark.integration
def test_setting_an_expired_accounts_expiry_revokes_its_sessions_and_it_logs_in_again(team, engine, digest):
    staff = _account(
        team.url, team.tenant, "kelvin.acuven", digest, role="supervisor", platform_staff=1,
        expires_at=NOW_MS + timedelta(hours=1),
    )
    old = _login(username="kelvin.acuven")
    expired = NOW_MS + timedelta(hours=2)
    assert _login(username="kelvin.acuven", now=expired).outcome == sessions.FAILED

    result = _run(engine, accounts.set_expiry, **_arguments(username="kelvin.acuven", expires_in_days=30, now=expired))

    # Not disabled: no sooner set, it logs in, and its own notice says so.
    assert result == accounts.AccountChange(staff, True, 1, 4)
    assert _live_sessions(team.url, staff) == 0
    assert sessions.current_session(old.token, expired) is None
    assert _login(username="kelvin.acuven", now=expired).outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_only_an_acuven_staff_account_has_an_expiry(team, engine):
    before = _everything(team.url)
    _refused(engine, accounts.set_expiry, accounts.NOT_PLATFORM_STAFF, **_arguments(username="sue", expires_in_days=7))
    assert _everything(team.url) == before


# -- the role ------------------------------------------------------------------------


@pytest.mark.integration
def test_an_agent_made_a_supervisor_gets_the_notice_about_themself(team, engine):
    login = _login()

    result = _run(engine, accounts.set_role, **_arguments(role="supervisor"))

    assert result == accounts.AccountChange(team.alice, True, 0, 4)
    assert _account_of(team.url, team.alice)["role"] == "supervisor"
    # The role is read at each request: the session holds it at once.
    assert sessions.current_session(login.token, NOW).role == "supervisor"
    assert [notice[1] for notice in _notices(team.url)] == sorted([*team.notified, team.alice])
    [record] = _records(team.url)
    assert record["changes"] == {"role": {"from": "agent", "to": "supervisor"}, "reason": REASON}


@pytest.mark.integration
def test_a_supervisor_made_an_agent_loses_the_notify_number_in_the_same_record(team, engine):
    result = _run(engine, accounts.set_role, **_arguments(username="vic", role="agent"))

    row = _account_of(team.url, team.vic)
    assert (row["role"], row["notify_number"]) == ("agent", None)
    # No longer a supervisor: not notified about it.
    assert result.notices == 2
    [record] = _records(team.url)
    assert record["action"] == "workbench_account.set_role"
    assert record["changes"] == {
        "role": {"from": "supervisor", "to": "agent"},
        "notify_number": "changed",
        "reason": REASON,
    }
    assert DIGITS not in json.dumps(record["changes"])


@pytest.mark.integration
def test_a_supervisor_without_a_number_made_an_agent_records_only_the_role(team, engine):
    _run(engine, accounts.set_role, **_arguments(username="sue", role="agent"))
    assert _records(team.url)[0]["changes"] == {"role": {"from": "supervisor", "to": "agent"}, "reason": REASON}


# -- the notify number ---------------------------------------------------------------


@pytest.mark.integration
def test_a_supervisors_number_is_stored_as_digits_and_recorded_only_as_changed(team, engine):
    result = _run(engine, accounts.set_notify_number, **_arguments(username="sue", number=NUMBER))

    assert result == accounts.AccountChange(team.sue, True, 0, 3)
    assert _account_of(team.url, team.sue)["notify_number"] == DIGITS
    [record] = _records(team.url)
    assert record["action"] == "workbench_account.set_notify_number"
    assert record["changes"] == {"notify_number": "changed", "reason": REASON}

    replaced = _run(engine, accounts.set_notify_number, **_arguments(username="sue", number=OTHER_DIGITS))
    cleared = _run(engine, accounts.set_notify_number, **_arguments(username="sue", number=None))

    assert replaced.changed and cleared.changed
    assert _account_of(team.url, team.sue)["notify_number"] is None
    stored = json.dumps([row["changes"] for row in _records(team.url)])
    assert DIGITS not in stored and OTHER_DIGITS not in stored


@pytest.mark.integration
def test_an_agent_is_given_no_number(team, engine):
    before = _everything(team.url)
    refused = _refused(engine, accounts.set_notify_number, accounts.NOT_SUPERVISOR, **_arguments(number=NUMBER))
    assert DIGITS not in str(refused)
    assert _everything(team.url) == before


@pytest.mark.integration
def test_a_number_the_tenant_services_refuse_is_an_invalid_number(team, engine):
    before = _everything(team.url)
    refused = _refused(
        engine, accounts.set_notify_number, accounts.INVALID_NUMBER, **_arguments(username="sue", number="012345678")
    )
    assert "012345678" not in str(refused)
    assert _everything(team.url) == before


# -- nothing changed -----------------------------------------------------------------

UNCHANGED = [
    pytest.param(accounts.disable_account, {"username": "dan"}, id="disable-disabled"),
    pytest.param(accounts.enable_account, {"username": "alice"}, id="enable-enabled"),
    pytest.param(accounts.set_role, {"username": "alice", "role": "agent"}, id="agent-to-agent"),
    pytest.param(accounts.set_role, {"username": "sue", "role": "supervisor"}, id="supervisor-to-supervisor"),
    pytest.param(accounts.set_notify_number, {"username": "vic", "number": NUMBER}, id="same-number"),
    pytest.param(accounts.set_notify_number, {"username": "sue", "number": None}, id="clear-supervisor-without"),
    pytest.param(accounts.set_notify_number, {"username": "alice", "number": None}, id="clear-agent-without"),
    pytest.param(accounts.set_notify_number, {"username": "dan", "number": None}, id="clear-disabled-agent-without"),
]


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", UNCHANGED)
def test_a_call_that_changes_nothing_writes_nothing_and_notifies_nobody(team, engine, operation, arguments):
    _session(team.url, team.tenant, team.ids[arguments["username"]])
    before = _everything(team.url)

    result = _run(engine, operation, **{**_arguments(), **arguments})

    assert result == accounts.AccountChange(team.ids[arguments["username"]], False, 0, 0)
    assert _everything(team.url) == before


# -- who is notified -----------------------------------------------------------------


@pytest.mark.integration
def test_only_the_tenants_enabled_supervisors_not_past_their_expiry_are_notified(team, engine):
    _run(engine, accounts.disable_account, **_arguments())

    # Not sam (disabled), pat (past its expiry), alice and dan (agents), olive (another tenant).
    assert _notices(team.url) == [
        (team.tenant, recipient, "account_changed", team.alice, NOW_MS, None) for recipient in team.notified
    ]


@pytest.mark.integration
def test_a_supervisor_whose_expiry_is_now_is_not_notified(team, engine):
    _run(engine, accounts.disable_account, **_arguments(now=NOW_MS + timedelta(days=10)))
    # sky expires at exactly that moment.
    assert [notice[1] for notice in _notices(team.url)] == sorted([team.sue, team.vic])


# -- the order of the locks ------------------------------------------------------------


@contextmanager
def _statements(engine):
    """The SQL the engine sends, as sent."""
    sent = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        sent.append(" ".join(statement.split()))

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)


def _first(sent, pattern) -> int:
    return next(index for index, statement in enumerate(sent) if re.search(pattern, statement, re.IGNORECASE))


CHANGING = [
    pytest.param(accounts.create_account, {"username": "bob", "role": "agent", "password": PASSWORD}, id="create"),
    pytest.param(accounts.reset_password, {"password": NEW_PASSWORD}, id="reset_password"),
    pytest.param(accounts.disable_account, {}, id="disable"),
    pytest.param(accounts.enable_account, {"username": "dan"}, id="enable"),
    pytest.param(accounts.set_expiry, {"username": "sky", "expires_in_days": 7}, id="set_expiry"),
    pytest.param(accounts.set_role, {"role": "supervisor"}, id="set_role"),
    pytest.param(accounts.set_notify_number, {"username": "sue", "number": NUMBER}, id="set_notify_number"),
]


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", CHANGING)
def test_the_settings_row_is_made_and_locked_then_the_tenant_shared_then_the_account_locked(
    database, digest, engine, operation, arguments
):
    team = _team(database, digest, with_settings=False)

    with _statements(engine) as sent:
        result = _run(engine, operation, **{**_arguments(), **arguments})

    assert result.changed
    insert_settings = _first(
        sent, r"^INSERT INTO assignment_settings .* ON DUPLICATE KEY UPDATE tenant_id = tenant_id$"
    )
    lock_settings = _first(sent, r"^SELECT .* FROM assignment_settings WHERE .* FOR UPDATE$")
    share_tenant = _first(sent, r"^SELECT .* FROM tenant WHERE id = .* FOR SHARE$")
    share_channels = _first(sent, r"^SELECT .* FROM channel WHERE tenant_id = .* FOR SHARE$")
    lock_account = _first(sent, r"^SELECT .* FROM workbench_account WHERE tenant_id = .* AND username = .* FOR UPDATE$")
    first_write = _first(sent, r"^(INSERT INTO|UPDATE) (workbench_|config_change)")
    assert insert_settings < lock_settings < share_tenant < share_channels < lock_account < first_write
    assert not any(re.search(r"FROM tenant\b.*FOR UPDATE", statement) for statement in sent)
    assert not any(statement.upper().startswith("INSERT IGNORE") for statement in sent)
    [settings_row] = _rows(team.url, "SELECT tenant_id, updated_at FROM assignment_settings")
    assert settings_row == {"tenant_id": team.tenant, "updated_at": NOW_MS}


@pytest.mark.integration
def test_a_settings_row_already_there_is_only_locked(team, engine):
    with _statements(engine) as sent:
        _run(engine, accounts.disable_account, **_arguments())

    assert not any(statement.upper().startswith("INSERT IGNORE") for statement in sent)
    # The duplicate key's update changes nothing: it only locks the row.
    assert _rows(team.url, "SELECT updated_at FROM assignment_settings") == [{"updated_at": SEEDED}]


@pytest.mark.integration
def test_disabling_locks_the_conversations_after_the_channels_and_before_the_account(team, engine):
    with _statements(engine) as sent:
        _run(engine, accounts.disable_account, **_arguments())

    lock_settings = _first(sent, r"FROM assignment_settings WHERE .* FOR UPDATE$")
    share_channels = _first(sent, r"FROM channel WHERE tenant_id = .* FOR SHARE$")
    lock_held = _first(sent, r"FROM customer_conversation .* assignee_id = .* ORDER BY id FOR UPDATE$")
    lock_account = _first(sent, r"FROM workbench_account WHERE tenant_id = .* AND username = .* FOR UPDATE$")
    assert lock_settings < share_channels < lock_held < lock_account


@pytest.mark.integration
def test_a_call_that_changes_nothing_still_takes_the_locks_in_order(team, engine):
    with _statements(engine) as sent:
        _run(engine, accounts.disable_account, **_arguments(username="dan"))

    lock_settings = _first(sent, r"FROM assignment_settings WHERE .* FOR UPDATE$")
    share_tenant = _first(sent, r"FROM tenant WHERE id = .* FOR SHARE$")
    lock_account = _first(sent, r"FROM workbench_account WHERE tenant_id = .* AND username = .* FOR UPDATE$")
    assert lock_settings < share_tenant < lock_account


# -- the operation's own transaction ---------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", CHANGING)
def test_the_change_its_record_and_its_notices_are_one_transaction(team, engine, monkeypatch, operation, arguments):
    _session(team.url, team.tenant, team.alice)
    before = _everything(team.url)

    def failing(*args, **kwargs):
        raise RuntimeError("the record could not be written")

    monkeypatch.setattr(accounts, "_record", failing)
    with pytest.raises(RuntimeError):
        _run(engine, operation, **{**_arguments(), **arguments})

    assert _everything(team.url) == before


def _deadlock() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("INSERT", {}, pymysql.err.OperationalError(1213, "Deadlock found"))


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", CHANGING)
def test_a_deadlock_runs_the_whole_operation_again(team, engine, monkeypatch, operation, arguments):
    real = accounts._record
    calls = []

    def deadlocked_once(*args, **kwargs):
        calls.append(kwargs["operation"])
        if len(calls) == 1:
            raise _deadlock()
        return real(*args, **kwargs)

    monkeypatch.setattr(accounts, "_record", deadlocked_once)
    result = _run(engine, operation, **{**_arguments(), **arguments})

    assert result.changed and len(calls) == 2
    # The first try left nothing behind: one record, one round of notices.
    assert len(_records(team.url)) == 1
    assert len(_notices(team.url)) == result.notices


# -- opening an account bound to a CRM user (CHAT-TASK-102) ---------------------------------

CRM_USER = "0b6a3f7e-2c1d-4e5f-8a9b-1c2d3e4f5a6b"


def _crm(username="carl", crm_user_ref=CRM_USER, role="agent", **more) -> dict:
    return _arguments(username=username, role=role, crm_user_ref=crm_user_ref, **more)


@pytest.mark.parametrize("crm_user_ref", ["!", "~" * 64, CRM_USER, "CRM:User/42?x=1"])
def test_a_crm_user_id_is_1_to_64_visible_ascii_characters_taken_as_given(crm_user_ref):
    assert accounts.check_crm_user_ref(crm_user_ref) == crm_user_ref


@pytest.mark.parametrize(
    "crm_user_ref",
    ["", " ", "a b", " abc", "abc ", "x" * 65, "tab\there", "line\n", "\x7f", "é", "用户", None, 42],
)
def test_any_other_crm_user_id_is_refused(crm_user_ref):
    with pytest.raises(accounts.AccountRefused) as refused:
        accounts.create_crm_account(None, **_crm(crm_user_ref=crm_user_ref))
    assert refused.value.kind == accounts.INVALID_CRM_USER_REF


@pytest.mark.parametrize(
    "common, kind",
    [
        ({"actor": ""}, accounts.INVALID_ACTOR),
        ({"reason": "  "}, accounts.INVALID_REASON),
        ({"slug": "First-Example"}, accounts.INVALID_SLUG),
        ({"username": "a b"}, accounts.INVALID_USERNAME),
        ({"role": "admin"}, accounts.INVALID_ROLE),
    ],
)
def test_opening_a_bound_account_checks_its_arguments_first(common, kind):
    with pytest.raises(accounts.AccountRefused) as refused:
        accounts.create_crm_account(None, **{**_crm(), **common})
    assert refused.value.kind == kind


def test_a_bound_account_takes_no_password_staff_or_expiry():
    for more in ({"password": PASSWORD}, {"platform_staff": True}, {"expires_in_days": 7}):
        with pytest.raises(TypeError):
            accounts.create_crm_account(None, **_crm(**more))


@pytest.mark.integration
def test_a_bound_account_is_away_without_a_password_and_recorded(database, engine):
    tenant = _tenant(database)

    result = _run(engine, accounts.create_crm_account, **_crm(username="Carl"))

    row = _account_of(database, result.account_id)
    assert result == accounts.AccountChange(row["id"], True, 0, 0)
    assert {key: row[key] for key in row if key != "id"} == {
        "tenant_id": tenant,
        "username": "carl",
        "password_hash": None,
        "temp_password_expires_at": None,
        "role": "agent",
        "platform_staff": 0,
        "expires_at": None,
        "notify_number": None,
        "presence": "away",
        "idle_due_at": None,
        "last_seen_at": None,
        "last_auto_assigned_at": None,
        "created_at": NOW_MS,
        "password_updated_at": NOW_MS,
        "disabled_at": None,
        "crm_user_ref": CRM_USER,
    }
    [record] = _records(database)
    assert record == {
        "id": record["id"],
        "tenant_id": tenant,
        "actor": ACTOR,
        "action": "workbench_account.create",
        "target_type": "workbench_account",
        "target_id": row["id"],
        "changes": {
            "tenant_id": {"from": None, "to": tenant},
            "username": {"from": None, "to": "carl"},
            "password_hash": {"from": None, "to": None},
            "temp_password_expires_at": {"from": None, "to": None},
            "role": {"from": None, "to": "agent"},
            "platform_staff": {"from": None, "to": False},
            "expires_at": {"from": None, "to": None},
            "presence": {"from": None, "to": "away"},
            "crm_user_ref": {"from": None, "to": CRM_USER},
            "reason": REASON,
        },
        "created_at": NOW_MS,
    }
    # The settings row is made as for any first account.
    assert [row["tenant_id"] for row in _rows(database, "SELECT * FROM assignment_settings")] == [tenant]
    # No password logs in to it.
    for password in (PASSWORD, CRM_USER):
        assert _login(password, username="carl").outcome != sessions.LOGGED_IN


@pytest.mark.integration
@pytest.mark.parametrize("role, notices", [("agent", 3), ("supervisor", 4)])
def test_a_bound_account_notifies_the_supervisors_as_any_new_account(team, engine, role, notices):
    result = _run(engine, accounts.create_crm_account, **_crm(role=role))

    assert result.notices == notices
    expected = sorted([*team.notified, *([result.account_id] if role == "supervisor" else [])])
    assert _notices(team.url) == [
        (team.tenant, recipient, "account_changed", result.account_id, NOW_MS, None) for recipient in expected
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    "arguments, kind, says",
    [
        (_crm("ann", "crm-on"), accounts.CRM_USER_TAKEN, "bound already to the account 'bea'"),
        (_crm("ann", "crm-off"), accounts.CRM_USER_TAKEN, "bound already to the account 'dee'"),
        (_crm("BEA", "crm-new"), accounts.USERNAME_TAKEN, "already has an account 'bea'"),
        (_crm(slug="nobody"), accounts.TENANT_NOT_FOUND, "no tenant"),
        (_crm(slug="closed-example"), accounts.TENANT_CLOSED, "closed"),
    ],
)
def test_what_cannot_be_bound_is_refused_and_writes_nothing(database, engine, arguments, kind, says):
    tenant = _tenant(database)
    _tenant(database, "closed-example", status="closed")
    _settings(database, tenant)
    _account(database, tenant, "bea", None, crm_user_ref="crm-on")
    _account(database, tenant, "dee", None, crm_user_ref="crm-off", disabled_at=SEEDED)
    before = _everything(database)

    refused = _refused(engine, accounts.create_crm_account, kind, **arguments)

    assert says in str(refused)
    assert _everything(database) == before


@pytest.mark.integration
def test_the_same_crm_user_is_bound_in_another_tenant(database, engine):
    _tenant(database)
    other = _tenant(database, OTHER_SLUG)
    _account(database, other, "carl", None, crm_user_ref=CRM_USER)

    result = _run(engine, accounts.create_crm_account, **_crm())

    assert _account_of(database, result.account_id)["crm_user_ref"] == CRM_USER


@pytest.mark.integration
def test_two_openings_for_one_crm_user_at_once_open_one(database, engine, paused_operation):
    _tenant(database)
    held, go = paused_operation
    first = _Background(lambda: _run(engine, accounts.create_crm_account, **_crm("carl")))
    first.start()
    assert held.wait(30)

    second = _Background(lambda: _run(engine, accounts.create_crm_account, **_crm("carl2")))
    second.start()
    second.join(WAIT)
    assert second.is_alive(), "the second should wait for the first's lock on the settings row"
    go.set()
    first.join(30)
    second.join(30)

    assert first.error is None and first.result.changed
    assert isinstance(second.error, accounts.AccountRefused)
    assert second.error.kind == accounts.CRM_USER_TAKEN
    assert f"bound already to the account 'carl' of the tenant {SLUG!r}, enabled" in str(second.error)
    assert [row["username"] for row in _rows(database, "SELECT username FROM workbench_account")] == ["carl"]


@pytest.mark.integration
def test_a_duplicate_the_insert_meets_is_refused_by_name_not_by_the_databases_words(database, engine, monkeypatch):
    tenant = _tenant(database)
    _settings(database, tenant)
    _account(database, tenant, "bea", None, crm_user_ref=CRM_USER)
    before = _everything(database)
    real = accounts._share_accounts
    calls = []

    def blind_once(connection, tenant_id):
        # The first look misses bea, as if she were bound after it: the unique key catches her.
        calls.append(tenant_id)
        return [] if len(calls) == 1 else real(connection, tenant_id)

    monkeypatch.setattr(accounts, "_share_accounts", blind_once)

    refused = _refused(engine, accounts.create_crm_account, accounts.CRM_USER_TAKEN, **_crm())

    assert "bound already to the account 'bea'" in str(refused)
    # Raised after the database's error was handled, so it does not carry that error along.
    assert not isinstance(refused.__context__, sa.exc.DBAPIError)
    for words in ("Duplicate", "1062", "uq_workbench_account"):
        assert words not in str(refused)
    assert _everything(database) == before


# -- reading ---------------------------------------------------------------------------


@pytest.mark.integration
def test_find_account_says_an_account_has_no_password(database, engine):
    tenant = _tenant(database)
    _account(database, tenant, "alice")
    _account(database, tenant, "carl", None, crm_user_ref=CRM_USER)

    with engine.connect() as connection:
        bound = accounts.find_account(connection, slug=SLUG, username="carl")
        not_bound = accounts.find_account(connection, slug=SLUG, username="alice")

    assert bound == accounts.AccountLookup(True, False, True, passwordless=True)
    assert not_bound == accounts.AccountLookup(True, False, True, passwordless=False)


@pytest.mark.integration
def test_find_account_says_whether_the_tenant_and_account_are_there(database, engine):
    tenant = _tenant(database)
    closed = _tenant(database, "closed-example", status="closed")
    _account(database, tenant, "alice")
    _account(database, closed, "carol")
    before = _everything(database)

    with engine.connect() as connection:
        found = accounts.find_account(connection, slug=SLUG, username="ALICE")
        missing = accounts.find_account(connection, slug=SLUG, username="carol")
        in_closed = accounts.find_account(connection, slug="closed-example", username="carol")
        nobody = accounts.find_account(connection, slug="nobody", username="alice")

    assert found == accounts.AccountLookup(tenant_found=True, tenant_closed=False, account_found=True)
    assert missing == accounts.AccountLookup(True, False, False)
    assert in_closed == accounts.AccountLookup(True, True, True)
    assert nobody == accounts.AccountLookup(False, False, False)
    # Only read: not even the settings row is made.
    assert _everything(database) == before


# -- nothing in clear ------------------------------------------------------------------


@pytest.mark.integration
def test_no_password_digest_or_number_goes_into_a_record_a_result_or_a_refusal(team, engine, caplog):
    caplog.set_level("DEBUG")
    created = _run(engine, accounts.create_account, **_arguments(username="bob", role="supervisor", password=PASSWORD))
    reset = _run(engine, accounts.reset_password, **_arguments(username="bob", password=NEW_PASSWORD))
    numbered = _run(engine, accounts.set_notify_number, **_arguments(username="bob", number=NUMBER))
    with pytest.raises(accounts.AccountRefused) as taken:
        _run(engine, accounts.create_account, **_arguments(username="bob", role="agent", password=PASSWORD))
    with pytest.raises(accounts.AccountRefused) as not_supervisor:
        _run(engine, accounts.set_notify_number, **_arguments(number=NUMBER))

    digest = _account_of(team.url, created.account_id)["password_hash"]
    texts = [caplog.text, json.dumps([row["changes"] for row in _records(team.url)], ensure_ascii=False)]
    texts += [repr(value) for value in (created, reset, numbered)]
    texts += [str(error.value) for error in (taken, not_supervisor)]
    for text in texts:
        for secret in (PASSWORD, NEW_PASSWORD, digest, DIGITS, "scrypt$"):
            assert secret not in text


# -- side by side with logins ----------------------------------------------------------


class _Background(threading.Thread):
    """`work` in a thread of its own; what it returned or raised kept for the test."""

    def __init__(self, work):
        super().__init__(daemon=True)
        self._work = work
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self._work()
        except BaseException as error:  # noqa: BLE001 - handed to the test to assert on
            self.error = error


@pytest.fixture
def no_retry(monkeypatch):
    """A deadlock in a login surfaces as SessionsUnavailable instead of being run again unseen."""
    monkeypatch.setattr(sessions, "DEADLOCK_RETRIES", 0)


@pytest.fixture
def paused_login(monkeypatch):
    """(locked, go): a login, holding its account's row, says `locked` and waits for `go`."""
    locked, go = threading.Event(), threading.Event()
    real = auth.password_accepted

    def paused(*args):
        locked.set()
        go.wait(30)
        return real(*args)

    monkeypatch.setattr(auth, "password_accepted", paused)
    yield locked, go
    go.set()


def _finished(*threads):
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()
        assert thread.error is None, repr(thread.error)


REVOKING = [
    pytest.param(accounts.disable_account, {}, id="disable"),
    pytest.param(accounts.reset_password, {"password": NEW_PASSWORD}, id="reset_password"),
]


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", REVOKING)
def test_a_login_holding_the_account_goes_first_and_its_session_is_then_revoked(
    team, engine, no_retry, paused_login, operation, arguments
):
    locked, go = paused_login
    login = _Background(_login)
    login.start()
    assert locked.wait(30)

    command = _Background(lambda: _run(engine, operation, **_arguments(now=LATER, **arguments)))
    command.start()
    command.join(WAIT)
    assert command.is_alive(), "the operation should wait for the login's lock on the account"
    go.set()
    _finished(login, command)

    assert login.result.outcome == sessions.LOGGED_IN
    assert command.result.sessions_revoked == 1
    assert sessions.current_session(login.result.token, LATER) is None
    assert _live_sessions(team.url, team.alice) == 0


@pytest.fixture
def paused_operation(monkeypatch):
    """(held, go): an operation, holding every lock it takes, says `held` before its record and waits for `go`."""
    held, go = threading.Event(), threading.Event()
    real = accounts._record

    def paused(*args, **kwargs):
        held.set()
        go.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(accounts, "_record", paused)
    yield held, go
    go.set()


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", REVOKING)
def test_an_operation_holding_the_account_goes_first_and_the_login_then_fails(
    team, engine, no_retry, paused_operation, operation, arguments
):
    earlier = _login()
    held, go = paused_operation
    command = _Background(lambda: _run(engine, operation, **_arguments(now=LATER, **arguments)))
    command.start()
    assert held.wait(30)

    login = _Background(lambda: _login(now=LATER))
    login.start()
    login.join(WAIT)
    assert login.is_alive(), "the login should wait for the operation's lock on the account"
    go.set()
    _finished(command, login)

    result = command.result
    assert result.sessions_revoked == 1
    assert login.result.outcome == sessions.FAILED
    assert sessions.current_session(earlier.token, LATER) is None
    assert _live_sessions(team.url, team.alice) == 0


@pytest.mark.integration
def test_another_supervisor_logging_in_first_does_not_deadlock_with_disabling_a_colleague(
    team, engine, no_retry, paused_login
):
    # alice has a session to revoke, sue none yet: sue's new one goes just past alice's in the index.
    _session(team.url, team.tenant, team.alice)
    locked, go = paused_login
    login = _Background(lambda: _login(username="sue"))
    login.start()
    assert locked.wait(30)

    command = _Background(lambda: _run(engine, accounts.disable_account, **_arguments()))
    command.start()
    command.join(WAIT)
    # Waiting, before it revokes anything, for the lock the login holds on sue's row.
    assert command.is_alive()
    assert _live_sessions(team.url, team.alice) == 1
    go.set()
    _finished(login, command)

    assert login.result.outcome == sessions.LOGGED_IN
    assert sessions.current_session(login.result.token, NOW) == login.result.session
    assert command.result == accounts.AccountChange(team.alice, True, 1, 3)
    assert team.sue in [notice[1] for notice in _notices(team.url)]


@pytest.mark.integration
@pytest.mark.parametrize("operation, arguments", [*REVOKING, pytest.param(accounts.set_role, {"role": "supervisor"}, id="set_role")])
def test_another_supervisor_logging_in_meanwhile_waits_for_the_operation_on_a_colleague(
    team, engine, no_retry, paused_operation, operation, arguments
):
    _session(team.url, team.tenant, team.alice)
    held, go = paused_operation
    command = _Background(lambda: _run(engine, operation, **_arguments(**arguments)))
    command.start()
    assert held.wait(30)

    login = _Background(lambda: _login(username="sue"))
    login.start()
    login.join(WAIT)
    go.set()
    _finished(command, login)

    result = command.result
    assert result.changed
    assert login.result.outcome == sessions.LOGGED_IN
    assert sessions.current_session(login.result.token, NOW) == login.result.session
