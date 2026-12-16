"""Setting a round's group, without a database (CHAT-TASK-055).

DESIGN_WORKBENCH.md section 7.1 and D-13: the menu's rows and their ids, how
an answer to the menu is recognised without the model, how a conversation
stands, what is refused before anything is begun, and errors and log lines
that quote neither the customer's words nor their number. Setting the group
itself, the locks and the rows written are in test_workbench_grouping_db.py,
against a database.
"""
import logging
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from app.workbench import grouping, inbound

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
CUSTOMER_REF = "60123456789"
WORDS = "我要退货 order 778899"

SALES = grouping.Category(11, "Sales", "Buying something", 1)
AFTER_SALES = grouping.Category(12, "After-sales", None, 2)
BILLING = grouping.Category(13, "Billing", "Invoices", 3)
# The menu as sent: Sales, then After-sales, then Billing.
MENU = (11, 12, 13)
CATEGORIES = (SALES, AFTER_SALES, BILLING)


# -- the menu's rows ----------------------------------------------------------------------------


def test_a_rows_id_is_the_prefix_and_the_category_and_reads_back():
    assert grouping.menu_row_id(12) == f"{grouping.MENU_ROW_PREFIX}12"
    assert grouping.category_of_row(grouping.menu_row_id(12)) == 12
    assert grouping.category_of_row(grouping.menu_row_id(987654321)) == 987654321


@pytest.mark.parametrize(
    "row_id",
    [
        "sku:12",
        "retail",
        "qq:0",
        "12",
        grouping.MENU_ROW_PREFIX,
        grouping.MENU_ROW_PREFIX + "0",
        grouping.MENU_ROW_PREFIX + "012",
        grouping.MENU_ROW_PREFIX + "-12",
        grouping.MENU_ROW_PREFIX + " 12",
        grouping.MENU_ROW_PREFIX + "12x",
        grouping.MENU_ROW_PREFIX + "１２",
        grouping.MENU_ROW_PREFIX.upper() + "12",
        None,
        12,
    ],
)
def test_a_row_of_another_list_names_no_category(row_id):
    assert grouping.category_of_row(row_id) is None


def test_the_prefix_is_none_of_the_existing_lists():
    assert not grouping.MENU_ROW_PREFIX.startswith(("sku:", "qq:"))
    with pytest.raises(ValueError):
        grouping.menu_row_id(0)


def test_the_menus_rows_are_the_categories_in_order_titled_by_name():
    rows = grouping.menu_rows(CATEGORIES)
    assert rows == (
        grouping.MenuRow(f"{grouping.MENU_ROW_PREFIX}11", "Sales", 11),
        grouping.MenuRow(f"{grouping.MENU_ROW_PREFIX}12", "After-sales", 12),
        grouping.MenuRow(f"{grouping.MENU_ROW_PREFIX}13", "Billing", 13),
    )
    assert tuple(row.category_id for row in rows) == MENU


def test_past_ten_categories_the_first_ten_are_kept_and_a_line_logged(caplog):
    many = tuple(grouping.Category(100 + n, f"Kind {n}", None, 1) for n in range(12))
    with caplog.at_level(logging.WARNING, logger="app.workbench.grouping"):
        kept = grouping.capped(many, 7)
    assert kept == many[:10]
    assert "tenant 7" in caplog.text and "12" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.workbench.grouping"):
        assert grouping.capped(many[:10], 7) == many[:10]
    assert not caplog.records


# -- recognising an answer ------------------------------------------------------------------------


def _recognise(text=None, row_id=None, menu=MENU, categories=CATEGORIES):
    return grouping.recognise(menu, categories, text=text, row_id=row_id)


def test_a_row_tapped_is_its_category():
    assert _recognise(row_id=grouping.menu_row_id(12)) == 12


def test_a_row_tapped_whose_category_is_not_in_the_menu_but_not_deleted_counts():
    assert _recognise(row_id=grouping.menu_row_id(13), menu=(11, 12)) == 13


def test_a_row_tapped_whose_category_is_deleted_is_not_recognised():
    assert _recognise(row_id=grouping.menu_row_id(12), categories=(SALES, BILLING)) is None
    assert _recognise(row_id="sku:12") is None


