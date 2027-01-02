"""Opening a business system's capabilities one by one, stopping one that grew looser, and what a bot may use now.

CHAT-TASK-186 and 187. DESIGN_INTEGRATION.md 3.2 (I-2, I-3, I-8), 3.3 and
15.8, and the rules common to 15.7 to 15.14. Three writes -- opening a
capability, closing it and tightening or letting it go -- the operator's list,
`suspend_loosened`, which app.integrations.service runs in the transaction
that stores a manifest, and the two reads of what a bot may use at this
moment: `usable_capabilities` and `usable_capability`. Nothing but the
operator commands (CHAT-TASK-190), the tests and the manifest's storing calls
this yet.

As app.integrations.service: every write runs on the caller's Connection, in
the caller's transaction, neither commits nor rolls back, locks the tenant's
row FOR UPDATE, then the integration's, then the capability's, and judges on
locking reads after that. A change writes one config_change row; nothing that
changes nothing writes anything. Moments are the application's.

A capability new in a manifest is off (I-2): it has no row until it is opened.
Opening needs its review code, the first 12 hexadecimal digits of the SHA-256
of nine of its fields, its `role` and `contact` among them, as the manifest's text has them
-- the text, because the parsed input schema has lost its properties'
descriptions, which the model reads too -- and is refused unless that is the
code of the manifest stored now. It records the level in effect, whether a
customer is needed and its role (I-3); tightened or not is what this opening
says, never what an earlier one did. The levels and loosening are
app.integrations.manifest's `effective_risk` and `loosened`.

DESIGN_CAPABILITY_PACKS.md 3.2 and 13.4 (CHAT-TASK-207): one with a role is
opened only while its pack is ready and the pack's last acceptance run counts
and passed, app.integrations.packs' `unopenable`; one with none only with
`outside_packs` said, which its opening's config_change records, and never
said of one with a role. Neither is looked at again once it is open: a pack
gone not ready or a run no longer counting stops no open capability, nor its
tightening or letting go; only its role gone or changed is looser.

DESIGN_MORE_PACKS.md 12.4 (CHAT-TASK-211): `ordering.link` needs two more,
after `pack_not_ready` and before why its run does not count: the same
integration's catalog pack ready and its run counting and passed, and a link
host registered, `ordering_needs`. Neither stops one open already: the hosts
are looked at again each time a link is sent.

One integration in a tenant is sent a customer's identity: the one with a
capability opened as needing a member that is open now or was suspended for
loosening, disabled or not. Another one's member capability is refused while
it is; and an integration that is not it yet, in a tenant members have written
in, only when the operator says its member numbers are the same set.

Storing a manifest suspends every open capability it lists that grew looser,
records it as `system`, and leaves the others alone; one not listed is not
loosened and keeps its row, compared again when it comes back.

What a bot may use now is read from the database each time, never through the
bots' and channels' cache of a few seconds (I-8), so that closing, tightening
or disabling counts from the next call on. A capability is usable when every
condition 15.8 lists holds; the bot's own list is the `capabilities` its
stored configuration holds, guarded here, as only importing checks it. Whether
the customer's identity is sent is never what a manifest says of itself: only
the integration that knows the tenant's members gets it, and only while its
manifest says it issues web chat tokens. The keys are app.integrations.service's
to open. Each one usable carries its input schema as the manifest's text has it
and the restricted kinds the operator opened, for app.services.webchat_query
(15.15, CHAT-TASK-214).

DESIGN_CAPABILITY_PACKS.md 7 and 14.5 (CHAT-TASK-245): `off_whatsapp` is
what app.tenancy.service judges, at both ends, whether a bot listing
capabilities may answer on WhatsApp by: each one it lists must be in the
stored manifest of the tenant's integration of its kind, not verifying, and
given on WhatsApp by app.integrations.packs' `on_whatsapp` at the level in
effect. The integration disabled, or the capability not open yet, is no
matter: each use is judged again (14.1). Nothing is written.

DESIGN_CONTACT_FORM.md 6 and 12.7 (CHAT-TASK-234): `contact` is reviewed
too, so every review code changed once. Opening records the capability's
`address_rule` as `opened_address`, None for any but a contact role. Asking
for more of an address than on opening, or any when none was recorded, is
looser, and its suspension records `address`. A contact role with no right
`contact` now, or a reserved name among its inputs, is `contact_unready`:
not usable, not suspended, usable again once the manifest is put right.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.integrations import client
from app.integrations import manifest as manifests
from app.integrations import packs as pack_rules
from app.integrations import service as integrations
from app.tenancy import service
from app.tenancy.models import Bot, IntegrationAcceptance, IntegrationCapability

logger = logging.getLogger(__name__)

CAPABILITY = IntegrationCapability.__table__
ACCEPTANCE = IntegrationAcceptance.__table__
BOT = Bot.__table__
TENANT = integrations.TENANT
INTEGRATION = integrations.INTEGRATION
ACTION = integrations.ACTION
CONFIG_CHANGE = integrations.CONFIG_CHANGE

# Who a capability stopped for loosening is recorded as (15.8).
SYSTEM = "system"
ACTIVE = integrations.ACTIVE

# What the review code is made from, as the manifest's text has them (15.8); one not written is null.
REVIEWED_FIELDS = (
    "name", "title", "description", "risk", "requires_customer", "confirmable", "input_schema", "role", "contact",
)
REVIEW_CODE_DIGITS = 12
REVIEW_CODE = re.compile(rf"[0-9a-f]{{{REVIEW_CODE_DIGITS}}}")
# The contract's capability name (SUPPORT_CONTRACT_V1.md section 3), its column's length at most.
CAPABILITY_NAME = re.compile(rf"[a-z][a-z0-9_]{{2,{CAPABILITY.c.name.type.length - 1}}}")
# A UTF-16 half with no other half: what JSON's \\ud800 decodes to, and what UTF-8 cannot encode.
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
REPLACEMENT = "�"

# Where a bot's stored configuration lists its capabilities, and how many of them are taken (15.8, 15.9).
BOT_CAPABILITIES = "capabilities"
MAX_BOT_CAPABILITIES = 20

# Said whenever a capability needing a member is shown or opened (15.8).
TOKEN_REMINDER = "the website's member tokens must be issued by this system"

# Why a capability cannot be used now, in the operator's list, in this order (15.8).
TENANT_INACTIVE = "tenant_inactive"
INTEGRATION_DISABLED = "integration_disabled"
NO_MANIFEST = "no_manifest"
NOT_IN_MANIFEST = "not_in_manifest"
NOT_OPEN = "not_open"
SUSPENDED = "suspended"
VERIFIES = "verifies"
LOCAL_TOOL = "local_tool"
NOT_MEMBER_SYSTEM = "not_member_system"
NO_WEBCHAT_TOKEN = "no_webchat_token"
# A contact role's `contact` missing or wrong now, or a reserved name in its inputs (DESIGN_CONTACT_FORM.md 12.7).
CONTACT_UNREADY = "contact_unready"

# Why a capability cannot be opened now (DESIGN_CAPABILITY_PACKS.md 13.4), apart from why it cannot be used.
PACK_NOT_READY = pack_rules.PACK_NOT_READY
NOT_RUN = pack_rules.NOT_RUN
ADDRESS_CHANGED = pack_rules.ADDRESS_CHANGED
TENANT_REF_CHANGED = pack_rules.TENANT_REF_CHANGED
DEFINITION_CHANGED = pack_rules.DEFINITION_CHANGED
ACCEPTANCE_FAILED = pack_rules.ACCEPTANCE_FAILED
ACCEPTANCE_UNVERIFIED = pack_rules.ACCEPTANCE_UNVERIFIED
NEEDS_OUTSIDE_PACKS = pack_rules.NEEDS_OUTSIDE_PACKS
# The ordering pack's capability's own two (DESIGN_MORE_PACKS.md 12.4): after `pack_not_ready`, before the run's.
NEEDS_CATALOG = "needs_catalog"
NEEDS_LINK_HOSTS = "needs_link_hosts"
ORDERING_NEEDS = (NEEDS_CATALOG, NEEDS_LINK_HOSTS)
UNOPENABLE = (
    PACK_NOT_READY, *ORDERING_NEEDS, *pack_rules.VOID, ACCEPTANCE_FAILED, ACCEPTANCE_UNVERIFIED, NEEDS_OUTSIDE_PACKS,
)

# What opening one with a role is refused with, by the first reason; `{pack}` is its pack.
UNOPENABLE_SAID = {
    PACK_NOT_READY: "the manifest's {pack} pack is not ready: a role is missing, twice or not as the contract has "
                    "it, and the business system must put it right",
    NEEDS_CATALOG: "the {pack} pack needs this integration's catalog pack ready, and passed in an acceptance that "
                   "still counts: put the catalog pack right first",
    NEEDS_LINK_HOSTS: "the {pack} pack needs the hosts its links may use registered: give them with integration "
                      "set-link-hosts",
    NOT_RUN: "the {pack} pack has not been through acceptance: run it, and open this once it passes",
    ADDRESS_CHANGED: "the {pack} pack's acceptance ran against another address: run it again",
    TENANT_REF_CHANGED: "the {pack} pack's acceptance ran against another tenant_ref: run it again",
    DEFINITION_CHANGED: "the {pack} pack's roles in the manifest have changed since its acceptance ran: run it again",
    ACCEPTANCE_FAILED: "the {pack} pack failed its acceptance: the business system must put it right, and it run "
                       "again",
    ACCEPTANCE_UNVERIFIED: "part of the {pack} pack's acceptance could not be verified, which is not passing: "
                           "give what it needs and run it again",
}

# Why a capability a bot lists keeps the bot off WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5), in the order they
# are looked at; the last three are app.integrations.packs' `on_whatsapp`'s.
NOT_CONNECTED = "not_connected"
OFF_WHATSAPP = (NOT_CONNECTED, NO_MANIFEST, NOT_IN_MANIFEST, VERIFIES, *pack_rules.NOT_ON_WHATSAPP)
OFF_WHATSAPP_SAID = {
    NOT_CONNECTED: "the tenant has connected no business system of its kind",
    NO_MANIFEST: "its business system has no stored manifest that can be read",
    NOT_IN_MANIFEST: "the stored manifest does not list it",
    VERIFIES: "it verifies who a customer is",
    pack_rules.NOT_CATALOG: (
        "it is not for looking at products: only the catalog pack's browse, search and item roles are given on "
        "WhatsApp, not a delivery fee, an order link or one with no role"
    ),
    pack_rules.WRITES: "it writes, or is tightened to be confirmed, and WhatsApp has no confirmation card",
    pack_rules.NEEDS_CUSTOMER: "it needs to know who the customer is, which WhatsApp cannot tell yet",
}


class SameMembersUnsaid(service.Refused):
    """A member capability opened on a system that would know the tenant's members now, `same_members` unsaid.

    Its own kind only so that the operator commands can say which argument says so (15.10); refused as any other.
    """


class OutsidePacksUnsaid(service.Refused):
    """A capability with no role opened without `outside_packs` said (DESIGN_CAPABILITY_PACKS.md 3.2).

    Its own kind only so that the operator commands can say which argument says so; refused as any other.
    """


@dataclass(frozen=True)
class CapabilityView:
    """One capability for the operator: the manifest's and the row's, either of which may be missing.

    `risk` is the manifest's level and `effective_risk` the one in effect with
    the row's tightening; both, with the title, description, input schema (its
    text, as written) and review code, are None when the manifest does not list
    it. `unusable` is every reason it cannot be used now, empty for none; a bot
    listing it or not is not said, as the list is no bot's.

    `role` is the role the manifest gives it and `pack` that role's pack, None
    for none; `opened_role` the one it was opened with. `unopenable` is every
    reason it cannot be opened now (DESIGN_CAPABILITY_PACKS.md 13.4), empty
    when the manifest does not list it: apart from `unusable`, as an open one
    is used whatever it says.

    `address_rule` is whether the manifest asks for an address now, None for
    any but a contact role or one whose `contact` is missing or wrong;
    `opened_address` the one it was opened with (DESIGN_CONTACT_FORM.md 12.7).
    """

    name: str
    enabled: bool
    tightened: bool
    suspended_at: datetime | None
    opened_risk: str | None
    opened_requires_customer: bool | None
    risk: str | None
    effective_risk: str | None
    requires_customer: bool | None
    title: manifests.Title | None
    description: str | None
    input_schema: str | None
    review_code: str | None
    unusable: tuple[str, ...]
    role: str | None = None
    pack: str | None = None
    opened_role: str | None = None
    unopenable: tuple[str, ...] = ()
    address_rule: str | None = None
    opened_address: str | None = None


@dataclass(frozen=True)
class Review:
    """What is shown before a capability is opened: its view, and what the operator must be told (15.8).

    `asks_same_members` is whether opening it now needs `same_members` said.
    """

    capability: CapabilityView
    notes: tuple[str, ...]
    asks_same_members: bool = False


@dataclass(frozen=True)
class Usable:
    """One capability a bot may use now (15.8); the repr shows neither the address nor the manifest's text.

    `capability` is what the stored manifest lists, `effective_risk` its level
    with the row's tightening and `requires_customer` whether it needs a member
    now. `sends_customer` is whether the customer's identity goes with a
    request: only to the integration that knows the tenant's members, while its
    manifest says it issues web chat tokens.

    `input_schema` is the capability's input schema as the manifest's text has
    it, as `schema_text` gives it: the parsed one has lost its properties'
    descriptions, which the model reads (15.15). `allowed_restricted` is the
    restricted kinds the operator opened on the integration, empty for none.

    `address_rule` is whether the customer's form asks for an address, as the
    manifest stored now has it: None for any but a contact role, which then
    needs no form (DESIGN_CONTACT_FORM.md 12.7).
    """

    integration_id: int
    public_id: str
    kind: str
    base_url: str = field(repr=False)
    tenant_ref: str
    name: str
    capability: manifests.Capability = field(repr=False)
    effective_risk: str
    requires_customer: bool
    sends_customer: bool
    input_schema: str | None = field(default=None, repr=False)
    allowed_restricted: tuple[str, ...] = ()
    address_rule: str | None = None


@dataclass(frozen=True)
class Ready:
    """One capability usable now and what a request for it needs; the repr shows neither the address nor the key."""

    capability: Usable
    endpoint: client.Endpoint


@dataclass(frozen=True)
class OffWhatsApp:
    """One capability a bot lists that keeps it off WhatsApp, and the first of `OFF_WHATSAPP` that holds."""

    name: str
    reason: str


@dataclass(frozen=True)
class _Holder:
    """An integration that knows the tenant's members, and the capabilities that make it so."""

    integration_id: int
    kind: str
    public_id: str
    names: tuple[str, ...]


