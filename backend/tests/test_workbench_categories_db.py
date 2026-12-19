"""A supervisor's conversation categories against a database (CHAT-TASK-085).

DESIGN_WORKBENCH.md 0.5 section 5.6, D-13 and section 8. Every test here is
marked `integration` and starts from an empty database migrated to head, read
and written through the app's runtime engine, with the tenants written
straight in:

- the tenant, on the workbench: channel `main`, which assigns; the groups
  Sales (the default), Support and Old (deleted); 甲 (`jia`), a colleague in
  Sales; 丁 (`ding`) and 戊 (`wu`), supervisors. No category yet;
- another tenant, with a group, a category and a supervisor of its own.

Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import categories, grouping, groups, manage, views
from tests.test_migrations import (
    account_row,
    at_head,
    category_row,
    channel_row,
    conversation_row,
    event_row,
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
# NOW as DATETIME(3) keeps it, and as a record spells it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
NOW_RECORDED = "2026-12-15 10:00:00.123"
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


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
            ("conversation_category", "id"),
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
    support: int
    old_group: int
    jia: int
    ding: int
    wu: int
    other_tenant: int
    other_group: int
    other_category: int
    other_supervisor: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    main = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    support = _insert(url, "agent_group", group_row(tenant, "Support"))
    old_group = _insert(url, "agent_group", group_row(tenant, "Old", deleted_at=CREATED))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    wu = _insert(url, "workbench_account", account_row(tenant, "wu", role="supervisor", created_at=CREATED))
    _insert(url, "agent_group_member", member_row(sales, jia))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Elsewhere"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_category = _insert(url, "conversation_category", category_row(other_tenant, other_group, "Billing"))
    other_supervisor = _insert(url, "workbench_account", account_row(other_tenant, "ding", role="supervisor"))
    return World(
        url, tenant, main, sales, support, old_group, jia, ding, wu,
        other_tenant, other_group, other_category, other_supervisor,
    )


def _viewer(world: World, account: int | None = None, role: str = "supervisor") -> views.Viewer:
    return views.Viewer(world.tenant, world.ding if account is None else account, role)


def _set(world: World, table: str, key: str, id_: int, **values) -> None:
    columns = ", ".join(f"{column} = %s" for column in values)
    _execute(world.url, f"UPDATE {table} SET {columns} WHERE {key} = %s", (*values.values(), id_))


def _category(world: World, group: int, name: str, **values) -> int:
    return _insert(world.url, "conversation_category", category_row(world.tenant, group, name, **values))


def _category_of(world: World, category: int) -> dict:
    [row] = _rows(world.url, "SELECT * FROM conversation_category WHERE id = %s", (category,))
    return row


def _live(world: World) -> list[dict]:
    return _rows(
        world.url,
        "SELECT * FROM conversation_category WHERE tenant_id = %s AND deleted_at IS NULL ORDER BY id",
        (world.tenant,),
    )


def _what(record: dict) -> dict:
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


def _menu_order(world: World) -> list[int]:
    """The categories' ids in the order grouping.py offers them to the model and the menu."""
    found = grouping._read_categories(tenancy_db.runtime_engine(), world.tenant)
    return [category.id for category in grouping.capped(found, world.tenant)]


_refs = iter(range(60900850001, 60999999999))


def _conversation(world: World, **values) -> int:
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": MORNING,
        **values,
    }
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.main, str(next(_refs)), **row))


def _lost_connection() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("SELECT", None, pymysql.err.OperationalError(2013, "Lost connection"))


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


# -- reading ----------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["jia", "ding"])
def test_a_colleague_and_a_supervisor_read_the_categories_in_the_menus_order(world, who):
    role = "agent" if who == "jia" else "supervisor"
    returns = _category(world, world.support, "Returns", position=2, description="Sending it back")
    orders = _category(world, world.sales, "Orders", position=1)
    billing = _category(world, world.sales, "Billing", position=1)
    _category(world, world.sales, "Gone", position=0, deleted_at=CREATED)
    first = _category(world, world.support, "First", position=0)

    found = categories.read_categories(_viewer(world, getattr(world, who), role))

    assert found == (
        categories.Category(first, "First", None, views.Named(world.support, "Support"), 0),
        categories.Category(orders, "Orders", None, views.Named(world.sales, "Sales"), 1),
        categories.Category(billing, "Billing", None, views.Named(world.sales, "Sales"), 1),
        categories.Category(returns, "Returns", "Sending it back", views.Named(world.support, "Support"), 2),
    )
    assert [category.id for category in found] == _menu_order(world)


