"""The daily cleanup against a database (CHAT-TASK-088).

DESIGN_WORKBENCH.md 0.5 sections 3, 7.3 and 12, D-22 and W-16. Every test
here is marked `integration` and starts from an empty database migrated to
head, with three tenants written straight in: the first keeps its records
12 months (the default) and has assignment settings; the second keeps them
1 month and has no settings row; the third keeps them 65535 months, a cutoff
before the year 1, so nothing of its own goes. Each has a WhatsApp channel
and a colleague; the first a group and a supervisor too.

The cleanup runs on the last day of December at 04:00, so the second
tenant's cutoff is the last day of November (no November 31st). Records are
written on both sides of each line: at it, kept; a millisecond before,
deleted. Numbers are plainly examples.

The database is the demo's, as its instance record says, so the tool calls
and the messages are never deleted -- except in the tests of CHAT-TASK-135 at
the end, which write `production` on the record (CHATBOT_ENV left the demo's)
and run on DESIGN_RETENTION.md section 5's day, 2028-02-10 at 04:00. On
production the coexistence sync files go as well (CHAT-TASK-136), under
COEXISTENCE_DIR in the test's temporary directory, and last the config
changes (CHAT-TASK-137).

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.services import audit
from app.tenancy import db as tenancy_db
from app.workbench import media_cleanup, operations, retention
from tests.test_migrations import (
    account_row,
    at_head,
    category_row,
    channel_row,
    conversation_row,
    event_row,
    group_row,
    insert,
    login_attempt_row,
    member_row,
    meta_app_row,
    notice_row,
    outbound_row,
    raw,
    session_row,
    settings_row,
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 31, 4, 0, 0)
DAY = timedelta(days=1)
MS = timedelta(milliseconds=1)
# 90 days and 30 days before NOW.
LOGIN_LINE = datetime(2026, 10, 2, 4, 0, 0)
MONTH_LINE = datetime(2026, 12, 1, 4, 0, 0)
# The first tenant's cutoff, 12 months back; the second's, 1 month back to November's last day.
FIRST_CUTOFF = datetime(2025, 12, 31)
SECOND_CUTOFF = datetime(2026, 11, 30)
# Between the two: past the second tenant's retention, within the first's.
MIDYEAR = datetime(2026, 6, 1, 12, 0, 0)
LONG_AGO = datetime(2000, 1, 1, 12, 0, 0)
YESTERDAY = NOW - DAY
AUDIT_ID = "00000000-0000-4000-8000-000000000088"


@pytest.fixture(autouse=True)
def files(tmp_path, monkeypatch):
    """COEXISTENCE_DIR, in the test's temporary directory; MEDIA_DIR there too, not made: no originals' files."""
    root = tmp_path / "coexistence"
    monkeypatch.setattr(settings, "coexistence_dir", str(root))
    monkeypatch.setattr(settings, "media_dir", str(tmp_path / "media"))
    return root


# The originals' kinds (CHAT-TASK-149) on the demo, and on production.
DEMO_MEDIA = [*retention.DEMO_ONLY, *retention.EVERY_INSTANCE]
PRODUCTION_MEDIA = list(retention.EVERY_INSTANCE)
DEMO_LINE = (
    "the daily cleanup deleted login_attempts 0, sessions 0, read_notices 0, outbound 0, events 0,"
    " unread_notices 0, conversations {conversations}, media_expired 0, media_given_up 0, media_files 0,"
    " and 0 records with the conversations; left for tomorrow: none; failed: none"
)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, given to the cleanup."""
    engine = tenancy_db.engine_from_url(database, feature="the retention tests")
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


def _ids(url, table) -> list[int]:
    return [row["id"] for row in _rows(url, f"SELECT id FROM {table} ORDER BY id")]


def _done_on(url):
    [row] = _rows(url, "SELECT daily_cleanup_on FROM chatbot_instance")
    return row["daily_cleanup_on"]


@dataclass(frozen=True)
class World:
    url: str
    first: int
    second: int
    third: int
    first_channel: int
    second_channel: int
    third_channel: int
    sales: int
    jia: int
    ding: int
    yi: int
    bing: int


