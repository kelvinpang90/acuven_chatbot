"""Capability packs and roles, and whether a manifest's pack is ready (CHAT-TASK-198).

DESIGN_CAPABILITY_PACKS.md 3, 3.1 and 13.1; SUPPORT_CONTRACT_V1.md 12. Pure:
no database, no network, no clock. app.integrations.manifest reads `packs` and
`role` with the names here, and app.integrations.capabilities opens by them.

`ROLES` is the one table of roles: each one's pack, level, whether it needs a
customer and its inputs; the delivery and ordering packs are DESIGN_MORE_PACKS.md
12.4's (CHAT-TASK-210), and their roles are `NOT_IN_CONVERSATION_YET`; so are
the enquiry, quotes and service packs' (DESIGN_CONTACT_FORM.md 12.6,
CHAT-TASK-233), the `CONTACT_ROLES`, whose capability must also say in
`contact` whether an address is asked, and may not take any of
`CONTACT_RESERVED` as an input. Which
packs the program takes is `PACKS` alone, never the database's CHECK. `judge` answers, for each pack the manifest declares
or one of its capabilities takes a role in, whether it is ready and, if not,
its problems: a code, a role and a capability's name (empty for none). A pack
not ready is only that pack; the manifest is taken all the same.

A capability listed in `identity.verify` keeps its `role` but takes no part:
it fills no role, is no second one and brings in no pack.

`definition` is a ready pack's fingerprint: the SHA-256, in 64 hexadecimal
digits, of each role's name with its capability's name, level, whether it
needs a customer and input schema as the manifest's text has them, and for a
contact role its `contact` too, by role name. The capability's own title and
description are not in it; its order in the manifest does not matter.

`on_whatsapp` is whether a capability may be given on WhatsApp (14.1, 14.5,
CHAT-TASK-241): only the catalog pack's three roles, at `read` now and needing
no member, whatever the web chat is given; the first reason it may not, or None.

`void` is whether a pack's last acceptance run still counts (13.4,
CHAT-TASK-207): the first reason it does not, or None. Only a run that counts
has its result looked at, by `unopenable`, which says every reason a
capability cannot be opened now; app.integrations.capabilities opens by it,
and the packs' status (CHAT-TASK-203) says the same `void`.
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
DELIVERY = "delivery"
ORDERING = "ordering"
ENQUIRY = "enquiry"
QUOTES = "quotes"
SERVICE = "service"
# The packs known, in this order everywhere (DESIGN_MORE_PACKS.md 12.4, DESIGN_CONTACT_FORM.md 12.6).
PACKS = (CATALOG, ORDERS, REFUNDS, DELIVERY, ORDERING, ENQUIRY, QUOTES, SERVICE)
# Only named so far (3): declared, they are not known and are ignored.
NAMED_ONLY = ("booking",)

CATALOG_BROWSE = answers.CATALOG_BROWSE
CATALOG_SEARCH = answers.CATALOG_SEARCH
CATALOG_ITEM = answers.CATALOG_ITEM
ORDERS_LIST = answers.ORDERS_LIST
ORDERS_STATUS = answers.ORDERS_STATUS
REFUNDS_REQUEST = "refunds.request"
REFUNDS_STATUS = answers.REFUNDS_STATUS
DELIVERY_QUOTE = answers.DELIVERY_QUOTE
ORDERING_LINK = answers.ORDERING_LINK
ENQUIRY_SUBMIT = "enquiry.submit"
QUOTES_REQUEST = "quotes.request"
SERVICE_REPORT = "service.report"
# The roles the customer's contact form is for (DESIGN_CONTACT_FORM.md 6): only they read `contact`.
CONTACT_ROLES = (ENQUIRY_SUBMIT, QUOTES_REQUEST, SERVICE_REPORT)
# Roles the loop that asks the model must not offer yet, even opened, until the batch that puts them into
# conversations (DESIGN_MORE_PACKS.md 12.1, DESIGN_CONTACT_FORM.md 12.1): the model would see the links and make
# up products' refs, or ask for a phone number itself.
NOT_IN_CONVERSATION_YET = (DELIVERY_QUOTE, ORDERING_LINK, *CONTACT_ROLES)
# The only roles WhatsApp is given (DESIGN_CAPABILITY_PACKS.md 14.1): a delivery fee or a cart link is to be
# added here on its own, never by following the web chat.
ON_WHATSAPP = (CATALOG_BROWSE, CATALOG_SEARCH, CATALOG_ITEM)

# Why a capability is not given on WhatsApp (14.1, 14.5), in the order they are looked at.
NOT_CATALOG = "not_catalog"
WRITES = "writes"
NEEDS_CUSTOMER = "needs_customer"
NOT_ON_WHATSAPP = (NOT_CATALOG, WRITES, NEEDS_CUSTOMER)

# app.integrations.manifest's levels, written out: that module imports this one.
_READ = "read"
_WRITE_LOW = "write_low"
_WRITE_CONFIRM = "write_confirm"

# What `contact.address` may be (SUPPORT_CONTRACT_V1.md 12.9), from asking least to most.
ADDRESS_RULES = ("none", "optional", "required")
# Names a contact role's inputs may not have, at any depth and in any case: the form's, never the model's.
CONTACT_RESERVED = frozenset({"contact", "address", "phone", "email", "contact_given", "address_given"})

# What an input's schema must be.
TEXT = "string"
INTEGER = "integer"
# An array of objects, each with `line` as text and `quantity` as an integer or a number.
LINES = "lines"
# An array of objects with every one of `ITEM_FIELDS` of its type; `variant` may not be required, nor any other
# field (DESIGN_MORE_PACKS.md 12.4).
ITEMS = "items"
ITEM_FIELDS = (("item", TEXT), ("quantity", INTEGER), ("variant", TEXT))
ITEM_OPTIONAL = "variant"

# Problems, in the order they are told within a role.
ROLE_MISSING = "role_missing"
ROLE_TWICE = "role_twice"
WRONG_LEVEL = "wrong_level"
WRONG_CUSTOMER = "wrong_customer"
INPUT_MISSING = "input_missing"
INPUT_EXTRA = "input_extra"
# A contact role's only (DESIGN_CONTACT_FORM.md 12.6): no right `contact`, or a reserved name in its inputs.
CONTACT_MISSING = "contact_missing"
CONTACT_IN_INPUT = "contact_in_input"
PROBLEMS = (ROLE_MISSING, ROLE_TWICE, WRONG_LEVEL, WRONG_CUSTOMER, INPUT_MISSING, INPUT_EXTRA, CONTACT_MISSING,
            CONTACT_IN_INPUT)

# An acceptance run's results (13.3).
PASSED = "passed"
FAILED = "failed"
UNVERIFIED = "unverified"

# Why a pack's last acceptance run no longer counts (13.4), in the order they are looked at.
NOT_RUN = "not_run"
ADDRESS_CHANGED = "address_changed"
TENANT_REF_CHANGED = "tenant_ref_changed"
DEFINITION_CHANGED = "definition_changed"
VOID = (NOT_RUN, ADDRESS_CHANGED, TENANT_REF_CHANGED, DEFINITION_CHANGED)

# Why a capability cannot be opened now (13.4), in this order.
PACK_NOT_READY = "pack_not_ready"
ACCEPTANCE_FAILED = "acceptance_failed"
ACCEPTANCE_UNVERIFIED = "acceptance_unverified"
NEEDS_OUTSIDE_PACKS = "needs_outside_packs"
UNOPENABLE = (PACK_NOT_READY, *VOID, ACCEPTANCE_FAILED, ACCEPTANCE_UNVERIFIED, NEEDS_OUTSIDE_PACKS)


@dataclass(frozen=True)
class Input:
    """One input a role's schema must have; `needed` is "must be taken", the others may not be required.

    One that `may_be_absent` need not be in the schema at all; written, it is held to the same.
    """

    name: str
    type: str
    needed: bool
    may_be_absent: bool = False


@dataclass(frozen=True)
class Role:
    name: str
    pack: str
    risk: str
    requires_customer: bool
    inputs: tuple[Input, ...]


def _role(name: str, pack: str, risk: str, requires_customer: bool, *role_inputs: Input) -> tuple[str, Role]:
    return name, Role(name, pack, risk, requires_customer, role_inputs)


# Every role of a pack is needed (3); the inputs are 4.2, 4.3 and 13.1, and SUPPORT_CONTRACT_V1.md 12.7 and 12.8
# for the last two. In the order problems are told.
ROLES: dict[str, Role] = dict([
    _role(CATALOG_BROWSE, CATALOG, _READ, False, Input("category", TEXT, False), Input("page", INTEGER, False)),
    _role(CATALOG_SEARCH, CATALOG, _READ, False, Input("query", TEXT, True), Input("page", INTEGER, False)),
    _role(CATALOG_ITEM, CATALOG, _READ, False, Input("item", TEXT, True)),
    _role(ORDERS_LIST, ORDERS, _READ, True, Input("page", INTEGER, False)),
    _role(ORDERS_STATUS, ORDERS, _READ, True, Input("order", TEXT, True)),
    _role(REFUNDS_REQUEST, REFUNDS, _WRITE_CONFIRM, True, Input("order", TEXT, True),
          Input("lines", LINES, False), Input("reason", TEXT, False)),
    _role(REFUNDS_STATUS, REFUNDS, _READ, True, Input("refund", TEXT, True)),
    _role(DELIVERY_QUOTE, DELIVERY, _READ, False, Input("state", TEXT, False), Input("postcode", TEXT, False),
          Input("country", TEXT, False, may_be_absent=True), Input("lines", ITEMS, False, may_be_absent=True)),
    _role(ORDERING_LINK, ORDERING, _READ, False, Input("lines", ITEMS, True)),
    # SUPPORT_CONTRACT_V1.md 12.9: all text; those that may be absent may not be required.
    _role(ENQUIRY_SUBMIT, ENQUIRY, _WRITE_LOW, False, Input("topic", TEXT, True), Input("details", TEXT, True),
          Input("area", TEXT, False, may_be_absent=True), Input("preferred_time", TEXT, False, may_be_absent=True)),
    _role(QUOTES_REQUEST, QUOTES, _WRITE_LOW, False, Input("topic", TEXT, True), Input("details", TEXT, True),
          Input("area", TEXT, False, may_be_absent=True), Input("preferred_time", TEXT, False, may_be_absent=True)),
    _role(SERVICE_REPORT, SERVICE, _WRITE_LOW, False, Input("topic", TEXT, True), Input("details", TEXT, True),
          Input("reference", TEXT, False, may_be_absent=True), Input("area", TEXT, False, may_be_absent=True),
          Input("preferred_time", TEXT, False, may_be_absent=True)),
])

DEFINITION_FIELDS = ("risk", "requires_customer", "input_schema")
# In a contact role's fingerprint too, as written: a change to it is to be accepted again (12.9).
CONTACT_FIELD = "contact"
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


@dataclass(frozen=True)
class Run:
    """A pack's last acceptance run: its result, and the address, tenant_ref and definition it ran against."""

    result: str
    base_url: str
    tenant_ref: str
    definition: str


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
    if role.name in CONTACT_ROLES:
        if capability.address_rule not in ADDRESS_RULES:
            codes.append(CONTACT_MISSING)
        if _has_contact_name(capability.input_schema):
            codes.append(CONTACT_IN_INPUT)
    return [Problem(code, role.name, capability.name) for code in codes]


