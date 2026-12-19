"""Claiming, transferring, assigning and handing back, without a database (CHAT-TASK-082).

`views.one`, app.workbench.operations's five, `followup.notify` and
`followup.remind`, `telling.tell` and the runtime engine are stood in for;
nothing is sent and Meta is never reached. Numbers are plainly examples.
"""
import logging
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import Mock, call, patch

import pymysql
import pytest
import sqlalchemy as sa

from app.services import crm_events
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import actions, followup, operations, telling, views
from app.workbench.notices_whatsapp import Claim

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
TENANT = 3
CHANNEL_ID = 7
CONVERSATION = 41
JIA = 11
YI = 12
SALES = 21
AFTER_SALES = 22
CUSTOMER = "60100000082"
ENGINE = object()

VIEWER = views.Viewer(TENANT, JIA, "agent")


def _row(**overrides) -> dict:
    row = {
        "id": CONVERSATION,
        "tenant_id": TENANT,
        "channel_id": CHANNEL_ID,
        "customer_ref": CUSTOMER,
        "assignee_id": None,
        "group_id": None,
        "queued_at": None,
        "grouping_due_at": None,
    }
    return {**row, **overrides}


def _summary(**overrides) -> views.Summary:
    values = {
        "id": CONVERSATION,
        "channel_id": CHANNEL_ID,
        "customer_ref": CUSTOMER,
        "state": "human",
        "via": "customer",
        "since": MORNING,
        "hold": False,
        "last_message_at": MORNING,
        "updated_at": MORNING,
        "assignee": views.Named(JIA, "jia"),
        "assigned_at": MORNING,
        "group": None,
        "waiting_for_group": False,
        "queued_at": None,
        "reply_due_at": None,
        "phone_touched": False,
        "assigning": True,
    }
    return views.Summary(**{**values, **overrides})


def _done(before: dict, after: dict, tell=operations.TELL_NOTHING) -> operations.Result:
    queued_group = after["group_id"] if after["queued_at"] is not None else None
    return operations.Result(
        CONVERSATION, before=before, after=after, assignee_id=after["assignee_id"], queued_group_id=queued_group,
        tell=tell,
    )


def _claim_of(name: str) -> Claim:
    return Claim(
        purpose="queue", tenant_id=TENANT, channel_id=CHANNEL_ID, phone_number_id="111", template_name="queue_waiting",
        language="en", account_id=13, notice_id=901, at=NOW_MS, group_name=name, number="60199999999",
    )


class Stand:
    """The stand-ins, in one place: what each was called with, in order."""

    def __init__(self, result: operations.Result | None = None, seen=None, after_summary=None, claims=()):
        self.calls = Mock()
        self.result = result
        self.one = Mock(side_effect=[seen if seen is not None else _summary(), after_summary or _summary()])
        self.calls.attach_mock(self.one, "one")
        self.operation = Mock(return_value=result)
        self.calls.attach_mock(self.operation, "operation")
        self.notify = Mock(return_value=tuple(claims))
        self.calls.attach_mock(self.notify, "notify")
        self.remind = Mock(return_value=())
        self.calls.attach_mock(self.remind, "remind")
        self.tell = Mock(return_value=True)
        self.calls.attach_mock(self.tell, "tell")

    def patches(self, name: str):
        return [
            patch.object(views, "one", self.one),
            patch.object(operations, name, self.operation),
            patch.object(followup, "notify", self.notify),
            patch.object(followup, "remind", self.remind),
            patch.object(telling, "tell", self.tell),
            patch.object(tenancy_db, "runtime_engine", Mock(return_value=ENGINE)),
        ]


def _run(stand: Stand, name: str, do):
    patches = stand.patches(name)
    for patcher in patches:
        patcher.start()
    try:
        return do()
    finally:
        for patcher in reversed(patches):
            patcher.stop()


OPERATIONS = {
    "claim": (lambda: actions.claim(VIEWER, CONVERSATION, now=NOW), {}),
    "transfer": (lambda: actions.transfer(VIEWER, CONVERSATION, target_id=YI, now=NOW), {"target_id": YI}),
    "assign": (lambda: actions.assign(VIEWER, CONVERSATION, target_id=YI, now=NOW), {"target_id": YI}),
    "transfer_to_group": (
        lambda: actions.transfer_to_group(VIEWER, CONVERSATION, group_id=SALES, now=NOW),
        {"group_id": SALES},
    ),
    "handback": (lambda: actions.handback(VIEWER, CONVERSATION, now=NOW), {}),
}


