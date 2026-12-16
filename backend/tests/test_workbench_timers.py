"""The first four timers' rules, and how a pass deals with failures, without a database (CHAT-TASK-056).

DESIGN_WORKBENCH.md 0.4 section 7.3's first four rows and 6.3's 超时收回. The
rows are CHAT-TASK-048's `rounds.Conversation`; the database's part is in
test_workbench_timers_db.py. Numbers are plainly examples.
"""
import logging
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from app.workbench import grouping, operations, rounds, timers

NOW = datetime(2026, 12, 16, 10, 0, 0)
MS = timedelta(milliseconds=1)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
YESTERDAY = NOW - timedelta(days=1)
JIA, YI = 11, 12
SALES, DEFAULT = 21, 22
REF = "60123987654"


def _customer(**values) -> rounds.Conversation:
    row = {
        "state": rounds.REQUESTED,
        "via": rounds.VIA_CUSTOMER,
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 3,
        "round_origin": rounds.CUSTOMER,
    }
    return rounds.Conversation(**{**row, **values})


def _assigned(**values) -> rounds.Conversation:
    row = {"group_id": SALES, "assignee_id": JIA, "assigned_at": NOW - timedelta(minutes=5), "reply_due_at": NOW}
    return _customer(**{**row, **values})


def _staff(**values) -> rounds.Conversation:
    row = {
        "state": rounds.HUMAN,
        "via": rounds.VIA_WORKBENCH,
        "last_human_at": MORNING,
        "round_origin": rounds.STAFF,
        "assignee_id": JIA,
        "assigned_at": NOW - timedelta(minutes=5),
        "reply_due_at": NOW,
        "last_agent_id": YI,
    }
    return _customer(**{**row, **values})


# -- which rows are due ----------------------------------------------------------------------------


def test_grouping_is_due_from_its_moment_on():
    row = _customer(grouping_due_at=NOW)
    assert timers.is_grouping_due(row, NOW)
    assert not timers.is_grouping_due(row, NOW - MS)
    assert not timers.is_grouping_due(_customer(group_id=SALES, queued_at=MORNING), NOW)
    assert not timers.is_grouping_due(rounds.Conversation(), NOW)


def test_the_first_reply_is_due_from_its_moment_on():
    assert timers.is_reply_due(_assigned(), NOW)
    assert not timers.is_reply_due(_assigned(), NOW - MS)
    assert not timers.is_reply_due(_assigned(reply_due_at=None), NOW + timedelta(days=2))


def test_the_queue_is_due_a_whole_day_on():
    row = _customer(group_id=SALES, queued_at=YESTERDAY)
    assert timers.is_queue_due(row, NOW)
    assert not timers.is_queue_due(_customer(group_id=SALES, queued_at=YESTERDAY + MS), NOW)
    assert not timers.is_queue_due(_assigned(), NOW + timedelta(days=2))


def test_the_idle_expiry_gives_way_to_the_other_three():
    """7.3: in the queue, waiting for its group, waiting for its first reply -- only their own timers."""
    past = NOW - timedelta(hours=1)
    assert not timers.is_idle_due(_customer(expires_at=past, group_id=SALES, queued_at=NOW - timedelta(hours=2)), NOW)
    assert not timers.is_idle_due(_customer(expires_at=past, grouping_due_at=NOW + timedelta(minutes=1)), NOW)
    assert not timers.is_idle_due(_assigned(expires_at=past, reply_due_at=NOW + timedelta(minutes=1)), NOW)
    # None of the three, past `expires_at`: due -- an assigned round replied to, and a held one.
    assert timers.is_idle_due(_assigned(expires_at=past, reply_due_at=None, state=rounds.HUMAN), NOW)
    assert timers.is_idle_due(_staff(expires_at=NOW, reply_due_at=None, assignee_id=None, assigned_at=None), NOW)
    assert not timers.is_idle_due(_assigned(expires_at=NOW + MS, reply_due_at=None), NOW)
    assert not timers.is_idle_due(rounds.Conversation(), NOW)


