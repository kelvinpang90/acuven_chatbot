"""The operations an inbound message brings about, against a database (CHAT-TASK-051).

DESIGN_WORKBENCH.md sections 5.8, 5.9, 6.3, 7.1's first step and 7.4. Every
test here is marked `integration` and starts from an empty database migrated
to head, with a tenant written straight in: a WhatsApp channel that assigns,
the sales group of 甲 (`jia`) and 乙 (`yi`) -- the default group -- the
after-sales group of 丙 (`bing`), and 丁 (`ding`), a supervisor in no group.
Everyone starts away, and the tenant has no category until a test gives it
one. A second tenant, with a channel and a group of its own, stands for
everything of another tenant. Every row an operation writes is checked against
5.8's five constraints as well as the database's own checks. Numbers are
plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import assignment, inbound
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

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 16, 10, 0, 0, 123000)
LATER = NOW_MS + timedelta(minutes=10)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
REPLY_TIMEOUT = timedelta(seconds=300)
HOLD = timedelta(days=30)
LIMIT = 5
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0

# The bottom half but `last_agent_id` (5.8, constraint 3).
_BOTTOM = (
    "group_id", "grouping_due_at", "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at",
    "phone_touched", "round_last_replier_id",
)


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
    engine = tenancy_db.engine_from_url(database, feature="the inbound operations tests")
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


def _by_ref(world, ref) -> list[dict]:
    return _rows(
        world.url, "SELECT * FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s", (world.channel, ref)
    )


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
    return World(url, tenant, channel, sales, after_sales, jia, yi, bing, ding, other_tenant, other_channel)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


def _category(world: World, group=None, **values) -> int:
    group = world.sales if group is None else group
    return _insert(world.url, "conversation_category", category_row(world.tenant, group, **values))


_refs = iter(range(60300000001, 60399999999))


def _ref() -> str:
    return str(next(_refs))


def _new(world: World, **values) -> int:
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.channel, _ref(), **values))


def _ref_of(world: World, conversation: int) -> str:
    return _conversation_of(world.url, conversation)["customer_ref"]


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


def _grouping(world: World, **overrides) -> int:
    """The customer asked for a person; the menu is out, no group yet."""
    return _new(world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1, 2]", **overrides))


def _queued(world: World, group=None, since=MORNING, **overrides) -> int:
    group = world.sales if group is None else group
    return _new(world, **_customer_round(since, group_id=group, queued_at=since, **overrides))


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
    return _new(world, **{**row, **overrides})


def _phoned(world: World) -> int:
    """A phone replied in a round a colleague started, and no one has it: held."""
    return _new(
        world, state="human", via="phone_app", since=MORNING, last_human_at=MORNING,
        expires_at=NOW_MS + timedelta(hours=1), round_no=1, round_origin="staff", phone_touched=1,
    )


def _unassigned_round(world: World) -> int:
    """A round going on that began before the channel assigned (D-23): no origin."""
    return _new(
        world, state="human", via="workbench", since=MORNING, last_human_at=MORNING,
        expires_at=NOW_MS + timedelta(hours=1), round_no=1,
    )


def _lapsed(world: World, account: int, group=None) -> int:
    """`account`'s round from two days ago, long past its expiry and not yet ended by the loop."""
    since = MORNING - timedelta(days=2)
    return _held(world, account, group=group, since=since, expires_at=since + timedelta(hours=24))


