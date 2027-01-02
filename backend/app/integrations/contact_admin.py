"""Finding, showing and deleting the contact details customers handed over (CHAT-TASK-239).

DESIGN_CONTACT_FORM.md 7 ("commands") and the first half of 12.11: the rules of
the `contact` operator commands, which only Acuven staff run. Every function
runs on the caller's Connection, in the caller's transaction, and neither
commits nor rolls back; every moment is the caller's.

- Only details handed over count, those with `sent_at`, and only the tenant's
  own: an invocation id of another tenant's is one there is none of, and the
  refusal says no more than it would for an id never made.
- `find` takes one `Query`, read by `read_query` from one line of JSON with
  exactly one of `QUERY_FIELDS`. A phone is tidied as the form tidies it, and
  an email compared without regard to case: for these every row of the tenant
  is opened and compared, `BATCH` at a time, those that cannot be read skipped
  and counted. By member, ref or invocation id, one that cannot be read is
  listed and said to be. At most `MAX_LISTED` are listed, newest first, and the
  rest counted. What is listed is partly hidden (`contacts.masked`); a ref
  whose digits hold the phone, `+60` dropped for a Malaysian one, or that holds
  the email, ignoring case, is not listed, nor is one whose details cannot be
  read to compare.
- `show` gives one in full. It needs a reason, and is recorded before the
  caller prints it; one that cannot be read is refused and not recorded.
- `plan_delete` lists what `delete` would delete, changing nothing. `delete`
  deletes up to `MAX_DELETE`, readable or not, and in the same transaction
  empties the summary and the result text of the card with the same
  invocation id, nothing else of it. It locks the tenant's row shared, then
  each card FOR UPDATE and then its details, the invocation ids in order, and
  judges only once they are locked: a card `sending` or `unknown` first sent
  less than `RECHECK_HOURS` ago may still be sent again, so its details are
  not deleted, and neither is any other of that run. A card no longer there
  does not stop it. Only ours are deleted: the business system's copy is the
  merchant's to delete.

A reason is `MIN_REASON` to `MAX_REASON` characters on one line, with no `@`
and no run of seven digits or more, spaces and hyphens between them counted,
unless the run is a date written as 2026-12-31: a reason never carries a phone
or an email. Each `show` and each detail deleted writes one config_change row,
`action_contact.show` or `action_contact.delete`, whose `changes` are the
invocation id and the reason alone. No log line, message, repr or record here
carries the details, nor the phone or email looked for.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.integrations import contact_store, contacts
from app.integrations import service as integrations
from app.integrations.actions import RECHECK_HOURS, SENDING, UNKNOWN
from app.tenancy import service

CONTACT = contact_store.CONTACT
ACTION = integrations.ACTION
TENANT = integrations.TENANT
CONFIG_CHANGE = service.CONFIG_CHANGE

# What `find` looks by, as the line of JSON names it.
PHONE = "phone"
EMAIL = "email"
SUBJECT = "subject"
REF = "ref"
INVOCATION_ID = "invocation_id"
QUERY_FIELDS = (PHONE, EMAIL, SUBJECT, REF, INVOCATION_ID)
QUERY_FORM = '{"phone": "..."}, or one of ' + ", ".join(QUERY_FIELDS[1:]) + " in its place"
# The longest each can be: no row holds a longer one.
_LIMITS = {
    SUBJECT: CONTACT.c.subject.type.length,
    REF: CONTACT.c.ref.type.length,
    INVOCATION_ID: CONTACT.c.invocation_id.type.length,
}

MAX_LISTED = 50
BATCH = 500
MAX_DELETE = 50
MIN_REASON = 3
MAX_REASON = 200

SHOW = "show"
DELETE = "delete"

# The stand-in name a phone or email looked for is checked with, as the form checks one.
_CHECKED_NAME = "-"
# A run of digits, spaces and hyphens between them counted; and the one such run a reason may have.
_DIGIT_RUN = re.compile(r"\d(?:[ \-]*\d)*")
_DATE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])")
MAX_REASON_DIGITS = 6
_AT_SIGNS = ("@", "＠")
_LINE_BREAKING = frozenset({"Cc", "Cs", "Zl", "Zp"})
_MALAYSIA = "+60"


@dataclass(frozen=True, repr=False)
class Query:
    """What `find` looks for: one of `QUERY_FIELDS` and its value; a phone tidied. The repr shows the field alone."""

    field: str
    value: str

    def __repr__(self) -> str:
        return f"Query({self.field})"


@dataclass(frozen=True)
class Listed:
    """One detail handed over as the commands list it: partly hidden, `masked` None when it cannot be read.

    `ref` is None when there is none or it is not listed; `ref_hidden` says which.
    """

    id: int
    invocation_id: str
    capability: str
    created_at: datetime
    sent_at: datetime
    ref: str | None = field(repr=False)
    ref_hidden: bool
    masked: dict[str, Any] | None = field(repr=False)

    @property
    def readable(self) -> bool:
        return self.masked is not None


@dataclass(frozen=True)
class Found:
    """What `find` found: at most `MAX_LISTED`, newest first; how many more; and, by phone or email, how many
    could not be compared."""

    listed: tuple[Listed, ...]
    more: int
    unreadable: int | None = None


@dataclass(frozen=True)
class Shown:
    """One detail handed over, in full; the repr shows neither it nor whose it is."""

    id: int
    invocation_id: str
    capability: str
    conversation_id: str
    subject: str | None = field(repr=False)
    created_at: datetime
    sent_at: datetime
    ref: str | None = field(repr=False)
    contact: contacts.Contact = field(repr=False)


@dataclass(frozen=True)
class Planned:
    """One detail `delete` would delete: as listed, its card's status (None when the card is gone), and the
    moment before which it cannot be deleted, None when it can now."""

    listed: Listed
    card_status: str | None
    not_before: datetime | None

    @property
    def deletable(self) -> bool:
        return self.not_before is None


@dataclass(frozen=True)
class Deleted:
    """What `delete` did: the details deleted, by invocation id in order, and how many cards were cleared."""

    invocation_ids: tuple[str, ...]
    cards_cleared: int


# --- checks, without a database


class _Pairs(list):
    """A JSON object as the pairs it was written with, so that a key given twice is seen."""


def read_query(line: object) -> Query:
    """The one line of JSON `find` reads: exactly one of `QUERY_FIELDS`, its value text.

    Refused, never quoting what was given, when it is not JSON, not an
    object, has more or fewer than one key or one not listed, or a value that
    is not text, is empty, is longer than any kept, or is not a phone or an
    email as the form takes them.
    """
    said = f"give one line of JSON with exactly one of {', '.join(QUERY_FIELDS)}, as {QUERY_FORM}"
    if not isinstance(line, str) or not line.strip():
        raise service.Refused(f"nothing to find was given: {said}")
    try:
        value = json.loads(line, object_pairs_hook=_Pairs)
    except (ValueError, RecursionError):
        raise service.Refused(f"what to find is not JSON: {said}") from None
    if not isinstance(value, _Pairs):
        raise service.Refused(f"what to find is not a JSON object: {said}")
    if len(value) != 1:
        raise service.Refused(f"what to find has {len(value)} keys: {said}")
    [(key, given)] = value
    if key not in QUERY_FIELDS:
        raise service.Refused(f"what to find has a key it does not take: {said}")
    if not isinstance(given, str) or not given.strip():
        raise service.Refused(f"the {key} to find is not text, or is empty")
    given = given.strip()
    if key == PHONE:
        checked = contacts.check_contact({"name": _CHECKED_NAME, PHONE: given}, contacts.ADDRESS_NONE)
        if not checked.ok:
            raise service.Refused(
                "the phone to find is not written as the form takes one: 0 and the number for Malaysia, or + and "
                "the country code"
            )
        return Query(PHONE, checked.contact.phone)
    if key == EMAIL:
        checked = contacts.check_contact({"name": _CHECKED_NAME, EMAIL: given}, contacts.ADDRESS_NONE)
        if not checked.ok:
            raise service.Refused("the email to find is not written as the form takes one")
        return Query(EMAIL, checked.contact.email)
    if len(given) > _LIMITS[key]:
        raise service.Refused(f"the {key} to find is longer than any kept: at most {_LIMITS[key]} characters")
    return Query(key, given)


def check_reason(reason: object) -> str:
    """Why the details are shown or deleted, without surrounding whitespace; never a phone or an email."""
    if not isinstance(reason, str) or not reason.strip():
        raise service.Refused("a reason is required: say why, in --reason")
    reason = reason.strip()
    if not MIN_REASON <= len(reason) <= MAX_REASON:
        raise service.Refused(f"the reason is {MIN_REASON} to {MAX_REASON} characters; this one is {len(reason)}")
    if any(unicodedata.category(char) in _LINE_BREAKING for char in reason):
        raise service.Refused("the reason is one line, with no control characters")
    if any(sign in reason for sign in _AT_SIGNS):
        raise service.Refused("the reason may not have an @: it never carries an email")
    for run in _DIGIT_RUN.finditer(reason):
        digits = sum(char.isdigit() for char in run.group())
        if digits > MAX_REASON_DIGITS and not _DATE.fullmatch(run.group()):
            raise service.Refused(
                f"the reason may not have {MAX_REASON_DIGITS + 1} digits or more in a row, spaces and hyphens "
                "between them counted, unless it is a date as 2026-12-31: it never carries a phone"
            )
    return reason


def check_invocation_id(invocation_id: object) -> str:
    if not isinstance(invocation_id, str) or not invocation_id.strip():
        raise service.Refused("an invocation id is required: --invocation-id, as contact find lists it")
    invocation_id = invocation_id.strip()
    if len(invocation_id) > _LIMITS[INVOCATION_ID] or any(
        unicodedata.category(char) in _LINE_BREAKING for char in invocation_id
    ):
        raise service.Refused(f"an invocation id is at most {_LIMITS[INVOCATION_ID]} characters on one line")
    return invocation_id


def check_invocation_ids(invocation_ids: object) -> tuple[str, ...]:
    """1 to `MAX_DELETE` invocation ids, each once, in the order first given."""
    if not isinstance(invocation_ids, (list, tuple)) or not invocation_ids:
        raise service.Refused("give --invocation-id once for each, as contact find lists them")
    checked = tuple(dict.fromkeys(check_invocation_id(invocation_id) for invocation_id in invocation_ids))
    if len(checked) > MAX_DELETE:
        raise service.Refused(f"at most {MAX_DELETE} are deleted at once; {len(checked)} were given")
    return checked


def holds_phone_or_email(ref: str, contact: contacts.Contact) -> bool:
    """Whether the ref's digits hold the phone, `+60` dropped for a Malaysian one, or the ref holds the email."""
    if contact.phone is not None:
        phone = contact.phone
        wanted = phone[len(_MALAYSIA):] if phone.startswith(_MALAYSIA) else phone[1:]
        if wanted in "".join(char for char in ref if char.isdigit()):
            return True
    return contact.email is not None and contact.email.lower() in ref.lower()


