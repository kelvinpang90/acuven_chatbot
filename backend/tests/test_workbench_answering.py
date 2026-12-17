"""Whether the AI answers on a channel that assigns, without a database (CHAT-TASK-062).

DESIGN_WORKBENCH.md 0.4 sections 6.1 and 7.4, D-1 and D-23: each of 6.1's rows
as `answering.situation` sees it, and the one question the webhook asks,
`answering.silent`, with the conversation's read and the existing handover
service stood in for. A database that cannot be read is here with an engine
that fails; reading a real one is test_workbench_answering_db.py. Numbers are
plainly examples.
"""
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
import sqlalchemy as sa

from app.services import handover
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import answering
from app.workbench.rounds import Conversation

NOW = datetime(2026, 12, 17, 10, 0, 0)
BEFORE = NOW - timedelta(hours=1)
SOON = NOW + timedelta(hours=1)
NUMBER = "60123450001"


def _requested(**values) -> Conversation:
    """A round the customer asked for, going on until SOON."""
    row = {
        "state": "requested",
        "via": "customer",
        "since": NOW - timedelta(hours=2),
        "expires_at": SOON,
        "round_no": 3,
        "round_origin": "customer",
        "group_id": 1,
    }
    return Conversation(**{**row, **values})


def _human(**values) -> Conversation:
    """A round a colleague has acted in, going on until SOON."""
    row = {
        "state": "human",
        "via": "workbench",
        "since": NOW - timedelta(hours=2),
        "last_human_at": NOW - timedelta(minutes=5),
        "expires_at": SOON,
        "round_no": 3,
        "round_origin": "staff",
    }
    return Conversation(**{**row, **values})


# --- 6.1, row by row


def test_no_row_is_no_round_and_answered():
    assert answering.situation(Conversation(), NOW) == answering.NO_ROUND
    assert answering.answers(answering.NO_ROUND)


def test_a_round_ended_is_no_round_and_answered():
    row = Conversation(round_no=4, last_agent_id=8)

    assert answering.situation(row, NOW) == answering.NO_ROUND


def test_waiting_for_its_group_with_the_menu_out_is_not_answered():
    """The message is for setting the group (7.4 step 2); not the AI's to answer as it stands."""
    row = _requested(group_id=None, grouping_due_at=SOON, menu_options=(4, 5))

    assert answering.situation(row, NOW) == answering.MENU_OUT
    assert not answering.answers(answering.MENU_OUT)


def test_waiting_for_its_group_with_the_menu_not_yet_out_is_only_recorded():
    row = _requested(group_id=None, grouping_due_at=SOON)

    assert answering.situation(row, NOW) == answering.JUDGING
    assert not answering.answers(answering.JUDGING)


def test_an_empty_menu_is_no_menu_out():
    row = _requested(group_id=None, grouping_due_at=SOON, menu_options=())

    assert answering.situation(row, NOW) == answering.JUDGING


def test_waiting_for_its_group_goes_on_past_its_expiry():
    row = _requested(group_id=None, grouping_due_at=BEFORE, menu_options=(4,), expires_at=BEFORE)

    assert answering.situation(row, NOW) == answering.MENU_OUT


def test_queued_is_answered():
    row = _requested(queued_at=NOW - timedelta(minutes=30))

    assert answering.situation(row, NOW) == answering.QUEUED
    assert answering.answers(answering.QUEUED)


def test_queued_past_its_expiry_is_still_queued_and_answered():
    """A day in the queue that the loop has not ended yet is still going on (7.3)."""
    row = _requested(queued_at=NOW - timedelta(hours=25), expires_at=BEFORE)

    assert answering.situation(row, NOW) == answering.QUEUED


def test_queued_with_the_state_human_is_still_answered():
    """6.2's example: a colleague replied, then transferred it to a group with nobody in."""
    row = _human(round_origin="customer", group_id=2, queued_at=NOW - timedelta(minutes=1))

    assert answering.situation(row, NOW) == answering.QUEUED


def test_assigned_is_not_answered():
    row = _human(assignee_id=8, assigned_at=NOW - timedelta(minutes=10))

    assert answering.situation(row, NOW) == answering.ASSIGNED
    assert not answering.answers(answering.ASSIGNED)


def test_assigned_past_its_expiry_and_waiting_for_the_first_reply_is_still_assigned():
    row = _requested(
        assignee_id=8, assigned_at=NOW - timedelta(hours=25), reply_due_at=BEFORE, expires_at=BEFORE
    )

    assert answering.situation(row, NOW) == answering.ASSIGNED


def test_assigned_past_its_expiry_and_replied_to_is_over_and_answered():
    row = _human(assignee_id=8, assigned_at=NOW - timedelta(hours=25), expires_at=BEFORE)

    assert answering.situation(row, NOW) == answering.NO_ROUND


def test_a_round_a_phone_replied_to_and_no_one_has_is_held():
    row = _human(via="phone_app", phone_touched=True)

    assert answering.situation(row, NOW) == answering.HELD
    assert not answering.answers(answering.HELD)


def test_a_round_a_phone_replied_to_that_a_colleague_has_is_assigned():
    row = _human(phone_touched=True, assignee_id=8, assigned_at=NOW - timedelta(minutes=10))

    assert answering.situation(row, NOW) == answering.ASSIGNED


def test_a_round_from_before_the_switch_is_held_however_it_started():
    """D-23: no `round_origin`, no bottom half -- the whole round as on a channel that does not assign."""
    for row in (_requested(round_origin=None, group_id=None), _human(round_origin=None)):
        assert answering.situation(row, NOW) == answering.HELD


