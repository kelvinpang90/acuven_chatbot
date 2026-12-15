"""Choosing a colleague, without a database (CHAT-TASK-047).

DESIGN_WORKBENCH.md section 7.2 and REQUIREMENTS_ASSIGNMENT.md section 5's
examples 1, 2, 9 and 10, as far as the rule goes: who the candidates are, the
colleague before, the two base ways and the queue. The transaction around the
rule is tests/test_workbench_assignment_db.py's.

The examples' colleagues: 甲 (`jia`), whose account is the older, and 乙
(`yi`), both of the sales group.
"""
import ast
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.workbench import assignment
from app.workbench.assignment import Choice, Colleague, RoundEvent

NOW = datetime(2026, 12, 15, 10, 0, 0, 123000)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
LIMIT = 5

JIA = Colleague(1, CREATED, None, "online", None, None)
YI = Colleague(2, CREATED + timedelta(days=1), None, "online", None, None)


def _choose(members, strategy="round_robin", **more) -> Choice:
    return assignment.choose(members, now=NOW, strategy=strategy, limit=LIMIT, **more)


# -- the candidates -------------------------------------------------------------------


def test_an_enabled_online_colleague_with_room_is_a_candidate():
    assert assignment.candidates([JIA], now=NOW, limit=LIMIT) == (JIA,)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"presence": "away"}, id="away"),
        pytest.param({"disabled_at": NOW - timedelta(days=1)}, id="disabled"),
        pytest.param({"expires_at": NOW}, id="expiring this very moment"),
        pytest.param({"expires_at": NOW - timedelta(seconds=1)}, id="expired"),
        pytest.param({"in_hand": LIMIT}, id="at the limit"),
        pytest.param({"in_hand": LIMIT + 2}, id="past the limit, by claims and transfers"),
    ],
)
def test_who_is_not_a_candidate(changes):
    assert assignment.candidates([replace(JIA, **changes)], now=NOW, limit=LIMIT) == ()


def test_an_account_expiring_later_with_one_below_the_limit_is_a_candidate():
    jia = replace(JIA, expires_at=NOW + timedelta(milliseconds=1), in_hand=LIMIT - 1)
    assert assignment.candidates([jia], now=NOW, limit=LIMIT) == (jia,)


def test_a_colleague_excluded_this_round_is_not_a_candidate():
    assert assignment.candidates([JIA, YI], now=NOW, limit=LIMIT, excluded={1}) == (YI,)


def test_taken_back_and_transferred_out_exclude_and_a_supervisors_assignment_does_not():
    supervisor = 9
    events = [
        RoundEvent("reclaimed", 1, None),
        # 乙 transferring it out themselves.
        RoundEvent("transferred", 2, 2),
        # A supervisor assigning it from 丙 to someone else (example 9).
        RoundEvent("transferred", 3, supervisor),
        RoundEvent("assigned", 4, None),
        RoundEvent("unassigned", 5, None),
        RoundEvent("transferred", None, supervisor),
    ]
    assert assignment.excluded_this_round(events) == frozenset({1, 2})


def test_example_9_after_a_supervisors_assignment_times_out_only_yi_is_left():
    # 丁 assigned it from 乙 to 甲; 甲 did not reply and was taken back, and is online again.
    supervisor = 9
    events = [RoundEvent("transferred", YI.id, supervisor), RoundEvent("reclaimed", JIA.id, None)]
    excluded = assignment.excluded_this_round(events)
    assert _choose([JIA, YI], excluded=excluded) == Choice(YI.id, "round_robin")


# -- the colleague before --------------------------------------------------------------


def test_example_2_the_colleague_before_is_chosen_though_another_waited_longer():
    jia = replace(JIA, last_auto_assigned_at=NOW - timedelta(days=3))
    yi = replace(YI, last_auto_assigned_at=NOW - timedelta(hours=1))
    assert _choose([jia, yi], last_agent_id=YI.id) == Choice(YI.id, "last_agent")


def test_example_2_the_colleague_before_away_goes_by_round_robin():
    yi = replace(YI, presence="away")
    assert _choose([JIA, yi], last_agent_id=YI.id) == Choice(JIA.id, "round_robin")


@pytest.mark.parametrize(
    "yi, excluded",
    [
        pytest.param(replace(YI, in_hand=LIMIT), (), id="at the limit"),
        pytest.param(YI, (YI.id,), id="taken back this round"),
    ],
)
def test_the_colleague_before_who_is_no_candidate_is_passed_over(yi, excluded):
    assert _choose([JIA, yi], last_agent_id=YI.id, excluded=excluded) == Choice(JIA.id, "round_robin")


def test_the_colleague_before_outside_the_group_is_passed_over():
    assert _choose([JIA], last_agent_id=YI.id) == Choice(JIA.id, "round_robin")


