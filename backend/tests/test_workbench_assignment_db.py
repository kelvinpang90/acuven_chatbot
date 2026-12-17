"""Choosing a colleague against a database: `assign` and `fill_openings` (CHAT-TASK-047).

DESIGN_WORKBENCH.md sections 5.4, 5.8, 5.9 and 7.2, and REQUIREMENTS_ASSIGNMENT.md
section 5's examples 1, 2, 8 and 10. Every test here is marked `integration`
and starts from an empty database migrated to head, with the examples' tenant
written straight in: a WhatsApp channel that assigns, the sales group of 甲
(`jia`, the older account) and 乙 (`yi`), the after-sales group of 丙 (`bing`),
and 丁 (`ding`), a supervisor in no group. Everyone starts away, with nothing
in hand and never chosen. What a test leaves alone it compares row for row
with how it was. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest

from app.tenancy import db as tenancy_db
from app.workbench import assignment
from tests.test_migrations import (
    account_row,
    channel_row,
    conversation_row,
    empty,
    event_row,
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
MS = timedelta(milliseconds=1)
# The settings' default limit: five conversations each.
LIMIT = 5
# When the examples' rounds began: this morning.
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the assignment tests")
    yield engine
    engine.dispose()


def _execute(url, sql, params=()) -> int:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
            return cursor.lastrowid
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


def _account_of(url, account) -> dict:
    [row] = _rows(url, "SELECT * FROM workbench_account WHERE id = %s", (account,))
    return row


def _events(url) -> list[dict]:
    return _rows(url, "SELECT * FROM assignment_event ORDER BY id")


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_account", "id"),
            ("assignment_settings", "tenant_id"),
        )
    }


@dataclass(frozen=True)
class World:
    """The examples' tenant, its channel, its two groups and its four colleagues, by name."""

    url: str
    tenant: int
    channel: int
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
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))
    return World(url, tenant, channel, sales, after_sales, jia, yi, bing, ding)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


def _settings(world: World, **values) -> None:
    for column, value in values.items():
        _execute(world.url, f"UPDATE assignment_settings SET {column} = %s WHERE tenant_id = %s", (value, world.tenant))


_refs = iter(range(60100000001, 60199999999))


def _round(world: World, group, since, **overrides) -> dict:
    """A round the customer asked for, begun at `since`, in `group`; `overrides` change any of it."""
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "group_id": group,
        "updated_at": since,
    }
    return conversation_row(world.tenant, world.channel, str(next(_refs)), **{**row, **overrides})


def _grouping(world: World, group=None, since=MORNING, **overrides) -> int:
    """A round whose group the caller has just set, still waiting for it, with a menu sent."""
    group = world.sales if group is None else group
    row = _round(
        world, group, since, grouping_due_at=since + timedelta(minutes=2), menu_options=json.dumps([1, 2]), **overrides
    )
    return _insert(world.url, "customer_conversation", row)


def _queued(world: World, group=None, since=MORNING, **overrides) -> int:
    group = world.sales if group is None else group
    return _insert(world.url, "customer_conversation", _round(world, group, since, queued_at=since, **overrides))


def _in_hand(world: World, account: int, count: int) -> None:
    """`count` conversations the colleague has replied in, in their hands."""
    for _ in range(count):
        row = _round(
            world,
            world.sales,
            MORNING,
            state="human",
            last_human_at=MORNING,
            assignee_id=account,
            assigned_at=MORNING,
            round_last_replier_id=account,
        )
        _insert(world.url, "customer_conversation", row)


def _assign(engine, conversation, now=NOW, **more) -> assignment.Selection:
    with engine.begin() as connection:
        return assignment.assign(connection, conversation_id=conversation, now=now, **more)


