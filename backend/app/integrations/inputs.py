"""A capability's input schema, and checking a model's input against it (CHAT-TASK-181).

DESIGN_INTEGRATION.md 15.3 and SUPPORT_CONTRACT_V1.md 3 and 4.3. Pure: no
database, no network, no clock. app.integrations.manifest reads every
capability's schema with `parse_schema`; nothing else calls this yet.

The subset: a top-level `object` with `additionalProperties: false`; its
properties are `string` (with `maxLength` or `enum`), `integer`, `number`,
`boolean`, an `enum` with no `type`, or an `array` (with `maxItems`) of those
scalars or of one level of object whose properties are scalars. Each kind takes
its own keywords and no others; a keyword more is a limit we could not enforce,
so the schema is refused. `parse_schema` answers a `Schema`, or `reserved_field`
when a property name anywhere is reserved (whatever else is wrong), or
`input_schema`.

`check_input` answers at most five problems, empty when the input passes. Each
names a place and a rule, never a value; the place may hold the schema's
property names and indexes counted from 0, but not a field the model made up.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

# What parse_schema answers when it refuses a schema.
INPUT_SCHEMA = "input_schema"
RESERVED_FIELD = "reserved_field"

# SUPPORT_CONTRACT_V1.md 4.3; compared without case.
RESERVED_NAMES = frozenset({
    "tenant", "tenant_id", "tenant_ref", "customer", "customer_id", "subject", "user_id",
    "member_id", "conversation_id", "invocation_id", "idempotency_key",
})

MAX_ENUM = 50
MAX_PROBLEMS = 5

_COMMON = frozenset({"type", "title", "description"})
_KEYWORDS = {
    "object": _COMMON | {"properties", "required", "additionalProperties"},
    "string": _COMMON | {"enum", "minLength", "maxLength"},
    "integer": _COMMON | {"enum", "minimum", "maximum"},
    "number": _COMMON | {"minimum", "maximum"},
    "boolean": _COMMON,
    "array": _COMMON | {"items", "minItems", "maxItems"},
}
_SCALARS = frozenset({"string", "integer", "number", "boolean"})
# What may stand where: the top, a top-level property, an array's element, a property of that element.
_TOP = frozenset({"object"})
_PROPERTY = _SCALARS | {"array"}
_ITEM = _SCALARS | {"object"}
_NESTED_PROPERTY = _SCALARS

_PROPERTY_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


@dataclass(frozen=True)
class Schema:
    """One node of an accepted schema; the fields that do not apply to its type stay None or empty."""

    type: str
    enum: tuple[str, ...] | tuple[int, ...] | None = None
    min_length: int | None = None
    max_length: int | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    min_items: int | None = None
    max_items: int | None = None
    items: Schema | None = None
    properties: tuple[tuple[str, Schema], ...] = ()
    required: tuple[str, ...] = ()


class _Invalid(Exception):
    pass


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite(value: object) -> bool:
    return _integer(value) or (isinstance(value, float) and math.isfinite(value))


# -- reading a schema --------------------------------------------------------------


def parse_schema(raw: object) -> Schema | str:
    """The schema, or `reserved_field`, or `input_schema`. Never raises."""
    if _has_reserved(raw):
        return RESERVED_FIELD
    try:
        return _node(raw, _TOP)
    except _Invalid:
        return INPUT_SCHEMA


def _has_reserved(raw: object) -> bool:
    """Any property name, at any depth, that is reserved. Without recursion: the depth is the other side's."""
    stack = [raw]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, sub in properties.items():
                if isinstance(name, str) and name.lower() in RESERVED_NAMES:
                    return True
                stack.append(sub)
        stack.append(node.get("items"))
    return False


def _node(raw: object, allowed: frozenset[str]) -> Schema:
    if not isinstance(raw, dict):
        raise _Invalid
    kind = raw.get("type")
    enum = None
    if "enum" in raw:
        enum = _enum(raw["enum"])
        implied = "string" if isinstance(enum[0], str) else "integer"
        if "type" not in raw:
            kind = implied
        elif kind != implied:
            raise _Invalid
    if not isinstance(kind, str) or kind not in allowed:
        raise _Invalid
    if not set(raw) <= _KEYWORDS[kind]:
        raise _Invalid
    for key in ("title", "description"):
        if key in raw and not isinstance(raw[key], str):
            raise _Invalid

    if kind == "string":
        min_length, max_length = _bounds(raw, "minLength", "maxLength", _count)
        if enum is None and max_length is None:
            raise _Invalid
        return Schema(type=kind, enum=enum, min_length=min_length, max_length=max_length)
    if kind == "integer":
        minimum, maximum = _bounds(raw, "minimum", "maximum", _integer)
        return Schema(type=kind, enum=enum, minimum=minimum, maximum=maximum)
    if kind == "number":
        minimum, maximum = _bounds(raw, "minimum", "maximum", _finite)
        return Schema(type=kind, minimum=minimum, maximum=maximum)
    if kind == "boolean":
        return Schema(type=kind)
    if kind == "array":
        min_items, max_items = _bounds(raw, "minItems", "maxItems", _count)
        if max_items is None or "items" not in raw:
            raise _Invalid
        return Schema(type=kind, min_items=min_items, max_items=max_items,
                      items=_node(raw["items"], _ITEM))
    return _object(raw, _PROPERTY if allowed is _TOP else _NESTED_PROPERTY)