@pytest.fixture
def world(database) -> World:
    url = database
    first = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    second = _insert(url, "tenant", tenant_row("second-example", default_handover="workbench", retention_months=1))
    third = _insert(url, "tenant", tenant_row("third-example", default_handover="workbench", retention_months=65535))
    app = _insert(url, "meta_app", meta_app_row())
    first_channel = _insert(url, "channel", channel_row(first, app, "111", assignment_enabled=1))
    second_channel = _insert(url, "channel", channel_row(second, app, "112"))
    third_channel = _insert(url, "channel", channel_row(third, app, "113"))
    sales = _insert(url, "agent_group", group_row(first, "Sales"))
    _insert(url, "assignment_settings", settings_row(first, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(first, "jia"))
    ding = _insert(url, "workbench_account", account_row(first, "ding", role="supervisor"))
    yi = _insert(url, "workbench_account", account_row(second, "yi"))
    bing = _insert(url, "workbench_account", account_row(third, "bing"))
    _insert(url, "agent_group_member", member_row(sales, jia))
    return World(url, first, second, third, first_channel, second_channel, third_channel, sales, jia, ding, yi, bing)


_refs = iter(range(60880000001, 60889999999))


def _conversation(world: World, tenant: int | None = None, **values) -> int:
    """A conversation with the AI on the tenant's channel (the first's unless given), written yesterday unless told."""
    tenant = world.first if tenant is None else tenant
    channel = {world.first: world.first_channel, world.second: world.second_channel, world.third: world.third_channel}
    row = conversation_row(tenant, channel[tenant], str(next(_refs)), **{"updated_at": YESTERDAY, **values})
    return _insert(world.url, "customer_conversation", row)


def _account_of(world: World, tenant: int) -> int:
    return {world.first: world.jia, world.second: world.yi, world.third: world.bing}[tenant]


def _event(world: World, conversation: int, tenant: int | None = None, **values) -> int:
    tenant = world.first if tenant is None else tenant
    return _insert(world.url, "assignment_event", event_row(tenant, conversation, **values))


def _notice(world: World, tenant: int | None = None, **values) -> int:
    tenant = world.first if tenant is None else tenant
    return _insert(world.url, "workbench_notice", notice_row(tenant, _account_of(world, tenant), **values))


_keys = iter(range(1, 1_000_000))


def _outbound(world: World, conversation: int, **values) -> int:
    row = outbound_row(world.first, conversation, world.jia, f"k-{next(_keys)}", **values)
    return _insert(world.url, "agent_outbound", row)


def _old_logins(world: World, count: int) -> list[int]:
    return [
        _insert(world.url, "workbench_login_attempt", login_attempt_row(occurred_at=LONG_AGO))
        for _ in range(count)
    ]


# -- when it is done -----------------------------------------------------------------------------


def test_not_a_minute_before_four_then_at_four_not_again_that_day_and_again_the_next(world, engine):
    [old] = _old_logins(world, 1)

    assert retention.run_daily(engine, now=NOW - timedelta(minutes=1)) is None
    assert _ids(world.url, "workbench_login_attempt") == [old] and _done_on(world.url) is None

    done = retention.run_daily(engine, now=NOW)
    assert done is not None and done.deleted[retention.LOGIN_ATTEMPTS] == 1
    assert _ids(world.url, "workbench_login_attempt") == [] and _done_on(world.url) == NOW.date()

    [again] = _old_logins(world, 1)
    assert retention.run_daily(engine, now=NOW + timedelta(hours=1)) is None
    assert retention.run_daily(engine, now=NOW + timedelta(hours=19, minutes=59)) is None
    assert _ids(world.url, "workbench_login_attempt") == [again]

    assert retention.run_daily(engine, now=NOW + DAY - timedelta(minutes=1)) is None
    assert retention.run_daily(engine, now=NOW + DAY) is not None
    assert _ids(world.url, "workbench_login_attempt") == [] and _done_on(world.url) == (NOW + DAY).date()


def test_two_processes_at_four_at_once_and_only_one_cleans(world, database):
    _old_logins(world, 3)
    engines = [tenancy_db.engine_from_url(database, feature="the retention tests") for _ in range(2)]
    barrier = threading.Barrier(2)
    results, errors = [], []

    def run(engine):
        try:
            barrier.wait(timeout=10)
            results.append(retention.run_daily(engine, now=NOW))
        except Exception as error:  # reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(engine,)) for engine in engines]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    finally:
        for engine in engines:
            engine.dispose()

    assert errors == [] and not any(thread.is_alive() for thread in threads)
    [done] = [result for result in results if result is not None]
    assert len(results) == 2
    assert done.deleted[retention.LOGIN_ATTEMPTS] == 3
    assert _ids(world.url, "workbench_login_attempt") == [] and _done_on(world.url) == NOW.date()


def test_stopped_half_way_it_is_not_done_again_that_day_and_the_rest_goes_the_next(world, engine, monkeypatch):
    [old] = _old_logins(world, 1)
    real_clean = retention.clean

    def stopped(engine, *, now, monotonic):
        raise RuntimeError("the process stopped")

    monkeypatch.setattr(retention, "clean", stopped)
    assert retention.run_daily(engine, now=NOW) is None
    assert _done_on(world.url) == NOW.date()

    monkeypatch.setattr(retention, "clean", real_clean)
    assert retention.run_daily(engine, now=NOW + timedelta(hours=2)) is None
    assert _ids(world.url, "workbench_login_attempt") == [old]

    assert retention.run_daily(engine, now=NOW + DAY) is not None
    assert _ids(world.url, "workbench_login_attempt") == []


# -- what goes: each kind on both sides of its line ------------------------------------------------


def test_each_kind_goes_a_millisecond_before_its_line_and_stays_at_it(world, engine):
    url = world.url
    kept, gone = {}, {}

    def both(table: str, keep: int, drop: int) -> None:
        kept.setdefault(table, []).append(keep)
        gone.setdefault(table, []).append(drop)

    login = "workbench_login_attempt"
    both(
        login,
        _insert(url, login, login_attempt_row(occurred_at=LOGIN_LINE)),
        _insert(url, login, login_attempt_row(occurred_at=LOGIN_LINE - MS)),
    )

    session = "workbench_session"

    def _session(token: str, **values) -> int:
        return _insert(url, session, session_row(world.first, world.jia, token * 64, **values))

    # By the earlier of its expiry and its revocation.
    both(
        session,
        _session("a", created_at=MONTH_LINE - timedelta(hours=12), expires_at=MONTH_LINE),
        _session("b", created_at=MONTH_LINE - timedelta(hours=12), expires_at=MONTH_LINE - MS),
    )
    both(
        session,
        _session("c", created_at=MONTH_LINE - timedelta(hours=1), expires_at=MONTH_LINE + timedelta(hours=11),
                 revoked_at=MONTH_LINE),
        _session("d", created_at=MONTH_LINE - timedelta(hours=1), expires_at=MONTH_LINE + timedelta(hours=11),
                 revoked_at=MONTH_LINE - MS),
    )

    notice = "workbench_notice"
    # Read: by when, however long ago it was written.
    both(notice, _notice(world, created_at=LONG_AGO, read_at=MONTH_LINE), _notice(world, created_at=LONG_AGO,
                                                                                    read_at=MONTH_LINE - MS))
    # Not read: by the tenant's retention, each its own.
    both(notice, _notice(world, created_at=FIRST_CUTOFF), _notice(world, created_at=FIRST_CUTOFF - MS))
    both(
        notice,
        _notice(world, world.second, created_at=SECOND_CUTOFF),
        _notice(world, world.second, created_at=SECOND_CUTOFF - MS),
    )
    both(notice, _notice(world, created_at=MIDYEAR), _notice(world, world.second, created_at=MIDYEAR))
    kept[notice].append(_notice(world, world.third, created_at=LONG_AGO))

    holder = _conversation(world)
    second_holder = _conversation(world, world.second)
    third_holder = _conversation(world, world.third)

    outbound = "agent_outbound"
    # Whatever its status.
    for status, body in (("pending", "Hi"), ("sent", None), ("failed", "Hi"), ("unknown", "Hi")):
        both(
            outbound,
            _outbound(world, holder, status=status, body=body, created_at=MONTH_LINE),
            _outbound(world, holder, status=status, body=body, created_at=MONTH_LINE - MS),
        )

    event = "assignment_event"
    both(event, _event(world, holder, created_at=FIRST_CUTOFF), _event(world, holder, created_at=FIRST_CUTOFF - MS))
    both(
        event,
        _event(world, second_holder, world.second, created_at=SECOND_CUTOFF),
        _event(world, second_holder, world.second, created_at=SECOND_CUTOFF - MS),
    )
    both(event, _event(world, holder, created_at=MIDYEAR), _event(world, second_holder, world.second,
                                                                     created_at=MIDYEAR))
    kept[event].append(_event(world, third_holder, world.third, created_at=LONG_AGO))

    report = retention.clean(engine, now=NOW)

    for table in kept:
        assert _ids(url, table) == sorted(kept[table]), table
    assert report.deleted == {
        retention.LOGIN_ATTEMPTS: 1,
        retention.SESSIONS: 2,
        retention.READ_NOTICES: 1,
        retention.OUTBOUND: 4,
        retention.EVENTS: 3,
        retention.UNREAD_NOTICES: 3,
        retention.CONVERSATIONS: 0,
        **dict.fromkeys(DEMO_MEDIA, 0),
    }
    assert report.unfinished == [] and report.failed == {} and report.attached == 0
    assert _ids(url, "customer_conversation") == [holder, second_holder, third_holder]


def test_the_month_end_and_a_cutoff_before_the_year_1(world, engine):
    """The second tenant on March 31st: February's last day. The third's 65535 months: nothing of its own."""
    march = datetime(2027, 3, 31, 4, 0, 0)
    february = datetime(2027, 2, 28)
    kept_second = _conversation(world, world.second, updated_at=february)
    gone_second = _conversation(world, world.second, updated_at=february - MS)
    kept_third = _conversation(world, world.third, updated_at=LONG_AGO)
    kept_event = _event(world, kept_third, world.third, created_at=LONG_AGO)
    kept_notice = _notice(world, world.third, created_at=LONG_AGO)

    report = retention.clean(engine, now=march)

    assert report.deleted[retention.CONVERSATIONS] == 1
    remaining = _ids(world.url, "customer_conversation")
    assert kept_second in remaining and kept_third in remaining and gone_second not in remaining
    assert _ids(world.url, "assignment_event") == [kept_event]
    assert _ids(world.url, "workbench_notice") == [kept_notice]


# -- the conversations' rows ------------------------------------------------------------------------


def test_the_conversations_rows_that_go_and_those_that_stay(world, engine):
    url = world.url
    # With the AI, no message: by `updated_at` alone.
    by_updated = _conversation(world, updated_at=FIRST_CUTOFF - MS)
    updated_at_the_line = _conversation(world, updated_at=FIRST_CUTOFF)
    # With a message: both before the line.
    both_before = _conversation(world, updated_at=FIRST_CUTOFF - MS, last_message_at=FIRST_CUTOFF - MS)
    message_at_the_line = _conversation(world, updated_at=FIRST_CUTOFF - MS, last_message_at=FIRST_CUTOFF)
    # No message for years, but claimed and handed back yesterday: kept, with yesterday's records.
    handed_back = _conversation(world, updated_at=YESTERDAY, last_message_at=LONG_AGO)
    handed_back_events = [
        _event(world, handed_back, kind="round_started", actor_kind="agent", actor_account_id=world.jia,
               created_at=YESTERDAY - timedelta(hours=1)),
        _event(world, handed_back, kind="round_ended", actor_kind="agent", actor_account_id=world.jia,
               created_at=YESTERDAY),
    ]
    # A round lapsed long ago that nobody ended: kept, and so is its round's record; the round before's goes.
    in_a_round = _conversation(
        world,
        state="human",
        via="workbench",
        since=LONG_AGO,
        last_human_at=LONG_AGO,
        expires_at=LONG_AGO + DAY,
        round_no=2,
        updated_at=LONG_AGO,
        last_message_at=LONG_AGO,
    )
    this_round = _event(world, in_a_round, round_no=2, created_at=LONG_AGO)
    round_before = _event(world, in_a_round, round_no=1, created_at=LONG_AGO - DAY)
    # The second tenant has no settings row: cleaned all the same.
    second_gone = _conversation(world, world.second, updated_at=SECOND_CUTOFF - MS)
    second_kept = _conversation(world, world.second, updated_at=SECOND_CUTOFF)
    # Gone with what points at it, however new; another conversation's of the same, untouched.
    with_records = _conversation(world, updated_at=LONG_AGO)
    other = _conversation(world)
    for conversation in (with_records, other):
        _event(world, conversation, created_at=YESTERDAY)
        _notice(world, customer_conversation_id=conversation, created_at=YESTERDAY)
        _notice(world, world.first, customer_conversation_id=conversation, created_at=YESTERDAY, read_at=YESTERDAY)
        _outbound(world, conversation, created_at=YESTERDAY)
    others_records = {
        table: _rows(url, f"SELECT * FROM {table} WHERE customer_conversation_id = %s ORDER BY id", (other,))
        for table in ("assignment_event", "workbench_notice", "agent_outbound")
    }

    report = retention.clean(engine, now=NOW)

    assert _ids(url, "customer_conversation") == sorted(
        [updated_at_the_line, message_at_the_line, handed_back, in_a_round, second_kept, other]
    )
    assert report.deleted[retention.CONVERSATIONS] == 4
    # One record, two notices, one reply of `with_records`'s.
    assert report.attached == 4
    assert report.deleted[retention.EVENTS] == 1
    events = _ids(url, "assignment_event")
    assert this_round in events and round_before not in events
    assert set(handed_back_events) <= set(events)
    for table, rows in others_records.items():
        assert _rows(url, f"SELECT * FROM {table} WHERE customer_conversation_id = %s ORDER BY id", (other,)) == rows
    for table in ("assignment_event", "workbench_notice", "agent_outbound"):
        assert _rows(url, f"SELECT id FROM {table} WHERE customer_conversation_id = %s", (with_records,)) == []
    assert report.failed == {} and report.failed_conversations == []
    for gone in (by_updated, both_before, second_gone, with_records):
        assert gone not in _ids(url, "customer_conversation")


def test_a_message_or_a_round_between_the_read_and_the_lock_keeps_the_row(world, engine, monkeypatch):
    message_came = _conversation(world, updated_at=LONG_AGO)
    round_began = _conversation(world, updated_at=LONG_AGO, last_message_at=LONG_AGO)
    second_message = _conversation(world, world.second, updated_at=LONG_AGO)
    moments = (NOW, NOW, NOW + DAY)
    changes = {
        message_came: ("UPDATE customer_conversation SET last_message_at = %s, updated_at = %s WHERE id = %s",
                       (NOW, NOW, message_came)),
        # Begun with `updated_at` as it was: the state alone keeps it.
        round_began: ("UPDATE customer_conversation SET state = 'requested', via = 'customer', since = %s,"
                      " expires_at = %s, round_no = 1 WHERE id = %s", moments[1:] + (round_began,)),
        second_message: ("UPDATE customer_conversation SET last_message_at = %s, updated_at = %s WHERE id = %s",
                         (NOW, NOW, second_message)),
    }
    real_lock = operations.lock
    changed = []

    def lock(connection, **kwargs):
        # After the plain read picked the rows, before anything of this transaction's is locked.
        for conversation in kwargs["conversation_ids"]:
            if conversation in changes:
                _execute(world.url, *changes.pop(conversation))
                changed.append(conversation)
        return real_lock(connection, **kwargs)

    monkeypatch.setattr(operations, "lock", lock)

    report = retention.clean(engine, now=NOW)

    assert sorted(changed) == sorted([message_came, round_began, second_message])
    assert _ids(world.url, "customer_conversation") == sorted([message_came, round_began, second_message])
    assert report.deleted[retention.CONVERSATIONS] == 0 and report.failed_conversations == []


# -- the rows pushed to the CRM (CHAT-TASK-101, DESIGN_CRM_LINK section 15 rule 5) ------------------------


def test_a_row_pushed_to_the_crm_is_kept_past_its_retention_and_one_not_pushed_goes(world, engine):
    pushed = _conversation(world, updated_at=LONG_AGO, last_message_at=LONG_AGO, crm_pushed=1)
    second_pushed = _conversation(world, world.second, updated_at=LONG_AGO, crm_pushed=1)
    not_pushed = _conversation(world, updated_at=LONG_AGO, last_message_at=LONG_AGO)
    second_not_pushed = _conversation(world, world.second, updated_at=LONG_AGO)

    report = retention.clean(engine, now=NOW)

    remaining = _ids(world.url, "customer_conversation")
    assert remaining == sorted([pushed, second_pushed])
    assert not_pushed not in remaining and second_not_pushed not in remaining
    assert report.deleted[retention.CONVERSATIONS] == 2
    assert report.failed_conversations == [] and report.unfinished == []
    [row] = _rows(world.url, "SELECT crm_pushed FROM customer_conversation WHERE id = %s", (pushed,))
    assert row["crm_pushed"] == 1


def test_a_row_marked_pushed_between_the_read_and_the_lock_is_kept(world, engine, monkeypatch):
    marked = _conversation(world, updated_at=LONG_AGO)
    second_marked = _conversation(world, world.second, updated_at=LONG_AGO)
    gone = _conversation(world, updated_at=LONG_AGO)
    real_lock = operations.lock
    changed = []

    def lock(connection, **kwargs):
        # After the plain read picked the rows, before anything of this transaction's is locked.
        for conversation in kwargs["conversation_ids"]:
            if conversation in (marked, second_marked) and conversation not in changed:
                # As `mark_pushed` writes it: the mark alone, `updated_at` as it was.
                _execute(world.url, "UPDATE customer_conversation SET crm_pushed = 1 WHERE id = %s", (conversation,))
                changed.append(conversation)
        return real_lock(connection, **kwargs)

    monkeypatch.setattr(operations, "lock", lock)

    report = retention.clean(engine, now=NOW)

    # The second tenant has no settings row: it is locked the other way, and checked again all the same.
    assert sorted(changed) == sorted([marked, second_marked])
    assert _ids(world.url, "customer_conversation") == sorted([marked, second_marked])
    assert report.deleted[retention.CONVERSATIONS] == 1 and report.failed_conversations == []
    assert gone not in _ids(world.url, "customer_conversation")


def test_the_due_records_of_a_pushed_conversation_go_and_the_row_stays(world, engine):
    url = world.url
    pushed = _conversation(world, updated_at=LONG_AGO, last_message_at=LONG_AGO, crm_pushed=1)
    # Each a millisecond before its line, and one at it.
    _event(world, pushed, created_at=FIRST_CUTOFF - MS)
    new_event = _event(world, pushed, created_at=FIRST_CUTOFF)
    _notice(world, customer_conversation_id=pushed, created_at=FIRST_CUTOFF - MS)
    new_notice = _notice(world, customer_conversation_id=pushed, created_at=FIRST_CUTOFF)
    _notice(world, customer_conversation_id=pushed, created_at=LONG_AGO, read_at=MONTH_LINE - MS)
    _outbound(world, pushed, created_at=MONTH_LINE - MS)
    new_outbound = _outbound(world, pushed, created_at=MONTH_LINE)

    report = retention.clean(engine, now=NOW)

    assert _ids(url, "customer_conversation") == [pushed]
    assert _ids(url, "assignment_event") == [new_event]
    assert _ids(url, "workbench_notice") == [new_notice]
    assert _ids(url, "agent_outbound") == [new_outbound]
    assert report.deleted[retention.EVENTS] == 1
    assert report.deleted[retention.UNREAD_NOTICES] == 1
    assert report.deleted[retention.READ_NOTICES] == 1
    assert report.deleted[retention.OUTBOUND] == 1
    assert report.deleted[retention.CONVERSATIONS] == 0 and report.attached == 0


def test_pushed_rows_past_a_days_rows_do_not_hold_up_those_not_pushed(world, engine, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "SEGMENTS", 3)
    # The smallest ids, more of them than a batch and than a day's rows: pushed.
    pushed = [_conversation(world, updated_at=LONG_AGO, crm_pushed=1) for _ in range(7)]
    not_pushed = [_conversation(world, updated_at=LONG_AGO) for _ in range(3)]

    report = retention.clean(engine, now=NOW)

    assert report.deleted[retention.CONVERSATIONS] == 3
    assert report.unfinished == [] and report.failed_conversations == []
    assert _ids(world.url, "customer_conversation") == pushed
    assert not set(not_pushed) & set(_ids(world.url, "customer_conversation"))


# -- the ceilings ---------------------------------------------------------------------------------------


def test_past_a_days_batches_and_rows_the_rest_go_the_next_day(world, engine, monkeypatch, caplog):
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "BATCHES", 2)
    monkeypatch.setattr(retention, "SEGMENTS", 3)
    logins = _old_logins(world, 5)
    conversations = [_conversation(world, updated_at=LONG_AGO) for _ in range(4)]

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        first = retention.run_daily(engine, now=NOW)

    assert first.deleted[retention.LOGIN_ATTEMPTS] == 4 and first.deleted[retention.CONVERSATIONS] == 3
    assert first.unfinished == [retention.LOGIN_ATTEMPTS, retention.CONVERSATIONS]
    assert _ids(world.url, "workbench_login_attempt") == logins[4:]
    assert _ids(world.url, "customer_conversation") == conversations[3:]
    [line] = [record.getMessage() for record in caplog.records if record.name == retention.__name__]
    assert "left for tomorrow: login_attempts, conversations;" in line

    second = retention.run_daily(engine, now=NOW + DAY)

    assert second.deleted[retention.LOGIN_ATTEMPTS] == 1 and second.deleted[retention.CONVERSATIONS] == 1
    assert second.unfinished == []
    assert _ids(world.url, "workbench_login_attempt") == [] and _ids(world.url, "customer_conversation") == []


