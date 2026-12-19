"""The workbench's desk without a database (CHAT-TASK-077).

DESIGN_WORKBENCH.md 0.5 section 8, D-11 and 7.3: the overlap the changes look
back by, the arguments refused before anything is read, the fixed errors, and
the writes that are only logged when they fail. What the functions read and
write is test_workbench_desk_db.py's.
"""
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.tenancy import db as tenancy_db
from app.workbench import assignment, desk, views

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
VIEWER = views.Viewer(1, 2, "agent")
# A customer's number, as MySQL's own words could quote it.
REF = "60300770001"


def _database_error() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("SELECT", None, pymysql.err.OperationalError(2013, f"Lost connection at '{REF}'"))


# -- the overlap ------------------------------------------------------------------------------


def test_the_changes_look_five_minutes_back_from_the_moment_given():
    since = NOW - timedelta(minutes=1)
    assert desk.changed_from(since, NOW) == since - timedelta(minutes=5)


def test_a_moment_later_than_now_is_taken_as_now():
    assert desk.changed_from(NOW + timedelta(days=3), NOW) == NOW - timedelta(minutes=5)


@pytest.mark.parametrize(
    "since",
    [datetime.min, datetime(1, 1, 1, 0, 4, 59), datetime(1000, 1, 1, 0, 4, 59, 999000)],
)
def test_a_moment_too_early_for_the_overlap_is_from_the_earliest(since):
    assert desk.changed_from(since, NOW) is None


def test_the_earliest_a_moment_holds_is_still_a_bound():
    assert desk.changed_from(datetime(1000, 1, 1, 0, 5), NOW) == datetime(1000, 1, 1)


def test_the_idle_time_without_settings_is_the_columns_default():
    assert desk.DEFAULT_IDLE_AWAY_SECONDS == 900


# -- the arguments ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call, error",
    [
        (lambda: desk.changes(VIEWER, since="yesterday", now=NOW), TypeError),
        (lambda: desk.changes(VIEWER, since=NOW.replace(tzinfo=timezone.utc), now=NOW), ValueError),
        (lambda: desk.changes(VIEWER, since=NOW, now=None), TypeError),
        (lambda: desk.changes(object(), since=NOW, now=NOW), TypeError),
        (lambda: desk.changes(views.Viewer(1, 2, "owner"), since=NOW, now=NOW), ValueError),
        (lambda: desk.changes(VIEWER, since=NOW, now=NOW, held="7,8"), TypeError),
        (lambda: desk.changes(VIEWER, since=NOW, now=NOW, held=7), TypeError),
        (lambda: desk.changes(VIEWER, since=NOW, now=NOW, held=(7, "8")), TypeError),
        (lambda: desk.changes(VIEWER, since=NOW, now=NOW, held=(True,)), TypeError),
        (lambda: desk.changes(VIEWER, since=NOW, now=NOW, held=(7,) * (desk.CHANGES_LIMIT + 1)), ValueError),
        (lambda: desk.team(views.Viewer(True, 2, "agent"), now=NOW), TypeError),
        (lambda: desk.notices(VIEWER, now=NOW, before="41"), TypeError),
        (lambda: desk.notices(VIEWER, now=NOW, before=True), TypeError),
        (lambda: desk.mark_notice_read(VIEWER, "41", now=NOW), TypeError),
        (lambda: desk.go_online(VIEWER, now=NOW.replace(tzinfo=timezone.utc)), ValueError),
        (lambda: desk.go_away(None, now=NOW), TypeError),
        (lambda: desk.touch(VIEWER, now="now"), TypeError),
    ],
)
def test_bad_arguments_are_refused_before_anything_is_read(call, error):
    with patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("read")) as engine:
        with pytest.raises(error):
            call()
    engine.assert_not_called()


# -- the fixed errors -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call, what",
    [
        (lambda: desk.changes(VIEWER, since=NOW, now=NOW), "read the changes"),
        (lambda: desk.team(VIEWER, now=NOW), "read the team"),
        (lambda: desk.notices(VIEWER, now=NOW), "read the notices"),
        (lambda: desk.mark_notice_read(VIEWER, 41, now=NOW), "mark the notice read"),
        (lambda: desk.go_online(VIEWER, now=NOW), "go online"),
        (lambda: desk.go_away(VIEWER, now=NOW), "go away"),
    ],
)
def test_a_database_error_is_raised_fixed_without_a_customer(call, what, caplog):
    with patch.object(tenancy_db, "runtime_engine", side_effect=_database_error()):
        with pytest.raises(desk.DeskUnavailable) as raised:
            call()
    assert str(raised.value) == f"cannot {what} (OperationalError, MySQL error 2013)"
    assert isinstance(raised.value, views.ViewsUnavailable)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert REF not in caplog.text


