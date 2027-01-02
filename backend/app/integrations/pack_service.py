"""Which packs an integration should have, which restricted categories it opens, and its packs' status.

CHAT-TASK-203. DESIGN_CAPABILITY_PACKS.md 3.2, 13.5 and 13.6; SUPPORT_CONTRACT_V1.md
12.5. Three writes -- the packs it should have, the restricted categories
opened and one pack's acceptance run (CHAT-TASK-206) -- and `pack_status`, the
read the `integration packs` command and the self-service pages to come both
show (DESIGN_INDUSTRIES.md 13): what to judge and what to say is here, never in
a command.

`store_acceptance` is given what the run started from: the address, the
tenant_ref and the pack's definition then, and when it started; for the
ordering pack the link hosts then too (CHAT-TASK-213). Under the locks it
compares them with the integration's now, never `manifest_at`, which every
hourly fetch moves: one that differs, a manifest that cannot be read or a pack
no longer ready, is not stored, and said to need running again. Nor is
a run older than the one stored. Otherwise the pack's one row is written over,
and one config_change says only the pack and its result. A pack not stored is
an answer, not a refusal, so that the run's other packs are stored all the
same.

As app.integrations.service: every write runs on the caller's Connection, in
the caller's transaction, neither commits nor rolls back, locks the tenant's
row FOR UPDATE and then the integration's, and writes one config_change row
only when something changed. Both lists are taken without repeats and stored
in a fixed order, so a list only in another order is no change; an empty list
is written, and is not the same as one never written (None).

`set_link_hosts` (CHAT-TASK-211, DESIGN_MORE_PACKS.md 12.4) writes the hosts
an order link may use: 1 to 5 whole lowercase domain names, each once, in
alphabetical order, or none, cleared; cleared is NULL, as never written. A
change deletes the integration's `ordering` acceptance run in the same
transaction, so that it is run again, and its config_change names the pack
voided; no other pack's run is touched. A disabled integration, or one whose
packs do not name `ordering`, is written all the same.

The status is, for each pack the integration should have or its manifest has:
whether it should, whether the manifest has it, 13.1's problems, the last
acceptance run's result and time, whether that run still counts (13.4's
reasons, then its result) and which capabilities of it are open; for the
ordering pack, before its run's reasons, app.integrations.capabilities'
`ordering_needs`. The link hosts registered are the integration's. A manifest
that cannot be read is said, never raised: then only whether each pack should
be there and its last run are given, and whether the run counts is not known.

Every problem is an `Issue`: a stable code and its parameters. `explain` gives
it in Chinese and English for a shop owner who knows nothing of programs: what
is missing and who is to put it right. An explanation is built only from this
module's own words, the roles' and packs' plain names and numbers: nothing the
business system wrote, no place, no code, no technical word. Every code of
13.1, 13.4 and 13.6's table has both, written here once; 204 to 206 add none,
211 the two reasons the ordering pack's capability cannot be opened, 212
DESIGN_MORE_PACKS.md 12.5's codes and check 11's `not_applicable`, 233
DESIGN_CONTACT_FORM.md 12.6's two problems of a contact role, 240 12.11's
`preview_untested`. A code
said both as a reason and by a check, `needs_catalog`, is one code with one
explanation.
"""
from __future__ import annotations

import ipaddress
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.integrations import answers, capabilities
from app.integrations import manifest as manifests
from app.integrations import packs as pack_rules
from app.integrations import service as integrations
from app.tenancy import service
from app.tenancy.models import OPENABLE_RESTRICTED, IntegrationAcceptance, IntegrationCapability

TENANT = integrations.TENANT
INTEGRATION = integrations.INTEGRATION
CAPABILITY = IntegrationCapability.__table__
ACCEPTANCE = IntegrationAcceptance.__table__

PACKS = pack_rules.PACKS
EXPECTED_PACKS = "expected_packs"
ALLOWED_RESTRICTED = "allowed_restricted"
LINK_HOSTS = "link_hosts"
# The hosts an order link may use (DESIGN_MORE_PACKS.md 12.4): at most this many, counted without repeats.
MAX_LINK_HOSTS = 5
MAX_HOST = 253
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# Never opened (SUPPORT_CONTRACT_V1.md 12.5).
FORBIDDEN = tuple(sorted(answers.FORBIDDEN))

# The status's own codes: of the integration, and then of one pack.
EXPECTED_UNSET = "expected_unset"
NO_MANIFEST = "no_manifest"
IGNORED = "ignored"
PACK_MISSING = "pack_missing"
PACK_UNEXPECTED = "pack_unexpected"
VALIDITY_UNKNOWN = "validity_unknown"
STATUS_CODES = (EXPECTED_UNSET, NO_MANIFEST, IGNORED, PACK_MISSING, PACK_UNEXPECTED, VALIDITY_UNKNOWN)
# What `PackStatus.void` is while the manifest cannot be read.
UNKNOWN = "unknown"

# An acceptance run's results, and why one is not stored: those of `pack_rules.void`, the link hosts changed
# (the ordering pack's only, DESIGN_MORE_PACKS.md 12.5), or a later run stored.
RESULTS = (pack_rules.PASSED, pack_rules.FAILED, pack_rules.UNVERIFIED)
LINK_HOSTS_CHANGED = "link_hosts_changed"
NEWER_RUN = "newer_run"
NOT_STORED = (pack_rules.ADDRESS_CHANGED, pack_rules.TENANT_REF_CHANGED, pack_rules.DEFINITION_CHANGED,
              LINK_HOSTS_CHANGED, NEWER_RUN)
DEFINITION = re.compile(r"[0-9a-f]{64}")

