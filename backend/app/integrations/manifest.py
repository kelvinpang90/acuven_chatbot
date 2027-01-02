"""Reading a business system's capability manifest, and what its levels come to (CHAT-TASK-181).

DESIGN_INTEGRATION.md 3.2 (I-1, I-3), 3.3 and 15.3; SUPPORT_CONTRACT_V1.md 3.
Pure: no database, no network, no clock. Nothing calls this yet.

`read_manifest` takes the raw bytes and the kind the integration was registered
with, and answers a `Manifest` or a `ManifestError`: a code and a place. The
place goes no deeper than a capability's field (`capabilities[3].input_schema`),
and nothing the other side wrote, not even a capability's name, goes into it.
Anything odd, however deep or large, is a refusal and never an exception.

Refused as a whole: more than 256 KB; not a UTF-8 JSON object, a key twice, a
`NaN` or a number Python will not convert or that is not finite; a version
other than `1.` and a whole number from 1 with no leading zero; a kind other
than the registered one; more than 50 capabilities, a name twice, out of
pattern or without the kind's prefix; an empty description or more than 1,000
characters; an unknown `risk`; a `requires_customer` that is not a boolean; an
input schema outside the contract's subset (app.integrations.inputs); a
reserved property name in any case; an `identity.verify` naming a capability
that is not listed, not read-only, or needs a customer.

Missing or wrong, field by field: `system` and `system.name` refuse; a wrong
`system.version` is empty; no `identity`, `webchat_token` or `verify` is no
token and no verifying, a wrong one refuses; `capabilities` must be there, and
may be empty; `confirmable` absent is false, wrong refuses, and on anything but
`write_low` is ignored; a `title` keeps only its right languages. Fields not
known are ignored.

Packs and roles (DESIGN_CAPABILITY_PACKS.md 13.1, CHAT-TASK-198) never refuse:
only those app.integrations.packs knows are kept, and an unknown one is as not
written. A `packs` that is not a list of text, or a `role` that is not text, is
as not written too, and its place (`packs`, `capabilities[3].role`) goes into
`ignored`, without what was written.

`contact` (DESIGN_CONTACT_FORM.md 12.6, CHAT-TASK-233) never refuses either,
and is not put into `ignored`: only a capability taking one of the contact
roles reads it, into `address_rule`, and one not written, of the wrong type or
with an address not known is None, which app.integrations.packs tells as its
pack's problem. Any other capability's is not looked at. Asking for more of
an address than on opening is looser (12.7, CHAT-TASK-234): `address_loosened`.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace

from app.integrations import inputs, packs as pack_rules

# Error codes.
TOO_LARGE = "too_large"
NOT_JSON = "not_json"
VERSION = "version"
SYSTEM = "system"
KIND = "kind"
IDENTITY = "identity"
CAPABILITIES = "capabilities"
NAME = "name"
DESCRIPTION = "description"
RISK = "risk"
REQUIRES_CUSTOMER = "requires_customer"
CONFIRMABLE = "confirmable"
INPUT_SCHEMA = inputs.INPUT_SCHEMA
RESERVED_FIELD = inputs.RESERVED_FIELD

READ = "read"
WRITE_LOW = "write_low"
WRITE_CONFIRM = "write_confirm"
# From low to high.
RISKS = (READ, WRITE_LOW, WRITE_CONFIRM)

MAX_BYTES = 256 * 1024
MAX_CAPABILITIES = 50
MAX_DESCRIPTION = 1000
MAX_SYSTEM_NAME = 100
MAX_TITLE = 100
TITLE_LANGUAGES = ("en", "zh", "ms")

_VERSION = re.compile(r"1\.[1-9][0-9]*")
_KIND = re.compile(r"[a-z][a-z0-9]{1,15}")
_CAPABILITY_NAME = re.compile(r"[a-z][a-z0-9_]{2,47}")


@dataclass(frozen=True)
class Title:
    """A capability's title in each language it was written right in; None for the others."""

    en: str | None = None
    zh: str | None = None
    ms: str | None = None


@dataclass(frozen=True)
class Capability:
    name: str
    title: Title
    description: str
    risk: str
    requires_customer: bool
    # Only ever true on `write_low`.
    confirmable: bool
    input_schema: inputs.Schema
    # Listed in `identity.verify`. Cannot be opened in the first version.
    verifies: bool
    # A role app.integrations.packs knows; None for none, an unknown one or one not text.
    role: str | None = None
    # `contact.address`, one of packs.ADDRESS_RULES, for a capability taking one of packs.CONTACT_ROLES only;
    # None for any other, or one not written or wrong.
    address_rule: str | None = None