def _event(world: World, conversation: int, kind: str, actor_kind: str, round_no: int = 1, **columns) -> dict:
    event = {
        "tenant_id": world.tenant,
        "customer_conversation_id": conversation,
        "round_no": round_no,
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


def _meets_5_8(row: dict) -> None:
    """5.8's five constraints, and its top half: with the AI nothing of a round, else `since` and `expires_at`."""
    waiting = [row["grouping_due_at"], row["queued_at"], row["assignee_id"]]
    assert sum(value is not None for value in waiting) <= 1
    assert row["menu_options"] is None or row["grouping_due_at"] is not None
    assert (row["assigned_at"] is None) == (row["assignee_id"] is None)
    assert row["reply_due_at"] is None or row["assignee_id"] is not None
    if row["round_origin"] is None:
        assert not any(row[column] for column in _BOTTOM)
    if row["phone_touched"]:
        assert (row["queued_at"], row["grouping_due_at"], row["reply_due_at"]) == (None, None, None)
    if row["round_origin"] == "customer" and not row["phone_touched"]:
        assert sum(value is not None for value in waiting) == 1
    if row["state"] == "ai":
        assert row["round_origin"] is None
        assert (row["via"], row["since"], row["last_human_at"], row["expires_at"], row["hold"]) == (
            None, None, None, None, 0,
        )
    else:
        assert row["since"] is not None and row["expires_at"] is not None


def _check(world: World, result: inbound.Result) -> dict:
    """The row as committed, as the result has it, meeting 5.8."""
    after = _conversation_of(world.url, result.conversation_id)
    assert result.after == after
    assert result.round_no == after["round_no"]
    _meets_5_8(after)
    return after


def _request(engine, world, ref, now=NOW, via="customer", channel=None):
    channel = world.channel if channel is None else channel
    return inbound.request(engine, tenant_id=world.tenant, channel_id=channel, customer_ref=ref, now=now, via=via)


def _asks(engine, world, ref, now=NOW):
    return inbound.customer_asks(engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, now=now)


def _phone(engine, world, ref, now=NOW, hold=False):
    return inbound.from_phone(
        engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, now=now, hold=hold
    )


def _end(engine, world, ref, now=NOW, actor_kind="admin_number", reason="bot_command"):
    return inbound.end_round(
        engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, now=now,
        actor_kind=actor_kind, reason=reason,
    )


def _all_four(engine, world, ref):
    return {
        "request": _request(engine, world, ref),
        "customer_asks": _asks(engine, world, ref),
        "from_phone": _phone(engine, world, ref),
        "hold": _phone(engine, world, ref, hold=True),
        "end_round": _end(engine, world, ref),
    }


# -- the customer asks for a person ----------------------------------------------------------


def test_a_first_time_customer_with_no_category_goes_to_the_default_group_and_a_colleague(world, engine):
    _online(world, world.jia)
    ref = _ref()

    result = _request(engine, world, ref)

    assert result.outcome == inbound.ASSIGNED and result.changed and result.refused is None
    conversation = result.conversation_id
    assert result.selection == assignment.Selection(conversation, assignment.ASSIGNED, world.jia, "round_robin")
    assert (result.assignee_id, result.queued_group_id, result.freed_account_id) == (world.jia, None, None)
    after = _check(world, result)
    assert (after["tenant_id"], after["channel_id"], after["customer_ref"]) == (world.tenant, world.channel, ref)
    assert (result.before["id"], result.before["state"], result.before["round_no"]) == (conversation, "ai", 0)
    assert after == {
        **after,
        "state": "requested",
        "via": "customer",
        "since": NOW_MS,
        "last_human_at": None,
        "expires_at": NOW_MS + _idle(),
        "hold": 0,
        "round_no": 1,
        "round_origin": "customer",
        "group_id": world.sales,
        "grouping_due_at": None,
        "menu_options": None,
        "queued_at": None,
        "assignee_id": world.jia,
        "assigned_at": NOW_MS,
        "reply_due_at": NOW_MS + REPLY_TIMEOUT,
        "phone_touched": 0,
        "round_last_replier_id": None,
        "last_agent_id": None,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "system"),
        _event(world, conversation, "group_set", "auto", to_group_id=world.sales, reason="default_group"),
        _event(world, conversation, "assigned", "auto", to_account_id=world.jia, reason="round_robin"),
    ]


