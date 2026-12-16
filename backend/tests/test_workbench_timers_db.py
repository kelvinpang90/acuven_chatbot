"""The first four timers, against a database (CHAT-TASK-056).

DESIGN_WORKBENCH.md 0.4 sections 5.8, 5.9, 6.3 超时收回 and 7.3. Every test
here is marked `integration` and starts from an empty database migrated to
head, with a tenant written straight in: a WhatsApp channel that assigns and
a quiet one that does not, the sales group of 甲 (`jia`) and 乙 (`yi`) -- the
default group -- the after-sales group of 丙 (`bing`), and 丁 (`ding`), a
supervisor in no group. Everyone starts away. Conversations are written
straight in as each test wants them, but the one `inbound.request` begins.
Every row written is checked against 5.8's five constraints as well as the
database's own checks. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest

from app.tenancy import db as tenancy_db
from app.workbench import assignment, grouping, inbound, operations, replies, timers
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

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
MS = timedelta(milliseconds=1)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
REPLY_TIMEOUT = timedelta(seconds=300)
DAY = timedelta(hours=24)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
AUDIT_ID = "00000000-0000-4000-8000-000000000056"
BOT_ID = "retail"
BODY = "稍等，我帮您查一下订单"

# The bottom half but `last_agent_id` (5.8, constraint 3).
_BOTTOM = (
    "group_id", "grouping_due_at", "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at",
    "phone_touched", "round_last_replier_id",
)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the timer tests")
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


def _presence(url, account) -> str:
    [row] = _rows(url, "SELECT presence FROM workbench_account WHERE id = %s", (account,))
    return row["presence"]


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_account", "id"),
            ("workbench_notice", "id"),
            ("chat_messages", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    quiet: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    quiet = _insert(url, "channel", channel_row(tenant, app, "112", assignment_enabled=0))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))
    return World(url, tenant, channel, quiet, sales, after_sales, jia, yi, bing, ding)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


_refs = iter(range(60560000001, 60569999999))


def _ref() -> str:
    return str(next(_refs))


def _conversation(world: World, *, channel=None, **values) -> int:
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, _ref(), **values))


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


def _assigned(world: World, account: int, *, reply_due_at=NOW, **overrides) -> int:
    """The customer's round, given to `account` and waiting for their first reply until `reply_due_at`."""
    row = _customer_round(
        group_id=world.sales, assignee_id=account, assigned_at=reply_due_at - REPLY_TIMEOUT, reply_due_at=reply_due_at
    )
    return _conversation(world, **{**row, **overrides})


def _queued(world: World, queued_at, **overrides) -> int:
    return _conversation(world, **_customer_round(queued_at, group_id=world.sales, queued_at=queued_at, **overrides))


def _replied(world: World, account: int, expires_at, **overrides) -> int:
    """`account` has it and replied in it; it lapses at `expires_at`."""
    row = _customer_round(
        expires_at - DAY,
        state="human",
        last_human_at=expires_at - DAY,
        expires_at=expires_at,
        group_id=world.sales,
        assignee_id=account,
        assigned_at=MORNING,
        round_last_replier_id=account,
    )
    return _conversation(world, **{**row, **overrides})


def _event(world: World, conversation: int, kind: str, actor_kind: str, created_at=NOW, round_no=1, **columns):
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
        "created_at": created_at,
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


def _all_meet_5_8(world: World) -> None:
    for row in _rows(world.url, "SELECT * FROM customer_conversation"):
        _meets_5_8(row)


def _ended(world: World, conversation: int, *, last_agent=None, round_no=1) -> None:
    """The round over: with the AI, the bottom half empty but the colleague before."""
    row = _conversation_of(world.url, conversation)
    assert (row["state"], row["round_no"], row["last_agent_id"], row["updated_at"]) == (
        "ai", round_no, last_agent, NOW,
    )
    _meets_5_8(row)


# -- the grouping time up ----------------------------------------------------------------------------


