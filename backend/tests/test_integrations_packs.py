"""Capability packs and roles, and whether a pack is ready (CHAT-TASK-198); whether its acceptance counts (207).

DESIGN_CAPABILITY_PACKS.md 3.1, 13.1 and 13.4. `READY` has the three packs,
every role right; each problem changes it in one place only, and the other
packs stay ready. `READY_ALL` adds DESIGN_MORE_PACKS.md 12.4's delivery and
ordering packs (CHAT-TASK-210), judged the same way; `READY_1_4` adds
DESIGN_CONTACT_FORM.md 12.6's enquiry, quotes and service packs (CHAT-TASK-233),
each with its `contact`.
"""
import copy
import hashlib
import json

import pytest

from app.integrations import answers, manifest, packs
from app.integrations.packs import Problem

TEXT = {"type": "string", "maxLength": 100}
PAGE = {"type": "integer", "minimum": 1}


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def lines(quantity=None, **more):
    return {
        "type": "array", "maxItems": 20,
        "items": schema({"line": TEXT, "quantity": quantity or {"type": "integer", "minimum": 1}, **more},
                        ["line", "quantity"]),
    }


def capability(name, role, risk="read", requires_customer=False, input_schema=None, **more):
    """One capability; a role of None is not written."""
    return {
        "name": name,
        **({"role": role} if role is not None else {}),
        "title": {"en": "A title"},
        "description": "Something.",
        "risk": risk,
        "requires_customer": requires_customer,
        "input_schema": input_schema or schema({}),
        **more,
    }


READY = {
    "contract_version": "1.2",
    "system": {"kind": "shop", "name": "Shop"},
    "identity": {"webchat_token": True, "verify": ["shop_verify"]},
    "packs": ["catalog", "orders", "refunds"],
    "capabilities": [
        capability("shop_verify", None, input_schema=schema({"order_no": TEXT}, ["order_no"])),
        capability("shop_browse", "catalog.browse", input_schema=schema({"category": TEXT, "page": PAGE})),
        capability("shop_search", "catalog.search", input_schema=schema({"query": TEXT, "page": PAGE}, ["query"])),
        capability("shop_item", "catalog.item", input_schema=schema({"item": TEXT}, ["item"])),
        capability("shop_orders", "orders.list", requires_customer=True, input_schema=schema({"page": PAGE})),
        capability("shop_order", "orders.status", requires_customer=True,
                   input_schema=schema({"order": TEXT}, ["order"])),
        capability("shop_refund", "refunds.request", "write_confirm", True,
                   schema({"order": TEXT, "lines": lines(), "reason": {"type": "string", "maxLength": 500}},
                          ["order"])),
        capability("shop_refund_status", "refunds.status", requires_customer=True,
                   input_schema=schema({"refund": TEXT}, ["refund"])),
    ],
}
INDEX = {written["name"]: index for index, written in enumerate(READY["capabilities"])}


def items(required=("item", "quantity"), drop=(), **fields):
    """A list of products as SUPPORT_CONTRACT_V1.md 12.8 has it, the fields in `drop` left out."""
    line = {"item": TEXT, "quantity": {"type": "integer", "minimum": 1, "maximum": 9999}, "variant": TEXT, **fields}
    return {"type": "array", "minItems": 1, "maxItems": 20,
            "items": schema({key: value for key, value in line.items() if key not in drop}, list(required))}


STATE = {"type": "string", "maxLength": 5}
COUNTRY = {"type": "string", "minLength": 2, "maxLength": 2}
DELIVERY = capability("shop_delivery", "delivery.quote", input_schema=schema(
    {"state": STATE, "postcode": TEXT, "country": COUNTRY, "lines": items()}))
ORDERING = capability("shop_cart", "ordering.link", input_schema=schema({"lines": items()}, ["lines"]))
# READY and the two packs of 1.3, every role right.
READY_ALL = {**READY, "contract_version": "1.3", "packs": [*READY["packs"], "delivery", "ordering"],
             "capabilities": [*READY["capabilities"], DELIVERY, ORDERING]}
INDEX_ALL = {written["name"]: index for index, written in enumerate(READY_ALL["capabilities"])}

TOPIC = {"type": "string", "maxLength": 100}
DETAILS = {"type": "string", "maxLength": 1000}
REFERENCE = {"type": "string", "maxLength": 50}


def contact_inputs(with_reference=False, **fields):
    """A contact role's inputs as SUPPORT_CONTRACT_V1.md 12.9 has them, with `fields` in place; None leaves one out."""
    given = {"topic": TOPIC, "details": DETAILS, **({"reference": REFERENCE} if with_reference else {}),
             "area": TEXT, "preferred_time": TEXT, **fields}
    return {key: value for key, value in given.items() if value is not None}


ENQUIRY = capability("shop_enquiry", "enquiry.submit", "write_low", contact={"address": "none"},
                     input_schema=schema(contact_inputs(), ["topic", "details"]))
QUOTES = capability("shop_quote", "quotes.request", "write_low", contact={"address": "optional"},
                    input_schema=schema(contact_inputs(), ["topic", "details"]))
SERVICE = capability("shop_repair", "service.report", "write_low", contact={"address": "required"},
                     input_schema=schema(contact_inputs(with_reference=True), ["topic", "details"]))
CONTACT_PACKS = ("enquiry", "quotes", "service")
# READY_ALL and the three packs of 1.4, every role right: every pack known.
READY_1_4 = {**READY_ALL, "contract_version": "1.4", "packs": [*READY_ALL["packs"], *CONTACT_PACKS],
             "capabilities": [*READY_ALL["capabilities"], ENQUIRY, QUOTES, SERVICE]}
INDEX_1_4 = {written["name"]: index for index, written in enumerate(READY_1_4["capabilities"])}


def encode(data) -> bytes:
    return json.dumps(data).encode("utf-8")


def read(data) -> manifest.Manifest:
    result = manifest.read_manifest(encode(data), "shop")
    assert isinstance(result, manifest.Manifest), result
    return result


def as_written(data):
    return {written["name"]: written for written in json.loads(encode(data))["capabilities"]}


def changed(change):
    data = copy.deepcopy(READY)
    change(data)
    return data


def of(name):
    """A change to one capability of READY, by its name."""
    def change(fields):
        def apply(data):
            data["capabilities"][INDEX[name]].update(fields)
        return apply
    return change


def judged(data):
    return {result.pack: result for result in packs.judge(read(data))}


def problems(data):
    return {pack: list(result.problems) for pack, result in judged(data).items()}


READY_PROBLEMS = {"catalog": [], "orders": [], "refunds": []}


# -- the table ---------------------------------------------------------------------


