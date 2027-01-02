"""Opening capabilities and what a bot may use now (CHAT-TASK-186, 187): what is judged before the database is touched.

DESIGN_INTEGRATION.md 3.2 (I-2, I-3, I-8), 3.3 and 15.8. Everything that writes or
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
from app.integrations import client
from app.integrations import manifest as manifests
from app.integrations import packs
from app.integrations import service as integrations
from app.tenancy import service
from tests.test_integrations_packs import READY_ALL, TEXT, as_written, capability, read, schema

ACTOR = "kelvin"
BASE_URL = "https://shop.example.com"
TENANT_REF = "tenant-apple"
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


@pytest.mark.parametrize(
    "role",
    ["catalog.item", "refunds.request", "orders.track", ["refunds.request"]],
    ids=["a role", "another role", "an unknown one", "one not text"],
)
def test_the_role_as_written_is_in_the_code(role):
    """DESIGN_CAPABILITY_PACKS.md 13.4: only the role changed, the old code is no longer the one."""
    assert "role" in capabilities.REVIEWED_FIELDS
    with_role = {**REFUND, "role": role}

    assert capabilities.code_of(with_role) != capabilities.code_of(REFUND)
    assert capabilities.code_of(with_role) != capabilities.code_of({**REFUND, "role": "catalog.search"})
    assert capabilities.code_of({**REFUND, "role": None}) == capabilities.code_of(REFUND)


@pytest.mark.parametrize(
    "contact",
    [{"address": "none"}, {"address": "required"}, {"address": "sometimes"}, "none"],
    ids=["none", "required", "an unknown rule", "not an object"],
)
def test_the_contact_as_written_is_in_the_code(contact):
    """DESIGN_CONTACT_FORM.md 12.7: `contact` changed, the old code is no longer the one."""
    assert capabilities.REVIEWED_FIELDS[-1] == "contact"
    enquiry = {**REFUND, "role": "enquiry.submit"}
    with_contact = {**enquiry, "contact": contact}

    assert capabilities.code_of(with_contact) != capabilities.code_of(enquiry)
    assert capabilities.code_of(with_contact) != capabilities.code_of({**enquiry, "contact": {"address": "optional"}})
    assert capabilities.code_of({**enquiry, "contact": None}) == capabilities.code_of(enquiry)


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


def _contact_role(role="enquiry.submit", contact=(("address", "none"),), **properties) -> manifests.Capability:
    """A capability read from a manifest; `contact` None writes none."""
    written = capability(
        "shop_enquiry", role, "write_low", input_schema=schema({"topic": TEXT, "details": TEXT, **properties},
                                                             ["topic", "details"]),
        **({"contact": dict(contact)} if contact is not None else {}),
    )
    (found,) = read({**READY_ALL, "identity": {}, "packs": [], "capabilities": [written]}).capabilities
    return found


@pytest.mark.parametrize("role", packs.CONTACT_ROLES)
def test_a_contact_role_with_a_right_contact_and_no_reserved_name_is_ready(role):
    for rule in packs.ADDRESS_RULES:
        assert not capabilities.contact_unready(_contact_role(role, contact={"address": rule}))


@pytest.mark.parametrize(
    ("contact", "properties"),
    [
        (None, {}),
        ({"address": "sometimes"}, {}),
        ({"address": "none"}, {"phone": TEXT}),
        ({"address": "none"}, {"Email": TEXT}),
        ({"address": "none"}, {"visits": {"type": "array", "maxItems": 3, "items": schema({"address_given": TEXT})}}),
    ],
    ids=["no contact", "a rule not known", "a reserved input", "in another case", "deeper"],
)
def test_a_contact_role_with_no_right_contact_or_a_reserved_name_is_unready(contact, properties):
    assert capabilities.contact_unready(_contact_role(contact=contact, **properties))


@pytest.mark.parametrize("role", [None, "catalog.item", "refunds.request"])
def test_any_other_capability_is_never_unready(role):
    """DESIGN_CONTACT_FORM.md 6: another capability's `contact` is not looked at, and its reserved names are taken."""
    assert not capabilities.contact_unready(_contact_role(role, contact=None, phone=TEXT))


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


