"""Running an acceptance against a business system, from the database and back (CHAT-TASK-206).

DESIGN_CAPABILITY_PACKS.md 6.1, 13.5 and 13.6. The `integration accept`
command's work, in three steps, so that no transaction or connection is held
while the business system is asked:

- `prepare` reads, in a short transaction of its own, the integration, its
  current outbound key and its stored manifest, and which packs to run: the
  manifest's ready ones, or those named, each of which must be ready. No key, a
  manifest that cannot be read or no pack to run is refused, saying which, and
  nothing is sent. Until CHAT-TASK-213, `NOT_VERIFIABLE_YET` are skipped among
  the ready ones, and said so, and a run naming one is refused. Whether the integration is enabled, or any capability open,
  is not asked: a pack is run so that its capabilities can be opened.
- `ask` runs app.integrations.acceptance's checks through the contract's
  client, with no database at all.
- `store` stores each pack's result in another transaction, through
  app.integrations.pack_service's `store_acceptance`, run again once on a
  deadlock.

`read_members` reads test members a and b, as standard input gives them: one
line of JSON, `{"a": {"customer": ..., "order": ...}, "b": {...}}`, or an empty
line for none. Anything else, or a and b one member or one order, is refused
before anything is asked; the message never quotes it.

Every request says what it is: `customer.verified_via` is `acceptance` for a
test member and the customer is none for no one; the conversation is
`acceptance-` and random digits, on `webchat` in `en`, no customer's; the level
is the manifest's. `read` invokes only a capability whose level is `read`, and
`preview` only previews: there is no way here to send a write. A role no ready
pack's capability takes is not asked, and is not reached as no capability.

Nothing here logs, prints or keeps a key, a test member, an order or anything
the business system answered: the results are app.integrations.acceptance's
codes and numbers only.
"""
from __future__ import annotations

import json
import re
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.integrations import acceptance, capabilities, client, pack_service
from app.integrations import manifest as manifests
from app.integrations import packs as pack_rules
from app.integrations import service as integrations
from app.tenancy import service

VERIFIED_VIA = "acceptance"
CONVERSATION_PREFIX = "acceptance-"
CHANNEL = "webchat"
LOCALE = "en"
# What each request is given (15.4): a read may be tried once more within it.
CALL_SECONDS = 10.0
# Packs that ask as the test members.
MEMBER_PACKS = (pack_rules.ORDERS, pack_rules.REFUNDS)
MEMBERS_FORM = '{"a": {"customer": "...", "order": "..."}, "b": {"customer": "...", "order": "..."}}'
# Packs app.integrations.acceptance has no checks for until CHAT-TASK-213 (DESIGN_MORE_PACKS.md 12.4), and what
# is said of them: a run skips them, and one naming them is refused.
NOT_VERIFIABLE_YET = (pack_rules.DELIVERY, pack_rules.ORDERING)
NOT_VERIFIABLE_SAID = (
    "cannot be verified yet: the acceptance has no checks for the delivery and ordering packs until CHAT-TASK-213"
)
# A member as the client sends one, and an order's `ref` (SUPPORT_CONTRACT_V1.md 12.4).
_CUSTOMER = re.compile(r"[\x21-\x7e]{1,128}")
_ORDER = re.compile(r"[A-Za-z0-9._:\-]{1,100}")


@dataclass(frozen=True)
class Plan:
    """What a run starts from; the repr shows neither the address nor the key nor the manifest."""

    actor: str
    slug: str
    kind: str
    integration_id: int
    public_id: str
    tenant_ref: str
    endpoint: client.Endpoint
    manifest: manifests.Manifest = field(repr=False)
    packs: tuple[str, ...]
    # Each pack's definition fingerprint when the run started (13.1).
    definitions: dict[str, str] = field(repr=False)
    ran_at: datetime
    # Ready packs left out, being `NOT_VERIFIABLE_YET`.
    skipped: tuple[str, ...] = ()

    @property
    def needs_members(self) -> bool:
        return any(pack in MEMBER_PACKS for pack in self.packs)

    @property
    def skipped_said(self) -> str | None:
        """What to say of the packs skipped; None for none."""
        return f"skipped: {', '.join(self.skipped)} {NOT_VERIFIABLE_SAID}" if self.skipped else None


