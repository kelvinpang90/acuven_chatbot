"""A round's operations, without a database (CHAT-TASK-048).

DESIGN_WORKBENCH.md sections 5.8, 5.9 and 6.1 to 6.3, as far as the rules go:
whether a round goes on, each operation's precondition and result, the
records, and the five constraints of 5.8 on every row returned. The
transactions around them are CHAT-TASK-049 to 051's.

The colleagues: 甲 (`JIA`) and 乙 (`YI`), agents; 丙 (`BING`), an agent who
had the conversation in an earlier round; 丁 (`BOSS`), a supervisor.
"""
import ast
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.tenancy.models import ACTOR_KINDS, ASSIGNMENT_EVENT_KINDS, CONVERSATION_VIAS
from app.workbench import rounds
from app.workbench.rounds import (
    AI,
    CUSTOMER,
    HUMAN,
    REQUESTED,
    STAFF,
    Account,
    Conversation,
    Event,
    Settings,
)

NOW = datetime(2026, 12, 15, 10, 0, 0, 123000)
SINCE = NOW - timedelta(hours=1)
DAY = timedelta(days=1)
IDLE = timedelta(seconds=86400)
TIMEOUT = timedelta(seconds=300)
MENU_WAIT = timedelta(seconds=120)
SETTINGS = Settings(idle_seconds=86400, reply_timeout_seconds=300, menu_wait_seconds=120)

JIA = Account(1, "agent")
YI = Account(2, "agent")
BING = Account(3, "agent")
BOSS = Account(9, "supervisor")
SALES, SUPPORT, DEFAULT = 10, 11, 12


def _round(**fields) -> Conversation:
    """Round 4 of a conversation the customer asked for an hour ago; 丙 had the one before."""
    base = Conversation(
        state=REQUESTED,
        via="customer",
        since=SINCE,
        expires_at=SINCE + IDLE,
        round_no=4,
        round_origin=CUSTOMER,
        last_agent_id=BING.id,
    )
    return replace(base, **fields)


# -- the start points ---------------------------------------------------------------------

NO_ROW = Conversation()
AI_ROW = Conversation(round_no=3, last_agent_id=BING.id)
GROUPING = _round(grouping_due_at=NOW + timedelta(minutes=1), menu_options=(5, 6))
QUEUED = _round(group_id=SALES, queued_at=SINCE)
WAITING_REPLY = _round(
    group_id=SALES, assignee_id=JIA.id, assigned_at=NOW - timedelta(minutes=1), reply_due_at=NOW + timedelta(minutes=4)
)
REPLIED = _round(
    state=HUMAN,
    last_human_at=NOW - timedelta(minutes=30),
    expires_at=NOW - timedelta(minutes=30) + IDLE,
    group_id=SALES,
    assignee_id=JIA.id,
    assigned_at=NOW - timedelta(minutes=50),
    round_last_replier_id=JIA.id,
)
HELD = replace(REPLIED, hold=True, expires_at=NOW + timedelta(days=29))
# 甲 took it over from the AI, not yet replied.
STAFF_ROUND = _round(
    state=HUMAN,
    via="workbench",
    last_human_at=SINCE,
    round_origin=STAFF,
    assignee_id=JIA.id,
    assigned_at=NOW - timedelta(minutes=1),
    reply_due_at=NOW + timedelta(minutes=4),
)
PHONE_PARKED = _round(
    state=HUMAN,
    last_human_at=NOW - timedelta(minutes=10),
    expires_at=NOW - timedelta(minutes=10) + IDLE,
    group_id=SALES,
    phone_touched=True,
)
PHONE_ASSIGNED = replace(PHONE_PARKED, assignee_id=JIA.id, assigned_at=NOW - timedelta(minutes=20))
STAFF_PHONE = _round(state=HUMAN, via="phone_app", last_human_at=SINCE, round_origin=STAFF, phone_touched=True)
STAFF_PHONE_ASSIGNED = replace(STAFF_PHONE, assignee_id=JIA.id, assigned_at=NOW - timedelta(minutes=10))
# A round from before the channel assigned (D-23).
BEFORE_SWITCH = Conversation(
    state=HUMAN, via="crm", since=SINCE, last_human_at=SINCE, expires_at=SINCE + IDLE, round_no=4, last_agent_id=BING.id
)

# Over, and not yet ended by the loop.
LAPSED = replace(
    REPLIED,
    since=NOW - 3 * DAY,
    last_human_at=NOW - 2 * DAY,
    expires_at=NOW - DAY,
    assigned_at=NOW - 2 * DAY - timedelta(hours=1),
)
LAPSED_STAFF = replace(
    STAFF_ROUND,
    since=NOW - 3 * DAY,
    last_human_at=NOW - 2 * DAY,
    expires_at=NOW - DAY,
    assigned_at=NOW - 3 * DAY,
    reply_due_at=None,
    round_last_replier_id=JIA.id,
)
LAPSED_PHONE_PARKED = replace(PHONE_PARKED, since=NOW - 3 * DAY, last_human_at=NOW - 2 * DAY, expires_at=NOW - DAY)
LAPSED_BEFORE_SWITCH = replace(BEFORE_SWITCH, since=NOW - 3 * DAY, last_human_at=NOW - 2 * DAY, expires_at=NOW - DAY)

# Past the expiry, and still going on.
OVERDUE_QUEUED = replace(QUEUED, since=NOW - 2 * DAY, expires_at=NOW - DAY, queued_at=NOW - 2 * DAY)
OVERDUE_GROUPING = replace(GROUPING, since=NOW - 2 * DAY, expires_at=NOW - DAY, grouping_due_at=NOW - timedelta(seconds=1))
OVERDUE_REPLY = replace(WAITING_REPLY, since=NOW - 2 * DAY, expires_at=NOW - DAY, reply_due_at=NOW - timedelta(seconds=1))

STARTS = {
    "no row": NO_ROW,
    "with the AI": AI_ROW,
    "waiting for its group": GROUPING,
    "queued": QUEUED,
    "waiting for the first reply": WAITING_REPLY,
    "replied": REPLIED,
    "held": HELD,
    "taken over": STAFF_ROUND,
    "phone, no one's": PHONE_PARKED,
    "phone, assigned": PHONE_ASSIGNED,
    "started by phone": STAFF_PHONE,
    "started by phone, assigned": STAFF_PHONE_ASSIGNED,
    "before the switch": BEFORE_SWITCH,
    "expired": LAPSED,
    "expired, taken over": LAPSED_STAFF,
    "expired, phone": LAPSED_PHONE_PARKED,
    "expired, before the switch": LAPSED_BEFORE_SWITCH,
    "queued past the expiry": OVERDUE_QUEUED,
    "grouping past the expiry": OVERDUE_GROUPING,
    "first reply past the expiry": OVERDUE_REPLY,
}


