"""A supervisor's groups and members, without a database (CHAT-TASK-090).

DESIGN_WORKBENCH.md 0.5 section 5.5 and D-16: how a name may be written and
when two are the same, the members given, what is judged before anything is
read, and what the module may write. Against a database:
test_workbench_groups_db.py.
"""
import re
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from app.tenancy import db as tenancy_db
from app.workbench import groups, manage, views

NOW = datetime(2026, 12, 15, 10, 0, 0)
SOURCE = Path(groups.__file__).read_text(encoding="utf-8")
SUPERVISOR = views.Viewer(1, 2, "supervisor")


def _untouched():
    """The runtime engine, which a refusal judged before the database must never ask for."""
    return patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("the database was touched"))


# -- the name ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("Sales", "Sales"),
        ("  Sales \t", "Sales"),
        ("　售后　", "售后"),
        ("a" * 64, "a" * 64),
        ("  " + "组" * 64 + "  ", "组" * 64),
        ("x", "x"),
    ],
)
def test_a_name_is_kept_with_its_first_and_last_whitespace_off(given, kept):
    assert groups.clean_name(given) == kept


@pytest.mark.parametrize("name", ["", "   ", "\t\n", "a" * 65, "组" * 65, None, 7, b"Sales"])
def test_a_name_empty_too_long_or_not_text_is_written_wrong(name):
    assert groups.clean_name(name) is None


@pytest.mark.parametrize(
    "name",
    ["After\nsales", "After\tsales", "After\rsales", "After\x00sales", "After\x7fsales", "After sales",
     "After sales", "After\x85sales"],
)
def test_a_control_character_or_a_line_or_paragraph_separator_is_written_wrong(name):
    assert groups.clean_name(name) is None


def test_three_whitespace_characters_in_a_row_are_allowed_and_four_are_not():
    assert groups.clean_name("After   sales") == "After   sales"
    assert groups.clean_name("After　　　sales") == "After　　　sales"
    assert groups.clean_name("After    sales") is None
    assert groups.clean_name("After　　　　sales") is None
    assert groups.clean_name("After 　 　sales") is None
    # Two runs of three are not one of six.
    assert groups.clean_name("A   B   C") == "A   B   C"


def test_two_names_are_the_same_casefolded_with_their_whitespace_off():
    others = [(1, "Sales"), (2, "Straße")]
    assert groups.name_taken("sales", others)
    assert groups.name_taken("  SALES ", others)
    assert groups.name_taken("STRASSE", others)
    assert not groups.name_taken("Sales 2", others)
    # The group renamed is not counted against itself.
    assert not groups.name_taken("SALES", others, own_id=1)
    assert groups.name_taken("strasse", others, own_id=1)


# -- the members -------------------------------------------------------------------------------


def test_the_members_are_counted_once_and_smallest_first():
    assert groups.member_ids([5, 3, 5, 3, 9]) == (3, 5, 9)
    assert groups.member_ids([]) == ()


@pytest.mark.parametrize("bad", ["3", 3.0, True, None])
def test_a_member_that_is_not_an_int_is_the_callers_mistake(bad):
    with pytest.raises(ValueError):
        groups.member_ids([1, bad])
    with _untouched():
        with pytest.raises(ValueError):
            groups.set_members(SUPERVISOR, 7, account_ids=[1, bad], now=NOW)


def test_two_hundred_members_after_counting_once_are_allowed_and_more_are_not():
    assert len(groups.member_ids(list(range(1, 201)) * 2)) == groups.MEMBERS_LIMIT == 200
    with _untouched():
        change = groups.set_members(SUPERVISOR, 7, account_ids=range(1, 202), now=NOW)
    assert change.refused == groups.TOO_MANY_MEMBERS and not change.done
    assert (change.changed, change.group_id, change.account_ids) == (False, None, None)


def test_whether_an_account_is_enabled():
    account = {"disabled_at": None, "expires_at": None}
    assert groups.enabled(account, NOW)
    assert groups.enabled({**account, "expires_at": datetime(2026, 12, 15, 10, 0, 0, 1000)}, NOW)
    assert not groups.enabled({**account, "expires_at": NOW}, NOW)
    assert not groups.enabled({**account, "disabled_at": NOW}, NOW)


# -- judged before the database ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "a" * 65, "a\nb", "a    b"])
def test_a_name_written_wrong_is_refused_before_the_database(name):
    with _untouched():
        assert groups.create_group(SUPERVISOR, name=name, now=NOW).refused == groups.INVALID_NAME
        assert groups.rename_group(SUPERVISOR, 7, name=name, now=NOW).refused == groups.INVALID_NAME


def test_the_moment_the_viewer_and_the_group_are_checked_first():
    with _untouched():
        with pytest.raises(TypeError):
            groups.create_group(SUPERVISOR, name="Sales", now="2026-12-15")
        with pytest.raises(ValueError):
            groups.read_groups(views.Viewer(1, 2, "boss"), now=NOW)
        with pytest.raises(TypeError):
            groups.rename_group(SUPERVISOR, "7", name="Sales", now=NOW)
        with pytest.raises(TypeError):
            groups.delete_group(SUPERVISOR, True, now=NOW)


def test_the_reasons():
    assert groups.REASONS == (
        "supervisor_only",
        "group_not_found",
        "invalid_name",
        "name_taken",
        "too_many_members",
        "member_not_found",
        "default_group",
        "group_has_categories",
        "no_default_group",
    )


def test_no_usable_database_is_manage_unavailable():
    with patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError("no database")):
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            groups.read_groups(SUPERVISOR, now=NOW)
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            groups.create_group(SUPERVISOR, name="Sales", now=NOW)


# -- what the module may do --------------------------------------------------------------------


def test_the_module_writes_config_change_only_through_manage_record():
    assert not re.search(r"UPDATE\s+config_change|DELETE\s+FROM\s+config_change|INTO\s+config_change", SOURCE,
                         re.IGNORECASE)
    assert "CONFIG_CHANGE" not in SOURCE
    assert "manage.record(" in SOURCE


def test_the_module_reads_no_clock_and_not_the_tenancy_service():
    assert not re.search(r"\.now\(|\.utcnow\(|\btime\.time\(", SOURCE)
    assert not re.search(r"^\s*(from|import)\s.*\btenancy\.service\b|^\s*from\s+app\.tenancy\s+import\s.*\bservice\b",
                         SOURCE, re.MULTILINE)