def test_past_30_seconds_it_stops_and_the_rest_go_the_next_day(world, engine, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 2)
    logins = _old_logins(world, 5)
    conversation = _conversation(world, updated_at=LONG_AGO)
    # The deadline, then before the first and the second batch: then 30 seconds have gone.
    moments = iter([0.0, 0.0, 0.0])

    report = retention.clean(engine, now=NOW, monotonic=lambda: next(moments, retention.SECONDS))

    assert report.out_of_time and report.unfinished == [*retention.KINDS, *DEMO_MEDIA]
    assert report.deleted[retention.LOGIN_ATTEMPTS] == 4
    assert _ids(world.url, "workbench_login_attempt") == logins[4:]
    assert _ids(world.url, "customer_conversation") == [conversation]

    report = retention.clean(engine, now=NOW + DAY)

    assert not report.out_of_time and report.unfinished == []
    assert _ids(world.url, "workbench_login_attempt") == [] and _ids(world.url, "customer_conversation") == []


# -- what fails ---------------------------------------------------------------------------------------


def test_a_kind_or_a_row_that_fails_is_one_line_and_the_rest_are_done(world, engine, monkeypatch, caplog):
    [login] = _old_logins(world, 1)
    session = _insert(
        world.url, "workbench_session",
        session_row(world.first, world.jia, created_at=LONG_AGO, expires_at=LONG_AGO + DAY),
    )
    failing = _conversation(world, updated_at=LONG_AGO)
    gone = _conversation(world, updated_at=LONG_AGO)
    [failing_ref] = [row["customer_ref"] for row in _rows(
        world.url, "SELECT customer_ref FROM customer_conversation WHERE id = %s", (failing,)
    )]
    real_delete = retention._delete_conversation

    def delete(connection, *, conversation_id, tenant_id, cutoff):
        if conversation_id == failing:
            raise RuntimeError(f"conversation of {failing_ref} broke")
        return real_delete(connection, conversation_id=conversation_id, tenant_id=tenant_id, cutoff=cutoff)

    monkeypatch.setattr(retention, "_delete_conversation", delete)
    _execute(world.url, "RENAME TABLE workbench_session TO workbench_session_away")
    try:
        with caplog.at_level(logging.INFO, logger=retention.__name__):
            report = retention.run_daily(engine, now=NOW)
    finally:
        _execute(world.url, "RENAME TABLE workbench_session_away TO workbench_session")

    assert set(report.failed) == {retention.SESSIONS}
    assert report.failed_conversations == [failing]
    assert login not in _ids(world.url, "workbench_login_attempt")
    assert _ids(world.url, "workbench_session") == [session]
    assert _ids(world.url, "customer_conversation") == [failing]
    assert gone not in _ids(world.url, "customer_conversation")
    lines = [(record.levelno, record.getMessage()) for record in caplog.records if record.name == retention.__name__]
    assert [level for level, _ in lines] == [logging.ERROR, logging.ERROR, logging.WARNING]
    assert "sessions" in lines[0][1] and str(failing) in lines[1][1] and "RuntimeError" in lines[1][1]
    assert all(failing_ref not in message for _, message in lines)


