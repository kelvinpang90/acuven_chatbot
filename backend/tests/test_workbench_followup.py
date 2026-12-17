"""The notices after an assignment is committed, without a database (CHAT-TASK-061).

DESIGN_WORKBENCH.md 0.4 section 10 and D-15: the rules that judge a queue
going from empty to not, that nothing to tell of opens no transaction, and
that a failure -- the arguments, the database, a send -- is a line in the log
and never the caller's. The rest is against a database, in
test_workbench_followup_db.py. Numbers are plainly examples.
"""
import logging
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa

from app.workbench import followup, notices_whatsapp
from app.workbench.timers import Reclaimed

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
MS = timedelta(milliseconds=1)
TENANT = 1
CUSTOMER = "60123450061"
LOGGER = "app.workbench.followup"


class _Untouchable:
    """An engine that must not be used."""

    def __getattr__(self, name):
        raise AssertionError(f"the database was used: {name}")


class _Broken:
    """An engine whose every transaction fails, with a customer's number in the database's words."""

    def __init__(self):
        self.begun = 0

    def begin(self):
        self.begun += 1
        raise sa.exc.OperationalError(
            f"SELECT ... '{CUSTOMER}'", {}, Exception(f"Lost connection while reading '{CUSTOMER}'")
        )


def _reclaimed(**more) -> Reclaimed:
    values = dict(
        tenant_id=TENANT, channel_id=3, conversation_id=70, round_no=1, account_id=11, group_id=7, ended=False
    )
    return Reclaimed(**{**values, **more})


# -- the rules --------------------------------------------------------------------------------


def test_the_earliest_in_the_queue_is_by_when_it_went_in_then_by_id():
    queue = [
        followup.Queued(9, 3, NOW),
        followup.Queued(8, 3, NOW),
        followup.Queued(5, 3, NOW + MS),
    ]

    assert followup.earliest(queue) == followup.Queued(8, 3, NOW)
    assert followup.earliest([]) is None


@pytest.mark.parametrize(
    "told, already",
    [
        ([], False),
        ([followup.Told(8, NOW)], True),  # written the moment it went in
        ([followup.Told(8, NOW + MS)], True),
        ([followup.Told(8, NOW - MS)], False),  # a notice of an earlier time in the queue
        ([followup.Told(4, NOW + MS)], False),  # a conversation no longer in the queue
        ([followup.Told(8, NOW - MS), followup.Told(9, NOW + MS)], True),
    ],
    ids=["none", "same_moment", "after", "before", "not_in_the_queue", "one_of_two"],
)
def test_a_queue_is_told_of_already_when_one_in_it_has_a_notice_since_it_went_in(told, already):
    queue = [followup.Queued(8, 3, NOW), followup.Queued(9, 3, NOW)]

    assert followup.already_told(queue, told) is already


def test_a_notice_is_written_at_the_later_of_the_moment_and_when_it_went_in():
    assert followup.notice_moment(NOW, NOW - MS) == NOW
    assert followup.notice_moment(NOW, NOW + MS) == NOW + MS


# -- nothing to tell, nothing opened ------------------------------------------------------------


def test_nothing_queued_and_nothing_taken_back_touches_no_database():
    assert followup.notify(_Untouchable(), tenant_id=TENANT, now=NOW) == ()
    assert followup.notify(_Untouchable(), tenant_id=TENANT, now=NOW, queued_ids=[], reclaimed=[]) == ()
    assert followup.remind(_Untouchable(), ()) == ()


@pytest.mark.parametrize(
    "arguments",
    [
        {"tenant_id": True, "now": NOW, "queued_ids": [70]},
        {"tenant_id": TENANT, "now": "2026-12-16", "queued_ids": [70]},
        {"tenant_id": TENANT, "now": NOW.astimezone(), "queued_ids": [70]},
        {"tenant_id": TENANT, "now": NOW, "queued_ids": ["70"]},
        {"tenant_id": TENANT, "now": NOW, "reclaimed": [70]},
        {"tenant_id": TENANT, "now": NOW, "default_group_id": "7"},
    ],
    ids=["tenant", "moment", "timezone", "conversation", "reclaimed", "group"],
)
def test_wrong_arguments_are_a_line_in_the_log_and_touch_no_database(arguments, caplog):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert followup.notify(_Untouchable(), **arguments) == ()

    assert [record.levelname for record in caplog.records if record.name == LOGGER] == ["ERROR"]


# -- a failure is never the caller's ------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [{"queued_ids": [70]}, {"reclaimed": [_reclaimed()]}, {"default_group_id": 7}],
    ids=["queued", "reclaimed", "group_deleted"],
)
def test_a_database_failure_is_one_line_in_the_log_without_the_customer_and_nothing_to_send(arguments, caplog):
    engine = _Broken()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        claims = followup.notify(engine, tenant_id=TENANT, now=NOW, **arguments)

    assert claims == ()
    assert engine.begun == 1
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert lines == [f"followup: the notices of tenant {TENANT} were not written (Exception); no reminder sent"]
    assert CUSTOMER not in caplog.text


def test_a_failed_send_is_not_raised(monkeypatch, caplog):
    claimed = notices_whatsapp.Claim(
        purpose="queue_reminder",
        tenant_id=TENANT,
        channel_id=3,
        phone_number_id="100200300",
        template_name="acuven_queue_reminder",
        language="zh_CN",
        account_id=21,
        notice_id=1000,
        at=NOW,
        group_name="Sales",
        number="60120000021",
    )
    monkeypatch.setattr(notices_whatsapp.resolve, "find_channel", lambda number: None)

    class _Engine:
        def begin(self):
            raise sa.exc.OperationalError("UPDATE", {}, Exception("gone away"))

    def send(payload, channel):  # pragma: no cover - no channel to send on
        raise AssertionError("sent")

    with caplog.at_level(logging.INFO):
        result = followup.remind(_Engine(), [claimed], send=send)

    assert result == (notices_whatsapp.Reminder(21, 1000, "failed"),)
    assert "60120000021" not in caplog.text
