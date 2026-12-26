"""Linking a channel to the CRM and unlinking it, without a database (CHAT-TASK-094).

DESIGN_CRM_LINK.md 0.3 section 5. What is refused before the database is
touched is judged here; every operation on the database is in
test_workbench_crm_link_db.py.
"""
import ast
import re
from datetime import datetime
from pathlib import Path

import pytest

from app.tenancy import service
from app.workbench import crm_link

NOW = datetime(2026, 12, 19, 10, 0, 0, 123456)
ARGUMENTS = {"actor": "kelvin", "reason": "the demo goes to the workbench", "phone_number_id": "111", "now": NOW}


def _link(**overrides):
    return crm_link.link(None, **{**ARGUMENTS, **overrides})


def _unlink(**overrides):
    return crm_link.unlink(None, **{**ARGUMENTS, "handover": "phone_app", **overrides})


OPERATIONS = [_link, _unlink]


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("reason", ["", "   ", "\n", None, 7])
def test_a_reason_is_required(operation, reason):
    # No engine at all: the refusal comes before anything would use one.
    with pytest.raises(crm_link.CrmLinkRefused, match="reason") as refused:
        operation(reason=reason)

    assert refused.value.kind == crm_link.INVALID_REASON
    assert isinstance(refused.value, service.Refused)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_an_actor_is_required(operation, actor):
    with pytest.raises(crm_link.CrmLinkRefused, match="actor") as refused:
        operation(actor=actor)

    assert refused.value.kind == crm_link.INVALID_ACTOR


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("phone_number_id", ["", "+111", "1a", "9" * 33, 111, None])
def test_a_phone_number_id_is_digits(operation, phone_number_id):
    with pytest.raises(crm_link.CrmLinkRefused, match="phone_number_id") as refused:
        operation(phone_number_id=phone_number_id)

    assert refused.value.kind == crm_link.INVALID_CHANNEL


@pytest.mark.parametrize("handover", [None, "", "Workbench", "crm", 1, "crm_inbox"])
def test_unlinking_needs_one_of_the_two_handovers_that_can_be_given(handover):
    with pytest.raises(crm_link.CrmLinkRefused, match="handover") as refused:
        _unlink(handover=handover)

    assert refused.value.kind == crm_link.INVALID_HANDOVER
    assert str(refused.value) == (
        "the handover the channel is to have once unlinked is required, one of phone_app, workbench; "
        f"got {handover!r}"
    )


@pytest.mark.parametrize("handover", ["phone_app", "workbench"])
def test_each_of_the_two_handovers_is_taken(handover):
    assert crm_link.check_handover(handover) == handover


def test_the_handovers_taken_are_the_services():
    # DESIGN_CRM_LINK.md section 15 rules 15 and 21: the models' list, which has no crm_inbox.
    assert service.HANDOVERS == ("phone_app", "workbench")
    with pytest.raises(crm_link.CrmLinkRefused) as refused:
        crm_link.check_handover("crm_inbox")
    assert refused.value.kind == crm_link.INVALID_HANDOVER


@pytest.mark.parametrize("operation", OPERATIONS)
def test_the_moment_is_a_naive_datetime(operation):
    with pytest.raises(TypeError):
        operation(now="2026-12-19 10:00:00")
    with pytest.raises(ValueError):
        operation(now=NOW.astimezone())


def test_the_reason_is_kept_as_given():
    assert crm_link.check_reason("  the demo goes  ") == "  the demo goes  "


def test_what_the_records_and_the_refusals_are_called():
    assert (crm_link.LINK, crm_link.UNLINK) == ("crm_link_enable", "crm_link_disable")
    assert crm_link.KINDS == (
        "invalid_actor",
        "invalid_reason",
        "invalid_channel",
        "invalid_handover",
        "channel_not_found",
        "not_demo",
        "not_whatsapp",
        "assigning",
        "other_tenant_linked",
        "no_supervisor",
    )
    for kind in crm_link.KINDS:
        assert re.fullmatch(r"[a-z_]+", kind)
    assert issubclass(crm_link.CrmLinkRefused, service.Refused)


def test_the_module_reads_no_clock():
    tree = ast.parse(Path(crm_link.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}