def test_the_role_table_uses_the_answers_names_and_adds_only_refunds_request():
    assert list(packs.ROLES) == [
        answers.CATALOG_BROWSE, answers.CATALOG_SEARCH, answers.CATALOG_ITEM,
        answers.ORDERS_LIST, answers.ORDERS_STATUS, "refunds.request", answers.REFUNDS_STATUS,
        answers.DELIVERY_QUOTE, answers.ORDERING_LINK, "enquiry.submit", "quotes.request", "service.report"]
    assert packs.REFUNDS_REQUEST == "refunds.request"
    assert {name: (role.pack, role.risk, role.requires_customer) for name, role in packs.ROLES.items()} == {
        "catalog.browse": ("catalog", "read", False),
        "catalog.search": ("catalog", "read", False),
        "catalog.item": ("catalog", "read", False),
        "orders.list": ("orders", "read", True),
        "orders.status": ("orders", "read", True),
        "refunds.request": ("refunds", "write_confirm", True),
        "refunds.status": ("refunds", "read", True),
        "delivery.quote": ("delivery", "read", False),
        "ordering.link": ("ordering", "read", False),
        "enquiry.submit": ("enquiry", "write_low", False),
        "quotes.request": ("quotes", "write_low", False),
        "service.report": ("service", "write_low", False),
    }
    assert all(role.name == name for name, role in packs.ROLES.items())
    # DESIGN_MORE_PACKS.md 12.4's order, then DESIGN_CONTACT_FORM.md 12.6's.
    assert packs.PACKS == ("catalog", "orders", "refunds", "delivery", "ordering", "enquiry", "quotes", "service")
    assert packs.NAMED_ONLY == ("booking",)


def test_the_roles_not_in_conversations_yet_are_the_two_of_1_3_and_the_three_of_1_4():
    assert packs.NOT_IN_CONVERSATION_YET == (
        "delivery.quote", "ordering.link", "enquiry.submit", "quotes.request", "service.report")
    assert {packs.ROLES[role].pack for role in packs.NOT_IN_CONVERSATION_YET} == {
        "delivery", "ordering", "enquiry", "quotes", "service"}
    assert packs.CONTACT_ROLES == ("enquiry.submit", "quotes.request", "service.report")


def test_the_contact_roles_inputs_are_those_of_12_9():
    def inputs_of(role):
        return [(found.name, found.type, found.needed, found.may_be_absent) for found in packs.ROLES[role].inputs]
    common = [("topic", "string", True, False), ("details", "string", True, False)]
    optional = [("area", "string", False, True), ("preferred_time", "string", False, True)]
    assert inputs_of("enquiry.submit") == inputs_of("quotes.request") == [*common, *optional]
    assert inputs_of("service.report") == [*common, ("reference", "string", False, True), *optional]
    assert packs.ADDRESS_RULES == ("none", "optional", "required")
    assert packs.CONTACT_RESERVED == {"contact", "address", "phone", "email", "contact_given", "address_given"}
    assert packs.PROBLEMS[-2:] == ("contact_missing", "contact_in_input")


# -- ready, and each problem alone -------------------------------------------------


def test_the_three_packs_written_right_are_ready():
    results = packs.judge(read(READY))
    assert [(r.pack, r.ready, r.problems) for r in results] == [
        ("catalog", True, ()), ("orders", True, ()), ("refunds", True, ())]


def _drop(name):
    def change(data):
        del data["capabilities"][INDEX[name]]
    return change


def _add(*capabilities):
    def change(data):
        data["capabilities"].extend(capabilities)
    return change


ONE_PROBLEM = [
    ("a role missing", _drop("shop_item"), "catalog", Problem("role_missing", "catalog.item", "")),
    ("a role twice", _add(capability("shop_browse_too", "catalog.browse",
                                     input_schema=schema({"category": TEXT, "page": PAGE}))),
     "catalog", Problem("role_twice", "catalog.browse", "shop_browse_too")),
    ("a wrong level", of("shop_order")({"risk": "write_low"}), "orders",
     Problem("wrong_level", "orders.status", "shop_order")),
    ("a read refund request", of("shop_refund")({"risk": "read"}), "refunds",
     Problem("wrong_level", "refunds.request", "shop_refund")),
    ("a customer not needed", of("shop_orders")({"requires_customer": False}), "orders",
     Problem("wrong_customer", "orders.list", "shop_orders")),
    ("a customer needed", of("shop_item")({"requires_customer": True}), "catalog",
     Problem("wrong_customer", "catalog.item", "shop_item")),
    ("a needed input missing", of("shop_order")({"input_schema": schema({"order_no": TEXT})}), "orders",
     Problem("input_missing", "orders.status", "shop_order")),
    ("an optional input missing", of("shop_browse")({"input_schema": schema({"page": PAGE})}), "catalog",
     Problem("input_missing", "catalog.browse", "shop_browse")),
    ("an input of the wrong type", of("shop_item")({"input_schema": schema({"item": PAGE}, ["item"])}),
     "catalog", Problem("input_missing", "catalog.item", "shop_item")),
    ("a page as a number", of("shop_orders")({"input_schema": schema({"page": {"type": "number"}})}), "orders",
     Problem("input_missing", "orders.list", "shop_orders")),
    ("an optional input required", of("shop_search")({
        "input_schema": schema({"query": TEXT, "page": PAGE}, ["query", "page"])}),
     "catalog", Problem("input_extra", "catalog.search", "shop_search")),
    ("a required input outside the contract", of("shop_item")({
        "input_schema": schema({"item": TEXT, "store": TEXT}, ["item", "store"])}),
     "catalog", Problem("input_extra", "catalog.item", "shop_item")),
    ("lines not a list", of("shop_refund")({"input_schema": schema(
        {"order": TEXT, "lines": TEXT, "reason": TEXT}, ["order"])}),
     "refunds", Problem("input_missing", "refunds.request", "shop_refund")),
    ("lines without a line", of("shop_refund")({"input_schema": schema(
        {"order": TEXT, "lines": {"type": "array", "maxItems": 5, "items": schema({"quantity": PAGE})},
         "reason": TEXT}, ["order"])}),
     "refunds", Problem("input_missing", "refunds.request", "shop_refund")),
    ("a quantity as text", of("shop_refund")({"input_schema": schema(
        {"order": TEXT, "lines": lines(TEXT), "reason": TEXT}, ["order"])}),
     "refunds", Problem("input_missing", "refunds.request", "shop_refund")),
    ("lines required", of("shop_refund")({"input_schema": schema(
        {"order": TEXT, "lines": lines(), "reason": TEXT}, ["order", "lines"])}),
     "refunds", Problem("input_extra", "refunds.request", "shop_refund")),
]


