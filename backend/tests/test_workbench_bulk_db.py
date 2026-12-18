"""A channel switched off and a group deleted, against a database (CHAT-TASK-053).

DESIGN_WORKBENCH.md 0.4 sections 5.8, 5.9 and 6.3's 「渠道关掉分配」 and
「删除组」, R-9.7 and R-9.32. Every test here is marked `integration` and starts
from an empty database migrated to head, with test_workbench_operations_db.py's
tenant written straight in: a WhatsApp channel that assigns and a second one
that does too, the sales group (the default) of 甲 (`jia`) and 乙 (`yi`), the
after-sales group of 丙 (`bing`), and 丁 (`ding`), a supervisor in no group.
Everyone starts away. A second tenant stands for everything of another
tenant. Both functions run in a transaction of the test's, as the operator
command and the settings API will call them. Every row written passes the
database's own checks (5.8), or the write would fail. Numbers are plainly
examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.conversations import rules, store
from app.tenancy import db as tenancy_db
from app.tenancy.resolve import ResolvedChannel
from app.workbench import assignment, bulk, inbound, operations
from tests.test_migrations import (
    account_row,
    category_row,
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
DAY = timedelta(hours=24)
REPLY_TIMEOUT = timedelta(seconds=300)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
NUMBER_ID = "111"


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the bulk operations tests")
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
            ("agent_group", "id"),
            ("agent_group_member", "group_id, account_id"),
            ("conversation_category", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    second: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    other_tenant: int
    other_channel: int
    other_group: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, NUMBER_ID, assignment_enabled=1))
    second = _insert(url, "channel", channel_row(tenant, app, "112", assignment_enabled=1))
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
    return World(
        url, tenant, channel, second, sales, after_sales, jia, yi, bing, ding, other_tenant, other_channel, other_group
    )


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


_refs = iter(range(60300000001, 60399999999))


def _conversation(world: World, *, tenant=None, channel=None, **values) -> int:
    tenant = world.tenant if tenant is None else tenant
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(tenant, channel, str(next(_refs)), **values))


def _customer_round(since=MORNING, **overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + DAY,
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": since,
    }
    return {**row, **overrides}


def _grouping(world: World, **overrides) -> int:
    """The customer asked for a person; the menu is out, no group yet."""
    return _conversation(
        world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1, 2]", **overrides)
    )


def _queued(world: World, group=None, since=MORNING, **overrides) -> int:
    group = world.sales if group is None else group
    return _conversation(world, **_customer_round(since, group_id=group, queued_at=since, **overrides))


def _held(world: World, account: int, *, group=None, since=MORNING, **overrides) -> int:
    """`account` has it and has replied in it."""
    group = world.sales if group is None else group
    row = _customer_round(
        since,
        state="human",
        last_human_at=since,
        group_id=group,
        assignee_id=account,
        assigned_at=since,
        round_last_replier_id=account,
    )
    return _conversation(world, **{**row, **overrides})


def _phone(world: World, group=None, **overrides) -> int:
    """A phone replied in the customer's round; no one has it: left as it is (R-9.29)."""
    group = world.sales if group is None else group
    return _conversation(
        world, **_customer_round(state="human", last_human_at=MORNING, phone_touched=1, group_id=group, **overrides)
    )


def _from_before(world: World, **overrides) -> int:
    """A round that began before the channel assigned (D-23): no origin."""
    row = {
        "state": "human",
        "via": "workbench",
        "since": MORNING,
        "last_human_at": MORNING,
        "expires_at": NOW_MS + timedelta(hours=1),
        "round_no": 1,
        "updated_at": MORNING,
    }
    return _conversation(world, **{**row, **overrides})


def _lapsed(world: World, account: int, group=None) -> int:
    """`account`'s round from two days ago, long past its expiry and not yet ended by the loop."""
    since = MORNING - timedelta(days=2)
    return _held(world, account, group=group, since=since, expires_at=since + DAY)


def _a_day_queued(world: World, group=None) -> int:
    """In the queue a day and an hour, and not yet ended by the loop."""
    return _queued(world, group, since=NOW_MS - DAY - timedelta(hours=1))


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


_BOTTOM = {
    "round_origin": None,
    "group_id": None,
    "grouping_due_at": None,
    "menu_options": None,
    "queued_at": None,
    "assignee_id": None,
    "assigned_at": None,
    "reply_due_at": None,
    "phone_touched": 0,
    "round_last_replier_id": None,
}


