"""Opening capabilities (CHAT-TASK-186): what is judged before the database is touched.

DESIGN_INTEGRATION.md 3.2 (I-2, I-3), 3.3 and 15.8. Everything that writes or
reads rows is in test_integrations_capabilities_db.py, against the migrated
database. The capabilities are plainly examples.
"""
import hashlib
import inspect
import json
import re
from pathlib import Path

import pytest

from app.integrations import capabilities
from app.integrations import manifest as manifests
from app.tenancy import service

ACTOR = "kelvin"
NAMED = {"slug": "acuven", "kind": "shop", "name": "shop_request_refund"}
REFUND = {
    "name": "shop_request_refund",
    "title": {"en": "Request a refund", "zh": "申请退款"},
    "description": "Ask for a refund of one order.",
    "risk": "write_low",
    "confirmable": True,
    "requires_customer": False,
    "input_schema": {
        "type": "object",
        "properties": {"order_number": {"type": "string", "description": "The order's number", "maxLength": 32}},
        "required": ["order_number"],
        "additionalProperties": False,
    },
}


def _with_property(**overrides) -> dict:
    schema = REFUND["input_schema"]
    prop = {**schema["properties"]["order_number"], **overrides}
    return {**REFUND, "input_schema": {**schema, "properties": {"order_number": prop}}}


# --- the review code


def test_a_review_code_is_12_hex_digits_of_the_seven_fields_sorted_without_spaces():
    fields = {name: REFUND.get(name) for name in capabilities.REVIEWED_FIELDS}
    encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    assert capabilities.code_of(REFUND) == hashlib.sha256(encoded).hexdigest()[:12]
    assert re.fullmatch(r"[0-9a-f]{12}", capabilities.code_of(REFUND))
    assert "申请退款".encode("utf-8") in encoded


@pytest.mark.parametrize(
    "changed",
    [
        {**REFUND, "name": "shop_request_return"},
        {**REFUND, "title": {"en": "Request a refund", "zh": "退款"}},
        {**REFUND, "description": "Ask for a refund of one order, at once."},
        {**REFUND, "risk": "write_confirm"},
        {**REFUND, "requires_customer": True},
        {key: value for key, value in REFUND.items() if key != "confirmable"},
        _with_property(maxLength=64),
        # What the parsed schema loses, and the model still reads.
        _with_property(description="The number on the receipt"),
    ],
    ids=["name", "title", "description", "risk", "requires_customer", "confirmable", "input_schema",
         "a property's description"],
)
def test_any_of_the_seven_fields_changed_changes_the_code(changed):
    assert capabilities.code_of(changed) != capabilities.code_of(REFUND)


def test_a_field_not_reviewed_key_order_and_spacing_keep_the_code():
    reordered = json.loads(json.dumps(dict(reversed(list(REFUND.items())))))

    assert capabilities.code_of({**REFUND, "x_note": "anything"}) == capabilities.code_of(REFUND)
    assert capabilities.code_of(reordered) == capabilities.code_of(REFUND)


def test_a_field_not_written_is_null():
    without = {key: value for key, value in REFUND.items() if key != "title"}

    assert capabilities.code_of(without) == capabilities.code_of({**without, "title": None})
    assert capabilities.code_of(without) != capabilities.code_of(REFUND)


def test_a_lone_surrogate_is_made_u_fffd_before_the_code_is_taken():
    # What json.loads makes of "\ud800" in a manifest's text, in a value and in a key.
    lone = {**REFUND, "description": "Refund \ud800 one", "title": {"en\udfff": "Refund"}}
    replaced = {**REFUND, "description": "Refund � one", "title": {"en�": "Refund"}}

    assert capabilities.code_of(lone) == capabilities.code_of(replaced)
    assert "�" in capabilities.schema_text(_with_property(description="No \udc00"))


def test_the_schema_is_shown_as_written_with_its_descriptions_and_its_chinese():
    shown = capabilities.schema_text(_with_property(description="订单号"))

    assert json.loads(shown) == _with_property(description="订单号")["input_schema"]
    assert "订单号" in shown


def test_the_capabilities_as_written_are_read_from_the_text_by_name():
    text = json.dumps({"contract_version": "1.1", "capabilities": [REFUND, {**REFUND, "name": "shop_other"}]})

    written = capabilities.as_written(text)

    assert list(written) == ["shop_request_refund", "shop_other"]
    assert written["shop_request_refund"] == REFUND


