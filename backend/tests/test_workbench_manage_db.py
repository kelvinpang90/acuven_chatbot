"""A supervisor's settings against a database (CHAT-TASK-084).

DESIGN_WORKBENCH.md 0.5 section 5.4, D-8, D-14, the end of 7.2 and section 8.
Every test here is marked `integration` and starts from an empty database
migrated to head, read and written through the app's runtime engine, with the
tenants written straight in:

- the tenant, on the workbench: channel `main`, which assigns; the groups
  Sales (the default) and Old (deleted); 甲 (`jia`), a colleague in Sales; 丁
  (`ding`) and 戊 (`wu`), supervisors. Its settings are the columns' defaults
  but for the default group and at most one conversation each;
- another tenant, with a group and a supervisor of its own.

Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import assignment, manage, operations, views
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    group_row,
    insert,
    member_row,
    meta_app_row,
    raw,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
# The six as the tenant has them at the start.
AS_THEY_ARE = {
    "strategy": "round_robin",
    "menu_wait_seconds": 120,
    "idle_away_seconds": 900,
    "reply_timeout_seconds": 300,
    "max_auto_assigned": 1,
}


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        id_ = insert(conn, table, values)
        conn.commit()
        return id_
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("assignment_settings", "tenant_id"),
            ("agent_group", "id"),
            ("workbench_account", "id"),
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("config_change", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    main: int
    sales: int
    old_group: int
    jia: int
    ding: int
    wu: int
    other_tenant: int
    other_group: int
    other_supervisor: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    main = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    old_group = _insert(url, "agent_group", group_row(tenant, "Old", deleted_at=CREATED))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales, max_auto_assigned=1))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    wu = _insert(url, "workbench_account", account_row(tenant, "wu", role="supervisor", created_at=CREATED))
    _insert(url, "agent_group_member", member_row(sales, jia))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_supervisor = _insert(url, "workbench_account", account_row(other_tenant, "ding", role="supervisor"))
    return World(url, tenant, main, sales, old_group, jia, ding, wu, other_tenant, other_group, other_supervisor)


def _viewer(world: World, account: int, role: str = "supervisor", tenant: int | None = None) -> views.Viewer:
    return views.Viewer(world.tenant if tenant is None else tenant, account, role)


def _update(world: World, account=None, now=NOW, **overrides) -> manage.SettingsChange:
    values = {**AS_THEY_ARE, "default_group_id": world.sales, **overrides}
    return manage.update_settings(_viewer(world, world.ding if account is None else account), **values, now=now)


def _settings_row(world: World, tenant=None) -> dict:
    [row] = _rows(
        world.url, "SELECT * FROM assignment_settings WHERE tenant_id = %s", (world.tenant if tenant is None else tenant,)
    )
    return row


def _set(world: World, table: str, key: str, id_: int, **values) -> None:
    columns = ", ".join(f"{column} = %s" for column in values)
    _execute(world.url, f"UPDATE {table} SET {columns} WHERE {key} = %s", (*values.values(), id_))


_refs = iter(range(60300840001, 60399999999))


def _conversation(world: World, **values) -> int:
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "group_id": world.sales,
        "updated_at": MORNING,
        **values,
    }
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.main, str(next(_refs)), **row))


def _queued(world: World) -> int:
    return _conversation(world, queued_at=MORNING)


def _held(world: World, account: int) -> int:
    return _conversation(
        world, state="human", last_human_at=MORNING, assignee_id=account, assigned_at=MORNING,
        reply_due_at=MORNING + timedelta(minutes=5),
    )


def _conversation_of(world: World, conversation: int) -> dict:
    [row] = _rows(world.url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _what(record: dict) -> dict:
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


def _warnings(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == manage.__name__ and record.levelno >= logging.WARNING]


# -- reading ----------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["jia", "ding"])
def test_a_colleague_and_a_supervisor_read_the_settings(world, who):
    role = "agent" if who == "jia" else "supervisor"
    found = manage.read_settings(_viewer(world, getattr(world, who), role))

    assert found == manage.Settings(
        strategy="round_robin",
        default_group=views.Named(world.sales, "Sales"),
        menu_wait_seconds=120,
        idle_away_seconds=900,
        reply_timeout_seconds=300,
        max_auto_assigned=1,
        updated_at=_settings_row(world)["updated_at"],
    )


def test_with_no_default_group_none_is_read_and_with_no_row_nothing(world):
    _set(world, "assignment_settings", "tenant_id", world.tenant, default_group_id=None)
    assert manage.read_settings(_viewer(world, world.jia, "agent")).default_group is None

    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.other_tenant,))
    assert manage.read_settings(_viewer(world, world.other_supervisor, tenant=world.other_tenant)) is None


# -- changing, and its record -----------------------------------------------------------------


def test_each_column_changed_is_recorded_from_and_to_with_the_workbench_actor(world):
    after_sales = _insert(world.url, "agent_group", group_row(world.tenant, "After-sales"))

    change = _update(
        world,
        strategy="least_busy",
        default_group_id=after_sales,
        menu_wait_seconds=600,
        idle_away_seconds=300,
        reply_timeout_seconds=3600,
        max_auto_assigned=1,
    )

    assert change.done and change.changed
    assert change.settings == manage.Settings(
        "least_busy", views.Named(after_sales, "After-sales"), 600, 300, 3600, 1, NOW_MS
    )
    row = _settings_row(world)
    assert (row["strategy"], row["default_group_id"], row["updated_at"]) == ("least_busy", after_sales, NOW_MS)
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "assignment_settings.update",
        "target_type": "assignment_settings",
        "target_id": world.tenant,
        "changes": {
            "strategy": {"from": "round_robin", "to": "least_busy"},
            "default_group_id": {"from": world.sales, "to": after_sales},
            "menu_wait_seconds": {"from": 120, "to": 600},
            "idle_away_seconds": {"from": 900, "to": 300},
            "reply_timeout_seconds": {"from": 300, "to": 3600},
        },
    }
    assert record["created_at"] == NOW_MS
    # The other tenant's are as they were.
    assert _settings_row(world, world.other_tenant)["default_group_id"] == world.other_group


def test_only_what_changed_is_recorded(world):
    change = _update(world, account=world.wu, menu_wait_seconds=30)

    assert change.changed
    [record] = _records(world.url)
    assert record["actor"] == "workbench:wu"
    assert record["changes"] == {"menu_wait_seconds": {"from": 120, "to": 30}}


def test_the_same_six_succeed_and_write_nothing_not_even_updated_at(world):
    before = _everything(world.url)

    with patch.object(assignment, "fill_openings") as filling:
        change = _update(world)

    assert change.done and not change.changed and change.openings is None
    assert change.settings.updated_at == before["assignment_settings"][0]["updated_at"]
    assert _everything(world.url) == before
    filling.assert_not_called()


# -- the default group ------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["another_tenants", "deleted", "not_there"])
def test_a_default_group_not_the_tenants_or_deleted_is_refused(world, which):
    group = {"another_tenants": world.other_group, "deleted": world.old_group, "not_there": 999_999}[which]
    before = _everything(world.url)

    change = _update(world, default_group_id=group, menu_wait_seconds=30)

    assert change.refused == manage.GROUP_NOT_FOUND and not change.done
    assert (change.changed, change.settings) == (False, None)
    assert _everything(world.url) == before


def test_from_a_default_group_to_none_is_refused(world):
    before = _everything(world.url)

    change = _update(world, default_group_id=None, menu_wait_seconds=30)

    assert change.refused == manage.DEFAULT_GROUP_REQUIRED
    assert _everything(world.url) == before


def test_none_while_there_is_none_now_is_allowed(world):
    _set(world, "assignment_settings", "tenant_id", world.tenant, default_group_id=None)

    change = _update(world, default_group_id=None, menu_wait_seconds=30)

    assert change.done and change.settings.default_group is None
    assert _settings_row(world)["default_group_id"] is None
    [record] = _records(world.url)
    assert record["changes"] == {"menu_wait_seconds": {"from": 120, "to": 30}}

    # And from none to one is a change like any other.
    assert _update(world, menu_wait_seconds=30).changed
    assert _records(world.url)[1]["changes"] == {"default_group_id": {"from": None, "to": world.sales}}


# -- the limit, the queue and what is timing ---------------------------------------------------


def test_a_limit_raised_has_the_queue_chosen_for(world):
    _set(world, "workbench_account", "id", world.jia, presence="online")
    _held(world, world.jia)
    queued = _queued(world)

    change = _update(world, max_auto_assigned=2)

    assert change.changed
    assert [(selection.conversation_id, selection.outcome) for selection in change.openings] == [
        (queued, assignment.ASSIGNED)
    ]
    row = _conversation_of(world, queued)
    assert (row["assignee_id"], row["queued_at"], row["assigned_at"]) == (world.jia, None, NOW_MS)


@pytest.mark.parametrize("change", ["lowered", "unchanged"])
def test_a_limit_lowered_or_left_chooses_for_nothing_more(world, change):
    _set(world, "assignment_settings", "tenant_id", world.tenant, max_auto_assigned=3)
    # Room the loop has not filled yet: it stays for the loop.
    _set(world, "workbench_account", "id", world.jia, presence="online")
    queued = _queued(world)
    before = _conversation_of(world, queued)

    with patch.object(assignment, "fill_openings", wraps=assignment.fill_openings) as filling:
        if change == "lowered":
            result = _update(world, max_auto_assigned=2)
        else:
            result = _update(world, max_auto_assigned=3, strategy="least_busy")

    assert result.changed and result.openings is None
    filling.assert_not_called()
    assert _conversation_of(world, queued) == before


def test_the_queue_failing_still_has_the_change_made(world, caplog):
    caplog.set_level(logging.WARNING, logger=manage.__name__)
    queued = _queued(world)
    error = sa.exc.OperationalError("SELECT", None, pymysql.err.OperationalError(2013, "Lost connection"))

    with patch.object(assignment, "fill_openings", side_effect=error):
        change = _update(world, max_auto_assigned=5)

    assert change.done and change.changed and change.openings is None
    assert _settings_row(world)["max_auto_assigned"] == 5
    assert len(_records(world.url)) == 1
    assert _conversation_of(world, queued)["queued_at"] == MORNING
    [warning] = _warnings(caplog)
    message = warning.getMessage()
    assert f"tenant {world.tenant}" in message and "OperationalError" in message


def test_what_is_timing_already_keeps_its_due_moments(world):
    held = _held(world, world.jia)
    grouping = _conversation(world, grouping_due_at=MORNING + timedelta(minutes=2))
    _set(world, "workbench_account", "id", world.jia, presence="online", idle_due_at=MORNING + timedelta(minutes=15))
    before = _everything(world.url)

    change = _update(world, menu_wait_seconds=600, idle_away_seconds=7200, reply_timeout_seconds=3600)

    assert change.changed
    after = _everything(world.url)
    for table in ("customer_conversation", "workbench_account", "assignment_event"):
        assert after[table] == before[table]
    assert _conversation_of(world, held)["reply_due_at"] == MORNING + timedelta(minutes=5)
    assert _conversation_of(world, grouping)["grouping_due_at"] == MORNING + timedelta(minutes=2)


# -- who may change ---------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["colleague", "disabled", "expired", "another_tenants", "not_there"])
def test_anyone_but_an_enabled_supervisor_of_the_tenant_is_refused(world, who):
    account = world.ding
    if who == "colleague":
        account = world.jia
    elif who == "disabled":
        _set(world, "workbench_account", "id", world.ding, disabled_at=CREATED)
    elif who == "expired":
        _set(world, "workbench_account", "id", world.ding, platform_staff=1, expires_at=NOW_MS)
    elif who == "another_tenants":
        account = world.other_supervisor
    elif who == "not_there":
        account = 999_999
    before = _everything(world.url)

    # Even an invalid default group is answered as not theirs to change.
    change = _update(world, account=account, default_group_id=world.old_group)

    assert change.refused == manage.SUPERVISOR_ONLY and not change.done
    assert _everything(world.url) == before


def _while_the_settings_row_is_held(world: World, then, work: dict) -> dict:
    """Each of `work` in a thread while another holds the settings row; `then` done in that transaction, all let go."""
    results, errors = {}, {}

    def run(name, call):
        try:
            results[name] = call()
        except Exception as error:  # judged by the test
            errors[name] = error

    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            threads = [threading.Thread(target=run, args=item) for item in work.items()]
            for thread in threads:
                thread.start()
            threads[0].join(WAIT)
            assert all(thread.is_alive() for thread in threads) and not results and not errors
            then(cursor)
            holder.commit()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    return results


@pytest.mark.parametrize(
    "what",
    ["disabled_at = '2026-12-15 09:00:00'", "role = 'agent'"],
)
def test_a_supervisor_disabled_or_made_a_colleague_while_waiting_is_refused(world, what):
    before = _everything(world.url)

    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: cursor.execute(f"UPDATE workbench_account SET {what} WHERE id = %s", (world.ding,)),
        {"ding": lambda: _update(world, max_auto_assigned=5)},
    )

    assert done["ding"].refused == manage.SUPERVISOR_ONLY
    after = _everything(world.url)
    assert after["assignment_settings"] == before["assignment_settings"]
    assert after["config_change"] == []


def test_two_supervisors_at_once_neither_deadlocks_and_the_later_record_starts_from_the_earlier(world):
    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: None,
        {
            "ding": lambda: _update(world, max_auto_assigned=6, menu_wait_seconds=60),
            "wu": lambda: _update(world, account=world.wu, max_auto_assigned=7, menu_wait_seconds=90),
        },
    )

    assert done["ding"].changed and done["wu"].changed
    first, second = _records(world.url)
    wanted = {"workbench:ding": (6, 60), "workbench:wu": (7, 90)}
    assert {first["actor"], second["actor"]} == set(wanted)
    first_limit, first_wait = wanted[first["actor"]]
    second_limit, second_wait = wanted[second["actor"]]
    assert first["changes"] == {
        "menu_wait_seconds": {"from": 120, "to": first_wait},
        "max_auto_assigned": {"from": 1, "to": first_limit},
    }
    assert second["changes"] == {
        "menu_wait_seconds": {"from": first_wait, "to": second_wait},
        "max_auto_assigned": {"from": first_limit, "to": second_limit},
    }
    row = _settings_row(world)
    assert (row["max_auto_assigned"], row["menu_wait_seconds"]) == (second_limit, second_wait)


# -- the shared part ---------------------------------------------------------------------------


def test_a_refusal_after_a_write_rolls_all_of_it_back(world):
    before = _everything(world.url)

    def work(connection, supervisor):
        connection.execute(
            sa.text("UPDATE assignment_settings SET menu_wait_seconds = 30 WHERE tenant_id = :id"),
            {"id": supervisor.tenant_id},
        )
        manage.record(
            connection, supervisor, action="agent_group.update", target_type="agent_group",
            target_id=world.sales, changes={"name": {"from": "Sales", "to": "Sales 2"}}, now=NOW_MS,
        )
        return manage.Refused("name_taken")

    assert manage.change("test", _viewer(world, world.ding), now=NOW_MS, work=work) == manage.Refused("name_taken")
    assert _everything(world.url) == before


def test_the_supervisor_given_to_the_work_is_read_under_the_locks(world):
    seen = {}

    def work(connection, supervisor):
        seen.update(
            actor=supervisor.actor,
            settings=dict(supervisor.settings),
            groups=sorted(supervisor.locked.groups),
            accounts=sorted(supervisor.locked.accounts),
        )
        return "done"

    done = manage.change(
        "test", _viewer(world, world.ding), now=NOW_MS, work=work,
        account_ids=(world.jia, world.other_supervisor), group_ids=(world.sales, world.other_group),
    )

    assert done == "done"
    assert seen["actor"] == "workbench:ding"
    assert seen["settings"]["default_group_id"] == world.sales
    # Another tenant's are neither locked nor given.
    assert seen["groups"] == [world.sales]
    assert seen["accounts"] == sorted([world.jia, world.ding])


def test_what_comes_first_is_given_to_the_work_and_its_refusal_rolls_it_back(world):
    before = _everything(world.url)

    def first(connection):
        connection.execute(sa.text("UPDATE agent_group SET deleted_at = :at WHERE id = :id"), {"at": NOW_MS, "id": world.sales})
        return "first"

    def refusing(connection):
        first(connection)
        return manage.Refused("default_group")

    seen = {}

    def work(connection, supervisor):
        seen["first"] = supervisor.first
        return manage.Refused("name_taken")

    assert manage.change("test", _viewer(world, world.ding), now=NOW_MS, work=work, first=first) == manage.Refused(
        "name_taken"
    )
    assert seen == {"first": "first"}
    assert manage.change("test", _viewer(world, world.ding), now=NOW_MS, work=work, first=refusing) == manage.Refused(
        "default_group"
    )
    # Run first, the operator judged after it: a colleague is refused, all of it rolled back.
    assert manage.change("test", _viewer(world, world.jia), now=NOW_MS, work=work, first=first) == manage.Refused(
        manage.SUPERVISOR_ONLY
    )
    assert _everything(world.url) == before


def test_a_database_error_is_manage_unavailable_without_mysqls_words(world):
    error = sa.exc.OperationalError("SELECT", None, pymysql.err.OperationalError(2013, "Lost connection at '60123'"))

    with patch.object(operations, "lock", side_effect=error):
        with pytest.raises(manage.ManageUnavailable) as raised:
            _update(world, max_auto_assigned=5)

    message = str(raised.value)
    assert "change the settings" in message and "OperationalError" in message and "2013" in message
    assert "60123" not in message
    assert _settings_row(world)["max_auto_assigned"] == 1