# -- each of the five -------------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_each_calls_its_operation_as_the_viewer_and_answers_the_summary_after(name):
    do, more = OPERATIONS[name]
    after = _summary(state="ai", assignee=None)
    stand = Stand(_done(_row(), _row()), after_summary=after)

    action = _run(stand, name, do)

    stand.operation.assert_called_once_with(
        ENGINE, tenant_id=TENANT, conversation_id=CONVERSATION, actor_id=JIA, now=NOW_MS, **more
    )
    assert stand.one.call_args_list == [call(VIEWER, CONVERSATION, now=NOW_MS)] * 2
    assert (action.done, action.refused, action.summary, action.queued) == (True, None, after, False)
    stand.notify.assert_not_called()


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_a_conversation_not_seen_is_not_found_and_nothing_is_done(name):
    do, _ = OPERATIONS[name]
    stand = Stand()
    stand.one.side_effect = [None]

    action = _run(stand, name, do)

    assert (action.refused, action.summary) == ("conversation_not_found", None)
    stand.operation.assert_not_called()
    stand.notify.assert_not_called()
    actions.finish(action)
    stand.tell.assert_not_called()
    stand.remind.assert_not_called()


def test_a_refusal_is_answered_as_it_is_with_the_summary_and_nothing_told():
    refused = operations.Result(CONVERSATION, refused="already_assigned", before=_row(), after=_row())
    after = _summary(assignee=views.Named(YI, "yi"))
    stand = Stand(refused, after_summary=after)

    action = _run(stand, "claim", OPERATIONS["claim"][0])

    assert (action.done, action.refused, action.summary) == (False, "already_assigned", after)
    stand.notify.assert_not_called()
    actions.finish(action)
    stand.tell.assert_not_called()
    stand.remind.assert_not_called()


@pytest.mark.parametrize(
    "arguments",
    [
        ("not a viewer", CONVERSATION, NOW),
        (VIEWER, True, NOW),
        (VIEWER, CONVERSATION, "today"),
    ],
)
def test_wrong_arguments_are_errors_before_anything_is_read(arguments):
    viewer, conversation, now = arguments
    stand = Stand()

    with pytest.raises((TypeError, ValueError)):
        _run(stand, "claim", lambda: actions.claim(viewer, conversation, now=now))

    stand.one.assert_not_called()


# -- the page notices -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "before, after, queued",
    [
        # Held, then in a group's queue: in.
        (_row(assignee_id=JIA, group_id=SALES), _row(group_id=AFTER_SALES, queued_at=NOW_MS), True),
        # From one group's queue to another's: in.
        (_row(group_id=SALES, queued_at=MORNING), _row(group_id=AFTER_SALES, queued_at=NOW_MS), True),
        # Another group, the same moment: in.
        (_row(group_id=SALES, queued_at=NOW_MS), _row(group_id=AFTER_SALES, queued_at=NOW_MS), True),
        # Waiting for its group, then queued: in.
        (_row(grouping_due_at=NOW_MS), _row(group_id=SALES, queued_at=NOW_MS), True),
        # Straight to a colleague: not.
        (_row(assignee_id=JIA, group_id=SALES), _row(assignee_id=YI, group_id=AFTER_SALES), False),
        # Still in the same queue as it was: not.
        (_row(group_id=SALES, queued_at=MORNING), _row(group_id=SALES, queued_at=MORNING), False),
        # Taken out of a queue: not.
        (_row(group_id=SALES, queued_at=MORNING), _row(assignee_id=JIA, group_id=SALES), False),
    ],
    ids=["held-to-queue", "queue-to-queue", "same-moment-other-group", "grouping-to-queue", "to-colleague",
         "same-queue", "out-of-queue"],
)
def test_the_page_notices_are_written_only_when_it_went_into_a_queue(before, after, queued):
    stand = Stand(_done(before, after), claims=[_claim_of("After-sales")])

    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])

    assert action.queued is queued
    if queued:
        stand.notify.assert_called_once_with(ENGINE, tenant_id=TENANT, now=NOW_MS, queued_ids=(CONVERSATION,))
    else:
        stand.notify.assert_not_called()