# --- what a bot lists, and what is shown of one usable now


JUNK = [f"shop_unknown_{number:02}" for number in range(30)]


@pytest.mark.parametrize(
    ("config", "names"),
    [
        ({"id": "web-bot"}, ()),
        ({"capabilities": None}, ()),
        ({"capabilities": "shop_request_refund"}, ()),
        ({"capabilities": {"shop_request_refund": True}}, ()),
        (["shop_request_refund"], ()),
        (None, ()),
        ({"capabilities": []}, ()),
        ({"capabilities": [7, None, ["shop_a"], "shop_request_refund", True]}, ("shop_request_refund",)),
        ({"capabilities": ["shop_b", "shop_a", "shop_b", "shop_a", "shop_c"]}, ("shop_b", "shop_a", "shop_c")),
        ({"capabilities": JUNK[:20] + ["shop_request_refund"]}, tuple(JUNK[:20])),
        ({"capabilities": JUNK[:19] + ["shop_request_refund"]}, (*JUNK[:19], "shop_request_refund")),
        # One twice counts once before the 20 are taken.
        ({"capabilities": ["shop_a"] * 25 + ["shop_b"]}, ("shop_a", "shop_b")),
    ],
    ids=["no list", "null", "text", "an object", "not an object", "no configuration", "empty", "not text skipped",
         "twice counts once", "the first 20", "the 20th", "twice before the 20"],
)
def test_a_bots_list_is_guarded_as_15_8_has_it(config, names):
    assert capabilities.bot_capabilities(config) == names


def _usable() -> capabilities.Usable:
    capability = manifests.Capability(
        name="shop_request_refund", title=manifests.Title(en="Request a refund"),
        description="Ask for a refund of one order.", risk="write_low", requires_customer=False, confirmable=True,
        input_schema=None, verifies=False,
    )
    return capabilities.Usable(
        integration_id=4, public_id="ig_" + "a" * 24, kind="shop", base_url="https://shop.example.com",
        tenant_ref="tenant-apple", name=capability.name, capability=capability, effective_risk="write_low",
        requires_customer=False, sends_customer=True,
    )


def test_the_repr_of_one_usable_shows_neither_the_address_the_text_nor_the_key():
    usable = _usable()
    ready = capabilities.Ready(usable, client.Endpoint("https://shop.example.com", usable.public_id, 2, "s3cr3t-key"))

    for shown in (repr(usable), repr(ready), str(ready)):
        assert "shop_request_refund" in shown and usable.public_id in shown
        for hidden in ("shop.example.com", "s3cr3t-key", "Ask for a refund", "Request a refund"):
            assert hidden not in shown
    assert (ready.endpoint.base_url, ready.endpoint.secret) == ("https://shop.example.com", "s3cr3t-key")


def test_the_schema_as_written_and_the_kinds_opened_default_to_none_and_the_schema_is_not_in_the_repr():
    """15.15's two fields: one made without them, as the tests before them make it, has neither."""
    usable = _usable()
    assert (usable.input_schema, usable.allowed_restricted) == (None, ())

    written = capabilities.schema_text(REFUND)
    told = capabilities.Usable(**{**usable.__dict__, "input_schema": written, "allowed_restricted": ("alcohol",)})
    assert json.loads(told.input_schema) == REFUND["input_schema"]
    assert "The order's number" not in repr(told) and "alcohol" in repr(told)


def test_the_address_rule_defaults_to_none_and_the_new_reason_comes_last():
    """DESIGN_CONTACT_FORM.md 12.7: one made without it, as the tests before it make it, asks for no form."""
    assert _usable().address_rule is None
    assert capabilities.CapabilityView(
        name="shop_x", enabled=False, tightened=False, suspended_at=None, opened_risk=None,
        opened_requires_customer=None, risk=None, effective_risk=None, requires_customer=None, title=None,
        description=None, input_schema=None, review_code=None, unusable=(),
    ).address_rule is None
    assert capabilities.CONTACT_UNREADY == "contact_unready"
    reasons = inspect.getsource(capabilities.list_capabilities)
    assert reasons.index("NO_WEBCHAT_TOKEN") < reasons.index("CONTACT_UNREADY")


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