def _assert_assigned(world: World, conversation: int, account: int, now=NOW_MS) -> dict:
    row = _conversation_of(world.url, conversation)
    assert (row["assignee_id"], row["assigned_at"], row["reply_due_at"]) == (
        account,
        now,
        now + timedelta(seconds=300),
    )
    assert (row["grouping_due_at"], row["menu_options"], row["queued_at"]) == (None, None, None)
    assert row["updated_at"] == now
    return row


def _assigned_event(world: World, conversation: int, account: int, reason: str, now=NOW_MS, round_no=1) -> dict:
    return {
        "tenant_id": world.tenant,
        "customer_conversation_id": conversation,
        "round_no": round_no,
        "kind": "assigned",
        "from_account_id": None,
        "to_account_id": account,
        "from_group_id": None,
        "to_group_id": None,
        "actor_kind": "auto",
        "actor_account_id": None,
        "reason": reason,
        "category_id": None,
        "created_at": now,
    }


def _queued_event(world: World, conversation: int, group: int, now=NOW_MS) -> dict:
    return {
        **_assigned_event(world, conversation, None, None, now),
        "kind": "queued",
        "to_group_id": group,
    }


def _without_ids(events: list[dict]) -> list[dict]:
    return [{key: value for key, value in event.items() if key != "id"} for event in events]


# -- choosing for a conversation that has just got its group --------------------------------


def test_example_1_round_robin_in_two_transactions_at_the_same_moment(world, engine):
    _online(world, world.jia, world.yi)
    first, second, third = _grouping(world), _grouping(world), _grouping(world)

    assert _assign(engine, first) == assignment.Selection(first, assignment.ASSIGNED, world.jia, "round_robin")
    assert _assign(engine, second) == assignment.Selection(second, assignment.ASSIGNED, world.yi, "round_robin")
    # Without the millisecond past the latest, 甲 and 乙 would tie at NOW and 甲 win again.
    assert _assign(engine, third) == assignment.Selection(third, assignment.ASSIGNED, world.jia, "round_robin")

    _assert_assigned(world, first, world.jia)
    _assert_assigned(world, second, world.yi)
    _assert_assigned(world, third, world.jia)
    assert _account_of(world.url, world.jia)["last_auto_assigned_at"] == NOW_MS + 2 * MS
    assert _account_of(world.url, world.yi)["last_auto_assigned_at"] == NOW_MS + MS
    assert _without_ids(_events(world.url)) == [
        _assigned_event(world, first, world.jia, "round_robin"),
        _assigned_event(world, second, world.yi, "round_robin"),
        _assigned_event(world, third, world.jia, "round_robin"),
    ]


def test_a_later_moment_is_written_as_it_is(world, engine):
    _online(world, world.jia)
    _execute(world.url, "UPDATE workbench_account SET last_auto_assigned_at = %s WHERE id = %s", (MORNING, world.yi))
    _assign(engine, _grouping(world))
    assert _account_of(world.url, world.jia)["last_auto_assigned_at"] == NOW_MS
    assert _account_of(world.url, world.yi)["last_auto_assigned_at"] == MORNING


def test_example_2_the_colleague_before_though_jia_waited_longer(world, engine):
    _online(world, world.jia, world.yi)
    _execute(world.url, "UPDATE workbench_account SET last_auto_assigned_at = %s WHERE id = %s", (MORNING, world.jia))
    _execute(
        world.url,
        "UPDATE workbench_account SET last_auto_assigned_at = %s WHERE id = %s",
        (MORNING + timedelta(hours=1), world.yi),
    )
    conversation = _grouping(world, last_agent_id=world.yi)

    assert _assign(engine, conversation) == assignment.Selection(
        conversation, assignment.ASSIGNED, world.yi, "last_agent"
    )
    _assert_assigned(world, conversation, world.yi)
    # Chosen as the colleague before is chosen automatically all the same (R-9.21).
    assert _account_of(world.url, world.yi)["last_auto_assigned_at"] == NOW_MS
    assert _without_ids(_events(world.url)) == [_assigned_event(world, conversation, world.yi, "last_agent")]