def test_a_row_tapped_is_not_read_as_text():
    assert _recognise(text=None, row_id="Sales") is None


@pytest.mark.parametrize("text, chosen", [("1", 11), ("2", 12), ("3", 13)])
def test_a_number_is_the_row_of_the_menu_counted_from_one(text, chosen):
    assert _recognise(text) == chosen


def test_the_number_is_the_row_of_the_menu_as_sent_not_the_categories_now():
    assert _recognise("1", menu=(13, 11)) == 13


@pytest.mark.parametrize("text", [" 2 ", "\t2\n", "２", "　2　", "02", "002", "０２"])
def test_spaces_either_side_full_width_and_leading_zeros(text):
    assert _recognise(text) == 12


@pytest.mark.parametrize("text", ["0", "4", "00", "99", "1" * 40])
def test_a_number_out_of_range_names_nothing(text):
    assert _recognise(text) is None


@pytest.mark.parametrize("text", ["2 please", "#2", "2.", "+2", "-2", "二", "٢", "²", "1 2"])
def test_only_a_whole_message_of_0_to_9_is_a_number(text):
    assert grouping.menu_number(text) is None


def test_the_number_a_message_is():
    assert grouping.menu_number(" ０１２ ") == 12
    assert grouping.menu_number("0") == 0
    assert grouping.menu_number("1" * 40) is None
    assert grouping.menu_number(None) is None


def test_a_number_pointing_at_a_deleted_category_is_not_that_category():
    assert _recognise("2", categories=(SALES, BILLING)) is None


def test_a_number_out_of_range_or_deleted_is_matched_as_a_name_next():
    numbered = grouping.Category(14, "4", None, 1)
    assert _recognise("4", categories=CATEGORIES + (numbered,)) == 14
    two = grouping.Category(15, "2", None, 1)
    assert _recognise("2", categories=(SALES, BILLING, two)) == 15


def test_a_number_comes_before_a_name():
    two = grouping.Category(15, "2", None, 1)
    assert _recognise("2", categories=(two,) + CATEGORIES) == 12


@pytest.mark.parametrize("text", ["After-sales", "after-sales", "  AFTER-SALES ", "\nafter-SALES\t"])
def test_a_name_with_spaces_either_side_and_any_case(text):
    assert _recognise(text) == 12


def test_a_name_counts_for_a_category_not_in_the_menu():
    assert _recognise("billing", menu=(11, 12)) == 13


def test_two_categories_of_one_name_the_first_in_order():
    again = grouping.Category(10, "sales", None, 9)
    assert _recognise("SALES", categories=(SALES, again)) == 11
    assert _recognise("SALES", categories=(again, SALES)) == 10


@pytest.mark.parametrize("text", ["Sales please", "Sale", "", "   ", WORDS, None])
def test_anything_else_is_not_recognised(text):
    assert _recognise(text) is None


def test_a_name_of_a_deleted_category_is_not_recognised():
    assert _recognise("After-sales", categories=(SALES, BILLING)) is None


def test_full_width_letters_are_not_a_name():
    assert _recognise("Ｓａｌｅｓ") is None


# -- how a conversation stands --------------------------------------------------------------------


def _row(**columns):
    row = {
        "state": "requested", "via": "customer", "since": NOW, "last_human_at": None,
        "expires_at": NOW + timedelta(hours=24), "hold": 0, "round_no": 1, "round_origin": "customer",
        "group_id": None, "grouping_due_at": None, "menu_options": None, "queued_at": None, "assignee_id": None,
        "assigned_at": None, "reply_due_at": None, "phone_touched": 0, "round_last_replier_id": None,
        "last_agent_id": None,
    }
    return {**row, **columns}