@pytest.mark.parametrize("flag", ["tightened", "same_members", "outside_packs"])
@pytest.mark.parametrize("value", [1, "yes", None])
def test_the_flags_are_said_as_true_or_false(flag, value):
    with pytest.raises(service.Refused, match=flag):
        capabilities.open_capability(None, actor=ACTOR, **NAMED, review_code="0123456789ab", **{flag: value})
    if flag == "tightened":
        with pytest.raises(service.Refused, match=flag):
            capabilities.set_tightened(None, actor=ACTOR, **NAMED, tightened=value)


def test_each_reason_one_with_a_role_is_refused_is_said_and_names_its_pack():
    """DESIGN_CAPABILITY_PACKS.md 13.4: every reason but the one a capability with no role has."""
    assert set(capabilities.UNOPENABLE_SAID) == set(capabilities.UNOPENABLE) - {capabilities.NEEDS_OUTSIDE_PACKS}
    for said in capabilities.UNOPENABLE_SAID.values():
        assert "catalog pack" in said.format(pack="catalog")


def test_the_ordering_packs_two_reasons_come_after_pack_not_ready_and_before_the_runs():
    """DESIGN_MORE_PACKS.md 12.4; the rest are 13.4's, in their order."""
    assert capabilities.UNOPENABLE[:3] == (
        capabilities.PACK_NOT_READY, capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS
    )
    assert tuple(reason for reason in capabilities.UNOPENABLE if reason not in capabilities.ORDERING_NEEDS) == (
        packs.UNOPENABLE
    )
    assert "set-link-hosts" in capabilities.UNOPENABLE_SAID[capabilities.NEEDS_LINK_HOSTS]


def _needs(data, runs=(), link_hosts=None, base_url=BASE_URL):
    listed = read(data)
    written = as_written(data)
    made = {
        pack: packs.Run(result, BASE_URL, TENANT_REF, packs.definition(listed, written, pack))
        for pack, result in runs
    }
    return capabilities.ordering_needs(listed, written, made, base_url, TENANT_REF, link_hosts)


def test_the_ordering_pack_needs_its_integrations_catalog_passed_and_a_link_host():
    assert _needs(READY_ALL) == capabilities.ORDERING_NEEDS
    assert _needs(READY_ALL, [("catalog", "passed")]) == (capabilities.NEEDS_LINK_HOSTS,)
    assert _needs(READY_ALL, [("catalog", "passed")], ["shop.example.com"]) == ()
    assert _needs(READY_ALL, [("catalog", "passed")], ("shop.example.com",)) == ()
    for result in ("failed", "unverified"):
        assert _needs(READY_ALL, [("catalog", result)], ["shop.example.com"]) == (capabilities.NEEDS_CATALOG,)
    # Run against another address: it does not count.
    assert _needs(READY_ALL, [("catalog", "passed")], ["shop.example.com"], base_url="https://new.example.com") == (
        capabilities.NEEDS_CATALOG,
    )
    # Another pack passed is not the catalog.
    assert _needs(READY_ALL, [("orders", "passed"), ("ordering", "passed")], ["shop.example.com"]) == (
        capabilities.NEEDS_CATALOG,
    )


# --- what keeps a bot off WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5, CHAT-TASK-245)


# READY_ALL, and one capability for each reason READY_ALL has none for.
WHATSAPP = {
    **READY_ALL,
    "capabilities": [
        *READY_ALL["capabilities"],
        capability("shop_gift_cards", None),
        capability("shop_browse_writing", "catalog.browse", "write_low", confirmable=True,
                   input_schema=schema({"category": TEXT})),
        capability("shop_member_item", "catalog.item", requires_customer=True, input_schema=schema({"item": TEXT})),
    ],
}
# The catalog pack's three: the only ones a bot on WhatsApp may list.
ON_WHATSAPP = ["shop_browse", "shop_search", "shop_item"]
# Each capability of WHATSAPP that keeps a bot off WhatsApp, with why, untightened.
OFF = {
    "shop_verify": capabilities.VERIFIES,
    "shop_orders": packs.NOT_CATALOG,
    "shop_order": packs.NOT_CATALOG,
    "shop_refund": packs.NOT_CATALOG,
    "shop_refund_status": packs.NOT_CATALOG,
    "shop_delivery": packs.NOT_CATALOG,
    "shop_cart": packs.NOT_CATALOG,
    "shop_gift_cards": packs.NOT_CATALOG,
    "shop_browse_writing": packs.WRITES,
    "shop_member_item": packs.NEEDS_CUSTOMER,
}


