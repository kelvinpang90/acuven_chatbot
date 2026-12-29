"""The daily cleanup's rules, without a database (CHAT-TASK-088).

DESIGN_WORKBENCH.md 0.5 sections 3, 7.3 and 12, D-22 and W-16: when it is
due, each tenant's cutoff, which conversation's row goes, what the log line
says, and that one kind failing or the 30 seconds running out leaves the rest
as they should be. Nothing here reaches a database: where a function would,
it is given a stand-in that fails the test if it is touched. The database's
half is test_workbench_retention_db.py. Numbers are plainly examples.

The instance record `clean` reads first is the demo's unless a test says
otherwise; on production the tool calls and the messages follow the seven
(CHAT-TASK-135, DESIGN_RETENTION.md 1.0 sections 3 to 5), and then the
coexistence sync files (CHAT-TASK-136), under COEXISTENCE_DIR in the test's
temporary directory, for the channels a stand-in gives: none unless a test
says otherwise; last, the config changes (CHAT-TASK-137). The originals'
kinds after them (CHAT-TASK-149) are stand-ins here that do nothing and read
nothing, for every test; test_workbench_media_cleanup.py and its _db half test them.
"""
import logging
import os
import shutil
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services import audit
from app.tasks import cleanup_coexistence
from app.tenancy import db as tenancy_db
from app.tenancy import service
from app.workbench import media_cleanup, operations, retention

NOW = datetime(2026, 12, 19, 4, 0, 0)
REF = "60100000088"


class Untouchable:
    """An engine a test says is never used: any attribute fails it."""

    def __getattr__(self, name):
        raise AssertionError(f"the engine was used ({name})")


@pytest.fixture(autouse=True)
def demo(monkeypatch):
    """The instance record, as `clean` reads it before the first kind: the demo's."""
    monkeypatch.setattr(retention, "_instance", lambda engine: "demo")


@pytest.fixture(autouse=True)
def files(monkeypatch, tmp_path):
    """COEXISTENCE_DIR, in the test's temporary directory; the channels, as `clean` reads them: none."""
    root = tmp_path / "coexistence"
    monkeypatch.setattr(settings, "coexistence_dir", str(root))
    monkeypatch.setattr(retention, "_channels", lambda engine: {})
    return root