def test_the_colleague_before_comes_first_under_least_busy_too():
    yi = replace(YI, in_hand=4)
    assert _choose([JIA, yi], "least_busy", last_agent_id=YI.id) == Choice(YI.id, "last_agent")


# -- the two base ways ------------------------------------------------------------------


def test_example_1_round_robin_takes_turns():
    # Neither chosen before: 甲's account is the older.
    first = _choose([JIA, YI])
    assert first == Choice(JIA.id, "round_robin")
    # Then 乙 has waited the longest.
    jia = replace(JIA, last_auto_assigned_at=NOW)
    assert _choose([jia, YI]) == Choice(YI.id, "round_robin")
    yi = replace(YI, last_auto_assigned_at=NOW + timedelta(milliseconds=1))
    assert _choose([jia, yi]) == Choice(JIA.id, "round_robin")


def test_round_robin_puts_the_never_chosen_first_then_the_earliest_chosen():
    chosen_long_ago = replace(JIA, last_auto_assigned_at=NOW - timedelta(days=30))
    never = replace(YI, id=3)
    assert _choose([chosen_long_ago, never]) == Choice(3, "round_robin")
    earlier = replace(YI, last_auto_assigned_at=NOW - timedelta(days=31))
    assert _choose([chosen_long_ago, earlier]) == Choice(YI.id, "round_robin")


def test_round_robin_ties_go_to_the_older_account_then_the_lower_id():
    newer_but_lower_id = Colleague(1, CREATED + timedelta(days=1), NOW, "online", None, None)
    older = Colleague(2, CREATED, NOW, "online", None, None)
    assert _choose([newer_but_lower_id, older]) == Choice(2, "round_robin")
    twin = Colleague(3, CREATED, NOW, "online", None, None)
    assert _choose([twin, older]) == Choice(2, "round_robin")


def test_example_10_least_busy_takes_the_one_with_fewest_in_hand():
    jia = replace(JIA, in_hand=3)
    yi = replace(YI, in_hand=1)
    assert _choose([jia, yi], "least_busy") == Choice(YI.id, "least_busy")


def test_least_busy_ties_go_by_round_robin():
    jia = replace(JIA, in_hand=2, last_auto_assigned_at=NOW)
    yi = replace(YI, in_hand=2, last_auto_assigned_at=NOW - timedelta(minutes=1))
    assert _choose([jia, yi], "least_busy") == Choice(YI.id, "least_busy")
    assert _choose([replace(jia, last_auto_assigned_at=None), yi], "least_busy") == Choice(JIA.id, "least_busy")


def test_no_candidate_is_the_queue():
    assert _choose([]) == Choice(None)
    assert _choose([replace(JIA, presence="away"), replace(YI, in_hand=LIMIT)], last_agent_id=YI.id) == Choice(None)


def test_an_unknown_strategy_is_refused():
    with pytest.raises(ValueError):
        _choose([JIA], "random")


# -- the moment written -------------------------------------------------------------------


def test_the_moment_chosen_is_now_or_just_past_the_tenants_latest():
    assert assignment.next_auto_assigned_at(NOW, None) == NOW
    assert assignment.next_auto_assigned_at(NOW, NOW - timedelta(seconds=5)) == NOW
    assert assignment.next_auto_assigned_at(NOW, NOW) == NOW + timedelta(milliseconds=1)
    later = NOW + timedelta(milliseconds=7)
    assert assignment.next_auto_assigned_at(NOW, later) == later + timedelta(milliseconds=1)


def test_a_moment_with_a_timezone_or_none_at_all_is_refused():
    with pytest.raises(ValueError):
        assignment.assign(None, conversation_id=1, now=NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(TypeError):
        assignment.assign(None, conversation_id=1, now="2026-12-15 10:00:00")


# -- the module -------------------------------------------------------------------------


def test_the_module_reads_no_clock():
    tree = ast.parse(Path(assignment.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}


def test_the_module_never_commits_the_callers_transaction():
    source = Path(assignment.__file__).read_text(encoding="utf-8")
    assert ".commit(" not in source and ".rollback(" not in source


def test_assignment_event_is_only_ever_inserted_into():
    source = Path(assignment.__file__).read_text(encoding="utf-8")
    assert "EVENT.insert(" in source
    assert "EVENT.update(" not in source and "EVENT.delete(" not in source
    assert not re.search(r"(?i)\b(update|delete\s+from)\s+`?assignment_event\b", source)


def test_no_account_row_is_locked_exclusively_but_the_chosen_ones():
    source = Path(assignment.__file__).read_text(encoding="utf-8")
    exclusive = re.findall(r'"[^"]*FROM workbench_account[^"]*FOR UPDATE"', source)
    assert exclusive == ['"SELECT id FROM workbench_account WHERE id = :id FOR UPDATE"']