def test_the_page_notices_are_written_before_the_answer_and_nothing_is_sent():
    before, after = _row(assignee_id=JIA, group_id=SALES), _row(group_id=AFTER_SALES, queued_at=NOW_MS)
    stand = Stand(_done(before, after, tell=operations.TELL_QUEUED), claims=[_claim_of("After-sales")])

    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])

    assert [entry[0] for entry in stand.calls.mock_calls] == ["one", "operation", "notify", "one"]
    stand.tell.assert_not_called()
    stand.remind.assert_not_called()
    assert action.tell == "queued"


# -- telling the customer, then the supervisors ----------------------------------------------------


@pytest.mark.parametrize(
    "tell, line",
    [(operations.TELL_ASSIGNED, telling.ASSIGNED), (operations.TELL_QUEUED, telling.QUEUED)],
)
def test_finish_tells_the_customer_the_line_the_operation_gave_and_then_reminds(tell, line):
    before, after = _row(grouping_due_at=NOW_MS), _row(group_id=SALES, queued_at=NOW_MS)
    claims = [_claim_of("Sales")]
    stand = Stand(_done(before, after, tell=tell), claims=claims)
    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])
    stand.calls.reset_mock()

    _run(stand, "transfer_to_group", lambda: actions.finish(action))

    assert stand.calls.mock_calls == [
        call.tell(CHANNEL_ID, CUSTOMER, line),
        call.remind(ENGINE, tuple(claims)),
    ]


def test_a_claim_while_waiting_for_its_group_tells_the_customer_it_went_to_a_colleague():
    before, after = _row(grouping_due_at=NOW_MS), _row(assignee_id=JIA)
    stand = Stand(_done(before, after, tell=operations.TELL_ASSIGNED))
    action = _run(stand, "claim", OPERATIONS["claim"][0])

    _run(stand, "claim", lambda: actions.finish(action))

    assert action.tell == "assigned"
    stand.tell.assert_called_once_with(CHANNEL_ID, CUSTOMER, telling.ASSIGNED)
    stand.remind.assert_not_called()


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_nothing_to_tell_tells_nothing(name):
    stand = Stand(_done(_row(assignee_id=JIA), _row(assignee_id=YI)))
    action = _run(stand, name, OPERATIONS[name][0])

    _run(stand, name, lambda: actions.finish(action))

    stand.tell.assert_not_called()
    stand.remind.assert_not_called()


def test_finish_tells_the_customer_reminds_all_the_same_when_telling_raises(caplog):
    before, after = _row(grouping_due_at=NOW_MS), _row(group_id=SALES, queued_at=NOW_MS)
    stand = Stand(_done(before, after, tell=operations.TELL_QUEUED), claims=[_claim_of("Sales")])
    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])
    stand.tell.side_effect = ValueError(f"cannot tell {CUSTOMER}")

    _run(stand, "transfer_to_group", lambda: actions.finish(action))

    stand.remind.assert_called_once()
    assert "ValueError" in caplog.text
    assert str(CONVERSATION) in caplog.text
    assert CUSTOMER not in caplog.text


def test_finish_raises_nothing_when_reminding_raises(caplog):
    before, after = _row(grouping_due_at=NOW_MS), _row(group_id=SALES, queued_at=NOW_MS)
    stand = Stand(_done(before, after, tell=operations.TELL_QUEUED), claims=[_claim_of("Sales")])
    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])
    stand.remind.side_effect = RuntimeError(f"no WhatsApp for {CUSTOMER}")

    _run(stand, "transfer_to_group", lambda: actions.finish(action))

    stand.tell.assert_called_once()
    assert "RuntimeError" in caplog.text
    assert CUSTOMER not in caplog.text


def test_finish_raises_nothing_when_both_raise_and_on_what_is_no_action():
    before, after = _row(grouping_due_at=NOW_MS), _row(group_id=SALES, queued_at=NOW_MS)
    stand = Stand(_done(before, after, tell=operations.TELL_QUEUED), claims=[_claim_of("Sales")])
    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])
    stand.tell.side_effect = RuntimeError("no")
    stand.remind.side_effect = RuntimeError("no")

    _run(stand, "transfer_to_group", lambda: actions.finish(action))
    actions.finish(None)
    actions.finish(actions.Action(CONVERSATION))

    assert stand.tell.call_count == 1
    assert stand.remind.call_count == 1


