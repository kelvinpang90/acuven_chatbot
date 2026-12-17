"""Asking for a person, answering the menu, asking again in the queue, without a database (CHAT-TASK-066).

DESIGN_WORKBENCH.md 0.4 sections 7.4, 7.1's step 6, 6.3 and 11: what each of
the three functions makes of what CHAT-TASK-051, 055, 062 and 061 answer --
the line, whether the bot answers, the reminders -- with those stood in for.
The operations themselves, against a database, are in
test_workbench_intake_db.py.
"""
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.workbench import answering, followup, grouping, inbound, intake

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 16, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CUSTOMER_REF = "60123456066"
WORDS = "我要退货，订单 778899"
CONVERSATION = 9


def _clock():
    return NOW


def _row(**values) -> dict:
    row = {
        "id": CONVERSATION,
        "tenant_id": 1,
        "channel_id": 2,
        "customer_ref": CUSTOMER_REF,
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "last_human_at": None,
        "expires_at": MORNING + timedelta(hours=24),
        "hold": 0,
        "round_no": 1,
        "round_origin": "customer",
        "group_id": None,
        "grouping_due_at": None,
        "menu_options": None,
        "queued_at": None,
        "assignee_id": None,
        "assigned_at": None,
        "reply_due_at": None,
        "phone_touched": 0,
        "round_last_replier_id": None,
        "last_agent_id": None,
    }
    return {**row, **values}


def _inbound(outcome, **values) -> inbound.Result:
    row = _row(**values)
    return inbound.Result(outcome, conversation_id=CONVERSATION, round_no=row["round_no"], before=row, after=row)