# -- what is never deleted, and the log ---------------------------------------------------------------

_NEVER = (
    ("chat_messages", "id"),
    ("tool_calls", "id"),
    ("model_usage", "id"),
    ("config_change", "id"),
    ("tenant", "id"),
    ("channel", "id"),
    ("workbench_account", "id"),
    ("agent_group", "id"),
    ("agent_group_member", "group_id, account_id"),
    ("conversation_category", "id"),
    ("assignment_settings", "tenant_id"),
    ("channel_template", "id"),
)


def _never(url) -> dict:
    return {table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}") for table, key in _NEVER}


def test_the_conversation_records_and_the_settings_are_kept_to_the_row_and_the_log_names_no_customer(
    world, engine, caplog
):
    url = world.url
    refs = []
    for tenant in (world.first, world.second):
        conversation = _conversation(world, tenant, updated_at=LONG_AGO, last_message_at=LONG_AGO)
        [row] = _rows(url, "SELECT channel_id, customer_ref FROM customer_conversation WHERE id = %s", (conversation,))
        refs.append(row["customer_ref"])
        _insert(url, "chat_messages", {
            "conversation_id": AUDIT_ID,
            "key_id": row["customer_ref"],
            "channel": "whatsapp",
            "bot_id": "retail",
            "role": "user",
            "content": "Hello",
            "source": "text",
            "created_at": LONG_AGO,
            "tenant_id": tenant,
            "channel_id": row["channel_id"],
            "customer_ref": row["customer_ref"],
            "agent_account_id": None,
        })
        _event(world, conversation, tenant, created_at=LONG_AGO)
    _insert(url, "config_change", {
        "tenant_id": world.first,
        "actor": "kelvin",
        "action": "tenant.set_retention_months",
        "target_type": "tenant",
        "target_id": world.first,
        "changes": json.dumps({"retention_months": {"from": 24, "to": 12}}),
        "created_at": LONG_AGO,
    })
    _insert(url, "conversation_category", category_row(world.first, world.sales))
    _insert(url, "channel_template", template_row(world.first_channel))
    _execute(url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (LONG_AGO, world.ding))
    _execute(url, "UPDATE agent_group SET deleted_at = %s WHERE id = %s", (LONG_AGO, world.sales))
    before = _never(url)

    with caplog.at_level(logging.DEBUG, logger=retention.__name__):
        report = retention.run_daily(engine, now=NOW)

    assert report.deleted[retention.CONVERSATIONS] == 2
    assert _never(url) == before
    assert len(before["chat_messages"]) == 2
    messages = [record.getMessage() for record in caplog.records]
    assert messages and all(ref not in message for ref in refs for message in messages)


# -- the tool calls and the messages on production (CHAT-TASK-135, DESIGN_RETENTION.md 1.0) ----------------

PROD_NOW = datetime(2028, 2, 10, 4, 0, 0)
# 12 months back, the first tenant's and the default's; 1 month, the second's; 6 months, example 8's.
PROD_CUTOFF = datetime(2027, 2, 10)
SECOND_PROD_CUTOFF = datetime(2028, 1, 10)
SIX_MONTHS_CUTOFF = datetime(2027, 8, 10)
LAST_YEAR = datetime(2027, 1, 20, 9, 0, 0)
BODY = "the body of a message, never logged"
_tool_uses = iter(range(1, 1_000_000))


@pytest.fixture
def production(world, monkeypatch) -> World:
    """The world on the production instance by its own record; CHATBOT_ENV still says the demo."""
    _execute(world.url, "UPDATE chatbot_instance SET env = 'production'")
    monkeypatch.setenv(tenancy_db.ENV_VAR, "demo")
    return world


def _audit_row(world: World, tenant: int | None, created_at: datetime, values: dict) -> dict:
    """An audit row of a customer of their own on the tenant's channel, unless `values` say otherwise."""
    channel = {world.first: world.first_channel, world.second: world.second_channel, world.third: world.third_channel}
    ref = str(next(_refs))
    row = {
        "conversation_id": AUDIT_ID,
        "key_id": ref,
        "created_at": created_at,
        "tenant_id": tenant,
        "channel_id": channel.get(tenant),
        "customer_ref": ref,
    }
    return {**row, **values}


def _message_row(world: World, tenant: int | None, created_at: datetime, **values) -> dict:
    row = {"channel": "whatsapp", "bot_id": "retail", "role": "user", "content": BODY, "source": "text"}
    return {**row, **_audit_row(world, tenant, created_at, values)}


def _tool_call_row(world: World, tenant: int | None, created_at: datetime, **values) -> dict:
    row = {
        "tool": "find_product",
        "tool_use_id": f"toolu_{next(_tool_uses)}",
        "input": json.dumps({"query": BODY}),
        "output": BODY,
        "duration_ms": 12,
        "status": "ok",
    }
    return {**row, **_audit_row(world, tenant, created_at, values)}


def _message(world: World, tenant: int | None, created_at: datetime, **values) -> int:
    return _insert(world.url, "chat_messages", _message_row(world, tenant, created_at, **values))


def _tool_call(world: World, tenant: int | None, created_at: datetime, **values) -> int:
    return _insert(world.url, "tool_calls", _tool_call_row(world, tenant, created_at, **values))


def _usage(world: World, tenant: int | None, created_at: datetime, **values) -> int:
    row = {"bot_id": "retail", "model": "claude-sonnet-5-5", "input_tokens": 100, "output_tokens": 20,
           "cost_myr": "0.012345"}
    return _insert(world.url, "model_usage", {**row, **_audit_row(world, tenant, created_at, values)})


def _customer(world: World, conversation: int) -> dict:
    """The `key_id` and `customer_ref` of a conversation's customer, for records of theirs on its channel."""
    [row] = _rows(world.url, "SELECT customer_ref FROM customer_conversation WHERE id = %s", (conversation,))
    return {"key_id": row["customer_ref"], "customer_ref": row["customer_ref"]}


def _lines(caplog) -> list[tuple[int, str]]:
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == retention.__name__]


