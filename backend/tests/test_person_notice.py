"""When a colleague is told that a customer waits: the rules, without a database (DESIGN_WAITING_NOTICE.md).

Sending is judged here too, a stand-in playing Meta; claiming, and the check
before a deploy, in test_person_notice_db.py. Numbers are plainly examples.
"""
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.services import person_notice, whatsapp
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


# -- sending ------------------------------------------------------------------------------------

TELL = ("60120000001", "60120000002")
NOTICE = Notice(1, "100", "customer_waiting", "en", 3, "1234", TELL)
CHANNEL = SimpleNamespace(id=1, coexistence=True)


@pytest.fixture
def channel(monkeypatch):
    """The channels `find_channel` has, by phone_number_id."""
    found = {"100": CHANNEL}
    monkeypatch.setattr(person_notice.resolve, "find_channel", found.get)
    return found


def _lines(caplog) -> list[tuple[int, str]]:
    return [(record.levelno, record.getMessage()) for record in caplog.records]


def test_each_number_is_sent_the_template_on_the_channel(channel, caplog):
    sent = []
    with caplog.at_level(logging.INFO, logger=person_notice.logger.name):
        assert person_notice.send([NOTICE], send=lambda payload, on: sent.append((payload, on))) == 2

    assert [on for _, on in sent] == [CHANNEL, CHANNEL]
    assert [payload["to"] for payload, _ in sent] == list(TELL)
    for payload, _ in sent:
        assert payload["type"] == "template"
        assert payload["template"] == {
            "name": "customer_waiting",
            "language": {"code": "en"},
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": "1234"}, {"type": "text", "text": "3"}]}
            ],
        }
    assert _lines(caplog) == [(logging.INFO, "person_waiting: 3 waiting on the channel 1, told 2")]


@pytest.mark.parametrize(
    ("failure", "says"),
    [
        (whatsapp.WhatsAppSendError("no such number 60120000001", status_code=400), "HTTP 400"),
        (whatsapp.WhatsAppSendError("later, 60120000001", status_code=503), "HTTP 503"),
        (httpx.ReadTimeout("60120000001"), "ReadTimeout"),
        (whatsapp.ChannelUnavailable("60120000001"), "ChannelUnavailable"),
    ],
)
def test_one_that_fails_is_a_line_not_tried_again_and_the_next_still_goes(channel, caplog, failure, says):
    tried = []

    def send(payload, on):
        tried.append(payload["to"])
        if payload["to"] == TELL[0]:
            raise failure

    with caplog.at_level(logging.INFO, logger=person_notice.logger.name):
        assert person_notice.send([NOTICE], send=send) == 1

    assert tried == list(TELL)
    [(level, line), _] = _lines(caplog)
    assert level == logging.ERROR and says in line
    assert not any(number in caplog.text for number in (*TELL, "1234"))


@pytest.mark.parametrize("found", ["none", "another", "unreadable"])
def test_a_channel_that_cannot_be_had_sends_nothing_and_the_next_notice_goes(channel, monkeypatch, caplog, found):
    other = SimpleNamespace(id=2, coexistence=True)
    channel["200"] = other
    if found == "none":
        del channel["100"]
    elif found == "another":
        channel["100"] = other
    else:

        def find(number):
            if number == "100":
                raise whatsapp.ChannelUnavailable("the database is away")
            return channel[number]

        monkeypatch.setattr(person_notice.resolve, "find_channel", find)
    sent = []
    with caplog.at_level(logging.INFO, logger=person_notice.logger.name):
        assert person_notice.send(
            [NOTICE, Notice(2, "200", "customer_waiting", "en", 1, "5678", TELL[:1])],
            send=lambda payload, on: sent.append(on),
        ) == 1

    assert sent == [other]
    assert _lines(caplog)[0][0] == logging.ERROR


def test_send_raw_is_what_sends(channel, monkeypatch):
    sent = []
    monkeypatch.setattr(whatsapp, "send_raw", lambda payload, on: sent.append(payload["to"]))

    assert person_notice.send([NOTICE]) == 2
    assert sent == list(TELL)
