"""Switching a channel's assignment on and off, without a database (CHAT-TASK-071).

DESIGN_WORKBENCH.md 0.4 section 9 and D-17. What is refused before the
database is touched, and who counts as a supervisor, are judged here; every
operation on the database is in test_workbench_switch_db.py.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.tenancy import service
from app.workbench import switch

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
ARGUMENTS = {"actor": "kelvin", "reason": "the tenant asked for it", "phone_number_id": "111", "now": NOW}
OPERATIONS = [switch.enable, switch.disable]


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("reason", ["", "   ", "\n", None, 7])
def test_a_reason_is_required(operation, reason):
    # No engine at all: the refusal comes before anything would use one.
    with pytest.raises(switch.SwitchRefused, match="reason") as refused:
        operation(None, **{**ARGUMENTS, "reason": reason})

    assert refused.value.kind == switch.INVALID_REASON
    assert isinstance(refused.value, service.Refused)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_an_actor_is_required(operation, actor):
    with pytest.raises(switch.SwitchRefused, match="actor") as refused:
        operation(None, **{**ARGUMENTS, "actor": actor})

    assert refused.value.kind == switch.INVALID_ACTOR


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("phone_number_id", ["", "+111", "1a", "9" * 33, 111, None])
def test_a_phone_number_id_is_digits(operation, phone_number_id):
    with pytest.raises(switch.SwitchRefused, match="phone_number_id") as refused:
        operation(None, **{**ARGUMENTS, "phone_number_id": phone_number_id})

    assert refused.value.kind == switch.INVALID_CHANNEL


@pytest.mark.parametrize("operation", OPERATIONS)
def test_the_moment_is_a_naive_datetime(operation):
    with pytest.raises(TypeError):
        operation(None, **{**ARGUMENTS, "now": "2026-12-15 10:00:00"})
    with pytest.raises(ValueError):
        operation(None, **{**ARGUMENTS, "now": NOW.astimezone()})


def test_the_reason_is_kept_as_given():
    assert switch.check_reason("  the tenant asked  ") == "  the tenant asked  "


def _account(**overrides):
    row = {"role": "supervisor", "platform_staff": 0, "expires_at": None, "disabled_at": None}
    return SimpleNamespace(**{**row, **overrides})


@pytest.mark.parametrize(
    ("overrides", "counted"),
    [
        ({}, True),
        ({"expires_at": NOW + timedelta(seconds=1)}, True),
        ({"role": "agent"}, False),
        ({"disabled_at": NOW - timedelta(days=1)}, False),
        ({"expires_at": NOW}, False),
        ({"expires_at": NOW - timedelta(days=1)}, False),
        ({"platform_staff": 1, "expires_at": NOW + timedelta(days=7)}, False),
        ({"platform_staff": True, "expires_at": NOW + timedelta(days=7)}, False),
    ],
)
def test_only_an_enabled_supervisor_not_past_expiry_and_not_acuven_staffs_counts(overrides, counted):
    assert switch.counted_supervisor(_account(**overrides), NOW) is counted


def test_what_the_records_and_the_default_group_are_called():
    assert switch.DEFAULT_GROUP_NAME == "默认组"
    assert (switch.ENABLE, switch.DISABLE) == ("assignment_enable", "assignment_disable")
    assert set(switch.KINDS) == {
        "invalid_actor",
        "invalid_reason",
        "invalid_channel",
        "channel_not_found",
        "crm_linked",
        "not_workbench",
        "no_supervisor",
    }


def test_a_switch_off_counts_the_conversations_it_handled():
    assert switch.Disabled(1, 2, True, unassigned=(3, 4), ended=(5,)).handled == 3
    assert switch.Disabled(1, 2, False).handled == 0