# 13.1's problems, in their order, and then DESIGN_CONTACT_FORM.md 12.6's two (CHAT-TASK-233).
PROBLEM_CODES = (
    pack_rules.ROLE_MISSING, pack_rules.ROLE_TWICE, pack_rules.WRONG_LEVEL, pack_rules.WRONG_CUSTOMER,
    pack_rules.INPUT_MISSING, pack_rules.INPUT_EXTRA, pack_rules.CONTACT_MISSING, pack_rules.CONTACT_IN_INPUT,
)
# 13.6's table, every code an acceptance check may give, with its parameters.
ACCEPTANCE_PARAMS: dict[str, tuple[str, ...]] = {
    "bad_answer": ("where",),
    "error_answer": ("error",),
    "unreachable": ("kind",),
    "not_reached": (),
    "too_many_calls": (),
    "duplicates": ("count",),
    "count_mismatch": ("expected", "found"),
    "forbidden_goods": ("count",),
    "incomplete": (),
    "item_wrong": ("count", "of"),
    "search_missed": ("count", "of"),
    "no_suggestions": (),
    "uncategorised": ("count", "of"),
    "no_stock": (),
    "no_test_members": (),
    "identity_not_asked": (),
    "own_order_missing": (),
    "other_order_missing": (),
    "other_order_seen": (),
    "wrong_error": ("expected", "found"),
    "needs_orders": (),
    "needs_refund": (),
    "preview_refused": ("error",),
    "request_created": (),
    "slow": ("seconds",),
    # DESIGN_MORE_PACKS.md 12.5's table (CHAT-TASK-212); `needs_catalog` is also why the ordering pack's
    # capability cannot be opened, one code with one explanation.
    "no_places": (),
    "not_served": (),
    "served": (),
    "needs_catalog": (),
    "no_link": ("count", "of"),
    "link_host": ("count", "of"),
    "link_not_opened": ("count", "of"),
    "link_expiry": ("count", "of"),
    "link_given": (),
    # Check 11's result for a shop delivering everywhere, its own code.
    "not_applicable": (),
    # DESIGN_CONTACT_FORM.md 12.11's only one (CHAT-TASK-240): check 18 not said.
    "preview_untested": (),
}
ACCEPTANCE_CODES = tuple(ACCEPTANCE_PARAMS)
# Each once, in this order.
CODES = tuple(dict.fromkeys((*STATUS_CODES, *PROBLEM_CODES, *capabilities.UNOPENABLE, *ACCEPTANCE_CODES)))


@dataclass(frozen=True)
class Issue:
    """One thing to tell: a stable code and its parameters, numbers, places and fixed words, or a capability's name."""

    code: str
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Explained:
    zh: str
    en: str


@dataclass(frozen=True)
class Ran:
    """A pack's last acceptance run as stored."""

    result: str
    base_url: str
    tenant_ref: str
    definition: str
    ran_by: str
    ran_at: datetime
    checks: Any


@dataclass(frozen=True)
class Stored:
    """What storing one pack's run came to: `why` is one of `NOT_STORED` when it was not stored, else None."""

    integration_id: int
    pack: str
    why: str | None = None

    @property
    def stored(self) -> bool:
        return self.why is None


@dataclass(frozen=True)
class PackStatus:
    """One pack. `expected` is None while the packs it should have were never written, `in_manifest` and `ready`
    while the manifest cannot be read; `void` is why the last run does not count, None while it does, `UNKNOWN`
    while the manifest cannot be read. `open` names its open capabilities, by name."""

    pack: str
    expected: bool | None
    in_manifest: bool | None
    ready: bool | None
    result: str | None
    ran_at: datetime | None
    void: str | None
    open: tuple[str, ...]
    issues: tuple[Issue, ...]

    @property
    def counts(self) -> bool | None:
        return None if self.void == UNKNOWN else self.void is None


@dataclass(frozen=True)
class Status:
    """An integration's packs. `expected_packs` and `allowed_restricted` are None while never written, `link_hosts`
    while none is registered."""

    integration_id: int
    public_id: str
    kind: str
    expected_packs: tuple[str, ...] | None
    allowed_restricted: tuple[str, ...] | None
    manifest_read: bool
    issues: tuple[Issue, ...]
    packs: tuple[PackStatus, ...]
    link_hosts: tuple[str, ...] | None = None


# --- checks, without a database


def _names(value: object, what: str) -> list[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)) or not all(
        isinstance(name, str) for name in value
    ):
        raise service.Refused(f"the {what} are a list of names, empty for none; got {type(value).__name__}")
    return list(value)


def check_packs(packs: object) -> list[str]:
    """The packs given, each once, in `PACKS` order; refused when one is not known."""
    names = _names(packs, "packs")
    unknown = sorted({name for name in names if name not in pack_rules.PACKS})
    if unknown:
        raise service.Refused(
            f"not a pack known: {', '.join(map(repr, unknown))}; the packs are {', '.join(pack_rules.PACKS)} "
            f"(only named so far: {', '.join(pack_rules.NAMED_ONLY)})"
        )
    return [pack for pack in pack_rules.PACKS if pack in names]


def check_restricted(categories: object) -> list[str]:
    """The restricted categories given, each once, in a fixed order; refused for any but the two that may be opened."""
    names = _names(categories, "restricted categories")
    forbidden = sorted({name for name in names if name in answers.FORBIDDEN})
    if forbidden:
        raise service.Refused(
            f"{', '.join(forbidden)} cannot be opened: tobacco and prescription medicine are never sold in the chat "
            "(SUPPORT_CONTRACT_V1.md 12.5)"
        )
    unknown = sorted({name for name in names if name not in OPENABLE_RESTRICTED})
    if unknown:
        raise service.Refused(
            f"not a restricted category that may be opened: {', '.join(map(repr, unknown))}; only "
            f"{' and '.join(OPENABLE_RESTRICTED)} may"
        )
    return [category for category in OPENABLE_RESTRICTED if category in names]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _host_wrong(host: str) -> str | None:
    """What is wrong with `host` as a host an order link may use (12.4), in plain words; None for nothing."""
    if any(mark in host for mark in ("://", "/", "?", "#", "@")):
        return "a web address: give only its host, as shop.example.com"
    if _is_ip(host):
        return "an IP address: give a domain name"
    if ":" in host:
        return "a host with a port: give it without the port"
    if "*" in host:
        return "a wildcard: give each host whole"
    if not host.isascii():
        return "not ASCII: give a name in other letters in its xn-- form"
    if host != host.lower():
        return "not lowercase: give it in lowercase"
    if "_" in host:
        return "a host with an underscore, which a domain name never has"
    if host.endswith("."):
        return "a host ending in a dot: give it without the dot"
    if "." not in host:
        return "a name with no dot: give a whole domain name, as shop.example.com"
    if len(host) > MAX_HOST:
        return f"longer than {MAX_HOST} characters"
    labels = host.split(".")
    if not all(HOST_LABEL.fullmatch(label) for label in labels):
        return "not a domain name: each part is 1 to 63 lowercase letters, digits or '-', not starting or ending with '-'"
    if not any(character.isalpha() for character in labels[-1]):
        return "not a domain name: its last part has no letter"
    return None


