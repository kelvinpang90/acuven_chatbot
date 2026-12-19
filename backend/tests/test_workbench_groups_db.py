"""A supervisor's groups and members against a database (CHAT-TASK-090).

DESIGN_WORKBENCH.md 0.5 section 5.5, 6.3's 「删除组」, the end of 7.2,
section 8 and section 10. Every test here is marked `integration` and starts
from an empty database migrated to head, read and written through the app's
runtime engine, with the tenants written straight in:

- the tenant, on the workbench: channel `main`, which assigns, with the queue
  reminder's template; the groups Sales (the default) of 甲 (`jia`), Support
  of 乙 (`yi`) and 丙 (`bing`, disabled), and Old (deleted); 丁 (`ding`), a
  supervisor with a number registered, and 戊 (`wu`), a supervisor without.
  Everyone is away. Its settings are the columns' defaults but for the default
  group and at most one conversation each;
- another tenant, with a group, a colleague and a supervisor of its own.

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
from app.workbench import assignment, followup, groups, manage, views
from tests.test_migrations import (
    account_row,
    at_head,
    category_row,
    channel_row,
    conversation_row,
    group_row,
    insert,
    member_row,
    meta_app_row,
    raw,
    settings_row,
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it, and as a record spells it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
NOW_RECORDED = "2026-12-15 10:00:00.123"
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
DING_NUMBER = "60120000090"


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
            ("agent_group_member", "group_id, account_id"),
            ("workbench_account", "id"),
            ("conversation_category", "id"),
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_notice", "id"),
            ("config_change", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    main: int
    sales: int
    support: int
    old_group: int
    jia: int
    yi: int
    bing: int
    ding: int
    wu: int
    other_tenant: int
    other_group: int
    other_colleague: int
    other_supervisor: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    main = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    _insert(url, "channel_template", template_row(main, "acuven_queue", "queue_reminder"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    support = _insert(url, "agent_group", group_row(tenant, "Support"))
    old_group = _insert(url, "agent_group", group_row(tenant, "Old", deleted_at=CREATED))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales, max_auto_assigned=1))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED, disabled_at=CREATED))
    ding = _insert(
        url,
        "workbench_account",
        account_row(tenant, "ding", role="supervisor", notify_number=DING_NUMBER, created_at=CREATED),
    )
    wu = _insert(url, "workbench_account", account_row(tenant, "wu", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (support, yi), (support, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Elsewhere"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_colleague = _insert(url, "workbench_account", account_row(other_tenant, "jia"))
    other_supervisor = _insert(url, "workbench_account", account_row(other_tenant, "ding", role="supervisor"))
    return World(
        url, tenant, main, sales, support, old_group, jia, yi, bing, ding, wu,
        other_tenant, other_group, other_colleague, other_supervisor,
    )


def _viewer(world: World, account: int | None = None, role: str = "supervisor") -> views.Viewer:
    return views.Viewer(world.tenant, world.ding if account is None else account, role)


def _set(world: World, table: str, key: str, id_: int, **values) -> None:
    columns = ", ".join(f"{column} = %s" for column in values)
    _execute(world.url, f"UPDATE {table} SET {columns} WHERE {key} = %s", (*values.values(), id_))


def _group(world: World, group: int) -> dict:
    [row] = _rows(world.url, "SELECT * FROM agent_group WHERE id = %s", (group,))
    return row


def _members(world: World, group: int) -> list[int]:
    rows = _rows(world.url, "SELECT account_id FROM agent_group_member WHERE group_id = %s ORDER BY account_id", (group,))
    return [row["account_id"] for row in rows]


_refs = iter(range(60900900001, 60999999999))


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


def _queued(world: World, group: int) -> int:
    return _conversation(world, group_id=group, queued_at=MORNING)


def _held(world: World, group: int, account: int) -> int:
    return _conversation(
        world, group_id=group, state="human", last_human_at=MORNING, assignee_id=account, assigned_at=MORNING,
        reply_due_at=MORNING + timedelta(minutes=5),
    )


def _conversation_of(world: World, conversation: int) -> dict:
    [row] = _rows(world.url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _what(record: dict) -> dict:
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


def _queue_notices(world: World) -> list[tuple]:
    rows = _rows(world.url, "SELECT * FROM workbench_notice WHERE kind = 'queue_waiting' ORDER BY id")
    return [(row["account_id"], row["customer_conversation_id"], row["group_id"]) for row in rows]


def _warnings(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == manage.__name__ and record.levelno >= logging.WARNING]


def _lost_connection() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("SELECT", None, pymysql.err.OperationalError(2013, "Lost connection"))


# -- reading ----------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["jia", "ding"])
def test_a_colleague_and_a_supervisor_read_the_groups_not_deleted(world, who):
    role = "agent" if who == "jia" else "supervisor"
    expiring = _insert(
        world.url, "workbench_account",
        account_row(world.tenant, "amy", platform_staff=1, expires_at=NOW_MS, created_at=CREATED),
    )
    _insert(world.url, "agent_group_member", member_row(world.support, expiring))
    _insert(world.url, "agent_group_member", member_row(world.old_group, world.jia))

    found = groups.read_groups(_viewer(world, getattr(world, who), role), now=NOW)

    assert found == (
        groups.Group(world.sales, "Sales", True, (groups.Member(world.jia, "jia", True),)),
        groups.Group(
            world.support,
            "Support",
            False,
            (
                groups.Member(expiring, "amy", False),
                groups.Member(world.bing, "bing", False),
                groups.Member(world.yi, "yi", True),
            ),
        ),
    )


def test_a_tenant_with_no_settings_row_has_no_default_group(world):
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.other_tenant,))

    found = groups.read_groups(views.Viewer(world.other_tenant, world.other_colleague, "agent"), now=NOW)

    assert found == (groups.Group(world.other_group, "Elsewhere", False, ()),)


# -- creating and renaming --------------------------------------------------------------------


def test_a_group_is_created_with_its_name_trimmed_and_recorded(world):
    change = groups.create_group(_viewer(world), name="  After-sales ", now=NOW)

    assert change.done and change.changed and change.name == "After-sales"
    row = _group(world, change.group_id)
    assert (row["tenant_id"], row["name"], row["created_at"], row["deleted_at"]) == (
        world.tenant, "After-sales", NOW_MS, None
    )
    assert _members(world, change.group_id) == []
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "agent_group.create",
        "target_type": "agent_group",
        "target_id": change.group_id,
        "changes": {"name": {"from": None, "to": "After-sales"}},
    }
    assert record["created_at"] == NOW_MS


def test_sixty_four_characters_of_any_script_are_kept_whole(world):
    change = groups.create_group(_viewer(world), name="组" * 64, now=NOW)

    assert change.done and _group(world, change.group_id)["name"] == "组" * 64


@pytest.mark.parametrize("name", ["Support", "support", "  SUPPORT  ", "sales"])
def test_the_name_of_another_group_not_deleted_is_taken_whatever_its_case(world, name):
    before = _everything(world.url)

    change = groups.create_group(_viewer(world), name=name, now=NOW)

    assert change.refused == groups.NAME_TAKEN and not change.done
    assert _everything(world.url) == before


@pytest.mark.parametrize("name", ["Old", "Elsewhere"])
def test_a_deleted_groups_name_and_another_tenants_are_free(world, name):
    change = groups.create_group(_viewer(world), name=name, now=NOW)

    assert change.done and _group(world, change.group_id)["name"] == name


def test_a_name_written_wrong_writes_nothing(world):
    before = _everything(world.url)

    for name in ("", "a" * 65, "After\nsales", "After    sales"):
        assert groups.create_group(_viewer(world), name=name, now=NOW).refused == groups.INVALID_NAME
        assert groups.rename_group(_viewer(world), world.support, name=name, now=NOW).refused == groups.INVALID_NAME
    assert _everything(world.url) == before


def test_a_group_renamed_and_recorded_from_and_to(world):
    change = groups.rename_group(_viewer(world, world.wu), world.support, name=" Help desk ", now=NOW)

    assert change.done and change.changed and (change.group_id, change.name) == (world.support, "Help desk")
    assert _group(world, world.support)["name"] == "Help desk"
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:wu",
        "action": "agent_group.rename",
        "target_type": "agent_group",
        "target_id": world.support,
        "changes": {"name": {"from": "Support", "to": "Help desk"}},
    }


def test_renamed_to_itself_in_another_case_is_a_change(world):
    change = groups.rename_group(_viewer(world), world.support, name="SUPPORT", now=NOW)

    assert change.done and change.changed
    assert _group(world, world.support)["name"] == "SUPPORT"
    [record] = _records(world.url)
    assert record["changes"] == {"name": {"from": "Support", "to": "SUPPORT"}}


def test_renamed_to_the_same_name_succeeds_and_writes_nothing(world):
    before = _everything(world.url)

    change = groups.rename_group(_viewer(world), world.support, name="  Support ", now=NOW)

    assert change.done and not change.changed
    assert _everything(world.url) == before


def test_renamed_to_another_groups_name_is_taken_and_to_a_deleted_ones_is_not(world):
    before = _everything(world.url)

    assert groups.rename_group(_viewer(world), world.support, name="SALES", now=NOW).refused == groups.NAME_TAKEN
    assert _everything(world.url) == before

    assert groups.rename_group(_viewer(world), world.support, name="old", now=NOW).changed


@pytest.mark.parametrize("which", ["deleted", "another_tenants", "not_there"])
def test_renaming_a_group_not_there_deleted_or_another_tenants_is_group_not_found(world, which):
    group = {"deleted": world.old_group, "another_tenants": world.other_group, "not_there": 999_999}[which]
    before = _everything(world.url)

    change = groups.rename_group(_viewer(world), group, name="Fresh", now=NOW)

    assert change.refused == groups.GROUP_NOT_FOUND
    assert _everything(world.url) == before


# -- two at once ------------------------------------------------------------------------------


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


def test_two_supervisors_creating_the_same_name_at_once_make_one_group(world):
    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: None,
        {
            "ding": lambda: groups.create_group(_viewer(world), name="Billing", now=NOW),
            "wu": lambda: groups.create_group(_viewer(world, world.wu), name="billing ", now=NOW),
        },
    )

    assert sorted((change.done, change.refused) for change in done.values()) == [
        (False, groups.NAME_TAKEN),
        (True, None),
    ]
    named = _rows(world.url, "SELECT id FROM agent_group WHERE tenant_id = %s AND LOWER(name) = 'billing'", (world.tenant,))
    assert len(named) == 1
    [record] = _records(world.url)
    assert record["action"] == "agent_group.create" and record["target_id"] == named[0]["id"]


# -- the members ------------------------------------------------------------------------------


def test_members_are_added_and_removed_and_recorded_before_and_after(world):
    change = groups.set_members(_viewer(world), world.support, account_ids=[world.jia, world.ding, world.jia], now=NOW)

    assert change.done and change.changed
    assert change.account_ids == tuple(sorted([world.jia, world.ding]))
    assert _members(world, world.support) == sorted([world.jia, world.ding])
    [added] = _rows(
        world.url, "SELECT created_at FROM agent_group_member WHERE group_id = %s AND account_id = %s",
        (world.support, world.ding),
    )
    assert added["created_at"] == NOW_MS
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "agent_group.set_members",
        "target_type": "agent_group",
        "target_id": world.support,
        "changes": {
            "account_ids": {
                "from": sorted([world.yi, world.bing]),
                "to": sorted([world.jia, world.ding]),
            }
        },
    }
    # The other groups' members are as they were.
    assert _members(world, world.sales) == [world.jia]


def test_the_same_members_given_again_succeed_and_write_nothing(world):
    before = _everything(world.url)

    with patch.object(assignment, "fill_openings") as filling:
        change = groups.set_members(
            _viewer(world), world.support, account_ids=[world.bing, world.yi, world.yi], now=NOW
        )

    assert change.done and not change.changed and change.openings is None
    assert change.account_ids == tuple(sorted([world.yi, world.bing]))
    assert _everything(world.url) == before
    filling.assert_not_called()


def test_a_disabled_member_already_in_stays_and_one_taken_out_keeps_their_conversations(world):
    held = _held(world, world.support, world.yi)
    before = _conversation_of(world, held)

    change = groups.set_members(_viewer(world), world.support, account_ids=[world.bing], now=NOW)

    assert change.done and change.changed
    assert _members(world, world.support) == [world.bing]
    assert _conversation_of(world, held) == before
    assert _rows(world.url, "SELECT * FROM assignment_event") == []


@pytest.mark.parametrize("who", ["another_tenants", "not_there", "disabled", "expired"])
def test_a_member_not_the_tenants_or_a_new_one_not_enabled_is_member_not_found(world, who):
    if who == "another_tenants":
        account = world.other_colleague
    elif who == "not_there":
        account = 999_999
    elif who == "disabled":
        account = world.bing
    else:
        account = _insert(
            world.url, "workbench_account",
            account_row(world.tenant, "amy", platform_staff=1, expires_at=NOW_MS, created_at=CREATED),
        )
    before = _everything(world.url)

    change = groups.set_members(_viewer(world), world.sales, account_ids=[world.jia, account], now=NOW)

    assert change.refused == groups.MEMBER_NOT_FOUND and not change.done
    assert _everything(world.url) == before


@pytest.mark.parametrize("which", ["deleted", "another_tenants", "not_there"])
def test_setting_the_members_of_a_group_not_there_is_group_not_found(world, which):
    group = {"deleted": world.old_group, "another_tenants": world.other_group, "not_there": 999_999}[which]
    before = _everything(world.url)

    change = groups.set_members(_viewer(world), group, account_ids=[world.jia], now=NOW)

    assert change.refused == groups.GROUP_NOT_FOUND
    assert _everything(world.url) == before


def test_someone_put_into_a_group_has_its_queue_chosen_for(world):
    _set(world, "workbench_account", "id", world.jia, presence="online")
    queued = _queued(world, world.support)

    change = groups.set_members(_viewer(world), world.support, account_ids=[world.yi, world.jia], now=NOW)

    assert change.changed
    assert [(selection.conversation_id, selection.outcome) for selection in change.openings] == [
        (queued, assignment.ASSIGNED)
    ]
    row = _conversation_of(world, queued)
    assert (row["assignee_id"], row["queued_at"], row["assigned_at"]) == (world.jia, None, NOW_MS)


def test_only_taking_someone_out_chooses_for_nothing(world):
    _queued(world, world.support)

    with patch.object(assignment, "fill_openings") as filling:
        change = groups.set_members(_viewer(world), world.support, account_ids=[world.yi], now=NOW)

    assert change.changed and change.openings is None
    filling.assert_not_called()


def test_the_queue_failing_still_has_the_members_set(world, caplog):
    caplog.set_level(logging.WARNING, logger=manage.__name__)
    queued = _queued(world, world.support)

    with patch.object(assignment, "fill_openings", side_effect=_lost_connection()):
        change = groups.set_members(_viewer(world), world.support, account_ids=[world.yi, world.jia], now=NOW)

    assert change.done and change.changed and change.openings is None
    assert _members(world, world.support) == sorted([world.yi, world.jia])
    assert len(_records(world.url)) == 1
    assert _conversation_of(world, queued)["queued_at"] == MORNING
    [warning] = _warnings(caplog)
    message = warning.getMessage()
    assert f"tenant {world.tenant}" in message and "OperationalError" in message


# -- deleting ---------------------------------------------------------------------------------


def test_a_group_deleted_has_its_conversations_join_the_default_groups_and_the_supervisors_told(world):
    queued = _queued(world, world.support)
    held = _held(world, world.support, world.yi)

    change = groups.delete_group(_viewer(world), world.support, now=NOW)

    assert change.done
    assert change.deleted.moved == tuple(sorted([queued, held]))
    assert (change.deleted.queued_moved, change.deleted.default_queue_was_empty) == (1, True)
    assert _group(world, world.support)["deleted_at"] == NOW_MS
    for conversation in (queued, held):
        assert _conversation_of(world, conversation)["group_id"] == world.sales
    assert _conversation_of(world, queued)["queued_at"] == MORNING
    assert _conversation_of(world, held)["assignee_id"] == world.yi
    # The members' rows stay.
    assert _members(world, world.support) == sorted([world.yi, world.bing])
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "agent_group.delete",
        "target_type": "agent_group",
        "target_id": world.support,
        "changes": {
            "deleted_at": {"from": None, "to": NOW_RECORDED},
            "conversations_moved": {"from": 0, "to": 2},
        },
    }
    assert _queue_notices(world) == [(world.ding, queued, world.sales), (world.wu, queued, world.sales)]
    assert [(claimed.purpose, claimed.account_id, claimed.group_name) for claimed in change.claims] == [
        ("queue_reminder", world.ding, "Sales")
    ]


def test_a_group_with_no_conversations_is_deleted_and_no_one_told(world):
    with patch.object(followup, "notify", wraps=followup.notify) as notifying:
        change = groups.delete_group(_viewer(world), world.support, now=NOW)

    assert change.done and change.deleted.moved == () and change.claims == ()
    assert _group(world, world.support)["deleted_at"] == NOW_MS
    [record] = _records(world.url)
    assert record["changes"]["conversations_moved"] == {"from": 0, "to": 0}
    notifying.assert_not_called()
    assert _queue_notices(world) == []


def test_a_default_queue_with_someone_waiting_already_is_not_told_again(world):
    _queued(world, world.sales)
    _queued(world, world.support)

    with patch.object(followup, "notify", wraps=followup.notify) as notifying:
        change = groups.delete_group(_viewer(world), world.support, now=NOW)

    assert change.done and change.deleted.queued_moved == 1 and not change.deleted.default_queue_was_empty
    notifying.assert_not_called()
    assert change.claims == () and _queue_notices(world) == []


def test_no_one_is_told_when_none_waits_after_the_queue_is_chosen_for(world):
    _set(world, "workbench_account", "id", world.jia, presence="online")
    queued = _queued(world, world.support)

    change = groups.delete_group(_viewer(world), world.support, now=NOW)

    assert change.done and change.deleted.queued_moved == 1 and change.deleted.default_queue_was_empty
    assert [(selection.conversation_id, selection.outcome) for selection in change.openings] == [
        (queued, assignment.ASSIGNED)
    ]
    assert _conversation_of(world, queued)["assignee_id"] == world.jia
    assert change.claims == () and _queue_notices(world) == []


def test_a_deletion_with_the_queue_failing_is_still_done(world, caplog):
    caplog.set_level(logging.WARNING, logger=manage.__name__)
    _queued(world, world.support)

    with patch.object(assignment, "fill_openings", side_effect=_lost_connection()):
        change = groups.delete_group(_viewer(world), world.support, now=NOW)

    assert change.done and change.openings is None
    assert _group(world, world.support)["deleted_at"] == NOW_MS
    assert len(_warnings(caplog)) == 1
    # Still waiting, so still told.
    assert [claimed.account_id for claimed in change.claims] == [world.ding]


@pytest.mark.parametrize("which", ["default", "category"])
def test_the_default_group_and_one_a_category_points_to_are_refused_with_nothing_changed(world, which):
    if which == "default":
        group, reason = world.sales, "default_group"
        _queued(world, world.sales)
    else:
        group, reason = world.support, "group_has_categories"
        _insert(world.url, "conversation_category", category_row(world.tenant, world.support))
        _queued(world, world.support)
    before = _everything(world.url)

    change = groups.delete_group(_viewer(world), group, now=NOW)

    assert change.refused == reason and not change.done and change.deleted is None
    assert _everything(world.url) == before


@pytest.mark.parametrize("which", ["deleted", "another_tenants", "not_there"])
def test_deleting_a_group_not_there_is_group_not_found(world, which):
    group = {"deleted": world.old_group, "another_tenants": world.other_group, "not_there": 999_999}[which]
    before = _everything(world.url)

    assert groups.delete_group(_viewer(world), group, now=NOW).refused == groups.GROUP_NOT_FOUND
    assert _everything(world.url) == before


# -- who may change ---------------------------------------------------------------------------


def _every_change(world: World, account: int) -> dict:
    viewer = _viewer(world, account)
    return {
        "create": lambda: groups.create_group(viewer, name="Billing", now=NOW),
        "rename": lambda: groups.rename_group(viewer, world.support, name="Help desk", now=NOW),
        "members": lambda: groups.set_members(viewer, world.support, account_ids=[world.jia], now=NOW),
        "delete": lambda: groups.delete_group(viewer, world.support, now=NOW),
    }


@pytest.mark.parametrize("what", ["create", "rename", "members", "delete"])
@pytest.mark.parametrize("who", ["colleague", "disabled", "another_tenants"])
def test_anyone_but_an_enabled_supervisor_of_the_tenant_is_refused(world, what, who):
    account = world.ding
    if who == "colleague":
        account = world.jia
    elif who == "disabled":
        _set(world, "workbench_account", "id", world.ding, disabled_at=CREATED)
    else:
        account = world.other_supervisor
    queued = _queued(world, world.support)
    before = _everything(world.url)

    change = _every_change(world, account)[what]()

    assert change.refused == groups.SUPERVISOR_ONLY and not change.done
    assert _everything(world.url) == before
    assert _conversation_of(world, queued)["group_id"] == world.support


@pytest.mark.parametrize("what", ["create", "members", "delete"])
def test_a_supervisor_disabled_while_waiting_is_refused_and_a_deletion_rolled_back_whole(world, what):
    _queued(world, world.support)
    _held(world, world.support, world.yi)
    before = _everything(world.url)

    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: cursor.execute(
            "UPDATE workbench_account SET disabled_at = '2026-12-15 09:00:00' WHERE id = %s", (world.ding,)
        ),
        {what: _every_change(world, world.ding)[what]},
    )

    assert done[what].refused == groups.SUPERVISOR_ONLY
    after = _everything(world.url)
    for table in ("agent_group", "agent_group_member", "customer_conversation", "assignment_event",
                  "workbench_notice", "config_change"):
        assert after[table] == before[table], table


def test_a_database_error_is_manage_unavailable_and_nothing_is_changed(world):
    queued = _queued(world, world.support)

    with patch.object(manage.operations, "lock", side_effect=_lost_connection()):
        with pytest.raises(manage.ManageUnavailable) as raised:
            groups.delete_group(_viewer(world), world.support, now=NOW)

    assert "delete the group" in str(raised.value) and "2013" in str(raised.value)
    assert _group(world, world.support)["deleted_at"] is None
    assert _conversation_of(world, queued)["group_id"] == world.support
    assert _records(world.url) == []
