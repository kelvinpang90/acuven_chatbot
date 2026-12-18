"""The manual operations against a database (CHAT-TASK-049).

DESIGN_WORKBENCH.md sections 5.8, 5.9, 6.3, 6.4 and D-8, and
REQUIREMENTS_ASSIGNMENT.md section 5's examples 6, 8 and 9. Every test here is
marked `integration` and starts from an empty database migrated to head, with
the examples' tenant written straight in: a WhatsApp channel that assigns, the
sales group of 甲 (`jia`) and 乙 (`yi`), the after-sales group of 丙 (`bing`),
and 丁 (`ding`), a supervisor in no group. Everyone starts away. A second
tenant, with a channel, an account and a group of its own, stands for
everything of another tenant. What a test leaves alone it compares row for row
with how it was. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.conversations import store
from app.tenancy import db as tenancy_db
from app.tenancy.resolve import ResolvedChannel
from app.workbench import assignment, operations
from tests.test_migrations import (
    account_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    insert,
    member_row,
    meta_app_row,
    migrate,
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
REPLY_TIMEOUT = timedelta(seconds=300)
LIMIT = 5
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


def _idle() -> timedelta:
    return timedelta(seconds=settings.handover_idle_seconds)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the operations tests")
    yield engine
    engine.dispose()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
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


def _conversation_of(url, conversation) -> dict:
    [row] = _rows(url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _events(url, conversation) -> list[dict]:
    rows = _rows(url, "SELECT * FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id", (conversation,))
    return [{key: value for key, value in row.items() if key != "id"} for row in rows]


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_account", "id"),
            ("assignment_settings", "tenant_id"),
            ("channel", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    other_tenant: int
    other_channel: int
    other_group: int
    other_account: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "222", assignment_enabled=1))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_account = _insert(url, "workbench_account", account_row(other_tenant, "jia", role="supervisor"))
    _insert(url, "agent_group_member", member_row(other_group, other_account))
    return World(
        url, tenant, channel, sales, after_sales, jia, yi, bing, ding,
        other_tenant, other_channel, other_group, other_account,
    )


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


_refs = iter(range(60200000001, 60299999999))


def _conversation(world: World, *, tenant=None, channel=None, **values) -> int:
    tenant = world.tenant if tenant is None else tenant
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(tenant, channel, str(next(_refs)), **values))


def _customer_round(since=MORNING, **overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": since,
    }
    return {**row, **overrides}


def _with_ai(world: World, **values) -> int:
    return _conversation(world, **values)


def _grouping(world: World, **overrides) -> int:
    """The customer asked for a person; the menu is out, no group yet."""
    return _conversation(
        world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1, 2]", **overrides)
    )


def _queued(world: World, group=None, since=MORNING, **overrides) -> int:
    group = world.sales if group is None else group
    return _conversation(world, **_customer_round(since, group_id=group, queued_at=since, **overrides))


def _held(world: World, account: int, *, group=None, origin="customer", since=MORNING, **overrides) -> int:
    """`account` has it and has replied in it."""
    group = world.sales if group is None else group
    row = _customer_round(
        since,
        state="human",
        via="customer" if origin == "customer" else "workbench",
        last_human_at=since,
        round_origin=origin,
        group_id=group,
        assignee_id=account,
        assigned_at=since,
        round_last_replier_id=account,
    )
    return _conversation(world, **{**row, **overrides})


def _event(world: World, conversation: int, kind: str, actor_kind: str, **columns) -> dict:
    event = {
        "tenant_id": world.tenant,
        "customer_conversation_id": conversation,
        "round_no": 1,
        "kind": kind,
        "from_account_id": None,
        "to_account_id": None,
        "from_group_id": None,
        "to_group_id": None,
        "actor_kind": actor_kind,
        "actor_account_id": None,
        "reason": None,
        "category_id": None,
        "created_at": NOW_MS,
    }
    return {**event, **columns}


def _claim(engine, world, conversation, actor, now=NOW):
    return operations.claim(engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=actor, now=now)


def _transfer(engine, world, conversation, actor, target, now=NOW):
    return operations.transfer(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=actor, target_id=target, now=now
    )


def _assign(engine, world, conversation, actor, target, now=NOW):
    return operations.assign(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=actor, target_id=target, now=now
    )


def _to_group(engine, world, conversation, actor, group, now=NOW):
    return operations.transfer_to_group(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=actor, group_id=group, now=now
    )


def _handback(engine, world, conversation, actor, now=NOW):
    return operations.handback(engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=actor, now=now)


def _all_five(engine, world, conversation, actor=None):
    """Each of the five operations once, as a supervisor would ask, with 乙 or the sales group to go to."""
    actor = world.ding if actor is None else actor
    return {
        "claim": _claim(engine, world, conversation, actor),
        "transfer": _transfer(engine, world, conversation, actor, world.yi),
        "assign": _assign(engine, world, conversation, actor, world.yi),
        "transfer_to_group": _to_group(engine, world, conversation, actor, world.after_sales),
        "handback": _handback(engine, world, conversation, actor),
    }


# -- claiming --------------------------------------------------------------------------------


def test_taking_over_a_conversation_with_the_ai(world, engine):
    conversation = _with_ai(world)
    before = _conversation_of(world.url, conversation)

    result = _claim(engine, world, conversation, world.jia)

    assert result.done and result.tell == operations.TELL_NOTHING
    assert (result.assignee_id, result.queued_group_id, result.freed_account_id) == (world.jia, None, None)
    after = _conversation_of(world.url, conversation)
    assert after == {
        **before,
        "state": "human",
        "via": "workbench",
        "since": NOW_MS,
        "last_human_at": NOW_MS,
        "expires_at": NOW_MS + _idle(),
        "round_no": 1,
        "round_origin": "staff",
        "assignee_id": world.jia,
        "assigned_at": NOW_MS,
        "reply_due_at": NOW_MS + REPLY_TIMEOUT,
        "updated_at": NOW_MS,
    }
    assert result.before == before and result.after == after
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "agent", actor_account_id=world.jia),
        _event(world, conversation, "assigned", "agent", actor_account_id=world.jia, to_account_id=world.jia, reason="takeover"),
    ]


def test_claiming_one_in_the_queue_keeps_its_state_and_group(world, engine):
    conversation = _queued(world)
    before = _conversation_of(world.url, conversation)

    result = _claim(engine, world, conversation, world.yi)

    assert result.done and result.tell == operations.TELL_NOTHING
    assert _conversation_of(world.url, conversation) == {
        **before,
        "queued_at": None,
        "assignee_id": world.yi,
        "assigned_at": NOW_MS,
        "reply_due_at": NOW_MS + REPLY_TIMEOUT,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, conversation) == [
        _event(world, conversation, "assigned", "agent", actor_account_id=world.yi, to_account_id=world.yi, reason="claim")
    ]


def test_claiming_one_waiting_for_its_group_tells_the_customer_it_went_to_a_colleague(world, engine):
    conversation = _grouping(world)
    result = _claim(engine, world, conversation, world.jia)
    assert result.done and result.tell == operations.TELL_ASSIGNED
    after = _conversation_of(world.url, conversation)
    assert (after["grouping_due_at"], after["menu_options"], after["assignee_id"]) == (None, None, world.jia)


def test_claiming_one_someone_has_is_refused_with_who_has_it(world, engine):
    conversation = _held(world, world.yi)
    before = _everything(world.url)

    result = _claim(engine, world, conversation, world.jia)

    assert result.refused == "already_assigned" and not result.done
    assert result.assignee_id == world.yi and result.before == result.after
    assert _everything(world.url) == before


def test_claiming_a_lapsed_round_ends_it_first_and_fills_the_room_it_frees(world, engine):
    _online(world, world.yi)
    waiting = _queued(world, since=MORNING + timedelta(minutes=5))
    # 乙's round from yesterday, long past its expiry and not yet ended by the loop.
    yesterday = MORNING - timedelta(days=2)
    lapsed = _held(world, world.yi, since=yesterday, expires_at=yesterday + timedelta(hours=24))

    result = _claim(engine, world, lapsed, world.jia)

    assert result.done and result.freed_account_id == world.yi
    after = _conversation_of(world.url, lapsed)
    assert (after["round_no"], after["round_origin"], after["assignee_id"], after["last_agent_id"]) == (
        2, "staff", world.jia, world.yi,
    )
    assert [event["kind"] for event in _events(world.url, lapsed)] == ["round_ended", "round_started", "assigned"]
    assert result.openings == (assignment.Selection(waiting, assignment.ASSIGNED, world.yi, "round_robin"),)


def test_example_6_two_colleagues_claim_at_once_and_only_one_gets_it(world, engine):
    conversation = _queued(world)
    holder = raw(world.url)
    results = {}
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        threads = [
            threading.Thread(target=lambda who=who: results.__setitem__(who, _claim(engine, world, conversation, who)))
            for who in (world.jia, world.yi)
        ]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert not results
        holder.rollback()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()

    assert not any(thread.is_alive() for thread in threads)
    winners = [who for who, result in results.items() if result.done]
    [loser] = [result for result in results.values() if not result.done]
    assert len(winners) == 1
    assert loser.refused == "already_assigned" and loser.assignee_id == winners[0]
    assert _conversation_of(world.url, conversation)["assignee_id"] == winners[0]
    assert len(_events(world.url, conversation)) == 1


# -- transferring to a colleague and a supervisor's assignment -------------------------------


def test_transferring_to_a_colleague(world, engine):
    conversation = _held(world, world.jia)
    before = _conversation_of(world.url, conversation)

    result = _transfer(engine, world, conversation, world.jia, world.yi)

    assert result.done and result.tell == operations.TELL_NOTHING
    assert (result.assignee_id, result.freed_account_id) == (world.yi, world.jia)
    # No one online: nothing to fill, and nothing went wrong.
    assert result.openings == ()
    assert _conversation_of(world.url, conversation) == {
        **before,
        "assignee_id": world.yi,
        "assigned_at": NOW_MS,
        "reply_due_at": NOW_MS + REPLY_TIMEOUT,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, conversation) == [
        _event(
            world, conversation, "transferred", "agent",
            actor_account_id=world.jia, from_account_id=world.jia, to_account_id=world.yi,
        )
    ]


def test_a_staff_round_transferred_becomes_the_customers(world, engine):
    conversation = _held(world, world.jia, origin="staff")
    result = _transfer(engine, world, conversation, world.jia, world.yi)
    assert result.done
    assert _conversation_of(world.url, conversation)["round_origin"] == "customer"
    assert [event["kind"] for event in _events(world.url, conversation)] == ["transferred", "origin_changed"]


def test_only_the_colleague_who_has_it_or_a_supervisor_transfers_it(world, engine):
    conversation = _held(world, world.jia)
    before = _everything(world.url)
    result = _transfer(engine, world, conversation, world.yi, world.bing)
    assert (result.refused, result.assignee_id) == ("not_holder", world.jia)
    assert _everything(world.url) == before


def test_a_supervisor_assigns_to_a_colleague_who_is_away(world, engine):
    conversation = _queued(world)
    result = _assign(engine, world, conversation, world.ding, world.bing)
    assert result.done and result.assignee_id == world.bing
    after = _conversation_of(world.url, conversation)
    assert (after["assignee_id"], after["queued_at"], after["reply_due_at"]) == (
        world.bing, None, NOW_MS + REPLY_TIMEOUT,
    )
    assert _events(world.url, conversation) == [
        _event(world, conversation, "assigned", "supervisor", actor_account_id=world.ding, to_account_id=world.bing)
    ]


def test_only_a_supervisor_assigns(world, engine):
    conversation = _held(world, world.jia)
    before = _everything(world.url)
    assert _assign(engine, world, conversation, world.jia, world.yi).refused == "supervisor_only"
    assert _everything(world.url) == before


def test_assigning_one_waiting_for_its_group_tells_the_customer(world, engine):
    conversation = _grouping(world)
    result = _assign(engine, world, conversation, world.ding, world.yi)
    assert result.done and result.tell == operations.TELL_ASSIGNED


# -- transferring to a group -----------------------------------------------------------------


def test_transferred_to_a_group_it_is_chosen_for_there(world, engine):
    _online(world, world.bing)
    conversation = _held(world, world.jia)

    result = _to_group(engine, world, conversation, world.jia, world.after_sales)

    assert result.done and result.tell == operations.TELL_NOTHING
    assert result.selection == assignment.Selection(conversation, assignment.ASSIGNED, world.bing, "round_robin")
    assert (result.assignee_id, result.queued_group_id, result.freed_account_id) == (world.bing, None, world.jia)
    after = _conversation_of(world.url, conversation)
    assert (after["group_id"], after["assignee_id"], after["queued_at"]) == (world.after_sales, world.bing, None)
    assert _events(world.url, conversation) == [
        _event(
            world, conversation, "transferred", "agent",
            actor_account_id=world.jia, from_account_id=world.jia,
            from_group_id=world.sales, to_group_id=world.after_sales,
        ),
        _event(world, conversation, "assigned", "auto", to_account_id=world.bing, reason="round_robin"),
    ]


def test_transferred_to_a_group_with_no_candidate_it_waits_in_that_groups_queue(world, engine):
    conversation = _held(world, world.jia)

    result = _to_group(engine, world, conversation, world.jia, world.after_sales)

    assert result.done and result.selection.outcome == assignment.QUEUED
    assert (result.assignee_id, result.queued_group_id) == (None, world.after_sales)
    after = _conversation_of(world.url, conversation)
    assert (after["group_id"], after["assignee_id"], after["queued_at"], after["updated_at"]) == (
        world.after_sales, None, NOW_MS, NOW_MS,
    )
    assert [event["kind"] for event in _events(world.url, conversation)] == ["transferred", "queued"]


@pytest.mark.parametrize("online, told", [(True, operations.TELL_ASSIGNED), (False, operations.TELL_QUEUED)])
def test_transferred_to_a_group_while_waiting_for_one_the_customer_is_told_as_it_came_out(world, engine, online, told):
    if online:
        _online(world, world.bing)
    conversation = _grouping(world)
    result = _to_group(engine, world, conversation, world.ding, world.after_sales)
    assert result.done and result.tell == told
    assert result.freed_account_id is None


def test_one_who_transferred_it_out_themselves_is_not_chosen_again_this_round(world, engine):
    _online(world, world.jia)
    conversation = _held(world, world.jia)

    result = _to_group(engine, world, conversation, world.jia, world.sales)

    assert result.done and result.selection.outcome == assignment.QUEUED
    assert result.queued_group_id == world.sales


def test_example_9_one_a_supervisor_assigned_it_away_from_is_chosen_again(world, engine):
    _online(world, world.jia, world.yi)
    conversation = _held(world, world.jia)
    assert _assign(engine, world, conversation, world.ding, world.yi).done

    # 乙 transferred it out himself and is passed over; 甲 only had it assigned away.
    result = _to_group(engine, world, conversation, world.yi, world.sales)

    assert result.selection == assignment.Selection(conversation, assignment.ASSIGNED, world.jia, "round_robin")


def test_a_group_already_holding_it_with_no_one_is_refused(world, engine):
    conversation = _queued(world, world.after_sales)
    before = _everything(world.url)
    assert _to_group(engine, world, conversation, world.ding, world.after_sales).refused == "already_in_group"
    assert _everything(world.url) == before


# -- handing back ----------------------------------------------------------------------------


def test_handing_back_ends_the_round(world, engine):
    conversation = _held(world, world.jia)
    before = _conversation_of(world.url, conversation)

    result = _handback(engine, world, conversation, world.jia)

    assert result.done and result.freed_account_id == world.jia and result.tell == operations.TELL_NOTHING
    assert _conversation_of(world.url, conversation) == {
        **before,
        "state": "ai",
        "via": None,
        "since": None,
        "last_human_at": None,
        "expires_at": None,
        "round_origin": None,
        "group_id": None,
        "assignee_id": None,
        "assigned_at": None,
        "round_last_replier_id": None,
        "last_agent_id": world.jia,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, conversation) == [
        _event(
            world, conversation, "round_ended", "agent",
            actor_account_id=world.jia, from_account_id=world.jia, reason="handback",
        )
    ]


def test_example_8_a_conversation_handed_back_lets_the_earliest_in_the_queue_go_to_jia(world, engine):
    _online(world, world.jia)
    mine = [_held(world, world.jia, since=MORNING + timedelta(minutes=minutes)) for minutes in range(LIMIT)]
    later = _queued(world, since=MORNING + timedelta(minutes=40))
    earliest = _queued(world, since=MORNING + timedelta(minutes=30))
    before_later = _conversation_of(world.url, later)

    result = _handback(engine, world, mine[2], world.jia)

    assert result.done
    assert result.openings == (assignment.Selection(earliest, assignment.ASSIGNED, world.jia, "round_robin"),)
    assert _conversation_of(world.url, earliest)["assignee_id"] == world.jia
    assert _conversation_of(world.url, later) == before_later


def test_a_failure_to_fill_the_queue_leaves_the_operation_done_and_logs_no_number(world, engine, monkeypatch, caplog):
    conversation = _held(world, world.jia)
    customer_ref = _conversation_of(world.url, conversation)["customer_ref"]

    def fill(engine, *, tenant_id, now):
        raise RuntimeError(f"cannot fill for {customer_ref}")

    monkeypatch.setattr(assignment, "fill_openings", fill)
    with caplog.at_level(logging.WARNING, logger=operations.logger.name):
        result = _handback(engine, world, conversation, world.jia)

    assert result.done and result.openings is None
    assert _conversation_of(world.url, conversation)["state"] == "ai"
    assert caplog.records and customer_ref not in caplog.text


# -- not the tenant's, not there, not usable -----------------------------------------------


def test_another_tenants_conversation_is_not_there(world, engine):
    theirs = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    before = _everything(world.url)
    for name, result in _all_five(engine, world, theirs).items():
        assert result.refused == "conversation_not_found", name
        assert result.before is None, name
    assert operations.claim(
        engine, tenant_id=world.tenant, conversation_id=999999, actor_id=world.jia, now=NOW
    ).refused == "conversation_not_found"
    assert _everything(world.url) == before


def test_another_tenants_operator_colleague_or_group_is_not_there(world, engine):
    conversation = _held(world, world.jia)
    queued = _queued(world)
    before = _everything(world.url)
    assert _claim(engine, world, queued, world.other_account).refused == "actor_not_found"
    assert _handback(engine, world, conversation, world.other_account).refused == "actor_not_found"
    assert _transfer(engine, world, conversation, world.jia, world.other_account).refused == "target_not_found"
    assert _assign(engine, world, conversation, world.ding, world.other_account).refused == "target_not_found"
    assert _transfer(engine, world, conversation, world.jia, 999999).refused == "target_not_found"
    assert _to_group(engine, world, conversation, world.jia, world.other_group).refused == "group_not_found"
    assert _to_group(engine, world, conversation, world.jia, 999999).refused == "group_not_found"
    assert _everything(world.url) == before


def test_a_deleted_group_is_not_there(world, engine):
    conversation = _held(world, world.jia)
    _execute(world.url, "UPDATE agent_group SET deleted_at = %s WHERE id = %s", (MORNING, world.after_sales))
    before = _everything(world.url)
    result = _to_group(engine, world, conversation, world.jia, world.after_sales)
    assert (result.refused, result.assignee_id) == ("group_not_found", world.jia)
    assert _everything(world.url) == before


def test_a_disabled_or_expired_operator_is_refused(world, engine):
    conversation = _held(world, world.jia)
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.jia))
    _execute(
        world.url,
        "UPDATE workbench_account SET platform_staff = 1, expires_at = %s WHERE id = %s",
        (NOW_MS, world.ding),
    )
    before = _everything(world.url)
    assert _handback(engine, world, conversation, world.jia).refused == "actor_disabled"
    for name, result in _all_five(engine, world, conversation, world.ding).items():
        assert result.refused == "actor_expired", name
    assert _everything(world.url) == before


def test_a_disabled_or_expired_colleague_is_not_given_it(world, engine):
    conversation = _held(world, world.jia)
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.yi))
    _execute(
        world.url,
        "UPDATE workbench_account SET platform_staff = 1, expires_at = %s WHERE id = %s",
        (NOW_MS, world.bing),
    )
    before = _everything(world.url)
    assert _transfer(engine, world, conversation, world.jia, world.yi).refused == "target_disabled"
    assert _assign(engine, world, conversation, world.ding, world.bing).refused == "target_expired"
    assert _everything(world.url) == before


# -- where it is not assigned: claiming and handing back as R-4.5 (section 8, D-23) ---------


def _switched_off(world: World) -> None:
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))


def _no_settings(world: World) -> None:
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))


def _still_assigning(world: World) -> None:
    pass


def _going_on(world: World, **overrides) -> int:
    """A round the customer asked for with no origin: before the channel assigned, or where it does not (D-23).

    丙 had the one before, as switching assignment off leaves it.
    """
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 1,
        "last_agent_id": world.bing,
        "updated_at": MORNING,
    }
    return _conversation(world, **{**row, **overrides})


def _the_other_three(engine, world, conversation):
    """Transferring, assigning and transferring to a group, as a supervisor would ask."""
    return {
        "transfer": _transfer(engine, world, conversation, world.ding, world.yi),
        "assign": _assign(engine, world, conversation, world.ding, world.yi),
        "transfer_to_group": _to_group(engine, world, conversation, world.ding, world.after_sales),
    }


def _top_cleared(row: dict, updated_at: datetime) -> dict:
    return {
        **row,
        "state": "ai",
        "via": None,
        "since": None,
        "last_human_at": None,
        "expires_at": None,
        "hold": 0,
        "updated_at": updated_at,
    }


@pytest.mark.parametrize("not_assigning", [_switched_off, _no_settings], ids=["switched off", "no settings"])
def test_where_it_does_not_assign_a_claim_begins_a_round_and_handing_it_back_ends_it(world, engine, not_assigning):
    not_assigning(world)
    # 丙 had it before assignment was switched off; any colleague claims it now.
    conversation = _with_ai(world, last_agent_id=world.bing, round_no=3, updated_at=MORNING)
    before = _conversation_of(world.url, conversation)
    others = _everything(world.url)

    claimed = _claim(engine, world, conversation, world.jia)

    assert claimed.done and claimed.tell == operations.TELL_NOTHING
    assert (claimed.assignee_id, claimed.queued_group_id, claimed.freed_account_id, claimed.openings) == (
        None, None, None, None,
    )
    after = _conversation_of(world.url, conversation)
    assert after == {
        **before,
        "state": "human",
        "via": "workbench",
        "since": NOW_MS,
        "last_human_at": NOW_MS,
        "expires_at": NOW_MS + _idle(),
        "round_no": 4,
        "updated_at": NOW_MS,
    }
    assert claimed.before == before and claimed.after == after

    later = NOW_MS + timedelta(minutes=5)
    handed = _handback(engine, world, conversation, world.yi, now=later)

    assert handed.done and handed.tell == operations.TELL_NOTHING and handed.freed_account_id is None
    assert _conversation_of(world.url, conversation) == _top_cleared(after, later)
    assert _events(world.url, conversation) == []
    everything = _everything(world.url)
    assert {k: v for k, v in everything.items() if k != "customer_conversation"} == {
        k: v for k, v in others.items() if k != "customer_conversation"
    }


@pytest.mark.parametrize(
    "not_assigning",
    [_switched_off, _no_settings, _still_assigning],
    ids=["switched off", "no settings", "a round from before it assigned"],
)
def test_where_it_is_not_assigned_a_claim_renews_the_round_going_on(world, engine, not_assigning):
    not_assigning(world)
    conversation = _going_on(world)
    before = _conversation_of(world.url, conversation)

    claimed = _claim(engine, world, conversation, world.ding)

    assert claimed.done and claimed.assignee_id is None
    after = _conversation_of(world.url, conversation)
    # The same round: its number, who began it and when, as they were.
    assert after == {
        **before,
        "state": "human",
        "last_human_at": NOW_MS,
        "expires_at": NOW_MS + _idle(),
        "updated_at": NOW_MS,
    }

    handed = _handback(engine, world, conversation, world.jia)

    assert handed.done
    assert _conversation_of(world.url, conversation) == _top_cleared(after, NOW_MS)
    assert _events(world.url, conversation) == []


def test_where_it_does_not_assign_a_claim_leaves_the_latest_messages_moment(world, engine):
    _switched_off(world)
    conversation = _going_on(world)
    later = NOW_MS + timedelta(minutes=1)
    _execute(
        world.url,
        "UPDATE customer_conversation SET last_message_at = %s, updated_at = %s WHERE id = %s",
        (later, later, conversation),
    )

    assert _claim(engine, world, conversation, world.jia).done

    after = _conversation_of(world.url, conversation)
    assert (after["state"], after["last_message_at"], after["updated_at"]) == ("human", later, later)


@pytest.mark.parametrize("not_assigning", [_switched_off, _no_settings], ids=["switched off", "no settings"])
def test_where_it_does_not_assign_handing_back_with_no_round_is_refused(world, engine, not_assigning):
    not_assigning(world)
    conversation = _with_ai(world)
    before = _everything(world.url)

    result = _handback(engine, world, conversation, world.jia)

    assert result.refused == "no_round" and result.before == result.after
    assert _everything(world.url) == before


def test_where_it_does_not_assign_a_held_round_is_handed_back(world, engine):
    _switched_off(world)
    # `#hold` from a management number: thirty days with the colleagues.
    conversation = _going_on(
        world, state="human", via="admin", last_human_at=MORNING, expires_at=MORNING + timedelta(days=30), hold=1
    )
    before = _conversation_of(world.url, conversation)

    result = _handback(engine, world, conversation, world.jia)

    assert result.done
    assert _conversation_of(world.url, conversation) == _top_cleared(before, NOW_MS)
    assert _events(world.url, conversation) == []


@pytest.mark.parametrize("not_assigning", [_switched_off, _no_settings], ids=["switched off", "no settings"])
def test_where_it_does_not_assign_an_operator_who_cannot_is_refused_with_nothing_changed(world, engine, not_assigning):
    not_assigning(world)
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.other_channel,))
    with_ai = _with_ai(world)
    going_on = _going_on(world)
    theirs = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.jia))
    _execute(
        world.url,
        "UPDATE workbench_account SET platform_staff = 1, expires_at = %s WHERE id = %s",
        (NOW_MS, world.ding),
    )
    before = _everything(world.url)

    for conversation, operate in ((with_ai, _claim), (going_on, _claim), (going_on, _handback)):
        assert operate(engine, world, conversation, world.jia).refused == "actor_disabled"
        assert operate(engine, world, conversation, world.ding).refused == "actor_expired"
        assert operate(engine, world, conversation, world.other_account).refused == "actor_not_found"
        assert operate(engine, world, conversation, 999999).refused == "actor_not_found"
    for operate in (_claim, _handback):
        result = operate(engine, world, theirs, world.yi)
        assert result.refused == "conversation_not_found" and result.before is None
        assert operate(engine, world, 999999, world.yi).refused == "conversation_not_found"
    assert _everything(world.url) == before


@pytest.mark.parametrize(
    "not_assigning",
    [_switched_off, _no_settings, _still_assigning],
    ids=["switched off", "no settings", "a round from before it assigned"],
)
def test_where_it_is_not_assigned_transferring_and_assigning_are_refused(world, engine, not_assigning):
    not_assigning(world)
    conversations = [_going_on(world)]
    if not_assigning is not _still_assigning:
        conversations.append(_with_ai(world))
    before = _everything(world.url)
    for conversation in conversations:
        for name, result in _the_other_three(engine, world, conversation).items():
            assert result.refused == operations.NOT_ASSIGNING, name
    assert _everything(world.url) == before
    if not_assigning is _no_settings:
        assert _rows(world.url, "SELECT * FROM assignment_settings WHERE tenant_id = %s", (world.tenant,)) == []


@pytest.mark.parametrize("last_agent", [None, "bing"])
def test_where_it_does_not_assign_a_row_with_an_origin_is_left_as_it_is(world, engine, last_agent):
    _switched_off(world)
    # A staff round, which may be no one's (a customer's round must have a place, 5.8's constraint 5).
    conversation = _going_on(
        world, round_origin="staff", last_agent_id=None if last_agent is None else getattr(world, last_agent)
    )
    before = _everything(world.url)
    for name, result in _all_five(engine, world, conversation).items():
        assert result.refused == operations.NOT_ASSIGNING, name
    assert _everything(world.url) == before


def test_on_a_channel_that_assigns_a_lapsed_round_from_before_is_claimed_by_the_assignment(world, engine):
    # Its expiry passed and the loop has not ended it yet: no round going on, so not D-23's.
    yesterday = MORNING - timedelta(days=2)
    conversation = _going_on(world, since=yesterday, expires_at=yesterday + timedelta(hours=24))

    result = _claim(engine, world, conversation, world.jia)

    assert result.done and result.assignee_id == world.jia
    after = _conversation_of(world.url, conversation)
    assert (after["round_no"], after["round_origin"]) == (2, "staff")
    assert [event["kind"] for event in _events(world.url, conversation)] == ["round_ended", "round_started", "assigned"]


# -- the latest committed, and operations at the same time ------------------------------------


def _change_jia_disabled(world, cursor, conversation):
    cursor.execute("UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.jia))


def _change_assigned_to_yi(world, cursor, conversation):
    cursor.execute(
        "UPDATE customer_conversation SET queued_at = NULL, assignee_id = %s, assigned_at = %s WHERE id = %s",
        (world.yi, MORNING, conversation),
    )


def _change_switched_off(world, cursor, conversation):
    # As CHAT-TASK-053 would: the switch off, the conversation's assignment cleared.
    cursor.execute("UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
    cursor.execute(
        "UPDATE customer_conversation SET round_origin = NULL, group_id = NULL, queued_at = NULL WHERE id = %s",
        (conversation,),
    )


@pytest.mark.parametrize(
    "change, refused, assignee",
    [
        (_change_jia_disabled, "actor_disabled", None),
        (_change_assigned_to_yi, "already_assigned", "yi"),
        # Claimed as where it does not assign (section 8): no one's, no record.
        (_change_switched_off, None, None),
    ],
)
def test_one_begun_first_and_locked_second_sees_what_was_just_committed(world, engine, change, refused, assignee):
    conversation = _queued(world)
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            change(world, cursor, conversation)
        # Its plain reads see nothing of the change yet; then it waits on the settings row.
        thread = threading.Thread(target=lambda: results.append(_claim(engine, world, conversation, world.jia)))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        holder.commit()
        thread.join(30)
    finally:
        holder.close()

    assert not thread.is_alive()
    [result] = results
    assert result.refused == refused
    assert result.assignee_id == (None if assignee is None else getattr(world, assignee))
    assert _events(world.url, conversation) == []


def _turned_off(world, cursor, conversation):
    """As switching off (CHAT-TASK-053) would: the settings row first, then the switch and the conversation."""
    cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
    cursor.execute("UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
    cursor.execute(
        "UPDATE customer_conversation SET round_origin = NULL, group_id = NULL, assignee_id = NULL,"
        " assigned_at = NULL, round_last_replier_id = NULL, last_agent_id = %s WHERE id = %s",
        (world.jia, conversation),
    )


def _turned_on(world, cursor, conversation):
    """As switching on would: the tenant's row exclusive, then the switch."""
    cursor.execute("SELECT id FROM tenant WHERE id = %s FOR UPDATE", (world.tenant,))
    cursor.execute("UPDATE channel SET assignment_enabled = 1 WHERE id = %s", (world.channel,))


