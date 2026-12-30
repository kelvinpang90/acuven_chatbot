"""Capability packs and roles, and whether a manifest's pack is ready (CHAT-TASK-198).

DESIGN_CAPABILITY_PACKS.md 3, 3.1 and 13.1; SUPPORT_CONTRACT_V1.md 12. Pure:
no database, no network, no clock. app.integrations.manifest reads `packs` and
`role` with the names here; nothing else calls this yet.

`ROLES` is the one table of roles: each one's pack, level, whether it needs a
customer and its inputs. `judge` answers, for each pack the manifest declares
or one of its capabilities takes a role in, whether it is ready and, if not,
its problems: a code, a role and a capability's name (empty for none). A pack
not ready is only that pack; the manifest is taken all the same.

A capability listed in `identity.verify` keeps its `role` but takes no part:
it fills no role, is no second one and brings in no pack.

`definition` is a ready pack's fingerprint: the SHA-256, in 64 hexadecimal
digits, of each role's name with its capability's name, level, whether it
needs a customer and input schema as the manifest's text has them, by role
name. The capability's own title and description are not in it; its order in
the manifest does not matter.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.integrations import answers, inputs

if TYPE_CHECKING:
    from app.integrations.manifest import Capability, Manifest

CATALOG = "catalog"
ORDERS = "orders"
REFUNDS = "refunds"
# The packs known, in this order everywhere.
PACKS = (CATALOG, ORDERS, REFUNDS)
# Only named so far (3): declared, they are not known and are ignored.
NAMED_ONLY = ("ordering", "booking", "enquiry")

CATALOG_BROWSE = answers.CATALOG_BROWSE
CATALOG_SEARCH = answers.CATALOG_SEARCH
CATALOG_ITEM = answers.CATALOG_ITEM
ORDERS_LIST = answers.ORDERS_LIST
ORDERS_STATUS = answers.ORDERS_STATUS
REFUNDS_REQUEST = "refunds.request"
REFUNDS_STATUS = answers.REFUNDS_STATUS

# app.integrations.manifest's levels, written out: that module imports this one.
_READ = "read"
_WRITE_CONFIRM = "write_confirm"

# What an input's schema must be.
TEXT = "string"
INTEGER = "integer"
# An array of objects, each with `line` as text and `quantity` as an integer or a number.
LINES = "lines"

# Problems, in the order they are told within a role.
ROLE_MISSING = "role_missing"
ROLE_TWICE = "role_twice"
WRONG_LEVEL = "wrong_level"
WRONG_CUSTOMER = "wrong_customer"
INPUT_MISSING = "input_missing"
INPUT_EXTRA = "input_extra"


@dataclass(frozen=True)
class Input:
    """One input a role's schema must have; `needed` is "must be taken", the others may not be required."""

    name: str
    type: str
    needed: bool


@dataclass(frozen=True)
class Role:
    name: str
    pack: str
    risk: str
    requires_customer: bool
    inputs: tuple[Input, ...]


def _role(name: str, pack: str, risk: str, requires_customer: bool, *role_inputs: Input) -> tuple[str, Role]:
    return name, Role(name, pack, risk, requires_customer, role_inputs)


# Every role of a pack is needed (3); the inputs are 4.2, 4.3 and 13.1. In the order problems are told.
ROLES: dict[str, Role] = dict([
    _role(CATALOG_BROWSE, CATALOG, _READ, False, Input("category", TEXT, False), Input("page", INTEGER, False)),
    _role(CATALOG_SEARCH, CATALOG, _READ, False, Input("query", TEXT, True), Input("page", INTEGER, False)),
    _role(CATALOG_ITEM, CATALOG, _READ, False, Input("item", TEXT, True)),
    _role(ORDERS_LIST, ORDERS, _READ, True, Input("page", INTEGER, False)),
    _role(ORDERS_STATUS, ORDERS, _READ, True, Input("order", TEXT, True)),
    _role(REFUNDS_REQUEST, REFUNDS, _WRITE_CONFIRM, True, Input("order", TEXT, True),
          Input("lines", LINES, False), Input("reason", TEXT, False)),
    _role(REFUNDS_STATUS, REFUNDS, _READ, True, Input("refund", TEXT, True)),
])