def test_example_1_a_second_before_the_line_goes_and_at_it_stays(production, engine):
    world = production
    _message(world, world.first, PROD_CUTOFF - timedelta(seconds=1))
    kept = _message(world, world.first, PROD_CUTOFF)
    _tool_call(world, world.first, PROD_CUTOFF - MS)
    kept_call = _tool_call(world, world.first, PROD_CUTOFF)

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == [kept] and _ids(world.url, "tool_calls") == [kept_call]
    assert report.deleted[retention.MESSAGES] == 1 and report.deleted[retention.TOOL_CALLS] == 1
    assert report.unfinished == [] and report.failed == {}


def test_example_2_last_years_message_goes_yesterdays_and_the_row_stay(production, engine):
    world = production
    # On the workbench's channel: yesterday's message moved the row.
    yi = _conversation(world, updated_at=PROD_NOW - DAY, last_message_at=PROD_NOW - DAY)
    _message(world, world.first, LAST_YEAR, **_customer(world, yi))
    yesterday = _message(world, world.first, PROD_NOW - DAY, **_customer(world, yi))
    # Handed over by the app: a message does not move the row, so 7 takes it as before; yesterday's message stays.
    by_the_app = _conversation(world, updated_at=LAST_YEAR)
    _message(world, world.first, LAST_YEAR, **_customer(world, by_the_app))
    app_yesterday = _message(world, world.first, PROD_NOW - DAY, **_customer(world, by_the_app))

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == [yesterday, app_yesterday]
    assert _ids(world.url, "customer_conversation") == [yi]
    assert report.deleted[retention.MESSAGES] == 2 and report.deleted[retention.CONVERSATIONS] == 1


def test_example_3_due_messages_and_tool_calls_all_go_and_7_takes_the_row(production, engine):
    world = production
    bing = _conversation(world, updated_at=datetime(2026, 12, 1), last_message_at=datetime(2026, 12, 1))
    for at in (datetime(2026, 11, 30, 10, 0), datetime(2026, 12, 1)):
        _message(world, world.first, at, **_customer(world, bing))
        _tool_call(world, world.first, at, **_customer(world, bing))

    report = retention.clean(engine, now=PROD_NOW)

    for table in ("chat_messages", "tool_calls", "customer_conversation"):
        assert _ids(world.url, table) == [], table
    assert report.deleted[retention.MESSAGES] == 2 and report.deleted[retention.TOOL_CALLS] == 2
    assert report.deleted[retention.CONVERSATIONS] == 1


def test_example_4_the_usage_stays_to_the_row_and_the_log_names_no_customer_nor_body(production, engine, caplog):
    world = production
    ding = _conversation(world, updated_at=PROD_NOW - DAY)
    customer = _customer(world, ding)
    for at in (LONG_AGO, datetime(2026, 5, 1), PROD_CUTOFF - MS):
        _usage(world, world.first, at, **customer)
    _usage(world, None, LONG_AGO)
    _message(world, world.first, LONG_AGO, **customer)
    _tool_call(world, world.first, LONG_AGO, **customer)
    # One pushed to the CRM, so the line of error is written too.
    wu = _conversation(world, updated_at=PROD_NOW - DAY, crm_pushed=1)
    pushed = _customer(world, wu)
    _message(world, world.first, LONG_AGO, **pushed)
    refs = [customer["customer_ref"], pushed["customer_ref"]]
    before = _rows(world.url, "SELECT * FROM model_usage ORDER BY id")

    with caplog.at_level(logging.DEBUG, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _rows(world.url, "SELECT * FROM model_usage ORDER BY id") == before and len(before) == 4
    assert report.deleted[retention.MESSAGES] == 1 and report.deleted[retention.TOOL_CALLS] == 1
    assert [level for level, _ in _lines(caplog)] == [logging.ERROR, logging.INFO]
    messages = [record.getMessage() for record in caplog.records]
    assert all(ref not in message for ref in refs for message in messages)
    assert all(BODY not in message for message in messages)


def test_example_5_on_the_demo_the_audit_tables_stay_to_the_row_and_the_line_is_as_before(world, engine, caplog):
    for tenant in (world.first, world.second, None):
        _message(world, tenant, LONG_AGO)
        _tool_call(world, tenant, LONG_AGO)
        _usage(world, tenant, LONG_AGO)
    _conversation(world, updated_at=LONG_AGO)
    tables = ("chat_messages", "tool_calls", "model_usage")
    before = {table: _rows(world.url, f"SELECT * FROM {table} ORDER BY id") for table in tables}

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert {table: _rows(world.url, f"SELECT * FROM {table} ORDER BY id") for table in tables} == before
    assert all(len(rows) == 3 for rows in before.values())
    assert list(report.deleted) == [*retention.KINDS, *DEMO_MEDIA]
    assert _lines(caplog) == [(logging.INFO, DEMO_LINE.format(conversations=1))]


def test_the_instance_is_the_one_its_database_records_not_the_environments(world, engine, monkeypatch):
    message = _message(world, world.first, LONG_AGO)
    call = _tool_call(world, world.first, LONG_AGO)
    monkeypatch.setenv(tenancy_db.ENV_VAR, "production")

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == [message] and _ids(world.url, "tool_calls") == [call]
    assert list(report.deleted) == [*retention.KINDS, *DEMO_MEDIA]

    _execute(world.url, "UPDATE chatbot_instance SET env = 'production'")
    monkeypatch.setenv(tenancy_db.ENV_VAR, "demo")

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == [] and _ids(world.url, "tool_calls") == []
    assert report.deleted[retention.MESSAGES] == 1 and report.deleted[retention.TOOL_CALLS] == 1


def test_example_6_claimed_then_the_instance_record_not_read_and_the_seven_alone_done(
    production, engine, files, monkeypatch, caplog
):
    world = production
    _old_logins(world, 1)
    message = _message(world, world.first, LONG_AGO)
    call = _tool_call(world, world.first, LONG_AGO)
    old_file = _put(files, retention.PRODUCTION, str(world.first_channel), OLD_FILE)

    def broken(connection):
        raise RuntimeError("the instance record broke")

    monkeypatch.setattr(tenancy_db, "recorded_env", broken)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _done_on(world.url) == PROD_NOW.date()
    assert _ids(world.url, "workbench_login_attempt") == [] and report.deleted[retention.LOGIN_ATTEMPTS] == 1
    assert _ids(world.url, "chat_messages") == [message] and _ids(world.url, "tool_calls") == [call]
    assert old_file.exists()
    assert report.failed == dict.fromkeys([*retention.PRODUCTION_ONLY, *retention.DEMO_ONLY], "RuntimeError")
    lines = _lines(caplog)
    assert [level for level, _ in lines] == [logging.ERROR, logging.WARNING]
    assert "instance record" in lines[0][1]
    assert "failed: tool_calls (RuntimeError), messages (RuntimeError)" in lines[1][1]


def test_example_7_a_pushed_conversations_messages_stay_with_a_line_and_its_tool_calls_go(
    production, engine, caplog
):
    world = production
    wu = _conversation(world, updated_at=PROD_NOW - DAY, crm_pushed=1)
    customer = _customer(world, wu)
    kept = [_message(world, world.first, at, **customer) for at in (LONG_AGO, PROD_CUTOFF - MS, PROD_CUTOFF)]
    _tool_call(world, world.first, LONG_AGO, **customer)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == kept and _ids(world.url, "tool_calls") == []
    assert report.deleted[retention.MESSAGES] == 0 and report.deleted[retention.TOOL_CALLS] == 1
    assert report.failed == {} and report.unfinished == []
    lines = _lines(caplog)
    assert [level for level, _ in lines] == [logging.ERROR, logging.INFO]
    # The two due, not the one at the line.
    assert "kept 2 due messages" in lines[0][1] and "section 6" in lines[0][1]
    assert all(customer["customer_ref"] not in message for _, message in lines)


def test_example_8_a_tenant_kept_6_months_goes_by_its_own_line(production, engine):
    world = production
    [app] = [row["id"] for row in _rows(world.url, "SELECT id FROM meta_app")]
    fourth = _insert(
        world.url, "tenant", tenant_row("fourth-example", default_handover="workbench", retention_months=6)
    )
    channel = _insert(world.url, "channel", channel_row(fourth, app, "114"))
    between = datetime(2027, 5, 1, 12, 0, 0)
    for at in (SIX_MONTHS_CUTOFF - MS, between):
        _message(world, fourth, at, channel_id=channel)
        _tool_call(world, fourth, at, channel_id=channel)
    _message(world, world.first, PROD_CUTOFF - MS)
    _message(world, world.second, SECOND_PROD_CUTOFF - MS)
    kept = [
        _message(world, fourth, SIX_MONTHS_CUTOFF, channel_id=channel),
        _message(world, world.first, between),
        _message(world, world.second, SECOND_PROD_CUTOFF),
    ]
    kept_call = _tool_call(world, fourth, SIX_MONTHS_CUTOFF, channel_id=channel)

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == kept and _ids(world.url, "tool_calls") == [kept_call]
    assert report.deleted[retention.MESSAGES] == 4 and report.deleted[retention.TOOL_CALLS] == 2


def test_a_row_without_a_tenant_goes_at_12_months_and_a_tenant_past_the_year_1_keeps_all(production, engine):
    world = production
    _message(world, None, PROD_CUTOFF - MS, channel_id=None)
    _tool_call(world, None, PROD_CUTOFF - MS, channel_id=None)
    kept = [_message(world, None, PROD_CUTOFF, channel_id=None), _message(world, world.third, LONG_AGO)]
    kept_calls = [_tool_call(world, None, PROD_CUTOFF, channel_id=None), _tool_call(world, world.third, LONG_AGO)]

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == kept and _ids(world.url, "tool_calls") == kept_calls
    assert report.deleted[retention.MESSAGES] == 1 and report.deleted[retention.TOOL_CALLS] == 1


def test_with_every_tenant_kept_longer_a_row_without_one_still_goes_at_12_months(production, engine):
    world = production
    _execute(world.url, "UPDATE tenant SET retention_months = 24 WHERE id IN (%s, %s)", (world.first, world.second))
    _message(world, None, PROD_CUTOFF - MS)
    _tool_call(world, None, PROD_CUTOFF - MS)
    # 24 months: 2026-02-10.
    _message(world, world.first, datetime(2026, 2, 10) - MS)
    kept = [_message(world, world.first, PROD_CUTOFF - MS), _message(world, world.second, datetime(2026, 2, 10))]

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == kept and _ids(world.url, "tool_calls") == []
    assert report.deleted[retention.MESSAGES] == 2 and report.deleted[retention.TOOL_CALLS] == 1


def test_the_tenants_retention_not_read_deletes_neither_not_even_without_a_tenant(production, engine, monkeypatch):
    world = production
    _old_logins(world, 1)
    messages = [_message(world, world.first, LONG_AGO), _message(world, None, LONG_AGO)]
    calls = [_tool_call(world, world.first, LONG_AGO), _tool_call(world, None, LONG_AGO)]

    def no_retention(engine, today):
        raise RuntimeError("the tenants broke")

    monkeypatch.setattr(retention, "_retention", no_retention)

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == messages and _ids(world.url, "tool_calls") == calls
    assert _ids(world.url, "workbench_login_attempt") == []
    assert report.failed == dict.fromkeys(retention.BY_TENANT + retention.PRODUCTION_ONLY, "RuntimeError")


def test_messages_of_web_chat_without_a_channel_a_customer_or_a_row_go_as_not_pushed(production, engine):
    world = production
    not_pushed = _conversation(world, updated_at=PROD_NOW - DAY)
    pushed = _conversation(world, updated_at=PROD_NOW - DAY, crm_pushed=1)
    gone = [
        _message(world, world.first, LONG_AGO, channel="web", channel_id=None),
        _message(world, world.second, LONG_AGO, channel="web", channel_id=None),
        _message(world, world.first, LONG_AGO, channel_id=None),
        _message(world, world.first, LONG_AGO, customer_ref=None),
        # A customer without a conversation's row.
        _message(world, world.first, LONG_AGO),
        _message(world, world.first, LONG_AGO, **_customer(world, not_pushed)),
        # The pushed one's customer, but on no channel: no row is found.
        _message(world, world.first, LONG_AGO, channel_id=None, **_customer(world, pushed)),
    ]
    kept = _message(world, world.first, LONG_AGO, **_customer(world, pushed))

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == [kept]
    assert report.deleted[retention.MESSAGES] == len(gone)


# The web chat's messages, kept for good (CHAT-TASK-160, DESIGN_WEB_CHAT.md K-3).


def test_the_web_chats_messages_stay_past_their_retention_and_whatsapps_and_webs_go(production, engine):
    world = production
    kept = [
        _message(world, world.first, LONG_AGO, channel=audit.WEBCHAT),
        _message(world, world.second, SECOND_PROD_CUTOFF - MS, channel=audit.WEBCHAT),
        _message(world, None, LONG_AGO, channel=audit.WEBCHAT, channel_id=None),
        _message(world, world.first, PROD_CUTOFF),
    ]
    gone = [
        _message(world, world.first, LONG_AGO),
        _message(world, world.first, LONG_AGO, channel=audit.WEB, channel_id=None),
        _message(world, world.second, SECOND_PROD_CUTOFF - MS),
        _message(world, world.second, SECOND_PROD_CUTOFF - MS, channel=audit.WEB, channel_id=None),
        _message(world, None, LONG_AGO, channel_id=None),
        _message(world, None, LONG_AGO, channel=audit.WEB, channel_id=None),
    ]
    # The tool calls have no channel: they go by the retention as before.
    _tool_call(world, world.first, LONG_AGO)
    _tool_call(world, None, LONG_AGO, channel_id=None)
    kept_call = _tool_call(world, world.first, PROD_CUTOFF)

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == sorted(kept)
    assert report.deleted[retention.MESSAGES] == len(gone) and report.deleted[retention.TOOL_CALLS] == 2
    assert _ids(world.url, "tool_calls") == [kept_call]
    assert report.failed == {} and report.unfinished == []


def test_the_web_chats_messages_first_do_not_hold_up_the_due_whatsapp_after_them(production, engine, monkeypatch):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "BATCHES", 2)
    # More than a day's 4 rows, and earlier than the others: the web chat's.
    kept = [
        _message(world, tenant, LONG_AGO + index * MS, channel=audit.WEBCHAT)
        for index, tenant in enumerate((world.first, world.second, None) * 3)
    ]
    others = [_message(world, world.first, PROD_CUTOFF - DAY) for _ in range(3)]

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == kept
    assert not set(others) & set(_ids(world.url, "chat_messages"))
    assert report.deleted[retention.MESSAGES] == 3 and report.unfinished == [] and report.failed == {}