def test_how_a_conversation_stands():
    due = NOW + timedelta(minutes=2)
    situation = grouping.situation
    assert situation(None, True, NOW) == grouping.NOT_FOUND
    assert situation(_row(grouping_due_at=due), False, NOW) == grouping.NOT_ASSIGNING
    assert situation(_row(grouping_due_at=due), True, NOW) == grouping.JUDGING
    assert situation(_row(grouping_due_at=due, menu_options="[11, 12]"), True, NOW) == grouping.MENU_OUT
    assert situation(_row(grouping_due_at=due, menu_options=[11]), True, NOW) == grouping.MENU_OUT
    assert situation(_row(group_id=1, queued_at=NOW), True, NOW) == grouping.IN_QUEUE
    assert situation(_row(group_id=1, assignee_id=5, assigned_at=NOW), True, NOW) == grouping.WITH_COLLEAGUE
    assert situation(_row(round_origin="staff", phone_touched=1), True, NOW) == grouping.HELD
    assert situation(_row(round_origin=None), True, NOW) == grouping.NOT_ASSIGNING
    ai = _row(state="ai", via=None, since=None, expires_at=None, round_origin=None)
    assert situation(ai, True, NOW) == grouping.NO_ROUND
    lapsed = _row(round_origin="staff", expires_at=NOW - timedelta(minutes=1))
    assert situation(lapsed, True, NOW) == grouping.NO_ROUND


def test_a_results_repr_holds_no_customers_number():
    row = {"id": 3, "customer_ref": CUSTOMER_REF, "round_no": 1}
    result = grouping.Result(grouping.VOID, grouping.JUDGING, 3, round_no=1, before=row, after=row)
    assert CUSTOMER_REF not in repr(result)
    assert not result.changed
    for outcome in (grouping.ASSIGNED, grouping.QUEUED, grouping.MENU):
        assert grouping.Result(outcome, grouping.IN_QUEUE, 3).changed
    for outcome in (grouping.VOID, grouping.NOT_DUE):
        assert not grouping.Result(outcome, grouping.IN_QUEUE, 3).changed


def test_the_default_group_missing_is_051s_error_naming_the_tenant_only():
    error = grouping.DefaultGroupMissing(7)
    assert isinstance(error, inbound.DefaultGroupMissing)
    assert error.tenant_id == 7
    assert "tenant 7" in str(error) and "default group" in str(error)


# -- refused before anything is begun -------------------------------------------------------------


class _Engine:
    """Counts what was begun; every statement fails with an error that quotes the customer."""

    def __init__(self, error=None):
        self.error = error
        self.begun = 0
        self.connected = 0

    def _fail(self, statement, params=None):
        raise self.error

    def connect(self):
        self.connected += 1
        return _Context(self)

    def begin(self):
        self.begun += 1
        return _Context(self)


class _Context:
    def __init__(self, engine):
        self.engine = engine

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        return False

    def execute(self, statement, params=None):
        return self.engine._fail(statement, params)


def _never(*args):
    raise AssertionError("the model is not to be asked")


def _clock():
    return 0.0


def _first(engine, **overrides):
    call = {
        "tenant_id": 1, "conversation_id": 3, "round_no": 1, "messages": [WORDS], "reason": None,
        "now": NOW, "clock": _clock, "judge": _never,
    }
    return grouping.judge_first(engine, **{**call, **overrides})


def _answer(engine, **overrides):
    call = {"tenant_id": 1, "conversation_id": 3, "round_no": 1, "now": NOW, "clock": _clock, "text": WORDS,
            "judge": _never}
    return grouping.answer_menu(engine, **{**call, **overrides})


@pytest.mark.parametrize(
    "overrides, error",
    [
        ({"now": NOW.replace(tzinfo=timezone.utc)}, ValueError),
        ({"now": "2026-12-16 10:00:00"}, TypeError),
        ({"round_no": 0}, ValueError),
        ({"round_no": True}, ValueError),
        ({"round_no": "1"}, ValueError),
        ({"conversation_id": None}, ValueError),
        ({"tenant_id": 0}, ValueError),
        ({"clock": None}, TypeError),
    ],
)
def test_what_cannot_be_used_is_refused_before_anything_is_begun(overrides, error):
    engine = _Engine()
    with pytest.raises(error) as first:
        _first(engine, **overrides)
    with pytest.raises(error) as answer:
        _answer(engine, **overrides)
    if "clock" not in overrides and "round_no" not in overrides:
        with pytest.raises(error):
            grouping.group_when_due(engine, **{"tenant_id": 1, "conversation_id": 3, "now": NOW, **overrides})
    for raised in (first, answer):
        assert WORDS not in str(raised.value) and CUSTOMER_REF not in str(raised.value)
    assert (engine.begun, engine.connected) == (0, 0)