@pytest.mark.parametrize("turned", [_turned_off, _turned_on], ids=["switched off", "switched on"])
def test_a_switch_turned_after_the_plain_read_starts_the_claim_again_as_it_is_under_the_lock(world, engine, turned):
    if turned is _turned_off:
        conversation = _held(world, world.jia)
    else:
        _switched_off(world)
        conversation = _with_ai(world)
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            turned(world, cursor, conversation)
        # Its plain read sees the switch as it was; then it waits on the lock the switch holds.
        thread = threading.Thread(target=lambda: results.append(_claim(engine, world, conversation, world.yi)))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        holder.commit()
        thread.join(30)
    finally:
        holder.close()

    assert not thread.is_alive()
    [result] = results
    after = _conversation_of(world.url, conversation)
    assert result.done and result.after == after
    if turned is _turned_off:
        # Not assigned: the round going on renewed for 乙, the top half alone, no record.
        assert (after["state"], after["round_origin"], after["assignee_id"], after["last_agent_id"]) == (
            "human", None, None, world.jia,
        )
        assert (after["last_human_at"], after["expires_at"]) == (NOW_MS, NOW_MS + _idle())
        assert _events(world.url, conversation) == []
    else:
        # Assigned: a staff round, 乙's.
        assert (after["state"], after["round_origin"], after["assignee_id"]) == ("human", "staff", world.yi)
        assert [event["kind"] for event in _events(world.url, conversation)] == ["round_started", "assigned"]