# --- checks, without a database


def check_name(name: object) -> str:
    if not isinstance(name, str) or not CAPABILITY_NAME.fullmatch(name):
        raise service.Refused(
            f"a capability name is 3 to {CAPABILITY.c.name.type.length} lowercase letters, digits and underscores, "
            f"starting with a letter; got {name!r}"
        )
    return name


def check_review_code(code: object) -> str:
    if code is None:
        raise service.Refused(
            "give the capability's review code: read its title, description and input schema as listed, "
            "with the code beside them, before opening it"
        )
    if not isinstance(code, str) or not REVIEW_CODE.fullmatch(code):
        raise service.Refused(f"a review code is {REVIEW_CODE_DIGITS} lowercase hexadecimal digits; got {code!r}")
    return code


def _clean(value: Any) -> Any:
    """`value` with every lone surrogate, in its keys too, made U+FFFD, so that it encodes as UTF-8."""
    if isinstance(value, str):
        return LONE_SURROGATE.sub(REPLACEMENT, value)
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, dict):
        return {_clean(key): _clean(item) for key, item in value.items()}
    return value


def code_of(written: dict[str, Any]) -> str:
    """The review code of one capability as the manifest's text has it (15.8)."""
    fields = {name: written.get(name) for name in REVIEWED_FIELDS}
    encoded = json.dumps(_clean(fields), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:REVIEW_CODE_DIGITS]