def stored(data) -> str:
    """What the integration's manifest column holds for the manifest `data`, as JSON to write straight in."""
    return json.dumps(integrations.stored_value(json.dumps(data)))


def _judged(name, tightened=False, row=True, listed=True):
    found = (read(WHATSAPP), as_written(WHATSAPP)) if listed else None
    return capabilities._off_whatsapp(object() if row else None, found, name, tightened)


def test_the_stored_value_these_tests_write_is_read_back():
    # Else every reason the tenancy tests expect but not_connected would pass for the wrong one.
    assert integrations.read_stored(json.loads(stored(WHATSAPP)), "shop", "ig_" + "0" * 24) is not None


@pytest.mark.parametrize("name", ON_WHATSAPP)
def test_the_catalog_packs_three_are_given_on_whatsapp(name):
    assert _judged(name) is None


@pytest.mark.parametrize(("name", "reason"), OFF.items())
def test_every_other_one_keeps_a_bot_off_whatsapp_saying_why(name, reason):
    assert _judged(name) == reason


def test_one_tightened_to_be_confirmed_writes():
    assert _judged("shop_browse_writing", tightened=True) == packs.WRITES
    # Tightening means nothing of one read already.
    assert _judged("shop_browse", tightened=True) is None


def test_no_integration_no_manifest_and_not_listed_come_first():
    assert _judged("shop_browse", row=False) == capabilities.NOT_CONNECTED
    assert _judged("shop_browse", listed=False) == capabilities.NO_MANIFEST
    assert _judged("shop_gone") == capabilities.NOT_IN_MANIFEST


def test_each_reason_is_said_in_words():
    assert set(capabilities.OFF_WHATSAPP_SAID) == set(capabilities.OFF_WHATSAPP)
    assert capabilities.OFF_WHATSAPP[-3:] == packs.NOT_ON_WHATSAPP
    assert all("schema" not in said for said in capabilities.OFF_WHATSAPP_SAID.values())


def test_nothing_is_read_for_a_bot_listing_none():
    assert capabilities.off_whatsapp(None, tenant_id=1, names=[], lock=True) == ()


def test_the_judgement_is_the_packs_modules_own():
    """14.1 and 14.5 are one function: it is never copied here."""
    assert "pack_rules.on_whatsapp(" in inspect.getsource(capabilities._off_whatsapp)
    assert "ON_WHATSAPP" not in inspect.getsource(capabilities._off_whatsapp)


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


def test_what_a_bot_may_use_is_read_from_the_database_not_a_cache():
    """I-8: neither the bots' nor the channels' cache of a few seconds, nor one of this module's own."""
    assert not re.search(r"^\s*(from|import)\s+(app\.tenancy\.resolve|app\.bots|functools)\b", SOURCE, re.MULTILINE)
    assert "CACHE_SECONDS" not in SOURCE and "lru_cache" not in SOURCE


def test_the_key_is_had_through_the_service_modules_read():
    assert "integrations.outbound_key(" in inspect.getsource(capabilities.usable_capability)


def test_the_levels_are_the_manifest_modules_own():
    """CHAT-TASK-181's `effective_risk` and `loosened`, not another copy."""
    assert "manifests.effective_risk(" in SOURCE and "manifests.loosened(" in SOURCE
    assert "def effective_risk" not in SOURCE and "def loosened" not in SOURCE
    assert "manifests.loosened(" in inspect.getsource(capabilities.suspend_loosened)