def _matches(contact: contacts.Contact, query: Query) -> bool:
    if query.field == PHONE:
        return contact.phone == query.value
    return contact.email is not None and contact.email.lower() == query.value.lower()


# --- in the caller's transaction


def _tenant_id(connection: Connection, slug: str) -> int:
    slug = service.check_slug(slug)
    found = connection.execute(sa.select(TENANT.c.id).where(TENANT.c.slug == slug)).scalar()
    if found is None:
        raise service.NotFound(f"no tenant has the slug {slug!r}")
    return found


def _handed_over(tenant_id: int) -> tuple[sa.ColumnElement[bool], ...]:
    return CONTACT.c.tenant_id == tenant_id, CONTACT.c.sent_at.is_not(None)


def _none_such(slug: str, invocation_id: str) -> service.NotFound:
    # The same words for another tenant's: it is not said to be there.
    return service.NotFound(
        f"the tenant {slug!r} has no contact handed over with the invocation id {invocation_id!r}"
    )


def _listed(row: sa.Row, reading: contact_store.Reading) -> Listed:
    if reading.found:
        masked = contacts.masked(reading.contact)
        hidden = row.ref is not None and holds_phone_or_email(row.ref, reading.contact)
    else:
        # Nothing to compare it with: not listed.
        masked = None
        hidden = row.ref is not None
    return Listed(
        id=row.id,
        invocation_id=row.invocation_id,
        capability=row.capability,
        created_at=row.created_at,
        sent_at=row.sent_at,
        ref=None if hidden else row.ref,
        ref_hidden=hidden,
        masked=masked,
    )