class _Calls:
    """Stands in for the collaborators: records each call, answers as told."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.answers = {}
        for module, name in (
            (inbound, "request"),
            (inbound, "customer_asks"),
            (grouping, "judge_first"),
            (grouping, "answer_menu"),
            (answering, "read"),
            (followup, "notify"),
        ):
            monkeypatch.setattr(module, name, self._stand_in(name))
        self.answers["notify"] = ("claim",)

    def _stand_in(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            answer = self.answers.get(name)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return call

    def names(self):
        return [name for name, _, _ in self.calls]

    def of(self, name):
        """The keywords of the one call to `name`, the engine left out."""
        [kwargs] = [kwargs for called, _, kwargs in self.calls if called == name]
        return {key: value for key, value in kwargs.items() if key != "engine"}

    def positional(self, name):
        """The positional arguments of the one call to `name`."""
        [args] = [args for called, args, _ in self.calls if called == name]
        return args


@pytest.fixture
def calls(monkeypatch):
    return _Calls(monkeypatch)


def _ask(**values):
    key = {"tenant_id": 1, "channel_id": 2, "customer_ref": CUSTOMER_REF, "clock": _clock}
    return intake.ask(object(), **{**key, **values})


def _started(outcome, **values) -> intake.Answer:
    asked = _inbound(outcome, **values)
    return intake.Answer(intake.STARTED, conversation_id=CONVERSATION, round_no=asked.round_no, asked=asked)


def _after(asked, **values):
    return intake.after_asking(object(), asked, **{"messages": [WORDS], "clock": _clock, **values})


def _menu(**values):
    key = {"tenant_id": 1, "channel_id": 2, "customer_ref": CUSTOMER_REF, "clock": _clock}
    return intake.answer_menu(object(), **{**key, **values})


def _grouped(outcome, situation, round_no=1, **values) -> grouping.Result:
    return grouping.Result(outcome, situation, CONVERSATION, round_no=round_no, **values)


# -- refused before anything is done ------------------------------------------------------------


def test_a_clock_that_is_not_a_function_or_gives_a_timezone_is_refused_before_anything(calls):
    with pytest.raises(TypeError):
        _ask(clock=NOW)
    with pytest.raises(ValueError):
        _ask(clock=lambda: NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(TypeError):
        _menu(clock=lambda: "2026-12-16 10:00:00")
    with pytest.raises(TypeError):
        _after(_started(inbound.GROUPING), clock=None)
    assert calls.calls == []


# -- the first step -------------------------------------------------------------------------------


def test_a_channel_that_does_not_assign_after_all_is_the_handover_services(calls):
    calls.answers["request"] = inbound.Result(inbound.NOT_ASSIGNING)
    answer = _ask()
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (intake.HANDOVER, None, False, ())
    assert calls.names() == ["request"]


@pytest.mark.parametrize(
    "outcome, values, notified",
    [
        (inbound.ASSIGNED, {"assignee_id": 5, "assigned_at": NOW_MS}, False),
        (inbound.QUEUED, {"group_id": 3, "queued_at": NOW_MS}, True),
        (inbound.GROUPING, {"grouping_due_at": NOW_MS + timedelta(minutes=2)}, False),
    ],
)
def test_a_round_begun_says_nothing_yet_and_the_queue_is_told_of_at_once(calls, outcome, values, notified):
    calls.answers["request"] = _inbound(outcome, **values)

    answer = _ask(via="tool")

    assert (answer.outcome, answer.say, answer.answers, answer.menu) == (intake.STARTED, None, False, ())
    assert (answer.conversation_id, answer.round_no, answer.asked) == (CONVERSATION, 1, calls.answers["request"])
    assert calls.of("request") == {
        "tenant_id": 1, "channel_id": 2, "customer_ref": CUSTOMER_REF, "now": NOW_MS, "via": "tool",
    }
    if notified:
        assert calls.of("notify") == {"tenant_id": 1, "now": NOW_MS, "queued_ids": (CONVERSATION,)}
        assert answer.claims == ("claim",)
    else:
        assert "notify" not in calls.names() and answer.claims == ()


def test_in_the_queue_asking_again_is_still_queued_and_not_answered(calls):
    calls.answers["request"] = _inbound(inbound.ROUND_IN_PROGRESS, group_id=3, queued_at=MORNING)
    answer = _ask()
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (
        intake.GOING_ON, intake.SAY_STILL_QUEUED, False, (),
    )
    assert intake.LINES[answer.say] is intake.customer_texts.STILL_QUEUED
    assert calls.names() == ["request"]


def test_in_a_round_a_colleague_started_the_customer_asking_makes_it_theirs_and_says_nothing(calls):
    calls.answers["request"] = _inbound(
        inbound.ROUND_IN_PROGRESS, state="human", round_origin="staff", assignee_id=5, assigned_at=MORNING
    )
    calls.answers["customer_asks"] = _inbound(inbound.CHANGED)

    answer = _ask()

    assert (answer.outcome, answer.say, answer.answers) == (intake.GOING_ON, None, False)
    assert calls.names() == ["request", "customer_asks"]
    assert calls.of("customer_asks") == {"tenant_id": 1, "channel_id": 2, "customer_ref": CUSTOMER_REF, "now": NOW_MS}


def test_the_switch_turned_off_between_the_two_is_the_handover_services(calls):
    calls.answers["request"] = _inbound(
        inbound.ROUND_IN_PROGRESS, state="human", round_origin="staff", assignee_id=5, assigned_at=MORNING
    )
    calls.answers["customer_asks"] = inbound.Result(inbound.NOT_ASSIGNING)
    assert _ask().outcome == intake.HANDOVER


@pytest.mark.parametrize(
    "values",
    [
        {"grouping_due_at": NOW_MS + timedelta(minutes=1)},
        {"grouping_due_at": NOW_MS + timedelta(minutes=1), "menu_options": "[1, 2]"},
        {"state": "human", "group_id": 3, "assignee_id": 5, "assigned_at": MORNING},
        {"state": "human", "phone_touched": 1},
        {"state": "human", "round_origin": None},
    ],
)
def test_any_other_round_going_on_says_nothing_and_changes_nothing(calls, values):
    calls.answers["request"] = _inbound(inbound.ROUND_IN_PROGRESS, **values)
    answer = _ask()
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (intake.GOING_ON, None, False, ())
    assert calls.names() == ["request"]


@pytest.mark.parametrize(
    "error", [inbound.InboundUnavailable("cannot start a round (OperationalError, MySQL error 2013)"),
              inbound.DefaultGroupMissing(1)],
)
def test_a_database_error_or_no_default_group_says_nothing_and_does_not_answer(calls, caplog, error):
    calls.answers["request"] = error
    with caplog.at_level(logging.DEBUG, logger="app.workbench.intake"):
        answer = _ask()
    assert answer == intake.Answer(intake.FAILED)
    assert not answer.answers and answer.say is None
    assert len(caplog.records) == 1 and type(error).__name__ in caplog.text and "tenant 1" in caplog.text
    assert CUSTOMER_REF not in caplog.text


# -- the second step -----------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", [intake.GOING_ON, intake.HANDOVER, intake.FAILED])
def test_a_first_step_that_began_no_round_leaves_nothing_to_do(calls, outcome):
    answer = _after(intake.Answer(outcome, intake.SAY_STILL_QUEUED))
    assert (answer.outcome, answer.say, answer.answers) == (intake.NOTHING, None, False)
    assert calls.calls == []


@pytest.mark.parametrize(
    "outcome, values, say",
    [
        (inbound.ASSIGNED, {"assignee_id": 5, "assigned_at": NOW_MS}, intake.SAY_ASSIGNED),
        (inbound.QUEUED, {"group_id": 3, "queued_at": NOW_MS}, intake.SAY_QUEUED),
    ],
)
def test_straight_to_a_colleague_or_the_queue_is_told_as_committed_without_reading_again(calls, outcome, values, say):
    answer = _after(_started(outcome, **values))
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (outcome, say, False, ())
    assert calls.calls == []


def test_a_round_waiting_for_its_group_is_judged_with_the_messages_and_the_reason(calls):
    calls.answers["judge_first"] = _grouped(grouping.ASSIGNED, grouping.WITH_COLLEAGUE, assignee_id=5)
    judge = object()

    answer = _after(_started(inbound.GROUPING), messages=["找人", WORDS], reason="refund", judge=judge)

    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (intake.ASSIGNED, intake.SAY_ASSIGNED, False, ())
    assert answer.grouped is calls.answers["judge_first"]
    called = calls.of("judge_first")
    assert called == {
        "tenant_id": 1, "conversation_id": CONVERSATION, "round_no": 1, "messages": ["找人", WORDS],
        "reason": "refund", "now": NOW_MS, "clock": _clock, "judge": judge,
    }
    assert "notify" not in calls.names()


def test_judged_into_the_queue_is_told_so_not_answered_and_the_queue_told_of(calls):
    calls.answers["judge_first"] = _grouped(grouping.QUEUED, grouping.IN_QUEUE, queued_group_id=3)
    answer = _after(_started(inbound.GROUPING))
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (
        intake.QUEUED, intake.SAY_QUEUED, False, ("claim",),
    )
    assert calls.of("notify") == {"tenant_id": 1, "now": NOW_MS, "queued_ids": (CONVERSATION,)}


def test_cannot_tell_is_the_menu(calls):
    rows = (grouping.MenuRow("wb-category:1", "销售", 1), grouping.MenuRow("wb-category:2", "售后", 2))
    calls.answers["judge_first"] = _grouped(grouping.MENU, grouping.MENU_OUT, menu=rows)
    answer = _after(_started(inbound.GROUPING))
    assert (answer.outcome, answer.say, answer.answers, answer.menu) == (intake.MENU, intake.SAY_MENU, False, rows)


@pytest.mark.parametrize(
    "situation, round_no, answers",
    [
        (grouping.IN_QUEUE, 1, True),  # on time into the default group's queue: the bot answers
        (grouping.WITH_COLLEAGUE, 1, False),  # a colleague claimed it
        (grouping.NO_ROUND, 1, False),  # ended by `menu` or `#bot`: recorded only, no round begun again
        (grouping.NO_ROUND, 2, True),  # another round begun and over since: as it stands
        (grouping.JUDGING, 2, False),  # another round begun since, waiting for its group
        (grouping.IN_QUEUE, 2, True),
        (grouping.HELD, 1, False),
        (grouping.NOT_ASSIGNING, 1, False),
        (grouping.NOT_FOUND, None, False),
    ],
)
def test_a_judgement_void_says_nothing_and_answers_as_the_conversation_stands(calls, situation, round_no, answers):
    calls.answers["judge_first"] = _grouped(grouping.VOID, situation, round_no=round_no)
    answer = _after(_started(inbound.GROUPING))
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (intake.VOID, None, answers, ())
    assert "notify" not in calls.names()


@pytest.mark.parametrize(
    "error", [grouping.GroupingUnavailable("cannot set the group (OperationalError, MySQL error 2013)"),
              grouping.DefaultGroupMissing(1)],
)
def test_the_second_step_failing_says_nothing_and_does_not_answer(calls, caplog, error):
    calls.answers["judge_first"] = error
    with caplog.at_level(logging.DEBUG, logger="app.workbench.intake"):
        answer = _after(_started(inbound.GROUPING))
    assert answer == intake.Answer(intake.FAILED)
    assert f"conversation {CONVERSATION}" in caplog.text
    assert CUSTOMER_REF not in caplog.text and WORDS not in caplog.text


# -- the menu answered ---------------------------------------------------------------------------


def _reading(situation, **values):
    return answering.Reading(situation, conversation_id=CONVERSATION, round_no=1, round_origin="customer", **values)


@pytest.mark.parametrize(
    "situation, answers",
    [
        (answering.NO_ROUND, True),
        (answering.QUEUED, True),
        (answering.JUDGING, False),
        (answering.ASSIGNED, False),
        (answering.HELD, False),
    ],
)
def test_with_the_menu_not_out_there_is_nothing_to_do(calls, situation, answers):
    calls.answers["read"] = _reading(situation)
    answer = _menu(text="2")
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (intake.NOTHING, None, answers, ())
    assert calls.names() == ["read"]


def test_unreadable_says_nothing_and_does_not_answer(calls):
    calls.answers["read"] = answering.Reading(answering.UNREADABLE)
    answer = _menu(text="2")
    assert answer == intake.Answer(intake.FAILED)
    assert calls.names() == ["read"]


@pytest.mark.parametrize(
    "message",
    [{"text": "2"}, {"row_id": "wb-category:2", "row_title": "售后"}, {}],
)
def test_the_message_goes_to_the_menus_answer_as_it_came(calls, message):
    calls.answers["read"] = _reading(answering.MENU_OUT)
    calls.answers["answer_menu"] = _grouped(grouping.ASSIGNED, grouping.WITH_COLLEAGUE, assignee_id=5)
    judge = object()

    answer = _menu(judge=judge, **message)

    assert (answer.outcome, answer.say, answer.answers) == (intake.ASSIGNED, intake.SAY_ASSIGNED, False)
    assert calls.positional("read") == (2, CUSTOMER_REF, NOW_MS)
    assert calls.of("answer_menu") == {
        "tenant_id": 1, "conversation_id": CONVERSATION, "round_no": 1, "now": NOW_MS, "clock": _clock,
        "text": message.get("text"), "row_id": message.get("row_id"), "row_title": message.get("row_title"),
        "judge": judge,
    }


def test_the_menu_answered_into_the_queue_is_told_so_then_answered(calls):
    calls.answers["read"] = _reading(answering.MENU_OUT)
    calls.answers["answer_menu"] = _grouped(grouping.QUEUED, grouping.IN_QUEUE, queued_group_id=3)
    answer = _menu(text="你好")
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (
        intake.QUEUED, intake.SAY_QUEUED, True, ("claim",),
    )


@pytest.mark.parametrize(
    "situation, outcome, answers",
    [
        (grouping.IN_QUEUE, intake.VOID, True),
        (grouping.WITH_COLLEAGUE, intake.VOID, False),
        (grouping.NO_ROUND, intake.VOID, True),
        (grouping.JUDGING, intake.VOID, False),
        (grouping.NOT_FOUND, intake.VOID, False),
        (grouping.NOT_ASSIGNING, intake.HANDOVER, False),
    ],
)
def test_the_menus_answer_void_says_nothing_and_answers_as_it_stands(calls, situation, outcome, answers):
    calls.answers["read"] = _reading(answering.MENU_OUT)
    calls.answers["answer_menu"] = _grouped(grouping.VOID, situation)
    answer = _menu(text="2")
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (outcome, None, answers, ())


def test_the_menus_answer_failing_says_nothing_and_does_not_answer(calls, caplog):
    calls.answers["read"] = _reading(answering.MENU_OUT)
    calls.answers["answer_menu"] = grouping.DefaultGroupMissing(1)
    with caplog.at_level(logging.DEBUG, logger="app.workbench.intake"):
        answer = _menu(text=WORDS)
    assert answer == intake.Answer(intake.FAILED)
    assert caplog.records and CUSTOMER_REF not in caplog.text and WORDS not in caplog.text


# -- the notices, and what is never quoted -------------------------------------------------------------


def test_notices_that_fail_take_nothing_from_the_answer(calls, caplog):
    calls.answers["read"] = _reading(answering.MENU_OUT)
    calls.answers["answer_menu"] = _grouped(grouping.QUEUED, grouping.IN_QUEUE, queued_group_id=3)
    calls.answers["notify"] = RuntimeError(f"no notices for {CUSTOMER_REF}")
    with caplog.at_level(logging.DEBUG, logger="app.workbench.intake"):
        answer = _menu(text="你好")
    assert (answer.outcome, answer.say, answer.answers, answer.claims) == (intake.QUEUED, intake.SAY_QUEUED, True, ())
    assert "RuntimeError" in caplog.text and CUSTOMER_REF not in caplog.text


def test_an_answers_repr_holds_no_customers_number():
    asked = _inbound(inbound.QUEUED, group_id=3, queued_at=NOW_MS)
    answer = intake.Answer(intake.STARTED, claims=("claim",), conversation_id=CONVERSATION, round_no=1, asked=asked)
    assert CUSTOMER_REF not in repr(answer)


def test_the_lines_are_section_11s():
    assert intake.LINES == {
        intake.SAY_ASSIGNED: intake.customer_texts.ASSIGNED,
        intake.SAY_QUEUED: intake.customer_texts.QUEUED,
        intake.SAY_STILL_QUEUED: intake.customer_texts.STILL_QUEUED,
    }
