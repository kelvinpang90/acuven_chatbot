"""Running an acceptance against a business system, from the database and back (CHAT-TASK-206, 213 and 240).

DESIGN_CAPABILITY_PACKS.md 6.1, 13.5 and 13.6; DESIGN_MORE_PACKS.md 12.5. The
`integration accept` command's work, in three steps, so that no transaction or
connection is held while the business system is asked:

- `prepare` reads, in a short transaction of its own, the integration, its
  current outbound key, its stored manifest and its link hosts, and which packs
  to run: the manifest's ready ones, or those named, each of which must be
  ready. The enquiry, quotes and service packs are run as any other
  (CHAT-TASK-240); the operator names, in `preview_tested`, those whose
  business system has its own test that a preview keeps nothing
  (DESIGN_CONTACT_FORM.md 12.11), and one named that this run does not check is
  refused. No key, a manifest that cannot be read or no pack to run is
  refused, saying which, and nothing is sent. Whether the integration is
  enabled, or any capability open, is not asked: a pack is run so that its
  capabilities can be opened.
- `ask` runs app.integrations.acceptance's checks through the contract's
  client, with no database at all; a link is opened by
  app.integrations.link_check, against the hosts the plan read, and the time
  is asked of a UTC clock each time a link comes back.
- `store` stores each pack's result in another transaction, through
  app.integrations.pack_service's `store_acceptance`, run again once on a
  deadlock. The ordering pack's is not stored when the link hosts are not those
  the plan read.

`read_input` reads what standard input gives: one line of JSON with test
members a and b and the delivery pack's places, each of them left out when not
given, or an empty line for none:
`{"a": {"customer": ..., "order": ...}, "b": {...}, "delivery": {"served": {"state": "MY-07"}, "unserved": {"postcode": ...}}}`.
a and b come together. A place has only `state` (`MY-01` to `MY-16`),
`postcode` and `country` (two capital letters), all text, and one in Malaysia,
`MY` or no country, a state or a postcode; `unserved` null is "delivered
everywhere", left out not given; `served` is never null; `delivery` null is as
left out. Anything else, a field more included, or a and b one member or one
order, is refused before anything is asked; the message never quotes it.
`places_for` then takes the places for a run with the delivery pack only, and
refuses a country the manifest's delivery.quote does not take. `read_members`
is the members alone, as before.

Every request says what it is: `customer.verified_via` is `acceptance` for a
test member and the customer is none for no one; the conversation is
`acceptance-` and random digits, on `webchat` in `en`, no customer's; the level
is the manifest's. `read` invokes only a capability whose level is `read`, and
`preview` only previews: there is no way here to send a write. A contact role
is previewed by no one with `contact_given` and `address_given` as the check
asks, and never any contact details. A role no ready
pack's capability takes is not asked, and is not reached as no capability.

Nothing here logs, prints or keeps a key, a test member, an order, a place, a
link or anything the business system answered: the results are
app.integrations.acceptance's codes and numbers only.
"""
from __future__ import annotations

import json
import re
import secrets
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.integrations import acceptance, capabilities, client, link_check, pack_service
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
# Packs that ask as the test members, and the one that asks at the operator's places.
MEMBER_PACKS = (pack_rules.ORDERS, pack_rules.REFUNDS)
PLACES_PACK = pack_rules.DELIVERY
# Packs whose check 18 the operator says (DESIGN_CONTACT_FORM.md 12.11).
CONTACT_PACKS = acceptance.CONTACT_PACKS
MEMBERS_FORM = '{"a": {"customer": "...", "order": "..."}, "b": {"customer": "...", "order": "..."}}'
# Standard input's field of the places.
PLACES_KEY = "delivery"
DELIVERY_FORM = '"delivery": {"served": {"state": "MY-07"}, "unserved": {"postcode": "..."}}'
INPUT_FORM = f'{MEMBERS_FORM[:-1]}, {DELIVERY_FORM}}}'
SERVED, UNSERVED = "served", "unserved"
PLACE_FIELDS = ("state", "postcode", "country")
HOME = "MY"
# A member as the client sends one, and an order's `ref` (SUPPORT_CONTRACT_V1.md 12.4); a state and a country
# as delivery.quote takes them (12.7).
_CUSTOMER = re.compile(r"[\x21-\x7e]{1,128}")
_ORDER = re.compile(r"[A-Za-z0-9._:\-]{1,100}")
_STATE = re.compile(r"MY-(?:0[1-9]|1[0-6])")
_COUNTRY = re.compile(r"[A-Z]{2}")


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
    # The hosts an order link may use when the run started; None for none registered.
    link_hosts: tuple[str, ...] | None = field(default=None, repr=False)
    # The contact packs of `packs` whose business system the operator said tests that a preview keeps nothing.
    preview_tested: tuple[str, ...] = ()

    @property
    def needs_members(self) -> bool:
        return any(pack in MEMBER_PACKS for pack in self.packs)

    @property
    def needs_places(self) -> bool:
        return PLACES_PACK in self.packs

    @property
    def needs_input(self) -> bool:
        """Whether standard input is to be read."""
        return self.needs_members or self.needs_places