_LISTED_COLUMNS = (
    CONTACT.c.id, CONTACT.c.invocation_id, CONTACT.c.capability, CONTACT.c.created_at, CONTACT.c.sent_at,
    CONTACT.c.ref,
)


def _newest_first(listed: list[Listed]) -> list[Listed]:
    return sorted(listed, key=lambda entry: (entry.sent_at, entry.id), reverse=True)


def find(connection: Connection, *, slug: str, query: Query) -> Found:
    """The tenant's details handed over that `query` finds, partly hidden, as the module's docstring has it."""
    if not isinstance(query, Query):
        raise TypeError("the query is a contact_admin.Query, as read_query gives it")
    tenant_id = _tenant_id(connection, slug)
    if query.field in (PHONE, EMAIL):
        return _compared(connection, tenant_id, query)
    column = CONTACT.c[query.field]
    where = (*_handed_over(tenant_id), column == query.value)
    total = connection.execute(sa.select(sa.func.count()).select_from(CONTACT).where(*where)).scalar_one()
    rows = connection.execute(
        sa.select(*_LISTED_COLUMNS).where(*where)
        .order_by(CONTACT.c.sent_at.desc(), CONTACT.c.id.desc()).limit(MAX_LISTED)
    ).all()
    listed = []
    for row in rows:
        reading = contact_store.read_contact(connection, row.invocation_id)
        if reading.outcome != contact_store.MISSING:
            listed.append(_listed(row, reading))
    return Found(tuple(listed), max(total - len(rows), 0))