def test_operations_at_the_same_time_neither_deadlock_nor_leave_half(world, engine):
    conversations = [_queued(world, since=MORNING + timedelta(minutes=minutes)) for minutes in range(8)]
    errors = []
    results = {"claim": [], "assign": []}

    def claims():
        try:
            for conversation in conversations:
                results["claim"].append(_claim(engine, world, conversation, world.jia))
        except Exception as error:  # the test fails on it below
            errors.append(error)

    def assigns():
        try:
            for conversation in reversed(conversations):
                results["assign"].append(_assign(engine, world, conversation, world.ding, world.yi))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=claims), threading.Thread(target=assigns)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not errors and not any(thread.is_alive() for thread in threads)
    assert all(result.done for result in results["assign"])
    for conversation in conversations:
        row = _conversation_of(world.url, conversation)
        kinds = [event["kind"] for event in _events(world.url, conversation)]
        # Claimed first then assigned away, or assigned first and the claim refused: 乙 has it either way.
        assert row["assignee_id"] == world.yi
        assert kinds in (["assigned", "transferred"], ["assigned"])
        claimed = [result for result in results["claim"] if result.conversation_id == conversation]
        assert claimed[0].done == (kinds == ["assigned", "transferred"])


# -- the latest message's moment (CHAT-TASK-063) ----------------------------------------------