@pytest.fixture(autouse=True)
def originals(monkeypatch):
    """The originals' kinds and 9's files, as stand-ins that touch neither the database nor a file."""
    for name in ("expire", "give_up", "sweep_files"):
        monkeypatch.setattr(media_cleanup, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(media_cleanup, "message_files", lambda engine, ids: (0, set()))


# The originals' kinds on the demo, and on production.
DEMO_MEDIA = [*retention.DEMO_ONLY, *retention.EVERY_INSTANCE]
PRODUCTION_MEDIA = list(retention.EVERY_INSTANCE)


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


def test_a_record_without_a_tenant_is_kept_the_tenants_default():
    assert retention.DEFAULT_MONTHS == service.DEFAULT_RETENTION_MONTHS


def test_the_default_is_for_no_tenant_alone_never_the_cases_else():
    where, params = retention._audit_due("tool_calls", date(2028, 2, 10), {1: datetime(2027, 8, 10)})
    assert "ELSE" not in where
    assert "tool_calls.tenant_id IS NULL AND tool_calls.created_at < :default_cutoff" in where
    assert params["default_cutoff"] == datetime(2027, 2, 10)
    # The latest of the tenants' and the default's.
    assert params["latest"] == datetime(2027, 8, 10)
    # No tenant with a cutoff: the rows without a tenant all the same.
    where, params = retention._audit_due("tool_calls", date(2028, 2, 10), {})
    assert where.startswith("tool_calls.created_at < :latest AND (tool_calls.created_at < NULL OR")
    assert params == {"default_cutoff": datetime(2027, 2, 10), "latest": datetime(2027, 2, 10)}


def test_the_messages_read_leaves_the_pushed_out_and_both_read_the_earliest_first():
    tool_calls, messages = retention._audit_kinds(date(2028, 2, 10), {1: datetime(2027, 2, 10)})
    assert (tool_calls.name, tool_calls.table, messages.name, messages.table) == (
        retention.TOOL_CALLS, "tool_calls", retention.MESSAGES, "chat_messages"
    )
    assert "crm_pushed" not in tool_calls.where
    assert messages.where.endswith(f" AND NOT {retention._PUSHED}")
    for kind in (tool_calls, messages):
        assert retention._read(kind).text.endswith(f"WHERE {kind.where} ORDER BY created_at, id LIMIT :limit")


# -- the web chat's messages, kept for good (CHAT-TASK-160, DESIGN_WEB_CHAT.md K-3) ------------------


def test_the_messages_leave_the_web_chat_out_and_the_tool_calls_have_no_channel():
    tool_calls, messages = retention._audit_kinds(date(2028, 2, 10), {1: datetime(2027, 2, 10)})
    assert audit.WEBCHAT == "webchat" and audit.WEB == "web"
    assert f" AND {retention._NOT_WEBCHAT} AND " in messages.where and messages.params["webchat"] == audit.WEBCHAT
    assert "channel" not in tool_calls.where.replace("channel_id", "") and "webchat" not in tool_calls.params
    # 9 alone reads on from the batch before's last row; 8 as before.
    assert messages.onward and not tool_calls.onward
    assert retention._read(tool_calls).text.startswith("SELECT id FROM tool_calls WHERE ")
    onward = retention._read(messages, True).text
    assert onward.startswith(f"SELECT id, chat_messages.created_at FROM chat_messages WHERE ({messages.where}) AND ")
    assert onward.endswith(
        "chat_messages.created_at >= CAST(:after_at AS DATETIME(3)) AND (chat_messages.created_at"
        " > CAST(:after_at AS DATETIME(3)) OR chat_messages.id > :after_id) ORDER BY created_at, id LIMIT :limit"
    )


class Reads:
    """An engine whose plain reads give `batches` in turn, each read's text and values kept in `asked`."""

    def __init__(self, batches):
        self.batches = list(batches)
        self.asked = []

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, params):
        self.asked.append((statement.text, dict(params)))
        rows = self.batches.pop(0) if self.batches else []
        return SimpleNamespace(all=lambda: rows)


def test_the_messages_next_batch_is_read_after_the_last_row_and_one_kept_is_counted(monkeypatch):
    [_, messages] = retention._audit_kinds(date(2028, 2, 10), {1: datetime(2027, 2, 10)})
    at, later = datetime(2000, 1, 1, 12, 0, 0), datetime(2000, 1, 1, 12, 0, 0, 1000)
    # Three at the same moment, across the first two batches.
    engine = Reads([[(11, at), (12, at)], [(13, at), (14, later)], []])
    deleted = []

    def transaction(engine, work):
        deleted.append(work.keywords["params"]["ids"])
        return len(deleted[-1])

    monkeypatch.setattr(operations, "transaction", transaction)
    monkeypatch.setattr(media_cleanup, "message_files", lambda engine, ids: (0, {13} & set(ids)))
    # 9 is named in the report only once clean() does it on production.
    report = retention.Cleanup()
    report.deleted[retention.MESSAGES] = 0

    retention._sweep(engine, messages, report, lambda: False)

    assert deleted == [[11, 12], [14]] and report.deleted[retention.MESSAGES] == 3 and report.messages_kept == 1
    [(first, first_params), (second, second_params), (third, third_params)] = engine.asked
    assert ":after_at" not in first and "after_at" not in first_params
    assert ":after_at" in second and (second_params["after_at"], second_params["after_id"]) == (at, 12)
    assert ":after_at" in third and (third_params["after_at"], third_params["after_id"]) == (later, 14)
    assert all(params["webchat"] == audit.WEBCHAT for _, params in engine.asked)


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
    assert report.unfinished == [*retention.KINDS, *DEMO_MEDIA]
    assert report.deleted == dict.fromkeys([*retention.KINDS, *DEMO_MEDIA], 0)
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
    assert report.unfinished == [
        retention.OUTBOUND, retention.EVENTS, retention.UNREAD_NOTICES, retention.CONVERSATIONS, *DEMO_MEDIA
    ]
    assert report.out_of_time