# -- taken back on time ----------------------------------------------------------------------------


def test_the_customers_round_taken_back_goes_back_to_its_group_to_choose():
    row = _assigned()
    outcome = timers.on_time(row, NOW, default_group_id=DEFAULT)
    assert outcome.refused is None and outcome.choose and outcome.tell == rounds.TELL_NOTHING
    assert outcome.row == _customer(group_id=SALES, queued_at=NOW)
    assert outcome.events == (
        rounds.Event(rounds.RECLAIMED, 3, rounds.SYSTEM, from_account_id=JIA, reason=timers.REPLY_TIMEOUT),
    )


def test_the_customers_round_with_no_group_goes_to_the_default_group():
    """Claimed while it waited for its group, then not replied to."""
    outcome = timers.on_time(_assigned(group_id=None), NOW, default_group_id=DEFAULT)
    assert outcome.row == _customer(group_id=DEFAULT, queued_at=NOW)
    assert [(event.kind, event.actor_kind, event.reason) for event in outcome.events] == [
        (rounds.RECLAIMED, rounds.SYSTEM, timers.REPLY_TIMEOUT),
        (rounds.GROUP_SET, rounds.AUTO, rounds.DEFAULT_GROUP),
    ]
    with pytest.raises(ValueError):
        timers.on_time(_assigned(group_id=None), NOW, default_group_id=None)


def test_a_round_not_the_customers_taken_back_ends():
    outcome = timers.on_time(_staff(round_last_replier_id=None), NOW, default_group_id=DEFAULT)
    assert not outcome.choose
    assert outcome.row == rounds.Conversation(round_no=3, last_agent_id=YI)
    assert outcome.events == (
        rounds.Event(rounds.RECLAIMED, 3, rounds.SYSTEM, from_account_id=JIA, reason=timers.REPLY_TIMEOUT),
        rounds.Event(rounds.ROUND_ENDED, 3, rounds.SYSTEM, from_account_id=JIA, reason=timers.REPLY_TIMEOUT),
    )


@pytest.mark.parametrize(
    "row",
    [_assigned(reply_due_at=NOW + MS), _assigned(reply_due_at=None), _customer(group_id=SALES, queued_at=MORNING)],
)
def test_not_due_is_not_taken_back(row):
    outcome = timers.on_time(row, NOW, default_group_id=DEFAULT)
    assert (outcome.refused, outcome.row, outcome.events) == (timers.NOT_DUE, row, ())


# -- ended ---------------------------------------------------------------------------------------


def test_a_day_in_the_queue_ends_the_round():
    row = _customer(group_id=SALES, queued_at=YESTERDAY, last_agent_id=YI)
    outcome = timers.expired(row, NOW, reason=timers.QUEUE_EXPIRED)
    assert outcome.row == rounds.Conversation(round_no=3, last_agent_id=YI)
    assert outcome.events == (rounds.Event(rounds.ROUND_ENDED, 3, rounds.SYSTEM, reason="queue_expired"),)


def test_the_idle_expiry_ends_the_round_keeping_the_last_replier():
    row = _assigned(state=rounds.HUMAN, reply_due_at=None, expires_at=NOW, round_last_replier_id=JIA)
    outcome = timers.expired(row, NOW, reason=timers.IDLE_EXPIRED)
    assert outcome.row == rounds.Conversation(round_no=3, last_agent_id=JIA)
    assert outcome.events == (
        rounds.Event(rounds.ROUND_ENDED, 3, rounds.SYSTEM, from_account_id=JIA, reason="idle_expired"),
    )


def test_not_due_is_not_ended():
    queued = _customer(group_id=SALES, queued_at=YESTERDAY + MS, expires_at=NOW - timedelta(hours=1))
    assert timers.expired(queued, NOW, reason=timers.QUEUE_EXPIRED).refused == timers.NOT_DUE
    # Past `expires_at`, but in the queue: the idle expiry gives way.
    assert timers.expired(queued, NOW, reason=timers.IDLE_EXPIRED).refused == timers.NOT_DUE
    assert timers.expired(rounds.Conversation(), NOW, reason=timers.IDLE_EXPIRED).refused == timers.NOT_DUE
    with pytest.raises(ValueError):
        timers.expired(queued, NOW, reason="handback")