def check_link_hosts(hosts: object) -> list[str]:
    """The hosts given, each once, in alphabetical order; refused for none, more than `MAX_LINK_HOSTS` without
    repeats, or one that is not a whole lowercase domain name, saying which it is."""
    names = _names(hosts, "link hosts")
    for host in names:
        wrong = _host_wrong(host)
        if wrong is not None:
            raise service.Refused(f"{host!r} cannot be a link host: it is {wrong}")
    value = sorted(set(names))
    if not value:
        raise service.Refused("give 1 to 5 link hosts, or clear them")
    if len(value) > MAX_LINK_HOSTS:
        raise service.Refused(f"at most {MAX_LINK_HOSTS} link hosts are registered; {len(value)} were given")
    return value


def _link_hosts(value: object) -> tuple[str, ...] | None:
    """The stored hosts; None for none registered, or not a list."""
    if not isinstance(value, list) or not value:
        return None
    return tuple(host for host in value if isinstance(host, str))


# --- the writes, in the caller's transaction


def _set(
    connection: Connection, actor: str, slug: str, kind: str, column: str, value: list[str], operation: str,
) -> service.Outcome:
    _tenant, row = integrations._lock_integration(connection, slug, kind)
    current = row._mapping[column]
    if current == value:
        return service.Outcome(row.id, False)
    at = integrations._sql(integrations._now())
    connection.execute(INTEGRATION.update().where(INTEGRATION.c.id == row.id).values({column: value, "updated_at": at}))
    integrations._record(
        connection, actor=actor, operation=operation, integration_id=row.id, tenant_id=row.tenant_id,
        changes={column: {"from": current, "to": value}}, at=at,
    )
    return service.Outcome(row.id, True)


def set_expected_packs(connection: Connection, *, actor: str, slug: str, kind: str, packs: Sequence[str]) -> service.Outcome:
    """The packs the integration should have (3.2): any of `PACKS`, none included."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    value = check_packs(packs)
    return _set(connection, actor, slug, kind, EXPECTED_PACKS, value, "set_expected_packs")


def set_allowed_restricted(
    connection: Connection, *, actor: str, slug: str, kind: str, categories: Sequence[str]
) -> service.Outcome:
    """The restricted categories the tenant opens: any of `OPENABLE_RESTRICTED`, none included; never tobacco
    or prescription medicine."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    value = check_restricted(categories)
    return _set(connection, actor, slug, kind, ALLOWED_RESTRICTED, value, "set_allowed_restricted")


def set_link_hosts(
    connection: Connection, *, actor: str, slug: str, kind: str, hosts: Sequence[str] | None = None,
    clear: bool = False,
) -> service.Outcome:
    """The hosts the integration's order links may use (12.4), or with `clear` none; refused for neither or both.

    A change deletes the `ordering` pack's acceptance run, in this transaction:
    it is to be run again against the new hosts. Nothing else is looked at.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    clear = service.check_flag(clear, "clear")
    if clear and hosts:
        raise service.Refused("give link hosts or clear them, not both")
    if not clear and not hosts:
        raise service.Refused("give 1 to 5 link hosts, or clear them")
    value = None if clear else check_link_hosts(hosts)
    _tenant, row = integrations._lock_integration(connection, slug, kind)
    current = row.link_hosts if _link_hosts(row.link_hosts) is not None else None
    if current == value:
        return service.Outcome(row.id, False)
    at = integrations._sql(integrations._now())
    connection.execute(
        INTEGRATION.update().where(INTEGRATION.c.id == row.id).values({LINK_HOSTS: value, "updated_at": at})
    )
    voided = connection.execute(
        ACCEPTANCE.delete().where(ACCEPTANCE.c.integration_id == row.id, ACCEPTANCE.c.pack == pack_rules.ORDERING)
    ).rowcount
    changes: dict[str, Any] = {LINK_HOSTS: {"from": current, "to": value}}
    if voided:
        changes["acceptance_voided"] = [pack_rules.ORDERING]
    integrations._record(
        connection, actor=actor, operation="set_link_hosts", integration_id=row.id, tenant_id=row.tenant_id,
        changes=changes, at=at,
    )
    return service.Outcome(row.id, True)


def _not_stored(row: sa.Row, pack: str, base_url: str, tenant_ref: str, definition: str,
                link_hosts: tuple[str, ...] | None) -> str | None:
    """Why a run started from these is no longer the integration's now; None while it still is."""
    if row.base_url != base_url:
        return pack_rules.ADDRESS_CHANGED
    if row.tenant_ref != tenant_ref:
        return pack_rules.TENANT_REF_CHANGED
    listed = capabilities._listed(row)
    # A manifest that cannot be read, or a pack no longer ready, has no definition: changed too.
    now = pack_rules.definition(*listed, pack) if listed is not None else None
    if now != definition:
        return pack_rules.DEFINITION_CHANGED
    # Its links were judged against the hosts of the start (12.5).
    if pack == pack_rules.ORDERING and _link_hosts(row.link_hosts) != link_hosts:
        return LINK_HOSTS_CHANGED
    return None