@pytest.mark.parametrize("change, pack, problem", [r[1:] for r in ONE_PROBLEM], ids=[r[0] for r in ONE_PROBLEM])
def test_one_thing_wrong_makes_only_its_pack_not_ready(change, pack, problem):
    results = judged(changed(change))
    assert list(results) == ["catalog", "orders", "refunds"]
    assert results[pack].ready is False
    assert results[pack].problems == (problem,)
    assert all(result.ready for other, result in results.items() if other != pack)


def test_a_pack_not_ready_does_not_refuse_the_manifest():
    result = read(changed(_drop("shop_item")))
    assert [c.name for c in result.capabilities] == [c["name"] for c in READY["capabilities"]
                                                     if c["name"] != "shop_item"]


def test_a_second_holder_is_told_once_and_nothing_else_of_that_role_is_looked_at():
    third = capability("shop_browse_three", "catalog.browse", "write_low", True)
    data = changed(_add(capability("shop_browse_too", "catalog.browse", "write_low"), third))
    assert problems(data)["catalog"] == [Problem("role_twice", "catalog.browse", "shop_browse_too")]


def test_two_inputs_missing_are_one_problem():
    data = changed(of("shop_search")({"input_schema": schema({})}))
    assert problems(data)["catalog"] == [Problem("input_missing", "catalog.search", "shop_search")]


def test_problems_follow_the_table_role_by_role_and_code_by_code():
    def change(data):
        of("shop_refund")({"risk": "read", "requires_customer": False,
                           "input_schema": schema({"note": TEXT}, ["note"])})(data)
        _drop("shop_refund_status")(data)
        of("shop_browse")({"risk": "write_low"})(data)
        _drop("shop_search")(data)
    found = problems(changed(change))
    assert found["catalog"] == [Problem("wrong_level", "catalog.browse", "shop_browse"),
                                Problem("role_missing", "catalog.search", "")]
    assert found["refunds"] == [
        Problem("wrong_level", "refunds.request", "shop_refund"),
        Problem("wrong_customer", "refunds.request", "shop_refund"),
        Problem("input_missing", "refunds.request", "shop_refund"),
        Problem("input_extra", "refunds.request", "shop_refund"),
        Problem("role_missing", "refunds.status", ""),
    ]
    assert found["orders"] == []


# -- what is still ready -----------------------------------------------------------


READY_STILL = [
    ("an optional input more", of("shop_item")({"input_schema": schema({"item": TEXT, "store": TEXT}, ["item"])})),
    ("a needed input not required", of("shop_search")({"input_schema": schema({"query": TEXT, "page": PAGE})})),
    ("a quantity as a number", of("shop_refund")({"input_schema": schema(
        {"order": TEXT, "lines": lines({"type": "number", "minimum": 0}), "reason": TEXT}, ["order"])})),
    ("a line with a field more, required", of("shop_refund")({"input_schema": schema(
        {"order": TEXT, "lines": {"type": "array", "maxItems": 5, "items": schema(
            {"line": TEXT, "quantity": PAGE, "note": TEXT}, ["line", "quantity", "note"])}, "reason": TEXT},
        ["order"])})),
    ("a text input as an enum", of("shop_item")({"input_schema": schema(
        {"item": {"enum": ["a", "b"]}}, ["item"])})),
    ("a tightenable write_low elsewhere", _add(capability("shop_note", None, "write_low", True, confirmable=True))),
    ("a capability with no role", _add(capability("shop_special", None))),
]


@pytest.mark.parametrize("change", [r[1] for r in READY_STILL], ids=[r[0] for r in READY_STILL])
def test_still_ready(change):
    assert problems(changed(change)) == READY_PROBLEMS


# -- which packs are judged --------------------------------------------------------


def test_a_role_whose_pack_is_not_declared_is_judged_all_the_same():
    data = changed(lambda data: data.update(packs=[]))
    assert problems(data) == READY_PROBLEMS
    data = changed(lambda data: (data.update(packs=["catalog"]), _drop("shop_order")(data)))
    assert problems(data)["orders"] == [Problem("role_missing", "orders.status", "")]


def test_a_declared_pack_with_no_roles_is_judged_and_others_do_not_show():
    data = {**READY, "packs": ["orders"], "capabilities": READY["capabilities"][:1]}
    assert problems(data) == {"orders": [Problem("role_missing", "orders.list", ""),
                                         Problem("role_missing", "orders.status", "")]}


def test_unknown_packs_and_roles_are_as_not_written():
    def change(data):
        data["packs"] = ["booking", "booking", "loyalty"]
        data["capabilities"] = READY["capabilities"][:1] + [capability("shop_list", "catalog.list"),
                                                            capability("shop_book", "booking.slots")]
    result = read(changed(change))
    assert result.packs == ()
    assert [c.role for c in result.capabilities] == [None, None, None]
    assert packs.judge(result) == ()


def test_packs_and_role_of_the_wrong_type_are_as_not_written():
    def change(data):
        data["packs"] = "catalog"
        data["capabilities"][INDEX["shop_order"]]["role"] = ["orders.status"]
    result = read(changed(change))
    assert result.ignored == ("packs", f"capabilities[{INDEX['shop_order']}].role")
    assert "orders.status" not in repr(result.ignored)
    found = {r.pack: list(r.problems) for r in packs.judge(result)}
    assert found["orders"] == [Problem("role_missing", "orders.status", "")]
    assert found["catalog"] == [] and found["refunds"] == []


def test_a_manifest_without_packs_or_roles_judges_no_pack():
    data = {"contract_version": "1.1", "system": {"kind": "shop", "name": "Shop"},
            "capabilities": [capability("shop_search", None)]}
    assert packs.judge(read(data)) == ()


# -- a verifying capability takes no role ------------------------------------------


def test_a_verifier_does_not_fill_a_role():
    def change(data):
        _drop("shop_item")(data)
        data["capabilities"][INDEX["shop_verify"]]["role"] = "catalog.item"
    result = read(changed(change))
    assert result.capabilities[0].role == "catalog.item"
    assert problems(changed(change))["catalog"] == [Problem("role_missing", "catalog.item", "")]


def test_a_verifier_is_no_second_holder():
    data = changed(lambda data: data["capabilities"][INDEX["shop_verify"]].update(role="catalog.item"))
    assert problems(data) == READY_PROBLEMS


def test_a_verifier_brings_in_no_pack():
    data = {**READY, "packs": [], "capabilities": [{**READY["capabilities"][0], "role": "catalog.item"}]}
    assert packs.judge(read(data)) == ()


# -- the delivery and ordering packs (DESIGN_MORE_PACKS.md 12.4, CHAT-TASK-210) -----


def changed_all(change):
    data = copy.deepcopy(READY_ALL)
    change(data)
    return data


def of_all(name):
    """A change to one capability of READY_ALL, by its name."""
    def change(fields):
        def apply(data):
            data["capabilities"][INDEX_ALL[name]].update(fields)
        return apply
    return change


