"""The operations an inbound message brings about, without a database (CHAT-TASK-051).

DESIGN_WORKBENCH.md sections 6.3 and 7.4: what is refused before anything is
begun, what a round the customer began came to, a channel that does not assign
answered before anything is written, a deadlock run again, and a database
error or a result that names no customer's number. The operations themselves,
the locks and the rows written are in test_workbench_inbound_db.py, against a
database.
"""
from datetime import datetime, timezone

import pytest
import sqlalchemy as sa

from app.conversations import store
from app.workbench import inbound

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
CUSTOMER_REF = "60123456789"


class _Answer:
    def __init__(self, value):
        self.value = value

    def scalar(self):
        return self.value

    def scalar_one(self):
        return self.value


class _Connection:
    """Answers the statements it knows by a piece of their text; anything else fails the test."""

    def __init__(self, answers, failures=()):
        self.answers = answers
        self.failures = list(failures)
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append(str(statement))
        if self.failures:
            raise self.failures.pop(0)
        for marker, value in self.answers.items():
            if marker in str(statement):
                return _Answer(value)
        raise AssertionError(f"not expected here: {statement}")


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
    def __init__(self, connection=None):
        self.connection = connection
        self.begun = self.committed = self.rolled_back = 0

    def begin(self):
        return _Begin(self)


class _MySQLError(Exception):
    pass


# The tenant has no settings row: the channel does not assign.
_NO_SETTINGS = {"SELECT id FROM customer_conversation": None, "SELECT COUNT(*) FROM assignment_settings": 0}


def _key():
    return {"tenant_id": 1, "channel_id": 2, "customer_ref": CUSTOMER_REF, "now": NOW}


def _all_four(engine):
    return {
        "request": inbound.request(engine, **_key()),
        "customer_asks": inbound.customer_asks(engine, **_key()),
        "from_phone": inbound.from_phone(engine, **_key()),
        "hold": inbound.from_phone(engine, **_key(), hold=True),
        "end_round": inbound.end_round(engine, **_key(), actor_kind="admin_number", reason="bot_command"),
    }


# -- refused before anything is begun -----------------------------------------------------------


def test_a_moment_with_a_timezone_is_refused_before_anything_is_begun():
    engine = _Engine()
    key = {**_key(), "now": NOW.replace(tzinfo=timezone.utc)}
    with pytest.raises(ValueError):
        inbound.request(engine, **key)
    with pytest.raises(ValueError):
        inbound.customer_asks(engine, **key)
    with pytest.raises(ValueError):
        inbound.from_phone(engine, **key)
    with pytest.raises(ValueError):
        inbound.end_round(engine, **key, actor_kind="system", reason=None)
    with pytest.raises(TypeError):
        inbound.request(engine, **{**_key(), "now": "2026-12-16 10:00:00"})
    assert engine.begun == 0


@pytest.mark.parametrize("customer_ref", ["", "6" * 65, 60123456789, None])
def test_a_customer_reference_that_cannot_be_stored_is_refused_without_being_quoted(customer_ref):
    engine = _Engine()
    with pytest.raises(ValueError) as refused:
        inbound.request(engine, **{**_key(), "customer_ref": customer_ref})
    assert "60123456789" not in str(refused.value) and "6666" not in str(refused.value)
    assert engine.begun == 0


def test_a_round_the_customer_asks_for_is_theirs_or_the_tools():
    engine = _Engine()
    for via in ("phone_app", "workbench", "admin", "nobody"):
        with pytest.raises(ValueError):
            inbound.request(engine, **_key(), via=via)
    assert engine.begun == 0


def test_no_colleagues_account_ends_a_round_from_an_inbound_message():
    assert inbound.END_ACTOR_KINDS == ("auto", "timeout", "admin_number", "system")
    engine = _Engine()
    for actor_kind in ("agent", "supervisor", "customer"):
        with pytest.raises(ValueError):
            inbound.end_round(engine, **_key(), actor_kind=actor_kind, reason="bot_command")
    for reason in ("", "x" * 33, 7):
        with pytest.raises(ValueError):
            inbound.end_round(engine, **_key(), actor_kind="system", reason=reason)
    with pytest.raises(TypeError):
        inbound.from_phone(engine, **_key(), hold="yes")
    assert engine.begun == 0


