"""Opening a business system's capabilities one by one, and stopping one that grew looser (CHAT-TASK-186).

DESIGN_INTEGRATION.md 3.2 (I-2, I-3), 3.3 and 15.8, and the rules common to
15.7 to 15.14. Three writes -- opening a capability, closing it and tightening
or letting it go -- the operator's list, and `suspend_loosened`, which
app.integrations.service runs in the transaction that stores a manifest. What
a bot may use at this moment is CHAT-TASK-187's. Nothing but the tests and the
manifest's storing calls this yet.

As app.integrations.service: every write runs on the caller's Connection, in
the caller's transaction, neither commits nor rolls back, locks the tenant's
row FOR UPDATE, then the integration's, then the capability's, and judges on
locking reads after that. A change writes one config_change row; nothing that
changes nothing writes anything. Moments are the application's.

A capability new in a manifest is off (I-2): it has no row until it is opened.
Opening needs its review code, the first 12 hexadecimal digits of the SHA-256
of seven of its fields as the manifest's text has them -- the text, because
the parsed input schema has lost its properties' descriptions, which the model
reads too -- and is refused unless that is the code of the manifest stored
now. It records the level in effect and whether a customer is needed (I-3);
tightened or not is what this opening says, never what an earlier one did.
The levels and loosening are app.integrations.manifest's `effective_risk` and
`loosened`.

One integration in a tenant is sent a customer's identity: the one with a
capability opened as needing a member that is open now or was suspended for
loosening, disabled or not. Another one's member capability is refused while
it is; and an integration that is not it yet, in a tenant members have written
in, only when the operator says its member numbers are the same set.

Storing a manifest suspends every open capability it lists that grew looser,
records it as `system`, and leaves the others alone; one not listed is not
loosened and keeps its row, compared again when it comes back.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.integrations import manifest as manifests
from app.integrations import service as integrations
from app.tenancy import service
from app.tenancy.models import IntegrationCapability

CAPABILITY = IntegrationCapability.__table__
TENANT = integrations.TENANT
INTEGRATION = integrations.INTEGRATION
ACTION = integrations.ACTION
CONFIG_CHANGE = integrations.CONFIG_CHANGE

# Who a capability stopped for loosening is recorded as (15.8).
SYSTEM = "system"
ACTIVE = integrations.ACTIVE

# What the review code is made from, as the manifest's text has them (15.8); one not written is null.
REVIEWED_FIELDS = ("name", "title", "description", "risk", "requires_customer", "confirmable", "input_schema")
REVIEW_CODE_DIGITS = 12
REVIEW_CODE = re.compile(rf"[0-9a-f]{{{REVIEW_CODE_DIGITS}}}")
# The contract's capability name (SUPPORT_CONTRACT_V1.md section 3), its column's length at most.
CAPABILITY_NAME = re.compile(rf"[a-z][a-z0-9_]{{2,{CAPABILITY.c.name.type.length - 1}}}")
# A UTF-16 half with no other half: what JSON's \\ud800 decodes to, and what UTF-8 cannot encode.
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
REPLACEMENT = "�"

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


@dataclass(frozen=True)
class CapabilityView:
    """One capability for the operator: the manifest's and the row's, either of which may be missing.

    `risk` is the manifest's level and `effective_risk` the one in effect with
    the row's tightening; both, with the title, description, input schema (its
    text, as written) and review code, are None when the manifest does not list
    it. `unusable` is every reason it cannot be used now, empty for none; a bot
    listing it or not is not said, as the list is no bot's.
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


@dataclass(frozen=True)
class Review:
    """What is shown before a capability is opened: its view, and what the operator must be told (15.8)."""

    capability: CapabilityView
    notes: tuple[str, ...]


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


def tightenable(capability: manifests.Capability) -> bool:
    """Whether tightening it means anything: a `write_low` the business system can confirm."""
    return capability.risk == manifests.WRITE_LOW and capability.confirmable


def local_tools() -> frozenset[str]:
    """The names of the local tools of both instances: a capability is never called as one of them."""
    # Imported here: at the top it would pull every tool and the sending modules in.
    from app.tools.registry import CATALOGUE, PRODUCTION_CATALOGUE

    return frozenset(CATALOGUE) | frozenset(PRODUCTION_CATALOGUE)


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
) -> service.Outcome:
    """The capability opened as the manifest stored now has it, once its review code is that manifest's (15.8).

    Refused when the integration has no manifest that can be read or its last
    check did not succeed, the manifest does not list it, it verifies, a local
    tool has its name, it is to be tightened and cannot be, or it needs a
    member and the manifest issues no web chat token, another integration knows
    the tenant's members, or this one would know them now in a tenant members
    have written in and `same_members` is not said. Opened, it records the
    level in effect and whether a member is needed, and clears its suspension.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    name = check_name(name)
    code = check_review_code(review_code)
    tightened = service.check_flag(tightened, "tightened")
    same_members = service.check_flag(same_members, "same_members")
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
    if capability.requires_customer:
        if not manifest.webchat_token:
            raise service.Refused(_no_token(name, whose))
        holders = _holders(connection, tenant.id, lock=True)
        others = [holder for holder in holders if holder.integration_id != row.id]
        if others:
            raise service.Refused(_held_elsewhere(others, whose))
        if not holders and _members_wrote(connection, tenant.id):
            if not same_members:
                raise service.Refused(_same_members_asked(whose))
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
    it is to be tightened and is not a confirmable `write_low`.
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
            capability, current.tightened, current.opened_risk, current.opened_requires_customer
        ):
            continue
        connection.execute(
            CAPABILITY.update()
            .where(CAPABILITY.c.id == current.id)
            .values(enabled=False, suspended_at=at, updated_at=at)
        )
        _record(
            connection, actor=SYSTEM, operation="suspend", tenant_id=row.tenant_id, capability_id=current.id,
            changes={
                "enabled": {"from": True, "to": False},
                "suspended_at": {"from": None, "to": at},
                "loosened": {
                    "risk": {"from": current.opened_risk,
                             "to": manifests.effective_risk(capability, current.tightened)},
                    "requires_customer": {"from": current.opened_requires_customer,
                                          "to": capability.requires_customer},
                },
            },
            at=at,
        )
        suspended.append(current.name)
    return tuple(suspended)


# --- reading


def list_capabilities(connection: Connection, slug: str, kind: str, *, lock: bool = False) -> list[CapabilityView]:
    """Every capability the stored manifest lists, in its order, and then each only in the database, by name.

    Read now; with `lock`, the tenant, the integration and the capabilities under shared locks, in that order.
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
    return Review(view, tuple(notes))