@dataclass(frozen=True)
class Manifest:
    contract_version: str
    kind: str
    name: str
    # Empty when not given or not text.
    version: str
    webchat_token: bool
    capabilities: tuple[Capability, ...]
    # The packs declared that app.integrations.packs knows, once each, in its order.
    packs: tuple[str, ...] = ()
    # Where a `packs` or `role` of the wrong type was taken as not written.
    ignored: tuple[str, ...] = ()


@dataclass(frozen=True)
class ManifestError:
    """Why a manifest was refused: a code, and where (empty for the whole of it)."""

    code: str
    where: str


class _Refused(Exception):
    def __init__(self, code: str, where: str):
        super().__init__(code)
        self.code = code
        self.where = where


# -- reading -----------------------------------------------------------------------


def read_manifest(raw: bytes, kind: str) -> Manifest | ManifestError:
    """The manifest, or why it is refused. Never raises."""
    if not isinstance(raw, (bytes, bytearray)):
        return ManifestError(NOT_JSON, "")
    if len(raw) > MAX_BYTES:
        return ManifestError(TOO_LARGE, "")
    data = _load(bytes(raw))
    if data is None:
        return ManifestError(NOT_JSON, "")
    try:
        return _manifest(data, kind)
    except _Refused as refused:
        return ManifestError(refused.code, refused.where)


def _load(raw: bytes) -> dict | None:
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_twice,
                          parse_constant=_no_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        # Not UTF-8, not JSON, a key twice, NaN, too deep, or digits Python will not convert.
        return None
    return data if isinstance(data, dict) else None