def test_with_no_one_to_take_it_the_round_waits_in_the_default_groups_queue(world, engine):
    ref = _ref()

    result = _request(engine, world, ref, via="tool")

    assert result.outcome == inbound.QUEUED
    assert result.selection == assignment.Selection(result.conversation_id, assignment.QUEUED)
    assert (result.assignee_id, result.queued_group_id) == (None, world.sales)
    after = _check(world, result)
    assert (after["via"], after["state"], after["group_id"], after["queued_at"], after["grouping_due_at"]) == (
        "tool", "requested", world.sales, NOW_MS, None,
    )
    conversation = result.conversation_id
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "system"),
        _event(world, conversation, "group_set", "auto", to_group_id=world.sales, reason="default_group"),
        _event(world, conversation, "queued", "auto", to_group_id=world.sales),
    ]


def test_with_categories_the_round_waits_for_its_group_by_the_menu_wait_set_then(world, engine):
    _online(world, world.jia)
    _category(world)
    _execute(world.url, "UPDATE assignment_settings SET menu_wait_seconds = 90 WHERE tenant_id = %s", (world.tenant,))
    ref = _ref()

    result = _request(engine, world, ref)

    assert result.outcome == inbound.GROUPING and result.round_no == 1
    assert (result.selection, result.assignee_id, result.queued_group_id) == (None, None, None)
    after = _check(world, result)
    assert after == {
        **after,
        "state": "requested",
        "via": "customer",
        "since": NOW_MS,
        "expires_at": NOW_MS + _idle(),
        "round_no": 1,
        "round_origin": "customer",
        "group_id": None,
        "grouping_due_at": NOW_MS + timedelta(seconds=90),
        "menu_options": None,
        "queued_at": None,
        "assignee_id": None,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, result.conversation_id) == [_event(world, result.conversation_id, "round_started", "system")]


def test_only_a_deleted_category_is_no_category(world, engine):
    _category(world, deleted_at=MORNING)
    result = _request(engine, world, _ref())
    assert result.outcome == inbound.QUEUED and result.queued_group_id == world.sales


def test_a_conversation_with_the_ai_starts_its_next_round_with_the_colleague_before(world, engine):
    _online(world, world.jia, world.yi)
    conversation = _new(world, round_no=3, last_agent_id=world.yi)

    result = _request(engine, world, _ref_of(world, conversation))

    assert result.outcome == inbound.ASSIGNED and result.conversation_id == conversation
    assert result.selection == assignment.Selection(conversation, assignment.ASSIGNED, world.yi, "last_agent")
    after = _check(world, result)
    assert (after["round_no"], after["assignee_id"], after["last_agent_id"]) == (4, world.yi, world.yi)
    assert [event["round_no"] for event in _events(world.url, conversation)] == [4, 4, 4]


def _in_progress_queued_past_expiry(world):
    return _queued(world, since=MORNING - timedelta(days=2))


def _in_progress_assigned(world):
    return _held(world, world.jia)


def _in_progress_grouping(world):
    return _grouping(world)


def _in_progress_held(world):
    return _phoned(world)


def _in_progress_unassigned(world):
    return _unassigned_round(world)


@pytest.mark.parametrize(
    "start",
    [
        _in_progress_queued_past_expiry,
        _in_progress_assigned,
        _in_progress_grouping,
        _in_progress_held,
        _in_progress_unassigned,
    ],
)
def test_with_a_round_going_on_nothing_changes(world, engine, start):
    _online(world, world.jia, world.yi)
    conversation = start(world)
    row = _conversation_of(world.url, conversation)
    before = _everything(world.url)

    result = _request(engine, world, row["customer_ref"])

    assert result.outcome == inbound.ROUND_IN_PROGRESS and not result.changed
    assert result.refused == "round_in_progress"
    assert result.before == result.after == row
    assert (result.conversation_id, result.round_no, result.assignee_id) == (conversation, 1, row["assignee_id"])
    assert (result.selection, result.freed_account_id, result.openings) == (None, None, None)
    assert _everything(world.url) == before