def _reply(replier):
    def reply(row):
        return rounds.reply_sent(
            row, NOW, replier, SETTINGS, round_no=row.round_no, assignee_id=row.assignee_id, assigned_at=row.assigned_at
        )

    return reply


OPERATIONS = {
    "start": lambda row: rounds.start_round(row, NOW, SETTINGS),
    "start, default group": lambda row: rounds.start_round(row, NOW, SETTINGS, via="tool", default_group_id=DEFAULT),
    "甲 claims": lambda row: rounds.claim(row, NOW, JIA, SETTINGS),
    "乙 claims by replying": lambda row: rounds.claim(row, NOW, YI, SETTINGS, by_reply=True),
    "丁 claims": lambda row: rounds.claim(row, NOW, BOSS, SETTINGS),
    "甲 transfers to 乙": lambda row: rounds.transfer(row, NOW, JIA, YI, SETTINGS),
    "丁 transfers to 乙": lambda row: rounds.transfer(row, NOW, BOSS, YI, SETTINGS),
    "丁 assigns 甲": lambda row: rounds.assign(row, NOW, BOSS, JIA, SETTINGS),
    "丁 assigns 乙": lambda row: rounds.assign(row, NOW, BOSS, YI, SETTINGS),
    "甲 to support": lambda row: rounds.transfer_to_group(row, NOW, JIA, SUPPORT, SETTINGS),
    "丁 to support": lambda row: rounds.transfer_to_group(row, NOW, BOSS, SUPPORT, SETTINGS),
    "丁 to sales": lambda row: rounds.transfer_to_group(row, NOW, BOSS, SALES, SETTINGS),
    "甲's reply sent": _reply(JIA),
    "丁's reply sent": _reply(BOSS),
    "the customer asks": lambda row: rounds.customer_asks(row, NOW),
    "phone echo": lambda row: rounds.phone_reply(row, NOW, SETTINGS),
    "#hold": lambda row: rounds.hold_command(row, NOW, SETTINGS),
    "taken back on time": lambda row: rounds.reclaim(
        row, NOW, actor_kind="timeout", reason=None, default_group_id=DEFAULT
    ),
    "taken back, account disabled": lambda row: rounds.reclaim(
        row, NOW, actor_kind="system", reason="account_disabled", default_group_id=DEFAULT
    ),
    "ended": lambda row: rounds.end_round(row, NOW, actor_kind="system", reason="idle_expired"),
    "甲 hands back": lambda row: rounds.handback(row, NOW, JIA),
    "丁 hands back": lambda row: rounds.handback(row, NOW, BOSS),
}


def _violations(row: Conversation) -> list[str]:
    """Migration 0004's CHECKs on the top half, and section 5.8's five constraints."""
    found = []
    if row.state not in (AI, REQUESTED, HUMAN):
        found.append("state")
    if row.state == AI:
        if (row.via, row.since, row.last_human_at, row.expires_at) != (None, None, None, None) or row.hold:
            found.append("with the AI, a round left over")
        if row.round_origin is not None:
            found.append("3: with the AI, an origin")
    elif row.since is None or row.expires_at is None:
        found.append("a round without its start or expiry")
    places = sum(column is not None for column in (row.grouping_due_at, row.queued_at, row.assignee_id))
    if places > 1 or (row.menu_options is not None and row.grouping_due_at is None):
        found.append("1")
    if (row.assigned_at is None) != (row.assignee_id is None) or (
        row.reply_due_at is not None and row.assignee_id is None
    ):
        found.append("2")
    if row.round_origin is None and (
        any(
            column is not None
            for column in (
                row.group_id,
                row.grouping_due_at,
                row.menu_options,
                row.queued_at,
                row.assignee_id,
                row.assigned_at,
                row.reply_due_at,
                row.round_last_replier_id,
            )
        )
        or row.phone_touched
    ):
        found.append("3")
    if row.phone_touched and (
        row.queued_at is not None or row.grouping_due_at is not None or row.reply_due_at is not None
    ):
        found.append("4")
    if row.round_origin == CUSTOMER and not row.phone_touched and places != 1:
        found.append("5")
    return found


# -- every operation from every start point -----------------------------------------------


@pytest.mark.parametrize("start", STARTS.values(), ids=STARTS.keys())
def test_every_start_point_keeps_the_constraints(start):
    assert _violations(start) == []


@pytest.mark.parametrize("operation", OPERATIONS.values(), ids=OPERATIONS.keys())
@pytest.mark.parametrize("start", STARTS.values(), ids=STARTS.keys())
def test_every_row_returned_keeps_the_constraints(start, operation):
    outcome = operation(start)
    assert _violations(outcome.row) == []
    if outcome.refused is not None:
        assert outcome.refused in rounds.REASONS
        assert outcome.row is start
        assert outcome.events == () and not outcome.choose and outcome.tell == rounds.TELL_NOTHING
    for event in outcome.events:
        assert event.kind in ASSIGNMENT_EVENT_KINDS
        assert event.actor_kind in ACTOR_KINDS
        assert event.round_no in (start.round_no, start.round_no + 1)
    assert outcome.row.round_no in (start.round_no, start.round_no + 1)
    assert outcome.row.via is None or outcome.row.via in CONVERSATION_VIAS
    if outcome.choose:
        # What assignment.assign takes up: a round the customer asked for, no
        # phone reply, a group, no one's, waiting for its group or queued.
        row = outcome.row
        assert row.state != AI and row.round_origin == CUSTOMER and not row.phone_touched
        assert row.group_id is not None and row.assignee_id is None
        assert row.grouping_due_at == NOW or row.queued_at == NOW


# -- whether a round goes on ----------------------------------------------------------------


@pytest.mark.parametrize("row", [OVERDUE_QUEUED, OVERDUE_GROUPING, OVERDUE_REPLY], ids=["queued", "grouping", "reply"])
def test_queued_grouping_or_waiting_for_the_first_reply_goes_on_past_the_expiry(row):
    assert row.expires_at < NOW
    assert rounds.in_progress(row, NOW)
    assert not rounds.lapsed(row, NOW)


def test_none_of_the_three_and_past_the_expiry_is_over():
    assert not rounds.in_progress(LAPSED, NOW)
    assert rounds.lapsed(LAPSED, NOW)
    # From the expiry itself on.
    assert not rounds.in_progress(REPLIED, REPLIED.expires_at)
    assert rounds.in_progress(REPLIED, REPLIED.expires_at - timedelta(milliseconds=1))
    assert not rounds.in_progress(AI_ROW, NOW) and not rounds.lapsed(AI_ROW, NOW)


