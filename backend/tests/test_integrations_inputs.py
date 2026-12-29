"""A capability's input schema, and checking an input against it (CHAT-TASK-181).

DESIGN_INTEGRATION.md 15.3 and SUPPORT_CONTRACT_V1.md 3 and 4.3. The values put
in the inputs are words that must never come back in a problem.
"""
import copy

import pytest

from app.integrations import inputs
from app.integrations.inputs import Schema


def top(required=(), **properties):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


def element(required=(), **properties):
    raw = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        raw["required"] = list(required)
    return raw


def array(items, **more):
    return {"type": "array", "maxItems": 5, "items": items, **more}


STRING = {"type": "string", "maxLength": 10}
INTEGER = {"type": "integer"}

# Every type the contract allows, and an array of one level of objects.
EVERY_TYPE = top(
    required=["text"],
    text={"type": "string", "minLength": 1, "maxLength": 10, "title": "Text", "description": "Some text."},
    colour={"type": "string", "enum": ["red", "blue"]},
    size={"enum": [1, 2, 3]},
    kind={"enum": ["a", "b"]},
    count={"type": "integer", "minimum": 0, "maximum": 9},
    rank={"type": "integer", "enum": [10, 20]},
    price={"type": "number", "minimum": 0.5, "maximum": 99},
    gift={"type": "boolean"},
    tags=array(STRING, minItems=1),
    lines=array(element(sku=STRING, quantity={"type": "integer", "minimum": 1}, gift={"type": "boolean"},
                        colour={"enum": ["red"]}, price={"type": "number"}),
                maxItems=20),
)


def parse(raw):
    return inputs.parse_schema(raw)


# -- reading a schema --------------------------------------------------------------


def test_every_type_the_contract_allows_is_taken():
    schema = parse(EVERY_TYPE)
    assert isinstance(schema, Schema)
    fields = dict(schema.properties)
    assert schema.required == ("text",)
    assert fields["text"] == Schema(type="string", min_length=1, max_length=10)
    assert fields["colour"] == Schema(type="string", enum=("red", "blue"))
    assert fields["size"] == Schema(type="integer", enum=(1, 2, 3))
    assert fields["kind"] == Schema(type="string", enum=("a", "b"))
    assert fields["count"] == Schema(type="integer", minimum=0, maximum=9)
    assert fields["rank"] == Schema(type="integer", enum=(10, 20))
    assert fields["price"] == Schema(type="number", minimum=0.5, maximum=99)
    assert fields["gift"] == Schema(type="boolean")
    assert fields["tags"] == Schema(type="array", min_items=1, max_items=5,
                                    items=Schema(type="string", max_length=10))
    lines = fields["lines"]
    assert (lines.type, lines.max_items, lines.items.type) == ("array", 20, "object")
    assert [name for name, _ in lines.items.properties] == ["sku", "quantity", "gift", "colour", "price"]


def test_an_empty_object_and_no_required_are_taken():
    assert parse({"type": "object", "properties": {}, "additionalProperties": False}) == Schema(type="object")


def test_names_of_64_characters_and_with_underscores_are_taken():
    assert isinstance(parse(top(**{"_a" + "b" * 62: STRING, "A_1": STRING})), Schema)


def test_an_enum_of_50_is_taken():
    assert isinstance(parse(top(e={"enum": list(range(50))})), Schema)


def test_equal_bounds_are_taken():
    assert isinstance(parse(top(s={"type": "string", "minLength": 3, "maxLength": 3},
                                n={"type": "number", "minimum": 1, "maximum": 1.0})), Schema)


def _with(path, value):
    """EVERY_TYPE with one key set (or, for a None value, removed) on the way down `path`."""
    raw = copy.deepcopy(EVERY_TYPE)
    node = raw
    for key in path[:-1]:
        node = node[key]
    if value is None:
        del node[path[-1]]
    else:
        node[path[-1]] = value
    return raw


P = "properties"
LINE = (P, "lines", "items", P)