def schema_text(written: dict[str, Any]) -> str:
    """The capability's input schema as written, its properties' descriptions with it, for the operator to read."""
    return json.dumps(_clean(written.get("input_schema")), ensure_ascii=False)


def as_written(text: str) -> dict[str, dict[str, Any]]:
    """Each capability of a manifest's text by name, as written; the text is one `read_manifest` took."""
    return {written["name"]: written for written in json.loads(text)["capabilities"]}


def contact_unready(capability: manifests.Capability) -> bool:
    """Whether a contact role's capability cannot be used as the manifest has it now (DESIGN_CONTACT_FORM.md 12.7):
    no right `contact`, or a reserved name among its inputs, as app.integrations.packs judges its pack by. Any
    other capability never is."""
    if capability.role not in pack_rules.CONTACT_ROLES:
        return False
    return (
        capability.address_rule not in pack_rules.ADDRESS_RULES
        or pack_rules._has_contact_name(capability.input_schema)
    )


def tightenable(capability: manifests.Capability) -> bool:
    """Whether tightening it means anything: a `write_low` the business system can confirm."""
    return capability.risk == manifests.WRITE_LOW and capability.confirmable


def local_tools() -> frozenset[str]:
    """The names of the local tools of both instances: a capability is never called as one of them."""
    # Imported here: at the top it would pull every tool and the sending modules in.
    from app.tools.registry import CATALOGUE, PRODUCTION_CATALOGUE

    return frozenset(CATALOGUE) | frozenset(PRODUCTION_CATALOGUE)


def bot_capabilities(config: object) -> tuple[str, ...]:
    """The capability names a bot's stored configuration lists, in its order, guarded as 15.8 has it.

    Only importing checks the configuration: one that is not a list is none, an
    entry that is not text is skipped, one twice counts once, and the first
    `MAX_BOT_CAPABILITIES` of the rest are taken.
    """
    listed = config.get(BOT_CAPABILITIES) if isinstance(config, dict) else None
    if not isinstance(listed, list):
        return ()
    return tuple(dict.fromkeys(name for name in listed if isinstance(name, str)))[:MAX_BOT_CAPABILITIES]


# --- in the caller's transaction


def _listed(row: sa.Row) -> tuple[manifests.Manifest, dict[str, dict[str, Any]]] | None:
    """The integration's stored manifest and its capabilities as written; None when none can be read."""
    read = integrations.read_stored(row.manifest, row.kind, row.public_id)
    if read is None:
        return None
    manifest, text = read
    return manifest, as_written(text)


def _find(manifest: manifests.Manifest, name: str) -> manifests.Capability | None:
    return next((capability for capability in manifest.capabilities if capability.name == name), None)


def _pack_of(capability: manifests.Capability) -> str | None:
    return pack_rules.ROLES[capability.role].pack if capability.role is not None else None