ENDED_LAPSED = Event("round_ended", 4, "system", from_account_id=JIA.id, reason="idle_expired")


def test_claiming_an_expired_round_ends_it_first_then_takes_over():
    outcome = rounds.claim(LAPSED, NOW, YI, SETTINGS)
    assert outcome.refused is None
    assert outcome.events == (
        ENDED_LAPSED,
        Event("round_started", 5, "agent", YI.id),
        Event("assigned", 5, "agent", YI.id, to_account_id=YI.id, reason="takeover"),
    )
    assert outcome.row == Conversation(
        state=HUMAN,
        via="workbench",
        since=NOW,
        last_human_at=NOW,
        expires_at=NOW + IDLE,
        round_no=5,
        round_origin=STAFF,
        assignee_id=YI.id,
        assigned_at=NOW,
        reply_due_at=NOW + TIMEOUT,
        # 甲 replied in the round that expired.
        last_agent_id=JIA.id,
    )


def test_transferring_an_expired_round_to_a_group_ends_it_first():
    outcome = rounds.transfer_to_group(LAPSED, NOW, BOSS, SUPPORT, SETTINGS)
    assert outcome.events == (
        ENDED_LAPSED,
        Event("round_started", 5, "supervisor", BOSS.id),
        Event("transferred", 5, "supervisor", BOSS.id, to_group_id=SUPPORT),
    )
    assert outcome.row == Conversation(
        state=REQUESTED,
        via="workbench",
        since=NOW,
        expires_at=NOW + IDLE,
        round_no=5,
        round_origin=CUSTOMER,
        group_id=SUPPORT,
        queued_at=NOW,
        last_agent_id=JIA.id,
    )
    assert outcome.choose


def test_starting_a_round_over_an_expired_one_ends_it_first_and_counts_one_on():
    outcome = rounds.start_round(LAPSED, NOW, SETTINGS)
    assert outcome.events == (ENDED_LAPSED, Event("round_started", 5, "system"))
    assert outcome.row.round_no == 5
    assert outcome.row.last_agent_id == JIA.id
    assert outcome.row.grouping_due_at == NOW + MENU_WAIT


def test_the_colleague_of_an_expired_round_can_no_longer_transfer_it():
    assert rounds.transfer(LAPSED, NOW, JIA, YI, SETTINGS).refused == rounds.NOT_HOLDER
    assert rounds.transfer_to_group(LAPSED, NOW, JIA, SUPPORT, SETTINGS).refused == rounds.NOT_HOLDER
    # It is no one's after it ends, so handing it to them is no transfer to the one who has it.
    assert rounds.assign(LAPSED, NOW, BOSS, JIA, SETTINGS).refused is None


def test_a_refusal_after_ending_an_expired_round_changes_nothing():
    outcome = rounds.customer_asks(LAPSED_STAFF, NOW)
    assert outcome.refused == rounds.NO_ROUND
    assert outcome.row is LAPSED_STAFF and outcome.events == ()


def test_an_expired_round_can_still_be_ended_and_handed_back():
    ended = rounds.end_round(LAPSED, NOW, actor_kind="system", reason="idle_expired")
    assert ended.row == Conversation(round_no=4, last_agent_id=JIA.id)
    assert ended.events == (ENDED_LAPSED,)
    handed = rounds.handback(LAPSED, NOW, JIA)
    assert handed.row == Conversation(round_no=4, last_agent_id=JIA.id)
    assert handed.events == (Event("round_ended", 4, "agent", JIA.id, from_account_id=JIA.id, reason="handback"),)


def test_taking_back_an_expired_round_ends_it_and_queues_nothing():
    outcome = rounds.reclaim(LAPSED, NOW, actor_kind="system", reason="account_disabled", default_group_id=DEFAULT)
    assert outcome.row == Conversation(round_no=4, last_agent_id=JIA.id)
    assert outcome.events == (ENDED_LAPSED,)
    assert not outcome.choose


def test_an_expired_round_with_no_reply_keeps_the_colleague_before():
    outcome = rounds.phone_reply(LAPSED_PHONE_PARKED, NOW, SETTINGS)
    assert outcome.events[0] == Event("round_ended", 4, "system", reason="idle_expired")
    assert outcome.row.last_agent_id == BING.id
    assert outcome.row.round_no == 5


def test_a_round_overdue_in_the_queue_is_claimed_as_usual():
    outcome = rounds.claim(OVERDUE_QUEUED, NOW, YI, SETTINGS)
    assert outcome.events == (Event("assigned", 4, "agent", YI.id, to_account_id=YI.id, reason="claim"),)
    assert rounds.start_round(OVERDUE_QUEUED, NOW, SETTINGS).refused == rounds.ROUND_IN_PROGRESS


# -- a round from before the switch (D-23) ---------------------------------------------------


@pytest.mark.parametrize(
    "operation, reason",
    [
        (lambda row: rounds.claim(row, NOW, JIA, SETTINGS), rounds.NOT_ASSIGNING),
        (lambda row: rounds.transfer(row, NOW, BOSS, YI, SETTINGS), rounds.NOT_ASSIGNING),
        (lambda row: rounds.assign(row, NOW, BOSS, YI, SETTINGS), rounds.NOT_ASSIGNING),
        (lambda row: rounds.transfer_to_group(row, NOW, BOSS, SUPPORT, SETTINGS), rounds.NOT_ASSIGNING),
        (lambda row: rounds.handback(row, NOW, BOSS), rounds.NOT_ASSIGNING),
        (lambda row: rounds.customer_asks(row, NOW), rounds.NOT_ASSIGNING),
        (lambda row: rounds.start_round(row, NOW, SETTINGS), rounds.ROUND_IN_PROGRESS),
        (
            lambda row: rounds.reclaim(row, NOW, actor_kind="timeout", reason=None, default_group_id=DEFAULT),
            rounds.NO_ASSIGNEE,
        ),
    ],
    ids=["claim", "transfer", "assign", "to a group", "hand back", "customer asks", "start", "take back"],
)
def test_a_round_from_before_the_switch_is_refused(operation, reason):
    outcome = operation(BEFORE_SWITCH)
    assert outcome.refused == reason
    assert outcome.row is BEFORE_SWITCH


def test_a_reply_to_a_round_from_before_the_switch_changes_the_top_half_only():
    outcome = _reply(JIA)(BEFORE_SWITCH)
    assert outcome.row == replace(BEFORE_SWITCH, last_human_at=NOW, expires_at=NOW + IDLE)
    assert outcome.events == ()