def _left(before: dict, last_agent, *, expires_at=NOW_MS + DAY) -> dict:
    """The row as a channel switched off leaves it: the bottom half but the colleague before cleared."""
    return {**before, **_BOTTOM, "last_agent_id": last_agent, "expires_at": expires_at, "updated_at": NOW_MS}


def _ended(before: dict, last_agent) -> dict:
    """The row with its round ended."""
    top = {"state": "ai", "via": None, "since": None, "last_human_at": None, "expires_at": None, "hold": 0}
    return {**before, **top, **_BOTTOM, "last_agent_id": last_agent, "updated_at": NOW_MS}


def _switch_off(engine, world, channel=None, now=NOW):
    channel = world.channel if channel is None else channel
    return operations.transaction(
        engine, lambda connection: bulk.switch_off(connection, tenant_id=world.tenant, channel_id=channel, now=now)
    )


def _delete(engine, world, group, actor=None, now=NOW, tenant=None):
    actor = world.ding if actor is None else actor
    tenant = world.tenant if tenant is None else tenant
    return operations.transaction(
        engine,
        lambda connection: bulk.delete_group(connection, tenant_id=tenant, group_id=group, actor_id=actor, now=now),
    )


def _channel_enabled(world: World, channel: int) -> int:
    [row] = _rows(world.url, "SELECT assignment_enabled FROM channel WHERE id = %s", (channel,))
    return row["assignment_enabled"]


# -- a channel switched off ------------------------------------------------------------------


def test_every_kind_of_round_going_on_is_left_with_the_colleagues(world, engine):
    grouping = _grouping(world)
    queued = _queued(world)
    replied = _held(world, world.jia, reply_due_at=NOW_MS + REPLY_TIMEOUT)
    # 乙 has it and has not replied this round; 甲 is the colleague before.
    waiting = _held(world, world.yi, round_last_replier_id=None, last_agent_id=world.jia, reply_due_at=NOW_MS)
    phone = _phone(world, round_last_replier_id=world.bing)
    before_origin = _from_before(world, last_agent_id=world.yi)
    conversations = (grouping, queued, replied, waiting, phone, before_origin)
    before = {conversation: _conversation_of(world.url, conversation) for conversation in conversations}

    result = _switch_off(engine, world)

    assert result.done and result.changed
    assert result.unassigned == conversations and result.ended == ()
    assert result.freed_account_ids == (world.jia, world.yi)
    assert _channel_enabled(world, world.channel) == 0
    expected = {
        grouping: (None, None, None),
        queued: (None, None, world.sales),
        replied: (world.jia, world.jia, world.sales),
        waiting: (world.jia, world.yi, world.sales),
        phone: (world.bing, None, world.sales),
        before_origin: (world.yi, None, None),
    }
    for conversation, (last_agent, holder, group) in expected.items():
        assert _conversation_of(world.url, conversation) == _left(before[conversation], last_agent), conversation
        assert _events(world.url, conversation) == [
            _event(
                world, conversation, "unassigned", "system",
                from_account_id=holder, from_group_id=group, reason="switch_off",
            )
        ], conversation
    [channel] = _rows(world.url, "SELECT updated_at FROM channel WHERE id = %s", (world.channel,))
    assert channel["updated_at"] == NOW_MS


def test_a_held_round_keeps_its_expiry(world, engine):
    held = _conversation(
        world,
        **_customer_round(
            state="human", via="admin", last_human_at=MORNING, hold=1, expires_at=NOW_MS + timedelta(days=30),
            round_origin="staff", phone_touched=1,
        ),
    )
    before = _conversation_of(world.url, held)

    result = _switch_off(engine, world)

    assert result.unassigned == (held,)
    after = _conversation_of(world.url, held)
    assert after == _left(before, None, expires_at=NOW_MS + timedelta(days=30))
    assert after["hold"] == 1


def test_a_round_over_or_a_day_in_the_queue_is_ended_not_given_more_time(world, engine):
    lapsed = _lapsed(world, world.jia)
    old = _a_day_queued(world)
    before = {conversation: _conversation_of(world.url, conversation) for conversation in (lapsed, old)}

    result = _switch_off(engine, world)

    assert result.ended == (lapsed, old) and result.unassigned == ()
    assert result.freed_account_ids == (world.jia,)
    assert _conversation_of(world.url, lapsed) == _ended(before[lapsed], world.jia)
    assert _conversation_of(world.url, old) == _ended(before[old], None)
    assert _events(world.url, lapsed) == [
        _event(world, lapsed, "round_ended", "system", from_account_id=world.jia, reason="idle_expired")
    ]
    assert _events(world.url, old) == [_event(world, old, "round_ended", "system", reason="queue_expired")]