OUTSIDE = [
    ("not an object", ["type", "object"]),
    ("the top not an object type", {"type": "string", "maxLength": 3}),
    ("the top an array", array(STRING)),
    ("no type at the top", _with(("type",), None)),
    ("no properties", _with((P,), None)),
    ("properties not an object", _with((P,), [])),
    ("no additionalProperties", _with(("additionalProperties",), None)),
    ("additionalProperties true", _with(("additionalProperties",), True)),
    ("additionalProperties 0", _with(("additionalProperties",), 0)),
    ("additionalProperties a schema", _with(("additionalProperties",), STRING)),
    ("an element without additionalProperties", _with(LINE[:-1] + ("additionalProperties",), None)),
    ("an element without properties", _with(LINE, None)),
    ("an object as a property", _with((P, "obj"), element(a=STRING))),
    ("an object in an element", _with(LINE + ("deeper",), element(a=STRING))),
    ("an array in an element", _with(LINE + ("deeper",), array(STRING))),
    ("an array of arrays", _with((P, "grid"), array(array(STRING)))),
    ("a $ref", _with((P, "ref"), {"$ref": "#/definitions/x"})),
    ("a $ref beside a type", _with((P, "text", "$ref"), "#/x")),
    ("$defs at the top", _with(("$defs",), {})),
    ("a pattern", _with((P, "text", "pattern"), "^a")),
    ("a format", _with((P, "text", "format"), "email")),
    ("a default", _with((P, "gift", "default"), True)),
    ("a keyword more in an element", _with(LINE + ("sku", "pattern"), "^a")),
    ("a string with neither length nor enum", _with((P, "text", "maxLength"), None)),
    ("only a minLength", _with((P, "text"), {"type": "string", "minLength": 1})),
    ("an array without maxItems", _with((P, "tags", "maxItems"), None)),
    ("an array without items", _with((P, "tags", "items"), None)),
    ("an element without a type", _with((P, "tags", "items"), {"maxLength": 3})),
    ("a property without a type", _with((P, "text", "type"), None)),
    ("an unknown type", _with((P, "text", "type"), "text")),
    ("null as a type", _with((P, "text", "type"), "null")),
    ("a list of types", _with((P, "text", "type"), ["string", "null"])),
    ("maxLength on an integer", _with((P, "count", "maxLength"), 3)),
    ("minimum on a string", _with((P, "text", "minimum"), 0)),
    ("maxItems on a string", _with((P, "text", "maxItems"), 3)),
    ("enum on a number", _with((P, "price", "enum"), [1, 2])),
    ("enum on a boolean", _with((P, "gift", "enum"), [1])),
    ("items on an integer", _with((P, "count", "items"), STRING)),
    ("properties on a string", _with((P, "text", P), {})),
    ("required on an array", _with((P, "tags", "required"), [])),
    ("minLength above maxLength", _with((P, "text", "minLength"), 11)),
    ("minimum above maximum", _with((P, "count", "minimum"), 10)),
    ("minItems above maxItems", _with((P, "tags", "minItems"), 6)),
    ("a negative maxLength", _with((P, "text", "maxLength"), -1)),
    ("a fractional maxLength", _with((P, "text", "maxLength"), 3.0)),
    ("a boolean maxItems", _with((P, "tags", "maxItems"), True)),
    ("a null maximum", _with((P, "count"), {"type": "integer", "maximum": None})),
    ("an integer with a fractional minimum", _with((P, "count", "minimum"), 0.5)),
    ("an integer with a boolean maximum", _with((P, "count", "maximum"), True)),
    ("a number with a textual minimum", _with((P, "price", "minimum"), "0")),
    ("a number with an infinite maximum", _with((P, "price", "maximum"), float("inf"))),
    ("an empty enum", _with((P, "colour", "enum"), [])),
    ("an enum of 51", _with((P, "size", "enum"), list(range(51)))),
    ("an enum mixing text and integers", _with((P, "size", "enum"), [1, "2"])),
    ("an enum of numbers", _with((P, "size", "enum"), [1.5, 2.5])),
    ("an enum of booleans", _with((P, "size", "enum"), [True, False])),
    ("an enum twice the same", _with((P, "colour", "enum"), ["red", "red"])),
    ("an enum not a list", _with((P, "colour", "enum"), "red")),
    ("a text enum on an integer", _with((P, "rank", "enum"), ["a"])),
    ("an integer enum on a string", _with((P, "colour", "enum"), [1])),
    ("required twice the same", _with(("required",), ["text", "text"])),
    ("required not in properties", _with(("required",), ["text", "other"])),
    ("required not a list", _with(("required",), "text")),
    ("required not text", _with(("required",), [1])),
    ("a name starting with a digit", _with((P, "1st"), STRING)),
    ("a name with a hyphen", _with((P, "first-name"), STRING)),
    ("an empty name", _with((P, ""), STRING)),
    ("a name of 65 characters", _with((P, "a" * 65), STRING)),
    ("a name not in ASCII", _with((P, "名字"), STRING)),
    ("a title not text", _with((P, "text", "title"), 3)),
    ("a description not text", _with(("description",), {"en": "x"})),
    ("a property not an object", _with((P, "text"), "string")),
]