def test_no_usable_database_is_raised_fixed_too():
    with patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError(f"no url for {REF}")):
        with pytest.raises(desk.DeskUnavailable) as raised:
            desk.go_online(VIEWER, now=NOW)
    assert str(raised.value) == "cannot go online (InstanceError, MySQL error None)"


# -- the writes only logged -------------------------------------------------------------------


def _warnings(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == desk.__name__ and record.levelno >= logging.WARNING]


def test_an_operation_that_fails_is_logged_in_one_line_and_not_raised(caplog):
    caplog.set_level(logging.WARNING, logger=desk.__name__)
    with patch.object(tenancy_db, "runtime_engine", side_effect=_database_error()):
        assert desk.touch(VIEWER, now=NOW) is False
    [record] = _warnings(caplog)
    message = record.getMessage()
    assert "account 2 of tenant 1" in message and "OperationalError" in message
    assert REF not in caplog.text and "\n" not in message


def test_marking_the_page_seen_failing_still_gives_the_changes(caplog):
    caplog.set_level(logging.WARNING, logger=desk.__name__)
    read = ((), False, (desk.Colleague(2, "jia", "online", 1),), 3, ())
    with (
        patch.object(desk, "_read", return_value=read),
        patch.object(tenancy_db, "runtime_engine", side_effect=_database_error()),
    ):
        found = desk.changes(VIEWER, since=NOW - timedelta(seconds=3), now=NOW)
    assert found == desk.Changes(
        read_at=NOW_MS,
        conversations=(),
        too_many=False,
        colleagues=(desk.Colleague(2, "jia", "online", 1),),
        unread_notices=3,
        marked_seen=False,
    )
    [record] = _warnings(caplog)
    assert "marking the page seen" in record.getMessage() and REF not in caplog.text


def test_going_online_from_away_chooses_for_the_queue_and_its_failure_is_only_logged(caplog):
    caplog.set_level(logging.WARNING, logger=desk.__name__)
    went = desk.PresenceChange(2, was=desk.AWAY, presence=desk.ONLINE)
    with (
        patch.object(desk, "_presence", return_value=went),
        patch.object(tenancy_db, "runtime_engine"),
        patch.object(assignment, "fill_openings", side_effect=_database_error()) as fill,
    ):
        change = desk.go_online(VIEWER, now=NOW)
    fill.assert_called_once()
    assert fill.call_args.kwargs == {"tenant_id": 1, "now": NOW_MS}
    assert change.done and change.presence == desk.ONLINE and change.openings is None
    [record] = _warnings(caplog)
    message = record.getMessage()
    assert "tenant 1" in message and "account 2" in message and "OperationalError" in message
    assert REF not in caplog.text


def test_going_online_from_away_gives_what_choosing_did():
    went = desk.PresenceChange(2, was=desk.AWAY, presence=desk.ONLINE)
    chosen = [assignment.Selection(7, assignment.ASSIGNED, 2, "round_robin")]
    with (
        patch.object(desk, "_presence", return_value=went),
        patch.object(tenancy_db, "runtime_engine"),
        patch.object(assignment, "fill_openings", return_value=chosen),
    ):
        change = desk.go_online(VIEWER, now=NOW)
    assert change.openings == tuple(chosen)


@pytest.mark.parametrize(
    "went",
    [
        desk.PresenceChange(2, was=desk.ONLINE, presence=desk.ONLINE),
        desk.PresenceChange(2, refused=desk.ACCOUNT_DISABLED, was=desk.AWAY, presence=desk.AWAY),
        desk.PresenceChange(2, refused=desk.ACCOUNT_NOT_FOUND),
    ],
)
def test_online_already_or_refused_chooses_nothing(went):
    with (
        patch.object(desk, "_presence", return_value=went),
        patch.object(assignment, "fill_openings") as fill,
    ):
        assert desk.go_online(VIEWER, now=NOW) == went
    fill.assert_not_called()


def test_results_name_no_customer():
    summary = views.Summary(
        id=7, channel_id=3, customer_ref=REF, state="requested", via="customer", since=NOW_MS, hold=False,
        last_message_at=NOW_MS, updated_at=NOW_MS, assignee=None, assigned_at=None, group=None,
        waiting_for_group=False, queued_at=NOW_MS, reply_due_at=None, phone_touched=False, assigning=True,
    )
    found = desk.Changes(NOW_MS, (summary,), False, (), 0, True)
    assert REF not in repr(found)