def test_conversations_with_no_round_and_on_other_channels_are_left_alone(world, engine):
    with_ai = _conversation(world, last_agent_id=world.jia)
    elsewhere = _queued(world, channel=world.second)
    theirs = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    before = {conversation: _conversation_of(world.url, conversation) for conversation in (with_ai, elsewhere, theirs)}

    result = _switch_off(engine, world)

    assert result.changed and result.unassigned == () and result.ended == ()
    for conversation, row in before.items():
        assert _conversation_of(world.url, conversation) == row
        assert _events(world.url, conversation) == []
    assert _channel_enabled(world, world.second) == 1
    assert _channel_enabled(world, world.other_channel) == 1


def test_a_channel_off_already_is_not_changed(world, engine):
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
    _from_before(world)
    before = _everything(world.url)

    result = _switch_off(engine, world)

    assert result.done and not result.changed and result.unassigned == ()
    assert _everything(world.url) == before


def test_another_tenants_channel_is_not_found(world, engine):
    _conversation(world, tenant=world.other_tenant, channel=world.other_channel, **_customer_round(
        group_id=world.other_group, queued_at=MORNING
    ))
    before = _everything(world.url)
    assert _switch_off(engine, world, world.other_channel).refused == bulk.CHANNEL_NOT_FOUND
    assert _switch_off(engine, world, 999999).refused == bulk.CHANNEL_NOT_FOUND
    assert _everything(world.url) == before


def test_rolled_back_by_the_caller_nothing_is_left(world, engine):
    _queued(world)
    _held(world, world.jia)
    _lapsed(world, world.yi)
    before = _everything(world.url)

    with engine.connect() as connection:
        transaction = connection.begin()
        result = bulk.switch_off(connection, tenant_id=world.tenant, channel_id=world.channel, now=NOW)
        assert result.changed and len(result.unassigned) == 2 and len(result.ended) == 1
        transaction.rollback()

    assert _everything(world.url) == before


def test_operations_begun_first_and_locked_second_see_the_channel_off(world, engine):
    queued = _queued(world)
    held = _held(world, world.jia)
    with_ai = _conversation(world)
    customer_ref = _conversation_of(world.url, with_ai)["customer_ref"]
    results = {}
    work = {
        "claim": lambda: operations.claim(
            engine, tenant_id=world.tenant, conversation_id=queued, actor_id=world.yi, now=NOW
        ),
        "transfer": lambda: operations.transfer(
            engine, tenant_id=world.tenant, conversation_id=held, actor_id=world.jia, target_id=world.yi, now=NOW
        ),
        "request": lambda: inbound.request(
            engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=customer_ref, now=NOW
        ),
    }

    with engine.connect() as connection:
        transaction = connection.begin()
        switched = bulk.switch_off(connection, tenant_id=world.tenant, channel_id=world.channel, now=NOW)
        threads = [
            threading.Thread(target=lambda name=name, call=call: results.__setitem__(name, call()))
            for name, call in work.items()
        ]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert all(thread.is_alive() for thread in threads) and not results
        transaction.commit()
        for thread in threads:
            thread.join(30)

    assert not any(thread.is_alive() for thread in threads)
    assert switched.unassigned == (queued, held)
    # Claimed as on a channel that does not assign (section 8): the top half alone, no record.
    assert results["claim"].done and results["claim"].after["state"] == "human"
    assert results["transfer"].refused == operations.NOT_ASSIGNING
    assert results["request"].outcome == inbound.NOT_ASSIGNING
    assert [event["kind"] for event in _events(world.url, queued)] == ["unassigned"]
    assert [event["kind"] for event in _events(world.url, held)] == ["unassigned"]
    assert _events(world.url, with_ai) == []
    assert _conversation_of(world.url, with_ai)["state"] == "ai"
    assert _conversation_of(world.url, held)["assignee_id"] is None