def test_a_tenant_with_no_categories_reads_none(world):
    assert categories.read_categories(_viewer(world)) == ()


# -- creating ---------------------------------------------------------------------------------


def test_a_category_is_created_trimmed_and_recorded_with_every_column(world):
    change = categories.create_category(
        _viewer(world), name="  Orders ", group_id=world.support, description="  Where my order is \n",
        position=5, now=NOW,
    )

    assert change.done and change.changed
    assert change.category == categories.Category(
        change.category_id, "Orders", "Where my order is", views.Named(world.support, "Support"), 5
    )
    row = _category_of(world, change.category_id)
    assert (row["tenant_id"], row["name"], row["description"], row["group_id"], row["position"], row["deleted_at"]) == (
        world.tenant, "Orders", "Where my order is", world.support, 5, None
    )
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "conversation_category.create",
        "target_type": "conversation_category",
        "target_id": change.category_id,
        "changes": {
            "name": {"from": None, "to": "Orders"},
            "description": {"from": None, "to": "Where my order is"},
            "group_id": {"from": None, "to": world.support},
            "position": {"from": None, "to": 5},
        },
    }
    assert record["created_at"] == NOW_MS


def test_a_description_left_out_or_empty_is_none_and_not_recorded(world):
    left_out = categories.create_category(_viewer(world), name="Orders", group_id=world.sales, now=NOW)
    empty = categories.create_category(_viewer(world), name="Billing", group_id=world.sales, description="  ", now=NOW)

    for change in (left_out, empty):
        assert change.done and _category_of(world, change.category_id)["description"] is None
    for record in _records(world.url):
        assert "description" not in record["changes"]


def test_twenty_four_characters_and_the_positions_bounds_are_kept_whole(world):
    longest = categories.create_category(_viewer(world), name="类" * 24, group_id=world.sales, position=0, now=NOW)
    highest = categories.create_category(_viewer(world), name="d" * 24, group_id=world.sales, position=32767,
                                         description="说" * 255, now=NOW)

    assert longest.done and _category_of(world, longest.category_id)["name"] == "类" * 24
    row = _category_of(world, highest.category_id)
    assert (row["name"], row["position"], row["description"]) == ("d" * 24, 32767, "说" * 255)


def test_anything_written_wrong_writes_nothing(world):
    category = _category(world, world.sales, "Orders")
    before = _everything(world.url)

    for name in ("", "a" * 25, "Or\nders", "7", "１２"):
        assert categories.create_category(_viewer(world), name=name, group_id=world.sales, now=NOW).refused == (
            categories.INVALID_NAME
        )
        assert categories.update_category(_viewer(world), category, name=name, now=NOW).refused == (
            categories.INVALID_NAME
        )
    for description in ("d" * 256, "a\tb"):
        assert categories.update_category(_viewer(world), category, description=description, now=NOW).refused == (
            categories.INVALID_DESCRIPTION
        )
    for position in (-1, 32768):
        assert categories.create_category(
            _viewer(world), name="Billing", group_id=world.sales, position=position, now=NOW
        ).refused == categories.INVALID_POSITION
    assert _everything(world.url) == before


def test_a_category_with_no_position_goes_last(world):
    first = categories.create_category(_viewer(world), name="First", group_id=world.sales, now=NOW)
    assert first.category.position == 0

    _category(world, world.sales, "Far", position=7)
    _category(world, world.sales, "Gone", position=100, deleted_at=CREATED)
    after = categories.create_category(_viewer(world), name="After", group_id=world.sales, now=NOW)

    assert after.category.position == 8
    assert [category.id for category in categories.read_categories(_viewer(world))][-1] == after.category_id
    assert _menu_order(world)[-1] == after.category_id