# -- what cannot be read or done --------------------------------------------------------------------


def test_done_and_the_summary_not_read_after_is_still_done(caplog):
    before, after = _row(assignee_id=JIA, group_id=SALES), _row(group_id=AFTER_SALES, queued_at=NOW_MS)
    stand = Stand(_done(before, after))
    stand.one.side_effect = [_summary(), views.ViewsUnavailable("cannot read (OperationalError, MySQL error 2013)")]

    action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])

    assert (action.done, action.summary, action.queued) == (True, None, True)
    stand.notify.assert_called_once()
    assert "ViewsUnavailable" in caplog.text
    assert str(CONVERSATION) in caplog.text


def test_the_first_read_failing_is_raised_as_it_is_and_nothing_is_done():
    stand = Stand()
    stand.one.side_effect = views.ViewsUnavailable("cannot read (OperationalError, MySQL error 2013)")

    with pytest.raises(views.ViewsUnavailable):
        _run(stand, "claim", OPERATIONS["claim"][0])

    stand.operation.assert_not_called()


def _database_error() -> sa.exc.OperationalError:
    words = f"Lock wait timeout exceeded for customer_ref '{CUSTOMER}'"
    return sa.exc.OperationalError(f"SELECT * WHERE customer_ref = '{CUSTOMER}'", {}, pymysql.err.OperationalError(1205, words))


@pytest.mark.parametrize("name", list(OPERATIONS))
def test_a_database_error_in_the_operation_is_the_fixed_error_without_mysqls_words(name):
    stand = Stand()
    stand.operation.side_effect = _database_error()

    with pytest.raises(actions.ActionUnavailable) as raised:
        _run(stand, name, OPERATIONS[name][0])

    assert isinstance(raised.value, views.ViewsUnavailable)
    assert "OperationalError, MySQL error 1205" in str(raised.value)
    assert CUSTOMER not in str(raised.value) and CUSTOMER not in repr(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    stand.notify.assert_not_called()


def test_the_switch_turning_every_time_is_the_fixed_error():
    stand = Stand()
    stand.operation.side_effect = operations.SwitchKeptTurning("the channel's assignment switch kept turning")

    with pytest.raises(actions.ActionUnavailable, match="SwitchKeptTurning"):
        _run(stand, "handback", OPERATIONS["handback"][0])


def test_no_usable_database_is_the_fixed_error():
    stand = Stand()

    def runtime_engine():
        raise tenancy_db.InstanceError("no database configured")

    patches = stand.patches("claim")
    patches[-1] = patch.object(tenancy_db, "runtime_engine", runtime_engine)
    for patcher in patches:
        patcher.start()
    try:
        with pytest.raises(actions.ActionUnavailable, match="InstanceError"):
            actions.claim(VIEWER, CONVERSATION, now=NOW)
    finally:
        for patcher in reversed(patches):
            patcher.stop()
    stand.operation.assert_not_called()


# -- what is shown ----------------------------------------------------------------------------------


def test_the_customer_is_in_no_repr_and_no_log_line(caplog):
    before, after = _row(grouping_due_at=NOW_MS), _row(group_id=SALES, queued_at=NOW_MS)
    stand = Stand(_done(before, after, tell=operations.TELL_QUEUED), claims=[_claim_of("Sales")])

    with caplog.at_level(logging.DEBUG, logger="app"):
        action = _run(stand, "transfer_to_group", OPERATIONS["transfer_to_group"][0])
        stand.tell.side_effect = RuntimeError(CUSTOMER)
        stand.remind.side_effect = RuntimeError(CUSTOMER)
        _run(stand, "transfer_to_group", lambda: actions.finish(action))

    shown = repr(action) + repr(action.later) + caplog.text + " ".join(repr(record.args) for record in caplog.records)
    assert CUSTOMER not in shown
    assert "60199999999" not in shown
    assert action.later.customer_ref == CUSTOMER


def test_put_in_queue_needs_both_rows():
    after = _row(group_id=SALES, queued_at=NOW_MS - timedelta(seconds=1))
    assert actions.put_in_queue(None, after) is False
    assert actions.put_in_queue(_row(), None) is False
    assert actions.put_in_queue(_row(), after) is True


# -- the CRM the channel is linked to (CHAT-TASK-099) ------------------------------------------------

# The top half of the conversation's row: with the AI, and in a round claimed on the workbench.
WITH_THE_AI = {"state": "ai", "via": None, "since": None, "last_human_at": None, "expires_at": None, "hold": 0,
               "round_no": 0}
CLAIMED = {"state": "human", "via": "workbench", "since": NOW_MS, "last_human_at": NOW_MS,
           "expires_at": NOW_MS + timedelta(hours=2), "hold": 0, "round_no": 1}
HANDED_BACK = {**CLAIMED, "state": "ai", "expires_at": NOW_MS}


def _linked_channel() -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=CHANNEL_ID, phone_number_id="111", status="active", tenant_id=TENANT, tenant_slug="acme",
        tenant_status="active", app_id="1000000001", business_token="token-for-tests", app_secret="secret-for-tests",
        handover="workbench", crm_linked=True,
    )