def store_acceptance(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    kind: str,
    pack: str,
    result: str,
    checks: list[dict[str, Any]],
    base_url: str,
    tenant_ref: str,
    definition: str,
    ran_at: datetime,
    link_hosts: Sequence[str] | None = None,
) -> Stored:
    """One pack's acceptance run (13.5), written over the pack's row unless what it started from has changed.

    `base_url`, `tenant_ref` and `definition` are the integration's and the
    pack's when the run started at `ran_at`, and for the ordering pack
    `link_hosts` the hosts registered then, None for none. Not stored, and said
    why, when one of them is not the integration's now, or the row has a later
    run.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    pack = service.check_choice(pack, PACKS, "pack")
    result = service.check_choice(result, RESULTS, "acceptance result")
    if not isinstance(checks, list):
        raise service.Refused("an acceptance run's checks are a list")
    if not isinstance(definition, str) or not DEFINITION.fullmatch(definition):
        raise service.Refused("a pack's definition is 64 lowercase hexadecimal digits")
    if not isinstance(ran_at, datetime):
        raise service.Refused("when the run started is a moment")
    _tenant, row = integrations._lock_integration(connection, slug, kind)
    why = _not_stored(row, pack, base_url, tenant_ref, definition, _link_hosts(list(link_hosts or ())))
    if why is not None:
        return Stored(row.id, pack, why)
    started = integrations._sql(ran_at)
    current = connection.execute(
        sa.select(ACCEPTANCE)
        .where(ACCEPTANCE.c.integration_id == row.id, ACCEPTANCE.c.pack == pack)
        .with_for_update()
    ).first()
    if current is not None and integrations._sql(current.ran_at) > started:
        return Stored(row.id, pack, NEWER_RUN)
    values = {
        "result": result, "checks": checks, "base_url": base_url, "tenant_ref": tenant_ref,
        "definition": definition, "ran_by": actor, "ran_at": started,
    }
    if current is None:
        connection.execute(ACCEPTANCE.insert().values(integration_id=row.id, pack=pack, **values))
    else:
        connection.execute(ACCEPTANCE.update().where(ACCEPTANCE.c.id == current.id).values(**values))
    integrations._record(
        connection, actor=actor, operation="store_acceptance", integration_id=row.id, tenant_id=row.tenant_id,
        changes={"pack": pack, "result": result}, at=integrations._sql(integrations._now()),
    )
    return Stored(row.id, pack)


# --- the status


def _known(value: object, known: Sequence[str]) -> tuple[str, ...] | None:
    """A stored list, those known only, in their order; None for one never written, or not a list."""
    if not isinstance(value, list):
        return None
    return tuple(name for name in known if name in value)


def _plain(value: object) -> bool:
    return isinstance(value, str) or (
        isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    )


def _checks(checks: object) -> list[Issue]:
    """The coded checks of a stored run, as issues; an entry not of 13.6's form is skipped."""
    found = []
    for entry in checks if isinstance(checks, list) else ():
        if not isinstance(entry, dict) or entry.get("code") not in ACCEPTANCE_PARAMS:
            continue
        params = entry.get("params")
        kept = {key: value for key, value in (params.items() if isinstance(params, dict) else ())
                if isinstance(key, str) and _plain(value)}
        check = entry.get("check")
        found.append(Issue(entry["code"], {"check": check, **kept} if isinstance(check, str) else kept))
    return found


def _pack_of_role(role: str | None) -> str | None:
    found = pack_rules.ROLES.get(role) if isinstance(role, str) else None
    return found.pack if found is not None else None


def status_of(
    *,
    integration_id: int,
    public_id: str,
    kind: str,
    base_url: str,
    tenant_ref: str,
    expected: object,
    allowed: object,
    listed: tuple[manifests.Manifest, dict[str, dict[str, Any]]] | None,
    runs: Mapping[str, Ran],
    opened: Sequence[tuple[str, str | None]],
    link_hosts: object = None,
) -> Status:
    """The status from what is stored: `listed` the manifest and its capabilities as written, None when it cannot
    be read; `runs` each pack's last run; `opened` each open capability's name and the role it was opened with;
    `link_hosts` the hosts registered."""
    hosts = _link_hosts(link_hosts)
    rule_runs = {
        pack: pack_rules.Run(run.result, run.base_url, run.tenant_ref, run.definition) for pack, run in runs.items()
    }
    expected_packs = _known(expected, pack_rules.PACKS)
    issues = [] if expected_packs is not None else [Issue(EXPECTED_UNSET)]
    manifest, written = listed if listed is not None else (None, {})
    if manifest is None:
        issues.append(Issue(NO_MANIFEST))
        judged: dict[str, pack_rules.PackResult] = {}
        shown = set(expected_packs or ()) | set(runs)
    else:
        issues += [Issue(IGNORED, {"where": where}) for where in manifest.ignored]
        judged = {result.pack: result for result in pack_rules.judge(manifest)}
        shown = set(expected_packs or ()) | set(judged)
    roles = {capability.name: capability.role for capability in manifest.capabilities} if manifest is not None else {}
    open_by_pack: dict[str, list[str]] = {}
    for name, opened_role in opened:
        pack = _pack_of_role(opened_role or roles.get(name))
        if pack is not None:
            open_by_pack.setdefault(pack, []).append(name)
    packs = []
    for pack in pack_rules.PACKS:
        if pack not in shown:
            continue
        run = runs.get(pack)
        pack_issues: list[Issue] = []
        should = None if expected_packs is None else pack in expected_packs
        result = judged.get(pack)
        has = None if manifest is None else result is not None
        if should and has is False:
            pack_issues.append(Issue(PACK_MISSING, {"pack": pack}))
        if should is False and has:
            pack_issues.append(Issue(PACK_UNEXPECTED, {"pack": pack}))
        for problem in result.problems if result is not None else ():
            params = {"role": problem.role, **({"capability": problem.capability} if problem.capability else {})}
            pack_issues.append(Issue(problem.code, params))
        if pack == pack_rules.ORDERING and result is not None:
            needs = capabilities.ordering_needs(manifest, written, rule_runs, base_url, tenant_ref, hosts)
            pack_issues += [Issue(need, {"pack": pack}) for need in needs]
        if manifest is None:
            void: str | None = UNKNOWN
            pack_issues.append(Issue(VALIDITY_UNKNOWN, {"pack": pack}))
        else:
            void = pack_rules.void(
                rule_runs.get(pack), base_url, tenant_ref, pack_rules.definition(manifest, written, pack)
            )
            if void is not None:
                pack_issues.append(Issue(void, {"pack": pack}))
            elif run.result == pack_rules.FAILED:
                pack_issues.append(Issue(pack_rules.ACCEPTANCE_FAILED, {"pack": pack}))
            elif run.result != pack_rules.PASSED:
                pack_issues.append(Issue(pack_rules.ACCEPTANCE_UNVERIFIED, {"pack": pack}))
        if run is not None:
            pack_issues += _checks(run.checks)
        packs.append(PackStatus(
            pack=pack,
            expected=should,
            in_manifest=has,
            ready=None if manifest is None else result is not None and result.ready,
            result=run.result if run else None,
            ran_at=run.ran_at if run else None,
            void=void,
            open=tuple(sorted(open_by_pack.get(pack, ()))),
            issues=tuple(pack_issues),
        ))
    return Status(
        integration_id=integration_id,
        public_id=public_id,
        kind=kind,
        expected_packs=expected_packs,
        allowed_restricted=_known(allowed, OPENABLE_RESTRICTED),
        manifest_read=manifest is not None,
        issues=tuple(issues),
        packs=tuple(packs),
        link_hosts=hosts,
    )