# --- the other checks


def _capability(risk, confirmable) -> manifests.Capability:
    return manifests.Capability(
        name="shop_x", title=manifests.Title(), description="x", risk=risk, requires_customer=False,
        confirmable=confirmable, input_schema=None, verifies=False,
    )


def test_only_a_confirmable_write_low_can_be_tightened():
    assert capabilities.tightenable(_capability("write_low", True))
    assert not capabilities.tightenable(_capability("write_low", False))
    assert not capabilities.tightenable(_capability("read", False))
    assert not capabilities.tightenable(_capability("write_confirm", False))


def test_the_local_tools_are_both_instances():
    tools = capabilities.local_tools()

    assert "request_human_help" in tools
    # A demo's tool, with a prefix a capability of the kind `food` could have.
    assert "food_order_status" in tools


@pytest.mark.parametrize("name", ["sh", "Shop_refund", "shop-refund", "1shop", "s" * 49, "", None, 7])
def test_a_capability_name_out_of_form_is_refused(name):
    with pytest.raises(service.Refused, match="capability name"):
        capabilities.check_name(name)


@pytest.mark.parametrize("code", ["", "abc", "0123456789AB", "0123456789abc", "0123456789ag", 12])
def test_a_review_code_out_of_form_is_refused(code):
    assert capabilities.check_review_code("0123456789ab") == "0123456789ab"
    with pytest.raises(service.Refused, match="review code is 12"):
        capabilities.check_review_code(code)


def test_no_review_code_asks_for_one():
    with pytest.raises(service.Refused, match="give the capability's review code"):
        capabilities.open_capability(None, actor=ACTOR, **NAMED, review_code=None)


# --- refused before the database is touched


WRITES = [
    (capabilities.open_capability, {**NAMED, "review_code": "0123456789ab"}),
    (capabilities.close_capability, NAMED),
    (capabilities.set_tightened, {**NAMED, "tightened": True}),
]


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_every_write_needs_an_actor(operation, arguments, actor):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match="actor"):
        operation(None, actor=actor, **arguments)


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
def test_every_write_checks_its_names_first(operation, arguments):
    for overrides, says in [({"slug": "Acuven"}, "slug"), ({"kind": "my_shop"}, "kind"),
                            ({"name": "Refund"}, "capability name")]:
        with pytest.raises(service.Refused, match=says):
            operation(None, actor=ACTOR, **{**arguments, **overrides})


@pytest.mark.parametrize("flag", ["tightened", "same_members"])
@pytest.mark.parametrize("value", [1, "yes", None])
def test_the_flags_are_said_as_true_or_false(flag, value):
    with pytest.raises(service.Refused, match=flag):
        capabilities.open_capability(None, actor=ACTOR, **NAMED, review_code="0123456789ab", **{flag: value})
    if flag == "tightened":
        with pytest.raises(service.Refused, match=flag):
            capabilities.set_tightened(None, actor=ACTOR, **NAMED, tightened=value)


# --- the module's place in the app


SOURCE = Path(capabilities.__file__).read_text(encoding="utf-8")


def test_config_change_is_only_ever_inserted_into():
    assert "CONFIG_CHANGE.insert(" in SOURCE
    assert "CONFIG_CHANGE.update(" not in SOURCE
    assert "CONFIG_CHANGE.delete(" not in SOURCE


def test_nothing_is_committed_rolled_back_or_begun_here():
    assert not re.search(r"\.(commit|rollback|begin)\(", SOURCE)


def test_the_vault_is_not_used_here():
    """The keys are app.integrations.service's to open; this module never needs one."""
    assert not re.search(r"^\s*(from\s+app\.tenancy\s+import\s.*\bvault\b|(from|import)\s+app\.tenancy\.vault\b)",
                         SOURCE, re.MULTILINE)


def test_the_levels_are_the_manifest_modules_own():
    """CHAT-TASK-181's `effective_risk` and `loosened`, not another copy."""
    assert "manifests.effective_risk(" in SOURCE and "manifests.loosened(" in SOURCE
    assert "def effective_risk" not in SOURCE and "def loosened" not in SOURCE
    assert "manifests.loosened(" in inspect.getsource(capabilities.suspend_loosened)