DEFINITION_FIELDS = ("risk", "requires_customer", "input_schema")
# A UTF-16 half with no other half, made U+FFFD before encoding, as app.integrations.capabilities does.
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
REPLACEMENT = "�"


@dataclass(frozen=True)
class Problem:
    code: str
    role: str
    # Empty when no capability takes the role.
    capability: str


@dataclass(frozen=True)
class PackResult:
    pack: str
    ready: bool
    problems: tuple[Problem, ...]


# -- judging -----------------------------------------------------------------------


def _roles_of(pack: str) -> list[Role]:
    return [role for role in ROLES.values() if role.pack == pack]


def _taking(manifest: Manifest) -> list[Capability]:
    """The capabilities that take a role: those with one, not verifying."""
    return [capability for capability in manifest.capabilities
            if capability.role in ROLES and not capability.verifies]


def judge(manifest: Manifest) -> tuple[PackResult, ...]:
    """Each pack declared or taken a role in, in `PACKS` order, ready or with its problems."""
    taking = _taking(manifest)
    judged = set(manifest.packs) | {ROLES[capability.role].pack for capability in taking}
    return tuple(_pack(pack, taking) for pack in PACKS if pack in judged)


def _pack(pack: str, taking: list[Capability]) -> PackResult:
    problems: list[Problem] = []
    for role in _roles_of(pack):
        holders = [capability for capability in taking if capability.role == role.name]
        if not holders:
            problems.append(Problem(ROLE_MISSING, role.name, ""))
        elif len(holders) > 1:
            problems.append(Problem(ROLE_TWICE, role.name, holders[1].name))
        else:
            problems.extend(_capability(role, holders[0]))
    return PackResult(pack, not problems, tuple(problems))


def _capability(role: Role, capability: Capability) -> list[Problem]:
    codes = []
    if capability.risk != role.risk:
        codes.append(WRONG_LEVEL)
    if capability.requires_customer != role.requires_customer:
        codes.append(WRONG_CUSTOMER)
    codes.extend(_inputs(role, capability.input_schema))
    return [Problem(code, role.name, capability.name) for code in codes]


def _inputs(role: Role, schema: inputs.Schema) -> list[str]:
    properties = dict(schema.properties)
    required = set(schema.required)
    missing = extra = False
    for wanted in role.inputs:
        found = properties.get(wanted.name)
        if found is None or not _of_type(found, wanted.type):
            missing = True
        elif not wanted.needed and wanted.name in required:
            extra = True
    if required - {wanted.name for wanted in role.inputs}:
        extra = True
    return [code for code, there in ((INPUT_MISSING, missing), (INPUT_EXTRA, extra)) if there]


def _of_type(schema: inputs.Schema, kind: str) -> bool:
    if kind != LINES:
        return schema.type == kind
    if schema.type != "array" or schema.items is None or schema.items.type != "object":
        return False
    # Only these two are looked at; the line's other fields may be anything.
    fields = dict(schema.items.properties)
    line, quantity = fields.get("line"), fields.get("quantity")
    return (line is not None and line.type == TEXT
            and quantity is not None and quantity.type in (INTEGER, "number"))


# -- the definition ----------------------------------------------------------------


def _clean(value: Any) -> Any:
    """`value` with every lone surrogate, in its keys too, made U+FFFD, so that it encodes as UTF-8."""
    if isinstance(value, str):
        return LONE_SURROGATE.sub(REPLACEMENT, value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {_clean(key): _clean(item) for key, item in value.items()}
    return value


def definition(manifest: Manifest, as_written: dict[str, dict[str, Any]], pack: str) -> str | None:
    """A ready pack's fingerprint; None for a pack not ready or not judged.

    `as_written` is each capability of the manifest's text by name, as
    app.integrations.capabilities' `as_written` gives it.
    """
    result = next((judged for judged in judge(manifest) if judged.pack == pack), None)
    if result is None or not result.ready:
        return None
    holders = {capability.role: capability for capability in _taking(manifest)}
    fields = []
    for role in sorted(role.name for role in _roles_of(pack)):
        name = holders[role].name
        written = as_written.get(name, {})
        fields.append({"role": role, "name": name, **{key: written.get(key) for key in DEFINITION_FIELDS}})
    encoded = json.dumps(_clean(fields), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