def _resolved(world: World) -> ResolvedChannel:
    return ResolvedChannel(
        id=world.channel,
        phone_number_id=NUMBER_ID,
        status="active",
        tenant_id=world.tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
    )


def test_switching_off_while_others_work_on_the_channel_neither_deadlocks_nor_leaves_half(world, engine):
    conversations = [_queued(world, since=MORNING + timedelta(minutes=minutes)) for minutes in range(8)]
    refs = [_conversation_of(world.url, conversation)["customer_ref"] for conversation in conversations]
    channel = _resolved(world)
    act = partial(rules.act, via="crm", idle_seconds=DAY.total_seconds())
    errors = []
    switched = []

    def run(name, steps):
        def target():
            try:
                for step in steps:
                    step()
            except Exception as error:  # the test fails on it below
                errors.append((name, error))
        return threading.Thread(target=target)

    threads = [
        run("claims", [
            partial(operations.claim, engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia,
                    now=NOW)
            for conversation in conversations
        ]),
        run("assigns", [
            partial(operations.assign, engine, tenant_id=world.tenant, conversation_id=conversation,
                    actor_id=world.ding, target_id=world.yi, now=NOW)
            for conversation in reversed(conversations)
        ]),
        # The existing handover service's writes: one row each, by channel and customer, no settings row.
        run("store", [partial(store.change, channel, ref, act, NOW) for ref in refs]),
        run("switch_off", [lambda: switched.append(_switch_off(engine, world))]),
    ]
    with patch.object(settings, "mysql_url", world.url):
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)

    assert not errors and not any(thread.is_alive() for thread in threads)
    [result] = switched
    assert result.changed and result.unassigned == tuple(conversations)
    assert _channel_enabled(world, world.channel) == 0
    for conversation in conversations:
        row = _conversation_of(world.url, conversation)
        assert (row["round_origin"], row["group_id"], row["assignee_id"], row["queued_at"]) == (None, None, None, None)
        assert row["state"] in ("requested", "human")
        # Whatever came before, the switch was the last word, once.
        kinds = [event["kind"] for event in _events(world.url, conversation)]
        assert kinds[-1] == "unassigned" and kinds.count("unassigned") == 1


# -- a group deleted ---------------------------------------------------------------------------


def test_its_conversations_go_to_the_default_group_as_they_were(world, engine):
    already = _queued(world, world.sales, since=MORNING - timedelta(minutes=5))
    queued = _queued(world, world.after_sales)
    held = _held(world, world.bing, group=world.after_sales, reply_due_at=NOW_MS + REPLY_TIMEOUT)
    phone = _phone(world, world.after_sales)
    moved = (queued, held, phone)
    before = {conversation: _conversation_of(world.url, conversation) for conversation in moved + (already,)}
    members = _rows(world.url, "SELECT * FROM agent_group_member WHERE group_id = %s", (world.after_sales,))

    result = _delete(engine, world, world.after_sales)

    assert result.done and result.default_group_id == world.sales
    assert result.moved == moved and result.ended == () and result.freed_account_ids == ()
    assert result.queued_moved == 1 and not result.default_queue_was_empty
    for conversation in moved:
        assert _conversation_of(world.url, conversation) == {
            **before[conversation], "group_id": world.sales, "updated_at": NOW_MS
        }, conversation
        assert _events(world.url, conversation) == [
            _event(
                world, conversation, "group_set", "supervisor", actor_account_id=world.ding,
                from_group_id=world.after_sales, to_group_id=world.sales, reason="group_deleted",
            )
        ], conversation
    assert _conversation_of(world.url, already) == before[already]
    [group] = _rows(world.url, "SELECT deleted_at FROM agent_group WHERE id = %s", (world.after_sales,))
    assert group["deleted_at"] == NOW_MS
    assert _rows(world.url, "SELECT * FROM agent_group_member WHERE group_id = %s", (world.after_sales,)) == members


def test_after_it_the_queue_is_chosen_for_in_the_default_group(world, engine):
    queued = _queued(world, world.after_sales)
    _online(world, world.jia, world.bing)

    result = _delete(engine, world, world.after_sales)
    assert result.queued_moved == 1 and result.default_queue_was_empty
    # Nothing is chosen by the deletion itself.
    assert _conversation_of(world.url, queued)["assignee_id"] is None

    later = NOW + timedelta(minutes=1)
    openings = assignment.fill_openings(engine, tenant_id=world.tenant, now=later)

    # 丙 is online with room, but no longer in the conversation's group.
    assert openings == [assignment.Selection(queued, assignment.ASSIGNED, world.jia, "round_robin")]
    row = _conversation_of(world.url, queued)
    assert (row["group_id"], row["assignee_id"]) == (world.sales, world.jia)


