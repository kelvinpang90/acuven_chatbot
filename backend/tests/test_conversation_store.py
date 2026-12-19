"""The conversation store against a real MySQL (CHAT-TASK-031).

Each test starts from an empty database migrated to head, with one tenant and
two channels, and reads and writes through the app's runtime engine. Numbers
are plainly examples.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.conversations import rules, store
from app.conversations.rules import Handover
from app.tenancy import db as tenancy_db
from app.tenancy.resolve import ResolvedChannel
from tests.test_audit_tenant_migration import _select, _tenant_with_channels
from tests.test_migrations import at_head, raw

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 13, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 13, 10, 0, 0, 123000)
DAY = 86400.0
CUSTOMER = "60100000001"
OTHER_CUSTOMER = "60100000002"
UPPER = "state, via, since, last_human_at, expires_at, hold, round_no"


def _channel(channel_id: int, tenant_id: int, phone_number_id: str) -> ResolvedChannel:
    return ResolvedChannel(
        id=channel_id,
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=tenant_id,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
    )


@pytest.fixture
def channels(mysql_url, monkeypatch):
    """The url, and two channels of one tenant, in a database migrated to head."""
    at_head(monkeypatch, mysql_url, "demo")
    numbers = ("100000000000001", "100000000000002")
    tenant, ids = _tenant_with_channels(mysql_url, "first-example", *numbers)
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url, [_channel(i, tenant, number) for i, number in zip(ids, numbers)]


def _stored(url, channel: ResolvedChannel, customer_ref: str) -> Handover | None:
    rows = _select(
        url,
        f"SELECT {UPPER} FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
        (channel.id, customer_ref),
    )
    if not rows:
        return None
    [(state, via, since, last_human_at, expires_at, hold, round_no)] = rows
    return Handover(state, via, since, last_human_at, expires_at, bool(hold), round_no)


def _workbench(channel: ResolvedChannel) -> ResolvedChannel:
    """`channel` as one whose effective handover is the workbench."""
    return dataclasses.replace(channel, handover="workbench")


def _whole(url, channel: ResolvedChannel, customer_ref: str) -> dict | None:
    """The conversation's row, every column, by name; None when it has none."""
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(
                "SELECT * FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
                (channel.id, customer_ref),
            )
            rows = cursor.fetchall()
    finally:
        conn.close()
    return rows[0] if rows else None


def _store_lines(caplog) -> list[logging.LogRecord]:
    """What the store logged."""
    return [record for record in caplog.records if record.name == store.logger.name]


def _request(idle=DAY):
    return partial(rules.request, via="customer", idle_seconds=idle)


def _act(idle=DAY):
    return partial(rules.act, via="crm", idle_seconds=idle)


def test_the_first_change_makes_the_row(channels):
    url, [channel, _] = channels
    assert store.get(channel, CUSTOMER) is None

    before, after = store.change(channel, CUSTOMER, _request(), NOW)

    assert before == Handover(state="ai", round_no=0)
    assert after == Handover(
        state="requested", via="customer", since=NOW_MS, expires_at=NOW_MS + timedelta(seconds=DAY), round_no=1
    )
    assert store.get(channel, CUSTOMER) == after
    [(tenant_id, updated_at)] = _select(
        url, "SELECT tenant_id, updated_at FROM customer_conversation WHERE customer_ref = %s", (CUSTOMER,)
    )
    assert (tenant_id, updated_at) == (channel.tenant_id, NOW_MS)


def test_a_rule_that_changes_nothing_writes_nothing(channels):
    url, [channel, _] = channels
    store.change(channel, CUSTOMER, _request(), NOW)

    before, after = store.change(channel, CUSTOMER, _request(), NOW + timedelta(hours=1))

    assert before == after
    [(updated_at,)] = _select(url, "SELECT updated_at FROM customer_conversation")
    assert updated_at == NOW_MS


def test_the_ai_with_no_round_is_a_row_too(channels):
    _, [channel, _] = channels

    before, after = store.change(channel, CUSTOMER, rules.end, NOW)

    assert before == after == Handover(state="ai", round_no=0)
    assert store.get(channel, CUSTOMER) == Handover(state="ai", round_no=0)