# -- the tool calls and the messages, on production alone (CHAT-TASK-135) ---------------------------


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr(retention, "_instance", lambda engine: retention.PRODUCTION)


@pytest.fixture
def swept(monkeypatch):
    """Every kind of 1 to 6, 8, 9 and 11 recorded by name and one row deleted; 7 recorded; the count of the pushed too."""
    names = []

    def sweep(engine, kind, report, out_of_time):
        names.append(kind.name)
        report.deleted[kind.name] += 1

    monkeypatch.setattr(retention, "_retention", lambda engine, today: {1: CUTOFF})
    monkeypatch.setattr(retention, "_sweep", sweep)
    monkeypatch.setattr(retention, "_conversations", lambda *args: names.append(retention.CONVERSATIONS))
    monkeypatch.setattr(retention, "_pushed_left", lambda *args: names.append("pushed"))
    return names


def test_on_the_demo_the_two_are_not_done_counted_nor_named(swept):
    report = retention.clean(Untouchable(), now=NOW)

    assert swept == list(retention.KINDS)
    assert list(report.deleted) == [*retention.KINDS, *DEMO_MEDIA]
    assert report.line() == (
        "the daily cleanup deleted login_attempts 1, sessions 1, read_notices 1, outbound 1, events 1,"
        " unread_notices 1, conversations 0, media_expired 0, media_given_up 0, media_files 0,"
        " and 0 records with the conversations; left for tomorrow: none; failed: none"
    )


@pytest.mark.parametrize("recorded", [None, "demo", "Production", " production"])
def test_only_an_instance_record_of_production_does_them(swept, monkeypatch, recorded):
    monkeypatch.setattr(retention, "_instance", lambda engine: recorded)
    monkeypatch.setenv(tenancy_db.ENV_VAR, retention.PRODUCTION)

    report = retention.clean(Untouchable(), now=NOW)

    media = DEMO_MEDIA if recorded == "demo" else PRODUCTION_MEDIA
    assert swept == list(retention.KINDS) and list(report.deleted) == [*retention.KINDS, *media]


def test_on_production_the_two_follow_the_seven_then_the_pushed_are_counted(swept, production, monkeypatch):
    monkeypatch.setenv(tenancy_db.ENV_VAR, "demo")

    report = retention.clean(Untouchable(), now=NOW)

    assert swept == [*retention.KINDS, retention.TOOL_CALLS, retention.MESSAGES, "pushed", retention.CONFIG_CHANGES]
    assert list(report.deleted) == [*retention.KINDS, retention.TOOL_CALLS, retention.MESSAGES,
                                    retention.COEXISTENCE_FILES, retention.CONFIG_CHANGES, *PRODUCTION_MEDIA]
    assert (
        "conversations 0, tool_calls 1, messages 1, coexistence_files 0, config_changes 1, media_given_up 0,"
        " media_files 0, and 0 records with the conversations and 0 originals with the messages;"
        in report.line()
    )


def test_example_6_the_instance_record_not_read_fails_the_two_and_does_the_seven(swept, monkeypatch, caplog):
    def broken(engine):
        raise RuntimeError(f"instance of {REF} broke")

    monkeypatch.setattr(retention, "_instance", broken)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert swept == list(retention.KINDS)
    assert report.failed == dict.fromkeys([*retention.PRODUCTION_ONLY, *retention.DEMO_ONLY], "RuntimeError")
    assert list(report.deleted) == [*retention.KINDS, *PRODUCTION_MEDIA]
    assert (
        "failed: tool_calls (RuntimeError), messages (RuntimeError), coexistence_files (RuntimeError),"
        " config_changes (RuntimeError)"
        in report.line()
    )
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert record.levelno == logging.ERROR
    assert "instance record" in record.getMessage() and REF not in record.getMessage()