def test_example_2_with_yi_away_jia_by_round_robin(world, engine):
    _online(world, world.jia)
    conversation = _grouping(world, last_agent_id=world.yi)
    assert _assign(engine, conversation) == assignment.Selection(
        conversation, assignment.ASSIGNED, world.jia, "round_robin"
    )


def test_example_10_least_busy(world, engine):
    _settings(world, strategy="least_busy")
    _online(world, world.jia, world.yi)
    _in_hand(world, world.jia, 3)
    _in_hand(world, world.yi, 1)
    conversation = _grouping(world)

    assert _assign(engine, conversation) == assignment.Selection(
        conversation, assignment.ASSIGNED, world.yi, "least_busy"
    )
    _assert_assigned(world, conversation, world.yi)
    assert _without_ids(_events(world.url)) == [_assigned_event(world, conversation, world.yi, "least_busy")]


def test_the_limit_and_the_reply_timeout_are_the_settings_as_they_are(world, engine):
    _settings(world, max_auto_assigned=2, reply_timeout_seconds=120)
    _online(world, world.jia, world.yi)
    _in_hand(world, world.jia, 2)
    conversation = _grouping(world)

    assert _assign(engine, conversation).account_id == world.yi
    assert _conversation_of(world.url, conversation)["reply_due_at"] == NOW_MS + timedelta(seconds=120)


def test_one_taken_back_this_round_is_passed_over_and_one_taken_back_last_round_is_not(world, engine):
    _online(world, world.jia, world.yi)
    this_round = _queued(world, round_no=2)
    last_round = _queued(world, round_no=2)
    _insert(world.url, "assignment_event", event_row(world.tenant, this_round, round_no=2, kind="reclaimed", actor_kind="timeout", from_account_id=world.jia))
    _insert(world.url, "assignment_event", event_row(world.tenant, last_round, round_no=1, kind="reclaimed", actor_kind="timeout", from_account_id=world.jia))

    assert _assign(engine, this_round, just_queued=True).account_id == world.yi
    assert _assign(engine, last_round).account_id == world.jia


def test_example_9_a_supervisors_assignment_is_not_transferring_out(world, engine):
    _online(world, world.jia, world.yi)
    conversation = _queued(world)
    _insert(
        world.url,
        "assignment_event",
        event_row(
            world.tenant,
            conversation,
            kind="transferred",
            actor_kind="supervisor",
            actor_account_id=world.ding,
            from_account_id=world.yi,
            to_account_id=world.jia,
        ),
    )
    _insert(
        world.url,
        "assignment_event",
        event_row(world.tenant, conversation, kind="reclaimed", actor_kind="timeout", from_account_id=world.jia),
    )
    assert _assign(engine, conversation, just_queued=True).account_id == world.yi


def test_one_who_transferred_it_out_themselves_is_passed_over(world, engine):
    _online(world, world.jia, world.yi)
    conversation = _queued(world)
    _insert(
        world.url,
        "assignment_event",
        event_row(
            world.tenant,
            conversation,
            kind="transferred",
            actor_kind="agent",
            actor_account_id=world.jia,
            from_account_id=world.jia,
            to_group_id=world.sales,
        ),
    )
    assert _assign(engine, conversation, just_queued=True).account_id == world.yi


def test_a_colleague_outside_the_group_or_disabled_or_expired_is_no_candidate(world, engine):
    _online(world, world.jia, world.yi, world.bing, world.ding)
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.jia))
    _execute(
        world.url,
        "UPDATE workbench_account SET platform_staff = 1, expires_at = %s WHERE id = %s",
        (NOW_MS, world.yi),
    )
    conversation = _grouping(world)
    assert _assign(engine, conversation).outcome == assignment.QUEUED


# -- no candidate --------------------------------------------------------------------------