def test_each_batch_of_messages_is_read_after_the_last_and_one_kept_for_its_original_is_counted(
    production, engine, monkeypatch
):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    # Three at the same moment, the second batch's first among them; a web chat's between, never read.
    at = LONG_AGO
    first, stuck = _message(world, world.first, at), _message(world, world.first, at)
    webchat = _message(world, world.first, at, channel=audit.WEBCHAT)
    third = _message(world, world.second, at)
    # Written before the others, but later: read after them.
    later = _message(world, None, at + MS, channel_id=None)
    fourth = _message(world, world.first, at - MS)
    asked = []
    reads = []
    real_read = retention._read

    def message_files(engine, ids):
        asked.append(list(ids))
        return 0, {stuck} & set(ids)

    def read(kind, onward=False):
        reads.append((kind.name, onward))
        return real_read(kind, onward)

    monkeypatch.setattr(media_cleanup, "message_files", message_files)
    monkeypatch.setattr(retention, "_read", read)

    report = retention.clean(engine, now=PROD_NOW)

    assert asked == [[fourth, first], [stuck, third], [later]]
    # The first from the earliest, each after it from the batch before's last row; the last finds none.
    assert [onward for name, onward in reads if name == retention.MESSAGES] == [False, True, True, True]
    assert _ids(world.url, "chat_messages") == sorted([stuck, webchat])
    assert report.deleted[retention.MESSAGES] == 4 and report.messages_kept == 1
    assert report.failed == {retention.MESSAGES: "1 originals not deleted"} and report.unfinished == []

    # The next day it is tried again, the first read.
    asked.clear()
    monkeypatch.setattr(media_cleanup, "message_files", lambda engine, ids: (asked.append(list(ids)) or (0, set())))
    report = retention.clean(engine, now=PROD_NOW + DAY)

    assert asked == [[stuck]] and _ids(world.url, "chat_messages") == [webchat]
    assert report.deleted[retention.MESSAGES] == 1 and report.failed == {}


def test_pushed_messages_past_a_days_rows_and_earlier_do_not_hold_up_the_others(
    production, engine, monkeypatch, caplog
):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "BATCHES", 2)
    wu = _conversation(world, updated_at=PROD_NOW - DAY, crm_pushed=1)
    customer = _customer(world, wu)
    # More than a day's 4 rows, and earlier than the others: pushed.
    pushed = [_message(world, world.first, LONG_AGO + index * MS, **customer) for index in range(7)]
    others = [_message(world, world.first, PROD_CUTOFF - DAY) for _ in range(3)]

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _ids(world.url, "chat_messages") == pushed
    assert not set(others) & set(_ids(world.url, "chat_messages"))
    assert report.deleted[retention.MESSAGES] == 3 and report.unfinished == [] and report.failed == {}
    lines = _lines(caplog)
    assert [level for level, _ in lines] == [logging.ERROR, logging.INFO]
    assert "kept 7 due messages of conversations pushed to the CRM" in lines[0][1]
    assert customer["customer_ref"] not in lines[0][1] and BODY not in lines[0][1]
    assert "failed: none" in lines[1][1]


