"""The background loop that ends lapsed takeovers (CHAT-TASK-034).

DESIGN_WORKBENCH.md D-1, D-10 and 7.3: every 5 seconds, what has lapsed is put
back with the bot, so it stops counting as anybody's. Nobody is told -- a lapse
never was. No test here waits the 5 seconds: each calls one round itself, or
runs the loop with a `sleep` that stops it.

Conftest's `_no_expiry_loop` replaces `start_expiry_loop` in every test, so no
lifespan leaves a thread behind; the real one is taken here, at import, before
any fixture has run. The unit tests run on conftest's conversation store in
memory; the ones marked `integration` on a real MySQL. Numbers are plainly
examples.
"""
import logging
import threading
import time
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.console import events
from app.conversations import rules, store
from app.main import create_app
from app.services import crm_events, handover
from app.services.user_store import user_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_conversation_store import channels  # noqa: F401

START_EXPIRY_LOOP = handover.start_expiry_loop

LAPSED = "60100000001"
FRESH = "60100000002"
EXAMPLE_MYSQL_URL = "mysql://app:not-a-real-password@db.example.test:3306/chatbot"


class Stop(Exception):
    """Raised by a test's `sleep` to end `run_expiry_forever`."""


def _taken_over(identifier: str, *, idle_for: float = 0.0):
    """A customer a person took over `idle_for` seconds ago."""
    profile = user_store.get_or_create(identifier)
    user_store.save(profile)
    with patch("app.services.handover.time.time", return_value=time.time() - idle_for):
        assert handover.begin(user_store.get(identifier))
    return user_store.get(identifier)


def _lapsed(identifier: str = LAPSED):
    return _taken_over(identifier, idle_for=settings.handover_idle_seconds + 60)


def _row(conversations, identifier: str):
    return conversations.row(resolve.filing_channel().id, identifier)