def test_the_row_returned_is_the_row_stored(channels):
    url, [channel, _] = channels
    # An idle time with a fraction of a millisecond, so the expiry has to be cut too.
    idle = DAY + 0.0007

    _, requested = store.change(channel, CUSTOMER, _request(idle), NOW)
    assert requested == _stored(url, channel, CUSTOMER) == store.get(channel, CUSTOMER)
    _, acted = store.change(channel, CUSTOMER, _act(idle), NOW + timedelta(microseconds=999))
    assert acted == _stored(url, channel, CUSTOMER) == store.get(channel, CUSTOMER)
    _, held = store.change(
        channel, CUSTOMER, partial(rules.hold, via="phone_app", idle_seconds=idle), NOW + timedelta(seconds=1)
    )
    assert held == _stored(url, channel, CUSTOMER) == store.get(channel, CUSTOMER)
    for moment in (held.since, held.last_human_at, held.expires_at):
        assert moment.microsecond % 1000 == 0


def test_a_rules_value_error_is_raised_as_it_is_and_nothing_is_written(channels):
    _, [channel, _] = channels

    with pytest.raises(ValueError):
        store.change(channel, CUSTOMER, partial(rules.request, via="nobody", idle_seconds=DAY), NOW)
    with pytest.raises(ValueError):
        store.change(channel, CUSTOMER, partial(rules.request, via="customer", idle_seconds=0.0), NOW)

    assert store.get(channel, CUSTOMER) is None


def test_three_connections_requesting_at_once_start_one_round(channels):
    url, [channel, _] = channels
    barrier = threading.Barrier(3)
    results, errors = [], []

    def ask():
        try:
            barrier.wait(timeout=10)
            results.append(store.change(channel, CUSTOMER, _request(), NOW))
        except Exception as error:
            # Collected, and asserted on below: a thread's own raise would go unseen.
            errors.append(error)

    threads = [threading.Thread(target=ask) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert len(results) == 3
    started = [after for before, after in results if before.state == "ai"]
    assert len(started) == 1
    assert started[0].round_no == 1
    assert all(after == started[0] for _, after in results)
    assert _select(url, "SELECT COUNT(*) FROM customer_conversation") == [(1,)]
    assert store.get(channel, CUSTOMER).round_no == 1


def test_the_same_number_on_two_channels_is_two_conversations(channels):
    _, [first, second] = channels

    store.change(first, CUSTOMER, _request(), NOW)
    store.change(second, CUSTOMER, _act(), NOW)
    store.change(first, CUSTOMER, rules.end, NOW + timedelta(minutes=1))

    assert store.get(first, CUSTOMER) == Handover(state="ai", round_no=1)
    assert store.get(second, CUSTOMER).state == "human"


def test_insert_if_absent_inserts_once_and_then_changes_nothing(channels):
    url, [channel, _] = channels
    since = datetime(2026, 12, 12, 9, 30, 0, 456789)
    moved = Handover(
        state="human", via="phone_app", since=since, last_human_at=since,
        expires_at=since + timedelta(seconds=DAY), round_no=1,
    )

    assert store.insert_if_absent(channel.tenant_id, channel.id, CUSTOMER, moved, NOW) is True
    stored = _stored(url, channel, CUSTOMER)
    assert stored.since == datetime(2026, 12, 12, 9, 30, 0, 456000)
    assert stored == store.get(channel, CUSTOMER)

    other = Handover(state="requested", via="customer", since=NOW_MS, expires_at=NOW_MS + timedelta(hours=1),
                     round_no=9)
    assert store.insert_if_absent(channel.tenant_id, channel.id, CUSTOMER, other, NOW) is False
    assert _stored(url, channel, CUSTOMER) == stored


def test_insert_if_absent_leaves_a_row_change_made(channels):
    url, [channel, _] = channels
    _, made = store.change(channel, CUSTOMER, _request(), NOW)

    assert store.insert_if_absent(channel.tenant_id, channel.id, CUSTOMER, Handover(), NOW) is False
    assert _stored(url, channel, CUSTOMER) == made


def test_in_progress_lists_the_rounds_under_way_latest_first(channels):
    _, [first, second] = channels
    store.change(first, CUSTOMER, _request(), NOW - timedelta(hours=2))
    store.change(first, OTHER_CUSTOMER, _act(), NOW - timedelta(hours=1))
    store.change(first, "60100000003", _request(), NOW - timedelta(days=2))  # expired
    store.change(first, "60100000004", rules.end, NOW)  # the AI
    store.change(second, "60100000005", _request(), NOW)  # another channel

    listed = store.in_progress(first, NOW, 10)

    assert [ref for ref, _ in listed] == [OTHER_CUSTOMER, CUSTOMER]
    assert listed[0][1] == store.get(first, OTHER_CUSTOMER)
    assert [ref for ref, _ in store.in_progress(first, NOW, 1)] == [OTHER_CUSTOMER]


def test_end_expired_ends_only_the_expired(channels):
    _, [first, second] = channels
    store.change(first, CUSTOMER, _request(), NOW - timedelta(days=2))
    store.change(second, OTHER_CUSTOMER, _act(), NOW - timedelta(days=3))
    store.change(first, "60100000003", _request(), NOW - timedelta(hours=1))
    store.change(first, "60100000004", rules.end, NOW)

    assert store.end_expired(NOW, 10) == 2

    assert store.get(first, CUSTOMER) == Handover(state="ai", round_no=1)
    assert store.get(second, OTHER_CUSTOMER) == Handover(state="ai", round_no=1)
    assert store.get(first, "60100000003").state == "requested"
    assert store.get(first, "60100000004") == Handover(state="ai", round_no=0)
    assert store.end_expired(NOW, 10) == 0


def test_end_expired_leaves_a_round_renewed_after_it_was_found(channels):
    _, [channel, _] = channels
    # Expires one second before NOW.
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(seconds=DAY + 1))
    found = store._expired

    def found_then_renewed(now, limit):
        ids = found(now, limit)
        # A colleague's reply, at a moment the round was still under way.
        store.change(channel, CUSTOMER, _act(), NOW - timedelta(seconds=2))
        return ids

    with patch.object(store, "_expired", found_then_renewed):
        assert store.end_expired(NOW, 10) == 0

    row = store.get(channel, CUSTOMER)
    assert (row.state, row.round_no) == ("human", 1)
    assert row.expires_at > NOW


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _of_the_assignment(url, channel: ResolvedChannel, customer_ref: str) -> None:
    """The conversation's round made one the assignment has a part in: the customer's, waiting for its group."""
    _execute(
        url,
        "UPDATE customer_conversation SET round_origin = 'customer', grouping_due_at = %s"
        " WHERE channel_id = %s AND customer_ref = %s",
        (NOW + timedelta(minutes=1), channel.id, customer_ref),
    )