def test_a_lapsed_round_is_ended_first_and_the_room_it_frees_is_filled(world, engine):
    _online(world, world.bing)
    waiting = _queued(world, world.after_sales, since=MORNING + timedelta(minutes=5))
    lapsed = _lapsed(world, world.bing, group=world.after_sales)

    result = _request(engine, world, _ref_of(world, lapsed))

    assert result.outcome == inbound.QUEUED and result.freed_account_id == world.bing
    after = _check(world, result)
    assert (after["round_no"], after["group_id"], after["queued_at"], after["last_agent_id"]) == (
        2, world.sales, NOW_MS, world.bing,
    )
    assert _events(world.url, lapsed) == [
        _event(world, lapsed, "round_ended", "system", from_account_id=world.bing, reason="idle_expired"),
        _event(world, lapsed, "round_started", "system", round_no=2),
        _event(world, lapsed, "group_set", "auto", round_no=2, to_group_id=world.sales, reason="default_group"),
        _event(world, lapsed, "queued", "auto", round_no=2, to_group_id=world.sales),
    ]
    assert result.openings[0] == assignment.Selection(waiting, assignment.ASSIGNED, world.bing, "round_robin")
    assert _conversation_of(world.url, waiting)["assignee_id"] == world.bing


@pytest.mark.parametrize("existing", [False, True])
def test_two_messages_asking_at_once_start_one_round(world, engine, existing):
    ref = _ref()
    if existing:
        _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.channel, ref))
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        threads = [threading.Thread(target=lambda: results.append(_request(engine, world, ref))) for _ in range(2)]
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
    assert sorted(result.outcome for result in results) == sorted([inbound.QUEUED, inbound.ROUND_IN_PROGRESS])
    [row] = _by_ref(world, ref)
    assert row["round_no"] == 1
    assert [event["kind"] for event in _events(world.url, row["id"])] == ["round_started", "group_set", "queued"]


# -- the default group missing, and a channel that does not assign -----------------------------


def test_no_category_and_no_default_group_is_refused_with_nothing_written(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))
    fresh = _ref()
    with_ai = _new(world, round_no=2)
    lapsed = _lapsed(world, world.jia)
    before = _everything(world.url)

    for ref in (fresh, _ref_of(world, with_ai), _ref_of(world, lapsed)):
        with pytest.raises(inbound.DefaultGroupMissing) as raised:
            _request(engine, world, ref)
        assert ref not in str(raised.value)
        assert str(world.tenant) in str(raised.value)

    assert _everything(world.url) == before
    assert _by_ref(world, fresh) == []


def test_with_categories_and_no_default_group_no_round_starts_either(world, engine):
    """CHAT-TASK-066: a round waiting for its group with no default group would never be given one on time."""
    _category(world)
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))
    fresh = _ref()
    with_ai = _new(world, round_no=2)
    before = _everything(world.url)

    for ref in (fresh, _ref_of(world, with_ai)):
        with pytest.raises(inbound.DefaultGroupMissing) as raised:
            _request(engine, world, ref)
        assert ref not in str(raised.value)

    assert _everything(world.url) == before
    assert _by_ref(world, fresh) == []


def test_the_default_group_is_only_wanted_when_a_round_starts(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))
    held = _held(world, world.jia)
    staff = _held(world, world.yi, origin="staff")
    queued = _queued(world)

    result = _request(engine, world, _ref_of(world, queued))
    assert (result.outcome, result.refused) == (inbound.ROUND_IN_PROGRESS, "round_in_progress")
    assert _phone(engine, world, _ref()).outcome == inbound.CHANGED
    assert _asks(engine, world, _ref_of(world, staff)).outcome == inbound.CHANGED
    assert _end(engine, world, _ref_of(world, held)).outcome == inbound.CHANGED


