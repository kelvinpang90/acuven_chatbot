"""Reading a capability manifest, and what its levels come to (CHAT-TASK-181).

DESIGN_INTEGRATION.md 15.3 and SUPPORT_CONTRACT_V1.md 3, whose example manifest
is copied as it is. Each refusal changes the example in one place only, and its
error must hold nothing the other side wrote.
"""
import copy
import json

import pytest

from app.integrations import inputs, manifest

EXAMPLE = {
    "contract_version": "1.1",
    "system": {"kind": "shop", "name": "Acuven Shop Demo", "version": "<提交 SHA 或版本号>"},
    "identity": {
        "webchat_token": True,
        "verify": ["shop_verify_by_order"],
    },
    "capabilities": [
        {
            "name": "shop_verify_by_order",
            "description": "Verify a customer by order number and the phone number used to place it.",
            "risk": "read",
            "requires_customer": False,
            "input_schema": {
                "type": "object",
                "properties": {
                    "order_no": {"type": "string", "maxLength": 32},
                    "phone": {"type": "string", "maxLength": 20},
                },
                "required": ["order_no", "phone"],
                "additionalProperties": False,
            },
        },
        {
            "name": "shop_search_products",
            "title": {"en": "Search products", "zh": "搜索商品"},
            "description": "Search the catalogue by keyword. Returns up to 5 products with price and availability.",
            "risk": "read",
            "requires_customer": False,
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string", "maxLength": 100}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": "shop_order_status",
            "description": "Status, items and shipping progress of one of the customer's own orders.",
            "risk": "read",
            "requires_customer": True,
            "input_schema": {
                "type": "object",
                "properties": {"order_no": {"type": "string", "maxLength": 32}},
                "required": ["order_no"],
                "additionalProperties": False,
            },
        },
        {
            "name": "shop_request_refund",
            "description": "Submit a refund request for items of the customer's own paid order. Staff review it in the shop admin.",
            "risk": "write_confirm",
            "requires_customer": True,
            "input_schema": {
                "type": "object",
                "properties": {
                    "order_no": {"type": "string", "maxLength": 32},
                    "items": {
                        "type": "array", "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "order_item_id": {"type": "string", "maxLength": 32},
                                "quantity": {"type": "integer", "minimum": 1},
                            },
                            "required": ["order_item_id", "quantity"],
                            "additionalProperties": False,
                        },
                    },
                    "reason": {"type": "string", "maxLength": 300},
                },
                "required": ["order_no", "items"],
                "additionalProperties": False,
            },
        },
    ],
}

# What the other side wrote in the example, none of which may show in an error.
THEIR_WORDS = [
    "Acuven", "SHA", "shop_verify", "shop_search", "shop_order", "shop_request", "Verify a",
    "Search", "Status", "Submit", "order_no", "phone", "query", "order_item_id", "quantity",
    "reason", "搜索",
]


def encode(data) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def read(data, kind="shop"):
    return manifest.read_manifest(encode(data), kind)


def changed(change):
    data = copy.deepcopy(EXAMPLE)
    change(data)
    return data


def capability(name, risk="read", requires_customer=False, **more):
    return {
        "name": name,
        "description": "Something.",
        "risk": risk,
        "requires_customer": requires_customer,
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        **more,
    }


def with_capabilities(*capabilities):
    return {"contract_version": "1.1", "system": {"kind": "shop", "name": "Shop"},
            "capabilities": list(capabilities)}


def only(data) -> manifest.Capability:
    result = read(data)
    assert isinstance(result, manifest.Manifest), result
    (one,) = result.capabilities
    return one


# -- the contract's example --------------------------------------------------------


