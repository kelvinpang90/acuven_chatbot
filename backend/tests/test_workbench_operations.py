"""The manual operations' ground, without a database (CHAT-TASK-049).

DESIGN_WORKBENCH.md sections 6.3 and 6.4: the transaction run again on a
deadlock and when the channel's switch turned under the lock (CHAT-TASK-079), the rows as the rules see them and as they are written back, what
the customer is told, whose room opened up, and filling the queue after the
commit, whose failure is one line of log without the customer's number. The
operations themselves, the locks and the examples are in
test_workbench_operations_db.py, against a database.
"""
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from app.conversations import store
from app.workbench import assignment, operations, rounds

NOW = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CUSTOMER_REF = "60123456789"


class _Begin:
    def __init__(self, engine):
        self.engine = engine

    def __enter__(self):
        self.engine.begun += 1
        return self.engine.connection

    def __exit__(self, kind, value, traceback):
        if kind is None:
            self.engine.committed += 1
        else:
            self.engine.rolled_back += 1
        return False


class _Engine:
    """Counts the transactions begun, committed and rolled back."""

    def __init__(self):
        self.connection = object()
        self.begun = self.committed = self.rolled_back = 0

    def begin(self):
        return _Begin(self)


class _MySQLError(Exception):
    pass


def _error(code: int) -> sa.exc.OperationalError:
    return sa.exc.OperationalError("SELECT 1", {}, _MySQLError(code, "whatever MySQL said"))


# -- the transaction ---------------------------------------------------------------------------


def test_a_deadlock_runs_the_whole_transaction_again():
    engine = _Engine()
    calls = []

    def work(connection):
        calls.append(connection)
        if len(calls) == 1:
            raise _error(store.ER_LOCK_DEADLOCK)
        return "done"

    assert operations.transaction(engine, work) == "done"
    assert calls == [engine.connection, engine.connection]
    assert (engine.begun, engine.committed, engine.rolled_back) == (2, 1, 1)


def test_deadlocks_are_retried_as_often_as_the_conversation_store_does_then_raised():
    engine = _Engine()
    calls = []

    def work(connection):
        calls.append(connection)
        raise _error(store.ER_LOCK_DEADLOCK)

    with pytest.raises(sa.exc.OperationalError):
        operations.transaction(engine, work)
    assert len(calls) == 1 + store.DEADLOCK_RETRIES
    assert engine.committed == 0


def test_any_other_error_is_raised_at_once():
    engine = _Engine()
    calls = []

    def work(connection):
        calls.append(connection)
        raise _error(1205)

    with pytest.raises(sa.exc.OperationalError):
        operations.transaction(engine, work)
    assert len(calls) == 1


# -- the switch turned under the lock ----------------------------------------------------------


def test_a_switch_that_turned_starts_the_whole_transaction_again():
    engine = _Engine()
    calls = []

    def work(connection):
        calls.append(connection)
        if len(calls) == 1:
            raise operations.Switched()
        return "done"

    assert operations.switching(engine, work) == "done"
    assert (engine.begun, engine.committed, engine.rolled_back) == (2, 1, 1)


class _Place:
    tenant_id = 1
    channel_id = 2


class _Placed:
    """A connection that finds the conversation in tenant 1, channel 2; nothing else is asked of it."""

    def execute(self, statement, params=None):
        return self

    def first(self):
        return _Place()


@pytest.mark.parametrize("operation", [operations.claim, operations.handback])
def test_a_switch_that_keeps_turning_is_a_runtime_error_without_the_customer(monkeypatch, operation):
    engine = _Engine()
    engine.connection = _Placed()

    def hold(connection, **kwargs):
        raise operations.Switched()

    monkeypatch.setattr(operations, "hold", hold)
    with pytest.raises(RuntimeError) as raised:
        operation(engine, tenant_id=1, conversation_id=3, actor_id=4, now=NOW)

    assert isinstance(raised.value, operations.SwitchKeptTurning)
    assert CUSTOMER_REF not in str(raised.value)
    assert (engine.begun, engine.committed, engine.rolled_back) == (operations.SWITCH_TRIES, 0, operations.SWITCH_TRIES)


def test_any_other_error_while_switching_is_raised_as_it_is():
    engine = _Engine()

    def work(connection):
        raise _error(1205)

    with pytest.raises(sa.exc.OperationalError):
        operations.switching(engine, work)
    assert engine.begun == 1


# -- between the rows and the rules -----------------------------------------------------------


def _row(**values) -> dict:
    row = {column: None for column in (
        "via", "since", "last_human_at", "expires_at", "round_origin", "group_id", "grouping_due_at",
        "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at", "round_last_replier_id",
        "last_agent_id",
    )}
    return {**row, "state": "ai", "hold": 0, "round_no": 0, "phone_touched": 0, **values}


def test_a_row_as_the_rules_see_it():
    row = _row(
        state="requested",
        via="customer",
        since=MORNING,
        expires_at=MORNING + timedelta(days=1),
        round_no=3,
        round_origin="customer",
        grouping_due_at=MORNING + timedelta(minutes=2),
        menu_options="[4, 7]",
        hold=1,
        last_agent_id=9,
    )
    assert operations.rules_row(row) == rounds.Conversation(
        state="requested",
        via="customer",
        since=MORNING,
        expires_at=MORNING + timedelta(days=1),
        hold=True,
        round_no=3,
        round_origin="customer",
        grouping_due_at=MORNING + timedelta(minutes=2),
        menu_options=(4, 7),
        last_agent_id=9,
    )
    assert operations.rules_row(_row(phone_touched=1)).phone_touched is True
    assert operations.rules_row(_row()) == rounds.Conversation()