def test_no_position_after_the_highest_is_the_highest(world):
    top = _category(world, world.sales, "Top", position=32767)

    change = categories.create_category(_viewer(world), name="Also top", group_id=world.sales, now=NOW)

    assert change.category.position == 32767
    # Of the same position, the later id is after.
    assert _menu_order(world) == [top, change.category_id]
    assert [category.id for category in categories.read_categories(_viewer(world))] == [top, change.category_id]


@pytest.mark.parametrize("name", ["Orders", "orders", "  ORDERS  ", "strasse"])
def test_the_name_of_another_category_not_deleted_is_taken_whatever_its_case(world, name):
    _category(world, world.sales, "Orders")
    _category(world, world.support, "Straße")
    before = _everything(world.url)

    change = categories.create_category(_viewer(world), name=name, group_id=world.support, now=NOW)

    assert change.refused == categories.NAME_TAKEN and not change.done
    assert _everything(world.url) == before


@pytest.mark.parametrize("name", ["Gone", "billing"])
def test_a_deleted_categorys_name_and_another_tenants_are_free(world, name):
    _category(world, world.sales, "Gone", deleted_at=CREATED)

    change = categories.create_category(_viewer(world), name=name, group_id=world.sales, now=NOW)

    assert change.done and _category_of(world, change.category_id)["name"] == name


@pytest.mark.parametrize("which", ["deleted", "another_tenants", "not_there"])
def test_a_group_not_there_deleted_or_another_tenants_is_group_not_found(world, which):
    group = {"deleted": world.old_group, "another_tenants": world.other_group, "not_there": 999_999}[which]
    category = _category(world, world.sales, "Orders")
    before = _everything(world.url)

    created = categories.create_category(_viewer(world), name="Billing", group_id=group, now=NOW)
    updated = categories.update_category(_viewer(world), category, group_id=group, name="Billing", now=NOW)

    assert created.refused == updated.refused == categories.GROUP_NOT_FOUND
    assert _everything(world.url) == before


# -- ten at most ------------------------------------------------------------------------------


def test_the_eleventh_is_refused_and_after_one_deleted_another_is_created(world):
    ids = [_category(world, world.sales, f"Kind {number}", position=number) for number in range(9)]
    _category(world, world.sales, "Gone before", deleted_at=CREATED)
    tenth = categories.create_category(_viewer(world), name="Tenth", group_id=world.sales, now=NOW)
    assert tenth.done
    before = _everything(world.url)

    eleventh = categories.create_category(_viewer(world), name="Eleventh", group_id=world.sales, now=NOW)

    assert eleventh.refused == categories.TOO_MANY_CATEGORIES and not eleventh.done
    assert _everything(world.url) == before

    assert categories.delete_category(_viewer(world), ids[3], now=NOW).done
    again = categories.create_category(_viewer(world), name="Eleventh", group_id=world.sales, now=NOW)
    assert again.done
    assert len(_live(world)) == 10


def test_another_tenants_categories_do_not_count(world):
    for number in range(9):
        _insert(world.url, "conversation_category", category_row(world.other_tenant, world.other_group, f"K{number}"))
    for number in range(10):
        assert categories.create_category(_viewer(world), name=f"Mine {number}", group_id=world.sales, now=NOW).done


def test_two_supervisors_creating_the_tenth_at_once_make_one(world):
    for number in range(9):
        _category(world, world.sales, f"Kind {number}")

    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: None,
        {
            "ding": lambda: categories.create_category(_viewer(world), name="Billing", group_id=world.sales, now=NOW),
            "wu": lambda: categories.create_category(
                _viewer(world, world.wu), name="Refunds", group_id=world.support, now=NOW
            ),
        },
    )

    assert sorted((change.done, change.refused) for change in done.values()) == [
        (False, categories.TOO_MANY_CATEGORIES),
        (True, None),
    ]
    assert len(_live(world)) == 10
    [record] = _records(world.url)
    assert record["action"] == "conversation_category.create"