@pytest.mark.parametrize("messages", [WORDS, None, [WORDS, 7], [None]])
def test_the_customers_messages_are_a_sequence_of_texts_and_never_quoted(messages):
    engine = _Engine()
    with pytest.raises(TypeError) as raised:
        _first(engine, messages=messages)
    assert WORDS not in str(raised.value)
    assert (engine.begun, engine.connected) == (0, 0)


def test_a_message_is_text_or_a_row_tapped_not_both():
    engine = _Engine()
    with pytest.raises(ValueError) as raised:
        _answer(engine, row_id=grouping.menu_row_id(12))
    assert WORDS not in str(raised.value)
    with pytest.raises(TypeError):
        _answer(engine, text=7)
    with pytest.raises(TypeError):
        _answer(engine, text=None, row_id=12)
    with pytest.raises(TypeError):
        _answer(engine, text=None, row_id="x", row_title=b"Sales")
    with pytest.raises(TypeError):
        _first(engine, reason=7)
    assert engine.begun == 0


# -- the database's errors ------------------------------------------------------------------------


class _MySQLError(Exception):
    pass


def _error(code: int) -> sa.exc.OperationalError:
    return sa.exc.OperationalError(
        "SELECT * FROM customer_conversation WHERE customer_ref = %(customer_ref)s",
        {"customer_ref": CUSTOMER_REF, "text": WORDS},
        _MySQLError(code, f"something about '{CUSTOMER_REF}' and '{WORDS}'"),
    )


@pytest.mark.parametrize("call", ["judge_first", "answer_menu", "group_when_due"])
def test_a_database_error_names_neither_the_customer_nor_their_words(call):
    engine = _Engine(_error(2013))
    with pytest.raises(grouping.GroupingUnavailable) as raised:
        if call == "judge_first":
            _first(engine)
        elif call == "answer_menu":
            _answer(engine)
        else:
            grouping.group_when_due(engine, tenant_id=1, conversation_id=3, now=NOW)
    text = str(raised.value)
    assert CUSTOMER_REF not in text and WORDS not in text and "something about" not in text
    assert "_MySQLError" in text and "2013" in text
    assert raised.value.__cause__ is None and raised.value.__suppress_context__


def test_a_model_that_fails_is_cannot_tell_and_logged_by_its_type_alone(caplog):
    def judge(categories, messages, reason):
        raise RuntimeError(f"the model choked on {messages[0]} from {CUSTOMER_REF}")

    with caplog.at_level(logging.WARNING, logger="app.workbench.grouping"):
        answer = grouping._judge(judge, CATEGORIES, [WORDS], None, 3)
    assert answer is None
    assert "RuntimeError" in caplog.text and "conversation 3" in caplog.text
    assert WORDS not in caplog.text and CUSTOMER_REF not in caplog.text


def test_the_model_is_given_the_categories_the_messages_and_the_reason():
    seen = []

    def judge(categories, messages, reason):
        seen.append((categories, messages, reason))
        return 12

    assert grouping._judge(judge, CATEGORIES, (WORDS,), "refund", 3) == 12
    [(categories, messages, reason)] = seen
    assert [(category.id, category.name, category.description) for category in categories] == [
        (11, "Sales", "Buying something"), (12, "After-sales", ""), (13, "Billing", "Invoices"),
    ]
    assert (messages, reason) == ([WORDS], "refund")


@pytest.mark.parametrize("answer", [None, True, "12", 12.0])
def test_an_answer_that_is_not_an_id_is_cannot_tell(answer):
    assert grouping._judge(lambda *args: answer, CATEGORIES, [WORDS], None, 3) is None


def test_with_no_category_the_model_is_not_asked():
    assert grouping._judge(_never, (), [WORDS], None, 3) is None


def test_the_models_time_is_measured_by_the_callers_clock():
    ticks = iter([10.0, 13.5])
    assert grouping._elapsed(lambda: next(ticks), next(ticks)) == timedelta(seconds=3.5)
    moments = iter([NOW + timedelta(seconds=2)])
    assert grouping._elapsed(lambda: next(moments), NOW) == timedelta(seconds=2)
    assert grouping._elapsed(lambda: 5.0, 9.0) == timedelta(0)