def _compared(connection: Connection, tenant_id: int, query: Query) -> Found:
    """Every detail of the tenant handed over opened and compared, `BATCH` at a time by id."""
    matched: list[Listed] = []
    unreadable = 0
    after = 0
    while True:
        rows = connection.execute(
            sa.select(*_LISTED_COLUMNS).where(*_handed_over(tenant_id), CONTACT.c.id > after)
            .order_by(CONTACT.c.id).limit(BATCH)
        ).all()
        if not rows:
            break
        for row in rows:
            reading = contact_store.read_contact(connection, row.invocation_id)
            if reading.outcome == contact_store.UNREADABLE:
                unreadable += 1
            elif reading.found and _matches(reading.contact, query):
                matched.append(_listed(row, reading))
        after = rows[-1].id
    ordered = _newest_first(matched)
    return Found(tuple(ordered[:MAX_LISTED]), max(len(ordered) - MAX_LISTED, 0), unreadable)


def _record(
    connection: Connection, *, actor: str, operation: str, tenant_id: int, row_id: int, invocation_id: str,
    reason: str, now: datetime,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=f"{CONTACT.name}.{operation}",
            target_type=CONTACT.name,
            target_id=row_id,
            changes={"invocation_id": invocation_id, "reason": reason},
            created_at=integrations._sql(now),
        )
    )


def _handed_over_row(connection: Connection, tenant_id: int, invocation_id: str, lock: bool) -> sa.Row | None:
    query = sa.select(*_LISTED_COLUMNS, CONTACT.c.conversation_id, CONTACT.c.subject).where(
        *_handed_over(tenant_id), CONTACT.c.invocation_id == invocation_id
    )
    return connection.execute(query.with_for_update() if lock else query).first()