def test_grouping_on_time_goes_to_the_default_group_once_and_only_when_due(world, engine):
    _online(world, world.jia)
    _insert(world.url, "conversation_category", category_row(world.tenant, world.after_sales, name="售后"))
    started = inbound.request(engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=_ref(), now=NOW)
    assert started.outcome == inbound.GROUPING
    conversation = started.conversation_id
    due = _conversation_of(world.url, conversation)["grouping_due_at"]
    quiet = _conversation(world, channel=world.quiet, **_customer_round(grouping_due_at=MORNING))
    before = _everything(world.url)

    swept = timers.group_due(engine, now=due - MS)
    assert (swept.found, swept.done, swept.failed) == (0, (), ())
    assert _everything(world.url) == before

    swept = timers.group_due(engine, now=due)
    assert (swept.timer, swept.found, swept.done, swept.failed) == (timers.GROUPING, 1, (conversation,), ())
    [result] = swept.grouped
    assert (result.outcome, result.group_id, result.assignee_id, result.reason) == (
        grouping.ASSIGNED, world.sales, world.jia, "default_group",
    )
    after = _conversation_of(world.url, conversation)
    assert (after["grouping_due_at"], after["assignee_id"], after["assigned_at"]) == (None, world.jia, due)
    assert _events(world.url, conversation)[-2:] == [
        _event(world, conversation, "group_set", "timeout", due, to_group_id=world.sales, reason="default_group"),
        _event(world, conversation, "assigned", "auto", due, to_account_id=world.jia, reason="round_robin"),
    ]
    _all_meet_5_8(world)

    settled = _everything(world.url)
    again = timers.group_due(engine, now=due + timedelta(minutes=5))
    assert (again.found, again.done) == (0, ())
    assert _everything(world.url) == settled
    assert _conversation_of(world.url, quiet) == next(
        row for row in before["customer_conversation"] if row["id"] == quiet
    )


# -- taken back on time ------------------------------------------------------------------------------


def test_the_customers_round_taken_back_goes_to_another_colleague_and_the_first_is_away(world, engine):
    """6.3 超时收回, the customer's round: 甲 away and excluded, 乙 chosen."""
    _online(world, world.jia, world.yi)
    conversation = _assigned(world, world.jia)
    not_yet = _assigned(world, world.jia, reply_due_at=NOW + MS)
    quiet = _assigned(world, world.bing, channel=world.quiet, reply_due_at=MORNING)
    untouched = {row["id"]: row for row in _rows(world.url, "SELECT * FROM customer_conversation")}

    swept = timers.reclaim_due(engine, now=NOW)

    assert (swept.timer, swept.found, swept.done, swept.failed) == (timers.REPLY, 1, (conversation,), ())
    assert swept.reclaimed == (
        timers.Reclaimed(
            tenant_id=world.tenant,
            channel_id=world.channel,
            conversation_id=conversation,
            round_no=1,
            account_id=world.jia,
            group_id=world.sales,
            ended=False,
            assignee_id=world.yi,
            selection=assignment.Selection(conversation, assignment.ASSIGNED, world.yi, "round_robin"),
        ),
    )
    assert (_presence(world.url, world.jia), _presence(world.url, world.yi)) == ("away", "online")
    after = _conversation_of(world.url, conversation)
    assert after == {
        **untouched[conversation],
        "assignee_id": world.yi,
        "assigned_at": NOW,
        "reply_due_at": NOW + REPLY_TIMEOUT,
        "updated_at": NOW,
    }
    assert _events(world.url, conversation) == [
        _event(world, conversation, "reclaimed", "system", from_account_id=world.jia, reason="reply_timeout"),
        _event(world, conversation, "assigned", "auto", to_account_id=world.yi, reason="round_robin"),
    ]
    for other in (not_yet, quiet):
        assert _conversation_of(world.url, other) == untouched[other]
    # The customer is told nothing; the notices are W-10's.
    assert _rows(world.url, "SELECT id FROM chat_messages") == []
    assert _rows(world.url, "SELECT id FROM workbench_notice") == []
    _all_meet_5_8(world)

    settled = _everything(world.url)
    again = timers.reclaim_due(engine, now=NOW)
    assert (again.found, again.done, again.reclaimed) == (0, (), ())
    assert _everything(world.url) == settled


def test_taken_back_with_no_one_to_choose_it_waits_in_the_default_group(world, engine):
    """Claimed while it waited for its group (no group), then not replied to; no one else online."""
    _online(world, world.jia)
    conversation = _assigned(world, world.jia, group_id=None)

    swept = timers.reclaim_due(engine, now=NOW)

    [reclaimed] = swept.reclaimed
    assert (reclaimed.account_id, reclaimed.group_id, reclaimed.ended, reclaimed.assignee_id) == (
        world.jia, world.sales, False, None,
    )
    assert reclaimed.selection == assignment.Selection(conversation, assignment.QUEUED)
    after = _conversation_of(world.url, conversation)
    assert (after["group_id"], after["queued_at"], after["assignee_id"], after["reply_due_at"]) == (
        world.sales, NOW, None, None,
    )
    assert _events(world.url, conversation) == [
        _event(world, conversation, "reclaimed", "system", from_account_id=world.jia, reason="reply_timeout"),
        _event(world, conversation, "group_set", "auto", to_group_id=world.sales, reason="default_group"),
        _event(world, conversation, "queued", "auto", to_group_id=world.sales),
    ]
    assert _presence(world.url, world.jia) == "away"
    _all_meet_5_8(world)