def test_an_echo_and_hold_on_a_round_from_before_the_switch_change_the_top_half_only():
    echo = rounds.phone_reply(BEFORE_SWITCH, NOW, SETTINGS)
    assert echo.row == replace(BEFORE_SWITCH, last_human_at=NOW, expires_at=NOW + IDLE)
    assert echo.events == ()
    held = rounds.hold_command(BEFORE_SWITCH, NOW, SETTINGS)
    assert held.row == replace(BEFORE_SWITCH, last_human_at=NOW, hold=True, expires_at=NOW + rounds.HOLD_DURATION)
    assert held.events == ()


def test_ending_a_round_from_before_the_switch_records_it():
    outcome = rounds.end_round(BEFORE_SWITCH, NOW, actor_kind="admin_number", reason="bot_command")
    assert outcome.row == Conversation(round_no=4, last_agent_id=BING.id)
    assert outcome.events == (Event("round_ended", 4, "admin_number", reason="bot_command"),)


def test_an_expired_round_from_before_the_switch_is_ended_then_assigned_as_usual():
    outcome = rounds.claim(LAPSED_BEFORE_SWITCH, NOW, JIA, SETTINGS)
    assert [event.kind for event in outcome.events] == ["round_ended", "round_started", "assigned"]
    assert outcome.row.round_origin == STAFF and outcome.row.assignee_id == JIA.id
    assert outcome.row.last_agent_id == BING.id


# -- preconditions ----------------------------------------------------------------------------


@pytest.mark.parametrize("actor", [JIA, YI, BOSS], ids=["the one who has it", "another", "a supervisor"])
def test_claiming_wants_no_one_to_have_it(actor):
    outcome = rounds.claim(WAITING_REPLY, NOW, actor, SETTINGS)
    assert outcome.refused == rounds.ALREADY_ASSIGNED
    assert outcome.row is WAITING_REPLY


def test_transferring_wants_the_one_who_has_it_or_a_supervisor():
    assert rounds.transfer(WAITING_REPLY, NOW, YI, BING, SETTINGS).refused == rounds.NOT_HOLDER
    # No one's: only a supervisor.
    assert rounds.transfer(QUEUED, NOW, JIA, YI, SETTINGS).refused == rounds.NOT_HOLDER
    assert rounds.transfer(QUEUED, NOW, BOSS, YI, SETTINGS).refused is None
    assert rounds.transfer(WAITING_REPLY, NOW, JIA, YI, SETTINGS).refused is None


def test_transferring_to_a_group_wants_the_one_who_has_it_or_a_supervisor():
    assert rounds.transfer_to_group(WAITING_REPLY, NOW, YI, SUPPORT, SETTINGS).refused == rounds.NOT_HOLDER
    assert rounds.transfer_to_group(AI_ROW, NOW, JIA, SUPPORT, SETTINGS).refused == rounds.NOT_HOLDER
    assert rounds.transfer_to_group(WAITING_REPLY, NOW, JIA, SUPPORT, SETTINGS).refused is None
    assert rounds.transfer_to_group(WAITING_REPLY, NOW, BOSS, SUPPORT, SETTINGS).refused is None


def test_handing_back_wants_the_one_who_has_it_or_a_supervisor_and_a_round():
    assert rounds.handback(WAITING_REPLY, NOW, YI).refused == rounds.NOT_HOLDER
    assert rounds.handback(QUEUED, NOW, JIA).refused == rounds.NOT_HOLDER
    assert rounds.handback(AI_ROW, NOW, BOSS).refused == rounds.NO_ROUND
    assert rounds.handback(WAITING_REPLY, NOW, JIA).events == (
        Event("round_ended", 4, "agent", JIA.id, from_account_id=JIA.id, reason="handback"),
    )
    assert rounds.handback(QUEUED, NOW, BOSS).events == (
        Event("round_ended", 4, "supervisor", BOSS.id, reason="handback"),
    )


def test_only_a_supervisor_assigns():
    # Not even the one who has it.
    assert rounds.assign(WAITING_REPLY, NOW, JIA, YI, SETTINGS).refused == rounds.SUPERVISOR_ONLY
    assert rounds.assign(QUEUED, NOW, YI, YI, SETTINGS).refused == rounds.SUPERVISOR_ONLY


@pytest.mark.parametrize("operation", [rounds.transfer, rounds.assign], ids=["transfer", "assign"])
@pytest.mark.parametrize(
    "target, reason",
    [
        (replace(YI, disabled_at=NOW - DAY), rounds.TARGET_DISABLED),
        (replace(YI, expires_at=NOW), rounds.TARGET_EXPIRED),
        (replace(YI, expires_at=NOW - DAY), rounds.TARGET_EXPIRED),
        (JIA, rounds.TARGET_IS_ASSIGNEE),
    ],
    ids=["disabled", "expiring this moment", "expired", "the one who has it"],
)
def test_the_colleague_it_goes_to_is_enabled_unexpired_and_another(operation, target, reason):
    outcome = operation(WAITING_REPLY, NOW, BOSS, target, SETTINGS)
    assert outcome.refused == reason
    assert outcome.row is WAITING_REPLY


@pytest.mark.parametrize("operation", [rounds.transfer, rounds.assign], ids=["transfer", "assign"])
def test_an_away_colleague_expiring_later_may_be_given_it(operation):
    target = replace(YI, expires_at=NOW + timedelta(milliseconds=1))
    assert operation(WAITING_REPLY, NOW, BOSS, target, SETTINGS).row.assignee_id == YI.id


def test_transferring_to_the_group_it_waits_in_is_refused():
    assert rounds.transfer_to_group(QUEUED, NOW, BOSS, SALES, SETTINGS).refused == rounds.ALREADY_IN_GROUP
    assert rounds.transfer_to_group(PHONE_PARKED, NOW, BOSS, SALES, SETTINGS).refused == rounds.ALREADY_IN_GROUP


def test_the_colleague_who_has_it_may_put_it_back_in_its_own_group():
    outcome = rounds.transfer_to_group(WAITING_REPLY, NOW, JIA, SALES, SETTINGS)
    assert outcome.refused is None
    assert outcome.row.queued_at == NOW and outcome.row.group_id == SALES and outcome.row.assignee_id is None
    assert outcome.events == (
        Event("transferred", 4, "agent", JIA.id, from_account_id=JIA.id, from_group_id=SALES, to_group_id=SALES),
    )