def test_on_a_channel_that_does_not_assign_nothing_is_done(world, engine):
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
    with_ai = _new(world)
    handed = _new(
        world, state="human", via="workbench", since=MORNING, last_human_at=MORNING,
        expires_at=NOW_MS + timedelta(hours=1), round_no=1,
    )
    fresh = _ref()
    before = _everything(world.url)

    for ref in (fresh, _ref_of(world, with_ai), _ref_of(world, handed)):
        for name, result in _all_four(engine, world, ref).items():
            assert result.outcome == inbound.NOT_ASSIGNING and not result.applies, name
            assert (result.before, result.after) == (None, None), name

    assert _everything(world.url) == before
    assert _by_ref(world, fresh) == []


def test_a_tenant_without_settings_or_a_channel_not_its_own_does_not_assign(world, engine):
    fresh = _ref()
    result = _request(engine, world, fresh, channel=world.other_channel)
    assert result.outcome == inbound.NOT_ASSIGNING
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    before = _everything(world.url)
    for name, result in _all_four(engine, world, fresh).items():
        assert result.outcome == inbound.NOT_ASSIGNING, name
    assert _everything(world.url) == before
    assert _rows(world.url, "SELECT * FROM customer_conversation WHERE customer_ref = %s", (fresh,)) == []


