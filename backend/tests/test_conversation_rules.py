"""The handover rules, without a database (CHAT-TASK-031).

Every moment is given by the test; the idle time is a parameter, so a test can
make it anything.
"""
import itertools
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.conversations import rules
from app.conversations.rules import HOLD_DURATION, Handover
from app.tenancy.models import CONVERSATION_STATES, CONVERSATION_VIAS

NOW = datetime(2026, 12, 13, 10, 0, 0)
DAY = 86400.0
IDLE = timedelta(seconds=DAY)
HOUR = timedelta(hours=1)


def requested(since=NOW - HOUR, via="customer", round_no=1, idle=IDLE) -> Handover:
    return Handover(state="requested", via=via, since=since, expires_at=since + idle, round_no=round_no)


def human(since=NOW - 2 * HOUR, last=NOW - HOUR, via="crm", round_no=1, hold=False, expires_at=None) -> Handover:
    return Handover(
        state="human", via=via, since=since, last_human_at=last,
        expires_at=expires_at or last + IDLE, hold=hold, round_no=round_no,
    )


def ai(round_no=3) -> Handover:
    return Handover(round_no=round_no)


def satisfies_the_checks(row: Handover) -> bool:
    """The four CHECKs of migration 0004 on the top half."""
    in_states = row.state in CONVERSATION_STATES
    via = row.via is None or row.via in CONVERSATION_VIAS
    ai_no_round = row.state != "ai" or (
        row.via is None and row.since is None and row.last_human_at is None
        and row.expires_at is None and not row.hold
    )
    round_times = row.state == "ai" or (row.since is not None and row.expires_at is not None)
    return in_states and via and ai_no_round and round_times


def test_the_vias_are_the_checks():
    assert rules.VIAS == CONVERSATION_VIAS
    assert rules.STATES == CONVERSATION_STATES


def test_the_rules_import_no_database_redis_settings_or_services():
    source = Path(rules.__file__).read_text(encoding="utf-8")
    imported = {line.split()[1] for line in source.splitlines() if line.startswith(("import ", "from "))}
    assert imported == {"__future__", "math", "dataclasses", "datetime"}


# --- in progress, held ----------------------------------------------------------------


def test_no_row_and_the_ai_are_no_round():
    assert not rules.in_progress(None, NOW)
    assert not rules.in_progress(ai(), NOW)
    assert not rules.held(None)
    assert not rules.held(ai())


def test_a_round_is_in_progress_until_its_expiry():
    row = requested(since=NOW - IDLE + HOUR)
    assert rules.in_progress(row, NOW)
    assert rules.in_progress(row, row.expires_at - timedelta(milliseconds=1))
    assert not rules.in_progress(row, row.expires_at)
    assert not rules.in_progress(row, row.expires_at + HOUR)


def test_an_expired_round_nobody_ended_is_still_held():
    row = requested(since=NOW - 2 * IDLE)
    assert not rules.in_progress(row, NOW)
    assert rules.held(row)


# --- request ----------------------------------------------------------------------------


def test_request_without_a_row_starts_the_first_round():
    assert rules.request(None, NOW, "customer", DAY) == Handover(
        state="requested", via="customer", since=NOW, last_human_at=None,
        expires_at=NOW + IDLE, hold=False, round_no=1,
    )


def test_request_with_the_ai_starts_the_next_round():
    after = rules.request(ai(round_no=3), NOW, "tool", DAY)
    assert (after.state, after.via, after.since, after.expires_at, after.round_no) == (
        "requested", "tool", NOW, NOW + IDLE, 4,
    )


def test_request_again_while_waiting_is_no_new_round():
    row = requested()
    assert rules.request(row, NOW, "tool", DAY) is row


def test_request_while_with_the_colleagues_changes_nothing():
    row = human(hold=True, expires_at=NOW + 10 * IDLE)
    assert rules.request(row, NOW, "customer", DAY) is row


def test_request_after_an_expired_round_starts_a_new_one_afresh():
    expired = human(since=NOW - 3 * IDLE, last=NOW - 2 * IDLE, via="crm", round_no=5, hold=True,
                    expires_at=NOW - HOUR)
    assert rules.request(expired, NOW, "customer", DAY) == Handover(
        state="requested", via="customer", since=NOW, last_human_at=None,
        expires_at=NOW + IDLE, hold=False, round_no=6,
    )