def test_the_contracts_example_reads_field_by_field():
    result = read(EXAMPLE)
    assert isinstance(result, manifest.Manifest)
    assert result.contract_version == "1.1"
    assert (result.kind, result.name, result.version) == ("shop", "Acuven Shop Demo", "<提交 SHA 或版本号>")
    assert result.webchat_token is True
    assert [c.name for c in result.capabilities] == [
        "shop_verify_by_order", "shop_search_products", "shop_order_status", "shop_request_refund"]

    verify, search, status, refund = result.capabilities
    assert verify.verifies is True
    assert [search.verifies, status.verifies, refund.verifies] == [False, False, False]
    assert [c.risk for c in result.capabilities] == ["read", "read", "read", "write_confirm"]
    assert [c.requires_customer for c in result.capabilities] == [False, False, True, True]
    assert all(c.confirmable is False for c in result.capabilities)
    assert search.title == manifest.Title(en="Search products", zh="搜索商品")
    assert verify.title == manifest.Title()
    assert verify.description == EXAMPLE["capabilities"][0]["description"]

    schema = refund.input_schema
    assert schema.type == "object"
    assert [name for name, _ in schema.properties] == ["order_no", "items", "reason"]
    assert schema.required == ("order_no", "items")
    items = dict(schema.properties)["items"]
    assert (items.type, items.max_items) == ("array", 20)
    assert items.items.type == "object"
    assert dict(items.items.properties)["quantity"] == inputs.Schema(type="integer", minimum=1)


def test_the_result_cannot_be_changed():
    result = read(EXAMPLE)
    with pytest.raises(AttributeError):
        result.name = "other"
    with pytest.raises(AttributeError):
        result.capabilities[0].risk = "write_low"


def test_fields_not_known_are_taken_as_they_are():
    def add(data):
        data["published_at"] = "2026-12-28"
        data["system"]["region"] = {"any": ["thing"]}
        data["identity"]["login_link"] = True
        data["capabilities"][1]["examples"] = [1, 2, 3]
        data["capabilities"][1]["title"]["fr"] = "Chercher"

    result = read(changed(add))
    assert isinstance(result, manifest.Manifest)
    assert result.capabilities[1].title == manifest.Title(en="Search products", zh="搜索商品")


# -- refused as a whole ------------------------------------------------------------


def _set(*path_and_value):
    *path, value = path_and_value

    def change(data):
        for key in path[:-1]:
            data = data[key]
        data[path[-1]] = value
    return change


def _drop(*path):
    def change(data):
        for key in path[:-1]:
            data = data[key]
        del data[path[-1]]
    return change


def _schema_of(index, schema):
    return _set("capabilities", index, "input_schema", schema)


def _top(**properties):
    return {"type": "object", "properties": properties, "additionalProperties": False}