class _Recording:
    def __init__(self):
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append((statement, params))


def test_the_row_and_its_records_are_written_at_the_moment():
    connection = _Recording()
    row = rounds.Conversation(
        state="requested",
        since=MORNING,
        expires_at=MORNING + timedelta(days=1),
        round_no=2,
        round_origin="customer",
        grouping_due_at=NOW,
        menu_options=(4, 7),
    )
    events = (
        rounds.Event(rounds.ROUND_STARTED, 2, "system"),
        rounds.Event(rounds.ASSIGNED, 2, "agent", 5, to_account_id=5, reason="claim"),
    )
    operations.write(connection, tenant_id=1, conversation_id=8, outcome=rounds.Outcome(row, events), now=NOW)

    (update, params), *inserts = connection.statements
    assert "UPDATE customer_conversation" in str(update)
    assert params["id"] == 8 and params["now"] == NOW
    assert json.loads(params["menu_options"]) == [4, 7]
    assert (params["state"], params["round_no"], params["grouping_due_at"]) == ("requested", 2, NOW)
    written = [statement.compile().params for statement, _ in inserts]
    assert [(event["kind"], event["reason"]) for event in written] == [("round_started", None), ("assigned", "claim")]
    for event in written:
        assert (event["tenant_id"], event["customer_conversation_id"], event["created_at"]) == (1, 8, NOW)


def test_what_the_customer_is_told():
    assigned = {"assignee_id": 5, "queued_at": None}
    queued = {"assignee_id": None, "queued_at": NOW}
    for after in (assigned, queued):
        assert operations.told(rounds.TELL_NOTHING, after) == operations.TELL_NOTHING
        assert operations.told(rounds.TELL_ASSIGNED, after) == operations.TELL_ASSIGNED
    assert operations.told(rounds.TELL_BY_CHOICE, assigned) == operations.TELL_ASSIGNED
    assert operations.told(rounds.TELL_BY_CHOICE, queued) == operations.TELL_QUEUED


def _account(role="agent", ref=None) -> dict:
    return {"role": role, "crm_user_ref": ref}


@pytest.mark.parametrize(
    "account, owner, reached",
    [
        (_account(ref="crm-1"), "crm-1", True),
        (_account(ref="crm-1"), "crm-2", False),
        (_account(ref="crm-1"), None, False),
        (_account(), "crm-1", False),
        (_account(), None, False),
        # Byte for byte: a difference of case alone is someone else.
        (_account(ref="crm-a"), "CRM-A", False),
        (_account(ref="CRM-A"), "crm-a", False),
        (_account("supervisor"), None, True),
        (_account("supervisor"), "crm-2", True),
        (_account("supervisor", "crm-1"), "crm-2", True),
    ],
)
def test_on_a_linked_channel_a_colleague_reaches_only_their_own(account, owner, reached):
    assert operations.in_reach(True, account, {"crm_owner_ref": owner}) is reached
    assert operations.in_reach(False, account, {"crm_owner_ref": owner}) is True


def test_whose_room_opened_up():
    assert operations.freed({"assignee_id": 5}, {"assignee_id": None}) == 5
    assert operations.freed({"assignee_id": 5}, {"assignee_id": 6}) == 5
    assert operations.freed({"assignee_id": 5}, {"assignee_id": 5}) is None
    assert operations.freed({"assignee_id": None}, {"assignee_id": 6}) is None


def test_a_moment_with_a_timezone_is_refused_before_anything_is_begun():
    engine = _Engine()
    with pytest.raises(ValueError):
        operations.claim(engine, tenant_id=1, conversation_id=1, actor_id=1, now=NOW.replace(tzinfo=timezone.utc))
    assert engine.begun == 0


# -- filling the queue after the commit --------------------------------------------------------


def test_filling_the_queue_returns_what_it_did(monkeypatch):
    done = [assignment.Selection(3, assignment.ASSIGNED, 5, "round_robin")]
    seen = []

    def fill(engine, *, tenant_id, now):
        seen.append((engine, tenant_id, now))
        return done

    monkeypatch.setattr(assignment, "fill_openings", fill)
    engine = object()
    assert operations.fill_openings(engine, tenant_id=1, conversation_id=3, now=NOW) == tuple(done)
    assert seen == [(engine, 1, NOW)]


def test_a_failure_to_fill_the_queue_is_one_line_without_the_customers_number(monkeypatch, caplog):
    def fill(engine, *, tenant_id, now):
        raise RuntimeError(f"Duplicate entry '{CUSTOMER_REF}'")

    monkeypatch.setattr(assignment, "fill_openings", fill)
    with caplog.at_level(logging.WARNING, logger=operations.logger.name):
        assert operations.fill_openings(object(), tenant_id=1, conversation_id=3, now=NOW) is None

    [record] = caplog.records
    text = record.getMessage()
    assert "\n" not in text and record.exc_info is None
    assert CUSTOMER_REF not in text
    assert "RuntimeError" in text and "conversation 3" in text