def test_on_production_the_tenants_retention_not_read_fails_the_two_as_well(swept, production, monkeypatch, caplog):
    def no_retention(engine, today):
        raise RuntimeError(f"tenant of {REF} broke")

    monkeypatch.setattr(retention, "_retention", no_retention)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert swept == [retention.LOGIN_ATTEMPTS, retention.SESSIONS, retention.READ_NOTICES, retention.OUTBOUND]
    assert report.failed == dict.fromkeys(retention.BY_TENANT + retention.PRODUCTION_ONLY, "RuntimeError")
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert "tool_calls, messages, coexistence_files, config_changes are left for tomorrow" in record.getMessage()


def test_one_of_the_two_failing_leaves_the_other_done(swept, production, monkeypatch, caplog):
    def sweep(engine, kind, report, out_of_time):
        swept.append(kind.name)
        if kind.name == retention.TOOL_CALLS:
            raise RuntimeError(f"tool call of {REF} broke")

    monkeypatch.setattr(retention, "_sweep", sweep)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert swept[-4:] == [retention.TOOL_CALLS, retention.MESSAGES, "pushed", retention.CONFIG_CHANGES]
    assert report.failed == {retention.TOOL_CALLS: "RuntimeError"}
    assert all(REF not in record.getMessage() for record in caplog.records)


def test_the_messages_failing_are_not_counted_for_the_crm(swept, production, monkeypatch):
    def sweep(engine, kind, report, out_of_time):
        swept.append(kind.name)
        if kind.name == retention.MESSAGES:
            raise RuntimeError("messages broke")

    monkeypatch.setattr(retention, "_sweep", sweep)

    report = retention.clean(Untouchable(), now=NOW)

    assert swept[-3:] == [retention.TOOL_CALLS, retention.MESSAGES, retention.CONFIG_CHANGES]
    assert report.failed == {retention.MESSAGES: "RuntimeError"}


def test_the_count_for_the_crm_failing_is_a_line_and_no_failure(swept, production, monkeypatch, caplog):
    def broken(*args):
        raise RuntimeError(f"count of {REF} broke")

    monkeypatch.setattr(retention, "_pushed_left", broken)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert report.failed == {}
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert record.levelno == logging.ERROR and REF not in record.getMessage()


def test_on_production_out_of_time_leaves_the_two_as_well_and_counts_nothing(production, monkeypatch):
    moments = iter([0.0])
    monkeypatch.setattr(retention, "_retention", lambda engine, today: {1: CUTOFF})
    monkeypatch.setattr(retention, "_pushed_left", lambda *args: pytest.fail("counted past the 30 seconds"))

    report = retention.clean(Untouchable(), now=NOW, monotonic=lambda: next(moments, retention.SECONDS))

    assert report.out_of_time
    assert report.unfinished == [*retention.KINDS, *retention.PRODUCTION_ONLY, *PRODUCTION_MEDIA]
    assert "left for tomorrow: login_attempts" in report.line()
    assert (
        "messages, coexistence_files, config_changes, media_given_up, media_files (stopped at 30 seconds)"
        in report.line()
    )


# -- the coexistence sync files, on production alone (CHAT-TASK-136) ------------------------------

# Channels 7 and 8 of the first tenant, kept a month: 2026-11-19; 9 of the second, kept 24 months:
# 2024-12-19; 10 of the third, kept 65535 months: no cutoff.
CHANNELS = {"7": 1, "8": 1, "9": 2, "10": 3}
MONTHS = {"7": 1, "8": 1, "9": 24, "10": 65535}
OLD = "history-20000101.jsonl"


@pytest.fixture
def tenants(monkeypatch):
    """The three tenants' cutoffs on NOW, as `clean` reads them, and the channels of each."""
    monkeypatch.setattr(
        retention, "_retention", lambda engine, today: retention.tenant_cutoffs(today, [(1, 1), (2, 24), (3, 65535)])
    )
    monkeypatch.setattr(retention, "_channels", lambda engine: dict(CHANNELS))


def _put(root, *parts):
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"change": {}}\n')
    return path


def _tree(root) -> list[str]:
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*"))