@dataclass(frozen=True)
class Given:
    """What standard input gave: test members a and b, and the delivery pack's places; None for not given."""

    members: acceptance.Members | None = field(default=None, repr=False)
    places: acceptance.Places | None = field(default=None, repr=False)


# --- before asking, in a transaction of its own


def _plan(connection: Connection, actor: str, slug: str, kind: str, named: Sequence[str] | None,
          preview_tested: Sequence[str] | None) -> Plan:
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
    else:
        wanted = list(ready)
    if not wanted:
        raise service.Refused(
            f"the manifest of {whose} has no ready pack to run: see what each lacks with integration packs; "
            "nothing was sent"
        )
    tested = pack_service.check_packs(list(preview_tested or ()))
    # Said for a pack this run does not check: the operator meant another run (DESIGN_CONTACT_FORM.md 12.11).
    stray = [pack for pack in tested if pack not in wanted or pack not in CONTACT_PACKS]
    if stray:
        raise service.Refused(
            f"said to test its previews, but not a pack of {', '.join(CONTACT_PACKS)} this run checks: "
            f"{', '.join(stray)}; nothing was sent"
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
        link_hosts=pack_service._link_hosts(row.link_hosts),
        preview_tested=tuple(tested),
    )


def prepare(engine: Engine, *, actor: str, slug: str, kind: str, packs: Sequence[str] | None = None,
            preview_tested: Sequence[str] | None = None) -> Plan:
    """What the run starts from, read and let go of before anything is asked; `packs` None for every ready one.

    `preview_tested` are the contact packs whose business system, the
    operator says, has its own test that a preview keeps nothing; each must be
    one this run checks.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = integrations.check_kind(kind)
    return integrations._transaction(
        engine, lambda connection: _plan(connection, actor, slug, kind, packs, preview_tested))


_REFUSED = (
    f"standard input is one line of JSON, {INPUT_FORM}, with a and b together and delivery each left out when "
    "not given, or an empty line for none"
)


def read_input(line: str) -> Given:
    """Test members a and b and the places from one line of JSON; none for an empty line. Refused, never quoting
    it, otherwise."""
    if not line.strip():
        return Given()
    try:
        given = json.loads(line)
    except (ValueError, RecursionError):
        raise service.Refused(f"{_REFUSED}; it could not be read as JSON") from None
    if not isinstance(given, dict) or not set(given) <= {acceptance.A, acceptance.B, PLACES_KEY}:
        raise service.Refused(f"{_REFUSED}; it has more than a, b and delivery, or is not an object")
    members = None
    if acceptance.A in given or acceptance.B in given:
        if not (acceptance.A in given and acceptance.B in given):
            raise service.Refused(f"{_REFUSED}; it does not have a and b together")
        members = _members(given)
    delivery = given.get(PLACES_KEY)
    return Given(members, None if delivery is None else _places(delivery))


def read_members(line: str) -> acceptance.Members | None:
    """Test members a and b from one line of JSON; None for an empty line or none given."""
    return read_input(line).members


def _members(given: dict) -> acceptance.Members:
    refused = _REFUSED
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


def _places(delivery: object) -> acceptance.Places:
    if not isinstance(delivery, dict) or not set(delivery) <= {SERVED, UNSERVED}:
        raise service.Refused(f"{_REFUSED}; delivery is not an object of served and unserved, and only them")
    if SERVED in delivery and delivery[SERVED] is None:
        raise service.Refused(f"{_REFUSED}; delivery's served is never null: leave it out when not given")
    served = _place(delivery[SERVED], SERVED) if SERVED in delivery else None
    if UNSERVED not in delivery:
        return acceptance.Places(served=served)
    if delivery[UNSERVED] is None:
        # Delivered everywhere.
        return acceptance.Places(served=served, everywhere=True)
    return acceptance.Places(served=served, unserved=_place(delivery[UNSERVED], UNSERVED))


def _place(place: object, which: str) -> dict[str, str]:
    """One place as delivery.quote takes it (SUPPORT_CONTRACT_V1.md 12.7); the postcode's form is not looked at."""
    if not isinstance(place, dict) or not set(place) <= set(PLACE_FIELDS) or not all(
        isinstance(value, str) for value in place.values()
    ):
        raise service.Refused(f"{_REFUSED}; delivery's {which} is not an object of state, postcode and country, "
                              "each text")
    if "state" in place and not _STATE.fullmatch(place["state"]):
        raise service.Refused(f"{_REFUSED}; delivery's {which} state is not one of MY-01 to MY-16")
    if "postcode" in place and not place["postcode"].strip():
        raise service.Refused(f"{_REFUSED}; delivery's {which} postcode is empty")
    if "country" in place and not _COUNTRY.fullmatch(place["country"]):
        raise service.Refused(f"{_REFUSED}; delivery's {which} country is not two capital letters")
    if place.get("country", HOME) == HOME and "state" not in place and "postcode" not in place:
        raise service.Refused(f"{_REFUSED}; delivery's {which} is in Malaysia, and has neither a state nor a postcode")
    return dict(place)