def test_end_expired_leaves_the_assignments_rounds_and_ends_the_rest_in_the_same_call(channels):
    """CHAT-TASK-065: a round with a `round_origin` is CHAT-TASK-056's; ending its top half alone broke 5.8."""
    url, [first, second] = channels
    # The earliest expiry of all, so it is the first the call comes to.
    store.change(first, CUSTOMER, _request(), NOW - timedelta(days=3))
    _of_the_assignment(url, first, CUSTOMER)
    assignments = _whole(url, first, CUSTOMER)
    # Begun before the channel assigned, or left by switching it off: no `round_origin`.
    store.change(first, OTHER_CUSTOMER, _act(), NOW - timedelta(days=2))
    # On a channel that does not assign.
    store.change(second, "60100000003", _request(), NOW - timedelta(days=2))

    assert store.end_expired(NOW, 10) == 2

    assert _whole(url, first, CUSTOMER) == assignments
    assert store.get(first, OTHER_CUSTOMER) == Handover(state="ai", round_no=1)
    assert store.get(second, "60100000003") == Handover(state="ai", round_no=1)
    assert store.end_expired(NOW, 10) == 0
    assert _whole(url, first, CUSTOMER) == assignments


def test_end_expired_leaves_a_round_found_without_an_origin_that_has_one_when_locked(channels):
    url, [channel, _] = channels
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(days=2))
    found = store._expired

    def found_then_assigned(now, limit):
        ids = found(now, limit)
        _of_the_assignment(url, channel, CUSTOMER)
        return ids

    with patch.object(store, "_expired", found_then_assigned):
        assert store.end_expired(NOW, 10) == 0

    row = _whole(url, channel, CUSTOMER)
    assert (row["state"], row["round_origin"]) == ("requested", "customer")