def test_past_a_days_batches_the_two_say_so_and_finish_the_next_day(production, engine, monkeypatch, caplog):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "BATCHES", 2)
    messages = [_message(world, world.first, LONG_AGO) for _ in range(5)]
    calls = [_tool_call(world, None, LONG_AGO) for _ in range(5)]

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        first = retention.run_daily(engine, now=PROD_NOW)

    assert first.deleted[retention.TOOL_CALLS] == 4 and first.deleted[retention.MESSAGES] == 4
    assert first.unfinished == [retention.TOOL_CALLS, retention.MESSAGES]
    assert _ids(world.url, "chat_messages") == messages[4:] and _ids(world.url, "tool_calls") == calls[4:]
    [(_, line)] = _lines(caplog)
    assert "tool_calls 4, messages 4," in line and "left for tomorrow: tool_calls, messages;" in line

    second = retention.run_daily(engine, now=PROD_NOW + DAY)

    assert second.deleted[retention.TOOL_CALLS] == 1 and second.deleted[retention.MESSAGES] == 1
    assert second.unfinished == []
    assert _ids(world.url, "chat_messages") == [] and _ids(world.url, "tool_calls") == []


def test_past_30_seconds_the_two_stop_and_the_rest_go_the_next_day(production, engine, monkeypatch):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    calls = [_tool_call(world, world.first, LONG_AGO) for _ in range(3)]
    message = _message(world, world.first, LONG_AGO)
    real_delete = retention._delete_batch
    real_pushed_left = retention._pushed_left
    spent = []

    def delete_batch(connection, statement, params):
        deleted = real_delete(connection, statement, params)
        if "FROM tool_calls" in statement.text:
            # The 30 seconds are gone once the first batch of tool calls is.
            spent.append(deleted)
        return deleted

    monkeypatch.setattr(retention, "_delete_batch", delete_batch)
    monkeypatch.setattr(retention, "_pushed_left", lambda *args: pytest.fail("counted past the 30 seconds"))

    report = retention.clean(engine, now=PROD_NOW, monotonic=lambda: retention.SECONDS if spent else 0.0)

    assert report.out_of_time and report.unfinished == [*retention.PRODUCTION_ONLY, *PRODUCTION_MEDIA]
    assert report.deleted[retention.TOOL_CALLS] == 2
    assert _ids(world.url, "tool_calls") == calls[2:] and _ids(world.url, "chat_messages") == [message]
    assert (
        "left for tomorrow: tool_calls, messages, coexistence_files, config_changes, media_given_up, media_files"
        " (stopped at 30 seconds)"
        in report.line()
    )

    monkeypatch.setattr(retention, "_delete_batch", real_delete)
    monkeypatch.setattr(retention, "_pushed_left", real_pushed_left)
    report = retention.clean(engine, now=PROD_NOW + DAY)

    assert not report.out_of_time and report.unfinished == []
    assert _ids(world.url, "tool_calls") == [] and _ids(world.url, "chat_messages") == []


def test_one_of_the_two_failing_leaves_the_other_done(production, engine, caplog):
    world = production
    call = _tool_call(world, world.first, LONG_AGO)
    _message(world, world.first, LONG_AGO)
    _execute(world.url, "RENAME TABLE tool_calls TO tool_calls_away")
    try:
        with caplog.at_level(logging.INFO, logger=retention.__name__):
            report = retention.clean(engine, now=PROD_NOW)
    finally:
        _execute(world.url, "RENAME TABLE tool_calls_away TO tool_calls")

    assert set(report.failed) == {retention.TOOL_CALLS}
    assert _ids(world.url, "tool_calls") == [call] and _ids(world.url, "chat_messages") == []
    assert report.deleted[retention.MESSAGES] == 1
    [(level, line)] = _lines(caplog)
    assert level == logging.ERROR and "tool_calls" in line


def test_the_reads_of_the_two_go_by_idx_created(production, engine):
    world = production
    recent = datetime(2028, 2, 1, 12, 0, 0)
    rows = {
        "chat_messages": [_message_row(world, tenant, recent) for tenant in (world.first, world.second, None) * 150],
        "tool_calls": [_tool_call_row(world, tenant, recent) for tenant in (world.first, world.second, None) * 150],
    }
    rows["chat_messages"] += [_message_row(world, world.first, LONG_AGO) for _ in range(3)]
    rows["tool_calls"] += [_tool_call_row(world, world.first, LONG_AGO) for _ in range(3)]
    conn = raw(world.url)
    try:
        with conn.cursor() as cursor:
            for table, values in rows.items():
                columns = ", ".join(values[0])
                marks = ", ".join(["%s"] * len(values[0]))
                cursor.executemany(
                    f"INSERT INTO {table} ({columns}) VALUES ({marks})", [tuple(row.values()) for row in values]
                )
            cursor.execute("ANALYZE TABLE chat_messages, tool_calls")
            cursor.fetchall()
    finally:
        conn.close()
    today = PROD_NOW.date()
    kinds = retention._audit_kinds(today, retention._retention(engine, today))

    assert [kind.name for kind in kinds] == list(retention.AUDIT)
    # 9's reads after the first, onward from a batch's last row (CHAT-TASK-160).
    reads = [(kind, retention._read(kind), {}) for kind in kinds] + [
        (kind, retention._read(kind, True), {"after_at": LONG_AGO, "after_id": 0}) for kind in kinds if kind.onward
    ]
    assert len(reads) == 3
    with engine.connect() as connection:
        for kind, read, after in reads:
            plan = connection.execute(
                sa.text("EXPLAIN " + read.text), {**kind.params, **after, "limit": retention.BATCH}
            ).mappings().all()
            [target] = [row for row in plan if row["table"] == kind.table]
            assert target["key"] == "idx_created" and target["type"] != "ALL", (kind.name, dict(target))


# -- the coexistence sync files on production (CHAT-TASK-136) --------------------------------------------

OLD_FILE = "history-20000101.jsonl"


def _put(root, *parts):
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"change": {}}\n')
    return path


def _names(directory) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_the_files_go_the_day_before_their_tenants_cutoff_and_stay_on_it(production, engine, files, caplog):
    world = production
    # The second tenant suspended, its channel disabled: its files go by its months all the same.
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.second,))
    _execute(world.url, "UPDATE channel SET status = 'disabled' WHERE id = %s", (world.second_channel,))
    instance = files / retention.PRODUCTION
    first, second, third = (instance / str(channel) for channel in (
        world.first_channel, world.second_channel, world.third_channel
    ))
    # 12 months back from 2028-02-10: 2027-02-10; one month: 2028-01-10; 65535 months: none.
    for name in ("history-20270209.jsonl", "history-20270210.jsonl", "smb_app_state_sync-20270601.jsonl"):
        _put(first, name)
    for name in ("history-20280109.jsonl", "history-20280110.jsonl", "smb_app_state_sync-20270601.jsonl"):
        _put(second, name)
    _put(third, OLD_FILE)
    # A channel this database does not have.
    stranger = _put(instance, str(world.third_channel + 1000), OLD_FILE)
    # The demo's directory, never looked at here.
    demo = _put(files, "demo", str(world.first_channel), OLD_FILE)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _names(first) == ["history-20270210.jsonl", "smb_app_state_sync-20270601.jsonl"]
    assert _names(second) == ["history-20280110.jsonl"]
    assert _names(third) == [OLD_FILE]
    assert stranger.exists() and demo.exists()
    assert report.deleted[retention.COEXISTENCE_FILES] == 3
    assert report.failed == {} and report.unfinished == []
    lines = _lines(caplog)
    assert [level for level, _ in lines] == [logging.WARNING, logging.INFO]
    assert "left 1 coexistence entries untouched" in lines[0][1]
    assert str(world.third_channel + 1000) not in lines[0][1]
    assert (
        "messages 0, coexistence_files 3, config_changes 0, media_given_up 0, media_files 0, and 0 records"
        in lines[1][1]
    )


def test_on_the_demo_no_file_goes_and_the_line_is_as_before(world, engine, files, caplog):
    kept = [
        _put(files, env, str(world.first_channel), OLD_FILE) for env in ("demo", retention.PRODUCTION)
    ]

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert all(path.exists() for path in kept)
    assert list(report.deleted) == [*retention.KINDS, *DEMO_MEDIA]
    assert _lines(caplog) == [(logging.INFO, DEMO_LINE.format(conversations=0))]


# -- the config changes on production (CHAT-TASK-137) ------------------------------------------------------

NUMBER = "60123450137"
ACTOR = "an operator of the example"
ACTION = "whitelist.add"
# Past the second tenant's retention, within the first's.
BETWEEN = datetime(2027, 6, 1, 12, 0, 0)