def test_a_round_not_the_customers_taken_back_ends(world, engine):
    """6.3 超时收回, not the customer's: a colleague's takeover, not replied to in time."""
    _online(world, world.jia)
    conversation = _conversation(
        world,
        **_customer_round(
            state="human", via="workbench", last_human_at=MORNING, round_origin="staff", assignee_id=world.jia,
            assigned_at=NOW - REPLY_TIMEOUT, reply_due_at=NOW, last_agent_id=world.yi,
        ),
    )

    swept = timers.reclaim_due(engine, now=NOW)

    assert swept.reclaimed == (
        timers.Reclaimed(
            tenant_id=world.tenant,
            channel_id=world.channel,
            conversation_id=conversation,
            round_no=1,
            account_id=world.jia,
            group_id=None,
            ended=True,
        ),
    )
    _ended(world, conversation, last_agent=world.yi)
    assert _events(world.url, conversation) == [
        _event(world, conversation, "reclaimed", "system", from_account_id=world.jia, reason="reply_timeout"),
        _event(world, conversation, "round_ended", "system", from_account_id=world.jia, reason="reply_timeout"),
    ]
    assert _presence(world.url, world.jia) == "away"


# -- a day in the queue ------------------------------------------------------------------------------


def test_a_day_in_the_queue_ends_the_round_once_and_only_when_due(world, engine):
    due = _queued(world, NOW - DAY, last_agent_id=world.yi)
    not_yet = _queued(world, NOW - DAY + MS)
    quiet = _conversation(world, channel=world.quiet, **_customer_round(group_id=world.sales, queued_at=MORNING - DAY))
    untouched = {row["id"]: row for row in _rows(world.url, "SELECT * FROM customer_conversation")}

    swept = timers.queue_due(engine, now=NOW)

    assert (swept.timer, swept.found, swept.done, swept.failed) == (timers.QUEUE, 1, (due,), ())
    _ended(world, due, last_agent=world.yi)
    assert _events(world.url, due) == [_event(world, due, "round_ended", "system", reason="queue_expired")]
    for other in (not_yet, quiet):
        assert _conversation_of(world.url, other) == untouched[other]
    # The customer is not told (P-30).
    assert _rows(world.url, "SELECT id FROM chat_messages") == []
    _all_meet_5_8(world)

    settled = _everything(world.url)
    again = timers.queue_due(engine, now=NOW)
    assert (again.found, again.done) == (0, ())
    assert _everything(world.url) == settled


# -- the idle expiry ---------------------------------------------------------------------------------


def test_the_idle_expiry_ends_lapsed_rounds_only_and_gives_way_to_the_other_three(world, engine):
    """7.3: yesterday's reply does not end a round queued, waiting for its group or for its first reply today."""
    past = NOW - timedelta(hours=1)
    lapsed = _replied(world, world.jia, NOW)
    # Begun before the channel assigned (D-23): no bottom half, ended all the same.
    before_assigning = _conversation(
        world, state="human", via="workbench", since=MORNING - DAY, last_human_at=MORNING - DAY,
        expires_at=past, round_no=1, updated_at=MORNING - DAY,
    )
    queued = _queued(world, NOW - timedelta(minutes=30), expires_at=past)
    grouping_ = _conversation(world, **_customer_round(expires_at=past, grouping_due_at=NOW + timedelta(minutes=1)))
    waiting_reply = _assigned(world, world.yi, reply_due_at=NOW + timedelta(minutes=1), expires_at=past)
    fresh = _replied(world, world.bing, NOW + MS, group_id=world.after_sales)
    quiet = _conversation(
        world, channel=world.quiet, state="human", via="workbench", since=MORNING, last_human_at=MORNING,
        expires_at=past, round_no=1, updated_at=MORNING,
    )
    untouched = {row["id"]: row for row in _rows(world.url, "SELECT * FROM customer_conversation")}

    swept = timers.idle_due(engine, now=NOW)

    assert (swept.timer, swept.found, swept.failed) == (timers.IDLE, 2, ())
    assert swept.done == (before_assigning, lapsed)
    assert (swept.freed_account_ids, swept.openings) == ((world.jia,), ())
    _ended(world, lapsed, last_agent=world.jia)
    _ended(world, before_assigning)
    assert _events(world.url, lapsed) == [
        _event(world, lapsed, "round_ended", "system", from_account_id=world.jia, reason="idle_expired"),
    ]
    assert _events(world.url, before_assigning) == [
        _event(world, before_assigning, "round_ended", "system", reason="idle_expired"),
    ]
    for other in (queued, grouping_, waiting_reply, fresh, quiet):
        assert _conversation_of(world.url, other) == untouched[other]
    _all_meet_5_8(world)

    settled = _everything(world.url)
    again = timers.idle_due(engine, now=NOW)
    assert (again.found, again.done) == (0, ())
    assert _everything(world.url) == settled