REFUSALS = [
    ("version 1.0", _set("contract_version", "1.0"), "version", "contract_version"),
    ("version 1.01", _set("contract_version", "1.01"), "version", "contract_version"),
    ("version 1.1.0", _set("contract_version", "1.1.0"), "version", "contract_version"),
    ("version a number", _set("contract_version", 1.1), "version", "contract_version"),
    ("version 2.1", _set("contract_version", "2.1"), "version", "contract_version"),
    ("no version", _drop("contract_version"), "version", "contract_version"),
    ("no system", _drop("system"), "system", "system"),
    ("system not an object", _set("system", "shop"), "system", "system"),
    ("no kind", _drop("system", "kind"), "system", "system.kind"),
    ("kind out of pattern", _set("system", "kind", "Shop"), "system", "system.kind"),
    ("kind with an underscore", _set("system", "kind", "sh_op"), "system", "system.kind"),
    ("no system name", _drop("system", "name"), "system", "system.name"),
    ("empty system name", _set("system", "name", ""), "system", "system.name"),
    ("system name too long", _set("system", "name", "n" * 101), "system", "system.name"),
    ("system name not text", _set("system", "name", 7), "system", "system.name"),
    ("identity not an object", _set("identity", ["shop_verify_by_order"]), "identity", "identity"),
    ("webchat_token not a boolean", _set("identity", "webchat_token", "yes"), "identity",
     "identity.webchat_token"),
    ("verify not a list", _set("identity", "verify", "shop_verify_by_order"), "identity", "identity.verify"),
    ("verify not text", _set("identity", "verify", [1]), "identity", "identity.verify"),
    ("verify names one not listed", _set("identity", "verify", ["shop_verify_by_phone"]), "identity",
     "identity.verify"),
    ("verify names a write", _set("identity", "verify", ["shop_request_refund"]), "identity",
     "identity.verify"),
    ("verify names one needing a customer", _set("identity", "verify", ["shop_order_status"]), "identity",
     "identity.verify"),
    ("no capabilities", _drop("capabilities"), "capabilities", "capabilities"),
    ("capabilities not a list", _set("capabilities", {}), "capabilities", "capabilities"),
    ("a capability not an object", _set("capabilities", 2, "shop_order_status"), "capabilities",
     "capabilities[2]"),
    ("no name", _drop("capabilities", 2, "name"), "name", "capabilities[2].name"),
    ("name out of pattern", _set("capabilities", 2, "name", "shop-order-status"), "name",
     "capabilities[2].name"),
    ("name in capitals", _set("capabilities", 2, "name", "shop_Order_status"), "name", "capabilities[2].name"),
    ("name without the prefix", _set("capabilities", 2, "name", "crm_order_status"), "name",
     "capabilities[2].name"),
    ("name without the underscore", _set("capabilities", 2, "name", "shoporder"), "name",
     "capabilities[2].name"),
    ("name only the prefix", _set("capabilities", 2, "name", "shop_"), "name", "capabilities[2].name"),
    ("name too long", _set("capabilities", 2, "name", "shop_" + "x" * 44), "name", "capabilities[2].name"),
    ("name twice", _set("capabilities", 2, "name", "shop_search_products"), "name", "capabilities[2].name"),
    ("no description", _drop("capabilities", 2, "description"), "description", "capabilities[2].description"),
    ("empty description", _set("capabilities", 2, "description", ""), "description",
     "capabilities[2].description"),
    ("description not text", _set("capabilities", 2, "description", ["x"]), "description",
     "capabilities[2].description"),
    ("no risk", _drop("capabilities", 2, "risk"), "risk", "capabilities[2].risk"),
    ("unknown risk", _set("capabilities", 2, "risk", "write"), "risk", "capabilities[2].risk"),
    ("risk not text", _set("capabilities", 2, "risk", ["read"]), "risk", "capabilities[2].risk"),
    ("no requires_customer", _drop("capabilities", 2, "requires_customer"), "requires_customer",
     "capabilities[2].requires_customer"),
    ("requires_customer as text", _set("capabilities", 2, "requires_customer", "true"), "requires_customer",
     "capabilities[2].requires_customer"),
    ("requires_customer as 1", _set("capabilities", 2, "requires_customer", 1), "requires_customer",
     "capabilities[2].requires_customer"),
    ("no input_schema", _drop("capabilities", 2, "input_schema"), "input_schema",
     "capabilities[2].input_schema"),
    ("input_schema not an object type", _schema_of(2, {"type": "string", "maxLength": 3}), "input_schema",
     "capabilities[2].input_schema"),
    ("input_schema with a $ref", _schema_of(2, {**_top(), "$ref": "#/defs/x"}), "input_schema",
     "capabilities[2].input_schema"),
    ("a reserved field", _schema_of(2, _top(customer_id={"type": "string", "maxLength": 9})),
     "reserved_field", "capabilities[2].input_schema"),
    ("a reserved field in capitals", _schema_of(2, _top(Tenant_Ref={"type": "string", "maxLength": 9})),
     "reserved_field", "capabilities[2].input_schema"),
    ("a reserved field in an element", _set("capabilities", 3, "input_schema", "properties", "items", "items",
                                            "properties", "subject", {"type": "string", "maxLength": 9}),
     "reserved_field", "capabilities[3].input_schema"),
]


@pytest.mark.parametrize("change, code, where", [r[1:] for r in REFUSALS], ids=[r[0] for r in REFUSALS])
def test_one_thing_wrong_refuses_the_whole_and_says_where(change, code, where):
    result = read(changed(change))
    assert result == manifest.ManifestError(code, where)
    for word in THEIR_WORDS:
        assert word not in repr(result)


def test_confirmable_written_wrong_on_write_low_refuses():
    data = changed(_set("capabilities", 3, "risk", "write_low"))
    data["capabilities"][3]["confirmable"] = "yes"
    assert read(data) == manifest.ManifestError("confirmable", "capabilities[3].confirmable")