def test_two_supervisors_creating_the_same_name_at_once_make_one(world):
    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: None,
        {
            "ding": lambda: categories.create_category(_viewer(world), name="Billing", group_id=world.sales, now=NOW),
            "wu": lambda: categories.create_category(
                _viewer(world, world.wu), name=" BILLING", group_id=world.support, now=NOW
            ),
        },
    )

    assert sorted((change.done, change.refused) for change in done.values()) == [
        (False, categories.NAME_TAKEN),
        (True, None),
    ]
    assert len(_live(world)) == 1


# -- a group deleted at the same time -----------------------------------------------------------


def _no_category_points_to_a_deleted_group(world: World) -> None:
    rows = _rows(
        world.url,
        "SELECT c.id FROM conversation_category c JOIN agent_group g ON g.id = c.group_id"
        " WHERE c.tenant_id = %s AND c.deleted_at IS NULL AND g.deleted_at IS NOT NULL",
        (world.tenant,),
    )
    assert rows == []


@pytest.mark.parametrize("how", ["create", "update"])
def test_a_group_deleted_while_a_category_is_pointed_to_it_leaves_none_pointing_to_it(world, how):
    category = _category(world, world.sales, "Orders")
    if how == "create":
        def point():
            return categories.create_category(_viewer(world, world.wu), name="Returns", group_id=world.support, now=NOW)
    else:
        def point():
            return categories.update_category(_viewer(world, world.wu), category, group_id=world.support, now=NOW)

    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: None,
        {
            "delete": lambda: groups.delete_group(_viewer(world), world.support, now=NOW),
            "point": point,
        },
    )

    deleted, pointed = done["delete"], done["point"]
    assert (deleted.done, pointed.done) in ((True, False), (False, True))
    if deleted.done:
        assert pointed.refused == categories.GROUP_NOT_FOUND
    else:
        assert deleted.refused == groups.bulk.GROUP_HAS_CATEGORIES
    _no_category_points_to_a_deleted_group(world)
    assert len(_records(world.url)) == 1


def test_a_group_a_category_points_to_is_not_deleted_and_one_deleted_is_not_pointed_to(world):
    category = _category(world, world.sales, "Orders")

    assert categories.update_category(_viewer(world), category, group_id=world.support, now=NOW).done
    assert groups.delete_group(_viewer(world), world.support, now=NOW).refused == groups.bulk.GROUP_HAS_CATEGORIES

    assert categories.update_category(_viewer(world), category, group_id=world.sales, now=NOW).done
    assert groups.delete_group(_viewer(world), world.support, now=NOW).done
    assert categories.update_category(_viewer(world), category, group_id=world.support, now=NOW).refused == (
        categories.GROUP_NOT_FOUND
    )
    _no_category_points_to_a_deleted_group(world)


# -- updating ---------------------------------------------------------------------------------


def test_only_what_is_given_is_changed_and_recorded(world):
    category = _category(world, world.sales, "Orders", description="Where my order is", position=3)
    before = _category_of(world, category)

    change = categories.update_category(_viewer(world, world.wu), category, position=4, now=NOW)

    assert change.done and change.changed
    assert _category_of(world, category) == {**before, "position": 4}
    assert change.category == categories.Category(
        category, "Orders", "Where my order is", views.Named(world.sales, "Sales"), 4
    )
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:wu",
        "action": "conversation_category.update",
        "target_type": "conversation_category",
        "target_id": category,
        "changes": {"position": {"from": 3, "to": 4}},
    }


def test_everything_given_is_changed_and_each_column_recorded(world):
    category = _category(world, world.sales, "Orders", description="Where my order is", position=3)

    change = categories.update_category(
        _viewer(world), category, name=" Returns ", description="Sending it back", group_id=world.support,
        position=0, now=NOW,
    )

    assert change.done and change.changed
    row = _category_of(world, category)
    assert (row["name"], row["description"], row["group_id"], row["position"]) == (
        "Returns", "Sending it back", world.support, 0
    )
    [record] = _records(world.url)
    assert record["changes"] == {
        "name": {"from": "Orders", "to": "Returns"},
        "description": {"from": "Where my order is", "to": "Sending it back"},
        "group_id": {"from": world.sales, "to": world.support},
        "position": {"from": 3, "to": 0},
    }


