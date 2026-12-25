"""When a colleague is told that a customer waits: the rules, without a database (DESIGN_WAITING_NOTICE.md).

Claiming is in test_person_notice_db.py. Numbers are plainly examples.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.services import person_notice
from app.services.person_notice import Notice, Round
from app.workbench import templates

SINCE = datetime(2026, 12, 26, 10, 0, 0)
MINUTE = timedelta(minutes=1)
TICK = timedelta(milliseconds=1)


def _due(noticed_at, at) -> bool:
    return person_notice.due(Round(1, "60100000001", SINCE, noticed_at), at)


@pytest.mark.parametrize(
    ("noticed_at", "at", "expected"),
    [
        # Never told of, however long ago it began.
        (None, SINCE, True),
        (None, SINCE + 45 * MINUTE, True),
        # Told of in an earlier round only.
        (SINCE - TICK, SINCE, True),
        # Told of in this one: not again until half an hour in.
        (SINCE, SINCE, False),
        (SINCE + 5 * TICK, SINCE + 30 * MINUTE - TICK, False),
        (SINCE + 5 * TICK, SINCE + 30 * MINUTE, True),
        # The first held back by the channel's limit does not put the second off.
        (SINCE + 5 * MINUTE, SINCE + 30 * MINUTE, True),
        # Told of the second time, or the first time so late: never again.
        (SINCE + 30 * MINUTE, SINCE + 31 * MINUTE, False),
        (SINCE + 30 * MINUTE, SINCE + 600 * MINUTE, False),
        (SINCE + 45 * MINUTE, SINCE + 90 * MINUTE, False),
    ],
)
def test_a_round_is_told_of_at_once_and_once_more_half_an_hour_in(noticed_at, at, expected):
    assert _due(noticed_at, at) is expected


@pytest.mark.parametrize(
    ("last", "expected"),
    [(None, False), (SINCE, True), (SINCE - 5 * MINUTE + TICK, True), (SINCE - 5 * MINUTE, False)],
)
def test_a_channel_sends_one_in_five_minutes(last, expected):
    assert person_notice.limited(last, SINCE) is expected


@pytest.mark.parametrize(
    ("customer_ref", "expected"),
    [
        ("60100001234", "1234"),
        ("123", "123"),
        # A user id's own digits are nobody's number.
        ("MY.1234567890", person_notice.NO_NUMBER),
        ("", person_notice.NO_NUMBER),
    ],
)
def test_only_the_last_four_digits_are_given(customer_ref, expected):
    assert person_notice.ending(customer_ref) == expected


def test_the_parameters_are_the_digits_then_the_count_as_the_template_is_registered():
    notice = Notice(1, "100", "customer_waiting", "en", 3, "1234", ("60120000001",))

    assert notice.params == ["1234", "3"]
    assert len(notice.params) == person_notice.SLOTS == len(templates.REMINDER_SLOTS[person_notice.PURPOSE])


def test_no_number_is_in_what_is_printed():
    waiting = Round(1, "60100001234", SINCE, None)
    notice = Notice(1, "100", "customer_waiting", "en", 3, "1234", ("60120000001",))

    assert "1234" not in repr(waiting) + repr(notice)
    assert "60120000001" not in repr(notice)


def test_a_moment_with_a_timezone_is_refused():
    with pytest.raises(ValueError):
        person_notice.claim(None, SINCE.replace(tzinfo=timezone.utc))