def test_waiting_for_its_group_with_no_candidate_it_is_queued(world, engine):
    conversation = _grouping(world)
    before = _conversation_of(world.url, conversation)

    assert _assign(engine, conversation) == assignment.Selection(conversation, assignment.QUEUED)

    after = _conversation_of(world.url, conversation)
    assert after == {**before, "grouping_due_at": None, "menu_options": None, "queued_at": NOW_MS, "updated_at": NOW_MS}
    assert _without_ids(_events(world.url)) == [_queued_event(world, conversation, world.sales)]


def test_just_queued_with_no_candidate_it_is_recorded_and_the_row_left_alone(world, engine):
    queued_at = NOW_MS - timedelta(seconds=1)
    conversation = _queued(world)
    # As the caller left it: queued now, its own records written.
    _execute(world.url, "UPDATE customer_conversation SET queued_at = %s, updated_at = %s WHERE id = %s", (queued_at, queued_at, conversation))
    before = _conversation_of(world.url, conversation)

    assert _assign(engine, conversation, just_queued=True) == assignment.Selection(conversation, assignment.QUEUED)

    assert _conversation_of(world.url, conversation) == before
    assert _without_ids(_events(world.url)) == [_queued_event(world, conversation, world.sales)]


@pytest.mark.parametrize("online, outcome", [(True, assignment.ASSIGNED), (False, assignment.QUEUED)])
def test_chosen_for_at_an_earlier_moment_a_later_messages_updated_at_is_kept(world, engine, online, outcome):
    if online:
        _online(world, world.jia)
    conversation = _grouping(world)
    later = NOW_MS + timedelta(minutes=1)
    # A message's moment, written after the caller's moment was taken (CHAT-TASK-063).
    _execute(
        world.url,
        "UPDATE customer_conversation SET last_message_at = %s, updated_at = %s WHERE id = %s",
        (later, later, conversation),
    )

    assert _assign(engine, conversation).outcome == outcome

    after = _conversation_of(world.url, conversation)
    assert (after["last_message_at"], after["updated_at"]) == (later, later)
    assert (after["assigned_at"], after["queued_at"]) == ((NOW_MS, None) if online else (None, NOW_MS))


def test_queued_already_with_no_candidate_nothing_is_written(world, engine):
    _online(world, world.jia)
    _in_hand(world, world.jia, LIMIT)
    conversation = _queued(world)
    before = _everything(world.url)

    assert _assign(engine, conversation) == assignment.Selection(conversation, assignment.STILL_QUEUED)

    assert _everything(world.url) == before


def test_queued_and_chosen_for_its_queue_is_cleared(world, engine):
    _online(world, world.jia)
    conversation = _queued(world)
    before = _conversation_of(world.url, conversation)

    assert _assign(engine, conversation, just_queued=True).account_id == world.jia

    after = _assert_assigned(world, conversation, world.jia)
    changed = ("assignee_id", "assigned_at", "reply_due_at", "queued_at", "updated_at")
    assert {k: v for k, v in after.items() if k not in changed} == {k: v for k, v in before.items() if k not in changed}
    # The caller's own records are theirs: only the assignment is added.
    assert _without_ids(_events(world.url)) == [_assigned_event(world, conversation, world.jia, "round_robin")]


# -- rows not to be chosen for ----------------------------------------------------------------


def _not_eligible_rows(world: World) -> dict[str, int]:
    url = world.url
    staff = _round(world, world.sales, MORNING, state="human", via="workbench", last_human_at=MORNING, round_origin="staff")
    return {
        "with the AI": _insert(url, "customer_conversation", conversation_row(world.tenant, world.channel, "60111111111")),
        "a staff round": _insert(url, "customer_conversation", staff),
        "replied from the phone": _insert(
            url, "customer_conversation", _round(world, world.sales, MORNING, state="human", phone_touched=1)
        ),
        "assigned already": _insert(
            url,
            "customer_conversation",
            _round(world, world.sales, MORNING, assignee_id=world.yi, assigned_at=MORNING),
        ),
        "no group yet": _insert(
            url, "customer_conversation", _round(world, None, MORNING, grouping_due_at=MORNING + timedelta(minutes=2))
        ),
        "not there": 999999,
    }


