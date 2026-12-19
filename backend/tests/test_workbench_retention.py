"""The daily cleanup's rules, without a database (CHAT-TASK-088).

DESIGN_WORKBENCH.md 0.5 sections 3, 7.3 and 12, D-22 and W-16: when it is
due, each tenant's cutoff, which conversation's row goes, what the log line
says, and that one kind failing or the 30 seconds running out leaves the rest
as they should be. Nothing here reaches a database: where a function would,
it is given a stand-in that fails the test if it is touched. The database's
half is test_workbench_retention_db.py. Numbers are plainly examples.
"""
import logging
from datetime import date, datetime, timedelta

import pytest

from app.tasks import cleanup_coexistence
from app.tenancy import db as tenancy_db
from app.workbench import retention

NOW = datetime(2026, 12, 19, 4, 0, 0)
REF = "60100000088"


class Untouchable:
    """An engine a test says is never used: any attribute fails it."""

    def __getattr__(self, name):
        raise AssertionError(f"the engine was used ({name})")


# -- when it is due ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "done_on", "expected"),
    [
        (datetime(2026, 12, 19, 3, 59, 59, 999000), None, False),
        (datetime(2026, 12, 19, 4, 0, 0), None, True),
        (datetime(2026, 12, 19, 23, 59, 59), None, True),
        (datetime(2026, 12, 19, 4, 0, 0), date(2026, 12, 18), True),
        (datetime(2026, 12, 19, 4, 0, 0), date(2026, 12, 19), False),
        (datetime(2026, 12, 19, 12, 0, 0), date(2026, 12, 19), False),
        # A day after tomorrow's on the record (a clock put back) is not done again.
        (datetime(2026, 12, 19, 12, 0, 0), date(2026, 12, 20), False),
        (datetime(2026, 12, 20, 0, 0, 0), date(2026, 12, 19), False),
        (datetime(2026, 12, 20, 4, 0, 0), date(2026, 12, 19), True),
    ],
)
def test_due_from_four_on_a_day_not_done_yet(now, done_on, expected):
    assert retention.due(now, done_on) is expected


def test_before_four_nothing_is_read_not_even_the_engine(monkeypatch):
    def no_engine():
        raise AssertionError("the runtime engine was asked for")

    monkeypatch.setattr(tenancy_db, "runtime_engine", no_engine)
    assert retention.run_daily(now=datetime(2026, 12, 19, 3, 59)) is None
    assert retention.run_daily(Untouchable(), now=datetime(2026, 12, 19, 3, 59, 59)) is None


def test_a_database_that_cannot_be_had_is_one_line_and_nothing_done(monkeypatch, caplog):
    def no_engine():
        raise tenancy_db.InstanceError(f"no database for {REF}")

    monkeypatch.setattr(tenancy_db, "runtime_engine", no_engine)
    with caplog.at_level(logging.INFO, logger=retention.__name__):
        assert retention.run_daily(now=NOW) is None
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert record.levelno == logging.ERROR
    assert "InstanceError" in record.getMessage() and REF not in record.getMessage()


# -- each tenant's cutoff ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("today", "months", "expected"),
    [
        (date(2026, 12, 19), 12, datetime(2025, 12, 19)),
        (date(2026, 12, 19), 0, datetime(2026, 12, 19)),
        (date(2026, 12, 19), 1, datetime(2026, 11, 19)),
        # The month's last day when it is shorter.
        (date(2026, 3, 31), 1, datetime(2026, 2, 28)),
        (date(2028, 3, 31), 1, datetime(2028, 2, 29)),
        (date(2026, 12, 31), 1, datetime(2026, 11, 30)),
        (date(2026, 5, 31), 3, datetime(2026, 2, 28)),
        (date(2026, 1, 15), 1, datetime(2025, 12, 15)),
        # Back as far as January of the year 1, and no further.
        (date(2026, 12, 19), 2025 * 12 + 11, datetime(1, 1, 19)),
        (date(2026, 12, 19), 2025 * 12 + 12, None),
        (date(2026, 12, 19), 65535, None),
    ],
)
def test_a_tenants_cutoff_is_the_coexistence_cleanups_day_from_its_midnight(today, months, expected):
    assert retention.tenant_cutoff(today, months) == expected
    day = cleanup_coexistence.cutoff(today, months)
    assert (None if day is None else datetime(day.year, day.month, day.day)) == expected


def test_a_tenant_whose_cutoff_does_not_fit_in_the_years_is_left_out():
    cutoffs = retention.tenant_cutoffs(date(2026, 12, 31), [(1, 12), (2, 1), (3, 65535)])
    assert cutoffs == {1: datetime(2025, 12, 31), 2: datetime(2026, 11, 30)}


# -- which conversation's row goes ------------------------------------------------------------

CUTOFF = datetime(2025, 12, 19)
MS = timedelta(milliseconds=1)