def test_the_switch_is_read_once_the_settings_row_is_locked(world, engine):
    ref = _ref()
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            cursor.execute("UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
        thread = threading.Thread(target=lambda: results.append(_request(engine, world, ref)))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        holder.commit()
        thread.join(30)
    finally:
        holder.close()

    assert not thread.is_alive()
    [result] = results
    assert result.outcome == inbound.NOT_ASSIGNING
    assert _by_ref(world, ref) == []


# -- the customer asks for a person in a round a colleague started ------------------------------


def test_a_staff_round_the_customer_asks_in_becomes_theirs(world, engine):
    conversation = _held(world, world.jia, origin="staff")
    before = _conversation_of(world.url, conversation)

    result = _asks(engine, world, before["customer_ref"])

    assert result.outcome == inbound.CHANGED and result.refused is None
    assert result.before == before
    after = _check(world, result)
    assert after == {**before, "round_origin": "customer", "updated_at": NOW_MS}
    assert (result.assignee_id, result.freed_account_id) == (world.jia, None)
    assert _events(world.url, conversation) == [_event(world, conversation, "origin_changed", "system")]


@pytest.mark.parametrize(
    "start, refused",
    [
        (lambda world: _held(world, world.jia), "not_staff_round"),
        (_phoned, "not_staff_round"),
        (lambda world: _held(world, world.jia, origin="staff", phone_touched=1), "not_staff_round"),
        (_queued, "not_staff_round"),
        (_grouping, "not_staff_round"),
        (lambda world: _new(world, round_no=1), "no_round"),
        (_unassigned_round, "not_assigning"),
        (lambda world: _lapsed(world, world.jia), "no_round"),
    ],
)
def test_any_other_round_the_customer_asks_in_is_left_as_it_is(world, engine, start, refused):
    conversation = start(world)
    row = _conversation_of(world.url, conversation)
    before = _everything(world.url)

    result = _asks(engine, world, row["customer_ref"])

    assert (result.outcome, result.refused) == (inbound.UNCHANGED, refused)
    assert result.before == result.after == row
    assert _everything(world.url) == before


def test_asking_with_no_row_makes_none(world, engine):
    ref = _ref()
    before = _everything(world.url)
    result = _asks(engine, world, ref)
    assert result.outcome == inbound.UNCHANGED
    assert (result.conversation_id, result.before, result.after, result.refused) == (None, None, None, None)
    assert _everything(world.url) == before


# -- an echo from the phone, and #hold -----------------------------------------------------------


def _phone_with_no_row(world):
    return None


def _phone_assigned(world):
    return _held(world, world.jia, reply_due_at=NOW_MS + timedelta(minutes=1))


def _phone_with_the_ai(world):
    return _new(world, round_no=2, last_agent_id=world.yi)


@pytest.mark.parametrize("hold", [False, True])
@pytest.mark.parametrize(
    "start",
    [_phone_with_no_row, _phone_assigned, _queued, _grouping, _phone_with_the_ai, _unassigned_round],
)
def test_an_echo_or_hold_takes_it_out_of_the_assignment(world, engine, start, hold):
    _online(world, world.jia, world.yi, world.bing)
    conversation = start(world)
    ref = _ref() if conversation is None else _ref_of(world, conversation)

    result = _phone(engine, world, ref, hold=hold)

    assert result.outcome == inbound.CHANGED
    before = result.before
    if conversation is None:
        assert (before["state"], before["round_no"], before["customer_ref"]) == ("ai", 0, ref)
    else:
        assert before["id"] == conversation
    after = _check(world, result)
    actor = "admin_number" if hold else "system"
    expiry = max(NOW_MS + HOLD, NOW_MS + _idle()) if hold else NOW_MS + _idle()
    acted = {"state": "human", "last_human_at": NOW_MS, "expires_at": expiry, "hold": int(hold), "updated_at": NOW_MS}
    touched = {"phone_touched": 1, "reply_due_at": None, "queued_at": None, "grouping_due_at": None, "menu_options": None}
    if before["state"] == "ai":
        round_no = before["round_no"] + 1
        started = {
            "via": "admin" if hold else "phone_app", "since": NOW_MS, "round_no": round_no, "round_origin": "staff",
        }
        assert after == {**before, **acted, **started, **touched}
        assert _events(world.url, after["id"]) == [
            _event(world, after["id"], "round_started", actor, round_no=round_no),
            _event(world, after["id"], "phone_reply", actor, round_no=round_no),
        ]
    elif before["round_origin"] is None:
        # D-23: the top half alone, and no record.
        assert after == {**before, **acted}
        assert _events(world.url, after["id"]) == []
    else:
        assert after == {**before, **acted, **touched}
        assert _events(world.url, after["id"]) == [_event(world, after["id"], "phone_reply", actor)]
    if hold:
        assert after["expires_at"] >= NOW_MS + HOLD
    assert result.freed_account_id is None

    # Not chosen for again: neither at once nor when room opens up.
    with engine.begin() as connection:
        assert assignment.assign(connection, conversation_id=after["id"], now=LATER).outcome == assignment.NOT_ELIGIBLE
    assignment.fill_openings(engine, tenant_id=world.tenant, now=LATER)
    assert _conversation_of(world.url, after["id"]) == after


def test_hold_never_shortens_a_longer_expiry(world, engine):
    far = NOW_MS + timedelta(days=45)
    conversation = _held(world, world.jia, hold=1, expires_at=far)
    result = _phone(engine, world, _ref_of(world, conversation), hold=True)
    assert _check(world, result)["expires_at"] == far


def test_an_echo_ends_a_lapsed_round_first_and_fills_the_room_it_frees(world, engine):
    _online(world, world.jia)
    waiting = _queued(world, since=MORNING + timedelta(minutes=5))
    lapsed = _lapsed(world, world.jia)

    result = _phone(engine, world, _ref_of(world, lapsed))

    assert result.outcome == inbound.CHANGED and result.freed_account_id == world.jia
    after = _check(world, result)
    assert (after["round_no"], after["round_origin"], after["assignee_id"], after["phone_touched"]) == (
        2, "staff", None, 1,
    )
    assert [event["kind"] for event in _events(world.url, lapsed)] == ["round_ended", "round_started", "phone_reply"]
    assert result.openings == (assignment.Selection(waiting, assignment.ASSIGNED, world.jia, "round_robin"),)


# -- ending a round ----------------------------------------------------------------------------


def test_ending_a_round_clears_it_and_keeps_the_colleague_before(world, engine):
    conversation = _held(world, world.jia, hold=1, expires_at=NOW_MS + HOLD)
    before = _conversation_of(world.url, conversation)

    result = _end(engine, world, before["customer_ref"])

    assert result.outcome == inbound.CHANGED and result.before == before
    assert (result.freed_account_id, result.openings) == (world.jia, ())
    after = _check(world, result)
    assert after == {
        **before,
        "state": "ai",
        "via": None,
        "since": None,
        "last_human_at": None,
        "expires_at": None,
        "hold": 0,
        "round_origin": None,
        "group_id": None,
        "assignee_id": None,
        "assigned_at": None,
        "round_last_replier_id": None,
        "last_agent_id": world.jia,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_ended", "admin_number", from_account_id=world.jia, reason="bot_command")
    ]


def test_ending_a_round_no_one_replied_in_keeps_the_colleague_from_before(world, engine):
    conversation = _queued(world, last_agent_id=world.yi)
    result = _end(engine, world, _ref_of(world, conversation), actor_kind="system", reason="menu_keyword")
    assert result.outcome == inbound.CHANGED and result.freed_account_id is None and result.openings is None
    after = _check(world, result)
    assert (after["state"], after["round_no"], after["last_agent_id"]) == ("ai", 1, world.yi)
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_ended", "system", reason="menu_keyword")
    ]


