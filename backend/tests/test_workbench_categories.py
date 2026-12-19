"""A supervisor's conversation categories, without a database (CHAT-TASK-085).

DESIGN_WORKBENCH.md 0.5 section 5.6 and D-13: how a name, a description and a
position may be written, when two names are the same, where a category with
no position goes, what is judged before anything is read, and what the module
may write. Against a database: test_workbench_categories_db.py.
"""
import re
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from app.tenancy import db as tenancy_db
from app.workbench import categories, grouping, manage, views

NOW = datetime(2026, 12, 15, 10, 0, 0)
SOURCE = Path(categories.__file__).read_text(encoding="utf-8")
SUPERVISOR = views.Viewer(1, 2, "supervisor")


def _untouched():
    """The runtime engine, which a refusal judged before the database must never ask for."""
    return patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("the database was touched"))


# -- the name ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("Orders", "Orders"),
        ("  Orders \t", "Orders"),
        ("　售后　", "售后"),
        ("a" * 24, "a" * 24),
        ("  " + "类" * 24 + "\n", "类" * 24),
        ("x", "x"),
        ("Order 2", "Order 2"),
        ("2 orders", "2 orders"),
        ("1.5", "1.5"),
        ("-1", "-1"),
        ("１ ２", "１ ２"),
    ],
)
def test_a_name_is_kept_with_its_first_and_last_whitespace_off(given, kept):
    assert categories.clean_name(given) == kept


@pytest.mark.parametrize("name", ["", "   ", "\t\n", "a" * 25, "类" * 25, None, 7, b"Orders"])
def test_a_name_empty_too_long_or_not_text_is_written_wrong(name):
    assert categories.clean_name(name) is None


@pytest.mark.parametrize("name", ["Or\nders", "Or\tders", "Or\rders", "Or\x00ders", "Or\x7fders", "Or\x85ders"])
def test_a_control_character_inside_a_name_is_written_wrong(name):
    assert categories.clean_name(name) is None


@pytest.mark.parametrize("name", ["1", "0", "10", "007", " 3 ", "１", "１０", "　２　", "123456789"])
def test_a_name_that_is_wholly_a_number_the_menu_reads_is_written_wrong(name):
    assert grouping.menu_number(name) is not None
    assert categories.clean_name(name) is None


def test_a_number_too_long_for_any_menu_is_not_read_as_one_and_is_a_name():
    assert grouping.menu_number("1234567890") is None
    assert categories.clean_name("1234567890") == "1234567890"


def test_two_names_are_the_same_as_grouping_recognises_a_name_typed():
    others = [(1, "Orders"), (2, "Straße")]
    assert categories.name_taken("orders", others)
    assert categories.name_taken("  ORDERS ", others)
    assert categories.name_taken("STRASSE", others)
    assert not categories.name_taken("Orders 2", others)
    # The category updated is not counted against itself.
    assert not categories.name_taken("ORDERS", others, own_id=1)
    assert categories.name_taken("strasse", others, own_id=1)
    # Taken exactly when the customer typing it would be recognised as the other.
    menu_categories = [grouping.Category(1, "Orders", None, 9), grouping.Category(2, "Straße", None, 9)]
    for typed in ("orders", "  ORDERS ", "STRASSE"):
        assert grouping.recognise([], menu_categories, text=typed) is not None


# -- the description and the position ----------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (None, None),
        ("", None),
        ("   \n", None),
        ("  Where is my order ", "Where is my order"),
        ("d" * 255, "d" * 255),
        ("  " + "说" * 255 + "  ", "说" * 255),
    ],
)
def test_a_description_is_kept_trimmed_and_empty_as_none(given, kept):
    assert not categories.description_written_wrong(given)
    assert categories.clean_description(given) == kept


@pytest.mark.parametrize("description", ["d" * 256, "说" * 256, "a\nb", "a\tb", "a\x00b", 7, b"text"])
def test_a_description_too_long_with_a_control_character_or_not_text_is_written_wrong(description):
    assert categories.description_written_wrong(description)


@pytest.mark.parametrize("position", [0, 1, 32767])
def test_a_position_from_0_to_32767_is_allowed(position):
    assert categories.valid_position(position)


@pytest.mark.parametrize("position", [-1, 32768, 1.0, "1", True, False, None])
def test_a_position_outside_or_not_a_whole_number_is_not(position):
    assert not categories.valid_position(position)