def show(
    connection: Connection, *, actor: str, slug: str, invocation_id: str, reason: str, now: datetime
) -> Shown:
    """One detail handed over, in full, its showing recorded; refused, unrecorded, when it cannot be read."""
    actor = service.check_actor(actor)
    reason = check_reason(reason)
    invocation_id = check_invocation_id(invocation_id)
    tenant_id = _tenant_id(connection, slug)
    row = _handed_over_row(connection, tenant_id, invocation_id, lock=False)
    if row is None:
        raise _none_such(slug, invocation_id)
    reading = contact_store.read_contact(connection, invocation_id)
    if reading.outcome == contact_store.UNREADABLE:
        raise service.Refused(
            f"the contact of the invocation {invocation_id!r} cannot be read with the keys configured: nothing is "
            "shown and nothing recorded; contact delete can still delete it"
        )
    if not reading.found:
        raise _none_such(slug, invocation_id)
    _record(
        connection, actor=actor, operation=SHOW, tenant_id=tenant_id, row_id=row.id, invocation_id=invocation_id,
        reason=reason, now=now,
    )
    return Shown(
        id=row.id,
        invocation_id=invocation_id,
        capability=row.capability,
        conversation_id=row.conversation_id,
        subject=row.subject,
        created_at=row.created_at,
        sent_at=row.sent_at,
        ref=row.ref,
        contact=reading.contact,
    )


def _planned(
    connection: Connection, slug: str, tenant_id: int, invocation_id: str, now: datetime, lock: bool
) -> Planned:
    """One detail to delete, its card read first and then it, each FOR UPDATE with `lock`."""
    card_query = sa.select(ACTION.c.id, ACTION.c.status, ACTION.c.sent_at).where(
        ACTION.c.tenant_id == tenant_id, ACTION.c.invocation_id == invocation_id
    )
    card = connection.execute(card_query.with_for_update() if lock else card_query).first()
    row = _handed_over_row(connection, tenant_id, invocation_id, lock)
    if row is None:
        raise _none_such(slug, invocation_id)
    # Locking, as the rows judged on are: a plain read would see the transaction's first snapshot.
    reading = contact_store.read_contact(connection, invocation_id, lock=lock)
    not_before = None
    if card is not None and card.status in (SENDING, UNKNOWN) and card.sent_at is not None:
        until = card.sent_at + timedelta(hours=RECHECK_HOURS)
        if until > now:
            not_before = until
    return Planned(_listed(row, reading), None if card is None else card.status, not_before)


def plan_delete(connection: Connection, *, slug: str, invocation_ids: list[str], now: datetime) -> tuple[Planned, ...]:
    """What `delete` would delete, in the order given, with whether each can be deleted now; changes nothing."""
    invocation_ids = check_invocation_ids(invocation_ids)
    tenant_id = _tenant_id(connection, slug)
    return tuple(
        _planned(connection, slug, tenant_id, invocation_id, now, lock=False) for invocation_id in invocation_ids
    )


def delete(
    connection: Connection, *, actor: str, slug: str, invocation_ids: list[str], reason: str, now: datetime
) -> Deleted:
    """The details deleted, with their cards' summary and result text, each recorded; all or none.

    Refused, deleting nothing, when one is not the tenant's or was never
    handed over, or when one's card may still be sent again: the refusal says
    from when each can be.
    """
    actor = service.check_actor(actor)
    reason = check_reason(reason)
    invocation_ids = check_invocation_ids(invocation_ids)
    tenant_id = _tenant_id(connection, slug)
    integrations._lock_tenant_shared(connection, tenant_id)
    planned = [
        _planned(connection, slug, tenant_id, invocation_id, now, lock=True) for invocation_id in sorted(invocation_ids)
    ]
    held = [plan for plan in planned if not plan.deletable]
    if held:
        raise service.Refused(
            "nothing was deleted: "
            + "; ".join(
                f"the contact of the invocation {plan.listed.invocation_id!r} cannot be deleted before "
                f"{plan.not_before}, as its card is {plan.card_status} and may still be sent again until then"
                for plan in held
            )
        )
    cleared = 0
    for plan in planned:
        invocation_id = plan.listed.invocation_id
        contact_store.delete_contact(connection, invocation_id)
        if plan.card_status is not None:
            # What the business system wrote may carry the details (section 7); nothing else of the card changes.
            connection.execute(
                ACTION.update()
                .where(ACTION.c.tenant_id == tenant_id, ACTION.c.invocation_id == invocation_id)
                .values(summary="", result_text=None)
            )
            cleared += 1
        _record(
            connection, actor=actor, operation=DELETE, tenant_id=tenant_id, row_id=plan.listed.id,
            invocation_id=invocation_id, reason=reason, now=now,
        )
    return Deleted(tuple(plan.listed.invocation_id for plan in planned), cleared)