@pytest.mark.parametrize("cleared", [None, "", "   "])
def test_a_description_can_be_cleared(world, cleared):
    category = _category(world, world.sales, "Orders", description="Where my order is")

    change = categories.update_category(_viewer(world), category, description=cleared, now=NOW)

    assert change.done and change.changed and change.category.description is None
    assert _category_of(world, category)["description"] is None
    [record] = _records(world.url)
    assert record["changes"] == {"description": {"from": "Where my order is", "to": None}}


def test_the_same_values_or_none_given_succeed_and_write_nothing(world):
    category = _category(world, world.sales, "Orders", description="Where my order is", position=3)
    before = _everything(world.url)

    same = categories.update_category(
        _viewer(world), category, name="  Orders ", description=" Where my order is ", group_id=world.sales,
        position=3, now=NOW,
    )
    nothing = categories.update_category(_viewer(world), category, now=NOW)

    for change in (same, nothing):
        assert change.done and not change.changed and change.category_id == category
        assert change.category.name == "Orders"
    assert _everything(world.url) == before


def test_renamed_to_itself_in_another_case_is_a_change(world):
    category = _category(world, world.sales, "Orders")

    change = categories.update_category(_viewer(world), category, name="ORDERS", now=NOW)

    assert change.done and change.changed
    [record] = _records(world.url)
    assert record["changes"] == {"name": {"from": "Orders", "to": "ORDERS"}}


def test_renamed_to_another_categorys_name_is_taken_and_to_a_deleted_ones_is_not(world):
    category = _category(world, world.sales, "Orders")
    _category(world, world.sales, "Billing")
    _category(world, world.sales, "Gone", deleted_at=CREATED)
    before = _everything(world.url)

    assert categories.update_category(_viewer(world), category, name="billing", now=NOW).refused == (
        categories.NAME_TAKEN
    )
    assert _everything(world.url) == before

    assert categories.update_category(_viewer(world), category, name="gone", now=NOW).changed


@pytest.mark.parametrize("which", ["deleted", "another_tenants", "not_there"])
def test_a_category_not_there_deleted_or_another_tenants_is_category_not_found(world, which):
    deleted = _category(world, world.sales, "Gone", deleted_at=CREATED)
    category = {"deleted": deleted, "another_tenants": world.other_category, "not_there": 999_999}[which]
    before = _everything(world.url)

    updated = categories.update_category(_viewer(world), category, name="Fresh", now=NOW)
    nothing = categories.update_category(_viewer(world), category, now=NOW)
    deleting = categories.delete_category(_viewer(world), category, now=NOW)

    assert updated.refused == nothing.refused == deleting.refused == categories.CATEGORY_NOT_FOUND
    assert _everything(world.url) == before


# -- deleting ---------------------------------------------------------------------------------


def test_a_category_deleted_is_marked_recorded_and_still_named_in_the_assignment_records(world):
    category = _category(world, world.support, "Orders")
    conversation = _conversation(world, group_id=world.support, queued_at=MORNING)
    _insert(
        world.url, "assignment_event",
        event_row(world.tenant, conversation, kind="group_set", actor_kind="auto", reason="menu_choice",
                  to_group_id=world.support, category_id=category, created_at=MORNING),
    )

    change = categories.delete_category(_viewer(world), category, now=NOW)

    assert change.done and change.changed and change.category_id == category and change.category is None
    row = _category_of(world, category)
    assert (row["name"], row["deleted_at"]) == ("Orders", NOW_MS)
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "conversation_category.delete",
        "target_type": "conversation_category",
        "target_id": category,
        "changes": {"deleted_at": {"from": None, "to": NOW_RECORDED}},
    }
    assert categories.read_categories(_viewer(world)) == ()
    detail = views.conversation(_viewer(world), conversation, now=NOW)
    assert [event.category for event in detail.events if event.kind == "group_set"] == [
        views.Named(category, "Orders")
    ]