def test_starting_wants_no_round_and_ending_wants_one():
    for row in (GROUPING, QUEUED, WAITING_REPLY, STAFF_ROUND, PHONE_PARKED):
        assert rounds.start_round(row, NOW, SETTINGS).refused == rounds.ROUND_IN_PROGRESS
    assert rounds.end_round(AI_ROW, NOW, actor_kind="system", reason=None).refused == rounds.NO_ROUND
    assert rounds.end_round(NO_ROW, NOW, actor_kind="system", reason=None).refused == rounds.NO_ROUND


def test_taking_back_wants_someone_to_have_it():
    for row in (QUEUED, GROUPING, PHONE_PARKED, AI_ROW):
        outcome = rounds.reclaim(row, NOW, actor_kind="timeout", reason=None, default_group_id=DEFAULT)
        assert outcome.refused == rounds.NO_ASSIGNEE


# -- starting a round ---------------------------------------------------------------------------


def test_the_customer_asking_starts_a_round_waiting_for_its_group():
    outcome = rounds.start_round(AI_ROW, NOW, SETTINGS)
    assert outcome.row == Conversation(
        state=REQUESTED,
        via="customer",
        since=NOW,
        expires_at=NOW + IDLE,
        round_no=4,
        round_origin=CUSTOMER,
        grouping_due_at=NOW + MENU_WAIT,
        last_agent_id=BING.id,
    )
    assert outcome.events == (Event("round_started", 4, "system"),)
    assert not outcome.choose and outcome.tell == rounds.TELL_NOTHING


def test_with_no_categories_the_round_goes_to_the_default_group_and_is_chosen_for():
    outcome = rounds.start_round(NO_ROW, NOW, SETTINGS, via="tool", default_group_id=DEFAULT)
    assert outcome.row == Conversation(
        state=REQUESTED,
        via="tool",
        since=NOW,
        expires_at=NOW + IDLE,
        round_no=1,
        round_origin=CUSTOMER,
        group_id=DEFAULT,
        grouping_due_at=NOW,
    )
    assert outcome.events == (
        Event("round_started", 1, "system"),
        Event("group_set", 1, "auto", to_group_id=DEFAULT, reason="default_group"),
    )
    assert outcome.choose and outcome.tell == rounds.TELL_BY_CHOICE


def test_a_round_is_asked_for_by_the_customer_or_the_tool_only():
    with pytest.raises(ValueError):
        rounds.start_round(AI_ROW, NOW, SETTINGS, via="workbench")


# -- claiming and taking over --------------------------------------------------------------------


def test_claiming_from_the_queue():
    outcome = rounds.claim(QUEUED, NOW, YI, SETTINGS)
    assert outcome.row == replace(QUEUED, queued_at=None, assignee_id=YI.id, assigned_at=NOW, reply_due_at=NOW + TIMEOUT)
    assert outcome.row.state == REQUESTED and outcome.row.group_id == SALES
    assert outcome.events == (Event("assigned", 4, "agent", YI.id, to_account_id=YI.id, reason="claim"),)
    assert not outcome.choose and outcome.tell == rounds.TELL_NOTHING


def test_claiming_while_waiting_for_the_group_tells_the_customer_unless_by_a_reply():
    outcome = rounds.claim(GROUPING, NOW, YI, SETTINGS)
    assert outcome.row == replace(
        GROUPING, grouping_due_at=None, menu_options=None, assignee_id=YI.id, assigned_at=NOW, reply_due_at=NOW + TIMEOUT
    )
    assert outcome.row.group_id is None
    assert outcome.tell == rounds.TELL_ASSIGNED
    by_reply = rounds.claim(GROUPING, NOW, YI, SETTINGS, by_reply=True)
    assert by_reply.row == outcome.row
    assert by_reply.tell == rounds.TELL_NOTHING


def test_taking_over_from_the_ai_starts_a_staff_round():
    outcome = rounds.claim(AI_ROW, NOW, YI, SETTINGS)
    assert outcome.row == Conversation(
        state=HUMAN,
        via="workbench",
        since=NOW,
        last_human_at=NOW,
        expires_at=NOW + IDLE,
        round_no=4,
        round_origin=STAFF,
        assignee_id=YI.id,
        assigned_at=NOW,
        reply_due_at=NOW + TIMEOUT,
        last_agent_id=BING.id,
    )
    assert outcome.events == (
        Event("round_started", 4, "agent", YI.id),
        Event("assigned", 4, "agent", YI.id, to_account_id=YI.id, reason="takeover"),
    )
    assert outcome.tell == rounds.TELL_NOTHING


def test_a_supervisor_claims_for_themselves():
    outcome = rounds.claim(NO_ROW, NOW, BOSS, SETTINGS)
    assert outcome.row.assignee_id == BOSS.id and outcome.row.round_no == 1
    assert outcome.events == (
        Event("round_started", 1, "supervisor", BOSS.id),
        Event("assigned", 1, "supervisor", BOSS.id, to_account_id=BOSS.id, reason="takeover"),
    )


@pytest.mark.parametrize("row", [PHONE_PARKED, STAFF_PHONE], ids=["the customer's", "started by phone"])
def test_claiming_after_a_phone_reply_is_not_timed(row):
    outcome = rounds.claim(row, NOW, YI, SETTINGS)
    assert outcome.row == replace(row, assignee_id=YI.id, assigned_at=NOW)
    assert outcome.row.reply_due_at is None and outcome.row.state == HUMAN
    assert not outcome.choose


# -- transferring to a colleague and assigning ----------------------------------------------------


def test_transferring_to_a_colleague():
    outcome = rounds.transfer(WAITING_REPLY, NOW, JIA, YI, SETTINGS)
    assert outcome.row == replace(WAITING_REPLY, assignee_id=YI.id, assigned_at=NOW, reply_due_at=NOW + TIMEOUT)
    assert outcome.events == (
        Event("transferred", 4, "agent", JIA.id, from_account_id=JIA.id, to_account_id=YI.id),
    )
    assert outcome.tell == rounds.TELL_NOTHING and not outcome.choose


@pytest.mark.parametrize(
    "operation, actor",
    [(rounds.transfer, JIA), (rounds.transfer, BOSS), (rounds.assign, BOSS)],
    ids=["transferred by the one who has it", "transferred by a supervisor", "assigned"],
)
def test_a_taken_over_round_handed_to_another_becomes_the_customers(operation, actor):
    outcome = operation(STAFF_ROUND, NOW, actor, YI, SETTINGS)
    assert outcome.row == replace(
        STAFF_ROUND, round_origin=CUSTOMER, assignee_id=YI.id, assigned_at=NOW, reply_due_at=NOW + TIMEOUT
    )
    assert outcome.events == (
        Event("transferred", 4, actor.role, actor.id, from_account_id=JIA.id, to_account_id=YI.id),
        Event("origin_changed", 4, actor.role, actor.id),
    )