@pytest.mark.parametrize("raw", [r[1] for r in OUTSIDE], ids=[r[0] for r in OUTSIDE])
def test_what_is_outside_the_subset_is_refused(raw):
    assert parse(raw) == "input_schema"


@pytest.mark.parametrize("name", sorted(inputs.RESERVED_NAMES))
def test_each_reserved_name_is_refused(name):
    assert parse(top(**{name: STRING})) == "reserved_field"


@pytest.mark.parametrize("raw", [
    top(Customer_ID=STRING),
    top(TENANT=STRING),
    top(lines=array(element(Subject=STRING))),
    top(lines=array(element(sku=STRING, invocation_ID=INTEGER))),
], ids=["top, mixed case", "top, capitals", "element, mixed case", "element beside another"])
def test_a_reserved_name_is_refused_at_every_level_in_any_case(raw):
    assert parse(raw) == "reserved_field"


@pytest.mark.parametrize("raw", [
    {**top(member_id=STRING), "$ref": "#/x"},
    top(member_id={"type": "string"}),
    top(member_id=STRING, other={"type": "object", "properties": {}, "additionalProperties": True}),
    top(lines=array(element(deeper=element(user_id=STRING)))),
    {"type": "string", "properties": {"tenant": STRING}},
], ids=["beside a $ref", "on a string without a length", "beside another error", "too deep",
        "on a top that is not an object"])
def test_a_reserved_name_with_another_error_is_reported_as_reserved(raw):
    assert parse(raw) == "reserved_field"


def test_a_reserved_word_that_is_not_a_property_name_is_not_reserved():
    raw = top(kind={"enum": ["customer", "tenant"]}, note={**STRING, "title": "subject"})
    assert isinstance(parse(raw), Schema)


def test_a_very_deep_schema_is_refused_without_raising():
    raw = STRING
    for _ in range(100_000):
        raw = {"type": "object", "properties": {"a": raw}, "additionalProperties": False}
    assert parse(raw) == "input_schema"
    raw = STRING
    for _ in range(100_000):
        raw = array(raw)
    assert parse(top(a=raw)) == "input_schema"


# -- checking an input -------------------------------------------------------------

REFUND = parse(top(
    required=["order_no", "items"],
    order_no={"type": "string", "maxLength": 12},
    items=array(element(required=["order_item_id", "quantity"],
                        order_item_id={"type": "string", "maxLength": 8},
                        quantity={"type": "integer", "minimum": 1, "maximum": 9}),
                maxItems=3),
    reason={"type": "string", "minLength": 2, "maxLength": 20},
    colour={"type": "string", "enum": ["red", "blue"]},
    weight={"type": "number", "minimum": 0.5, "maximum": 10},
    gift={"type": "boolean"},
))
GOOD = {"order_no": "AS-2026-0007", "items": [{"order_item_id": "OI-77", "quantity": 2}]}


def check(**changes):
    value = copy.deepcopy(GOOD)
    for key, new in changes.items():
        if new is None:
            del value[key]
        else:
            value[key] = new
    return inputs.check_input(REFUND, value)


def test_a_good_input_has_no_problems():
    assert inputs.check_input(REFUND, GOOD) == []
    full = {**GOOD, "reason": "说" * 20, "colour": "red", "weight": 10, "gift": False}
    assert inputs.check_input(REFUND, full) == []
    assert inputs.check_input(REFUND, {**GOOD, "weight": 0.5}) == []