@pytest.mark.parametrize("start", [_unassigned_round, lambda world: _lapsed(world, world.jia)])
def test_a_round_from_before_the_channel_assigned_or_one_lapsed_is_ended_all_the_same(world, engine, start):
    conversation = start(world)
    before = _conversation_of(world.url, conversation)

    result = _end(engine, world, before["customer_ref"], actor_kind="system", reason="menu_keyword")

    assert result.outcome == inbound.CHANGED
    after = _check(world, result)
    assert (after["state"], after["round_no"], after["assignee_id"], after["last_agent_id"]) == (
        "ai", 1, None, before["round_last_replier_id"],
    )
    assert result.freed_account_id == before["assignee_id"]
    assert _events(world.url, conversation) == [
        _event(
            world, conversation, "round_ended", "system", from_account_id=before["assignee_id"], reason="menu_keyword"
        )
    ]


def test_ending_one_of_a_full_hand_lets_the_earliest_in_the_queue_go_to_that_colleague(world, engine):
    _online(world, world.jia)
    mine = [_held(world, world.jia, since=MORNING + timedelta(minutes=minutes)) for minutes in range(LIMIT)]
    later = _queued(world, since=MORNING + timedelta(minutes=40))
    earliest = _queued(world, since=MORNING + timedelta(minutes=30))
    before_later = _conversation_of(world.url, later)

    result = _end(engine, world, _ref_of(world, mine[2]))

    assert result.outcome == inbound.CHANGED
    assert result.openings == (assignment.Selection(earliest, assignment.ASSIGNED, world.jia, "round_robin"),)
    assert _conversation_of(world.url, later) == before_later


def test_ending_with_the_ai_already_or_no_row_changes_nothing(world, engine):
    with_ai = _new(world, round_no=2, last_agent_id=world.jia)
    fresh = _ref()
    before = _everything(world.url)

    result = _end(engine, world, _ref_of(world, with_ai))
    assert (result.outcome, result.refused) == (inbound.UNCHANGED, "no_round")
    assert result.before == result.after == _conversation_of(world.url, with_ai)
    result = _end(engine, world, fresh)
    assert (result.outcome, result.before, result.after) == (inbound.UNCHANGED, None, None)

    assert _everything(world.url) == before
    assert _by_ref(world, fresh) == []


def test_a_failure_to_fill_the_queue_leaves_the_round_ended_and_logs_no_number(world, engine, monkeypatch, caplog):
    conversation = _held(world, world.jia)
    ref = _ref_of(world, conversation)

    def fill(engine, *, tenant_id, now):
        raise RuntimeError(f"cannot fill for {ref}")

    monkeypatch.setattr(assignment, "fill_openings", fill)
    with caplog.at_level(logging.WARNING):
        result = _end(engine, world, ref)

    assert result.outcome == inbound.CHANGED and result.openings is None
    assert _conversation_of(world.url, conversation)["state"] == "ai"
    assert caplog.records and ref not in caplog.text