def test_room_the_idle_expiry_frees_is_filled_from_the_queue(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET max_auto_assigned = 1 WHERE tenant_id = %s", (world.tenant,))
    _online(world, world.jia)
    lapsed = _replied(world, world.jia, NOW)
    queued = _queued(world, NOW - timedelta(hours=1))

    swept = timers.idle_due(engine, now=NOW)

    assert swept.done == (lapsed,)
    assert swept.openings == (assignment.Selection(queued, assignment.ASSIGNED, world.jia, "round_robin"),)
    after = _conversation_of(world.url, queued)
    assert (after["assignee_id"], after["queued_at"], after["reply_due_at"]) == (
        world.jia, None, NOW + REPLY_TIMEOUT,
    )
    _all_meet_5_8(world)


# -- the row changed while the lock was waited for ---------------------------------------------------


def _wait_for_group(world):
    return _conversation(world, **_customer_round(grouping_due_at=NOW - MS))


def _due_reply(world):
    return _assigned(world, world.jia)


def _day_queued(world):
    return _queued(world, NOW - DAY)


def _idle(world):
    return _replied(world, world.jia, NOW)


# What a claim, a reply sent, or a colleague's renewal leaves on the row, made while the timer waits.
_CLAIMED = (
    "UPDATE customer_conversation SET grouping_due_at = NULL, menu_options = NULL, queued_at = NULL,"
    " assignee_id = %(jia)s, assigned_at = %(now)s, reply_due_at = %(due)s, updated_at = %(now)s WHERE id = %(id)s"
)
_REPLY_SENT = (
    "UPDATE customer_conversation SET state = 'human', last_human_at = %(now)s, reply_due_at = NULL,"
    " round_last_replier_id = %(jia)s, updated_at = %(now)s WHERE id = %(id)s"
)
_RENEWED = "UPDATE customer_conversation SET expires_at = %(due)s, updated_at = %(now)s WHERE id = %(id)s"


@pytest.mark.parametrize(
    "sweep, make, change",
    [
        (timers.group_due, _wait_for_group, _CLAIMED),
        (timers.reclaim_due, _due_reply, _REPLY_SENT),
        (timers.queue_due, _day_queued, _CLAIMED),
        (timers.idle_due, _idle, _RENEWED),
    ],
)
def test_found_due_but_changed_before_the_lock_nothing_is_written(world, engine, sweep, make, change):
    """6.4: the timer read the row due, then waited for the settings row while an operation changed it."""
    _online(world, world.jia, world.yi)
    conversation = make(world)
    holder = raw(world.url)
    results, errors = [], []

    def run():
        try:
            results.append(sweep(engine, now=NOW))
        except Exception as error:  # reported below
            errors.append(error)

    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            thread = threading.Thread(target=run)
            thread.start()
            thread.join(WAIT)
            assert not results
            cursor.execute(
                change, {"id": conversation, "jia": world.jia, "now": NOW - MS, "due": NOW + REPLY_TIMEOUT},
            )
        holder.commit()
        thread.join(30)
    finally:
        holder.close()

    assert not errors and not thread.is_alive()
    [swept] = results
    assert (swept.found, swept.done, swept.failed, swept.reclaimed) == (1, (), (), ())
    # The row as the change left it: the timer wrote nothing, not even `updated_at`.
    assert _conversation_of(world.url, conversation)["updated_at"] == NOW - MS
    assert _events(world.url, conversation) == []
    assert _presence(world.url, world.jia) == "online"
    _all_meet_5_8(world)


# -- at once with a claim, a transfer, a reply ----------------------------------------------------------


def _at_once(world: World, timer, operation):
    """`timer` and then `operation` started while the settings row is held, then both let go; their results."""
    holder = raw(world.url)
    results, errors = {}, []

    def run(name, work):
        try:
            results[name] = work()
        except Exception as error:  # reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=("timer", timer)), threading.Thread(target=run, args=("op", operation))]
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        for thread in threads:
            thread.start()
            thread.join(WAIT)
        assert not results
        holder.rollback()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()
    assert not errors and not any(thread.is_alive() for thread in threads)
    _all_meet_5_8(world)
    return results["timer"], results["op"]


def test_taken_back_at_once_with_a_transfer(world, engine):
    _online(world, world.jia, world.yi)
    conversation = _assigned(world, world.jia)

    swept, transferred = _at_once(
        world,
        lambda: timers.reclaim_due(engine, now=NOW),
        lambda: operations.transfer(
            engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, target_id=world.bing,
            now=NOW,
        ),
    )

    after = _conversation_of(world.url, conversation)
    if transferred.done:
        # The transfer first: 丙's own timer runs, and 甲 is not taken back from.
        assert swept.done == () and _presence(world.url, world.jia) == "online"
        assert (after["assignee_id"], after["reply_due_at"]) == (world.bing, NOW + REPLY_TIMEOUT)
    else:
        assert transferred.refused == "not_holder"
        assert swept.done == (conversation,) and _presence(world.url, world.jia) == "away"
        assert after["assignee_id"] == world.yi
    assert [event["kind"] for event in _events(world.url, conversation)].count("reclaimed") == len(swept.done)


def test_taken_back_at_once_with_the_reply_sent(world, engine):
    """The reply of 甲, recorded before the time, reported sent at the time itself."""
    _online(world, world.jia, world.yi)
    conversation = _assigned(world, world.jia)
    recorded = replies.record(
        engine, tenant_id=world.tenant, conversation_id=conversation, account_id=world.jia, idempotency_key="k-1",
        body=BODY, now=NOW - timedelta(seconds=1),
    )
    assert recorded.status == replies.PENDING

    swept, reported = _at_once(
        world,
        lambda: timers.reclaim_due(engine, now=NOW),
        lambda: replies.report(
            engine, tenant_id=world.tenant, outbound_id=recorded.outbound_id, created_at=recorded.created_at,
            assignee_id=recorded.assignee_id, assigned_at=recorded.assigned_at, outcome=replies.SENT, now=NOW,
            audit_conversation_id=AUDIT_ID, bot_id=BOT_ID,
        ),
    )

    assert reported.status == replies.SENT
    [message] = _rows(world.url, "SELECT agent_account_id FROM chat_messages")
    assert message["agent_account_id"] == world.jia
    after = _conversation_of(world.url, conversation)
    if swept.done:
        # Taken back first: the reply is in the record, 乙's timer untouched.
        assert _presence(world.url, world.jia) == "away"
        assert (after["assignee_id"], after["reply_due_at"]) == (world.yi, NOW + REPLY_TIMEOUT)
    else:
        assert _presence(world.url, world.jia) == "online"
        assert (after["assignee_id"], after["reply_due_at"], after["state"]) == (world.jia, None, "human")


def test_a_day_in_the_queue_at_once_with_a_claim(world, engine):
    conversation = _queued(world, NOW - DAY)

    swept, claimed = _at_once(
        world,
        lambda: timers.queue_due(engine, now=NOW),
        lambda: operations.claim(
            engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW
        ),
    )

    assert claimed.done
    after = _conversation_of(world.url, conversation)
    assert after["assignee_id"] == world.jia
    kinds = [event["kind"] for event in _events(world.url, conversation)]
    if swept.done:
        # Ended first: the claim takes it over in a round of its own.
        assert after["round_no"] == 2 and kinds == ["round_ended", "round_started", "assigned"]
    else:
        assert after["round_no"] == 1 and kinds == ["assigned"]


# -- failures, and what is never quoted -----------------------------------------------------------------


def test_a_row_that_fails_is_left_as_it_was_and_logged_without_the_customer(world, engine, caplog):
    """No default group, and a round with no group to take back to: that row fails, the next is done."""
    _online(world, world.yi)
    no_group = _assigned(world, world.jia, group_id=None)
    in_sales = _assigned(world, world.jia, reply_due_at=NOW - MS)
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))
    ref = _conversation_of(world.url, no_group)["customer_ref"]
    before = _conversation_of(world.url, no_group)

    with caplog.at_level(logging.DEBUG, logger="app.workbench"):
        swept = timers.reclaim_due(engine, now=NOW)

    assert (swept.found, swept.done, swept.failed) == (2, (in_sales,), (no_group,))
    assert _conversation_of(world.url, no_group) == before
    assert _events(world.url, no_group) == []
    assert f"conversation {no_group}" in caplog.text
    assert ref not in caplog.text and ref not in repr(swept)
    _all_meet_5_8(world)