def _linked(before: dict, after: dict, *, linked=True) -> operations.Result:
    return replace(_done(_row(**before), _row(**after)), linked=linked)


def _pushed(stand: Stand, name: str, *, enqueue=None):
    """Run `name`, the CRM's queue stood in for; the action, what was queued, and the channel looked up."""
    queued = []

    def recording(event_type, who, **kwargs):
        queued.append({"type": event_type, "who": who, "turn": resolve.turn_channel(), **kwargs})

    channel = _linked_channel()
    with patch.object(crm_events, "enqueue", enqueue or Mock(side_effect=recording)), \
            patch.object(resolve, "channel_by_id", Mock(return_value=channel)) as found:
        action = _run(stand, name, OPERATIONS[name][0])
    return action, queued, found


def test_a_claim_on_a_linked_channel_is_pushed_as_the_row_committed_before_the_answer():
    stand = Stand(_linked(WITH_THE_AI, CLAIMED))

    action, queued, found = _pushed(stand, "claim")

    assert action.done
    found.assert_called_once_with(CHANNEL_ID)
    [event] = queued
    assert event == {
        "type": "handover_changed",
        "who": {"phone": CUSTOMER, "bsuid": None, "profile_name": None},
        "turn": _linked_channel(),
        "occurred_at": NOW_MS.timestamp(),
        "key_id": CUSTOMER,
        "handover": {"active": True, "expires_at": crm_events.utc((NOW_MS + timedelta(hours=2)).timestamp())},
    }


def test_a_hand_back_on_a_linked_channel_is_pushed_not_active():
    stand = Stand(_linked(CLAIMED, HANDED_BACK))

    _, queued, _ = _pushed(stand, "handback")

    [event] = queued
    assert event["handover"] == {"active": False, "expires_at": None}


def test_a_refusal_or_a_top_half_as_it_was_is_not_pushed():
    refused = operations.Result(CONVERSATION, refused="no_round", before=_row(**WITH_THE_AI), after=_row(**WITH_THE_AI))
    for result, name in ((refused, "handback"), (_linked(CLAIMED, CLAIMED), "claim")):
        _, queued, found = _pushed(Stand(result), name)

        assert queued == []
        found.assert_not_called()


def test_a_channel_not_linked_is_not_pushed_and_nothing_is_read_for_it():
    stand = Stand(_linked(WITH_THE_AI, CLAIMED, linked=False))

    action, queued, found = _pushed(stand, "claim")

    assert action.done
    assert queued == []
    found.assert_not_called()


def test_a_queue_that_raises_changes_nothing_of_the_answer_and_logs_no_customer(caplog):
    stand = Stand(_linked(WITH_THE_AI, CLAIMED))
    failing = Mock(side_effect=RuntimeError(f"cannot queue {CUSTOMER}"))

    action, _, _ = _pushed(stand, "claim", enqueue=failing)

    assert failing.call_count == 1
    assert (action.done, action.summary) == (True, _summary())
    assert "RuntimeError" in caplog.text
    assert CUSTOMER not in caplog.text + " ".join(repr(record.args) for record in caplog.records)