def _runs(connection: Connection, integration_id: int, lock: bool) -> dict[str, pack_rules.Run]:
    """The integration's last acceptance run of each pack, by pack; with `lock`, read under shared locks."""
    query = sa.select(ACCEPTANCE).where(ACCEPTANCE.c.integration_id == integration_id).order_by(ACCEPTANCE.c.pack)
    return {
        run.pack: pack_rules.Run(run.result, run.base_url, run.tenant_ref, run.definition)
        for run in connection.execute(integrations._shared(query, lock))
    }


def ordering_needs(
    manifest: manifests.Manifest, written: dict[str, dict[str, Any]], runs: dict[str, pack_rules.Run],
    base_url: str, tenant_ref: str, link_hosts: object,
) -> tuple[str, ...]:
    """What the ordering pack's capability needs besides its own pack (DESIGN_MORE_PACKS.md 12.4), in
    `ORDERING_NEEDS` order; empty for nothing. `manifest`, `written` and `runs` are one integration's: the
    catalog pack of another counts for nothing."""
    needs = []
    catalog = pack_rules.definition(manifest, written, pack_rules.CATALOG)
    if pack_rules.unopenable(pack_rules.CATALOG_ITEM, runs.get(pack_rules.CATALOG), base_url, tenant_ref, catalog):
        needs.append(NEEDS_CATALOG)
    if not isinstance(link_hosts, (list, tuple)) or not link_hosts:
        needs.append(NEEDS_LINK_HOSTS)
    return tuple(needs)


def _unopenable(
    row: sa.Row, manifest: manifests.Manifest, written: dict[str, dict[str, Any]],
    capability: manifests.Capability, runs: dict[str, pack_rules.Run],
) -> tuple[str, ...]:
    """Every reason the capability cannot be opened now as its role and its pack go (13.4), in `UNOPENABLE` order;
    empty for none."""
    pack = _pack_of(capability)
    if pack is None:
        return pack_rules.unopenable(None, None, row.base_url, row.tenant_ref, None)
    reasons = pack_rules.unopenable(
        capability.role, runs.get(pack), row.base_url, row.tenant_ref,
        pack_rules.definition(manifest, written, pack),
    )
    if pack != pack_rules.ORDERING:
        return reasons
    needs = ordering_needs(manifest, written, runs, row.base_url, row.tenant_ref, row.link_hosts)
    first = 1 if reasons[:1] == (PACK_NOT_READY,) else 0
    return (*reasons[:first], *needs, *reasons[first:])


def _outside_packs_asked(name: str) -> str:
    return (
        f"{name} takes no role in a pack: say that it is a function of this system's own, outside the packs "
        "(outside_packs), which records who said so and when; one that should fill a pack's role is put right by "
        "the business system instead"
    )


def _holders(connection: Connection, tenant_id: int, lock: bool) -> list[_Holder]:
    """The tenant's integrations that know its members (15.8), by id; with `lock`, read under shared locks."""
    query = (
        sa.select(CAPABILITY.c.integration_id, INTEGRATION.c.kind, INTEGRATION.c.public_id, CAPABILITY.c.name)
        .join(INTEGRATION, INTEGRATION.c.id == CAPABILITY.c.integration_id)
        .where(
            INTEGRATION.c.tenant_id == tenant_id,
            CAPABILITY.c.opened_requires_customer.is_(True),
            sa.or_(CAPABILITY.c.enabled.is_(True), CAPABILITY.c.suspended_at.is_not(None)),
        )
        .order_by(CAPABILITY.c.integration_id, CAPABILITY.c.name)
    )
    found: dict[int, list[sa.Row]] = {}
    for capability in connection.execute(integrations._shared(query, lock)):
        found.setdefault(capability.integration_id, []).append(capability)
    return [
        _Holder(integration_id, rows[0].kind, rows[0].public_id, tuple(row.name for row in rows))
        for integration_id, rows in found.items()
    ]


def _members_wrote(connection: Connection, tenant_id: int) -> bool:
    """Whether a member has written in the tenant, through any integration; read under a shared lock."""
    return connection.execute(
        sa.select(ACTION.c.id)
        .where(ACTION.c.tenant_id == tenant_id, ACTION.c.subject.is_not(None))
        .limit(1)
        .with_for_update(read=True)
    ).first() is not None


def _held_elsewhere(others: list[_Holder], whose: str) -> str:
    named = "; ".join(
        f"the {holder.kind} integration {holder.public_id} ({', '.join(holder.names)})" for holder in others
    )
    return (
        f"{named} knows the tenant's members already, and only one integration in a tenant is sent who the "
        f"customer is: close those capabilities first to open one needing a member on {whose}; {TOKEN_REMINDER}"
    )


def _same_members_asked(whose: str) -> str:
    return (
        f"members have written in this tenant, and {whose} does not know its members now: say that its member "
        "numbers are the same set as before (same_members), or a new member could see an old member's requests; "
        "member numbers that are not the same set belong under a new tenant"
    )


def _no_token(name: str, whose: str) -> str:
    return (
        f"{name} needs a member, and the manifest of {whose} does not say it issues web chat tokens "
        "(identity.webchat_token)"
    )


def _lock_capability(connection: Connection, integration_id: int, name: str) -> sa.Row | None:
    return connection.execute(
        sa.select(CAPABILITY)
        .where(CAPABILITY.c.integration_id == integration_id, CAPABILITY.c.name == name)
        .with_for_update()
    ).first()


def _value(value: Any) -> Any:
    return integrations._sql(value) if isinstance(value, datetime) else value


def _record(
    connection: Connection, *, actor: str, operation: str, tenant_id: int, capability_id: int,
    changes: dict[str, Any], at: str,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=f"{CAPABILITY.name}.{operation}",
            target_type=CAPABILITY.name,
            target_id=capability_id,
            changes=changes,
            created_at=at,
        )
    )


def _write(
    connection: Connection, *, actor: str, operation: str, tenant_id: int, current: sa.Row, values: dict[str, Any],
    noted: dict[str, Any] | None = None,
) -> service.Outcome:
    """`values` written over the capability's row and recorded, those that differ only; nothing when none does."""
    mapping = current._mapping
    changed = {column: value for column, value in values.items() if mapping[column] != value}
    if not changed:
        return service.Outcome(current.id, False)
    at = integrations._sql(integrations._now())
    connection.execute(CAPABILITY.update().where(CAPABILITY.c.id == current.id).values(**changed, updated_at=at))
    changes: dict[str, Any] = {
        column: {"from": _value(mapping[column]), "to": _value(value)} for column, value in changed.items()
    }
    _record(
        connection, actor=actor, operation=operation, tenant_id=tenant_id, capability_id=current.id,
        changes={**changes, **(noted or {})}, at=at,
    )
    return service.Outcome(current.id, True)