LATER_MS = NOW_MS + timedelta(minutes=1)


def _resolved(world: World) -> ResolvedChannel:
    """The tenant's channel as the store is given it: its effective handover the workbench."""
    return ResolvedChannel(
        id=world.channel,
        phone_number_id="111",
        status="active",
        tenant_id=world.tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
        handover="workbench",
        assignment_enabled=True,
    )


def _message_at(world: World, conversation: int, at: datetime) -> None:
    customer_ref = _conversation_of(world.url, conversation)["customer_ref"]
    with patch.object(settings, "mysql_url", world.url):
        store.message_at(_resolved(world), customer_ref, at)


def test_a_message_moves_only_its_two_columns_of_a_conversation_someone_has(world):
    conversation = _held(world, world.jia)
    before = _everything(world.url)
    row = _conversation_of(world.url, conversation)

    _message_at(world, conversation, NOW)

    after = _everything(world.url)
    moved = {**row, "last_message_at": NOW_MS, "updated_at": NOW_MS}
    assert after["customer_conversation"] == [moved if r["id"] == conversation else r for r in before["customer_conversation"]]
    assert {k: v for k, v in after.items() if k != "customer_conversation"} == {
        k: v for k, v in before.items() if k != "customer_conversation"
    }


@pytest.mark.parametrize(
    "make, operate",
    [
        (_with_ai, lambda engine, world, c: _claim(engine, world, c, world.jia)),
        (_queued, lambda engine, world, c: _claim(engine, world, c, world.yi)),
        (_grouping, lambda engine, world, c: _claim(engine, world, c, world.yi)),
        (lambda world: _held(world, world.jia), lambda engine, world, c: _transfer(engine, world, c, world.jia, world.yi)),
        (_queued, lambda engine, world, c: _assign(engine, world, c, world.ding, world.bing)),
        (
            lambda world: _held(world, world.jia),
            lambda engine, world, c: _to_group(engine, world, c, world.jia, world.after_sales),
        ),
        (lambda world: _held(world, world.jia), lambda engine, world, c: _handback(engine, world, c, world.jia)),
    ],
    ids=["take over", "claim from the queue", "claim while grouping", "transfer", "assign", "to a group", "hand back"],
)
def test_an_operation_at_an_earlier_moment_leaves_a_later_messages_updated_at(world, engine, make, operate):
    conversation = make(world)
    _message_at(world, conversation, LATER_MS)

    assert operate(engine, world, conversation).done

    after = _conversation_of(world.url, conversation)
    assert (after["last_message_at"], after["updated_at"]) == (LATER_MS, LATER_MS)


def test_a_group_chosen_for_at_an_earlier_moment_leaves_a_later_messages_updated_at(world, engine):
    _online(world, world.bing)
    conversation = _held(world, world.jia)
    _message_at(world, conversation, LATER_MS)

    result = _to_group(engine, world, conversation, world.jia, world.after_sales)

    assert result.selection.outcome == assignment.ASSIGNED
    after = _conversation_of(world.url, conversation)
    assert (after["assignee_id"], after["last_message_at"], after["updated_at"]) == (world.bing, LATER_MS, LATER_MS)
