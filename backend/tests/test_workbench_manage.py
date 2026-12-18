"""A supervisor's settings, without a database (CHAT-TASK-084).

DESIGN_WORKBENCH.md 0.5 section 5.4 and D-14: the bounds of the four numbers
and the base way, judged before anything is read; what a record holds; and
what the module may write. Against a database: test_workbench_manage_db.py.
"""
import re
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from app.tenancy import db as tenancy_db
from app.workbench import manage, views

NOW = datetime(2026, 12, 15, 10, 0, 0)
SOURCE = Path(manage.__file__).read_text(encoding="utf-8")
SUPERVISOR = views.Viewer(1, 2, "supervisor")
GOOD = {
    "strategy": "round_robin",
    "default_group_id": 7,
    "menu_wait_seconds": 120,
    "idle_away_seconds": 900,
    "reply_timeout_seconds": 300,
    "max_auto_assigned": 5,
}


def _untouched():
    """The runtime engine, which a refusal judged before the database must never ask for."""
    return patch.object(tenancy_db, "runtime_engine", side_effect=AssertionError("the database was touched"))


def _update(**overrides):
    with _untouched():
        return manage.update_settings(SUPERVISOR, **{**GOOD, **overrides}, now=NOW)


# -- the bounds (D-14) ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "low", "high"),
    [
        ("menu_wait_seconds", 30, 600),
        ("idle_away_seconds", 300, 7200),
        ("reply_timeout_seconds", 60, 3600),
        ("max_auto_assigned", 1, 50),
    ],
)
def test_each_number_is_allowed_at_its_bounds_and_refused_one_past_them(column, low, high):
    assert manage.NUMBERS[column] == (low, high)
    for value in (low, high, (low + high) // 2):
        assert manage.valid_settings({**GOOD, column: value})
    for value in (low - 1, high + 1):
        assert not manage.valid_settings({**GOOD, column: value})
        change = _update(**{column: value})
        assert change.refused == manage.INVALID_SETTINGS and not change.done
        assert (change.changed, change.settings, change.openings) == (False, None, None)


@pytest.mark.parametrize("value", [None, "120", 120.0, True, -1, 0])
def test_a_number_that_is_not_a_whole_number_in_bounds_is_refused(value):
    for column in manage.NUMBERS:
        assert _update(**{column: value}).refused == manage.INVALID_SETTINGS


@pytest.mark.parametrize("strategy", ["round_robin", "least_busy"])
def test_both_ways_are_allowed(strategy):
    assert manage.valid_settings({**GOOD, "strategy": strategy})


@pytest.mark.parametrize("strategy", ["", "Round_Robin", "least-busy", "random", None, 1])
def test_a_way_written_wrong_is_refused(strategy):
    assert not manage.valid_settings({**GOOD, "strategy": strategy})
    assert _update(strategy=strategy).refused == manage.INVALID_SETTINGS


@pytest.mark.parametrize("group", ["7", 7.0, True])
def test_a_default_group_that_is_not_an_id_is_refused(group):
    assert _update(default_group_id=group).refused == manage.INVALID_SETTINGS


def test_no_default_group_is_judged_against_the_database_not_here():
    assert manage.valid_settings({**GOOD, "default_group_id": None})


def test_all_six_must_be_given():
    with pytest.raises(TypeError):
        manage.update_settings(SUPERVISOR, **{k: v for k, v in GOOD.items() if k != "default_group_id"}, now=NOW)


def test_the_moment_and_the_viewer_are_checked_first():
    with _untouched():
        with pytest.raises(TypeError):
            manage.update_settings(SUPERVISOR, **GOOD, now="2026-12-15")
        with pytest.raises(ValueError):
            manage.update_settings(views.Viewer(1, 2, "boss"), **GOOD, now=NOW)


# -- who may change --------------------------------------------------------------------------


def _account(**overrides):
    return {"role": "supervisor", "disabled_at": None, "expires_at": None, **overrides}


def test_only_an_enabled_supervisor_not_past_their_expiry_may_change():
    assert manage.supervising(_account(), NOW)
    assert manage.supervising(_account(expires_at=datetime(2026, 12, 15, 10, 0, 0, 1000)), NOW)
    assert not manage.supervising(None, NOW)
    assert not manage.supervising(_account(role="agent"), NOW)
    assert not manage.supervising(_account(disabled_at=NOW), NOW)
    assert not manage.supervising(_account(expires_at=NOW), NOW)


def test_the_actor_is_the_workbench_and_the_username():
    supervisor = manage.Supervisor(1, 2, "ding", locked=None)
    assert supervisor.actor == "workbench:ding"


# -- the record ------------------------------------------------------------------------------


def test_the_differences_are_each_column_changed_from_and_to():
    before = {**GOOD, "default_group_id": None}
    after = {**GOOD, "max_auto_assigned": 6}
    assert manage.differences(before, after, manage.SETTINGS_COLUMNS) == {
        "default_group_id": {"from": None, "to": 7},
        "max_auto_assigned": {"from": 5, "to": 6},
    }
    assert manage.differences(GOOD, dict(GOOD), manage.SETTINGS_COLUMNS) == {}


def test_a_change_that_changed_nothing_is_not_recorded():
    with pytest.raises(ValueError):
        manage.record(None, None, action="x", target_type="y", target_id=1, changes={}, now=NOW)


def test_the_module_only_inserts_into_config_change():
    assert not re.search(r"UPDATE\s+config_change|DELETE\s+FROM\s+config_change", SOURCE, re.IGNORECASE)
    assert re.findall(r"CONFIG_CHANGE\.(\w+)", SOURCE) == ["insert"]


def test_the_module_reads_no_clock_and_not_the_tenancy_service():
    assert not re.search(r"\.now\(|\.utcnow\(|\btime\.time\(", SOURCE)
    assert not re.search(r"^\s*(from|import)\s.*\btenancy\.service\b|^\s*from\s+app\.tenancy\s+import\s.*\bservice\b",
                         SOURCE, re.MULTILINE)


def test_a_refusal_is_a_reason_and_never_raised():
    assert manage.REASONS == ("supervisor_only", "invalid_settings", "group_not_found", "default_group_required")
    assert issubclass(manage.ManageUnavailable, views.ViewsUnavailable)


def test_no_usable_database_is_manage_unavailable():
    with patch.object(tenancy_db, "runtime_engine", side_effect=tenancy_db.InstanceError("no database")):
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            manage.read_settings(SUPERVISOR)
        with pytest.raises(manage.ManageUnavailable, match="InstanceError"):
            manage.update_settings(SUPERVISOR, **GOOD, now=NOW)