def test_the_idle_time_is_the_parameter():
    assert rules.request(None, NOW, "customer", 90.5).expires_at == NOW + timedelta(seconds=90.5)
    assert rules.act(None, NOW, "crm", 60).expires_at == NOW + timedelta(seconds=60)


# --- act --------------------------------------------------------------------------------


def test_act_without_a_round_starts_one_with_the_colleagues():
    assert rules.act(ai(round_no=2), NOW, "phone_app", DAY) == Handover(
        state="human", via="phone_app", since=NOW, last_human_at=NOW,
        expires_at=NOW + IDLE, hold=False, round_no=3,
    )
    assert rules.act(None, NOW, "console", DAY).round_no == 1


def test_act_on_a_waiting_round_takes_it_and_keeps_who_started_it():
    row = requested(since=NOW - HOUR, via="customer", round_no=4)
    assert rules.act(row, NOW, "crm", DAY) == Handover(
        state="human", via="customer", since=NOW - HOUR, last_human_at=NOW,
        expires_at=NOW + IDLE, hold=False, round_no=4,
    )


def test_act_counts_the_idle_time_from_the_latest_action():
    row = human(last=NOW - HOUR)
    after = rules.act(row, NOW, "workbench", DAY)
    assert (after.last_human_at, after.expires_at, after.round_no) == (NOW, NOW + IDLE, row.round_no)


def test_two_actions_out_of_order_go_back_on_nothing():
    row = requested(since=NOW - HOUR)
    later = rules.act(row, NOW, "crm", DAY)
    earlier_arriving_late = rules.act(later, NOW - 30 * timedelta(minutes=1), "phone_app", DAY)
    assert earlier_arriving_late == later


def test_an_action_from_before_the_round_began_counts_from_its_start():
    row = requested(since=NOW)
    after = rules.act(row, NOW - HOUR, "crm", DAY)
    assert (after.state, after.last_human_at, after.expires_at) == ("human", NOW, NOW + IDLE)


def test_a_lower_idle_time_applies_from_the_next_action():
    row = human(last=NOW - HOUR)
    after = rules.act(row, NOW, "crm", 600.0)
    assert after.expires_at == NOW + timedelta(seconds=600)


def test_act_does_not_shorten_a_held_round():
    held_until = NOW + 20 * IDLE
    row = human(hold=True, expires_at=held_until)
    after = rules.act(row, NOW, "crm", DAY)
    assert (after.hold, after.expires_at, after.last_human_at) == (True, held_until, NOW)


def test_act_on_an_expired_round_starts_a_new_one_afresh():
    expired = human(since=NOW - 3 * IDLE, last=NOW - 2 * IDLE, via="crm", round_no=2, hold=True,
                    expires_at=NOW - HOUR)
    assert rules.act(expired, NOW, "console", DAY) == Handover(
        state="human", via="console", since=NOW, last_human_at=NOW,
        expires_at=NOW + IDLE, hold=False, round_no=3,
    )


# --- hold -------------------------------------------------------------------------------


def test_hold_without_a_round_starts_one_held_for_thirty_days():
    assert rules.hold(ai(round_no=1), NOW, "phone_app", DAY) == Handover(
        state="human", via="phone_app", since=NOW, last_human_at=NOW,
        expires_at=NOW + HOLD_DURATION, hold=True, round_no=2,
    )


def test_hold_on_a_waiting_round():
    row = requested(round_no=2)
    after = rules.hold(row, NOW, "phone_app", DAY)
    assert (after.state, after.via, after.hold, after.last_human_at, after.expires_at, after.round_no) == (
        "human", "customer", True, NOW, NOW + HOLD_DURATION, 2,
    )


def test_hold_takes_an_idle_time_longer_than_thirty_days():
    after = rules.hold(None, NOW, "phone_app", 40 * DAY)
    assert after.expires_at == NOW + 40 * IDLE


def test_hold_again_does_not_shorten_the_hold():
    row = human(hold=True, expires_at=NOW + 45 * IDLE)
    after = rules.hold(row, NOW, "phone_app", DAY)
    assert after.expires_at == NOW + 45 * IDLE