def test_an_unreachable_database_is_conversation_unavailable_without_the_number():
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        channel = _channel(1, 1, "100000000000001")
        calls = [
            lambda: store.get(channel, CUSTOMER),
            lambda: store.change(channel, CUSTOMER, _request(), NOW),
            lambda: store.in_progress(channel, NOW, 10),
            lambda: store.end_expired(NOW, 10),
            lambda: store.insert_if_absent(1, 1, CUSTOMER, Handover(), NOW),
        ]
        for call in calls:
            with pytest.raises(store.ConversationUnavailable) as refused:
                call()
            error = refused.value
            assert CUSTOMER not in str(error) and CUSTOMER not in repr(error.args)
            assert "pw" not in str(error)
            assert error.__cause__ is None and error.__suppress_context__


# -- the latest message's moment (CHAT-TASK-063) ----------------------------------------------


def test_a_message_makes_a_row_with_the_ai(channels):
    url, [channel, _] = channels

    store.message_at(_workbench(channel), CUSTOMER, NOW)

    row = _whole(url, channel, CUSTOMER)
    assert (row["tenant_id"], row["last_message_at"], row["updated_at"]) == (channel.tenant_id, NOW_MS, NOW_MS)
    assert store.get(channel, CUSTOMER) == Handover(state="ai", round_no=0)


def test_a_message_moves_only_its_two_columns_of_a_round_going_on(channels):
    url, [channel, _] = channels
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(hours=1))
    before = _whole(url, channel, CUSTOMER)

    store.message_at(_workbench(channel), CUSTOMER, NOW)

    assert _whole(url, channel, CUSTOMER) == {**before, "last_message_at": NOW_MS, "updated_at": NOW_MS}


def test_an_earlier_message_moves_nothing_back(channels):
    url, [channel, _] = channels
    workbench = _workbench(channel)
    store.message_at(workbench, CUSTOMER, NOW)
    before = _whole(url, channel, CUSTOMER)

    store.message_at(workbench, CUSTOMER, NOW - timedelta(minutes=1))
    assert _whole(url, channel, CUSTOMER) == before

    later = NOW + timedelta(minutes=1)
    store.message_at(workbench, CUSTOMER, later)
    row = _whole(url, channel, CUSTOMER)
    assert (row["last_message_at"], row["updated_at"]) == (later.replace(microsecond=123000),) * 2


def test_a_change_at_an_earlier_moment_leaves_a_later_messages_updated_at(channels):
    url, [channel, _] = channels
    store.message_at(_workbench(channel), CUSTOMER, NOW)

    _, after = store.change(channel, CUSTOMER, _act(), NOW - timedelta(minutes=1))

    assert after.state == "human"
    row = _whole(url, channel, CUSTOMER)
    assert (row["last_message_at"], row["updated_at"]) == (NOW_MS, NOW_MS)


def test_a_round_ended_at_an_earlier_moment_leaves_a_later_messages_updated_at(channels):
    url, [channel, _] = channels
    # Expires two seconds before NOW.
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(seconds=DAY + 2))
    store.message_at(_workbench(channel), CUSTOMER, NOW)

    assert store.end_expired(NOW - timedelta(seconds=1), 10) == 1

    assert store.get(channel, CUSTOMER).state == "ai"
    row = _whole(url, channel, CUSTOMER)
    assert (row["last_message_at"], row["updated_at"]) == (NOW_MS, NOW_MS)