def _file_lines(caplog) -> list[tuple[int, str]]:
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == retention.__name__ and "coexistence" in record.getMessage()
    ]


def test_the_daily_cleanup_deletes_and_keeps_what_the_command_does(
    swept, production, tenants, files, tmp_path, caplog
):
    instance = files / retention.PRODUCTION
    for name in (
        "history-20261118.jsonl",
        "smb_app_state_sync-20261117.jsonl",
        # The cutoff's day, and after: kept.
        "history-20261119.jsonl",
        "history-20261219.jsonl",
        # Not a sync file's name, or not a real day.
        "history-20261301.jsonl",
        "HISTORY-20000101.jsonl",
        f"{OLD}.bak",
        "notes.txt",
    ):
        _put(instance, "7", name)
    # A directory with a sync file's name, a sync file inside it.
    _put(instance, "7", OLD, OLD)
    _put(instance, "9", "history-20241218.jsonl")
    _put(instance, "9", "history-20241219.jsonl")
    _put(instance, "10", "history-00010101.jsonl")
    # A channel the database does not have, one not written as an id is, a file where a channel would be.
    _put(instance, "99", OLD)
    _put(instance, "007", OLD)
    _put(instance, OLD)
    by_hand = tmp_path / "by_hand"
    shutil.copytree(files, by_hand)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)
    command = cleanup_coexistence.clean(by_hand / retention.PRODUCTION, MONTHS, NOW.date())

    assert _tree(files) == _tree(by_hand)
    assert sorted(path.name for path in (instance / "7").iterdir()) == [
        "HISTORY-20000101.jsonl", OLD, f"{OLD}.bak", "history-20261119.jsonl", "history-20261219.jsonl",
        "history-20261301.jsonl", "notes.txt",
    ]
    assert _tree(instance / "9") == ["history-20241219.jsonl"]
    assert _tree(instance / "10") == ["history-00010101.jsonl"]
    assert (command.deleted, command.untouched, command.failed) == (3, 8, 0)
    assert report.deleted[retention.COEXISTENCE_FILES] == 3
    assert report.failed == {} and report.unfinished == []
    assert _file_lines(caplog) == [(
        logging.WARNING,
        "the daily cleanup left 8 coexistence entries untouched: symbolic links, names that are not a sync file"
        " or not a channel of this database; python -m app.tasks.cleanup_coexistence counts them too",
    )]


def _symlink(link, target, *, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symbolic links cannot be made here ({type(error).__name__})")


def test_symbolic_links_are_left_counted_and_not_followed_by_both(
    swept, production, tenants, files, tmp_path_factory, caplog
):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    target_file = _put(elsewhere, OLD)
    target_inside = _put(elsewhere / "channel", OLD)
    instance = files / retention.PRODUCTION
    (instance / "7").mkdir(parents=True)
    _symlink(instance / "7" / "history-20000102.jsonl", target_file)
    # A link where channel 8's directory would be.
    _symlink(instance / "8", elsewhere / "channel", directory=True)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)
    command = cleanup_coexistence.clean(instance, MONTHS, NOW.date())

    assert (instance / "7" / "history-20000102.jsonl").is_symlink() and (instance / "8").is_symlink()
    assert target_file.exists() and target_inside.exists()
    assert report.deleted[retention.COEXISTENCE_FILES] == 0 and report.failed == {}
    assert (command.deleted, command.untouched) == (0, 2)
    [(level, message)] = _file_lines(caplog)
    assert level == logging.WARNING and message.startswith("the daily cleanup left 2 coexistence entries untouched:")


def test_on_the_demo_no_file_is_deleted_nor_named(swept, tenants, files, monkeypatch):
    monkeypatch.setattr(retention, "_channels", lambda engine: pytest.fail("the channels were read on the demo"))
    kept = [_put(files, env, "7", OLD) for env in ("demo", retention.PRODUCTION)]

    report = retention.clean(Untouchable(), now=NOW)

    assert all(path.exists() for path in kept)
    assert list(report.deleted) == [*retention.KINDS, *DEMO_MEDIA]
    assert "coexistence" not in report.line()