def test_a_kind_other_than_the_registered_one_refuses():
    assert manifest.read_manifest(encode(EXAMPLE), "crm") == manifest.ManifestError("kind", "system.kind")


NOT_JSON = [
    ("not UTF-8", b'{"contract_version": "1.1", "x": "\xff"}'),
    ("a BOM", "﻿".encode("utf-8") + encode(EXAMPLE)),
    ("not JSON", b"contract_version: 1.1"),
    ("empty", b""),
    ("a list", encode([EXAMPLE])),
    ("text", encode("manifest")),
    ("null", b"null"),
    ("a key twice", b'{"contract_version": "1.1", "contract_version": "1.1"}'),
    ("a key twice deep inside", encode(EXAMPLE)[:-1] + b', "x": {"a": 1, "a": 2}}'),
    ("NaN", encode(EXAMPLE)[:-1] + b', "x": NaN}'),
    ("Infinity", encode(EXAMPLE)[:-1] + b', "x": -Infinity}'),
    ("a float too large", encode(EXAMPLE)[:-1] + b', "x": 1e999}'),
    ("digits Python will not convert", encode(EXAMPLE)[:-1] + b', "x": ' + b"9" * 5000 + b"}"),
    ("nested deeply in lists", b'{"x": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"),
    ("nested deeply in objects", b'{"x": ' + b'{"a": ' * 30_000 + b"1" + b"}" * 30_000 + b"}"),
]


@pytest.mark.parametrize("raw", [r[1] for r in NOT_JSON], ids=[r[0] for r in NOT_JSON])
def test_what_is_not_a_json_object_is_refused_without_raising(raw):
    assert len(raw) <= manifest.MAX_BYTES
    assert manifest.read_manifest(raw, "shop") == manifest.ManifestError("not_json", "")


def test_raw_that_is_not_bytes_is_refused():
    assert manifest.read_manifest(json.dumps(EXAMPLE), "shop") == manifest.ManifestError("not_json", "")


def test_a_deep_input_schema_is_refused_without_raising():
    schema = {"type": "string", "maxLength": 1}
    for _ in range(100):
        schema = {"type": "object", "properties": {"a": schema}, "additionalProperties": False}
    data = changed(_schema_of(2, schema))
    assert len(encode(data)) <= manifest.MAX_BYTES
    assert read(data) == manifest.ManifestError("input_schema", "capabilities[2].input_schema")


# -- limits ------------------------------------------------------------------------


def _padded(size: int, filler: str = "x") -> bytes:
    """The example with an unknown field filled up to `size` bytes, or just past it."""
    base = encode({**EXAMPLE, "padding": ""})
    count = -(-(size - len(base)) // len(filler.encode("utf-8")))
    return encode({**EXAMPLE, "padding": filler * count})


def test_exactly_256_kb_is_taken_and_a_byte_more_is_not():
    exact = _padded(262_144)
    assert len(exact) == 262_144
    assert isinstance(manifest.read_manifest(exact, "shop"), manifest.Manifest)
    over = _padded(262_145)
    assert len(over) == 262_145
    assert manifest.read_manifest(over, "shop") == manifest.ManifestError("too_large", "")


def test_the_size_is_counted_in_bytes_not_characters():
    over = _padded(262_145, "说")
    assert len(over) > 262_144
    assert len(over.decode("utf-8")) < 262_144
    assert manifest.read_manifest(over, "shop") == manifest.ManifestError("too_large", "")


def test_50_capabilities_are_taken_and_51_are_not():
    fifty = [capability(f"shop_c{i}") for i in range(50)]
    result = read(with_capabilities(*fifty))
    assert isinstance(result, manifest.Manifest)
    assert len(result.capabilities) == 50
    assert read(with_capabilities(*fifty, capability("shop_c50"))) == manifest.ManifestError(
        "capabilities", "capabilities")


def test_a_description_of_1000_characters_is_taken_and_1001_is_not():
    chinese = "说" * 1000
    assert len(chinese.encode("utf-8")) == 3000
    assert only(with_capabilities(capability("shop_a", description=chinese))).description == chinese
    assert read(with_capabilities(capability("shop_a", description=chinese + "说"))) == manifest.ManifestError(
        "description", "capabilities[0].description")


def test_a_system_name_of_100_characters_is_taken():
    data = with_capabilities()
    data["system"]["name"] = "店" * 100
    assert read(data).name == "店" * 100


def test_a_name_of_48_characters_is_taken():
    name = "shop_" + "x" * 43
    assert len(name) == 48
    assert only(with_capabilities(capability(name))).name == name


# -- missing or wrong, field by field ----------------------------------------------


def test_no_identity_is_no_token_and_no_verifying():
    result = read(changed(_drop("identity")))
    assert result.webchat_token is False
    assert not any(c.verifies for c in result.capabilities)


def test_an_empty_identity_is_no_token_and_no_verifying():
    result = read(changed(_set("identity", {})))
    assert result.webchat_token is False
    assert not any(c.verifies for c in result.capabilities)


def test_a_verifier_listed_twice_counts_once():
    result = read(changed(_set("identity", "verify", ["shop_verify_by_order", "shop_verify_by_order"])))
    assert [c.name for c in result.capabilities if c.verifies] == ["shop_verify_by_order"]


@pytest.mark.parametrize("change", [_drop("system", "version"), _set("system", "version", 5),
                                    _set("system", "version", None)])
def test_a_missing_or_wrong_system_version_is_empty(change):
    assert read(changed(change)).version == ""


def test_an_empty_list_of_capabilities_is_taken():
    data = changed(_set("capabilities", []))
    del data["identity"]["verify"]
    assert read(data).capabilities == ()


def test_later_minor_versions_are_taken():
    assert read(changed(_set("contract_version", "1.10"))).contract_version == "1.10"


def test_confirmable_missing_is_false_and_written_on_write_low_is_kept():
    assert only(with_capabilities(capability("shop_a", "write_low"))).confirmable is False
    assert only(with_capabilities(capability("shop_a", "write_low", confirmable=True))).confirmable is True


@pytest.mark.parametrize("risk", ["read", "write_confirm"])
def test_confirmable_on_anything_but_write_low_is_ignored(risk):
    assert only(with_capabilities(capability("shop_a", risk, confirmable=True))).confirmable is False
    assert only(with_capabilities(capability("shop_a", risk, confirmable="yes"))).confirmable is False


@pytest.mark.parametrize("title, kept", [
    ("Search", manifest.Title()),
    (None, manifest.Title()),
    ({"en": "", "zh": "搜" * 101, "ms": 3}, manifest.Title()),
    ({"en": "Search", "zh": "", "ms": "Cari"}, manifest.Title(en="Search", ms="Cari")),
    ({"zh": "搜" * 100, "de": "Suchen"}, manifest.Title(zh="搜" * 100)),
])
def test_a_title_keeps_only_its_right_languages(title, kept):
    assert only(with_capabilities(capability("shop_a", title=title))).title == kept


# -- levels ------------------------------------------------------------------------


def _cap(risk, confirmable=False, requires_customer=False):
    return only(with_capabilities(capability("shop_a", risk, requires_customer, confirmable=confirmable)))


def test_only_a_tightened_confirmable_write_low_becomes_write_confirm():
    assert manifest.effective_risk(_cap("write_low", confirmable=True), tightened=True) == "write_confirm"
    assert manifest.effective_risk(_cap("write_low", confirmable=True), tightened=False) == "write_low"
    assert manifest.effective_risk(_cap("write_low"), tightened=True) == "write_low"
    assert manifest.effective_risk(_cap("read"), tightened=True) == "read"
    assert manifest.effective_risk(_cap("write_confirm"), tightened=True) == "write_confirm"


@pytest.mark.parametrize("now, tightened, opened_risk, opened_customer", [
    (_cap("write_low"), False, "write_confirm", False),
    (_cap("read"), False, "write_low", False),
    (_cap("read"), False, "write_confirm", False),
    (_cap("read"), False, "read", True),
    (_cap("write_low"), True, "write_confirm", False),
], ids=["confirm to low", "low to read", "confirm to read", "no longer needs a customer",
        "tightened and no longer confirmable"])
def test_looser_is_recognised(now, tightened, opened_risk, opened_customer):
    assert manifest.loosened(now, tightened, opened_risk, opened_customer) is True


@pytest.mark.parametrize("now, tightened, opened_risk, opened_customer", [
    (_cap("read"), False, "read", False),
    (_cap("write_low"), False, "read", False),
    (_cap("write_confirm"), False, "write_low", False),
    (_cap("read", requires_customer=True), False, "read", False),
    (_cap("write_low", confirmable=True), True, "write_confirm", False),
    (_cap("write_low", confirmable=True, requires_customer=True), True, "write_confirm", True),
], ids=["the same", "read to low", "low to confirm", "now needs a customer",
        "tightened and still confirmable", "tightened, still confirmable, still needs a customer"])
def test_stricter_or_the_same_is_not_looser(now, tightened, opened_risk, opened_customer):
    assert manifest.loosened(now, tightened, opened_risk, opened_customer) is False


def test_a_new_description_is_not_looser():
    before = read(EXAMPLE).capabilities[2]
    after = read(changed(_set("capabilities", 2, "description", "Another text."))).capabilities[2]
    assert after.description != before.description
    assert manifest.loosened(after, False, manifest.effective_risk(before, False), before.requires_customer) is False


def test_an_unknown_recorded_level_raises():
    with pytest.raises(ValueError):
        manifest.loosened(_cap("read"), False, "write", False)


# -- packs and roles (CHAT-TASK-198) -----------------------------------------------


def test_a_manifest_without_packs_or_roles_reads_as_before():
    result = read(EXAMPLE)
    assert (result.packs, result.ignored) == ((), ())
    assert all(c.role is None for c in result.capabilities)
    # Built without the new fields, as code elsewhere does: the same.
    assert result == manifest.Manifest(
        contract_version="1.1", kind="shop", name="Acuven Shop Demo", version="<提交 SHA 或版本号>",
        webchat_token=True,
        capabilities=tuple(manifest.Capability(
            name=c.name, title=c.title, description=c.description, risk=c.risk,
            requires_customer=c.requires_customer, confirmable=c.confirmable,
            input_schema=c.input_schema, verifies=c.verifies) for c in result.capabilities),
    )


def test_known_packs_are_kept_once_each_in_the_tables_order():
    data = changed(_set("packs", ["refunds", "booking", "catalog", "catalog", "loyalty", "booking"]))
    assert read(data).packs == ("catalog", "refunds")
    assert read(data).ignored == ()


def test_the_delivery_and_ordering_packs_are_kept_and_booking_still_ignored():
    data = changed(_set("packs", ["ordering", "booking", "delivery", "booking", "catalog", "ordering"]))
    assert read(data).packs == ("catalog", "delivery", "ordering")
    assert read(data).ignored == ()


def test_the_enquiry_quotes_and_service_packs_are_kept_in_the_tables_order():
    data = changed(_set("packs", ["service", "booking", "enquiry", "catalog", "quotes", "service"]))
    assert read(data).packs == ("catalog", "enquiry", "quotes", "service")
    assert read(data).ignored == ()


# -- contact (DESIGN_CONTACT_FORM.md 12.6, CHAT-TASK-233) --------------------------


def _contact_role(role="enquiry.submit", **more):
    return only(with_capabilities(capability("shop_enquiry", "write_low", role=role, **more)))


@pytest.mark.parametrize("role", ["enquiry.submit", "quotes.request", "service.report"])
@pytest.mark.parametrize("address", ["none", "optional", "required"])
def test_a_contact_roles_address_rule_is_read(role, address):
    found = _contact_role(role, contact={"address": address})
    assert (found.role, found.address_rule) == (role, address)


@pytest.mark.parametrize("contact", [
    "none", ["none"], 1, True, None, {}, {"address": "sometimes"}, {"address": "None"}, {"address": None},
    {"address": 0}, {"address": ["none"]}, {"address": {"none": True}}, {"Address": "none"},
], ids=repr)
def test_a_contact_wrong_is_no_rule_and_the_manifest_is_taken(contact):
    found = _contact_role(contact=contact)
    assert (found.role, found.address_rule) == ("enquiry.submit", None)
    assert read(with_capabilities(capability("shop_enquiry", "write_low", role="enquiry.submit",
                                             contact=contact))).ignored == ()


def test_no_contact_is_no_rule():
    assert _contact_role().address_rule is None


def test_a_contact_with_a_field_more_keeps_its_rule():
    assert _contact_role(contact={"address": "optional", "note": "x"}).address_rule == "optional"


@pytest.mark.parametrize("role", [None, "catalog.item", "orders.status", "delivery.quote", "booking.slots", 7])
def test_any_other_capabilitys_contact_is_not_looked_at(role):
    more = {"role": role} if role is not None else {}
    with_contact = only(with_capabilities(capability("shop_note", contact={"address": "required"}, **more)))
    wrong = only(with_capabilities(capability("shop_note", contact="anything", **more)))
    without = only(with_capabilities(capability("shop_note", **more)))
    assert with_contact == wrong == without
    assert with_contact.address_rule is None


def test_the_reserved_contact_names_are_taken_in_any_capabilitys_inputs():
    names = ("contact", "address", "phone", "email", "contact_given", "address_given", "Phone")
    schema = {"type": "object", "properties": {name: {"type": "string", "maxLength": 20} for name in names},
              "additionalProperties": False}
    for role in ({}, {"role": "catalog.item"}, {"role": "enquiry.submit"}):
        found = only(with_capabilities(capability("shop_note", "write_low", input_schema=schema, **role)))
        assert [name for name, _ in found.input_schema.properties] == list(names)


def test_the_delivery_and_ordering_roles_are_kept():
    data = changed(_set("capabilities", 1, "role", "delivery.quote"))
    data["capabilities"][2]["role"] = "ordering.link"
    data["capabilities"][3]["role"] = "booking.slots"
    assert [c.role for c in read(data).capabilities] == [None, "delivery.quote", "ordering.link", None]


def test_an_empty_list_of_packs_is_no_pack_and_nothing_ignored():
    result = read(changed(_set("packs", [])))
    assert (result.packs, result.ignored) == ((), ())


@pytest.mark.parametrize("packs", ["catalog", {"catalog": True}, ["catalog", 1], None, 3, [["orders"]]])
def test_packs_of_the_wrong_type_are_as_not_written_and_their_place_noted(packs):
    result = read(changed(_set("packs", packs)))
    assert isinstance(result, manifest.Manifest)
    assert (result.packs, result.ignored) == ((), ("packs",))
    assert "catalog" not in repr(result.ignored) and "orders" not in repr(result.ignored)


def test_a_known_role_is_kept_and_an_unknown_one_is_none():
    data = changed(_set("capabilities", 1, "role", "catalog.search"))
    data["capabilities"][2]["role"] = "orders.track"
    data["capabilities"][3]["role"] = "Refunds.Request"
    result = read(data)
    assert [c.role for c in result.capabilities] == [None, "catalog.search", None, None]
    assert result.ignored == ()


@pytest.mark.parametrize("role", [5, True, None, ["catalog.search"], {"catalog.search": 1}])
def test_a_role_not_text_is_none_and_its_place_noted(role):
    result = read(changed(_set("capabilities", 2, "role", role)))
    assert isinstance(result, manifest.Manifest)
    assert result.capabilities[2].role is None
    assert result.ignored == ("capabilities[2].role",)
    for word in THEIR_WORDS + ["catalog"]:
        assert word not in repr(result.ignored)


def test_every_place_ignored_is_noted_in_order():
    data = changed(_set("packs", "all"))
    data["capabilities"][1]["role"] = 1
    data["capabilities"][3]["role"] = []
    assert read(data).ignored == ("packs", "capabilities[1].role", "capabilities[3].role")


def test_a_verifiers_role_is_kept():
    result = read(changed(_set("capabilities", 0, "role", "catalog.item")))
    assert (result.capabilities[0].verifies, result.capabilities[0].role) == (True, "catalog.item")


def test_packs_and_roles_never_refuse_what_was_taken_before():
    def add(data):
        data["packs"] = {"x": 1}
        for index, written in enumerate(data["capabilities"]):
            written["role"] = [index]
    result = read(changed(add))
    assert isinstance(result, manifest.Manifest)
    before = read(EXAMPLE)
    assert result.capabilities == before.capabilities
    assert (result.contract_version, result.kind, result.name, result.version, result.webchat_token) == (
        before.contract_version, before.kind, before.name, before.version, before.webchat_token)


def test_a_role_does_not_change_what_loosening_compares():
    before = read(EXAMPLE).capabilities[2]
    after = read(changed(_set("capabilities", 2, "role", "orders.status"))).capabilities[2]
    assert after.role == "orders.status"
    assert manifest.loosened(after, False, manifest.effective_risk(before, False), before.requires_customer) is False


# -- a role recorded on opening (CHAT-TASK-207) ------------------------------------


def _with_role(role):
    data = changed(_set("capabilities", 2, "role", role))
    return read(data).capabilities[2]


@pytest.mark.parametrize("now, opened_role, looser", [
    ("orders.status", "orders.status", False),
    (None, "orders.status", True),
    ("orders.list", "orders.status", True),
    # Unknown now is as none.
    ("orders.track", "orders.status", True),
    # None recorded: opened without one, or before roles were.
    ("orders.status", None, False),
    (None, None, False),
], ids=["the same", "gone", "another", "unknown now", "taken since", "none either"])
def test_a_role_gone_or_another_since_it_was_opened_is_looser(now, opened_role, looser):
    capability = _with_role(now) if now is not None else read(EXAMPLE).capabilities[2]
    level = manifest.effective_risk(capability, False)
    assert manifest.loosened(capability, False, level, capability.requires_customer, opened_role) is looser


def test_a_role_unchanged_does_not_hide_a_lower_level():
    before = _with_role("orders.status")
    assert manifest.loosened(before, False, "write_confirm", before.requires_customer, "orders.status") is True


# -- an address rule recorded on opening (DESIGN_CONTACT_FORM.md 12.7, CHAT-TASK-234) --


def _asking(address):
    """A contact role's capability asking for `address`; None writes no `contact`."""
    return _contact_role(**({"contact": {"address": address}} if address is not None else {}))


def _loosened(now, opened_address):
    return manifest.loosened(now, False, "write_low", False, "enquiry.submit", opened_address)


@pytest.mark.parametrize("opened, now, looser", [
    ("none", "optional", True),
    ("optional", "required", True),
    ("none", "required", True),
    ("optional", "none", False),
    ("required", "optional", False),
    ("required", "none", False),
    ("none", "none", False),
    ("optional", "optional", False),
    ("required", "required", False),
    # None recorded: opened before it took a contact role.
    (None, "none", True),
    (None, "required", True),
    # None asked now: `contact` gone or wrong is unready, not looser.
    ("none", None, False),
    ("required", None, False),
    (None, None, False),
], ids=["none to optional", "optional to required", "none to required", "optional to none",
        "required to optional", "required to none", "none both", "optional both", "required both",
        "none recorded, none asked", "none recorded, required", "contact gone", "required, contact gone",
        "neither"])
def test_more_of_an_address_asked_than_on_opening_is_looser(opened, now, looser):
    capability = _asking(now)
    assert manifest.address_loosened(capability, opened) is looser
    assert _loosened(capability, opened) is looser


def test_no_address_recorded_keeps_what_was_compared_before():
    """One opened with no address rule, and asking for none now: every other capability, as before."""
    before = read(EXAMPLE).capabilities[2]
    assert manifest.loosened(before, False, manifest.effective_risk(before, False), before.requires_customer,
                             None, None) is False
    assert manifest.loosened(before, False, manifest.effective_risk(before, False), before.requires_customer) is False


def test_an_address_unchanged_does_not_hide_a_lower_level():
    assert manifest.loosened(_asking("required"), False, "write_confirm", False, "enquiry.submit", "required") is True


def test_an_unknown_recorded_address_rule_raises():
    with pytest.raises(ValueError, match="address rule"):
        manifest.address_loosened(_asking("none"), "sometimes")