def test_two_connections_writing_one_new_customer_at_once_make_one_row(channels, caplog):
    url, [channel, _] = channels
    workbench = _workbench(channel)
    later = NOW + timedelta(seconds=1)
    barrier = threading.Barrier(2)
    errors = []

    def write(at):
        try:
            barrier.wait(timeout=10)
            store.message_at(workbench, CUSTOMER, at)
        except Exception as error:
            # Collected, and asserted on below: a thread's own raise would go unseen.
            errors.append(error)

    with caplog.at_level(logging.WARNING, logger=store.logger.name):
        threads = [threading.Thread(target=write, args=(at,)) for at in (later, NOW)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

    assert errors == [] and not any(thread.is_alive() for thread in threads)
    assert _store_lines(caplog) == []
    assert _select(url, "SELECT COUNT(*) FROM customer_conversation") == [(1,)]
    row = _whole(url, channel, CUSTOMER)
    assert (row["last_message_at"], row["updated_at"]) == (later.replace(microsecond=123000),) * 2


@pytest.mark.parametrize("handover", [None, "phone_app", "crm_inbox"])
def test_on_a_channel_the_workbench_does_not_list_nothing_is_read_or_written(channels, handover):
    url, [channel, _] = channels
    elsewhere = dataclasses.replace(channel, handover=handover)

    with patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("the database was used")) as engine:
        assert store.message_at(elsewhere, CUSTOMER, NOW) is None

    engine.assert_not_called()
    assert _whole(url, channel, CUSTOMER) is None


def test_an_unreachable_database_is_logged_in_one_line_without_the_number(caplog):
    channel = _workbench(_channel(1, 1, "100000000000001"))
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"), \
            caplog.at_level(logging.WARNING, logger=store.logger.name):
        assert store.message_at(channel, CUSTOMER, NOW) is None

    [line] = _store_lines(caplog)
    assert line.levelno == logging.WARNING
    assert CUSTOMER not in caplog.text and "pw" not in caplog.text


def test_a_database_error_quoting_the_number_is_logged_without_it(caplog):
    channel = _workbench(_channel(1, 1, "100000000000001"))
    quoted = sa.exc.OperationalError(
        "INSERT INTO customer_conversation ...", {"customer_ref": CUSTOMER},
        Exception(1205, f"Lock wait timeout exceeded for {CUSTOMER}"),
    )
    with patch.object(tenancy_db, "runtime_engine", side_effect=quoted), \
            caplog.at_level(logging.WARNING, logger=store.logger.name):
        assert store.message_at(channel, CUSTOMER, NOW) is None

    [line] = _store_lines(caplog)
    assert "1205" in line.getMessage()
    assert CUSTOMER not in caplog.text


# -- the moment the customer wrote (CHAT-TASK-075) ----------------------------------------------


# Five minutes before NOW, when the customer wrote, and the same as DATETIME(3) keeps it.
WROTE = NOW - timedelta(minutes=5)
WROTE_MS = NOW_MS - timedelta(minutes=5)


def _three(url, channel: ResolvedChannel, customer_ref: str = CUSTOMER) -> tuple:
    row = _whole(url, channel, customer_ref)
    return row["last_message_at"], row["last_customer_message_at"], row["updated_at"]


@contextmanager
def _updates():
    """Every UPDATE the runtime engine sends inside, collected as it is sent."""
    engine = tenancy_db.runtime_engine()
    sent = []

    def collect(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE"):
            sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", collect)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", collect)


def test_a_customers_message_makes_a_row_with_all_three(channels):
    url, [channel, _] = channels

    store.message_at(_workbench(channel), CUSTOMER, NOW, customer_at=WROTE)

    assert _three(url, channel) == (NOW_MS, WROTE_MS, NOW_MS)
    assert _whole(url, channel, CUSTOMER)["tenant_id"] == channel.tenant_id
    assert store.get(channel, CUSTOMER) == Handover(state="ai", round_no=0)


def test_the_three_are_written_in_one_update(channels):
    url, [channel, _] = channels

    with _updates() as sent:
        store.message_at(_workbench(channel), CUSTOMER, NOW, customer_at=WROTE)

    [update] = sent
    assert all(column in update for column in ("last_message_at =", "last_customer_message_at =", "updated_at ="))
    assert _three(url, channel) == (NOW_MS, WROTE_MS, NOW_MS)


def test_a_customers_message_moves_only_its_three_columns_of_a_round_going_on(channels):
    url, [channel, _] = channels
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(hours=1))
    before = _whole(url, channel, CUSTOMER)

    store.message_at(_workbench(channel), CUSTOMER, NOW, customer_at=WROTE)

    assert _whole(url, channel, CUSTOMER) == {
        **before, "last_message_at": NOW_MS, "last_customer_message_at": WROTE_MS, "updated_at": NOW_MS
    }