def test_the_instance_record_not_read_deletes_no_file_and_does_the_seven(swept, tenants, files, monkeypatch):
    def broken(engine):
        raise RuntimeError("instance broke")

    monkeypatch.setattr(retention, "_instance", broken)
    kept = [_put(files, env, "7", OLD) for env in ("demo", retention.PRODUCTION)]

    report = retention.clean(Untouchable(), now=NOW)

    assert all(path.exists() for path in kept)
    assert swept == list(retention.KINDS)
    assert report.failed[retention.COEXISTENCE_FILES] == "RuntimeError"


def test_the_tenants_retention_not_read_deletes_no_file_and_fails(swept, production, tenants, files, monkeypatch):
    def no_retention(engine, today):
        raise RuntimeError("tenants broke")

    monkeypatch.setattr(retention, "_retention", no_retention)
    old = _put(files, retention.PRODUCTION, "7", OLD)

    report = retention.clean(Untouchable(), now=NOW)

    assert old.exists()
    assert report.failed[retention.COEXISTENCE_FILES] == "RuntimeError"


def test_the_channels_not_read_delete_no_file_fail_and_the_rest_are_done(
    swept, production, tenants, files, monkeypatch, caplog
):
    def broken(engine):
        raise RuntimeError(f"channel of {REF} broke")

    monkeypatch.setattr(retention, "_channels", broken)
    old = _put(files, retention.PRODUCTION, "7", OLD)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert old.exists()
    assert swept == [*retention.KINDS, *retention.AUDIT, "pushed", retention.CONFIG_CHANGES]
    assert report.failed == {retention.COEXISTENCE_FILES: "RuntimeError"}
    assert all(REF not in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("missing", ["instance", "root"])
def test_no_directory_is_no_files_and_no_failure(swept, production, tenants, files, missing):
    if missing == "instance":
        _put(files, "demo", "7", OLD)

    report = retention.clean(Untouchable(), now=NOW)

    assert report.deleted[retention.COEXISTENCE_FILES] == 0
    assert report.failed == {} and report.unfinished == []


def test_a_tenant_without_a_cutoff_has_no_file_deleted_and_no_failure(swept, production, tenants, files):
    kept = [_put(files, retention.PRODUCTION, "10", name) for name in ("history-00010101.jsonl", OLD)]

    report = retention.clean(Untouchable(), now=NOW)

    assert all(path.exists() for path in kept)
    assert report.deleted[retention.COEXISTENCE_FILES] == 0 and report.failed == {}


def test_a_file_not_deleted_is_a_line_the_rest_go_and_it_fails(
    swept, production, tenants, files, monkeypatch, caplog
):
    stuck = _put(files, retention.PRODUCTION, "7", OLD)
    others = [_put(files, retention.PRODUCTION, "7", "history-20000102.jsonl"),
              _put(files, retention.PRODUCTION, "9", OLD)]
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if os.fspath(path) == str(stuck):
            raise PermissionError(13, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    with caplog.at_level(logging.INFO, logger=retention.__name__), monkeypatch.context() as patched:
        patched.setattr(os, "unlink", unlink)
        report = retention.clean(Untouchable(), now=NOW)

    assert stuck.exists() and not any(path.exists() for path in others)
    assert report.deleted[retention.COEXISTENCE_FILES] == 2
    assert report.failed == {retention.COEXISTENCE_FILES: "PermissionError"}
    [(level, message)] = _file_lines(caplog)
    assert level == logging.ERROR
    assert f"7/{OLD}" in message and "PermissionError" in message and str(files) not in message


def test_a_channels_directory_not_read_is_a_line_the_other_channels_go_and_it_fails(
    swept, production, tenants, files, monkeypatch, caplog
):
    unreadable = files / retention.PRODUCTION / "7"
    kept = _put(unreadable, OLD)
    gone = _put(files, retention.PRODUCTION, "9", OLD)
    real_scandir = os.scandir

    def scandir(path=".", *args, **kwargs):
        if os.fspath(path) == str(unreadable):
            raise PermissionError(13, "Permission denied")
        return real_scandir(path, *args, **kwargs)

    with caplog.at_level(logging.INFO, logger=retention.__name__), monkeypatch.context() as patched:
        patched.setattr(os, "scandir", scandir)
        report = retention.clean(Untouchable(), now=NOW)

    assert kept.exists() and not gone.exists()
    assert report.deleted[retention.COEXISTENCE_FILES] == 1
    assert report.failed == {retention.COEXISTENCE_FILES: "PermissionError"}
    [(level, message)] = _file_lines(caplog)
    assert level == logging.ERROR
    assert "channel 7 (PermissionError)" in message and str(files) not in message and OLD not in message


def test_at_30_seconds_the_files_stop_and_the_rest_go_the_next_day(swept, production, tenants, files):
    old = [_put(files, retention.PRODUCTION, "7", f"history-2000010{day}.jsonl") for day in (1, 2, 3)]
    # The deadline, then before the first file; before the second, 30 seconds have gone.
    moments = iter([0.0, 0.0])

    report = retention.clean(Untouchable(), now=NOW, monotonic=lambda: next(moments, retention.SECONDS))

    assert report.out_of_time
    assert report.unfinished == [retention.COEXISTENCE_FILES, retention.CONFIG_CHANGES, *PRODUCTION_MEDIA]
    assert report.deleted[retention.COEXISTENCE_FILES] == 1
    assert [path.exists() for path in old] == [False, True, True]
    assert (
        "left for tomorrow: coexistence_files, config_changes, media_given_up, media_files (stopped at 30 seconds)"
        in report.line()
    )

    report = retention.clean(Untouchable(), now=NOW + timedelta(days=1), monotonic=lambda: 0.0)

    assert not report.out_of_time and report.unfinished == []
    assert report.deleted[retention.COEXISTENCE_FILES] == 2
    assert not any(path.exists() for path in old)


# -- the config changes, on production alone (CHAT-TASK-137) ------------------------------------


def test_a_config_change_goes_by_its_tenants_cutoff_alone_never_without_a_tenant():
    kind = retention._config_change_kind({1: CUTOFF, 2: datetime(2026, 11, 19)})

    assert (kind.name, kind.table, kind.order) == (retention.CONFIG_CHANGES, "config_change", "id")
    assert kind.where.startswith("tenant_id IS NOT NULL AND created_at < CASE tenant_id WHEN :tenant_0 ")
    assert "ELSE" not in kind.where and "default" not in kind.where
    assert kind.params == {"tenant_0": 1, "cutoff_0": CUTOFF, "tenant_1": 2, "cutoff_1": datetime(2026, 11, 19)}
    assert retention._read(kind).text.endswith(f"WHERE {kind.where} ORDER BY id LIMIT :limit")
    # No tenant with a cutoff: nothing can be.
    assert retention._config_change_kind({}).where == "tenant_id IS NOT NULL AND created_at < NULL"


def test_on_the_demo_the_config_changes_are_not_done_counted_nor_named(swept):
    report = retention.clean(Untouchable(), now=NOW)

    assert retention.CONFIG_CHANGES not in swept and retention.CONFIG_CHANGES not in report.deleted
    assert "config_changes" not in report.line()


def test_the_config_changes_failing_are_one_line_and_the_rest_are_done(swept, production, monkeypatch, caplog):
    def sweep(engine, kind, report, out_of_time):
        swept.append(kind.name)
        if kind.name == retention.CONFIG_CHANGES:
            raise RuntimeError(f"change of {REF} broke")
        report.deleted[kind.name] += 1

    monkeypatch.setattr(retention, "_sweep", sweep)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert swept == [*retention.KINDS, *retention.AUDIT, "pushed", retention.CONFIG_CHANGES]
    assert report.failed == {retention.CONFIG_CHANGES: "RuntimeError"}
    assert report.deleted[retention.TOOL_CALLS] == 1 and report.deleted[retention.CONFIG_CHANGES] == 0
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert record.levelno == logging.ERROR
    assert "config_changes" in record.getMessage() and REF not in record.getMessage()