# --- before asking, in a transaction of its own


def _plan(connection: Connection, actor: str, slug: str, kind: str, named: Sequence[str] | None) -> Plan:
    tenant = connection.execute(sa.select(integrations.TENANT.c.id).where(integrations.TENANT.c.slug == slug)).first()
    if tenant is None:
        raise service.NotFound(f"no tenant has the slug {slug!r}")
    row = connection.execute(
        sa.select(integrations.INTEGRATION).where(
            integrations.INTEGRATION.c.tenant_id == tenant.id, integrations.INTEGRATION.c.kind == kind
        )
    ).first()
    if row is None:
        raise service.NotFound(f"the tenant {slug!r} has no {kind} integration")
    whose = f"the {kind} integration of the tenant {slug!r}"
    outbound = integrations.outbound_key(connection, row.id)
    if outbound is None:
        raise service.Refused(
            f"{whose} has no current {integrations.OUTBOUND} key to sign the requests with: generate one, and put "
            "it in the business system's configuration first; nothing was sent"
        )
    listed = capabilities._listed(row)
    if listed is None:
        raise service.Refused(
            f"{whose} has no manifest that can be read: fetch it with integration check first; nothing was sent"
        )
    manifest, written = listed
    ready = [judged.pack for judged in pack_rules.judge(manifest) if judged.ready]
    if named:
        wanted = pack_service.check_packs(list(named))
        missing = [pack for pack in wanted if pack not in ready]
        if missing:
            raise service.Refused(
                f"the manifest of {whose} has no ready {', '.join(missing)} pack: see what it lacks with "
                "integration packs; nothing was sent"
            )
        # Not ready is said first: that is for the business system to put right.
        not_yet = [pack for pack in wanted if pack in NOT_VERIFIABLE_YET]
        if not_yet:
            raise service.Refused(f"{', '.join(not_yet)} {NOT_VERIFIABLE_SAID}; nothing was sent")
        skipped: tuple[str, ...] = ()
    else:
        wanted = [pack for pack in ready if pack not in NOT_VERIFIABLE_YET]
        skipped = tuple(pack for pack in ready if pack in NOT_VERIFIABLE_YET)
    if not wanted:
        raise service.Refused(
            f"the manifest of {whose} has no ready pack to run: see what each lacks with integration packs; "
            "nothing was sent"
        )
    return Plan(
        actor=actor,
        slug=slug,
        kind=kind,
        integration_id=row.id,
        public_id=row.public_id,
        tenant_ref=row.tenant_ref,
        endpoint=outbound.endpoint,
        manifest=manifest,
        packs=tuple(wanted),
        definitions={pack: pack_rules.definition(manifest, written, pack) for pack in wanted},
        ran_at=integrations._now(),
        skipped=skipped,
    )