def open_capability(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    kind: str,
    name: str,
    review_code: str,
    tightened: bool = False,
    same_members: bool = False,
    outside_packs: bool = False,
) -> service.Outcome:
    """The capability opened as the manifest stored now has it, once its review code is that manifest's (15.8).

    Refused when the integration has no manifest that can be read or its last
    check did not succeed, the manifest does not list it, it verifies, a local
    tool has its name, it is to be tightened and cannot be; when it has no role
    and `outside_packs` is not said, or has one and it is, or its pack is not
    ready or its pack's last acceptance run does not count or did not pass
    (DESIGN_CAPABILITY_PACKS.md 13.4), the first reason said; or it needs a
    member and the manifest issues no web chat token, another integration knows
    the tenant's members, or this one would know them now in a tenant members
    have written in and `same_members` is not said. Opened, it records the
    level in effect, whether a member is needed, its role and its address
    rule, and clears its suspension; `outside_packs` goes into its
    config_change.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    name = check_name(name)
    code = check_review_code(review_code)
    tightened = service.check_flag(tightened, "tightened")
    same_members = service.check_flag(same_members, "same_members")
    outside_packs = service.check_flag(outside_packs, "outside_packs")
    tenant, row = integrations._lock_integration(connection, slug, kind)
    whose = f"the {kind} integration of the tenant {slug!r}"
    listed = _listed(row)
    if listed is None:
        raise service.Refused(f"{whose} has no manifest that can be read: fetch it")
    if row.checked_at is None:
        raise service.Refused(
            f"{whose} has not been checked since it was made or its address or tenant_ref changed: fetch the manifest"
        )
    if row.check_error is not None:
        raise service.Refused(
            f"the last check of {whose} failed ({row.check_error}): fetch the manifest again once that is put right"
        )
    manifest, written = listed
    capability = _find(manifest, name)
    if capability is None:
        raise service.Refused(f"the manifest of {whose} does not list {name}")
    if capability.verifies:
        raise service.Refused(
            f"{name} is listed in identity.verify, to verify who a customer is: the first version opens none of those"
        )
    if name in local_tools():
        raise service.Refused(f"{name} is the name of a local tool: the model could not tell the two apart")
    if tightened and not tightenable(capability):
        raise service.Refused(
            f"{name} cannot be tightened: only a {manifests.WRITE_LOW} capability the business system says is "
            "confirmable can"
        )
    noted: dict[str, Any] = {}
    pack = _pack_of(capability)
    if pack is None:
        if not outside_packs:
            raise OutsidePacksUnsaid(_outside_packs_asked(name))
        noted["outside_packs"] = True
    else:
        if outside_packs:
            raise service.Refused(
                f"{name} takes the role {capability.role} of the {pack} pack: outside_packs is said only of a "
                "capability that takes no role"
            )
        reasons = _unopenable(row, manifest, written, capability, _runs(connection, row.id, lock=True))
        if reasons:
            said = UNOPENABLE_SAID[reasons[0]].format(pack=pack)
            raise service.Refused(f"{name} of {whose} cannot be opened now ({reasons[0]}): {said}")
    if capability.requires_customer:
        if not manifest.webchat_token:
            raise service.Refused(_no_token(name, whose))
        holders = _holders(connection, tenant.id, lock=True)
        others = [holder for holder in holders if holder.integration_id != row.id]
        if others:
            raise service.Refused(_held_elsewhere(others, whose))
        if not holders and _members_wrote(connection, tenant.id):
            if not same_members:
                raise SameMembersUnsaid(_same_members_asked(whose))
            noted["same_members"] = True
    if code_of(written[name]) != code:
        raise service.Refused(
            f"the review code {code} is not that of {name} as the manifest of {whose} has it now: it has changed "
            "since it was shown, or was mistyped; read it again"
        )
    values = {
        "enabled": True,
        "tightened": tightened,
        "opened_risk": manifests.effective_risk(capability, tightened),
        "opened_requires_customer": capability.requires_customer,
        "opened_role": capability.role,
        "opened_address": capability.address_rule,
        "suspended_at": None,
    }
    current = _lock_capability(connection, row.id, name)
    if current is not None:
        return _write(
            connection, actor=actor, operation="open", tenant_id=tenant.id, current=current, values=values,
            noted={"review_code": code, **noted},
        )
    at = integrations._sql(integrations._now())
    capability_id = connection.execute(
        CAPABILITY.insert().values(integration_id=row.id, name=name, **values, created_at=at, updated_at=at)
    ).inserted_primary_key[0]
    made = {"integration_id": row.id, "name": name, **values}
    _record(
        connection, actor=actor, operation="open", tenant_id=tenant.id, capability_id=capability_id,
        changes={
            **{column: {"from": None, "to": value} for column, value in made.items() if value is not None},
            "review_code": code,
            **noted,
        },
        at=at,
    )
    return service.Outcome(capability_id, True)


def close_capability(connection: Connection, *, actor: str, slug: str, kind: str, name: str) -> service.Outcome:
    """The capability closed, its suspension cleared, all else kept; one never opened is not found."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    name = check_name(name)
    tenant, row = integrations._lock_integration(connection, slug, kind)
    current = _lock_capability(connection, row.id, name)
    if current is None:
        raise service.NotFound(f"{name} of the {kind} integration of the tenant {slug!r} has never been opened")
    return _write(
        connection, actor=actor, operation="close", tenant_id=tenant.id, current=current,
        values={"enabled": False, "suspended_at": None},
    )