def test_a_category_with_no_position_goes_last_and_never_past_the_highest():
    assert categories.last_position([]) == 0
    assert categories.last_position([0]) == 1
    assert categories.last_position([3, 7, 1]) == 8
    assert categories.last_position([32766]) == 32767
    assert categories.last_position([32767, 2]) == 32767


# -- judged before the database ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "a" * 25, "a\nb", "3", "０"])
def test_a_name_written_wrong_is_refused_before_the_database(name):
    with _untouched():
        assert categories.create_category(SUPERVISOR, name=name, group_id=7, now=NOW).refused == categories.INVALID_NAME
        assert categories.update_category(SUPERVISOR, 5, name=name, now=NOW).refused == categories.INVALID_NAME


@pytest.mark.parametrize("description", ["d" * 256, "a\nb", 7])
def test_a_description_written_wrong_is_refused_before_the_database(description):
    with _untouched():
        created = categories.create_category(SUPERVISOR, name="Orders", group_id=7, description=description, now=NOW)
        updated = categories.update_category(SUPERVISOR, 5, description=description, now=NOW)
    assert created.refused == updated.refused == categories.INVALID_DESCRIPTION


@pytest.mark.parametrize("position", [-1, 32768, True, 1.5, "2"])
def test_a_position_written_wrong_is_refused_before_the_database(position):
    with _untouched():
        created = categories.create_category(SUPERVISOR, name="Orders", group_id=7, position=position, now=NOW)
        updated = categories.update_category(SUPERVISOR, 5, position=position, now=NOW)
    assert created.refused == updated.refused == categories.INVALID_POSITION
    assert (created.changed, created.category_id, created.category) == (False, None, None)


def test_none_is_no_position_when_creating_and_written_wrong_when_updating():
    with _untouched():
        assert categories.update_category(SUPERVISOR, 5, position=None, now=NOW).refused == categories.INVALID_POSITION


def test_the_moment_the_viewer_and_the_ids_are_checked_first():
    with _untouched():
        with pytest.raises(TypeError):
            categories.create_category(SUPERVISOR, name="Orders", group_id=7, now="2026-12-15")
        with pytest.raises(ValueError):
            categories.read_categories(views.Viewer(1, 2, "boss"))
        with pytest.raises(TypeError):
            categories.create_category(SUPERVISOR, name="Orders", group_id="7", now=NOW)
        with pytest.raises(TypeError):
            categories.update_category(SUPERVISOR, "5", name="Orders", now=NOW)
        with pytest.raises(TypeError):
            categories.update_category(SUPERVISOR, 5, group_id=None, now=NOW)
        with pytest.raises(TypeError):
            categories.delete_category(SUPERVISOR, True, now=NOW)


def test_unchanged_is_what_is_not_given():
    assert repr(categories.UNCHANGED) == "UNCHANGED"
    assert categories.UNCHANGED is not None


def test_the_reasons():
    assert categories.REASONS == (
        "supervisor_only",
        "group_not_found",
        "category_not_found",
        "invalid_name",
        "invalid_description",
        "invalid_position",
        "name_taken",
        "too_many_categories",
    )
    assert categories.CATEGORIES_LIMIT == grouping.MAX_CATEGORIES == 10


def test_no_usable_database_is_manage_unavailable():
    with patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError("no database")):
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            categories.read_categories(SUPERVISOR)
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            categories.create_category(SUPERVISOR, name="Orders", group_id=7, now=NOW)
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            categories.delete_category(SUPERVISOR, 5, now=NOW)


# -- what the module may do --------------------------------------------------------------------


def test_the_module_writes_config_change_only_through_manage_record():
    assert not re.search(r"UPDATE\s+config_change|DELETE\s+FROM\s+config_change|INTO\s+config_change", SOURCE,
                         re.IGNORECASE)
    assert "CONFIG_CHANGE" not in SOURCE
    assert "manage.record(" in SOURCE
    assert "manage.change(" in SOURCE


def test_the_module_touches_no_conversation_and_reads_no_clock():
    assert "customer_conversation" not in SOURCE
    assert not re.search(r"\.now\(|\.utcnow\(|\btime\.time\(", SOURCE)
    assert not re.search(r"^\s*(from|import)\s.*\btenancy\.service\b|^\s*from\s+app\.tenancy\s+import\s.*\bservice\b",
                         SOURCE, re.MULTILINE)
