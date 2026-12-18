"""A colleague's reply in two steps, without a database (CHAT-TASK-050).

DESIGN_WORKBENCH.md sections 5.11 and 6.3, D-18 and D-28: how a reply's
status moves on each report, when one sent again is kept, what is refused
before anything is begun, and that neither the text nor the customer's number
is in an error or a result's repr. The two steps themselves, the locks and the
operations at the same time are in test_workbench_replies_db.py, against a
database.
"""
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from app.conversations import store
from app.workbench import operations, replies

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CUSTOMER_REF = "60123456789"
BODY = "Your order 4471 ships tomorrow, Puan Aminah."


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
    """Counts the transactions begun, committed and rolled back; `connection` is what each is given."""

    def __init__(self, connection=None):
        self.connection = connection
        self.begun = self.committed = self.rolled_back = 0

    def begin(self):
        return _Begin(self)


class _MySQLError(Exception):
    pass


class _Failing:
    """A connection on which every statement fails as MySQL would, quoting the text and the number."""

    def __init__(self, code: int):
        self.code = code
        self.statements = 0

    def execute(self, statement, params=None):
        self.statements += 1
        raise sa.exc.OperationalError(
            "SELECT 1", {"body": BODY}, _MySQLError(self.code, f"Duplicate entry '{CUSTOMER_REF}' for '{BODY}'")
        )


def _record(engine, **overrides):
    arguments = {
        "tenant_id": 1,
        "conversation_id": 2,
        "account_id": 3,
        "idempotency_key": "k-1",
        "body": BODY,
        "now": NOW,
        **overrides,
    }
    return replies.record(engine, **arguments)


def _report(engine, **overrides):
    arguments = {
        "tenant_id": 1,
        "outbound_id": 4,
        "created_at": NOW_MS,
        "assignee_id": 3,
        "assigned_at": MORNING,
        "outcome": replies.SENT,
        "now": NOW,
        "audit_conversation_id": "7b0c8a52-6f7e-4c43-9d2e-0a8f4f1b2c3d",
        "bot_id": "retail",
        **overrides,
    }
    return replies.report(engine, **arguments)


# -- a reply's status ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, outcome, after",
    [
        ("pending", "sent", "sent"),
        ("pending", "rejected", "failed"),
        ("pending", "no_answer", "unknown"),
        # Marked by the loop, then the answer came after all.
        ("unknown", "sent", "sent"),
        ("unknown", "rejected", "failed"),
        ("unknown", "no_answer", None),
        # Settled: nothing more is written.
        ("sent", "sent", None),
        ("sent", "rejected", None),
        ("sent", "no_answer", None),
        ("failed", "sent", None),
        ("failed", "rejected", None),
        ("failed", "no_answer", None),
    ],
)
def test_how_a_replys_status_moves_on_each_report(status, outcome, after):
    assert replies.next_status(status, outcome) == after


def test_an_unknown_status_or_outcome_is_refused():
    with pytest.raises(ValueError):
        replies.next_status("draft", replies.SENT)
    with pytest.raises(ValueError):
        replies.next_status(replies.PENDING, "maybe")


def test_one_sent_again_is_kept_at_least_a_millisecond_after_the_time_before():
    assert replies.resent_at(MORNING, NOW) == NOW_MS
    assert replies.resent_at(NOW_MS, NOW) == NOW_MS + timedelta(milliseconds=1)
    assert replies.resent_at(NOW_MS + timedelta(seconds=1), NOW) == NOW_MS + timedelta(seconds=1, milliseconds=1)


# -- refused before anything is begun ------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"idempotency_key": ""},
        {"idempotency_key": "k" * 65},
        {"idempotency_key": 17},
        {"body": ""},
        {"body": "  \n "},
        {"body": None},
        {"body": "长" * 30_000},
        {"now": NOW.replace(tzinfo=timezone.utc)},
    ],
)
def test_recording_refuses_what_it_cannot_keep_before_anything_is_begun(overrides):
    engine = _Engine()
    with pytest.raises((ValueError, TypeError)) as raised:
        _record(engine, **overrides)
    assert engine.begun == 0
    assert BODY not in str(raised.value)


def _prepare(connection, conversation):
    return replies.Prepared(BODY)


@pytest.mark.parametrize(
    "overrides",
    [
        {"body": BODY, "prepare": _prepare},
        {"body": None},
        {"body": None, "prepare": None},
        {"body": None, "prepare": "window_closed"},
    ],
)
def test_recording_takes_the_text_or_a_function_preparing_it_and_not_both(overrides):
    engine = _Engine()
    with pytest.raises(ValueError) as raised:
        _record(engine, **overrides)
    assert engine.begun == 0
    assert BODY not in str(raised.value)