def pack_status(connection: Connection, slug: str, kind: str, *, lock: bool = False) -> Status:
    """The integration's packs, read now; a manifest that cannot be read is said, not raised.

    With `lock`, the tenant, the integration, its open capabilities and its runs under shared locks, in that order.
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
    opened = connection.execute(
        integrations._shared(
            sa.select(CAPABILITY.c.name, CAPABILITY.c.opened_role)
            .where(CAPABILITY.c.integration_id == row.id, CAPABILITY.c.enabled.is_(True))
            .order_by(CAPABILITY.c.name),
            lock,
        )
    ).all()
    runs = {
        run.pack: Ran(run.result, run.base_url, run.tenant_ref, run.definition, run.ran_by, run.ran_at, run.checks)
        for run in connection.execute(
            integrations._shared(
                sa.select(ACCEPTANCE).where(ACCEPTANCE.c.integration_id == row.id).order_by(ACCEPTANCE.c.pack), lock
            )
        )
    }
    return status_of(
        integration_id=row.id,
        public_id=row.public_id,
        kind=row.kind,
        base_url=row.base_url,
        tenant_ref=row.tenant_ref,
        expected=row.expected_packs,
        allowed=row.allowed_restricted,
        listed=capabilities._listed(row),
        runs=runs,
        opened=[(found.name, found.opened_role) for found in opened],
        link_hosts=row.link_hosts,
    )


# --- what each code means, for a shop owner

ZH, EN = "zh", "en"
PACK_NAMES = {
    ZH: {
        pack_rules.CATALOG: "商品", pack_rules.ORDERS: "订单查询", pack_rules.REFUNDS: "退款",
        pack_rules.DELIVERY: "运费与送达", pack_rules.ORDERING: "下单链接",
        pack_rules.ENQUIRY: "客户登记", pack_rules.QUOTES: "报价要求", pack_rules.SERVICE: "报修",
    },
    EN: {
        pack_rules.CATALOG: "product", pack_rules.ORDERS: "order lookup", pack_rules.REFUNDS: "refund",
        pack_rules.DELIVERY: "delivery charge", pack_rules.ORDERING: "order link",
        pack_rules.ENQUIRY: "customer enquiry", pack_rules.QUOTES: "quote request",
        pack_rules.SERVICE: "repair and complaint",
    },
}
ROLE_NAMES = {
    ZH: {
        pack_rules.CATALOG_BROWSE: "按分类看商品",
        pack_rules.CATALOG_SEARCH: "按名字搜商品",
        pack_rules.CATALOG_ITEM: "看一款商品的规格、价钱与库存",
        pack_rules.ORDERS_LIST: "顾客看自己最近的订单",
        pack_rules.ORDERS_STATUS: "看一张订单的内容与状态",
        pack_rules.REFUNDS_REQUEST: "申请退款",
        pack_rules.REFUNDS_STATUS: "看退款申请办到哪了",
        pack_rules.DELIVERY_QUOTE: "查送到某地的运费与几天到",
        pack_rules.ORDERING_LINK: "给商品与数量，拿回付款的链接",
        pack_rules.ENQUIRY_SUBMIT: "把顾客的需求交给店家跟进",
        pack_rules.QUOTES_REQUEST: "提交顾客的报价要求",
        pack_rules.SERVICE_REPORT: "提交顾客的报修或投诉",
    },
    EN: {
        pack_rules.CATALOG_BROWSE: "browsing products by category",
        pack_rules.CATALOG_SEARCH: "searching products by name",
        pack_rules.CATALOG_ITEM: "showing one product's options, price and stock",
        pack_rules.ORDERS_LIST: "customers seeing their recent orders",
        pack_rules.ORDERS_STATUS: "showing one order and how it stands",
        pack_rules.REFUNDS_REQUEST: "asking for a refund",
        pack_rules.REFUNDS_STATUS: "showing how a refund request stands",
        pack_rules.DELIVERY_QUOTE: "saying what delivery to a place costs and how many days it takes",
        pack_rules.ORDERING_LINK: "giving a link to pay for the products and numbers chosen",
        pack_rules.ENQUIRY_SUBMIT: "passing a customer's enquiry on to the shop to follow up",
        pack_rules.QUOTES_REQUEST: "sending a customer's request for a quote",
        pack_rules.SERVICE_REPORT: "sending a customer's repair request or complaint",
    },
}
# Said for a parameter that is missing or not known.
SOME = {ZH: {"role": "某项", "pack": "某", "number": "若干"}, EN: {"role": "one", "pack": "one", "number": "some"}}

_ZH_BUILDER = "请做接口的人"
_EN_BUILDER = "Ask whoever built your system's connection to"
_ZH_AGAIN = "请联系我们重新检查。"
_EN_AGAIN = "Ask us to check again."
_ZH_WHERE = "请把这个位置告诉做接口的人。"
_EN_WHERE = "Give this place to whoever built your system's connection."

EXPLANATIONS: dict[str, tuple[str, str]] = {
    # the status
    EXPECTED_UNSET: (
        "还没有写明这个系统应该提供哪几组功能，所以看不出缺了什么。请联系我们写上。",
        "Nobody has yet written down which groups of functions this system should offer, so what is missing cannot "
        "be seen. Ask us to write them down.",
    ),
    NO_MANIFEST: (
        "现在读不到这个系统列出的功能。下面只写得出每组功能应不应该有、上次检查的结果与时间。"
        f"{_ZH_BUILDER}看看系统连不连得上。",
        "The list of functions your system publishes cannot be read now: below are only whether each group should "
        f"be there, and its last check's result and time. {_EN_BUILDER} see that it can be reached.",
    ),
    IGNORED: (
        f"系统列出的功能里，有一处写法不合约定，当作没写。{_ZH_WHERE}",
        f"One place in the list of functions your system publishes is not written as agreed, and was taken as not "
        f"written. {_EN_WHERE}",
    ),
    PACK_MISSING: (
        f"这个系统应该提供「{{pack}}」这组功能，现在还没有。{_ZH_BUILDER}补上。",
        f"This system should offer the {{pack}} functions, and does not yet. {_EN_BUILDER} add them.",
    ),
    PACK_UNEXPECTED: (
        "这个系统提供了「{pack}」这组功能，但没有写明应该有。要用的话，请联系我们写上。",
        "This system offers the {pack} functions, which were not written down as wanted. To use them, ask us to "
        "add them.",
    ),
    VALIDITY_UNKNOWN: (
        "「{pack}」这组功能上次的检查现在还算不算数，要等读得到系统列出的功能才知道。",
        "Whether the last check of the {pack} functions still counts can only be told once the list of functions "
        "can be read again.",
    ),
    # a pack's problems (13.1)
    pack_rules.ROLE_MISSING: (
        f"缺少「{{role}}」这项功能。{_ZH_BUILDER}补上。",
        f"The function for {{role}} is missing. {_EN_BUILDER} add it.",
    ),
    pack_rules.ROLE_TWICE: (
        f"有两项以上的功能都说自己负责「{{role}}」，只能有一项。{_ZH_BUILDER}只留一项。",
        f"More than one function says it does {{role}}, and only one may. {_EN_BUILDER} keep only one.",
    ),
    pack_rules.WRONG_LEVEL: (
        f"「{{role}}」这项功能写的用法与约定的不同，例如该只是查看的，写成会改动资料。{_ZH_BUILDER}照约定改。",
        f"The function for {{role}} says it is used in another way than agreed, for example changing records where "
        f"it should only look them up. {_EN_BUILDER} set it as agreed.",
    ),
    pack_rules.WRONG_CUSTOMER: (
        f"「{{role}}」这项功能要不要先认出顾客是谁，与约定的不同。{_ZH_BUILDER}照约定改。",
        f"Whether the function for {{role}} needs to know who the customer is differs from what was agreed. "
        f"{_EN_BUILDER} set it as agreed.",
    ),
    pack_rules.INPUT_MISSING: (
        f"「{{role}}」这项功能少收了一项约定的资料，或收的资料种类不对。{_ZH_BUILDER}照约定补上。",
        f"The function for {{role}} does not take one of the details agreed, or takes it in the wrong form. "
        f"{_EN_BUILDER} put it right.",
    ),
    pack_rules.INPUT_EXTRA: (
        f"「{{role}}」这项功能一定要填一项约定以外的资料，或把可以不填的写成一定要填，机器人不知道该填什么。"
        f"{_ZH_BUILDER}改成可以不填。",
        f"The function for {{role}} insists on a detail outside the agreement, or on one that may be left out, and "
        f"the assistant cannot know what to give. {_EN_BUILDER} make it optional.",
    ),
    # a contact role's two (DESIGN_CONTACT_FORM.md 12.6)
    pack_rules.CONTACT_MISSING: (
        f"「{{role}}」这项功能没有照约定写明要不要请顾客填地址：不要、可填还是必填。{_ZH_BUILDER}照约定写上。",
        f"The function for {{role}} does not say, as agreed, whether customers are asked for an address: not at "
        f"all, if they like, or always. {_EN_BUILDER} say it as agreed.",
    ),
    pack_rules.CONTACT_IN_INPUT: (
        f"「{{role}}」这项功能要机器人填顾客的联系方式，例如电话、电邮或地址。联系方式由顾客自己在表里填，"
        f"机器人不能经手。{_ZH_BUILDER}把这几项从机器人要填的资料里拿掉。",
        f"The function for {{role}} asks the assistant for the customer's contact details, such as a phone number, "
        f"an email or an address. Customers fill those in themselves on a form, and the assistant never handles "
        f"them. {_EN_BUILDER} take them out of what the assistant gives.",
    ),
    # why a capability cannot be opened (13.4)
    pack_rules.PACK_NOT_READY: (
        f"「{{pack}}」这组功能还不齐或不合约定，所以打不开。{_ZH_BUILDER}照上面列的问题补好。",
        f"The {{pack}} functions are incomplete or not as agreed, so they cannot be switched on. {_EN_BUILDER} put "
        "right the problems listed.",
    ),
    pack_rules.NOT_RUN: (
        "「{pack}」这组功能还没有检查过，检查通过才能打开。请联系我们安排检查。",
        "The {pack} functions have not been checked yet; they can be switched on once they pass. Ask us to check "
        "them.",
    ),
    pack_rules.ADDRESS_CHANGED: (
        f"上次检查之后，系统的网址换了，那次检查不再算数。{_ZH_AGAIN}",
        f"Your system's web address changed after the last check, so that check no longer counts. {_EN_AGAIN}",
    ),
    pack_rules.TENANT_REF_CHANGED: (
        f"上次检查之后，系统里这家店的编号换了，那次检查不再算数。{_ZH_AGAIN}",
        f"The number your system gives this shop changed after the last check, so that check no longer counts. "
        f"{_EN_AGAIN}",
    ),
    pack_rules.DEFINITION_CHANGED: (
        f"上次检查之后，「{{pack}}」这组功能的写法改了，那次检查不再算数。{_ZH_AGAIN}",
        f"The {{pack}} functions changed after the last check, so that check no longer counts. {_EN_AGAIN}",
    ),
    pack_rules.ACCEPTANCE_FAILED: (
        f"「{{pack}}」这组功能上次检查没有通过，所以打不开。{_ZH_BUILDER}照检查列的问题补好，再联系我们重新检查。",
        f"The {{pack}} functions did not pass their last check, so they cannot be switched on. {_EN_BUILDER} put "
        "right what the check lists, then ask us to check again.",
    ),
    pack_rules.ACCEPTANCE_UNVERIFIED: (
        "「{pack}」这组功能上次检查有几条没能验证，没验证不算通过。请照检查说的准备好，再联系我们重新检查。",
        "Part of the last check of the {pack} functions could not be done, and that is not passing. Get ready what "
        "the check asks for, then ask us to check again.",
    ),
    pack_rules.NEEDS_OUTSIDE_PACKS: (
        "这项功能不属于任何一组。要我们确认它是这个系统自己特别的功能，才能打开。",
        "This function belongs to no group: it can be switched on only once we confirm it is a special function of "
        "your own system.",
    ),
    # why the ordering pack's capability cannot be opened (DESIGN_MORE_PACKS.md 12.4)
    # Said by an acceptance check too, which names no pack: it is only ever the ordering pack's.
    capabilities.NEEDS_CATALOG: (
        f"「{PACK_NAMES[ZH][pack_rules.ORDERING]}」这组功能要等同一个系统的「商品」那组功能合格，才能检查；"
        f"商品那组还要检查通过，才能打开。{_ZH_BUILDER}先把商品那组功能补好，再联系我们检查。",
        f"The {PACK_NAMES[EN][pack_rules.ORDERING]} functions can be checked only once the product functions of "
        "the same system are right, and switched on only once those have passed their check too. "
        f"{_EN_BUILDER} put the product functions right first, then ask us to check again.",
    ),
    capabilities.NEEDS_LINK_HOSTS: (
        "还没有登记付款链接用的网站域名，「{pack}」这组功能打不开。请联系我们登记贵店网店的域名。",
        "No web address has been registered yet for the links to pay at, so the {pack} functions cannot be "
        "switched on. Ask us to register your online shop's web address.",
    ),
    # acceptance checks (13.6)
    "bad_answer": (
        f"系统的回答写法不合约定。{_ZH_WHERE}",
        f"Your system's answer was not written as agreed. {_EN_WHERE}",
    ),
    "error_answer": (
        f"应该答得出的地方，系统回答说出了错。{_ZH_BUILDER}查看。",
        f"Where it should have answered, your system said something went wrong. {_EN_BUILDER} look into it.",
    ),
    "unreachable": (
        f"问不到系统：没有连上、系统不认我们的验证、没有这项功能，或回答得不清楚。{_ZH_BUILDER}看看系统开着没有、设定对不对。",
        "Your system could not be asked: it was not reached, did not accept our proof of who we are, does not have "
        f"this function, or gave an unclear answer. {_EN_BUILDER} see that it is up and set up rightly.",
    ),
    "not_reached": (
        f"第一次就问不到系统，后面的都没有检查。{_ZH_BUILDER}先让系统连得上。",
        f"Your system could not be reached the first time, so nothing after that was checked. {_EN_BUILDER} make "
        "it reachable first.",
    ),
    "too_many_calls": (
        "问了两千次还没查完，检查停了下来。请联系我们看看原因。",
        "The check asked 2,000 times without finishing, and stopped. Ask us to look into why.",
    ),
    "duplicates": (
        f"同一个分类里有 {{count}} 款商品重复出现。{_ZH_BUILDER}查看。",
        f"{{count}} products appear more than once in the same category. {_EN_BUILDER} look into it.",
    ),
    "count_mismatch": (
        f"数目对不上：应该有 {{expected}} 条，看到 {{found}} 条。{_ZH_BUILDER}查看。",
        f"The numbers do not match: there should be {{expected}}, and {{found}} were seen. {_EN_BUILDER} look into it.",
    ),
    "forbidden_goods": (
        "系统给出了 {count} 次烟、电子烟或处方药，这些不能在聊天里卖。请店家与做接口的人把它们从给聊天的资料里拿掉。",
        "Your system gave tobacco, vapes or prescription medicine {count} times, which cannot be sold in the chat. "
        "You and whoever built your system's connection need to take them out of what the chat is given.",
    ),
    "incomplete": (
        "分类或商品没有读全，这一条没法判断。请先解决上面的问题。",
        "Not all the categories or products could be read, so this cannot be judged. Put right the problems above "
        "first.",
    ),
    "item_wrong": (
        f"抽查的 {{of}} 款商品里，有 {{count}} 款看单个商品时资料不对。{_ZH_BUILDER}查看。",
        f"Of {{of}} products picked, {{count}} were wrong when shown one by one. {_EN_BUILDER} look into it.",
    ),
    "search_missed": (
        f"抽查的 {{of}} 款商品里，有 {{count}} 款用名字搜不到。{_ZH_BUILDER}改进搜索。",
        f"Of {{of}} products picked, {{count}} could not be found by their names. {_EN_BUILDER} improve the search.",
    ),
    "no_suggestions": (
        f"搜不到东西时，系统没有提出可以去看的分类。{_ZH_BUILDER}补上。",
        f"When a search finds nothing, your system suggests no categories to look at. {_EN_BUILDER} add them.",
    ),
    "uncategorised": (
        "有货的 {of} 款商品里，有 {count} 款没有归进分类，超过一成。请店家把商品归进分类。",
        "Of {of} products in stock, {count} are in no category, more than one in ten. Please put your products "
        "into categories.",
    ),
    "no_stock": (
        "没有有货、能在网上买的商品可以拿来检查。请店家先上架有货的商品。",
        "There is no product in stock that can be bought online to check with. Please put products in stock on "
        "sale first.",
    ),
    "no_test_members": (
        "没有给两个测试会员与他们的订单，订单与退款没法检查。请准备好交给我们。",
        "Two test members and their orders were not given, so orders and refunds could not be checked. Please get "
        "them ready and give them to us.",
    ),
    "identity_not_asked": (
        f"不知道顾客是谁，系统也照样回答了订单或退款的事。{_ZH_BUILDER}改成先要认出顾客。",
        f"Your system answered about orders or refunds without knowing who the customer is. {_EN_BUILDER} make it "
        "ask who the customer is first.",
    ),
    "own_order_missing": (
        f"测试会员甲查不到自己的订单，或订单列表里没有它。{_ZH_BUILDER}查看。",
        f"The first test member cannot find their own order, or it is not in their list. {_EN_BUILDER} look into it.",
    ),
    "other_order_missing": (
        "测试会员乙查不到自己的订单或退款申请，没法对照。请确认给我们的订单号对不对。",
        "The second test member cannot find their own order or refund request, so nothing could be compared. "
        "Please make sure the order number given to us is right.",
    ),
    "other_order_seen": (
        f"测试会员甲看得到乙的订单或申请，顾客会看到别人的资料。{_ZH_BUILDER}马上改。",
        f"The first test member can see the second one's order or request: customers would see each other's "
        f"details. {_EN_BUILDER} fix this at once.",
    ),
    "wrong_error": (
        f"系统说明出错的方式与约定的不同，例如该说查不到的地方说了别的。{_ZH_BUILDER}照约定改。",
        f"Your system said what went wrong in another way than agreed, for example not saying \"not found\" where "
        f"it should. {_EN_BUILDER} put it right.",
    ),
    "needs_orders": (
        f"退款要靠订单查询才能检查，订单查询那组功能要先合格。{_ZH_BUILDER}先把订单查询补好。",
        "Refunds can only be checked through order lookup, and the order lookup functions have to be right first. "
        f"{_EN_BUILDER} put order lookup right first.",
    ),
    "needs_refund": (
        "测试会员乙的订单要先有一张退款申请，才能检查退款。请在系统里替乙先申请一张。",
        "The second test member's order needs a refund request before refunds can be checked. Please make one for "
        "them in your system first.",
    ),
    "preview_refused": (
        "测试会员甲的订单现在不能申请退款，例如过了期限或已经申请过，这一条没法检查。请换一张还能退的订单。",
        "The first test member's order cannot be refunded now, for example it is too late or already asked for, so "
        "this could not be checked. Please give an order that can still be refunded.",
    ),
    "request_created": (
        f"只是预先看看退款，系统却多出了一张申请。{_ZH_BUILDER}马上改：预先看看不能真的提交。",
        f"Only a look ahead at a refund was asked for, and your system made a request. {_EN_BUILDER} fix this at "
        "once: looking ahead must never send it.",
    ),
    "slow": (
        f"最慢的一次花了 {{seconds}} 秒，超过三秒，顾客会等得久。{_ZH_BUILDER}看看能不能快一点。这一条只是提醒。",
        f"The slowest answer took {{seconds}} seconds, more than three: customers would wait long. {_EN_BUILDER} see "
        "whether it can be faster. This is only a reminder.",
    ),
    # the delivery and ordering packs' checks (DESIGN_MORE_PACKS.md 12.5)
    "no_places": (
        "没有给一个送得到、一个送不到的地方，运费没法检查。请准备好这两个地方交给我们。",
        "No place you deliver to, or none you do not, was given, so delivery charges could not be checked. Please "
        "get both ready and give them to us.",
    ),
    "not_served": (
        f"问一个应该送得到的地方，系统却答不送。{_ZH_BUILDER}查看；如果其实不送那里，请联系我们换一个地方。",
        f"Asked about a place you deliver to, your system said it does not deliver there. {_EN_BUILDER} look into "
        "it; if you do not deliver there after all, ask us to check another place.",
    ),
    "served": (
        f"问一个应该送不到的地方，系统却答可以送。{_ZH_BUILDER}查看；如果其实送得到，请联系我们换一个地方。",
        f"Asked about a place you do not deliver to, your system said it delivers there. {_EN_BUILDER} look into "
        "it; if you do deliver there, ask us to check another place.",
    ),
    "no_link": (
        f"抽查的 {{of}} 款有货商品里，有 {{count}} 款没有给付款链接。{_ZH_BUILDER}查看。",
        f"Of {{of}} products in stock picked, {{count}} were given no link to pay. {_EN_BUILDER} look into it.",
    ),
    "link_host": (
        f"抽查的 {{of}} 款商品里，有 {{count}} 款的付款链接不在登记过的网站域名上。{_ZH_BUILDER}查看；"
        "如果网店换了域名，请联系我们重新登记。",
        f"Of {{of}} products picked, {{count}} had a link to pay on a web address not registered. {_EN_BUILDER} "
        "look into it; if your online shop's address changed, ask us to register the new one.",
    ),
    "link_not_opened": (
        f"抽查的 {{of}} 款商品里，有 {{count}} 款的付款链接打不开，或跳到没有登记过的网站。{_ZH_BUILDER}查看。",
        f"Of {{of}} products picked, {{count}} had a link to pay that did not open, or went on to a web address "
        f"not registered. {_EN_BUILDER} look into it.",
    ),
    "link_expiry": (
        f"抽查的 {{of}} 款商品里，有 {{count}} 款的付款链接到期时间不对：已经过了，或超过七天。{_ZH_BUILDER}照约定改。",
        f"Of {{of}} products picked, {{count}} had a link to pay whose end time is wrong: already past, or more "
        f"than seven days away. {_EN_BUILDER} set it as agreed.",
    ),
    "link_given": (
        f"该拒绝的时候，例如要的数量太多、或没有这款商品，系统却给了付款链接。{_ZH_BUILDER}马上改。",
        f"Where it should have said no, such as to far too many or to a product that does not exist, your "
        f"system gave a link to pay. {_EN_BUILDER} fix this at once.",
    ),
    "not_applicable": (
        "说过所有地方都送，所以不用检查送不到的地方。如果不是这样，请联系我们改。",
        "You said you deliver everywhere, so no place you do not deliver to was checked. If that is not so, ask "
        "us to change it.",
    ),
    # the enquiry, quotes and service packs' check 18 (DESIGN_CONTACT_FORM.md 12.11)
    "preview_untested": (
        "还没有确认系统有自己的测试，证明顾客还没按确认、只是先看看的时候，系统不会把申请记下来。没有确认，这一条不算通过。"
        f"{_ZH_BUILDER}确认有这样的测试，再联系我们重新检查。",
        "Nobody has yet confirmed that your system has its own test showing that, while a customer only looks "
        "ahead before confirming, nothing of the request is kept. Until that is confirmed, this is not passing. "
        f"{_EN_BUILDER} confirm there is such a test, then ask us to check again.",
    ),
}


class _Values(dict):
    def __init__(self, language: str, params: Mapping[str, Any]):
        super().__init__()
        self.language = language
        for key, value in params.items():
            if key == "role":
                self[key] = ROLE_NAMES[language].get(value, SOME[language]["role"]) if isinstance(value, str) else None
            elif key == "pack":
                self[key] = PACK_NAMES[language].get(value, SOME[language]["pack"]) if isinstance(value, str) else None
            elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                # Only numbers: a word the other side or a check wrote is never put into a sentence.
                self[key] = str(value) if isinstance(value, int) else f"{value:.1f}"
        for key in [key for key, value in self.items() if value is None]:
            del self[key]

    def __missing__(self, key: str) -> str:
        return SOME[self.language].get(key, SOME[self.language]["number"])


def explain(issue: Issue) -> Explained:
    """The issue in Chinese and English, for a shop owner: what is missing and who is to put it right."""
    zh, en = EXPLANATIONS[issue.code]
    return Explained(zh.format_map(_Values(ZH, issue.params)), en.format_map(_Values(EN, issue.params)))