def prepare(engine: Engine, *, actor: str, slug: str, kind: str, packs: Sequence[str] | None = None) -> Plan:
    """What the run starts from, read and let go of before anything is asked; `packs` None for every ready one."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    return integrations._transaction(engine, lambda connection: _plan(connection, actor, slug, kind, packs))


def read_members(line: str) -> acceptance.Members | None:
    """Test members a and b from one line of JSON; None for an empty line. Refused, never quoting it, otherwise."""
    if not line.strip():
        return None
    refused = f"the test members are one line of JSON, {MEMBERS_FORM}, or an empty line for none"
    try:
        given = json.loads(line)
    except (ValueError, RecursionError):
        raise service.Refused(f"{refused}; it could not be read as JSON") from None
    if not isinstance(given, dict) or set(given) != {acceptance.A, acceptance.B}:
        raise service.Refused(f"{refused}; it does not have a and b, and only them")
    found = []
    for who in (acceptance.A, acceptance.B):
        entry = given[who]
        if not isinstance(entry, dict) or set(entry) != {"customer", "order"}:
            raise service.Refused(f"{refused}; {who} does not have customer and order, and only them")
        customer, order = entry["customer"], entry["order"]
        if not isinstance(customer, str) or not _CUSTOMER.fullmatch(customer):
            raise service.Refused(f"{refused}; {who}'s customer is not 1 to 128 visible ASCII characters")
        if not isinstance(order, str) or not _ORDER.fullmatch(order):
            raise service.Refused(f"{refused}; {who}'s order is not an order's ref")
        found += [customer, order]
    members = acceptance.Members(*found)
    if members.a_customer == members.b_customer or members.a_order == members.b_order:
        raise service.Refused("test members a and b must be two members, each with an order of their own")
    return members


# --- asking, with no database


def _reply(answer: client.Answer, data: object) -> acceptance.Reply:
    if answer.outcome != client.ANSWERED:
        return acceptance.Reply(unreached=answer.outcome, seconds=answer.seconds)
    if answer.status == "error":
        return acceptance.Reply(error=answer.error_code, seconds=answer.seconds)
    return acceptance.Reply(data=data, seconds=answer.seconds)


def ask(
    plan: Plan, members: acceptance.Members | None, *, transport_factory: client.TransportFactory | None = None
) -> tuple[acceptance.PackRun, ...]:
    """Each pack of the plan run against the business system; a write is only ever previewed."""
    ready = {judged.pack for judged in pack_rules.judge(plan.manifest) if judged.ready}
    holders = {
        capability.role: capability
        for capability in plan.manifest.capabilities
        if capability.role in pack_rules.ROLES and not capability.verifies
        and pack_rules.ROLES[capability.role].pack in ready
    }
    conversation = client.Conversation(f"{CONVERSATION_PREFIX}{secrets.token_hex(8)}", CHANNEL, LOCALE)

    def customer(member: str | None) -> client.Customer | None:
        if member is None or members is None:
            return None
        subject = members.a_customer if member == acceptance.A else members.b_customer
        return client.Customer(subject, VERIFIED_VIA, plan.ran_at)

    def read(role: str, input: dict, member: str | None) -> acceptance.Reply:
        capability = holders.get(role)
        if capability is None or capability.risk != manifests.READ:
            # Never a write: none is invoked from here.
            return acceptance.Reply(unreached=client.NO_CAPABILITY)
        answer = client.invoke(
            plan.endpoint, capability.name, invocation_id=str(uuid.uuid4()), risk=capability.risk,
            tenant_ref=plan.tenant_ref, conversation=conversation, customer=customer(member), input=input,
            seconds_left=CALL_SECONDS, transport_factory=transport_factory,
        )
        return _reply(answer, answer.data)

    def preview(role: str, input: dict, member: str | None) -> acceptance.Reply:
        capability = holders.get(role)
        if capability is None or capability.risk not in (manifests.WRITE_LOW, manifests.WRITE_CONFIRM):
            return acceptance.Reply(unreached=client.NO_CAPABILITY)
        answer = client.preview(
            plan.endpoint, capability.name, risk=capability.risk, tenant_ref=plan.tenant_ref,
            conversation=conversation, customer=customer(member), input=input, seconds_left=CALL_SECONDS,
            transport_factory=transport_factory,
        )
        return _reply(answer, {"summary": answer.summary})

    return acceptance.accept(plan.manifest, plan.packs, read, preview, members)


# --- after asking, in another transaction


def store(engine: Engine, plan: Plan, runs: Sequence[acceptance.PackRun]) -> tuple[pack_service.Stored, ...]:
    """Each pack's run stored, or said why not; all in one transaction, run again once on a deadlock."""

    def work(connection: Connection) -> tuple[pack_service.Stored, ...]:
        return tuple(
            pack_service.store_acceptance(
                connection, actor=plan.actor, slug=plan.slug, kind=plan.kind, pack=run.pack, result=run.result,
                checks=run.as_list(), base_url=plan.endpoint.base_url, tenant_ref=plan.tenant_ref,
                definition=plan.definitions[run.pack], ran_at=plan.ran_at,
            )
            for run in runs
        )

    return integrations._transaction(engine, work)