def _object(raw: dict, allowed: frozenset[str]) -> Schema:
    properties = raw.get("properties")
    if not isinstance(properties, dict) or raw.get("additionalProperties") is not False:
        raise _Invalid
    parsed = []
    for name, sub in properties.items():
        if not isinstance(name, str) or _PROPERTY_NAME.fullmatch(name) is None:
            raise _Invalid
        parsed.append((name, _node(sub, allowed)))
    required = raw.get("required", [])
    if (not isinstance(required, list) or not all(isinstance(name, str) for name in required)
            or len(set(required)) != len(required) or not set(required) <= set(properties)):
        raise _Invalid
    return Schema(type="object", properties=tuple(parsed), required=tuple(required))


def _enum(raw: object) -> tuple:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ENUM:
        raise _Invalid
    if not (all(isinstance(value, str) for value in raw) or all(_integer(value) for value in raw)):
        raise _Invalid
    if len(set(raw)) != len(raw):
        raise _Invalid
    return tuple(raw)


def _count(value: object) -> bool:
    return _integer(value) and value >= 0


def _bounds(raw: dict, low_key: str, high_key: str, valid) -> tuple:
    low, high = raw.get(low_key), raw.get(high_key)
    for key in (low_key, high_key):
        if key in raw and not valid(raw[key]):
            raise _Invalid
    if low is not None and high is not None and low > high:
        raise _Invalid
    return low, high


# -- checking an input -------------------------------------------------------------


def check_input(schema: Schema, value: object) -> list[str]:
    """At most five problems, each `place: rule`; empty when the input passes. Never holds a value."""
    problems: list[str] = []
    _check(schema, value, "input", problems)
    return problems[:MAX_PROBLEMS]


def _check(schema: Schema, value: object, where: str, problems: list[str]) -> None:
    if len(problems) >= MAX_PROBLEMS:
        return

    def problem(rule: str, place: str = where) -> None:
        problems.append(f"{place}: {rule}")

    if schema.type == "object":
        if not isinstance(value, dict):
            return problem("is not an object")
        names = {name for name, _ in schema.properties}
        for name in schema.required:
            if name not in value:
                problem("is required", f"{where}.{name}")
        if any(key not in names for key in value):
            problem("has fields that are not allowed")
        for name, sub in schema.properties:
            if name in value:
                _check(sub, value[name], f"{where}.{name}", problems)
        return

    if schema.type == "array":
        if not isinstance(value, list):
            return problem("is not an array")
        if len(value) > schema.max_items:
            return problem(f"has more than {schema.max_items} items")
        if schema.min_items is not None and len(value) < schema.min_items:
            problem(f"has fewer than {schema.min_items} items")
        for index, item in enumerate(value):
            _check(schema.items, item, f"{where}[{index}]", problems)
        return

    if schema.type == "string":
        if not isinstance(value, str):
            return problem("is not a string")
        if schema.max_length is not None and len(value) > schema.max_length:
            problem(f"is longer than {schema.max_length} characters")
        if schema.min_length is not None and len(value) < schema.min_length:
            problem(f"is shorter than {schema.min_length} characters")
    elif schema.type == "integer":
        if not _integer(value):
            return problem("is not an integer")
    elif schema.type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return problem("is not a number")
        if not _finite(value):
            return problem("is not a finite number")
    elif schema.type == "boolean":
        if not isinstance(value, bool):
            problem("is not a boolean")
        return

    if schema.enum is not None and value not in schema.enum:
        problem("is not one of the allowed values")
    if schema.minimum is not None and value < schema.minimum:
        problem(f"is less than {schema.minimum}")
    if schema.maximum is not None and value > schema.maximum:
        problem(f"is more than {schema.maximum}")