def _has_contact_name(schema: inputs.Schema) -> bool:
    """Whether any property name, at any depth, is one of `CONTACT_RESERVED`, whatever its case."""
    stack = [schema]
    while stack:
        node = stack.pop()
        for name, sub in node.properties:
            if name.lower() in CONTACT_RESERVED:
                return True
            stack.append(sub)
        if node.items is not None:
            stack.append(node.items)
    return False


def _inputs(role: Role, schema: inputs.Schema) -> list[str]:
    properties = dict(schema.properties)
    required = set(schema.required)
    missing = extra = False
    for wanted in role.inputs:
        found = properties.get(wanted.name)
        if found is None and wanted.may_be_absent:
            continue
        if found is None or not _of_type(found, wanted.type):
            missing = True
            continue
        if not wanted.needed and wanted.name in required:
            extra = True
        if wanted.type == ITEMS and _items_required_extra(found):
            extra = True
    if required - {wanted.name for wanted in role.inputs}:
        extra = True
    return [code for code, there in ((INPUT_MISSING, missing), (INPUT_EXTRA, extra)) if there]


def _of_type(schema: inputs.Schema, kind: str) -> bool:
    if kind not in (LINES, ITEMS):
        return schema.type == kind
    if schema.type != "array" or schema.items is None or schema.items.type != "object":
        return False
    fields = dict(schema.items.properties)
    if kind == ITEMS:
        return all(fields.get(name) is not None and fields[name].type == of for name, of in ITEM_FIELDS)
    # Only these two are looked at; the line's other fields may be anything.
    line, quantity = fields.get("line"), fields.get("quantity")
    return (line is not None and line.type == TEXT
            and quantity is not None and quantity.type in (INTEGER, "number"))