def _no_twice(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("a key twice")
    return data


def _no_constant(name: str) -> float:
    raise ValueError("NaN or Infinity")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("not finite")
    return value


def _text(value: object, longest: int) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= longest


def _manifest(data: dict, kind: str) -> Manifest:
    version = data.get("contract_version")
    if not isinstance(version, str) or _VERSION.fullmatch(version) is None:
        raise _Refused(VERSION, "contract_version")

    system = data.get("system")
    if not isinstance(system, dict):
        raise _Refused(SYSTEM, "system")
    system_kind = system.get("kind")
    if not isinstance(system_kind, str) or _KIND.fullmatch(system_kind) is None:
        raise _Refused(SYSTEM, "system.kind")
    if system_kind != kind:
        raise _Refused(KIND, "system.kind")
    if not _text(system.get("name"), MAX_SYSTEM_NAME):
        raise _Refused(SYSTEM, "system.name")
    system_version = system.get("version")
    if not isinstance(system_version, str):
        system_version = ""

    identity = data.get("identity", {})
    if not isinstance(identity, dict):
        raise _Refused(IDENTITY, "identity")
    webchat_token = identity.get("webchat_token", False)
    if not isinstance(webchat_token, bool):
        raise _Refused(IDENTITY, "identity.webchat_token")
    verify = identity.get("verify", [])
    if not isinstance(verify, list) or not all(isinstance(name, str) for name in verify):
        raise _Refused(IDENTITY, "identity.verify")

    ignored: list[str] = []
    declared = data.get("packs", [])
    if not isinstance(declared, list) or not all(isinstance(pack, str) for pack in declared):
        ignored.append("packs")
        declared = []

    listed = data.get("capabilities")
    if not isinstance(listed, list) or len(listed) > MAX_CAPABILITIES:
        raise _Refused(CAPABILITIES, "capabilities")
    capabilities: dict[str, Capability] = {}
    for index, raw in enumerate(listed):
        capability = _capability(raw, f"capabilities[{index}]", kind, ignored)
        if capability.name in capabilities:
            raise _Refused(NAME, f"capabilities[{index}].name")
        capabilities[capability.name] = capability

    # The same one listed twice counts once.
    for name in set(verify):
        capability = capabilities.get(name)
        if capability is None or capability.risk != READ or capability.requires_customer:
            raise _Refused(IDENTITY, "identity.verify")
        capabilities[name] = replace(capability, verifies=True)

    return Manifest(
        contract_version=version,
        kind=system_kind,
        name=system["name"],
        version=system_version,
        webchat_token=webchat_token,
        capabilities=tuple(capabilities.values()),
        packs=tuple(pack for pack in pack_rules.PACKS if pack in declared),
        ignored=tuple(ignored),
    )


def _capability(raw: object, where: str, kind: str, ignored: list[str]) -> Capability:
    if not isinstance(raw, dict):
        raise _Refused(CAPABILITIES, where)

    name = raw.get("name")
    prefix = f"{kind}_"
    if (not isinstance(name, str) or _CAPABILITY_NAME.fullmatch(name) is None
            or not name.startswith(prefix) or len(name) == len(prefix)):
        raise _Refused(NAME, f"{where}.name")

    description = raw.get("description")
    if not _text(description, MAX_DESCRIPTION):
        raise _Refused(DESCRIPTION, f"{where}.description")

    risk = raw.get("risk")
    if not isinstance(risk, str) or risk not in RISKS:
        raise _Refused(RISK, f"{where}.risk")

    requires_customer = raw.get("requires_customer")
    if not isinstance(requires_customer, bool):
        raise _Refused(REQUIRES_CUSTOMER, f"{where}.requires_customer")

    confirmable = False
    if risk == WRITE_LOW:
        confirmable = raw.get("confirmable", False)
        if not isinstance(confirmable, bool):
            raise _Refused(CONFIRMABLE, f"{where}.confirmable")

    # A missing one is no schema, and refused as such.
    schema = inputs.parse_schema(raw.get("input_schema"))
    if isinstance(schema, str):
        raise _Refused(schema, f"{where}.input_schema")

    role = raw.get("role")
    if not isinstance(role, str):
        if "role" in raw:
            ignored.append(f"{where}.role")
        role = None
    elif role not in pack_rules.ROLES:
        role = None

    return Capability(
        name=name,
        title=_title(raw.get("title")),
        description=description,
        risk=risk,
        requires_customer=requires_customer,
        confirmable=confirmable,
        input_schema=schema,
        verifies=False,
        role=role,
        address_rule=_address_rule(raw.get("contact")) if role in pack_rules.CONTACT_ROLES else None,
    )


def _address_rule(raw: object) -> str | None:
    """`contact.address` when it is one of the rules; None for anything else. Never refuses."""
    address = raw.get("address") if isinstance(raw, dict) else None
    return address if isinstance(address, str) and address in pack_rules.ADDRESS_RULES else None


def _title(raw: object) -> Title:
    """Each language written right, and nothing of the rest; never refuses."""
    if not isinstance(raw, dict):
        return Title()
    return Title(**{language: raw[language] for language in TITLE_LANGUAGES
                    if _text(raw.get(language), MAX_TITLE)})


# -- levels ------------------------------------------------------------------------


def effective_risk(capability: Capability, tightened: bool) -> str:
    """`write_confirm` for a tightened `write_low` that is confirmable; else the manifest's level."""
    if tightened and capability.risk == WRITE_LOW and capability.confirmable:
        return WRITE_CONFIRM
    return capability.risk


def address_loosened(capability: Capability, opened_address: str | None) -> bool:
    """Whether the capability asks for more of an address now than when it was opened (DESIGN_CONTACT_FORM.md 12.7).

    `none`, `optional` and `required` ask more in that order. None recorded
    -- opened before it took a contact role -- and one asked now is looser
    too; none asked now, a `contact` gone or wrong included, never is.
    """
    if opened_address is not None and opened_address not in pack_rules.ADDRESS_RULES:
        raise ValueError("the recorded address rule is not one of none, optional, required")
    now = capability.address_rule
    if now is None:
        return False
    return opened_address is None or (
        pack_rules.ADDRESS_RULES.index(now) > pack_rules.ADDRESS_RULES.index(opened_address)
    )


def loosened(capability: Capability, tightened: bool, opened_risk: str,
             opened_requires_customer: bool, opened_role: str | None = None,
             opened_address: str | None = None) -> bool:
    """Whether the capability now is looser than when it was opened (I-3).

    Compares the effective level now with the effective level recorded on
    opening, and whether a customer was needed then and is not now. So a
    tightened capability whose `confirmable` went away has loosened too.
    A role recorded on opening that is gone or another now is looser as well
    (DESIGN_CAPABILITY_PACKS.md 3.2); none recorded -- opened without one, or
    before roles were -- never is, a role taken since included. So is asking
    for more of an address, `address_loosened`.
    """
    if opened_risk not in RISKS:
        raise ValueError("the recorded level is not one of read, write_low, write_confirm")
    now = effective_risk(capability, tightened)
    return (RISKS.index(now) < RISKS.index(opened_risk)
            or (opened_requires_customer and not capability.requires_customer)
            or (opened_role is not None and capability.role != opened_role)
            or address_loosened(capability, opened_address))