def _conversation(**values):
    row = {"state": "ai", "crm_pushed": 0, "updated_at": CUTOFF - MS, "last_message_at": None}
    return {**row, **values}


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_conversation(), True),
        (_conversation(updated_at=CUTOFF), False),
        (_conversation(last_message_at=CUTOFF - MS), True),
        (_conversation(last_message_at=CUTOFF), False),
        # A message long ago, but claimed and handed back yesterday: kept.
        (_conversation(last_message_at=CUTOFF - timedelta(days=400), updated_at=NOW - timedelta(days=1)), False),
        # A round going on, or lapsed and not ended: kept, however old.
        (_conversation(state="human"), False),
        (_conversation(state="requested", last_message_at=CUTOFF - timedelta(days=400)), False),
        # Pushed to the CRM: kept, however old, for the task that deletes its messages (CHAT-TASK-101).
        (_conversation(crm_pushed=1), False),
        (_conversation(crm_pushed=True, last_message_at=CUTOFF - timedelta(days=400)), False),
    ],
)
def test_a_conversations_row_goes_with_the_ai_and_both_moments_before_the_cutoff(row, expected):
    assert retention.conversation_expired(row, CUTOFF) is expected


# -- the line in the log ------------------------------------------------------------------------


def test_the_line_names_each_kind_with_its_count_what_is_left_and_what_failed():
    report = retention.Cleanup()
    report.deleted[retention.LOGIN_ATTEMPTS] = 3
    report.deleted[retention.CONVERSATIONS] = 2
    report.attached = 5
    report.unfinished.append(retention.EVENTS)
    report.failed[retention.SESSIONS] = "OperationalError"
    report.failed_conversations.append(41)

    line = report.line()

    assert "login_attempts 3" in line and "conversations 2" in line and "sessions 0" in line
    assert "5 records with the conversations" in line
    assert "left for tomorrow: events;" in line
    assert "sessions (OperationalError)" in line and "conversations 41" in line


def test_a_clean_day_says_none_left_and_none_failed():
    line = retention.Cleanup().line()
    assert "left for tomorrow: none;" in line and line.endswith("failed: none")


# -- one kind failing, and the 30 seconds -------------------------------------------------------


def test_one_kind_failing_is_one_line_and_the_others_are_all_done(monkeypatch, caplog):
    swept = []

    def sweep(engine, kind, report, out_of_time):
        swept.append(kind.name)
        if kind.name == retention.SESSIONS:
            raise RuntimeError(f"session of {REF} broke")
        report.deleted[kind.name] += 1

    def conversations(engine, cutoffs, report, out_of_time):
        swept.append(retention.CONVERSATIONS)

    monkeypatch.setattr(retention, "_retention", lambda engine, today: {1: CUTOFF})
    monkeypatch.setattr(retention, "_sweep", sweep)
    monkeypatch.setattr(retention, "_conversations", conversations)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert swept == list(retention.KINDS)
    assert report.failed == {retention.SESSIONS: "RuntimeError"}
    assert report.deleted[retention.LOGIN_ATTEMPTS] == 1 and report.deleted[retention.UNREAD_NOTICES] == 1
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert record.levelno == logging.ERROR
    assert "sessions" in record.getMessage() and REF not in record.getMessage()


def test_the_tenants_retention_not_read_leaves_their_three_kinds_and_does_the_rest(monkeypatch, caplog):
    swept = []

    def no_retention(engine, today):
        raise RuntimeError(f"tenant of {REF} broke")

    monkeypatch.setattr(retention, "_retention", no_retention)
    monkeypatch.setattr(retention, "_sweep", lambda engine, kind, report, out_of_time: swept.append(kind.name))
    monkeypatch.setattr(
        retention, "_conversations", lambda *args: pytest.fail("the conversations were read without a retention")
    )

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert swept == [retention.LOGIN_ATTEMPTS, retention.SESSIONS, retention.READ_NOTICES, retention.OUTBOUND]
    assert report.failed == dict.fromkeys(retention.BY_TENANT, "RuntimeError")
    assert all(REF not in record.getMessage() for record in caplog.records)


def test_out_of_time_before_the_first_batch_leaves_every_kind_for_tomorrow_and_reads_nothing(monkeypatch):
    moments = iter([0.0])

    def monotonic():
        # The deadline is set at 0; every look after it is past 30 seconds.
        return next(moments, retention.SECONDS)

    monkeypatch.setattr(retention, "_retention", lambda engine, today: {1: CUTOFF})

    report = retention.clean(Untouchable(), now=NOW, monotonic=monotonic)

    assert report.out_of_time
    assert report.unfinished == list(retention.KINDS)
    assert report.deleted == dict.fromkeys(retention.KINDS, 0)
    assert "(stopped at 30 seconds)" in report.line()


def test_the_30_seconds_are_measured_from_the_start_on_the_clock_given(monkeypatch):
    moments = iter([100.0, 100.0, 100.0, 129.9, 130.0])
    swept = []

    def sweep(engine, kind, report, out_of_time):
        if out_of_time():
            report.unfinished.append(kind.name)
            return
        swept.append(kind.name)

    monkeypatch.setattr(retention, "_retention", lambda engine, today: {})
    monkeypatch.setattr(retention, "_sweep", sweep)
    monkeypatch.setattr(retention, "_conversations", lambda *args: pytest.fail("past the 30 seconds"))

    report = retention.clean(Untouchable(), now=NOW, monotonic=lambda: next(moments))

    assert swept == [retention.LOGIN_ATTEMPTS, retention.SESSIONS, retention.READ_NOTICES]
    assert report.unfinished == [retention.OUTBOUND, retention.EVENTS, retention.UNREAD_NOTICES, retention.CONVERSATIONS]
    assert report.out_of_time