def _lines(caplog) -> list[tuple[int, str]]:
    """What this module's logger said, as (level, message)."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == handover.__name__]


# --- one round ------------------------------------------------------------------


def test_a_round_ends_the_lapsed_and_leaves_the_rest(conversations):
    _lapsed()
    fresh = _taken_over(FRESH)
    before = _row(conversations, FRESH)

    assert handover.end_expired_round() == 1

    lapsed = _row(conversations, LAPSED)
    assert (lapsed.state, lapsed.since, lapsed.last_human_at, lapsed.expires_at) == ("ai", None, None, None)
    assert _row(conversations, FRESH) == before
    assert handover.active(fresh)


def test_a_round_with_nothing_lapsed_ends_nothing(conversations):
    _taken_over(FRESH)
    assert handover.end_expired_round() == 0
    assert rules.held(_row(conversations, FRESH))


def test_a_round_asks_for_now_in_local_time_and_at_most_500():
    with patch.object(store, "end_expired", return_value=0) as end_expired:
        before = datetime.now()
        handover.end_expired_round()
        after = datetime.now()
    ((now, limit), _) = end_expired.call_args
    assert now.tzinfo is None
    assert before <= now <= after
    assert limit == 500


def test_ending_a_lapsed_takeover_tells_neither_the_crm_nor_the_console(conversations):
    _lapsed()
    with patch.object(crm_events, "enqueue") as enqueue, patch.object(events, "emit") as emit:
        assert handover.end_expired_round() == 1
    enqueue.assert_not_called()
    emit.assert_not_called()


def test_a_round_that_ended_some_says_how_many_and_not_whose(conversations, caplog):
    _lapsed()
    with caplog.at_level(logging.INFO, logger="app.services.handover"):
        handover.end_expired_round()
    assert _lines(caplog) == [(logging.INFO, "ended 1 lapsed takeovers")]


def test_a_round_that_ended_none_says_nothing(conversations, caplog):
    with caplog.at_level(logging.INFO, logger="app.services.handover"):
        handover.end_expired_round()
    assert _lines(caplog) == []


# --- a round that fails ---------------------------------------------------------


def test_a_round_the_database_refuses_is_one_error_and_the_next_round_runs(conversations, caplog):
    _lapsed()
    conversations.fail_writes = True

    with caplog.at_level(logging.INFO, logger="app.services.handover"):
        assert handover.end_expired_round() == 0
    assert [level for level, _ in _lines(caplog)] == [logging.ERROR]
    assert rules.held(_row(conversations, LAPSED))

    conversations.fail_writes = False
    assert handover.end_expired_round() == 1
    assert _row(conversations, LAPSED).state == "ai"


def test_an_unexpected_error_is_one_line_without_its_words(caplog):
    failure = RuntimeError(f"row of {LAPSED} broke")
    with patch.object(store, "end_expired", side_effect=failure), \
            caplog.at_level(logging.INFO, logger="app.services.handover"):
        assert handover.end_expired_round() == 0
    [(level, message)] = _lines(caplog)
    assert level == logging.ERROR
    assert LAPSED not in message


def test_the_loop_runs_on_after_a_round_fails_and_waits_5_seconds_between():
    outcomes = iter([RuntimeError("a bug"), store.ConversationUnavailable("cannot end"), 3])
    calls = []

    def end_expired(now, limit):
        calls.append("end_expired")
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def run_round(*, now):
        calls.append("workbench")
        if calls.count("workbench") == 2:
            raise RuntimeError("a bug in the workbench's part")

    def tell(now):
        calls.append("waiting")
        if calls.count("waiting") == 3:
            raise RuntimeError("a bug in telling a colleague")

    def run_daily(*, now):
        calls.append("cleanup")
        if calls.count("cleanup") == 1:
            raise RuntimeError("a bug in the daily cleanup")

    slept = []

    def sleep(seconds):
        calls.append("sleep")
        slept.append(seconds)
        if len(slept) == 3:
            raise Stop

    # The daily cleanup a stand-in too: whatever the hour, this test reaches no database.
    with patch.object(store, "end_expired", side_effect=end_expired), \
            patch.object(handover.workbench_loop, "run_round", side_effect=run_round), \
            patch.object(handover.person_notice, "tell", side_effect=tell), \
            patch.object(handover.retention, "run_daily", side_effect=run_daily), \
            pytest.raises(Stop):
        handover.run_expiry_forever(sleep=sleep)

    # The lapsed takeovers first, the workbench's part, the customers waiting, the daily cleanup, then
    # the sleep: each round, whatever failed.
    assert calls == ["end_expired", "workbench", "waiting", "cleanup", "sleep"] * 3
    assert slept == [5.0, 5.0, 5.0]


# --- the workbench's part (CHAT-TASK-065) -----------------------------------------


def test_the_workbench_part_is_given_now_in_local_time():
    with patch.object(handover.workbench_loop, "run_round") as run_round:
        before = datetime.now()
        handover.workbench_round()
        after = datetime.now()
    ((), kwargs) = run_round.call_args
    assert set(kwargs) == {"now"}
    assert kwargs["now"].tzinfo is None
    # A millisecond either way: the moment is read through a float of seconds, not from datetime.now().
    assert before - timedelta(milliseconds=1) <= kwargs["now"] <= after + timedelta(milliseconds=1)


def test_the_workbench_part_failing_is_one_line_without_its_words(caplog):
    failure = RuntimeError(f"conversation of {LAPSED} broke")
    with patch.object(handover.workbench_loop, "run_round", side_effect=failure), \
            caplog.at_level(logging.INFO, logger="app.services.handover"):
        handover.workbench_round()
    [(level, message)] = _lines(caplog)
    assert level == logging.ERROR
    assert "RuntimeError" in message and LAPSED not in message


def test_without_a_database_the_workbench_part_does_nothing_and_raises_nothing(caplog):
    # Whatever engine a test before built for its own MYSQL_URL is not this one's.
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", ""), \
            patch.object(handover.workbench_loop.timers, "group_due") as group_due, \
            caplog.at_level(logging.INFO, logger="app.workbench.loop"):
        handover.workbench_round()
    group_due.assert_not_called()
    assert [record.levelno for record in caplog.records if record.name == "app.workbench.loop"] == [logging.ERROR]


# --- the customers waiting for a person ----------------------------------------------


def test_telling_a_colleague_is_given_now_in_local_time():
    with patch.object(handover.person_notice, "tell") as tell:
        before = datetime.now()
        handover.person_notice_round()
        after = datetime.now()
    ((at,), kwargs) = tell.call_args
    assert kwargs == {} and at.tzinfo is None
    assert before - timedelta(milliseconds=1) <= at <= after + timedelta(milliseconds=1)


def test_telling_a_colleague_failing_is_one_line_without_its_words(caplog):
    failure = RuntimeError(f"conversation of {LAPSED} broke")
    with patch.object(handover.person_notice, "tell", side_effect=failure), \
            caplog.at_level(logging.INFO, logger="app.services.handover"):
        handover.person_notice_round()
    [(level, message)] = _lines(caplog)
    assert level == logging.ERROR
    assert "RuntimeError" in message and LAPSED not in message


# --- the daily cleanup (CHAT-TASK-088) ---------------------------------------------


def test_the_daily_cleanup_is_given_now_in_local_time():
    with patch.object(handover.retention, "run_daily") as run_daily:
        before = datetime.now()
        handover.retention_round()
        after = datetime.now()
    ((), kwargs) = run_daily.call_args
    assert set(kwargs) == {"now"}
    assert kwargs["now"].tzinfo is None
    assert before - timedelta(milliseconds=1) <= kwargs["now"] <= after + timedelta(milliseconds=1)


def test_the_daily_cleanup_failing_is_one_line_without_its_words(caplog):
    failure = RuntimeError(f"conversation of {LAPSED} broke")
    with patch.object(handover.retention, "run_daily", side_effect=failure), \
            caplog.at_level(logging.INFO, logger="app.services.handover"):
        handover.retention_round()
    [(level, message)] = _lines(caplog)
    assert level == logging.ERROR
    assert "RuntimeError" in message and LAPSED not in message


def test_before_four_the_daily_cleanup_asks_for_no_database():
    # 03:59 on the loop's clock, whatever the hour the test runs at.
    at = datetime(2026, 12, 19, 3, 59, 59).timestamp()
    with patch.object(handover, "_now", return_value=at), \
            patch.object(tenancy_db, "runtime_engine") as runtime_engine:
        handover.retention_round()
    runtime_engine.assert_not_called()


# --- the thread -----------------------------------------------------------------


def test_without_mysql_url_no_thread_is_started(caplog):
    with patch.object(settings, "mysql_url", ""), \
            patch.object(handover, "_expiry_thread", None), \
            patch.object(handover.threading, "Thread") as thread, \
            caplog.at_level(logging.INFO, logger="app.services.handover"):
        assert START_EXPIRY_LOOP() is None
    thread.assert_not_called()
    [(_, message)] = _lines(caplog)
    assert "MYSQL_URL" in message


def test_one_running_loop_is_not_started_twice():
    release = threading.Event()

    def waits(sleep=None):
        release.wait(10)

    with patch.object(settings, "mysql_url", EXAMPLE_MYSQL_URL), \
            patch.object(handover, "_expiry_thread", None), \
            patch.object(handover, "run_expiry_forever", waits):
        first = START_EXPIRY_LOOP()
        try:
            assert first is not None and first.is_alive() and first.daemon
            assert START_EXPIRY_LOOP() is first
        finally:
            release.set()
            first.join(10)
    assert not first.is_alive()


def test_the_lifespan_starts_the_loop_right_after_the_crm_events():
    started = []
    with patch.object(settings, "mysql_url", EXAMPLE_MYSQL_URL), \
            patch.object(crm_events, "start", side_effect=lambda: started.append("crm events")), \
            patch.object(handover, "start_expiry_loop", MagicMock(side_effect=lambda: started.append("expiry"))):
        with TestClient(create_app()):
            pass
    assert started == ["crm events", "expiry"]


# --- against a real MySQL -------------------------------------------------------


def _request(idle: float):
    return partial(rules.request, via="customer", idle_seconds=idle)


@pytest.mark.integration
def test_a_round_ends_the_lapsed_rows_of_every_channel_and_leaves_the_rest(channels):  # noqa: F811
    _, [first, second] = channels
    now = datetime.now()
    two_hours_ago = now - timedelta(hours=2)
    store.change(first, LAPSED, _request(60.0), two_hours_ago)
    store.change(second, LAPSED, _request(60.0), two_hours_ago)
    _, fresh = store.change(first, FRESH, _request(86400.0), now)

    assert handover.end_expired_round() == 2

    assert store.get(first, LAPSED) == rules.Handover(state="ai", round_no=1)
    assert store.get(second, LAPSED) == rules.Handover(state="ai", round_no=1)
    assert store.get(first, FRESH) == fresh
    assert handover.end_expired_round() == 0