def set_tightened(
    connection: Connection, *, actor: str, slug: str, kind: str, name: str, tightened: bool
) -> service.Outcome:
    """An open capability tightened or let go, its recorded level moved to the one now in effect.

    Refused when it is not open, the manifest stored now does not list it, or
    it is to be tightened and is not a confirmable `write_low`. Its pack and
    the pack's acceptance are not looked at (DESIGN_CAPABILITY_PACKS.md 13.4).
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    name = check_name(name)
    tightened = service.check_flag(tightened, "tightened")
    tenant, row = integrations._lock_integration(connection, slug, kind)
    whose = f"the {kind} integration of the tenant {slug!r}"
    current = _lock_capability(connection, row.id, name)
    if current is None or not current.enabled:
        stopped = " (it was suspended for growing looser)" if current is not None and current.suspended_at else ""
        raise service.Refused(f"{name} of {whose} is not open{stopped}: only an open one is tightened or let go")
    listed = _listed(row)
    capability = _find(listed[0], name) if listed is not None else None
    if capability is None:
        raise service.Refused(f"the manifest of {whose} does not list {name} now")
    if tightened and not tightenable(capability):
        raise service.Refused(
            f"{name} cannot be tightened: only a {manifests.WRITE_LOW} capability the business system says is "
            "confirmable can"
        )
    return _write(
        connection, actor=actor, operation="set_tightened", tenant_id=tenant.id, current=current,
        values={"tightened": tightened, "opened_risk": manifests.effective_risk(capability, tightened)},
    )


def suspend_loosened(connection: Connection, row: sa.Row, manifest: manifests.Manifest, at: str) -> tuple[str, ...]:
    """Every open capability of the integration `row` that `manifest` lists looser than it was opened, suspended.

    Run in the transaction storing the manifest, the tenant's row locked shared
    and the integration's FOR UPDATE; the capabilities are locked FOR UPDATE.
    Each is closed, its suspension's moment written, and recorded as `system`.
    The names, in the order the rows were made; logging them is the caller's,
    once committed.
    """
    listed = {capability.name: capability for capability in manifest.capabilities}
    opened = connection.execute(
        sa.select(CAPABILITY)
        .where(CAPABILITY.c.integration_id == row.id, CAPABILITY.c.enabled.is_(True))
        .order_by(CAPABILITY.c.id)
        .with_for_update()
    ).all()
    suspended = []
    for current in opened:
        capability = listed.get(current.name)
        if capability is None or not manifests.loosened(
            capability, current.tightened, current.opened_risk, current.opened_requires_customer,
            current.opened_role, current.opened_address,
        ):
            continue
        connection.execute(
            CAPABILITY.update()
            .where(CAPABILITY.c.id == current.id)
            .values(enabled=False, suspended_at=at, updated_at=at)
        )
        loosened = {
            "risk": {"from": current.opened_risk, "to": manifests.effective_risk(capability, current.tightened)},
            "requires_customer": {"from": current.opened_requires_customer, "to": capability.requires_customer},
        }
        if current.opened_role is not None and capability.role != current.opened_role:
            # A role gone or another (DESIGN_CAPABILITY_PACKS.md 3.2).
            loosened["role"] = {"from": current.opened_role, "to": capability.role}
        if manifests.address_loosened(capability, current.opened_address):
            # More of an address asked, or one asked of one opened without (DESIGN_CONTACT_FORM.md 12.7).
            loosened["address"] = {"from": current.opened_address, "to": capability.address_rule}
        _record(
            connection, actor=SYSTEM, operation="suspend", tenant_id=row.tenant_id, capability_id=current.id,
            changes={
                "enabled": {"from": True, "to": False},
                "suspended_at": {"from": None, "to": at},
                "loosened": loosened,
            },
            at=at,
        )
        suspended.append(current.name)
    return tuple(suspended)


# --- reading


def list_capabilities(connection: Connection, slug: str, kind: str, *, lock: bool = False) -> list[CapabilityView]:
    """Every capability the stored manifest lists, in its order, and then each only in the database, by name.

    Read now; with `lock`, the tenant, the integration, the capabilities and the
    acceptance runs under shared locks, in that order.
    """
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    tenant = connection.execute(integrations._shared(sa.select(TENANT).where(TENANT.c.slug == slug), lock)).first()
    if tenant is None:
        raise service.NotFound(f"no tenant has the slug {slug!r}")
    row = connection.execute(
        integrations._shared(
            sa.select(INTEGRATION).where(INTEGRATION.c.tenant_id == tenant.id, INTEGRATION.c.kind == kind), lock
        )
    ).first()
    if row is None:
        raise service.NotFound(f"the tenant {slug!r} has no {kind} integration")
    stored = {
        current.name: current
        for current in connection.execute(
            integrations._shared(
                sa.select(CAPABILITY).where(CAPABILITY.c.integration_id == row.id).order_by(CAPABILITY.c.name), lock
            )
        )
    }
    knows_members = any(holder.integration_id == row.id for holder in _holders(connection, tenant.id, lock))
    listed = _listed(row)
    manifest, written = listed if listed is not None else (None, {})
    runs = _runs(connection, row.id, lock) if manifest is not None else {}
    names = [capability.name for capability in manifest.capabilities] if manifest is not None else []
    names += [name for name in stored if name not in names]
    tools = local_tools()
    views = []
    for name in names:
        current = stored.get(name)
        capability = _find(manifest, name) if manifest is not None else None
        tightened = bool(current.tightened) if current is not None else False
        enabled = bool(current.enabled) if current is not None else False
        suspended_at = current.suspended_at if current is not None else None
        unusable = []
        if tenant.status != ACTIVE:
            unusable.append(TENANT_INACTIVE)
        if row.status != ACTIVE:
            unusable.append(INTEGRATION_DISABLED)
        if manifest is None:
            unusable.append(NO_MANIFEST)
        elif capability is None:
            unusable.append(NOT_IN_MANIFEST)
        if suspended_at is not None:
            unusable.append(SUSPENDED)
        elif not enabled:
            unusable.append(NOT_OPEN)
        if capability is not None and capability.verifies:
            unusable.append(VERIFIES)
        if name in tools:
            unusable.append(LOCAL_TOOL)
        if capability is not None and capability.requires_customer:
            if not knows_members:
                unusable.append(NOT_MEMBER_SYSTEM)
            if not manifest.webchat_token:
                unusable.append(NO_WEBCHAT_TOKEN)
        if capability is not None and contact_unready(capability):
            unusable.append(CONTACT_UNREADY)
        views.append(
            CapabilityView(
                name=name,
                enabled=enabled,
                tightened=tightened,
                suspended_at=suspended_at,
                opened_risk=current.opened_risk if current is not None else None,
                opened_requires_customer=current.opened_requires_customer if current is not None else None,
                risk=capability.risk if capability is not None else None,
                effective_risk=manifests.effective_risk(capability, tightened) if capability is not None else None,
                requires_customer=capability.requires_customer if capability is not None else None,
                title=capability.title if capability is not None else None,
                description=capability.description if capability is not None else None,
                input_schema=schema_text(written[name]) if capability is not None else None,
                review_code=code_of(written[name]) if capability is not None else None,
                unusable=tuple(unusable),
                role=capability.role if capability is not None else None,
                pack=_pack_of(capability) if capability is not None else None,
                opened_role=current.opened_role if current is not None else None,
                unopenable=(
                    _unopenable(row, manifest, written, capability, runs) if capability is not None else ()
                ),
                address_rule=capability.address_rule if capability is not None else None,
                opened_address=current.opened_address if current is not None else None,
            )
        )
    return views


def review(connection: Connection, slug: str, kind: str, name: str) -> Review:
    """One capability as the list has it, and what to tell the operator before it is opened.

    For one needing a member: that the website's tokens must be this system's;
    which integration knows the tenant's members already, if another does; and
    that `same_members` will be asked, if it will. Nothing is written.
    """
    name = check_name(name)
    views = {view.name: view for view in list_capabilities(connection, slug, kind)}
    view = views.get(name)
    if view is None:
        raise service.NotFound(f"the {kind} integration of the tenant {slug!r} has no capability {name}")
    notes = []
    asks_same_members = False
    if view.requires_customer:
        whose = f"the {kind} integration of the tenant {slug!r}"
        tenant_id, integration_id = connection.execute(
            sa.select(INTEGRATION.c.tenant_id, INTEGRATION.c.id)
            .join(TENANT, TENANT.c.id == INTEGRATION.c.tenant_id)
            .where(TENANT.c.slug == slug, INTEGRATION.c.kind == kind)
        ).one()
        holders = _holders(connection, tenant_id, lock=False)
        others = [holder for holder in holders if holder.integration_id != integration_id]
        notes.append(f"{name} needs a member: {TOKEN_REMINDER}")
        if NO_WEBCHAT_TOKEN in view.unusable:
            notes.append(_no_token(name, whose))
        if others:
            notes.append(_held_elsewhere(others, whose))
        elif not holders and connection.execute(
            sa.select(ACTION.c.id).where(ACTION.c.tenant_id == tenant_id, ACTION.c.subject.is_not(None)).limit(1)
        ).first() is not None:
            notes.append(_same_members_asked(whose))
            asks_same_members = True
    return Review(view, tuple(notes), asks_same_members)


# --- what a bot may use now


def _tenant_and_bot(connection: Connection, tenant_id: int, bot_id: int, lock: bool) -> tuple[sa.Row, sa.Row]:
    """The tenant and then its bot, read now; with `lock`, under shared locks, in that order."""
    tenant = connection.execute(
        integrations._shared(sa.select(TENANT.c.id, TENANT.c.status).where(TENANT.c.id == tenant_id), lock)
    ).first()
    if tenant is None:
        raise service.NotFound(f"no tenant has the id {tenant_id!r}")
    bot = connection.execute(
        integrations._shared(
            sa.select(BOT.c.id, BOT.c.status, BOT.c.config).where(BOT.c.id == bot_id, BOT.c.tenant_id == tenant_id),
            lock,
        )
    ).first()
    if bot is None:
        raise service.NotFound(f"the tenant with the id {tenant_id!r} has no bot with the id {bot_id!r}")
    return tenant, bot


def _tenant_capabilities(connection: Connection, tenant_id: int, lock: bool) -> list[sa.Row]:
    """Every capability row of the tenant's integrations, by id; with `lock`, those rows only, under shared locks.

    The integrations are named in a subquery, which a locking read does not lock.
    """
    mine = sa.select(INTEGRATION.c.id).where(INTEGRATION.c.tenant_id == tenant_id)
    return connection.execute(
        integrations._shared(
            sa.select(CAPABILITY).where(CAPABILITY.c.integration_id.in_(mine)).order_by(CAPABILITY.c.id), lock
        )
    ).all()


def _member_system(rows: list[sa.Row]) -> int | None:
    """The id of the integration that knows the tenant's members (15.8), from all the tenant's capability rows.

    None when none does. Opening never leaves two; were there two, neither is
    taken: a member number sent to another system is someone else's there.
    """
    holders = {
        current.integration_id
        for current in rows
        if current.opened_requires_customer and (current.enabled or current.suspended_at is not None)
    }
    return next(iter(holders)) if len(holders) == 1 else None


def _allowed_restricted(stored: object) -> tuple[str, ...]:
    """The restricted kinds the integration's row says were opened; none written, or not a list, is none."""
    if not isinstance(stored, list):
        return ()
    return tuple(dict.fromkeys(kind for kind in stored if isinstance(kind, str)))