def test_a_round_started_by_phone_stays_staff_and_untimed_when_transferred():
    outcome = rounds.transfer(STAFF_PHONE_ASSIGNED, NOW, JIA, YI, SETTINGS)
    assert outcome.row == replace(STAFF_PHONE_ASSIGNED, assignee_id=YI.id, assigned_at=NOW)
    assert outcome.events == (
        Event("transferred", 4, "agent", JIA.id, from_account_id=JIA.id, to_account_id=YI.id),
    )


def test_assigning_a_conversation_with_the_ai_starts_a_staff_round():
    outcome = rounds.assign(AI_ROW, NOW, BOSS, YI, SETTINGS)
    assert outcome.row == Conversation(
        state=HUMAN,
        via="workbench",
        since=NOW,
        last_human_at=NOW,
        expires_at=NOW + IDLE,
        round_no=4,
        round_origin=STAFF,
        assignee_id=YI.id,
        assigned_at=NOW,
        reply_due_at=NOW + TIMEOUT,
        last_agent_id=BING.id,
    )
    assert outcome.events == (
        Event("round_started", 4, "supervisor", BOSS.id),
        Event("assigned", 4, "supervisor", BOSS.id, to_account_id=YI.id),
    )
    assert outcome.tell == rounds.TELL_NOTHING


def test_assigning_from_the_queue_is_assigned_without_a_reason():
    outcome = rounds.assign(QUEUED, NOW, BOSS, YI, SETTINGS)
    assert outcome.row == replace(QUEUED, queued_at=None, assignee_id=YI.id, assigned_at=NOW, reply_due_at=NOW + TIMEOUT)
    assert outcome.events == (Event("assigned", 4, "supervisor", BOSS.id, to_account_id=YI.id),)
    assert outcome.tell == rounds.TELL_NOTHING


def test_assigning_from_a_colleague_is_a_transfer_the_round_unchanged():
    outcome = rounds.assign(WAITING_REPLY, NOW, BOSS, YI, SETTINGS)
    assert outcome.row.round_origin == CUSTOMER and outcome.row.group_id == SALES
    assert outcome.events == (
        Event("transferred", 4, "supervisor", BOSS.id, from_account_id=JIA.id, to_account_id=YI.id),
    )


@pytest.mark.parametrize("operation", [rounds.transfer, rounds.assign], ids=["transfer", "assign"])
def test_a_supervisor_handing_it_on_while_waiting_for_the_group_tells_the_customer(operation):
    outcome = operation(GROUPING, NOW, BOSS, YI, SETTINGS)
    assert outcome.row == replace(
        GROUPING, grouping_due_at=None, menu_options=None, assignee_id=YI.id, assigned_at=NOW, reply_due_at=NOW + TIMEOUT
    )
    assert outcome.tell == rounds.TELL_ASSIGNED


def test_assigning_after_a_phone_reply_is_not_timed():
    outcome = rounds.assign(PHONE_PARKED, NOW, BOSS, YI, SETTINGS)
    assert outcome.row == replace(PHONE_PARKED, assignee_id=YI.id, assigned_at=NOW)


# -- transferring to a group -------------------------------------------------------------------------


def test_transferring_to_a_group_queues_it_there_and_chooses():
    outcome = rounds.transfer_to_group(WAITING_REPLY, NOW, JIA, SUPPORT, SETTINGS)
    assert outcome.row == replace(
        WAITING_REPLY, group_id=SUPPORT, assignee_id=None, assigned_at=None, reply_due_at=None, queued_at=NOW
    )
    assert outcome.row.state == REQUESTED
    assert outcome.events == (
        Event("transferred", 4, "agent", JIA.id, from_account_id=JIA.id, from_group_id=SALES, to_group_id=SUPPORT),
    )
    assert outcome.choose and outcome.tell == rounds.TELL_NOTHING


def test_a_taken_over_round_transferred_to_a_group_becomes_the_customers():
    outcome = rounds.transfer_to_group(STAFF_ROUND, NOW, JIA, SUPPORT, SETTINGS)
    assert outcome.row == replace(
        STAFF_ROUND,
        round_origin=CUSTOMER,
        group_id=SUPPORT,
        assignee_id=None,
        assigned_at=None,
        reply_due_at=None,
        queued_at=NOW,
    )
    assert outcome.row.state == HUMAN
    assert outcome.events == (
        Event("transferred", 4, "agent", JIA.id, from_account_id=JIA.id, to_group_id=SUPPORT),
        Event("origin_changed", 4, "agent", JIA.id),
    )
    assert outcome.choose


@pytest.mark.parametrize(
    "row, actor", [(PHONE_ASSIGNED, JIA), (STAFF_PHONE, BOSS)], ids=["the customer's", "started by phone"]
)
def test_after_a_phone_reply_a_conversation_transferred_to_a_group_is_left_with_no_one(row, actor):
    outcome = rounds.transfer_to_group(row, NOW, actor, SUPPORT, SETTINGS)
    assert outcome.row == replace(row, group_id=SUPPORT, assignee_id=None, assigned_at=None)
    assert outcome.row.round_origin == row.round_origin
    assert [event.kind for event in outcome.events] == ["transferred"]
    assert not outcome.choose and outcome.tell == rounds.TELL_NOTHING


def test_transferring_a_conversation_with_the_ai_to_a_group_starts_the_customers_round():
    outcome = rounds.transfer_to_group(AI_ROW, NOW, BOSS, SUPPORT, SETTINGS)
    assert outcome.row == Conversation(
        state=REQUESTED,
        via="workbench",
        since=NOW,
        expires_at=NOW + IDLE,
        round_no=4,
        round_origin=CUSTOMER,
        group_id=SUPPORT,
        queued_at=NOW,
        last_agent_id=BING.id,
    )
    assert outcome.events == (
        Event("round_started", 4, "supervisor", BOSS.id),
        Event("transferred", 4, "supervisor", BOSS.id, to_group_id=SUPPORT),
    )
    assert outcome.choose and outcome.tell == rounds.TELL_NOTHING


def test_transferring_to_a_group_while_waiting_for_the_group_tells_as_the_choice_comes_out():
    outcome = rounds.transfer_to_group(GROUPING, NOW, BOSS, SUPPORT, SETTINGS)
    assert outcome.row == replace(GROUPING, grouping_due_at=None, menu_options=None, group_id=SUPPORT, queued_at=NOW)
    assert outcome.choose and outcome.tell == rounds.TELL_BY_CHOICE