def test_an_earlier_moment_of_the_customers_moves_it_nothing_back(channels):
    url, [channel, _] = channels
    workbench = _workbench(channel)
    store.message_at(workbench, CUSTOMER, NOW, customer_at=WROTE)

    # Processed later, but written earlier: Meta delivered it late.
    later = NOW + timedelta(minutes=1)
    store.message_at(workbench, CUSTOMER, later, customer_at=WROTE - timedelta(minutes=10))

    assert _three(url, channel) == (later.replace(microsecond=123000), WROTE_MS, later.replace(microsecond=123000))

    store.message_at(workbench, CUSTOMER, later, customer_at=NOW)
    assert _three(url, channel)[1] == NOW_MS


def test_without_the_customers_moment_the_column_is_left_as_it_was(channels):
    url, [channel, _] = channels
    workbench = _workbench(channel)

    store.message_at(workbench, CUSTOMER, NOW)
    assert _three(url, channel) == (NOW_MS, None, NOW_MS)

    store.message_at(workbench, CUSTOMER, NOW, customer_at=WROTE)
    later = NOW + timedelta(minutes=1)
    with _updates() as sent:
        store.message_at(workbench, CUSTOMER, later)

    later_ms = later.replace(microsecond=123000)
    assert _three(url, channel) == (later_ms, WROTE_MS, later_ms)
    assert ["last_customer_message_at" in update for update in sent] == [False]


@pytest.mark.parametrize("handover", [None, "phone_app", "crm_inbox"])
def test_on_a_channel_the_workbench_does_not_list_the_customers_moment_is_not_written(channels, handover):
    url, [channel, _] = channels
    elsewhere = dataclasses.replace(channel, handover=handover)

    with patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("the database was used")) as engine:
        assert store.message_at(elsewhere, CUSTOMER, NOW, customer_at=WROTE) is None

    engine.assert_not_called()
    assert _whole(url, channel, CUSTOMER) is None


def test_with_the_customers_moment_a_database_error_is_logged_without_the_number(caplog):
    channel = _workbench(_channel(1, 1, "100000000000001"))
    quoted = sa.exc.OperationalError(
        "UPDATE customer_conversation ...", {"customer_ref": CUSTOMER},
        Exception(1205, f"Lock wait timeout exceeded for {CUSTOMER}"),
    )
    with patch.object(tenancy_db, "runtime_engine", side_effect=quoted), \
            caplog.at_level(logging.WARNING, logger=store.logger.name):
        assert store.message_at(channel, CUSTOMER, NOW, customer_at=WROTE) is None

    [line] = _store_lines(caplog)
    assert "1205" in line.getMessage()
    assert CUSTOMER not in caplog.text


# -- a conversation pushed to the CRM (CHAT-TASK-098) -------------------------------------------

BSUID = "MY.4f9a2c7e"


@contextmanager
def _writes():
    """Every INSERT and UPDATE the runtime engine sends inside, collected as it is sent."""
    engine = tenancy_db.runtime_engine()
    sent = []

    def collect(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE")):
            sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", collect)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", collect)


def _count(url) -> int:
    return _select(url, "SELECT COUNT(*) FROM customer_conversation")[0][0]


@pytest.mark.parametrize("handover", [None, "phone_app", "crm_inbox", "workbench"])
def test_a_conversation_pushed_with_no_row_gets_one_with_the_ai_marked(channels, handover):
    url, [channel, _] = channels

    row_id = store.mark_pushed(dataclasses.replace(channel, handover=handover), [CUSTOMER], NOW)

    row = _whole(url, channel, CUSTOMER)
    assert row["id"] == row_id
    assert (row["tenant_id"], row["crm_pushed"], row["updated_at"]) == (channel.tenant_id, 1, NOW_MS)
    assert (row["last_message_at"], row["crm_owner_ref"], row["round_origin"]) == (None, None, None)
    assert store.get(channel, CUSTOMER) == Handover(state="ai", round_no=0)