def _change(world: World, tenant: int | None, created_at: datetime, **values) -> int:
    """A config change of the tenant's, a number added to a whitelist unless `values` say otherwise."""
    row = {
        "tenant_id": tenant,
        "actor": ACTOR,
        "action": ACTION,
        "target_type": "channel",
        "target_id": world.first_channel,
        "changes": json.dumps({"whitelist": {"from": [], "to": [NUMBER]}}),
        "created_at": created_at,
    }
    return _insert(world.url, "config_change", {**row, **values})


def test_a_change_goes_a_millisecond_before_its_tenants_cutoff_and_stays_at_it(production, engine):
    world = production
    _change(world, world.first, PROD_CUTOFF - MS)
    _change(world, world.second, SECOND_PROD_CUTOFF - MS)
    # Whatever the action or who made it.
    _change(world, world.second, BETWEEN, actor="a supervisor", action="settings.update", target_type="tenant")
    kept = [
        _change(world, world.first, PROD_CUTOFF),
        _change(world, world.first, BETWEEN),
        _change(world, world.second, SECOND_PROD_CUTOFF),
    ]

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "config_change") == kept
    assert report.deleted[retention.CONFIG_CHANGES] == 3
    assert report.failed == {} and report.unfinished == []


def test_no_change_without_a_tenant_goes_nor_one_of_a_tenant_past_the_year_1(production, engine):
    world = production
    [app] = [row["id"] for row in _rows(world.url, "SELECT id FROM meta_app")]
    kept = [
        _change(world, None, LONG_AGO, action="meta_app.create", target_type="meta_app", target_id=app,
                changes=json.dumps({"app_id": {"from": None, "to": "1000000001"}})),
        _change(world, None, LONG_AGO, action="reencrypt", target_type="meta_app", target_id=app,
                changes=json.dumps({"app_secret": "changed"})),
        _change(world, world.third, LONG_AGO),
    ]
    _change(world, world.first, LONG_AGO)

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "config_change") == kept
    assert report.deleted[retention.CONFIG_CHANGES] == 1 and report.failed == {}


def test_the_tenants_retention_not_read_deletes_no_change_and_fails(production, engine, monkeypatch):
    world = production
    _old_logins(world, 1)
    changes = [_change(world, world.first, LONG_AGO), _change(world, world.second, LONG_AGO)]

    def no_retention(engine, today):
        raise RuntimeError("the tenants broke")

    monkeypatch.setattr(retention, "_retention", no_retention)

    report = retention.clean(engine, now=PROD_NOW)

    assert _ids(world.url, "config_change") == changes
    assert _ids(world.url, "workbench_login_attempt") == []
    assert report.failed[retention.CONFIG_CHANGES] == "RuntimeError"
    assert report.failed == dict.fromkeys(retention.BY_TENANT + retention.PRODUCTION_ONLY, "RuntimeError")


def test_on_the_demo_the_changes_stay_to_the_row_and_the_line_is_as_before(world, engine, caplog):
    for tenant in (world.first, world.second, world.third, None):
        _change(world, tenant, LONG_AGO)
    before = _rows(world.url, "SELECT * FROM config_change ORDER BY id")

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _rows(world.url, "SELECT * FROM config_change ORDER BY id") == before and len(before) == 4
    assert list(report.deleted) == [*retention.KINDS, *DEMO_MEDIA]
    assert _lines(caplog) == [(logging.INFO, DEMO_LINE.format(conversations=0))]


def test_the_instance_record_not_read_deletes_no_change_and_the_seven_are_done(
    production, engine, monkeypatch, caplog
):
    world = production
    _old_logins(world, 1)
    changes = [_change(world, world.first, LONG_AGO), _change(world, world.second, LONG_AGO)]

    def broken(connection):
        raise RuntimeError("the instance record broke")

    monkeypatch.setattr(tenancy_db, "recorded_env", broken)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)

    assert _ids(world.url, "config_change") == changes
    assert _ids(world.url, "workbench_login_attempt") == [] and report.deleted[retention.LOGIN_ATTEMPTS] == 1
    assert report.failed == dict.fromkeys([*retention.PRODUCTION_ONLY, *retention.DEMO_ONLY], "RuntimeError")
    lines = _lines(caplog)
    assert [level for level, _ in lines] == [logging.ERROR, logging.WARNING]
    assert "coexistence_files, config_changes are left for tomorrow" in lines[0][1]
    assert "coexistence_files (RuntimeError), config_changes (RuntimeError)" in lines[1][1]


def test_past_a_days_batches_the_changes_say_so_and_finish_the_next_day(production, engine, monkeypatch, caplog):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    monkeypatch.setattr(retention, "BATCHES", 2)
    changes = [_change(world, world.first, LONG_AGO) for _ in range(5)]
    # Within the first tenant's retention on both days.
    kept = _change(world, world.first, BETWEEN)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        first = retention.run_daily(engine, now=PROD_NOW)

    assert first.deleted[retention.CONFIG_CHANGES] == 4 and first.unfinished == [retention.CONFIG_CHANGES]
    assert _ids(world.url, "config_change") == [changes[4], kept]
    [(_, line)] = _lines(caplog)
    assert "config_changes 4," in line and "left for tomorrow: config_changes;" in line

    second = retention.run_daily(engine, now=PROD_NOW + DAY)

    assert second.deleted[retention.CONFIG_CHANGES] == 1 and second.unfinished == []
    assert _ids(world.url, "config_change") == [kept]


def test_past_30_seconds_the_changes_stop_and_the_rest_go_the_next_day(production, engine, monkeypatch):
    world = production
    monkeypatch.setattr(retention, "BATCH", 2)
    changes = [_change(world, world.first, LONG_AGO) for _ in range(3)]
    # Within the first tenant's retention on both days.
    kept = _change(world, world.first, BETWEEN)
    real_delete = retention._delete_batch
    spent = []

    def delete_batch(connection, statement, params):
        deleted = real_delete(connection, statement, params)
        if "FROM config_change " in statement.text:
            # The 30 seconds are gone once the first batch of changes is.
            spent.append(deleted)
        return deleted

    monkeypatch.setattr(retention, "_delete_batch", delete_batch)

    report = retention.clean(engine, now=PROD_NOW, monotonic=lambda: retention.SECONDS if spent else 0.0)

    assert report.out_of_time and report.unfinished == [retention.CONFIG_CHANGES, *PRODUCTION_MEDIA]
    assert report.deleted[retention.CONFIG_CHANGES] == 2
    assert _ids(world.url, "config_change") == [changes[2], kept]
    assert "left for tomorrow: config_changes, media_given_up, media_files (stopped at 30 seconds)" in report.line()

    monkeypatch.setattr(retention, "_delete_batch", real_delete)
    report = retention.clean(engine, now=PROD_NOW + DAY)

    assert not report.out_of_time and report.unfinished == []
    assert _ids(world.url, "config_change") == [kept]


def test_the_changes_failing_leave_the_rest_done(production, engine, caplog):
    world = production
    _old_logins(world, 1)
    _message(world, world.first, LONG_AGO)
    change = _change(world, world.first, LONG_AGO)
    _execute(world.url, "RENAME TABLE config_change TO config_change_away")
    try:
        with caplog.at_level(logging.INFO, logger=retention.__name__):
            report = retention.clean(engine, now=PROD_NOW)
    finally:
        _execute(world.url, "RENAME TABLE config_change_away TO config_change")

    assert set(report.failed) == {retention.CONFIG_CHANGES}
    assert _ids(world.url, "config_change") == [change]
    assert _ids(world.url, "workbench_login_attempt") == [] and _ids(world.url, "chat_messages") == []
    assert report.deleted[retention.LOGIN_ATTEMPTS] == 1 and report.deleted[retention.MESSAGES] == 1
    [(level, line)] = _lines(caplog)
    assert level == logging.ERROR and "config_changes" in line


def test_the_log_names_no_number_actor_nor_change_only_counts_and_the_errors_type(production, engine, caplog):
    world = production
    _change(world, world.first, LONG_AGO)
    _change(world, world.first, PROD_CUTOFF)

    with caplog.at_level(logging.DEBUG, logger=retention.__name__):
        report = retention.run_daily(engine, now=PROD_NOW)
        _change(world, world.second, LONG_AGO)
        _execute(world.url, "RENAME TABLE config_change TO config_change_away")
        try:
            retention.run_daily(engine, now=PROD_NOW + DAY)
        finally:
            _execute(world.url, "RENAME TABLE config_change_away TO config_change")

    assert report.deleted[retention.CONFIG_CHANGES] == 1
    lines = _lines(caplog)
    assert [level for level, _ in lines] == [logging.INFO, logging.ERROR, logging.WARNING]
    assert "config_changes 1," in lines[0][1]
    assert re.search(r"config_changes \(\w+\)", lines[2][1])
    messages = [record.getMessage() for record in caplog.records]
    assert all(text not in message for text in (NUMBER, ACTOR, ACTION, "whitelist") for message in messages)