def test_a_row_no_longer_to_be_chosen_for_is_left_as_it_is(world, engine):
    _online(world, world.jia, world.yi)
    rows = _not_eligible_rows(world)
    before = _everything(world.url)
    for name, conversation in rows.items():
        for just_queued in (False, True):
            result = _assign(engine, conversation, just_queued=just_queued)
            assert result == assignment.Selection(conversation, assignment.NOT_ELIGIBLE), name
    assert _everything(world.url) == before


def test_a_tenant_without_settings_is_refused_and_nothing_written(world, engine):
    _online(world, world.jia)
    conversation = _grouping(world)
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    before = _everything(world.url)
    with pytest.raises(assignment.SettingsMissing):
        _assign(engine, conversation)
    assert _everything(world.url) == before


# -- the caller's transaction and the locks ----------------------------------------------------


def test_it_does_not_commit_the_callers_transaction(world, engine):
    _online(world, world.jia)
    conversation = _grouping(world)
    before = _everything(world.url)
    with engine.connect() as connection:
        transaction = connection.begin()
        result = assignment.assign(connection, conversation_id=conversation, now=NOW)
        assert result.outcome == assignment.ASSIGNED
        transaction.rollback()
    assert _everything(world.url) == before


def test_it_reads_the_colleagues_as_committed_not_as_the_callers_snapshot(world, engine):
    conversation = _grouping(world)
    with engine.connect() as connection:
        transaction = connection.begin()
        # The caller's transaction reads first, before 乙 goes online: its snapshot has everyone away.
        presence = connection.exec_driver_sql(
            "SELECT presence FROM workbench_account WHERE id = %s", (world.yi,)
        ).scalar_one()
        assert presence == "away"
        _online(world, world.yi)
        result = assignment.assign(connection, conversation_id=conversation, now=NOW)
        transaction.commit()
    assert result.account_id == world.yi
    _assert_assigned(world, conversation, world.yi)


def test_it_waits_on_the_settings_row_before_locking_the_conversation(world, engine):
    _online(world, world.jia)
    conversation = _grouping(world)
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        thread = threading.Thread(target=lambda: results.append(_assign(engine, conversation)))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        # The conversation's row is not locked yet: another can take it at once.
        other = raw(world.url)
        try:
            other.begin()
            with other.cursor() as cursor:
                cursor.execute("SELECT id FROM customer_conversation WHERE id = %s FOR UPDATE NOWAIT", (conversation,))
            other.rollback()
        finally:
            other.close()
        holder.rollback()
        thread.join(30)
    finally:
        holder.close()
    assert not thread.is_alive()
    assert results == [assignment.Selection(conversation, assignment.ASSIGNED, world.jia, "round_robin")]


# -- when room opens up -----------------------------------------------------------------------------