def _drop_all(name):
    def change(data):
        del data["capabilities"][INDEX_ALL[name]]
    return change


def delivery_inputs(**fields):
    """shop_delivery's inputs, with `fields` in place of its own; one given as None is left out."""
    given = {"state": STATE, "postcode": TEXT, "country": COUNTRY, "lines": items(), **fields}
    return {key: value for key, value in given.items() if value is not None}


def _delivery(required=(), **fields):
    return of_all("shop_delivery")({"input_schema": schema(delivery_inputs(**fields), required)})


def _ordering(lines, required=("lines",), **more):
    return of_all("shop_cart")({"input_schema": schema({"lines": lines, **more}, required)})


def test_the_five_packs_written_right_are_ready_in_the_designs_order():
    results = packs.judge(read(READY_ALL))
    assert [(r.pack, r.ready, r.problems) for r in results] == [
        ("catalog", True, ()), ("orders", True, ()), ("refunds", True, ()), ("delivery", True, ()),
        ("ordering", True, ())]


ONE_PROBLEM_1_3 = [
    ("no delivery quote", _drop_all("shop_delivery"), "delivery", Problem("role_missing", "delivery.quote", "")),
    ("no cart link", _drop_all("shop_cart"), "ordering", Problem("role_missing", "ordering.link", "")),
    ("a cart link twice", _add(capability("shop_cart_too", "ordering.link", input_schema=ORDERING["input_schema"])),
     "ordering", Problem("role_twice", "ordering.link", "shop_cart_too")),
    ("a delivery quote that writes", of_all("shop_delivery")({"risk": "write_low"}), "delivery",
     Problem("wrong_level", "delivery.quote", "shop_delivery")),
    ("a cart link that writes", of_all("shop_cart")({"risk": "write_confirm"}), "ordering",
     Problem("wrong_level", "ordering.link", "shop_cart")),
    ("a delivery quote needing a customer", of_all("shop_delivery")({"requires_customer": True}), "delivery",
     Problem("wrong_customer", "delivery.quote", "shop_delivery")),
    ("a cart link needing a customer", of_all("shop_cart")({"requires_customer": True}), "ordering",
     Problem("wrong_customer", "ordering.link", "shop_cart")),
    # delivery.quote's inputs
    ("no state", _delivery(state=None), "delivery", Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("no postcode", _delivery(postcode=None), "delivery",
     Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("a state as a number", _delivery(state=PAGE), "delivery",
     Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("the state required", _delivery(["state"]), "delivery",
     Problem("input_extra", "delivery.quote", "shop_delivery")),
    ("the postcode required", _delivery(["postcode"]), "delivery",
     Problem("input_extra", "delivery.quote", "shop_delivery")),
    ("a country as a number", _delivery(country=PAGE), "delivery",
     Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("the country required", _delivery(["country"]), "delivery",
     Problem("input_extra", "delivery.quote", "shop_delivery")),
    ("delivery lines as text", _delivery(lines=TEXT), "delivery",
     Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("delivery lines as a refund's", _delivery(lines=lines()), "delivery",
     Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("delivery lines without a variant", _delivery(lines=items(drop=("variant",))), "delivery",
     Problem("input_missing", "delivery.quote", "shop_delivery")),
    ("delivery lines required", _delivery(["lines"]), "delivery",
     Problem("input_extra", "delivery.quote", "shop_delivery")),
    ("a delivery line's variant required", _delivery(lines=items(("item", "quantity", "variant"))), "delivery",
     Problem("input_extra", "delivery.quote", "shop_delivery")),
    ("a delivery input outside the contract required", _delivery(["address"], address=TEXT), "delivery",
     Problem("input_extra", "delivery.quote", "shop_delivery")),
    # ordering.link's inputs
    ("no lines", of_all("shop_cart")({"input_schema": schema({"items": items()})}), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("cart lines without an item", _ordering(items(("quantity",), drop=("item",))), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("cart lines without a quantity", _ordering(items(("item",), drop=("quantity",))), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("cart lines without a variant", _ordering(items(drop=("variant",))), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("an item as a number", _ordering(items(item=PAGE)), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("a quantity as a number", _ordering(items(quantity={"type": "number", "minimum": 1})), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("a variant as a number", _ordering(items(variant=PAGE)), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("cart lines as a refund's", _ordering(lines()), "ordering",
     Problem("input_missing", "ordering.link", "shop_cart")),
    ("cart lines as text", _ordering(TEXT), "ordering", Problem("input_missing", "ordering.link", "shop_cart")),
    ("a cart line's variant required", _ordering(items(("item", "quantity", "variant"))), "ordering",
     Problem("input_extra", "ordering.link", "shop_cart")),
    ("a cart line's field more required", _ordering(items(("item", "quantity", "note"), note=TEXT)), "ordering",
     Problem("input_extra", "ordering.link", "shop_cart")),
    ("a cart input outside the contract required", _ordering(items(), ("lines", "coupon"), coupon=TEXT),
     "ordering", Problem("input_extra", "ordering.link", "shop_cart")),
]


@pytest.mark.parametrize("change, pack, problem", [r[1:] for r in ONE_PROBLEM_1_3],
                         ids=[r[0] for r in ONE_PROBLEM_1_3])
def test_one_thing_wrong_in_the_new_packs_makes_only_its_pack_not_ready(change, pack, problem):
    results = judged(changed_all(change))
    assert list(results) == ["catalog", "orders", "refunds", "delivery", "ordering"]
    assert results[pack].ready is False
    assert results[pack].problems == (problem,)
    assert all(result.ready for other, result in results.items() if other != pack)


def test_a_cart_link_with_every_problem_tells_them_in_order():
    data = changed_all(of_all("shop_cart")({"risk": "write_low", "requires_customer": True, "input_schema": schema(
        {"lines": items(drop=("variant",)), "coupon": TEXT}, ["lines", "coupon"])}))
    assert problems(data)["ordering"] == [
        Problem("wrong_level", "ordering.link", "shop_cart"),
        Problem("wrong_customer", "ordering.link", "shop_cart"),
        Problem("input_missing", "ordering.link", "shop_cart"),
        Problem("input_extra", "ordering.link", "shop_cart"),
    ]


READY_STILL_1_3 = [
    ("no country", _delivery(country=None)),
    ("no delivery lines", _delivery(lines=None)),
    ("neither country nor lines", _delivery(country=None, lines=None)),
    ("a state as an enum", _delivery(state={"enum": ["MY-01", "MY-07"]})),
    ("delivery lines' item and quantity not required", _delivery(lines=items(()))),
    ("a delivery input more", _delivery(note=TEXT)),
    ("cart lines not required", _ordering(items(), ())),
    ("cart lines' item and quantity not required", _ordering(items(()))),
    ("only a cart line's item required", _ordering(items(("item",)))),
    ("a cart line's field more, not required", _ordering(items(note=TEXT))),
    ("a cart input more", _ordering(items(), note=TEXT)),
]


@pytest.mark.parametrize("change", [r[1] for r in READY_STILL_1_3], ids=[r[0] for r in READY_STILL_1_3])
def test_the_new_packs_still_ready(change):
    assert all(result.ready for result in judged(changed_all(change)).values())


@pytest.mark.parametrize("change, pack, problem", [r[1:] for r in ONE_PROBLEM], ids=[r[0] for r in ONE_PROBLEM])
def test_the_three_packs_are_judged_as_before_beside_the_new_ones(change, pack, problem):
    before, after = judged(changed(change)), judged(changed_all(change))
    assert {name: after[name] for name in before} == before
    assert after["delivery"].ready and after["ordering"].ready


def test_the_three_packs_keep_their_definitions_beside_the_new_ones():
    for pack in ("catalog", "orders", "refunds"):
        assert definition(READY_ALL, pack) == definition(READY, pack)


def test_the_new_packs_definitions_are_their_roles_as_written():
    holders = (("delivery", "delivery.quote", "shop_delivery"), ("ordering", "ordering.link", "shop_cart"))
    for pack, role, name in holders:
        written = as_written(READY_ALL)[name]
        fields = [{"role": role, "name": name, **{key: written[key] for key in packs.DEFINITION_FIELDS}}]
        encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert definition(READY_ALL, pack) == hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def test_the_new_roles_are_kept_and_judged_when_their_packs_are_not_declared():
    data = {**READY_1_4, "packs": []}
    result = read(data)
    assert [c.role for c in result.capabilities][-5:-3] == ["delivery.quote", "ordering.link"]
    assert [r.pack for r in packs.judge(result)] == list(packs.PACKS)


# -- the enquiry, quotes and service packs (DESIGN_CONTACT_FORM.md 12.6, CHAT-TASK-233) --


def changed_1_4(change):
    data = copy.deepcopy(READY_1_4)
    change(data)
    return data


def of_1_4(name):
    """A change to one capability of READY_1_4, by its name."""
    def change(fields):
        def apply(data):
            data["capabilities"][INDEX_1_4[name]].update(fields)
        return apply
    return change


def _drop_1_4(name, field=None):
    """One capability of READY_1_4 left out, or with `field` only left out of it."""
    def change(data):
        if field is None:
            del data["capabilities"][INDEX_1_4[name]]
        else:
            data["capabilities"][INDEX_1_4[name]].pop(field)
    return change


def _contact_inputs(name, required=("topic", "details"), **fields):
    return of_1_4(name)({"input_schema": schema(contact_inputs(name == "shop_repair", **fields), list(required))})


def test_the_eight_packs_written_right_are_ready_in_the_designs_order():
    results = packs.judge(read(READY_1_4))
    assert [(r.pack, r.ready, r.problems) for r in results] == [(pack, True, ()) for pack in packs.PACKS]
    assert [c.address_rule for c in read(READY_1_4).capabilities][-3:] == ["none", "optional", "required"]


ONE_PROBLEM_1_4 = [
    ("no enquiry", _drop_1_4("shop_enquiry"), "enquiry", Problem("role_missing", "enquiry.submit", "")),
    ("no quote request", _drop_1_4("shop_quote"), "quotes", Problem("role_missing", "quotes.request", "")),
    ("no repair report", _drop_1_4("shop_repair"), "service", Problem("role_missing", "service.report", "")),
    ("a quote request twice", _add(capability("shop_quote_too", "quotes.request", "write_low",
                                              contact={"address": "none"}, input_schema=QUOTES["input_schema"])),
     "quotes", Problem("role_twice", "quotes.request", "shop_quote_too")),
    ("an enquiry that reads", of_1_4("shop_enquiry")({"risk": "read"}), "enquiry",
     Problem("wrong_level", "enquiry.submit", "shop_enquiry")),
    ("a repair report to be confirmed", of_1_4("shop_repair")({"risk": "write_confirm"}), "service",
     Problem("wrong_level", "service.report", "shop_repair")),
    ("a quote request needing a customer", of_1_4("shop_quote")({"requires_customer": True}), "quotes",
     Problem("wrong_customer", "quotes.request", "shop_quote")),
    # the inputs
    ("no topic", _contact_inputs("shop_enquiry", ("details",), topic=None), "enquiry",
     Problem("input_missing", "enquiry.submit", "shop_enquiry")),
    ("no details", _contact_inputs("shop_repair", ("topic",), details=None), "service",
     Problem("input_missing", "service.report", "shop_repair")),
    ("a topic as a number", _contact_inputs("shop_quote", topic=PAGE), "quotes",
     Problem("input_missing", "quotes.request", "shop_quote")),
    ("details as a number", _contact_inputs("shop_enquiry", details=PAGE), "enquiry",
     Problem("input_missing", "enquiry.submit", "shop_enquiry")),
    ("an area as a number", _contact_inputs("shop_quote", area=PAGE), "quotes",
     Problem("input_missing", "quotes.request", "shop_quote")),
    ("a preferred time as a boolean", _contact_inputs("shop_enquiry", preferred_time={"type": "boolean"}),
     "enquiry", Problem("input_missing", "enquiry.submit", "shop_enquiry")),
    ("a reference as a number", _contact_inputs("shop_repair", reference=PAGE), "service",
     Problem("input_missing", "service.report", "shop_repair")),
    ("the area required", _contact_inputs("shop_enquiry", ("topic", "details", "area")), "enquiry",
     Problem("input_extra", "enquiry.submit", "shop_enquiry")),
    ("the preferred time required", _contact_inputs("shop_quote", ("topic", "details", "preferred_time")),
     "quotes", Problem("input_extra", "quotes.request", "shop_quote")),
    ("the reference required", _contact_inputs("shop_repair", ("topic", "details", "reference")), "service",
     Problem("input_extra", "service.report", "shop_repair")),
    ("an input outside the contract required", _contact_inputs("shop_quote", ("topic", "details", "budget"),
                                                               budget=TEXT),
     "quotes", Problem("input_extra", "quotes.request", "shop_quote")),
    # contact
    ("no contact", _drop_1_4("shop_enquiry", "contact"), "enquiry",
     Problem("contact_missing", "enquiry.submit", "shop_enquiry")),
    ("a contact as text", of_1_4("shop_quote")({"contact": "none"}), "quotes",
     Problem("contact_missing", "quotes.request", "shop_quote")),
    ("a contact as a list", of_1_4("shop_repair")({"contact": [{"address": "required"}]}), "service",
     Problem("contact_missing", "service.report", "shop_repair")),
    ("a contact with no address", of_1_4("shop_enquiry")({"contact": {}}), "enquiry",
     Problem("contact_missing", "enquiry.submit", "shop_enquiry")),
    ("an address not known", of_1_4("shop_quote")({"contact": {"address": "sometimes"}}), "quotes",
     Problem("contact_missing", "quotes.request", "shop_quote")),
    ("an address in capitals", of_1_4("shop_quote")({"contact": {"address": "NONE"}}), "quotes",
     Problem("contact_missing", "quotes.request", "shop_quote")),
    ("an address of null", of_1_4("shop_repair")({"contact": {"address": None}}), "service",
     Problem("contact_missing", "service.report", "shop_repair")),
    ("an address as a boolean", of_1_4("shop_repair")({"contact": {"address": True}}), "service",
     Problem("contact_missing", "service.report", "shop_repair")),
    ("an address as a list", of_1_4("shop_enquiry")({"contact": {"address": ["none"]}}), "enquiry",
     Problem("contact_missing", "enquiry.submit", "shop_enquiry")),
    # a reserved name in the inputs, in any case and at any depth
    *[(f"an input named {name}", _contact_inputs("shop_enquiry", **{name: TEXT}), "enquiry",
       Problem("contact_in_input", "enquiry.submit", "shop_enquiry"))
      for name in ("contact", "address", "phone", "email", "contact_given", "address_given")],
    ("an input named Phone", _contact_inputs("shop_quote", Phone=TEXT), "quotes",
     Problem("contact_in_input", "quotes.request", "shop_quote")),
    ("an input named EMAIL inside a list", _contact_inputs("shop_repair", people={
        "type": "array", "maxItems": 3, "items": schema({"EMAIL": TEXT})}),
     "service", Problem("contact_in_input", "service.report", "shop_repair")),
    ("a contact flag as a boolean", _contact_inputs("shop_quote", Contact_Given={"type": "boolean"}), "quotes",
     Problem("contact_in_input", "quotes.request", "shop_quote")),
]


@pytest.mark.parametrize("change, pack, problem", [r[1:] for r in ONE_PROBLEM_1_4],
                         ids=[r[0] for r in ONE_PROBLEM_1_4])
def test_one_thing_wrong_in_the_contact_packs_makes_only_its_pack_not_ready(change, pack, problem):
    data = changed_1_4(change)
    results = judged(data)
    assert list(results) == list(packs.PACKS)
    assert results[pack].ready is False
    assert results[pack].problems == (problem,)
    assert all(result.ready for other, result in results.items() if other != pack)
    # The manifest is taken all the same.
    assert [c.name for c in read(data).capabilities] == [c["name"] for c in data["capabilities"]]


def test_a_contact_role_with_every_problem_tells_them_in_order():
    data = changed_1_4(of_1_4("shop_repair")({
        "risk": "read", "requires_customer": True, "contact": {"address": "maybe"},
        "input_schema": schema({"topic": TOPIC, "reference": PAGE, "phone": TEXT, "note": TEXT},
                               ["topic", "note"])}))
    assert problems(data)["service"] == [
        Problem("wrong_level", "service.report", "shop_repair"),
        Problem("wrong_customer", "service.report", "shop_repair"),
        Problem("input_missing", "service.report", "shop_repair"),
        Problem("input_extra", "service.report", "shop_repair"),
        Problem("contact_missing", "service.report", "shop_repair"),
        Problem("contact_in_input", "service.report", "shop_repair"),
    ]


READY_STILL_1_4 = [
    ("no area", _contact_inputs("shop_enquiry", area=None)),
    ("no preferred time", _contact_inputs("shop_quote", preferred_time=None)),
    ("no reference", _contact_inputs("shop_repair", reference=None)),
    ("only topic and details", _contact_inputs("shop_repair", reference=None, area=None, preferred_time=None)),
    ("a reference for an enquiry, not required", _contact_inputs("shop_enquiry", reference=REFERENCE)),
    ("an input more, not required", _contact_inputs("shop_quote", budget=TEXT)),
    ("a topic as an enum", _contact_inputs("shop_enquiry", topic={"enum": ["leak", "roof"]})),
    ("topic and details not required", _contact_inputs("shop_quote", ())),
    ("a contact with a field more", of_1_4("shop_enquiry")({"contact": {"address": "none", "note": 1}})),
    ("an address optional", of_1_4("shop_enquiry")({"contact": {"address": "optional"}})),
    ("an address required", of_1_4("shop_quote")({"contact": {"address": "required"}})),
    ("an address none", of_1_4("shop_repair")({"contact": {"address": "none"}})),
    ("a name holding a reserved one", _contact_inputs("shop_enquiry", phone_model=TEXT, email_topic=TEXT)),
    ("confirmable", of_1_4("shop_quote")({"confirmable": True})),
]


@pytest.mark.parametrize("change", [r[1] for r in READY_STILL_1_4], ids=[r[0] for r in READY_STILL_1_4])
def test_the_contact_packs_still_ready(change):
    assert all(result.ready for result in judged(changed_1_4(change)).values())


def test_contact_is_read_only_for_the_three_roles():
    data = changed_1_4(of_1_4("shop_item")({"contact": {"address": "required"}}))
    result = read(data)
    assert [(c.role, c.address_rule) for c in result.capabilities if c.address_rule is not None] == [
        ("enquiry.submit", "none"), ("quotes.request", "optional"), ("service.report", "required")]
    wrong = read(changed_1_4(of_1_4("shop_enquiry")({"contact": {"address": "sometimes"}})))
    assert wrong.capabilities[INDEX_1_4["shop_enquiry"]].address_rule is None


def _elsewhere(data):
    """Every other role's capability, and one with no role, given a contact and the reserved names as inputs."""
    for written in data["capabilities"]:
        if written.get("role") not in packs.CONTACT_ROLES:
            written["contact"] = {"address": "required"}
    data["capabilities"][INDEX_1_4["shop_item"]]["input_schema"] = schema(
        {"item": TEXT, **{name: TEXT for name in ("contact", "address", "phone", "email")}}, ["item"])
    data["capabilities"][INDEX_1_4["shop_delivery"]]["input_schema"] = schema(
        delivery_inputs(Address=TEXT, contact_given={"type": "boolean"}, address_given={"type": "boolean"}))
    data["capabilities"].append(capability("shop_special", None, "write_low", contact={"address": "optional"},
                                           input_schema=schema({"phone": TEXT, "email": TEXT})))


def test_a_contact_or_the_reserved_names_elsewhere_are_as_not_written():
    data = changed_1_4(_elsewhere)
    result = read(data)
    assert packs.judge(result) == packs.judge(read(READY_1_4))
    assert all(c.address_rule is None for c in result.capabilities if c.role not in packs.CONTACT_ROLES)
    # And the same on 1.3's manifest, without the contact packs.
    bare = copy.deepcopy(READY_ALL)
    for written in bare["capabilities"]:
        written["contact"] = {"address": "sometimes"}
    assert packs.judge(read(bare)) == packs.judge(read(READY_ALL))


def test_a_contact_elsewhere_does_not_change_the_other_packs_definitions():
    data = changed_1_4(_elsewhere)
    same_inputs = changed_1_4(lambda data: (_elsewhere(data), [
        written.pop("contact") for written in data["capabilities"] if written.get("role") not in packs.CONTACT_ROLES]))
    for pack in packs.PACKS:
        assert definition(data, pack) == definition(same_inputs, pack)


@pytest.mark.parametrize("change, pack, problem", [*[r[1:] for r in ONE_PROBLEM], *[r[1:] for r in ONE_PROBLEM_1_3]],
                         ids=[*[r[0] for r in ONE_PROBLEM], *[r[0] + " (1.3)" for r in ONE_PROBLEM_1_3]])
def test_the_five_packs_are_judged_as_before_beside_the_contact_packs(change, pack, problem):
    def beside(data):
        data["capabilities"].extend(copy.deepcopy([ENQUIRY, QUOTES, SERVICE]))
        data["packs"] = [*data["packs"], *CONTACT_PACKS]
    before = list(packs.judge(read(changed_all(change))))
    after = list(packs.judge(read(changed_all(lambda data: (change(data), beside(data))))))
    assert after[:5] == before
    assert [r.pack for r in after[5:]] == list(CONTACT_PACKS) and all(r.ready for r in after[5:])


def test_the_five_packs_keep_their_definitions_beside_the_contact_packs():
    for pack in ("catalog", "orders", "refunds", "delivery", "ordering"):
        assert definition(READY_1_4, pack) == definition(READY_ALL, pack)
    # Still the fingerprint of 13.1, with no contact in it.
    written = as_written(READY_1_4)["shop_cart"]
    fields = [{"role": "ordering.link", "name": "shop_cart", **{key: written[key] for key in packs.DEFINITION_FIELDS}}]
    encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert definition(READY_1_4, "ordering") == hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def test_the_contact_packs_definitions_are_their_roles_as_written_with_contact():
    holders = (("enquiry", "enquiry.submit", "shop_enquiry"), ("quotes", "quotes.request", "shop_quote"),
               ("service", "service.report", "shop_repair"))
    for pack, role, name in holders:
        written = as_written(READY_1_4)[name]
        fields = [{"role": role, "name": name, "contact": written["contact"],
                   **{key: written[key] for key in packs.DEFINITION_FIELDS}}]
        encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert definition(READY_1_4, pack) == hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("name, pack, contact", [
    ("shop_enquiry", "enquiry", {"address": "optional"}),
    ("shop_quote", "quotes", {"address": "none"}),
    ("shop_repair", "service", {"address": "optional"}),
    ("shop_enquiry", "enquiry", {"address": "none", "note": "more"}),
])
def test_a_contact_changed_changes_only_its_packs_definition(name, pack, contact):
    data = changed_1_4(of_1_4(name)({"contact": contact}))
    found = definition(data, pack)
    assert found is not None and found != definition(READY_1_4, pack)
    for other in packs.PACKS:
        if other != pack:
            assert definition(data, other) == definition(READY_1_4, other)


def test_a_contact_packs_definition_stays_for_a_new_description():
    data = changed_1_4(of_1_4("shop_quote")({"description": "Another text.", "title": {"en": "Another"}}))
    assert definition(data, "quotes") == definition(READY_1_4, "quotes")


# -- the definition ----------------------------------------------------------------


def definition(data, pack="catalog"):
    return packs.definition(read(data), as_written(data), pack)


def test_a_ready_pack_has_a_definition_of_64_hexadecimal_digits():
    for pack in packs.PACKS:
        found = definition(READY_1_4, pack)
        assert isinstance(found, str) and len(found) == 64
        assert set(found) <= set("0123456789abcdef")
    assert len({definition(READY_1_4, pack) for pack in packs.PACKS}) == 8


def test_the_definition_is_the_sha256_of_the_roles_as_written_by_role_name():
    written = {c["name"]: c for c in READY["capabilities"]}
    fields = [{"role": role, "name": name, "risk": written[name]["risk"],
               "requires_customer": written[name]["requires_customer"],
               "input_schema": written[name]["input_schema"]}
              for role, name in sorted([("orders.list", "shop_orders"), ("orders.status", "shop_order")])]
    encoded = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert definition(READY, "orders") == hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def test_a_pack_not_ready_or_not_judged_has_no_definition():
    assert definition(changed(_drop("shop_item"))) is None
    assert definition({**READY, "packs": [], "capabilities": READY["capabilities"][:1]}) is None


SAME_DEFINITION = [
    ("a new description", of("shop_item")({"description": "Another text."})),
    ("a new title", of("shop_item")({"title": {"en": "Another", "zh": "另一个"}})),
    ("no title", lambda data: data["capabilities"][INDEX["shop_item"]].pop("title")),
    ("another order", lambda data: data["capabilities"].reverse()),
    ("a field not known", of("shop_item")({"examples": [1, 2]})),
    ("another pack changed", of("shop_order")({"input_schema": schema({"order": TEXT, "note": TEXT}, ["order"])})),
]


@pytest.mark.parametrize("change", [r[1] for r in SAME_DEFINITION], ids=[r[0] for r in SAME_DEFINITION])
def test_the_definition_stays(change):
    assert definition(changed(change)) == definition(READY)


OTHER_DEFINITION = [
    ("a capability renamed", lambda data: data["capabilities"][INDEX["shop_item"]].update(name="shop_product")),
    ("an input more", of("shop_item")({"input_schema": schema({"item": TEXT, "store": TEXT}, ["item"])})),
    ("a longer input", of("shop_item")({"input_schema": schema({"item": {"type": "string", "maxLength": 9}},
                                                               ["item"])})),
    ("an input's description", of("shop_item")({"input_schema": schema(
        {"item": {**TEXT, "description": "The product's ref."}}, ["item"])})),
    ("a needed input no longer required", of("shop_item")({"input_schema": schema({"item": TEXT})})),
]


@pytest.mark.parametrize("change", [r[1] for r in OTHER_DEFINITION], ids=[r[0] for r in OTHER_DEFINITION])
def test_the_definition_changes(change):
    found = definition(changed(change))
    assert found is not None
    assert found != definition(READY)


@pytest.mark.parametrize("fields", [{"risk": "write_low"}, {"requires_customer": True}])
def test_a_new_level_or_customer_changes_the_definition(fields):
    # In the manifest it makes the pack not ready; as written alone, it is in the fingerprint.
    assert definition(changed(of("shop_item")(fields))) is None
    written = as_written(READY)
    written["shop_item"] = {**written["shop_item"], **fields}
    found = packs.definition(read(READY), written, "catalog")
    assert found is not None and found != definition(READY)


def test_a_lone_surrogate_in_a_description_is_replaced_not_raised():
    lone = of("shop_item")({"input_schema": schema({"item": {**TEXT, "description": "a\ud800"}}, ["item"])})
    replaced = of("shop_item")({"input_schema": schema({"item": {**TEXT, "description": "a�"}}, ["item"])})
    assert definition(changed(lone)) == definition(changed(replaced))


# -- whether an acceptance run counts (CHAT-TASK-207) ------------------------------


ADDRESS = "https://shop.example.com"
TENANT_REF = "tenant-apple"
NOW_DEFINITION = "a" * 64


def run(result="passed", base_url=ADDRESS, tenant_ref=TENANT_REF, definition=NOW_DEFINITION):
    return packs.Run(result, base_url, tenant_ref, definition)


def test_the_codes_are_those_of_13_4_in_its_order():
    assert packs.VOID == ("not_run", "address_changed", "tenant_ref_changed", "definition_changed")
    assert packs.UNOPENABLE == ("pack_not_ready", *packs.VOID, "acceptance_failed", "acceptance_unverified",
                                "needs_outside_packs")


VOIDED = [
    ("not run", None, NOW_DEFINITION, "not_run"),
    ("another address", run(base_url="https://new-shop.example.com"), NOW_DEFINITION, "address_changed"),
    ("another tenant_ref", run(tenant_ref="tenant-pear"), NOW_DEFINITION, "tenant_ref_changed"),
    ("another definition", run(definition="b" * 64), NOW_DEFINITION, "definition_changed"),
    # The first that holds is said.
    ("address and tenant_ref", run(base_url="https://x.example.com", tenant_ref="t"), NOW_DEFINITION,
     "address_changed"),
    ("tenant_ref and definition", run(tenant_ref="t", definition="b" * 64), NOW_DEFINITION, "tenant_ref_changed"),
    # A pack not ready has no definition, which is then not compared.
    ("no definition now", run(definition="b" * 64), None, None),
    ("no definition, another address", run(base_url="https://x.example.com"), None, "address_changed"),
    ("counts", run(), NOW_DEFINITION, None),
]


@pytest.mark.parametrize("ran, now, why", [r[1:] for r in VOIDED], ids=[r[0] for r in VOIDED])
def test_a_run_counts_unless_the_first_reason_it_does_not(ran, now, why):
    assert packs.void(ran, ADDRESS, TENANT_REF, now) == why


@pytest.mark.parametrize("result", ["passed", "failed", "unverified"])
def test_whether_a_run_counts_does_not_look_at_its_result(result):
    assert packs.void(run(result), ADDRESS, TENANT_REF, NOW_DEFINITION) is None


UNOPENABLE = [
    ("no role", None, run(), NOW_DEFINITION, ("needs_outside_packs",)),
    ("passed", "catalog.item", run(), NOW_DEFINITION, ()),
    ("failed", "catalog.item", run("failed"), NOW_DEFINITION, ("acceptance_failed",)),
    ("unverified", "catalog.item", run("unverified"), NOW_DEFINITION, ("acceptance_unverified",)),
    ("not run", "catalog.item", None, NOW_DEFINITION, ("not_run",)),
    ("another address, failed", "catalog.item", run("failed", base_url="https://x.example.com"), NOW_DEFINITION,
     ("address_changed",)),
    ("another tenant_ref", "catalog.item", run(tenant_ref="tenant-pear"), NOW_DEFINITION, ("tenant_ref_changed",)),
    ("another definition", "catalog.item", run(definition="b" * 64), NOW_DEFINITION, ("definition_changed",)),
    ("not ready", "catalog.item", run(definition="b" * 64), None, ("pack_not_ready",)),
    ("not ready, failed: the result is not looked at", "catalog.item", run("failed"), None, ("pack_not_ready",)),
    ("not ready, not run", "catalog.item", None, None, ("pack_not_ready", "not_run")),
    ("not ready, another tenant_ref", "catalog.item", run(tenant_ref="t"), None,
     ("pack_not_ready", "tenant_ref_changed")),
]


@pytest.mark.parametrize("role, ran, now, reasons", [r[1:] for r in UNOPENABLE], ids=[r[0] for r in UNOPENABLE])
def test_why_a_capability_cannot_be_opened_now(role, ran, now, reasons):
    assert packs.unopenable(role, ran, ADDRESS, TENANT_REF, now) == reasons


ON_WHATSAPP = [
    ("browse", "catalog.browse", "read", False, None),
    ("search", "catalog.search", "read", False, None),
    ("item", "catalog.item", "read", False, None),
    ("no role", None, "read", False, "not_catalog"),
    ("an order", "orders.status", "read", True, "not_catalog"),
    ("a refund", "refunds.request", "write_confirm", True, "not_catalog"),
    ("a delivery fee", "delivery.quote", "read", False, "not_catalog"),
    ("a cart link", "ordering.link", "read", False, "not_catalog"),
    ("unknown", "catalog.anything", "read", False, "not_catalog"),
    ("a write", "catalog.item", "write_low", False, "writes"),
    ("tightened to be confirmed", "catalog.search", "write_confirm", False, "writes"),
    ("needing a member", "catalog.browse", "read", True, "needs_customer"),
    ("not a boolean", "catalog.browse", "read", None, "needs_customer"),
    # The first that holds is said.
    ("a write needing a member", "catalog.item", "write_low", True, "writes"),
    ("no role, a write needing a member", None, "write_low", True, "not_catalog"),
]


@pytest.mark.parametrize("role, risk, requires, why", [r[1:] for r in ON_WHATSAPP], ids=[r[0] for r in ON_WHATSAPP])
def test_only_the_catalogs_three_roles_read_and_needing_no_member_are_given_on_whatsapp(role, risk, requires, why):
    assert packs.on_whatsapp(role, risk, requires) == why


def test_the_whatsapp_roles_and_reasons_are_14_1s():
    assert packs.ON_WHATSAPP == ("catalog.browse", "catalog.search", "catalog.item")
    assert packs.NOT_ON_WHATSAPP == ("not_catalog", "writes", "needs_customer")
    assert not set(packs.ON_WHATSAPP) & set(packs.NOT_IN_CONVERSATION_YET)


def test_a_run_against_the_definition_of_the_manifest_counts_and_one_changed_since_does_not():
    ran = run(definition=definition(READY))
    assert packs.void(ran, ADDRESS, TENANT_REF, definition(READY)) is None
    other = definition(changed(of("shop_item")({"input_schema": schema({"item": TEXT, "store": TEXT}, ["item"])})))
    assert packs.void(ran, ADDRESS, TENANT_REF, other) == "definition_changed"