# -- the moment and the limit --------------------------------------------------------------------


@pytest.mark.parametrize("sweep", [timers.group_due, timers.reclaim_due, timers.queue_due, timers.idle_due])
def test_the_moment_and_the_limit_are_checked_before_anything_is_read(sweep):
    with pytest.raises(ValueError):
        sweep(None, now=NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(TypeError):
        sweep(None, now="2026-12-16 10:00:00")
    for limit in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            sweep(None, now=NOW, limit=limit)


# -- failures, and what is never quoted ----------------------------------------------------------


class _Broken:
    """An engine whose every connection fails, MySQL's words quoting a customer's number."""

    def connect(self):
        raise sa.exc.OperationalError("SELECT ...", {}, Exception(2013, f"Lost connection while reading {REF}"))


@pytest.mark.parametrize("sweep", [timers.group_due, timers.reclaim_due, timers.queue_due, timers.idle_due])
def test_a_read_that_fails_names_its_type_and_number_only(sweep):
    with pytest.raises(timers.TimersUnavailable) as raised:
        sweep(_Broken(), now=NOW)
    assert "2013" in str(raised.value)
    assert REF not in str(raised.value) and raised.value.__cause__ is None


def _found(*ids):
    return [timers._Due(id_, 1, 2, JIA) for id_ in ids]


def test_one_row_failing_does_not_hold_up_the_rest_and_quotes_no_customer(monkeypatch, caplog):
    monkeypatch.setattr(timers, "_find", lambda engine, timer, statement, params: _found(101, 102, 103))
    changed = grouping.Result(grouping.QUEUED, grouping.IN_QUEUE, 103)
    answers = {
        101: RuntimeError(f"the customer {REF} said 我要退货"),
        102: grouping.Result(grouping.NOT_DUE, grouping.WITH_COLLEAGUE, 102),
        103: changed,
    }

    def group_when_due(engine, *, tenant_id, conversation_id, now):
        answer = answers[conversation_id]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(grouping, "group_when_due", group_when_due)
    with caplog.at_level(logging.DEBUG, logger="app.workbench.timers"):
        swept = timers.group_due(object(), now=NOW)

    assert (swept.timer, swept.found, swept.done, swept.failed, swept.grouped) == (
        timers.GROUPING, 3, (103,), (101,), (changed,),
    )
    assert "conversation 101" in caplog.text and "RuntimeError" in caplog.text
    assert REF not in caplog.text and "退货" not in caplog.text
    assert REF not in repr(swept)


@pytest.mark.parametrize("sweep", [timers.reclaim_due, timers.queue_due, timers.idle_due])
def test_a_transaction_that_fails_is_listed_and_logged_by_its_type(monkeypatch, caplog, sweep):
    monkeypatch.setattr(timers, "_find", lambda engine, timer, statement, params: _found(201, 202))

    def transaction(engine, work):
        raise sa.exc.OperationalError("UPDATE ...", {}, Exception(1205, f"Lock wait timeout for {REF}"))

    monkeypatch.setattr(operations, "transaction", transaction)
    with caplog.at_level(logging.DEBUG, logger="app.workbench.timers"):
        swept = sweep(object(), now=NOW)

    assert (swept.found, swept.done, swept.failed, swept.reclaimed) == (2, (), (201, 202), ())
    assert "OperationalError" in caplog.text and REF not in caplog.text


def test_the_queue_is_looked_for_a_day_back(monkeypatch):
    seen = []
    monkeypatch.setattr(timers, "_find", lambda engine, timer, statement, params: seen.append(params) or [])
    swept = timers.queue_due(object(), now=NOW + timedelta(microseconds=999), limit=7)
    assert seen == [{"cutoff": YESTERDAY, "limit": 7}]
    assert swept == timers.Swept(timers.QUEUE)