def test_deleting_leaves_the_conversations_and_a_menu_not_yet_answered_as_they_are(world):
    category = _category(world, world.support, "Orders")
    other = _category(world, world.sales, "Billing")
    waiting = _conversation(
        world, grouping_due_at=NOW_MS + timedelta(minutes=2), menu_options=json.dumps([category, other])
    )
    before = _everything(world.url)

    assert categories.delete_category(_viewer(world), category, now=NOW).done

    after = _everything(world.url)
    for table in ("customer_conversation", "assignment_event", "agent_group", "assignment_settings"):
        assert after[table] == before[table], table
    assert json.loads(_rows(world.url, "SELECT menu_options FROM customer_conversation WHERE id = %s",
                            (waiting,))[0]["menu_options"]) == [category, other]


def test_a_category_deleted_twice_is_not_found_the_second_time(world):
    category = _category(world, world.sales, "Orders")

    assert categories.delete_category(_viewer(world), category, now=NOW).done
    again = categories.delete_category(_viewer(world), category, now=NOW + timedelta(minutes=1))

    assert again.refused == categories.CATEGORY_NOT_FOUND
    assert _category_of(world, category)["deleted_at"] == NOW_MS
    assert len(_records(world.url)) == 1


# -- who may change ---------------------------------------------------------------------------


def _every_change(world: World, account: int, category: int) -> dict:
    viewer = _viewer(world, account)
    return {
        "create": lambda: categories.create_category(viewer, name="Billing", group_id=world.sales, now=NOW),
        "update": lambda: categories.update_category(viewer, category, name="Returns", now=NOW),
        "delete": lambda: categories.delete_category(viewer, category, now=NOW),
    }


@pytest.mark.parametrize("what", ["create", "update", "delete"])
@pytest.mark.parametrize("who", ["colleague", "disabled", "another_tenants"])
def test_anyone_but_an_enabled_supervisor_of_the_tenant_is_refused(world, what, who):
    category = _category(world, world.sales, "Orders")
    account = world.ding
    if who == "colleague":
        account = world.jia
    elif who == "disabled":
        _set(world, "workbench_account", "id", world.ding, disabled_at=CREATED)
    else:
        account = world.other_supervisor
    before = _everything(world.url)

    change = _every_change(world, account, category)[what]()

    assert change.refused == categories.SUPERVISOR_ONLY and not change.done
    assert _everything(world.url) == before


@pytest.mark.parametrize("what", ["create", "update", "delete"])
def test_a_supervisor_disabled_while_waiting_is_refused_with_nothing_changed(world, what):
    category = _category(world, world.sales, "Orders")
    before = _everything(world.url)

    done = _while_the_settings_row_is_held(
        world,
        lambda cursor: cursor.execute(
            "UPDATE workbench_account SET disabled_at = '2026-12-15 09:00:00' WHERE id = %s", (world.ding,)
        ),
        {what: _every_change(world, world.ding, category)[what]},
    )

    assert done[what].refused == categories.SUPERVISOR_ONLY
    after = _everything(world.url)
    for table in ("conversation_category", "agent_group", "customer_conversation", "config_change"):
        assert after[table] == before[table], table


def test_each_change_writes_one_record_and_none_without_a_change(world):
    created = categories.create_category(_viewer(world), name="Orders", group_id=world.sales, now=NOW)
    categories.update_category(_viewer(world), created.category_id, name="Orders", now=NOW)
    categories.update_category(_viewer(world), created.category_id, name="Returns", position=2, now=NOW)
    categories.update_category(_viewer(world), created.category_id, now=NOW)
    categories.delete_category(_viewer(world), created.category_id, now=NOW)

    assert [(record["action"], record["target_id"]) for record in _records(world.url)] == [
        ("conversation_category.create", created.category_id),
        ("conversation_category.update", created.category_id),
        ("conversation_category.delete", created.category_id),
    ]


def test_a_database_error_is_manage_unavailable_and_nothing_is_changed(world):
    category = _category(world, world.sales, "Orders")

    with patch.object(manage.operations, "lock", side_effect=_lost_connection()):
        with pytest.raises(manage.ManageUnavailable) as raised:
            categories.delete_category(_viewer(world), category, now=NOW)

    assert "delete the category" in str(raised.value) and "2013" in str(raised.value)
    assert _category_of(world, category)["deleted_at"] is None
    assert _records(world.url) == []