def test_hold_on_an_expired_round_starts_a_new_one():
    expired = human(round_no=7, hold=True, expires_at=NOW - HOUR)
    after = rules.hold(expired, NOW, "admin", DAY)
    assert (after.since, after.via, after.expires_at, after.round_no) == (NOW, "admin", NOW + HOLD_DURATION, 8)


# --- end --------------------------------------------------------------------------------


def test_end_clears_the_round_and_keeps_its_number():
    row = human(hold=True, round_no=6, expires_at=NOW + 30 * IDLE)
    after = rules.end(row, NOW)
    assert after == Handover(state="ai", round_no=6)
    assert not rules.held(after)


def test_end_of_an_expired_round_clears_it():
    after = rules.end(requested(since=NOW - 2 * IDLE, round_no=2), NOW)
    assert after == Handover(state="ai", round_no=2)


def test_end_with_the_ai_or_no_row_changes_nothing():
    row = ai()
    assert rules.end(row, NOW) is row
    assert rules.end(None, NOW) is None


def test_the_round_number_moves_only_when_a_round_starts():
    row = rules.request(None, NOW, "customer", DAY)
    assert row.round_no == 1
    row = rules.request(row, NOW + HOUR, "customer", DAY)
    row = rules.act(row, NOW + 2 * HOUR, "crm", DAY)
    row = rules.hold(row, NOW + 3 * HOUR, "phone_app", DAY)
    assert row.round_no == 1
    row = rules.end(row, NOW + 4 * HOUR)
    assert row.round_no == 1
    row = rules.act(row, NOW + 5 * HOUR, "crm", DAY)
    assert row.round_no == 2


# --- what is refused ------------------------------------------------------------------


@pytest.mark.parametrize("rule", [rules.request, rules.act, rules.hold])
@pytest.mark.parametrize("idle", [0, 0.0, -1.0, float("nan"), float("inf"), None, "86400", True])
def test_an_idle_time_not_above_zero_is_refused(rule, idle):
    for row in (None, requested(), human()):
        with pytest.raises(ValueError):
            rule(row, NOW, "customer", idle)


@pytest.mark.parametrize("rule", [rules.request, rules.act, rules.hold])
@pytest.mark.parametrize("via", [None, "", "agent", "CRM"])
def test_a_via_the_check_does_not_allow_is_refused(rule, via):
    for row in (None, requested(), human()):
        with pytest.raises(ValueError):
            rule(row, NOW, via, DAY)


# --- every output keeps the checks ----------------------------------------------------


def _inputs():
    return [
        None,
        ai(round_no=0),
        ai(round_no=4),
        requested(),
        requested(since=NOW),
        requested(since=NOW - 2 * IDLE),
        human(),
        human(last=None, expires_at=NOW + HOUR),
        human(hold=True, expires_at=NOW + 30 * IDLE),
        human(hold=True, expires_at=NOW - HOUR),
        human(since=NOW - 3 * IDLE, last=NOW - 2 * IDLE),
    ]


_MOMENTS = [NOW - IDLE, NOW - HOUR, NOW, NOW + HOUR, NOW + 40 * IDLE]
_IDLES = [0.001, 60.0, DAY, 45 * DAY]


@pytest.mark.parametrize("row", _inputs())
def test_every_output_keeps_the_four_checks(row):
    for now, via, idle in itertools.product(_MOMENTS, CONVERSATION_VIAS, _IDLES):
        outputs = {
            "request": rules.request(row, now, via, idle),
            "act": rules.act(row, now, via, idle),
            "hold": rules.hold(row, now, via, idle),
        }
        for name, after in outputs.items():
            assert satisfies_the_checks(after), (name, row, now, via, idle, after)
            # A round is under way after each of them, so the AI is not answering.
            assert rules.in_progress(after, now), (name, row, now, via, idle, after)
            if rules.in_progress(row, now):
                assert after.round_no == row.round_no
                assert after.since == row.since
                if name != "request":
                    assert after.expires_at >= row.expires_at or not row.hold
                    assert after.last_human_at >= (row.last_human_at or row.since)
            else:
                assert after.round_no == (row or Handover()).round_no + 1
                assert after.since == now
        ended = rules.end(row, now)
        if row is None:
            assert ended is None
        else:
            assert satisfies_the_checks(ended)
            assert ended.state == "ai" and ended.round_no == row.round_no