def test_a_round_over_or_a_day_in_the_queue_is_ended_not_moved(world, engine):
    lapsed = _lapsed(world, world.bing, world.after_sales)
    old = _a_day_queued(world, world.after_sales)
    before = {conversation: _conversation_of(world.url, conversation) for conversation in (lapsed, old)}

    result = _delete(engine, world, world.after_sales)

    assert result.done and result.moved == () and result.ended == (lapsed, old)
    assert result.queued_moved == 0 and result.freed_account_ids == (world.bing,)
    assert _conversation_of(world.url, lapsed) == _ended(before[lapsed], world.bing)
    assert _conversation_of(world.url, old) == _ended(before[old], None)
    assert [(event["kind"], event["reason"]) for event in _events(world.url, lapsed)] == [
        ("round_ended", "idle_expired")
    ]
    assert [(event["kind"], event["reason"]) for event in _events(world.url, old)] == [("round_ended", "queue_expired")]
    [group] = _rows(world.url, "SELECT deleted_at FROM agent_group WHERE id = %s", (world.after_sales,))
    assert group["deleted_at"] == NOW_MS


def test_a_deleted_category_does_not_hold_it(world, engine):
    _insert(world.url, "conversation_category", category_row(world.tenant, world.after_sales, deleted_at=MORNING))
    assert _delete(engine, world, world.after_sales).done


def test_a_group_not_there_another_tenants_or_deleted_already_is_not_found(world, engine):
    _execute(world.url, "UPDATE agent_group SET deleted_at = %s WHERE id = %s", (MORNING, world.after_sales))
    _queued(world, world.sales)
    before = _everything(world.url)
    for group in (999999, world.other_group, world.after_sales):
        assert _delete(engine, world, group).refused == bulk.GROUP_NOT_FOUND, group
    assert _everything(world.url) == before


def test_the_default_group_is_refused(world, engine):
    _queued(world, world.sales)
    before = _everything(world.url)
    assert _delete(engine, world, world.sales).refused == bulk.DEFAULT_GROUP
    assert _everything(world.url) == before


def test_a_group_a_category_points_to_is_refused(world, engine):
    _insert(world.url, "conversation_category", category_row(world.tenant, world.after_sales))
    _queued(world, world.after_sales)
    before = _everything(world.url)
    assert _delete(engine, world, world.after_sales).refused == bulk.GROUP_HAS_CATEGORIES
    assert _everything(world.url) == before


def test_a_group_with_conversations_and_no_default_group_is_refused(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))
    _held(world, world.bing, group=world.after_sales)
    before = _everything(world.url)
    assert _delete(engine, world, world.after_sales).refused == bulk.NO_DEFAULT_GROUP
    assert _everything(world.url) == before


def test_a_group_rolled_back_by_the_caller_leaves_nothing(world, engine):
    _queued(world, world.after_sales)
    _lapsed(world, world.bing, world.after_sales)
    before = _everything(world.url)

    with engine.connect() as connection:
        transaction = connection.begin()
        result = bulk.delete_group(
            connection, tenant_id=world.tenant, group_id=world.after_sales, actor_id=world.ding, now=NOW
        )
        assert result.done and len(result.moved) == 1 and len(result.ended) == 1
        transaction.rollback()

    assert _everything(world.url) == before


def test_a_transfer_to_the_group_begun_first_and_locked_second_finds_it_deleted(world, engine):
    held = _held(world, world.jia)
    results = []

    with engine.connect() as connection:
        transaction = connection.begin()
        assert bulk.delete_group(
            connection, tenant_id=world.tenant, group_id=world.after_sales, actor_id=world.ding, now=NOW
        ).done
        thread = threading.Thread(
            target=lambda: results.append(
                operations.transfer_to_group(
                    engine, tenant_id=world.tenant, conversation_id=held, actor_id=world.jia,
                    group_id=world.after_sales, now=NOW,
                )
            )
        )
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive()
    [result] = results
    assert (result.refused, result.assignee_id) == (operations.GROUP_NOT_FOUND, world.jia)
    assert _events(world.url, held) == []