def _judge(
    row: sa.Row, listed: tuple[manifests.Manifest, dict[str, dict[str, Any]]] | None, current: sa.Row,
    member_system: int | None, tools: frozenset[str],
) -> Usable | None:
    """The capability row `current` of the integration `row` as usable now, or None.

    `listed` is the integration's stored manifest and its capabilities as
    written, `_listed`'s. Every condition of 15.8 but the tenant's, the bot's
    and the bot's list, which are the callers': the integration enabled, the
    capability open, listed and not verifying, no looser by the manifest stored
    now than when it was opened, no local tool's name; needing a member, the
    integration the member system and its manifest issuing web chat tokens;
    a contact role's `contact` right (DESIGN_CONTACT_FORM.md 12.7).
    """
    if row.status != ACTIVE or not current.enabled or listed is None:
        return None
    manifest, written = listed
    capability = _find(manifest, current.name)
    if capability is None or capability.verifies or current.name in tools:
        return None
    if manifests.loosened(
        capability, current.tightened, current.opened_risk, current.opened_requires_customer, current.opened_role,
        current.opened_address,
    ):
        return None
    if contact_unready(capability):
        return None
    sends_customer = row.id == member_system and manifest.webchat_token
    if capability.requires_customer and not sends_customer:
        return None
    return Usable(
        integration_id=row.id,
        public_id=row.public_id,
        kind=row.kind,
        base_url=row.base_url,
        tenant_ref=row.tenant_ref,
        name=current.name,
        capability=capability,
        effective_risk=manifests.effective_risk(capability, current.tightened),
        requires_customer=capability.requires_customer,
        sends_customer=sends_customer,
        input_schema=schema_text(written[current.name]),
        allowed_restricted=_allowed_restricted(row.allowed_restricted),
        address_rule=capability.address_rule,
    )