@pytest.mark.parametrize("changes, problem", [
    ({"order_no": None}, "input.order_no: is required"),
    ({"surprise": "secret-word"}, "input: has fields that are not allowed"),
    ({"order_no": 7}, "input.order_no: is not a string"),
    ({"order_no": "secret-word-x"}, "input.order_no: is longer than 12 characters"),
    ({"reason": "s"}, "input.reason: is shorter than 2 characters"),
    ({"reason": "说" * 21}, "input.reason: is longer than 20 characters"),
    ({"items": [{"order_item_id": "a", "quantity": 1}] * 4}, "input.items: has more than 3 items"),
    ({"items": "secret-word"}, "input.items: is not an array"),
    ({"items": [{"order_item_id": "a", "quantity": 10}]}, "input.items[0].quantity: is more than 9"),
    ({"items": [{"order_item_id": "a", "quantity": 0}]}, "input.items[0].quantity: is less than 1"),
    ({"weight": 0.4}, "input.weight: is less than 0.5"),
    ({"weight": 11}, "input.weight: is more than 10"),
    ({"weight": "1"}, "input.weight: is not a number"),
    ({"weight": True}, "input.weight: is not a number"),
    ({"weight": float("nan")}, "input.weight: is not a finite number"),
    ({"weight": float("inf")}, "input.weight: is not a finite number"),
    ({"colour": "secret-word"}, "input.colour: is not one of the allowed values"),
    ({"gift": 1}, "input.gift: is not a boolean"),
    ({"items": [{"order_item_id": "a", "quantity": True}]}, "input.items[0].quantity: is not an integer"),
    ({"items": [{"order_item_id": "a", "quantity": 5.0}]}, "input.items[0].quantity: is not an integer"),
    ({"items": [{"order_item_id": "a", "quantity": "5"}]}, "input.items[0].quantity: is not an integer"),
    ({"items": [{"order_item_id": "a", "quantity": 1}, "secret-word"]}, "input.items[1]: is not an object"),
    ({"items": [{"quantity": 1}]}, "input.items[0].order_item_id: is required"),
    ({"items": [{"order_item_id": "a", "quantity": 1, "secret-word": 1}]},
     "input.items[0]: has fields that are not allowed"),
])
def test_each_rule_broken_gives_one_problem_with_a_place_and_no_value(changes, problem):
    assert check(**changes) == [problem]
    assert "secret-word" not in problem


def test_an_integer_enum_does_not_take_a_boolean():
    schema = parse(top(size={"enum": [0, 1]}))
    assert inputs.check_input(schema, {"size": True}) == ["input.size: is not an integer"]
    assert inputs.check_input(schema, {"size": 1}) == []
    assert inputs.check_input(schema, {"size": 2}) == ["input.size: is not one of the allowed values"]


def test_an_input_that_is_not_an_object_is_one_problem():
    assert inputs.check_input(REFUND, ["secret-word"]) == ["input: is not an object"]
    assert inputs.check_input(REFUND, None) == ["input: is not an object"]


def test_at_most_five_problems():
    value = {
        "items": [{"quantity": "x"}, {"quantity": 0}, {"quantity": 99}],
        "reason": 1, "colour": "green", "weight": -1, "gift": "no", "other": 1,
    }
    problems = inputs.check_input(REFUND, value)
    assert problems == [
        "input.order_no: is required",
        "input: has fields that are not allowed",
        "input.items[0].order_item_id: is required",
        "input.items[0].quantity: is not an integer",
        "input.items[1].order_item_id: is required",
    ]


def test_a_huge_or_deep_input_gives_problems_without_raising():
    deep = []
    for _ in range(100_000):
        deep = [deep]
    assert inputs.check_input(REFUND, {**GOOD, "reason": deep}) == ["input.reason: is not a string"]
    assert inputs.check_input(REFUND, {**GOOD, "weight": 10 ** 5000}) == ["input.weight: is more than 10"]
    many = [{"order_item_id": "a", "quantity": 1}] * 1_000_000
    assert inputs.check_input(REFUND, {**GOOD, "items": many}) == ["input.items: has more than 3 items"]