def test_transferring_from_one_queue_to_another_restarts_the_wait():
    outcome = rounds.transfer_to_group(QUEUED, NOW, BOSS, SUPPORT, SETTINGS)
    assert outcome.row == replace(QUEUED, group_id=SUPPORT, queued_at=NOW)
    assert outcome.events == (
        Event("transferred", 4, "supervisor", BOSS.id, from_group_id=SALES, to_group_id=SUPPORT),
    )
    assert outcome.tell == rounds.TELL_NOTHING


# -- a reply sent ----------------------------------------------------------------------------------------


def _sent(row, replier, **recorded):
    as_recorded = {"round_no": row.round_no, "assignee_id": row.assignee_id, "assigned_at": row.assigned_at}
    as_recorded.update(recorded)
    return rounds.reply_sent(row, NOW, replier, SETTINGS, **as_recorded)


def test_the_colleague_who_has_it_replying_ends_the_wait():
    outcome = _sent(WAITING_REPLY, JIA)
    assert outcome.row == replace(
        WAITING_REPLY,
        state=HUMAN,
        last_human_at=NOW,
        expires_at=NOW + IDLE,
        round_last_replier_id=JIA.id,
        reply_due_at=None,
    )
    assert outcome.events == () and outcome.refused is None


def test_a_supervisor_replying_to_the_assignment_as_recorded_ends_the_wait_and_keeps_it_with_the_colleague():
    outcome = _sent(WAITING_REPLY, BOSS)
    assert outcome.row.reply_due_at is None
    assert outcome.row.assignee_id == JIA.id and outcome.row.round_last_replier_id == BOSS.id


@pytest.mark.parametrize(
    "recorded",
    [
        {"assignee_id": JIA.id, "assigned_at": NOW - timedelta(minutes=1)},
        {"assignee_id": YI.id, "assigned_at": NOW - timedelta(minutes=2)},
        {"assignee_id": None, "assigned_at": None},
    ],
    ids=["another colleague then", "the same one, given it again since", "no one's then"],
)
def test_a_supervisors_reply_leaves_the_timer_of_a_reassignment_meanwhile(recorded):
    # Taken back and given to 乙 while the supervisor's reply was on its way.
    row = replace(WAITING_REPLY, assignee_id=YI.id, assigned_at=NOW - timedelta(seconds=1), reply_due_at=NOW + TIMEOUT)
    outcome = _sent(row, BOSS, **recorded)
    assert outcome.row.reply_due_at == NOW + TIMEOUT
    assert outcome.row.round_last_replier_id == BOSS.id and outcome.row.state == HUMAN


def test_a_colleague_who_no_longer_has_it_replying_leaves_the_others_timer():
    row = replace(WAITING_REPLY, assignee_id=YI.id, assigned_at=NOW - timedelta(seconds=1), reply_due_at=NOW + TIMEOUT)
    outcome = _sent(row, JIA, assignee_id=JIA.id, assigned_at=WAITING_REPLY.assigned_at)
    assert outcome.row.reply_due_at == NOW + TIMEOUT
    assert outcome.row.round_last_replier_id == JIA.id


@pytest.mark.parametrize(
    "row, round_no",
    [(WAITING_REPLY, 3), (AI_ROW, 3), (Conversation(round_no=4, last_agent_id=BING.id), 4), (LAPSED, 4)],
    ids=["another round", "with the AI", "ended", "expired"],
)
def test_a_reply_after_its_round_changes_nothing(row, round_no):
    outcome = _sent(row, JIA, round_no=round_no)
    assert outcome.refused == rounds.ROUND_OVER
    assert outcome.row is row and outcome.events == ()


def test_a_reply_keeps_a_holds_longer_expiry_and_moves_nothing_back():
    assert _sent(HELD, JIA).row.expires_at == HELD.expires_at
    earlier = NOW - timedelta(minutes=40)
    outcome = rounds.reply_sent(
        REPLIED, earlier, JIA, SETTINGS, round_no=4, assignee_id=JIA.id, assigned_at=REPLIED.assigned_at
    )
    assert outcome.row.last_human_at == REPLIED.last_human_at
    assert outcome.row.expires_at == REPLIED.expires_at


# -- the customer asking in a round they did not start ----------------------------------------------------


def test_the_customer_asking_in_a_taken_over_round_makes_it_theirs():
    outcome = rounds.customer_asks(STAFF_ROUND, NOW)
    assert outcome.row == replace(STAFF_ROUND, round_origin=CUSTOMER)
    assert outcome.events == (Event("origin_changed", 4, "system"),)
    assert outcome.tell == rounds.TELL_NOTHING and not outcome.choose


@pytest.mark.parametrize(
    "row, reason",
    [
        (STAFF_PHONE_ASSIGNED, rounds.NOT_STAFF_ROUND),
        (STAFF_PHONE, rounds.NOT_STAFF_ROUND),
        (WAITING_REPLY, rounds.NOT_STAFF_ROUND),
        (AI_ROW, rounds.NO_ROUND),
    ],
    ids=["phone, assigned", "phone", "the customer's already", "with the AI"],
)
def test_the_customer_asking_changes_only_a_taken_over_round_with_no_phone_reply(row, reason):
    outcome = rounds.customer_asks(row, NOW)
    assert outcome.refused == reason
    assert outcome.row is row


# -- an echo from the phone, and #hold (R-9.29) -------------------------------------------------------------


def test_an_echo_on_an_assigned_conversation_keeps_the_colleague_and_stops_the_timer():
    outcome = rounds.phone_reply(WAITING_REPLY, NOW, SETTINGS)
    assert outcome.row == replace(
        WAITING_REPLY, state=HUMAN, last_human_at=NOW, expires_at=NOW + IDLE, phone_touched=True, reply_due_at=None
    )
    assert outcome.row.assignee_id == JIA.id
    assert outcome.events == (Event("phone_reply", 4, "system"),)
    assert not outcome.choose


def test_an_echo_on_a_queued_conversation_takes_it_out_of_the_queue():
    outcome = rounds.phone_reply(QUEUED, NOW, SETTINGS)
    assert outcome.row == replace(
        QUEUED, state=HUMAN, last_human_at=NOW, expires_at=NOW + IDLE, phone_touched=True, queued_at=None
    )
    assert outcome.events == (Event("phone_reply", 4, "system"),)


def test_an_echo_on_a_conversation_with_the_ai_starts_a_staff_round():
    outcome = rounds.phone_reply(AI_ROW, NOW, SETTINGS)
    assert outcome.row == Conversation(
        state=HUMAN,
        via="phone_app",
        since=NOW,
        last_human_at=NOW,
        expires_at=NOW + IDLE,
        round_no=4,
        round_origin=STAFF,
        phone_touched=True,
        last_agent_id=BING.id,
    )
    assert outcome.events == (Event("round_started", 4, "system"), Event("phone_reply", 4, "system"))