def usable_capabilities(connection: Connection, *, tenant_id: int, bot_id: int) -> list[Usable]:
    """Every capability the bot may use now, in the order its configuration lists them (15.8).

    Read now, never through a cache (I-8); empty while the tenant or the bot is
    not active. Not found when the tenant has no bot with this id.
    """
    tenant, bot = _tenant_and_bot(connection, tenant_id, bot_id, lock=False)
    names = bot_capabilities(bot.config)
    if tenant.status != ACTIVE or bot.status != ACTIVE or not names:
        return []
    rows = _tenant_capabilities(connection, tenant_id, lock=False)
    member_system = _member_system(rows)
    named: dict[str, list[sa.Row]] = {}
    for current in rows:
        if current.name in names:
            named.setdefault(current.name, []).append(current)
    wanted = {current.integration_id for listed in named.values() for current in listed}
    found = (
        connection.execute(sa.select(INTEGRATION).where(INTEGRATION.c.id.in_(wanted))).all() if wanted else []
    )
    integrations_by_id = {row.id: (row, _listed(row)) for row in found}
    tools = local_tools()
    usable = []
    for name in names:
        for current in named.get(name, ()):
            row, listed = integrations_by_id[current.integration_id]
            judged = _judge(row, listed, current, member_system, tools)
            if judged is not None:
                usable.append(judged)
                break
    return usable


def usable_capability(
    connection: Connection, *, tenant_id: int, bot_id: int, name: str, lock: bool = False
) -> Ready | None:
    """The one capability if the bot may use it now, with what a request for it needs; None when it may not.

    Asked before each request is sent, read now (I-8). With `lock`, the tenant,
    the bot, the integration, every capability of the tenant -- to judge which
    integration knows its members; those rows only, no other integration's --
    and the key are read under shared locks, in that order; the caller holding
    the integration already is no matter. No current outbound key, or one that
    cannot be opened, is None too, and logged as an error naming the
    integration and the capability only. Not found when the tenant has no bot
    with this id.
    """
    tenant, bot = _tenant_and_bot(connection, tenant_id, bot_id, lock)
    if tenant.status != ACTIVE or bot.status != ACTIVE or name not in bot_capabilities(bot.config):
        return None
    # A capability's name starts with its kind and an underscore, and a kind has none.
    kind = name.partition("_")[0]
    row = connection.execute(
        integrations._shared(
            sa.select(INTEGRATION).where(INTEGRATION.c.tenant_id == tenant_id, INTEGRATION.c.kind == kind), lock
        )
    ).first()
    if row is None:
        return None
    rows = _tenant_capabilities(connection, tenant_id, lock)
    current = next(
        (current for current in rows if current.integration_id == row.id and current.name == name), None
    )
    if current is None:
        return None
    judged = _judge(row, _listed(row), current, _member_system(rows), local_tools())
    if judged is None:
        return None
    try:
        outbound = integrations.outbound_key(connection, row.id, lock=lock)
    except integrations.KeyUnreadable as error:
        logger.error("integration %s: %s cannot be used now: %s", row.public_id, name, error)
        return None
    if outbound is None:
        logger.error(
            "integration %s: %s cannot be used now: it has no current outbound key", row.public_id, name
        )
        return None
    return Ready(judged, outbound.endpoint)


# --- what keeps a bot off WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5)


def _off_whatsapp(
    row: sa.Row | None, listed: tuple[manifests.Manifest, dict[str, dict[str, Any]]] | None, name: str,
    tightened: bool,
) -> str | None:
    """Why the capability `name` keeps a bot off WhatsApp, the first of `OFF_WHATSAPP` that holds; None for nothing.

    `row` is the tenant's integration of its kind, None for none, and `listed` its stored manifest, `_listed`'s.
    """
    if row is None:
        return NOT_CONNECTED
    if listed is None:
        return NO_MANIFEST
    capability = _find(listed[0], name)
    if capability is None:
        return NOT_IN_MANIFEST
    if capability.verifies:
        return VERIFIES
    return pack_rules.on_whatsapp(
        capability.role, manifests.effective_risk(capability, tightened), capability.requires_customer
    )


def off_whatsapp(
    connection: Connection, *, tenant_id: int, names: Sequence[str], lock: bool
) -> tuple[OffWhatsApp, ...]:
    """Each of `names`, the capabilities a bot's configuration lists, that keeps the bot off WhatsApp, in their
    order and each once; empty when none does (14.5).

    Each is judged by the tenant's integration of its kind, disabled or not,
    and the manifest stored now; another tenant's is never looked at. Its
    level is the one in effect with its row's tightening, one never opened
    untightened; open or not is no matter. With `lock`, the integrations and
    then their capabilities' rows are read under shared locks, the caller
    holding the tenant's row already; without, plain reads.
    """
    wanted = tuple(dict.fromkeys(names))
    if not wanted:
        return ()
    # A capability's name starts with its kind and an underscore, and a kind has none.
    kinds = sorted({name.partition("_")[0] for name in wanted})
    rows = connection.execute(
        integrations._shared(
            sa.select(INTEGRATION)
            .where(INTEGRATION.c.tenant_id == tenant_id, INTEGRATION.c.kind.in_(kinds))
            .order_by(INTEGRATION.c.id),
            lock,
        )
    ).all()
    tightened: dict[tuple[int, str], bool] = {}
    if rows:
        query = (
            sa.select(CAPABILITY.c.integration_id, CAPABILITY.c.name, CAPABILITY.c.tightened)
            .where(CAPABILITY.c.integration_id.in_([row.id for row in rows]), CAPABILITY.c.name.in_(wanted))
            .order_by(CAPABILITY.c.id)
        )
        for current in connection.execute(integrations._shared(query, lock)):
            tightened[(current.integration_id, current.name)] = bool(current.tightened)
    by_kind = {row.kind: (row, _listed(row)) for row in rows}
    off = []
    for name in wanted:
        row, listed = by_kind.get(name.partition("_")[0], (None, None))
        reason = _off_whatsapp(
            row, listed, name, tightened.get((row.id, name), False) if row is not None else False
        )
        if reason is not None:
            off.append(OffWhatsApp(name, reason))
    return tuple(off)