# -- what came of it ------------------------------------------------------------------------


def test_what_a_round_the_customer_began_came_to():
    assert inbound.started_outcome({"assignee_id": 5, "queued_at": None}) == inbound.ASSIGNED
    assert inbound.started_outcome({"assignee_id": None, "queued_at": NOW}) == inbound.QUEUED
    assert inbound.started_outcome({"assignee_id": None, "queued_at": None}) == inbound.GROUPING


def test_which_outcomes_apply_and_which_changed_something():
    for outcome in (inbound.ASSIGNED, inbound.QUEUED, inbound.GROUPING, inbound.CHANGED):
        result = inbound.Result(outcome)
        assert result.applies and result.changed, outcome
    for outcome in (inbound.ROUND_IN_PROGRESS, inbound.UNCHANGED):
        result = inbound.Result(outcome)
        assert result.applies and not result.changed, outcome
    assert not inbound.Result(inbound.NOT_ASSIGNING).applies
    assert not inbound.Result(inbound.NOT_ASSIGNING).changed


def test_a_results_repr_holds_no_customers_number():
    row = {"id": 3, "customer_ref": CUSTOMER_REF, "round_no": 1}
    result = inbound.Result(inbound.CHANGED, conversation_id=3, round_no=1, before=row, after=row)
    assert CUSTOMER_REF not in repr(result)


def test_the_default_group_missing_names_the_tenant_only():
    error = inbound.DefaultGroupMissing(7)
    assert error.tenant_id == 7
    assert "tenant 7" in str(error) and "default group" in str(error)
    assert "category" not in str(error)


# -- a channel that does not assign ---------------------------------------------------------


def test_a_tenant_without_settings_is_answered_as_not_assigning_with_nothing_written():
    connection = _Connection(_NO_SETTINGS)
    engine = _Engine(connection)
    for name, result in _all_four(engine).items():
        assert result.outcome == inbound.NOT_ASSIGNING and not result.applies, name
        assert (result.before, result.after, result.conversation_id) == (None, None, None), name
    assert not any(statement.lstrip().startswith(("INSERT", "UPDATE")) for statement in connection.statements)
    assert engine.rolled_back == 0


# -- the database's errors ------------------------------------------------------------------


def _error(code: int) -> sa.exc.OperationalError:
    return sa.exc.OperationalError(
        "SELECT id FROM customer_conversation WHERE customer_ref = %(customer_ref)s",
        {"customer_ref": CUSTOMER_REF},
        _MySQLError(code, f"something about '{CUSTOMER_REF}'"),
    )


def test_a_deadlock_runs_the_whole_transaction_again():
    connection = _Connection(_NO_SETTINGS, failures=[_error(store.ER_LOCK_DEADLOCK)])
    engine = _Engine(connection)
    assert inbound.request(engine, **_key()).outcome == inbound.NOT_ASSIGNING
    assert (engine.begun, engine.committed, engine.rolled_back) == (2, 1, 1)


def test_a_database_error_names_neither_the_customer_nor_mysqls_words():
    for name in ("request", "customer_asks", "from_phone", "end_round"):
        engine = _Engine(_Connection(_NO_SETTINGS, failures=[_error(2013)]))
        call = getattr(inbound, name)
        extra = {"actor_kind": "system", "reason": "menu_keyword"} if name == "end_round" else {}
        with pytest.raises(inbound.InboundUnavailable) as raised:
            call(engine, **_key(), **extra)
        text = str(raised.value)
        assert CUSTOMER_REF not in text and "something about" not in text, name
        assert "_MySQLError" in text and "2013" in text, name
        assert raised.value.__cause__ is None and raised.value.__suppress_context__, name
        assert engine.committed == 0, name


def test_the_last_deadlock_is_raised_as_unavailable():
    failures = [_error(store.ER_LOCK_DEADLOCK) for _ in range(1 + store.DEADLOCK_RETRIES)]
    engine = _Engine(_Connection(_NO_SETTINGS, failures=failures))
    with pytest.raises(inbound.InboundUnavailable) as raised:
        inbound.end_round(engine, **_key(), actor_kind="system", reason="menu_keyword")
    assert str(store.ER_LOCK_DEADLOCK) in str(raised.value)
    assert engine.begun == 1 + store.DEADLOCK_RETRIES