def test_an_echo_while_waiting_for_the_group_stops_waiting():
    outcome = rounds.phone_reply(GROUPING, NOW, SETTINGS)
    assert outcome.row.grouping_due_at is None and outcome.row.menu_options is None
    assert outcome.row.phone_touched and outcome.row.group_id is None


def test_hold_is_an_echo_from_the_management_number_kept_thirty_days():
    outcome = rounds.hold_command(AI_ROW, NOW, SETTINGS)
    assert outcome.row == Conversation(
        state=HUMAN,
        via="admin",
        since=NOW,
        last_human_at=NOW,
        expires_at=NOW + rounds.HOLD_DURATION,
        hold=True,
        round_no=4,
        round_origin=STAFF,
        phone_touched=True,
        last_agent_id=BING.id,
    )
    assert outcome.events == (Event("round_started", 4, "admin_number"), Event("phone_reply", 4, "admin_number"))
    held = rounds.hold_command(WAITING_REPLY, NOW, SETTINGS)
    assert held.row.hold and held.row.expires_at == NOW + rounds.HOLD_DURATION
    assert held.row.assignee_id == JIA.id and held.row.reply_due_at is None
    assert held.events == (Event("phone_reply", 4, "admin_number"),)


def test_an_echo_on_an_expired_round_ends_it_and_starts_another():
    outcome = rounds.phone_reply(LAPSED, NOW, SETTINGS)
    assert outcome.events == (ENDED_LAPSED, Event("round_started", 5, "system"), Event("phone_reply", 5, "system"))
    assert outcome.row.assignee_id is None and outcome.row.round_origin == STAFF


# -- taking back -------------------------------------------------------------------------------------------


def test_taking_back_after_a_phone_reply_leaves_it_with_no_one():
    outcome = rounds.reclaim(PHONE_ASSIGNED, NOW, actor_kind="system", reason="account_disabled")
    assert outcome.row == replace(PHONE_ASSIGNED, assignee_id=None, assigned_at=None)
    assert outcome.events == (
        Event("reclaimed", 4, "system", from_account_id=JIA.id, reason="account_disabled"),
    )
    assert not outcome.choose


def test_taking_back_the_customers_round_queues_it_in_its_group():
    outcome = rounds.reclaim(WAITING_REPLY, NOW, actor_kind="timeout", reason=None, default_group_id=DEFAULT)
    assert outcome.row == replace(WAITING_REPLY, assignee_id=None, assigned_at=None, reply_due_at=None, queued_at=NOW)
    assert outcome.events == (Event("reclaimed", 4, "timeout", from_account_id=JIA.id),)
    assert outcome.choose and outcome.tell == rounds.TELL_NOTHING


def test_taking_back_the_customers_round_with_no_group_uses_the_default_group():
    claimed = rounds.claim(GROUPING, NOW - timedelta(minutes=10), JIA, SETTINGS).row
    outcome = rounds.reclaim(claimed, NOW, actor_kind="timeout", reason=None, default_group_id=DEFAULT)
    assert outcome.row == replace(
        claimed, assignee_id=None, assigned_at=None, reply_due_at=None, group_id=DEFAULT, queued_at=NOW
    )
    assert outcome.events == (
        Event("reclaimed", 4, "timeout", from_account_id=JIA.id),
        Event("group_set", 4, "auto", to_group_id=DEFAULT, reason="default_group"),
    )
    with pytest.raises(ValueError):
        rounds.reclaim(claimed, NOW, actor_kind="timeout", reason=None)


@pytest.mark.parametrize(
    "actor_kind, reason", [("timeout", None), ("system", "account_disabled")], ids=["on time", "account disabled"]
)
def test_taking_back_a_round_not_the_customers_ends_it(actor_kind, reason):
    outcome = rounds.reclaim(STAFF_ROUND, NOW, actor_kind=actor_kind, reason=reason)
    assert outcome.row == Conversation(round_no=4, last_agent_id=BING.id)
    assert outcome.events == (
        Event("reclaimed", 4, actor_kind, from_account_id=JIA.id, reason=reason),
        Event("round_ended", 4, actor_kind, from_account_id=JIA.id, reason=reason),
    )
    assert not outcome.choose


# -- ending ------------------------------------------------------------------------------------------------


def test_ending_keeps_only_the_colleague_before_the_last_replier_if_any():
    outcome = rounds.end_round(HELD, NOW, actor_kind="admin_number", reason="bot_command")
    assert outcome.row == Conversation(round_no=4, last_agent_id=JIA.id)
    assert outcome.events == (
        Event("round_ended", 4, "admin_number", from_account_id=JIA.id, reason="bot_command"),
    )


def test_ending_a_round_no_one_replied_in_keeps_the_colleague_before():
    outcome = rounds.end_round(QUEUED, NOW, actor_kind="system", reason="queue_expired")
    assert outcome.row == Conversation(round_no=4, last_agent_id=BING.id)
    assert outcome.events == (Event("round_ended", 4, "system", reason="queue_expired"),)


def test_ending_does_not_look_at_who_has_it():
    outcome = rounds.end_round(WAITING_REPLY, NOW, actor_kind="supervisor", reason=None, actor_account_id=BOSS.id)
    assert outcome.events == (Event("round_ended", 4, "supervisor", BOSS.id, from_account_id=JIA.id),)


def test_an_unknown_actor_kind_is_refused():
    with pytest.raises(ValueError):
        rounds.end_round(QUEUED, NOW, actor_kind="robot", reason=None)
    with pytest.raises(ValueError):
        rounds.reclaim(WAITING_REPLY, NOW, actor_kind="robot", reason=None, default_group_id=DEFAULT)


# -- moments and the module ---------------------------------------------------------------------------------


def test_moments_are_cut_to_the_millisecond_and_have_no_timezone():
    outcome = rounds.claim(QUEUED, NOW + timedelta(microseconds=456), YI, SETTINGS)
    assert outcome.row.assigned_at == NOW
    with pytest.raises(ValueError):
        rounds.claim(QUEUED, NOW.replace(tzinfo=timezone.utc), YI, SETTINGS)
    with pytest.raises(TypeError):
        rounds.claim(QUEUED, "2026-12-15 10:00:00", YI, SETTINGS)


def test_the_constants_match_the_models():
    assert set(rounds.ACTOR_KINDS) == set(ACTOR_KINDS)
    assert set(rounds.VIAS) == set(CONVERSATION_VIAS)


def test_the_module_reads_no_clock_and_imports_no_database():
    tree = ast.parse(Path(rounds.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert imported == {"__future__", "dataclasses", "datetime"}
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}