def _items_required_extra(schema: inputs.Schema) -> bool:
    """Whether a list of products, of its type, requires `variant` or a field of its lines outside `ITEM_FIELDS`."""
    required = set(schema.items.required)
    return ITEM_OPTIONAL in required or bool(required - {name for name, _type in ITEM_FIELDS})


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
        kept = (*DEFINITION_FIELDS, CONTACT_FIELD) if role in CONTACT_ROLES else DEFINITION_FIELDS
        fields.append({"role": role, "name": name, **{key: written.get(key) for key in kept}})
    encoded = json.dumps(_clean(fields), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# -- WhatsApp ----------------------------------------------------------------------


def on_whatsapp(role: object, effective_risk: object, requires_customer: object) -> str | None:
    """Why a capability taking `role`, at `effective_risk` now, is not given on WhatsApp; None when it is.

    The first of `NOT_ON_WHATSAPP` that holds: no role, or one not in
    `ON_WHATSAPP`, is `not_catalog`; any level but `read` (a write, or one
    tightened to be confirmed) is `writes`; needing a member is `needs_customer`.
    """
    if role not in ON_WHATSAPP:
        return NOT_CATALOG
    if effective_risk != _READ:
        return WRITES
    if requires_customer is not False:
        return NEEDS_CUSTOMER
    return None


# -- acceptance --------------------------------------------------------------------


def void(run: Run | None, base_url: str, tenant_ref: str, definition: str | None) -> str | None:
    """Why the pack's last run no longer counts, the first of `VOID` that holds; None while it counts.

    `base_url` and `tenant_ref` are the integration's now, `definition` the
    pack's now: None for a pack not ready, which has none, and then the
    definition is not compared.
    """
    if run is None:
        return NOT_RUN
    if run.base_url != base_url:
        return ADDRESS_CHANGED
    if run.tenant_ref != tenant_ref:
        return TENANT_REF_CHANGED
    if definition is not None and run.definition != definition:
        return DEFINITION_CHANGED
    return None


def unopenable(
    role: str | None, run: Run | None, base_url: str, tenant_ref: str, definition: str | None
) -> tuple[str, ...]:
    """Every reason a capability taking `role` cannot be opened now, in `UNOPENABLE` order; empty for none.

    One with no role needs `outside_packs` said, and only that. With a role,
    `run` is its pack's last acceptance run and `definition` its pack's now,
    None while the pack is not ready: then only `pack_not_ready` and why the
    run does not count, without the definition, are said. A run that counts
    is looked at for its result.
    """
    if role is None:
        return (NEEDS_OUTSIDE_PACKS,)
    reasons = [] if definition is not None else [PACK_NOT_READY]
    why = void(run, base_url, tenant_ref, definition)
    if why is not None:
        reasons.append(why)
    elif definition is not None and run.result == FAILED:
        reasons.append(ACCEPTANCE_FAILED)
    elif definition is not None and run.result != PASSED:
        reasons.append(ACCEPTANCE_UNVERIFIED)
    return tuple(reasons)