def test_a_round_from_before_the_switch_that_is_over_is_no_round():
    row = _human(round_origin=None, expires_at=BEFORE)

    assert answering.situation(row, NOW) == answering.NO_ROUND


def test_the_expiry_itself_is_over():
    row = _human(via="phone_app", phone_touched=True, expires_at=NOW)

    assert answering.situation(row, NOW) == answering.NO_ROUND
    assert answering.situation(row, NOW - timedelta(milliseconds=1)) == answering.HELD


def test_unreadable_is_not_answered():
    assert not answering.answers(answering.UNREADABLE)


@pytest.mark.parametrize("now", ["2026-12-17 10:00:00", NOW.replace(tzinfo=timezone.utc)], ids=["text", "aware"])
def test_a_moment_that_is_not_local_naive_is_refused(now):
    with pytest.raises((TypeError, ValueError)):
        answering.situation(Conversation(), now)


# --- a database that cannot be read (D-1)


def _failing_engine(error: Exception) -> Mock:
    engine = Mock()
    engine.connect.side_effect = error
    return engine


def test_a_read_that_fails_is_unreadable_not_answered_and_logged_without_the_number(caplog):
    caplog.set_level(logging.DEBUG)
    error = sa.exc.OperationalError(
        f"SELECT * FROM customer_conversation WHERE customer_ref = '{NUMBER}'",
        {"customer_ref": NUMBER},
        Exception(2013, f"Lost connection while reading {NUMBER}"),
    )

    reading = answering.read(7, NUMBER, NOW, engine=_failing_engine(error))

    assert reading == answering.Reading(answering.UNREADABLE)
    assert not reading.answers
    assert "stays quiet" in caplog.text
    assert "2013" in caplog.text
    assert NUMBER not in caplog.text


def test_no_database_configured_is_unreadable(caplog):
    caplog.set_level(logging.DEBUG)
    with patch.object(tenancy_db, "runtime_engine", Mock(side_effect=tenancy_db.InstanceError("no database"))):
        reading = answering.read(7, NUMBER, NOW)

    assert reading.situation == answering.UNREADABLE
    assert NUMBER not in caplog.text


# --- the one question: `silent`


def _channel(**overrides) -> resolve.ResolvedChannel:
    values = {
        "id": 7,
        "phone_number_id": "1000000001",
        "status": "active",
        "tenant_id": 3,
        "tenant_slug": "acme",
        "tenant_status": "active",
        "app_id": "100",
        "business_token": "demo-token",
        "app_secret": "demo-secret",
    }
    return resolve.ResolvedChannel(**{**values, **overrides})


@pytest.mark.parametrize("held", [True, False])
@pytest.mark.parametrize("channel", [None, _channel()], ids=["no turn channel", "not assigning"])
def test_without_assignment_it_is_handover_active_exactly(channel, held):
    profile = object()
    active = Mock(return_value=held)
    with resolve.serving(channel), patch.object(handover, "active", active), \
            patch.object(answering, "read") as read:
        assert answering.silent(NUMBER, profile) is held

    active.assert_called_once_with(profile)
    read.assert_not_called()


def test_without_assignment_and_no_record_it_is_handover_active_of_none():
    active = Mock(return_value=False)
    with resolve.serving(_channel()), patch.object(handover, "active", active), \
            patch.object(answering, "read") as read:
        assert answering.silent(NUMBER) is False

    active.assert_called_once_with(None)
    read.assert_not_called()


@pytest.mark.parametrize(
    ("situation", "quiet"),
    [
        (answering.NO_ROUND, False),
        (answering.QUEUED, False),
        (answering.MENU_OUT, True),
        (answering.JUDGING, True),
        (answering.ASSIGNED, True),
        (answering.HELD, True),
        (answering.UNREADABLE, True),
    ],
)
def test_on_a_channel_that_assigns_it_is_the_row_by_the_reference_record_or_not(situation, quiet):
    """A stranger with no record has a row too, and a colleague may have it."""
    read = Mock(return_value=answering.Reading(situation))
    seconds = NOW.timestamp()
    with resolve.serving(_channel(assignment_enabled=True)), patch.object(handover, "active") as active, \
            patch.object(handover, "_now", lambda: seconds), patch.object(answering, "read", read):
        assert answering.silent("+60 12-345 0001") is quiet

    active.assert_not_called()
    read.assert_called_once_with(7, NUMBER, NOW)


def test_on_a_channel_that_assigns_a_record_changes_nothing():
    read = Mock(return_value=answering.Reading(answering.QUEUED))
    with resolve.serving(_channel(assignment_enabled=True)), patch.object(handover, "active") as active, \
            patch.object(answering, "read", read):
        assert answering.silent(NUMBER, object()) is False

    active.assert_not_called()
    assert read.call_args.args[:2] == (7, NUMBER)


def test_moving_handovers_clock_moves_silents():
    """One clock: what `handover.active` reads, `silent` reads on a channel that assigns."""
    row = _human(assignee_id=8, assigned_at=NOW - timedelta(minutes=10))

    def reading(channel_id, customer_ref, now):
        return answering.Reading(answering.situation(row, now), conversation_id=11, round_no=row.round_no)

    with resolve.serving(_channel(assignment_enabled=True)), patch.object(answering, "read", reading):
        with patch.object(handover, "_now", lambda: NOW.timestamp()):
            assert answering.silent(NUMBER) is True
        with patch.object(handover, "_now", lambda: (SOON + timedelta(seconds=1)).timestamp()):
            assert answering.silent(NUMBER) is False