def _takes_country(manifest: manifests.Manifest) -> bool:
    return any(
        capability.role == pack_rules.DELIVERY_QUOTE and not capability.verifies
        and "country" in dict(capability.input_schema.properties)
        for capability in manifest.capabilities
    )


def places_for(plan: Plan, given: Given) -> acceptance.Places | None:
    """The places to check: None for a run without the delivery pack, whatever was given. Refused, with nothing
    sent, for a place with a country when the manifest's delivery.quote takes none."""
    if not plan.needs_places or given.places is None:
        return None
    places = given.places
    if any(place is not None and "country" in place for place in (places.served, places.unserved)) \
            and not _takes_country(plan.manifest):
        raise service.Refused(
            f"a place given has a country, and the manifest's {pack_rules.DELIVERY_QUOTE} takes no country: give "
            "the places without it; nothing was sent"
        )
    return places


# --- asking, with no database


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _reply(answer: client.Answer, data: object) -> acceptance.Reply:
    if answer.outcome != client.ANSWERED:
        return acceptance.Reply(unreached=answer.outcome, seconds=answer.seconds)
    if answer.status == "error":
        return acceptance.Reply(error=answer.error_code, seconds=answer.seconds)
    return acceptance.Reply(data=data, seconds=answer.seconds)


def ask(
    plan: Plan, members: acceptance.Members | None, *, places: acceptance.Places | None = None,
    now: Callable[[], datetime] | None = None, transport_factory: client.TransportFactory | None = None,
    link_transport_factory: client.TransportFactory | None = None,
) -> tuple[acceptance.PackRun, ...]:
    """Each pack of the plan run against the business system; a write is only ever previewed.

    `now` is the clock a link's expiry is judged by, UTC's when not given;
    `link_transport_factory` is app.integrations.link_check's.
    """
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

    def contact_preview(role: str, input: dict, contact_given: bool, address_given: bool) -> acceptance.Reply:
        capability = holders.get(role)
        if capability is None or capability.risk not in (manifests.WRITE_LOW, manifests.WRITE_CONFIRM):
            return acceptance.Reply(unreached=client.NO_CAPABILITY)
        # By no one, and only whether the form was filled in: there are no contact details to send.
        answer = client.preview(
            plan.endpoint, capability.name, risk=capability.risk, tenant_ref=plan.tenant_ref,
            conversation=conversation, customer=None, input=input, contact_given=contact_given,
            address_given=address_given, seconds_left=CALL_SECONDS, transport_factory=transport_factory,
        )
        return _reply(answer, {"status": answer.status, "summary": answer.summary})

    def open_link(url: str, hosts: tuple[str, ...]) -> str:
        return link_check.open_link(url, hosts, transport_factory=link_transport_factory)

    return acceptance.accept(
        plan.manifest, plan.packs, read, preview, members, places=places, link_hosts=plan.link_hosts or (),
        now=now or _utc_now, open_link=open_link, contact_preview=contact_preview,
        preview_tested=plan.preview_tested,
    )


# --- after asking, in another transaction


def store(engine: Engine, plan: Plan, runs: Sequence[acceptance.PackRun]) -> tuple[pack_service.Stored, ...]:
    """Each pack's run stored, or said why not; all in one transaction, run again once on a deadlock."""

    def work(connection: Connection) -> tuple[pack_service.Stored, ...]:
        return tuple(
            pack_service.store_acceptance(
                connection, actor=plan.actor, slug=plan.slug, kind=plan.kind, pack=run.pack, result=run.result,
                checks=run.as_list(), base_url=plan.endpoint.base_url, tenant_ref=plan.tenant_ref,
                definition=plan.definitions[run.pack], ran_at=plan.ran_at, link_hosts=plan.link_hosts,
            )
            for run in runs
        )

    return integrations._transaction(engine, work)