def test_example_8_the_limit_and_the_queue_in_order(world, engine):
    _online(world, world.jia)
    # Eight of this morning's rounds, filed out of order: the queue goes by when each round began.
    starts = [MORNING + timedelta(minutes=minutes) for minutes in (30, 10, 70, 0, 50, 20, 60, 40)]
    conversations = {since: _queued(world, since=since) for since in starts}
    in_order = [conversations[since] for since in sorted(starts)]
    first_five, last_three = in_order[:5], in_order[5:]
    before = {conversation: _conversation_of(world.url, conversation) for conversation in in_order}

    done = assignment.fill_openings(engine, tenant_id=world.tenant, now=NOW)

    # 甲 full, no one else online: it stops before the sixth.
    assert done == [
        assignment.Selection(conversation, assignment.ASSIGNED, world.jia, "round_robin") for conversation in first_five
    ]
    for conversation in first_five:
        _assert_assigned(world, conversation, world.jia)
    for conversation in last_three:
        assert _conversation_of(world.url, conversation) == before[conversation]
    assert _account_of(world.url, world.jia)["last_auto_assigned_at"] == NOW_MS + 4 * MS

    # 甲 hands one back: the round ends, as W-06's handback would leave the row.
    handed_back = first_five[2]
    _execute(
        world.url,
        "UPDATE customer_conversation SET state = 'ai', via = NULL, since = NULL, last_human_at = NULL,"
        " expires_at = NULL, hold = 0, round_origin = NULL, group_id = NULL, assignee_id = NULL,"
        " assigned_at = NULL, reply_due_at = NULL WHERE id = %s",
        (handed_back,),
    )
    later = NOW + timedelta(minutes=1)
    done = assignment.fill_openings(engine, tenant_id=world.tenant, now=later)

    assert done == [assignment.Selection(last_three[0], assignment.ASSIGNED, world.jia, "round_robin")]
    _assert_assigned(world, last_three[0], world.jia, now=later.replace(microsecond=123000))
    for conversation in last_three[1:]:
        assert _conversation_of(world.url, conversation) == before[conversation]


def test_one_batch_takes_turns_at_one_moment(world, engine):
    _online(world, world.jia, world.yi)
    conversations = [_queued(world, since=MORNING + timedelta(minutes=minutes)) for minutes in range(4)]

    done = assignment.fill_openings(engine, tenant_id=world.tenant, now=NOW)

    assert [selection.account_id for selection in done] == [world.jia, world.yi, world.jia, world.yi]
    assert [selection.conversation_id for selection in done] == conversations
    assert _account_of(world.url, world.jia)["last_auto_assigned_at"] == NOW_MS + 2 * MS
    assert _account_of(world.url, world.yi)["last_auto_assigned_at"] == NOW_MS + 3 * MS
    # Taking turns carries on into the next batch.
    another = _queued(world, since=MORNING + timedelta(minutes=5))
    assert assignment.fill_openings(engine, tenant_id=world.tenant, now=NOW) == [
        assignment.Selection(another, assignment.ASSIGNED, world.jia, "round_robin")
    ]


def test_one_with_no_candidate_stays_and_the_next_is_tried(world, engine):
    _online(world, world.jia)
    # 丙 is away: the after-sales conversation, though the earliest, has no candidate.
    after_sales = _queued(world, world.after_sales, since=MORNING)
    sales = _queued(world, world.sales, since=MORNING + timedelta(minutes=1))
    before = _conversation_of(world.url, after_sales)
    events_before = _events(world.url)

    done = assignment.fill_openings(engine, tenant_id=world.tenant, now=NOW)

    assert done == [
        assignment.Selection(after_sales, assignment.STILL_QUEUED),
        assignment.Selection(sales, assignment.ASSIGNED, world.jia, "round_robin"),
    ]
    assert _conversation_of(world.url, after_sales) == before
    assert _without_ids(_events(world.url))[len(events_before):] == [
        _assigned_event(world, sales, world.jia, "round_robin")
    ]


def test_with_no_one_online_it_stops_at_once_and_writes_nothing(world, engine):
    _queued(world)
    _queued(world, world.after_sales)
    before = _everything(world.url)
    assert assignment.fill_openings(engine, tenant_id=world.tenant, now=NOW) == []
    assert _everything(world.url) == before


def test_only_the_tenants_own_queue_is_filled(world, engine, database):
    _online(world, world.jia)
    other_tenant = _insert(database, "tenant", tenant_row("other-example"))
    _insert(database, "assignment_settings", settings_row(other_tenant))
    mine = _queued(world)
    assert assignment.fill_openings(engine, tenant_id=other_tenant, now=NOW) == []
    assert _conversation_of(world.url, mine)["queued_at"] == MORNING