def test_a_row_not_yet_marked_has_crm_pushed_set_and_nothing_else(channels):
    url, [channel, _] = channels
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(hours=1))
    store.message_at(_workbench(channel), CUSTOMER, NOW - timedelta(minutes=30), customer_at=WROTE)
    before = _whole(url, channel, CUSTOMER)
    assert before["crm_pushed"] == 0

    assert store.mark_pushed(channel, [CUSTOMER], NOW) == before["id"]

    assert _whole(url, channel, CUSTOMER) == {**before, "crm_pushed": 1}


def test_a_row_already_marked_is_only_read(channels):
    url, [channel, _] = channels
    row_id = store.mark_pushed(channel, [CUSTOMER], NOW - timedelta(hours=1))
    before = _whole(url, channel, CUSTOMER)

    with _writes() as sent:
        assert store.mark_pushed(channel, [CUSTOMER], NOW) == row_id

    assert sent == []
    assert _whole(url, channel, CUSTOMER) == before


def test_the_first_ref_with_a_row_is_the_row_and_no_other_is_made(channels):
    """A visitor filed by their BSUID, later named by number too: the BSUID's row is theirs."""
    url, [channel, _] = channels
    store.change(channel, BSUID, _request(), NOW - timedelta(hours=1))
    theirs = _whole(url, channel, BSUID)["id"]
    asked = []

    assert store.mark_pushed(channel, [CUSTOMER, BSUID], NOW, lambda: asked.append(1) or CUSTOMER) == theirs

    assert asked == []
    assert _count(url) == 1
    assert _whole(url, channel, CUSTOMER) is None
    assert _whole(url, channel, BSUID)["crm_pushed"] == 1


def test_with_rows_under_both_the_first_in_order_wins(channels):
    url, [channel, _] = channels
    store.change(channel, BSUID, _request(), NOW - timedelta(hours=1))
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(hours=1))

    assert store.mark_pushed(channel, [CUSTOMER, BSUID], NOW) == _whole(url, channel, CUSTOMER)["id"]
    assert _whole(url, channel, BSUID)["crm_pushed"] == 0


def test_with_no_row_one_is_made_under_the_ref_new_ref_gives(channels):
    url, [channel, _] = channels

    row_id = store.mark_pushed(channel, [CUSTOMER, BSUID], NOW, lambda: BSUID)

    assert _whole(url, channel, BSUID)["id"] == row_id
    assert _whole(url, channel, CUSTOMER) is None
    # A takeover that follows, by the same record, changes that same row.
    store.change(channel, BSUID, _act(), NOW + timedelta(seconds=1))
    assert _count(url) == 1


def test_another_channels_row_is_not_this_ones(channels):
    url, [first, second] = channels
    store.change(second, CUSTOMER, _request(), NOW - timedelta(hours=1))

    row_id = store.mark_pushed(first, [CUSTOMER], NOW)

    assert _whole(url, first, CUSTOMER)["id"] == row_id
    assert _whole(url, second, CUSTOMER)["crm_pushed"] == 0


def test_a_row_deleted_between_the_read_and_the_mark_is_made_again_and_marked(channels):
    """The daily cleanup can delete a row in between: the id given is of a row that is there, and marked."""
    url, [channel, _] = channels
    store.change(channel, CUSTOMER, _request(), NOW - timedelta(days=400))
    old = _whole(url, channel, CUSTOMER)["id"]
    marked = store._mark_pushed

    def deleted_first(row_id):
        _execute(url, "DELETE FROM customer_conversation WHERE id = %s", (row_id,))
        return marked(row_id)

    with patch.object(store, "_mark_pushed", side_effect=deleted_first) as marking:
        row_id = store.mark_pushed(channel, [CUSTOMER], NOW)

    marking.assert_called_once_with(old)
    assert row_id != old
    row = _whole(url, channel, CUSTOMER)
    assert (row["id"], row["crm_pushed"], row["state"], row["updated_at"]) == (row_id, 1, "ai", NOW_MS)
    assert _count(url) == 1


def test_mark_pushed_on_an_unreachable_database_is_conversation_unavailable_without_the_number():
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        with pytest.raises(store.ConversationUnavailable) as refused:
            store.mark_pushed(_channel(1, 1, "100000000000001"), [CUSTOMER], NOW)

    assert CUSTOMER not in str(refused.value) and "pw" not in str(refused.value)