@pytest.mark.parametrize("answer", ["", None, 17, replies.Prepared(""), replies.Prepared("长" * 30_000)])
def test_what_prepare_answers_is_checked_without_being_quoted(answer):
    with pytest.raises(ValueError) as raised:
        replies._prepared(answer)
    assert "长" not in str(raised.value)


def test_what_is_prepared_shows_neither_the_text_nor_what_sending_takes():
    prepared = replies.Prepared(BODY, send=(CUSTOMER_REF, "Puan Aminah"))
    recorded = replies.Recorded(2, status=replies.PENDING, outbound_id=4, send=prepared.send)
    for text in (repr(prepared), repr(recorded)):
        assert BODY not in text and CUSTOMER_REF not in text and "Aminah" not in text
    assert replies._prepared(prepared) is prepared
    assert replies._prepared("window_closed") == "window_closed"


def test_a_text_too_long_is_refused_without_being_quoted():
    engine = _Engine()
    body = BODY * 2000
    with pytest.raises(ValueError) as raised:
        _record(engine, body=body)
    assert BODY not in str(raised.value)
    assert engine.begun == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"outcome": "delivered"},
        {"now": NOW.replace(tzinfo=timezone.utc)},
        {"created_at": NOW_MS.replace(tzinfo=timezone.utc)},
        {"audit_conversation_id": ""},
        {"audit_conversation_id": "x" * 37},
        {"bot_id": "b" * 33},
        {"bot_id": None},
    ],
)
def test_reporting_refuses_what_it_cannot_write_before_anything_is_begun(overrides):
    engine = _Engine()
    with pytest.raises((ValueError, TypeError)):
        _report(engine, **overrides)
    assert engine.begun == 0


# -- the database's errors -----------------------------------------------------------------------


@pytest.mark.parametrize("step", [_record, _report])
def test_a_database_error_names_neither_the_text_nor_the_customer(step):
    connection = _Failing(1205)
    engine = _Engine(connection)

    with pytest.raises(replies.ReplyUnavailable) as raised:
        step(engine)

    text = str(raised.value)
    assert BODY not in text and CUSTOMER_REF not in text
    assert "1205" in text and "_MySQLError" in text
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert (engine.begun, engine.committed, engine.rolled_back) == (1, 0, 1)


def test_a_deadlock_is_run_again_as_the_operations_are_then_raised_as_unavailable():
    connection = _Failing(store.ER_LOCK_DEADLOCK)
    engine = _Engine(connection)

    with pytest.raises(replies.ReplyUnavailable):
        _record(engine)

    assert engine.begun == 1 + store.DEADLOCK_RETRIES and engine.committed == 0


class _Place:
    tenant_id = 1
    channel_id = 5
    account_id = 3
    customer_conversation_id = 2


class _Placed:
    """A connection that finds the reply and its conversation in tenant 1; nothing else is asked of it."""

    def execute(self, statement, params=None):
        return self

    def first(self):
        return _Place()

    def one(self):
        return _Place()


@pytest.mark.parametrize("step", [_record, _report])
def test_a_switch_that_keeps_turning_is_still_unavailable(monkeypatch, step):
    engine = _Engine(_Placed())

    def hold(connection, **kwargs):
        raise operations.Switched()

    monkeypatch.setattr(operations, "hold", hold)
    with pytest.raises(replies.ReplyUnavailable, match="kept turning") as raised:
        step(engine)

    assert BODY not in str(raised.value) and CUSTOMER_REF not in str(raised.value)
    assert engine.begun == replies.SWITCH_TRIES and engine.committed == 0


# -- what a result shows -------------------------------------------------------------------------


def _row() -> dict:
    return {"id": 2, "customer_ref": CUSTOMER_REF, "assignee_id": 3, "assigned_at": MORNING}


def test_a_results_repr_has_neither_the_text_nor_the_customers_number():
    recorded = replies.Recorded(
        2, status=replies.PENDING, outbound_id=4, created_at=NOW_MS, round_no=1, assignee_id=3,
        assigned_at=MORNING, before=_row(), after=_row(),
    )
    reported = replies.Reported(4, conversation_id=2, status=replies.SENT, changed=True, before=_row(), after=_row())
    for result in (recorded, reported):
        text = repr(result)
        assert CUSTOMER_REF not in text and BODY not in text
    assert "outbound_id=4" in repr(recorded) and "status='sent'" in repr(reported)


def test_what_a_kept_reply_is_to_the_caller():
    pending = replies.Recorded(2, status=replies.PENDING, outbound_id=4)
    sent = replies.Recorded(2, status=replies.SENT, outbound_id=4)
    refused = replies.Recorded(2, refused=replies.REPLY_PENDING)
    assert (pending.done, pending.to_send, pending.already_sent) == (True, True, False)
    assert (sent.done, sent.to_send, sent.already_sent) == (True, False, True)
    assert (refused.done, refused.to_send, refused.already_sent) == (False, False, False)
