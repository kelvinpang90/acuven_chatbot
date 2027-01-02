"""A write's confirmation card: making it, pressing "confirm", and what an answer writes (CHAT-TASK-194).

DESIGN_INTEGRATION.md 7 (C-1 to C-5), the rules common to 15.7 to 15.14, and
the first half of 15.13. Only the database's rules: nothing here sends a
request, touches Redis or the conversation. Every function runs on the
caller's Connection, in the caller's transaction, and neither commits nor
rolls back; every moment is the caller's.

Whose a card is: a member's by the channel and the `subject`, an anonymous
visitor's by the conversation with no `subject`. A member sees and presses a
card that was sent from any of their conversations; one never sent (`draft`,
`cancelled`, `expired`) only from the conversation it was made in. Anywhere
else it is no card at all: None, as if the invocation id were unknown.

The actual status is `actual`'s, and nothing else works it out: a `sending`
`SENDING_SECONDS` after `sent_at` is `unknown`; an `unknown` `RECHECK_HOURS`
after `sent_at` is late, holds no new request back and is not checked again; a
`draft` at its `expires_at` is `expired`. Every bound counts once reached.

Making a card and pressing it lock the tenant's row shared and then the
integration's FOR UPDATE, and judge on locking reads after that, so that two
tabs pressing at once go one after the other; no request is out meanwhile.
What an answer writes locks the tenant's row shared and the card's FOR UPDATE.

The input is stored as `{"text": "..."}`, the JSON text of it with everything
but ASCII escaped, so that a lone surrogate is stored too, and what is sent on
pressing is what was previewed: MySQL's JSON would make a large whole number a
float and order the keys anew. Text the other side wrote has each lone
surrogate made U+FFFD before it is stored; the preview token alone is not, as
it goes back as it came, and a card whose token has one is not made. A final
result, a cancellation or an expiry empties the input and the preview token.

CHAT-TASK-195 adds the rest of 15.13: cancelling; a callback's result; the
cards the cleaning thread clears; the window's list (15.6), each card with
whether it can be checked again and the seconds it has left worked out here;
"seen"; and the last five writes the model is told of. Cancelling and "seen"
lock the tenant's row shared and the card's FOR UPDATE, as an answer does; a
callback too. Clearing changes one row by its primary key, only while it is
still what it was found as, so that a card being pressed meanwhile is never
expired once sent. The flow around these is 196's and 197's.

CHAT-TASK-236 adds the contact form's card (DESIGN_CONTACT_FORM.md 5.1 and
12.9): making a form (`form`, `FORM_MINUTES`, its `address_rule` kept);
"next" in three steps, as no request may be out with a transaction open --
`start_next` before the business system is asked, whose changes the caller
commits whatever comes after, then `next_accepted` or `next_refused` with its
answer; and "edit". A card with an `address_rule` that is never handed over
has its contact details deleted in the same transaction as its status is
written: cancelled, expired, taken the place of, sent back to the form, or
cleared. The contact row is locked after the card's. What the other side wrote,
the summary and the reason it refused, is stored as any other text of theirs,
neither compared nor masked. Nothing calls these yet.

CHAT-TASK-237 gives the window a form's card (12.9's last paragraphs): a
`form` is listed as a `draft` is, with the seconds it has left; a card with an
`address_rule` has its `form`, its `brief` while a `form`, and its contact
details in full with their version and `ref`, read from `action_contact` with
no lock. Details that cannot be read leave that card without them and unable
to be checked again, the other cards as they were; nothing is written. A card
with no form is listed as before, its details never read.

CHAT-TASK-238 gives "confirm" a form's card (DESIGN_CONTACT_FORM.md 5.1, 7,
12.9's last half and 12.10): a `draft` is sent only with the version of the
details pressed on, and with those details, whose moment sent is kept; "check
again" sends the same details, whatever the version, and none at all when they
cannot be read. Details are deleted as the card fails on its first sending
unconnected, its signature refused or no such capability; kept whatever else
the other side answers. An answer's and a callback's text are stored as they
are, an `ok` answer's `ref` kept, even after a callback; a card sent whose
details were deleted by the command has its status only written, no text and
no `ref`. A card with no form is pressed and answered as before.
"""
from __future__ import annotations

import json
import logging
import math
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.integrations import capabilities, client, contact_store, contacts
from app.integrations import service as integrations
from app.tenancy.models import ACTION_STATUSES, UNSENT_ACTION_STATUSES, WRITE_RISKS

logger = logging.getLogger(__name__)

ACTION = integrations.ACTION
INTEGRATION = integrations.INTEGRATION

FORM, DRAFT, SENDING, UNKNOWN, PENDING, DONE, FAILED, APPROVED, REJECTED, LAPSED, CANCELLED, EXPIRED = ACTION_STATUSES
# A result nothing changes any more: the input and the preview token are emptied, `finished_at` written.
SETTLED = (DONE, FAILED, APPROVED, REJECTED, LAPSED, CANCELLED, EXPIRED)
# Sent and still waiting for a result; a result the business system gave; never sent and over.
OPEN = (SENDING, UNKNOWN, PENDING)
RESULTS = (DONE, FAILED, APPROVED, REJECTED, LAPSED)
WITHDRAWN = (CANCELLED, EXPIRED)
# What "seen" is written for (15.13).
SEEABLE = (APPROVED, REJECTED, LAPSED, EXPIRED, DONE, FAILED)
# A callback's outcome (contract 7.1) and the status it writes.
CALLBACK_STATUSES = {"approved": APPROVED, "rejected": REJECTED, "expired": LAPSED}

# A `sending` this long after `sent_at` is `unknown` (7.2); an `unknown` this long after is late (C-2, C-3).
SENDING_SECONDS = 30
RECHECK_HOURS = 23
# How long a card waits for the customer, from when it is written (7.1); a form, from when it is made or sent back.
CARD_MINUTES = 10
FORM_MINUTES = 30
# Never sent, still waiting for the customer.
WAITING = (FORM, DRAFT)
# The window's list (15.6, 15.13): a result not yet told for this long after `finished_at`, one told for this
# long after `seen_at`, a card cancelled or expired this long after `finished_at`, one still open after `sent_at`.
UNTOLD_DAYS = 30
TOLD_MINUTES = 30
WITHDRAWN_MINUTES = 30
OPEN_DAYS = 30
# How many writes the model is told of.
RECENT = 5

# Our own codes in `error_code` (15.6), and the contract's for "cannot look now".
RISK_CHANGED = "RISK_CHANGED"
CLOSED = "CLOSED"
UNAVAILABLE = "UNAVAILABLE"
# The other side said plainly it will not take what the form was for (DESIGN_CONTACT_FORM.md 5.1).
REFUSED = "REFUSED"

# What `make_card` came to, but a card made: held back by a `sending` or an `unknown` (C-3); the
# capability, its level, address or tenant_ref not what the preview was made with; the same request sent
# since the preview was asked for; a preview token with a lone surrogate.
MADE = "made"
CHANGED = "changed"
SENT_MEANWHILE = "sent_meanwhile"
BAD_TOKEN = "bad_token"

# Why "next" or "edit" left a card as it was (DESIGN_CONTACT_FORM.md 8's `not_through`): no usable answer from
# the other side, held back by another request (C-3), or the details pressed on not the ones kept now (C-5),
# which is `CHANGED` as well.
NO_ANSWER = "no_answer"
HELD = "held"

INPUT_TEXT = "text"
# What a form's `brief` is made of, in this order, a line each (DESIGN_CONTACT_FORM.md 5.1 and 12.9).
BRIEF_FIELDS = ("topic", "details", "reference", "area", "preferred_time")
# The cards whose details should be there; another's may be gone by the rules, and is not logged missing.
HOLDS_CONTACT = (DRAFT, SENDING, UNKNOWN)
# What a first sending came to that the other side never took on: a form's card fails with its details deleted
# (DESIGN_CONTACT_FORM.md 7); checking again, the same leaves it unknown and the details kept.
NOT_TAKEN = (client.NOT_SENT, client.SIGNATURE_REFUSED, client.NO_CAPABILITY)


@dataclass(frozen=True)
class Who:
    """Who is asking: the channel and conversation the window has now, and the member's subject, None if anonymous."""

    channel_id: int
    conversation_id: str
    subject: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Actual:
    """A card's actual status (15.13); `late` only for an `unknown` `RECHECK_HOURS` after it was first sent."""

    status: str
    late: bool = False

    @property
    def holds_back(self) -> bool:
        """Whether it keeps the same person from a new card of the same capability (C-3)."""
        return self.status == SENDING or (self.status == UNKNOWN and not self.late)


@dataclass(frozen=True)
class Card:
    """One card as its row has it, with its actual status; the repr shows nothing the customer or the other side wrote.

    `stored` is the status the row has, `status` the actual one. `can_recheck`
    is whether "check again" is offered (15.13): an actual `unknown` not late,
    and, with the code `CLOSED`, its capability usable again now.
    `address_rule` is the form's as it was made, None for a card with no form;
    `brief` what the form is for, only while it is an actual `form`.
    """

    id: int
    invocation_id: str
    tenant_id: int
    integration_id: int
    channel_id: int
    conversation_id: str
    customer_ref: str = field(repr=False)
    subject: str | None = field(repr=False)
    capability: str
    risk: str
    stored: str
    status: str
    late: bool
    can_recheck: bool
    error_code: str | None
    summary: str = field(repr=False)
    result_text: str | None = field(repr=False)
    pending_id: str | None = field(repr=False)
    created_at: datetime
    expires_at: datetime
    sent_at: datetime | None
    finished_at: datetime | None
    seen_at: datetime | None
    address_rule: str | None = None
    brief: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Made:
    """What `make_card` came to: `MADE` and the card, or why none was made (`SENDING`, `UNKNOWN`, `CHANGED`, ...)."""

    outcome: str
    card: Card | None = None


@dataclass(frozen=True)
class Send:
    """A request to send now: under the card's invocation id, its own level, input and preview token.

    `again` for "check again". `contact` the form's details to send with it,
    None for a card with no form. The repr shows neither the input, the token,
    the details, the address nor the key.
    """

    ready: capabilities.Ready = field(repr=False)
    invocation_id: str
    risk: str
    input: dict[str, Any] = field(repr=False)
    preview_token: str | None = field(repr=False)
    again: bool
    contact: contacts.Contact | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Confirmed:
    """Pressing "confirm": the card under the locks before anything was written, after, and what to send if anything.

    `not_through` is `CHANGED` when a form's card was left as it was because
    the details pressed on are not the ones kept now (C-5); None otherwise.
    """

    before: Card
    card: Card
    send: Send | None
    not_through: str | None = None


@dataclass(frozen=True)
class Cancelled:
    """Pressing "cancel": the card under the locks before anything was written, and after."""

    before: Card
    card: Card


@dataclass(frozen=True)
class Ask:
    """What "next" lets through to the business system: a preview of the form's card, asked for at `asked_at`.

    `ready` is the capability as it was then, under which the answer is judged;
    `risk` and `address_rule` the card's own. The repr shows neither the input,
    the address nor the key.
    """

    ready: capabilities.Ready = field(repr=False)
    invocation_id: str
    risk: str
    address_rule: str
    input: dict[str, Any] = field(repr=False)
    asked_at: datetime


@dataclass(frozen=True)
class Stepped:
    """A step of "next" or "edit": the card under the locks before anything was written, and after.

    `not_through` is why the card was left as it was (`NO_ANSWER`, `HELD`,
    `CHANGED`), None when it was not asked about; `ask` what to ask the
    business system, only from `start_next`.
    """

    before: Card
    card: Card
    not_through: str | None = None
    ask: Ask | None = None


# What a callback came to, but no card (None): written; the same result there already; another kept.
WRITTEN = "written"
SAME = "same"
KEPT = "kept"


@dataclass(frozen=True)
class Called:
    """What a callback came to (`WRITTEN`, `SAME` or `KEPT`) and the card after."""

    outcome: str
    card: Card


@dataclass(frozen=True)
class Seen:
    """Reporting "seen": whether `seen_at` was written this time, and the card after."""

    wrote: bool
    card: Card


@dataclass(frozen=True)
class Shown:
    """One card of the window's list (15.6), all of it worked out here: the window does not go by its own clock.

    `status` is the actual one; `result_text` is None when it is the summary
    over again; `expires_in` the whole seconds a `draft` or `form` has left,
    rounded up, None for any other; `member` whether it is a member's; `seen`
    whether "seen" was reported. The repr shows nothing the customer or the other side wrote.

    A form's card (DESIGN_CONTACT_FORM.md 8) has `form`, its address rule;
    `brief` while a `form`; `contact` in full and its `version` when its
    details could be read; `ref` whenever they are kept. Every one is None for
    a card with no form.
    """

    invocation_id: str
    status: str
    error_code: str | None
    summary: str = field(repr=False)
    result_text: str | None = field(repr=False)
    expires_in: int | None
    can_recheck: bool
    member: bool
    seen: bool
    form: str | None = None
    brief: str | None = field(default=None, repr=False)
    contact: contacts.Contact | None = field(default=None, repr=False)
    version: str | None = field(default=None, repr=False)
    ref: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Recent:
    """One of the last writes the model is told of: no result text, number, or the customer's subject."""

    capability: str
    status: str
    error_code: str | None
    summary: str = field(repr=False)


# --- rules, without a database


def actual(status: str, sent_at: datetime | None, expires_at: datetime, now: datetime) -> Actual:
    """The actual status (15.13), the one function every rule here and the flow's reads go by."""
    if status in WAITING and now >= expires_at:
        return Actual(EXPIRED)
    if status == SENDING and now - sent_at >= timedelta(seconds=SENDING_SECONDS):
        status = UNKNOWN
    if status == UNKNOWN:
        return Actual(UNKNOWN, now - sent_at >= timedelta(hours=RECHECK_HOURS))
    return Actual(status)


def actual_of(row: sa.Row, now: datetime) -> Actual:
    return actual(row.status, row.sent_at, row.expires_at, now)


def new_invocation_id(now: datetime) -> str:
    """A UUIDv7 (contract 4.1): 48 bits of `now` in Unix milliseconds, the version, the variant, and the rest random."""
    millis = int(now.timestamp() * 1000) & ((1 << 48) - 1)
    rand = secrets.randbits(74)
    value = (millis << 80) | (0x7 << 76) | ((rand >> 62) << 64) | (0b10 << 62) | (rand & ((1 << 62) - 1))
    return str(uuid.UUID(int=value))


def stored_input(value: dict[str, Any]) -> dict[str, str]:
    """What the input column holds: the input's JSON text, all but ASCII escaped, under one key."""
    if not isinstance(value, dict):
        raise ValueError("the input is not an object")
    return {INPUT_TEXT: json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)}


def input_of(value: object) -> dict[str, Any]:
    """The input the column holds, as it was given to `stored_input`."""
    text = value.get(INPUT_TEXT) if isinstance(value, dict) else None
    if not isinstance(text, str):
        raise ValueError("the stored input is not the text of one")
    return json.loads(text)


def has_lone_surrogate(text: str | None) -> bool:
    return text is not None and capabilities.LONE_SURROGATE.search(text) is not None


def cleaned(text: str | None) -> str | None:
    """The other side's text with each lone surrogate made U+FFFD, which MySQL could not store."""
    return None if text is None else capabilities.LONE_SURROGATE.sub(capabilities.REPLACEMENT, text)


def answered(stored: str, answer: client.Answer) -> dict[str, Any] | None:
    """What an answer writes over a card the database has as `stored`; None for nothing (15.13's table).

    `sending` is the first time it was sent, `unknown` checking again: the
    database says which, never the caller, so that a first answer coming late,
    once another tab is checking again, is not written as not done. An answer
    saying something clears the code before writing its own; one still unsure
    leaves it. The other side's text is cleaned; `pending_id` is the caller's to
    write only where none is.
    """
    if stored not in (SENDING, UNKNOWN):
        raise ValueError("only a card sending or unknown takes an answer")
    again = stored == UNKNOWN
    unsure = None if again else {"status": UNKNOWN}
    if answer.outcome == client.ANSWERED:
        if answer.status == "ok":
            return {"status": DONE, "error_code": None, "result_text": cleaned(answer.display)}
        if answer.status == "pending_confirmation":
            return {
                "status": PENDING,
                "error_code": None,
                "pending_id": cleaned(answer.pending_id),
                "result_text": cleaned(answer.summary),
            }
        if answer.status == "error":
            if again and (answer.error_code == UNAVAILABLE or answer.retryable):
                # It cannot look now: that says nothing of whether it was done.
                return None
            return {"status": FAILED, "error_code": answer.error_code, "result_text": cleaned(answer.message)}
        raise ValueError("a write is answered ok, pending_confirmation or error")
    if answer.outcome in (client.NOT_SENT, client.SIGNATURE_REFUSED, client.NO_CAPABILITY):
        return unsure if again else {"status": FAILED, "error_code": None}
    return unsure


def callback_status(outcome: object) -> str:
    """The status a callback's outcome writes: `approved`, `rejected`, or `lapsed` for the contract's `expired`."""
    if not isinstance(outcome, str) or outcome not in CALLBACK_STATUSES:
        raise ValueError("a callback's outcome is approved, rejected or expired")
    return CALLBACK_STATUSES[outcome]


def listed(
    status: str,
    *,
    sent_at: datetime | None,
    expires_at: datetime,
    finished_at: datetime | None,
    seen_at: datetime | None,
    now: datetime,
) -> bool:
    """Whether the window's list has a card of the asker's (15.13), by its actual status; every bound once reached.

    A `draft` or `form` waiting is listed; one cancelled or expired for
    `WITHDRAWN_MINUTES` after `finished_at`, a `draft` or `form` at its expiry
    as if expired then; one still open for `OPEN_DAYS` after `sent_at`; a
    result not told for `UNTOLD_DAYS` after `finished_at`, one told for
    `TOLD_MINUTES` after `seen_at`, however long ago it was done. Whose
    conversation it may be from is `_mine`'s.
    """
    state = actual(status, sent_at, expires_at, now).status
    if state in WAITING:
        return True
    if state in WITHDRAWN:
        finished = expires_at if status in WAITING else finished_at
        return finished is not None and now - finished < timedelta(minutes=WITHDRAWN_MINUTES)
    if state in OPEN:
        return sent_at is not None and now - sent_at < timedelta(days=OPEN_DAYS)
    if seen_at is not None:
        return now - seen_at < timedelta(minutes=TOLD_MINUTES)
    return finished_at is not None and now - finished_at < timedelta(days=UNTOLD_DAYS)


def seconds_left(expires_at: datetime, now: datetime) -> int:
    """The whole seconds a draft has left, rounded up: one still waiting never shows 0."""
    return max(0, math.ceil((expires_at - now).total_seconds()))


def brief(input: dict[str, Any]) -> str:
    """What the form is for, made from its input: each of `BRIEF_FIELDS` filled in, a line each, with no field names,
    as those follow the customer's language (DESIGN_CONTACT_FORM.md 5.1 and 12.9)."""
    return "\n".join(
        value for name in BRIEF_FIELDS if isinstance(value := input.get(name), str) and value.strip()
    )


def _settle(values: dict[str, Any], row: sa.Row, now: datetime) -> dict[str, Any]:
    """`values` with the input and the preview token emptied and `finished_at` written, for a settled status."""
    if values.get("status") not in SETTLED:
        return values
    finished = row.expires_at if values["status"] == EXPIRED else now
    return {**values, "input": None, "preview_token": None, "finished_at": integrations._sql(finished)}


def _mine(row: sa.Row, who: Who) -> bool:
    """Whether the card is the asker's to see and press (15.13)."""
    if row.channel_id != who.channel_id:
        return False
    if who.subject is None:
        return row.subject is None and row.conversation_id == who.conversation_id
    if row.subject != who.subject:
        return False
    return row.status not in UNSENT_ACTION_STATUSES or row.conversation_id == who.conversation_id


# --- in the caller's transaction


def _same_person(who: Who) -> sa.ColumnElement[bool]:
    """The cards of the same person as `who`: a member's in the channel, an anonymous visitor's in the conversation."""
    if who.subject is None:
        return sa.and_(
            ACTION.c.conversation_id == who.conversation_id,
            ACTION.c.channel_id == who.channel_id,
            ACTION.c.subject.is_(None),
        )
    return sa.and_(ACTION.c.channel_id == who.channel_id, ACTION.c.subject == who.subject)


def _locking(query: sa.Select, lock: bool, *, exclusive: bool = False) -> sa.Select:
    if not lock:
        return query
    return query.with_for_update() if exclusive else query.with_for_update(read=True)


def _lock(connection: Connection, tenant_id: int, integration_id: int) -> None:
    """The tenant's row shared and then the integration's FOR UPDATE, as the lock order has it."""
    integrations._lock_tenant_shared(connection, tenant_id)
    found = connection.execute(
        sa.select(INTEGRATION.c.id)
        .where(INTEGRATION.c.id == integration_id, INTEGRATION.c.tenant_id == tenant_id)
        .with_for_update()
    ).first()
    if found is None:
        raise LookupError(f"the tenant with the id {tenant_id!r} has no integration with the id {integration_id!r}")


def _holding_back(
    connection: Connection, who: Who, capability: str, now: datetime, lock: bool, besides: int | None = None
) -> str | None:
    """`SENDING` or `UNKNOWN` when a card of the same person and capability holds a new one back (C-3); else None."""
    query = sa.select(ACTION.c.status, ACTION.c.sent_at, ACTION.c.expires_at).where(
        _same_person(who),
        ACTION.c.capability == capability,
        ACTION.c.status.in_((SENDING, UNKNOWN)),
        ACTION.c.sent_at > integrations._sql(now - timedelta(hours=RECHECK_HOURS)),
    )
    if besides is not None:
        query = query.where(ACTION.c.id != besides)
    held = {actual_of(row, now).status for row in connection.execute(_locking(query, lock))}
    if SENDING in held:
        return SENDING
    return UNKNOWN if held else None


def _sent_since(
    connection: Connection, who: Who, capability: str, since: datetime, besides: int | None = None
) -> bool:
    """Whether the same person sent the same capability at `since` or after and it did not fail; a locking read."""
    query = sa.select(ACTION.c.id).where(
        _same_person(who),
        ACTION.c.capability == capability,
        ACTION.c.sent_at >= integrations._sql(since),
        ACTION.c.status != FAILED,
    )
    if besides is not None:
        query = query.where(ACTION.c.id != besides)
    return connection.execute(query.limit(1).with_for_update(read=True)).first() is not None


def _row(connection: Connection, action_id: int, lock: bool) -> sa.Row:
    return connection.execute(_locking(sa.select(ACTION).where(ACTION.c.id == action_id), lock, exclusive=True)).one()


def _find(connection: Connection, invocation_id: object) -> sa.Row | None:
    if not isinstance(invocation_id, str):
        return None
    return connection.execute(sa.select(ACTION).where(ACTION.c.invocation_id == invocation_id)).first()


def _usable(
    connection: Connection, row: sa.Row, bot_id: int, lock: bool
) -> capabilities.Ready | None:
    """The card's capability if the bot may use it now through the card's own integration; None if not."""
    ready = capabilities.usable_capability(
        connection, tenant_id=row.tenant_id, bot_id=bot_id, name=row.capability, lock=lock
    )
    if ready is None or ready.capability.integration_id != row.integration_id:
        return None
    return ready


def _card(row: sa.Row, now: datetime, usable: bool | None) -> Card:
    """The card of `row`; `usable` is whether its capability is usable now, None when nobody has asked."""
    state = actual_of(row, now)
    can_recheck = state.status == UNKNOWN and not state.late and (row.error_code != CLOSED or bool(usable))
    return Card(
        id=row.id,
        invocation_id=row.invocation_id,
        tenant_id=row.tenant_id,
        integration_id=row.integration_id,
        channel_id=row.channel_id,
        conversation_id=row.conversation_id,
        customer_ref=row.customer_ref,
        subject=row.subject,
        capability=row.capability,
        risk=row.risk,
        stored=row.status,
        status=state.status,
        late=state.late,
        can_recheck=can_recheck,
        error_code=row.error_code,
        summary=row.summary,
        result_text=row.result_text,
        pending_id=row.pending_id,
        created_at=row.created_at,
        expires_at=row.expires_at,
        sent_at=row.sent_at,
        finished_at=row.finished_at,
        seen_at=row.seen_at,
        address_rule=row.address_rule,
        brief=brief(input_of(row.input)) if row.address_rule is not None and state.status == FORM else None,
    )


def _needs_usable(row: sa.Row, now: datetime) -> bool:
    state = actual_of(row, now)
    return state.status == UNKNOWN and not state.late and row.error_code == CLOSED


def _view(connection: Connection, row: sa.Row, bot_id: int, now: datetime, lock: bool) -> Card:
    """The card of `row`, its capability asked about only when "check again" hangs on it."""
    usable = _usable(connection, row, bot_id, lock) is not None if _needs_usable(row, now) else None
    return _card(row, now, usable)


def _drops_contact(row: sa.Row, status: str) -> bool:
    """Whether writing `status` over a form's card hands nothing over, so its details go (DESIGN_CONTACT_FORM.md 7)."""
    return row.address_rule is not None and row.status in WAITING and status != row.status and (
        status in (FORM, *WITHDRAWN)
    )


def _write(connection: Connection, row: sa.Row, values: dict[str, Any], now: datetime) -> sa.Row:
    """`values` written over the card, those that differ only, settled as `_settle` has it; the row after.

    A form's card sent back to the form, cancelled or expired has its contact
    details deleted in the same transaction, after the card is written; one
    that cannot be deleted raises, and the caller's rollback leaves both.
    """
    values = _settle(values, row, now)
    mapping = row._mapping
    changed = {
        column: value
        for column, value in values.items()
        if (integrations._sql(mapping[column]) if isinstance(mapping[column], datetime) else mapping[column]) != value
    }
    if not changed:
        return row
    connection.execute(
        ACTION.update().where(ACTION.c.id == row.id).values(**changed, updated_at=integrations._sql(now))
    )
    if _drops_contact(row, values.get("status", row.status)):
        contact_store.delete_contact(connection, row.invocation_id)
    return _row(connection, row.id, lock=True)


def _back_to_form(now: datetime) -> dict[str, Any]:
    """A `draft` sent back to its form, as "edit" has it: `FORM_MINUTES` anew, no summary, no preview token."""
    return {
        "status": FORM,
        "summary": "",
        "preview_token": None,
        "expires_at": integrations._sql(now + timedelta(minutes=FORM_MINUTES)),
    }


def _expiring(row: sa.Row, now: datetime) -> dict[str, Any]:
    """A form's card at its expiry written expired, however long the cleaning thread has not come; else nothing."""
    if row.address_rule is not None and row.status in WAITING and actual_of(row, now).status == EXPIRED:
        return {"status": EXPIRED}
    return {}


def _form_changed(ready: capabilities.Ready | None, row: sa.Row) -> dict[str, Any] | None:
    """A form's card whose capability is not usable now, `CLOSED`, or whose level or address rule is not the card's,
    `RISK_CHANGED` (12.9): `usable_capability` judges looser first, so looser is `CLOSED`. None when neither."""
    if ready is None:
        return {"status": CANCELLED, "error_code": CLOSED}
    if (ready.capability.effective_risk, ready.capability.address_rule) != (row.risk, row.address_rule):
        return {"status": CANCELLED, "error_code": RISK_CHANGED}
    return None


def holding_back(connection: Connection, *, who: Who, capability: str, now: datetime) -> str | None:
    """Before a preview: `SENDING` or `UNKNOWN` when C-3 holds a new card back, else None.

    Read without a lock, only to answer early: `make_card` judges again under its locks.
    """
    return _holding_back(connection, who, capability, now, lock=False)


def read_card(connection: Connection, *, invocation_id: str, who: Who, bot_id: int, now: datetime) -> Card | None:
    """One card by its invocation id, for the flow; None when there is none, or it is not the asker's.

    Read without a lock, only to answer early: pressing judges again under its locks.
    """
    row = _find(connection, invocation_id)
    if row is None or not _mine(row, who):
        return None
    return _view(connection, row, bot_id, now, lock=False)


def _take_the_place(connection: Connection, who: Who, now: datetime) -> None:
    """Every `draft` and `form` of the conversation cancelled, or expired and taken as seen, for a new one."""
    waiting = connection.execute(
        sa.select(ACTION)
        .where(ACTION.c.conversation_id == who.conversation_id, ACTION.c.status.in_(WAITING))
        .order_by(ACTION.c.id)
        .with_for_update()
    ).all()
    for old in waiting:
        if actual_of(old, now).status == EXPIRED:
            # The new card is there: no "expired" is to be said of the old one.
            _write(connection, old, {"status": EXPIRED, "seen_at": integrations._sql(now)}, now)
        else:
            _write(connection, old, {"status": CANCELLED}, now)


def make_card(
    connection: Connection,
    *,
    tenant_id: int,
    bot_id: int,
    who: Who,
    customer_ref: str,
    usable: capabilities.Usable,
    input: dict[str, Any],
    summary: str,
    preview_token: str | None,
    asked_at: datetime,
    now: datetime,
) -> Made:
    """A new card for a write the business system previewed as `summary`, unless 15.13 says otherwise.

    `usable` is the capability as it was when the preview was asked for, at
    `asked_at`, which is the card's `created_at`; it expires `CARD_MINUTES`
    after `now`. Nothing is written when a card of the same person and
    capability holds it back (`SENDING` or `UNKNOWN`, C-3); when the capability
    is not usable now, or its level, address or tenant_ref is not the preview's
    (`CHANGED`); when the same person sent the same capability since the
    preview was asked for and it did not fail (`SENT_MEANWHILE`); or when the
    preview token has a lone surrogate (`BAD_TOKEN`). Made, every other `draft`
    and `form` of the conversation is cancelled, or expired and taken as seen.

    One whose customer fills in a form (an `address_rule`, DESIGN_CONTACT_FORM.md 12.1) is a programming error:
    no card it could confirm is made before the form is filled in.
    """
    if usable.address_rule is not None:
        raise ValueError("a capability with an address rule is carded only through its contact form")
    if usable.effective_risk not in WRITE_RISKS:
        raise ValueError("a card is only for write_low or write_confirm")
    if has_lone_surrogate(preview_token):
        return Made(BAD_TOKEN)
    stored = stored_input(input)
    _lock(connection, tenant_id, usable.integration_id)
    # Read before the cards, so that every row of the capability's is locked before any card's.
    ready = capabilities.usable_capability(
        connection, tenant_id=tenant_id, bot_id=bot_id, name=usable.name, lock=True
    )
    held = _holding_back(connection, who, usable.name, now, lock=True)
    if held is not None:
        return Made(held)
    if ready is None or (
        ready.capability.integration_id,
        ready.capability.effective_risk,
        ready.capability.base_url,
        ready.capability.tenant_ref,
    ) != (usable.integration_id, usable.effective_risk, usable.base_url, usable.tenant_ref):
        return Made(CHANGED)
    if _sent_since(connection, who, usable.name, asked_at):
        return Made(SENT_MEANWHILE)
    _take_the_place(connection, who, now)
    at = integrations._sql(now)
    action_id = connection.execute(
        ACTION.insert().values(
            tenant_id=tenant_id,
            integration_id=usable.integration_id,
            channel_id=who.channel_id,
            conversation_id=who.conversation_id,
            customer_ref=customer_ref,
            subject=who.subject,
            capability=usable.name,
            risk=usable.effective_risk,
            invocation_id=new_invocation_id(now),
            status=DRAFT,
            input=stored,
            preview_token=preview_token,
            summary=cleaned(summary),
            created_at=integrations._sql(asked_at),
            updated_at=at,
            expires_at=integrations._sql(now + timedelta(minutes=CARD_MINUTES)),
        )
    ).inserted_primary_key[0]
    return Made(MADE, _card(_row(connection, action_id, lock=True), now, None))


# --- the contact form (CHAT-TASK-236, DESIGN_CONTACT_FORM.md 5.1 and 12.9)


def make_form(
    connection: Connection,
    *,
    tenant_id: int,
    bot_id: int,
    who: Who,
    customer_ref: str,
    usable: capabilities.Usable,
    input: dict[str, Any],
    now: datetime,
) -> Made:
    """A new form for a write whose customer fills in their contact details, unless 12.9 says otherwise.

    As `make_card`, less the preview: `usable` is the capability as it was when
    the model asked for it. Nothing is written when a card of the same person
    and capability holds it back (`SENDING` or `UNKNOWN`, C-3), or when the
    capability is not usable now or its level or address rule is not `usable`'s
    (`CHANGED`). Made, it is a `form` with no summary, created `now`, expiring
    `FORM_MINUTES` after, with the address rule it was made with; every other
    `draft` and `form` of the conversation is cancelled, or expired and taken
    as seen, their contact details deleted.
    """
    if usable.address_rule is None:
        raise ValueError("only a capability with an address rule has a contact form")
    if usable.effective_risk not in WRITE_RISKS:
        raise ValueError("a card is only for write_low or write_confirm")
    stored = stored_input(input)
    _lock(connection, tenant_id, usable.integration_id)
    # Read before the cards, so that every row of the capability's is locked before any card's.
    ready = capabilities.usable_capability(
        connection, tenant_id=tenant_id, bot_id=bot_id, name=usable.name, lock=True
    )
    held = _holding_back(connection, who, usable.name, now, lock=True)
    if held is not None:
        return Made(held)
    if ready is None or (
        ready.capability.integration_id, ready.capability.effective_risk, ready.capability.address_rule
    ) != (usable.integration_id, usable.effective_risk, usable.address_rule):
        return Made(CHANGED)
    _take_the_place(connection, who, now)
    at = integrations._sql(now)
    action_id = connection.execute(
        ACTION.insert().values(
            tenant_id=tenant_id,
            integration_id=usable.integration_id,
            channel_id=who.channel_id,
            conversation_id=who.conversation_id,
            customer_ref=customer_ref,
            subject=who.subject,
            capability=usable.name,
            risk=usable.effective_risk,
            invocation_id=new_invocation_id(now),
            status=FORM,
            input=stored,
            preview_token=None,
            summary="",
            created_at=at,
            updated_at=at,
            expires_at=integrations._sql(now + timedelta(minutes=FORM_MINUTES)),
            address_rule=usable.address_rule,
        )
    ).inserted_primary_key[0]
    return Made(MADE, _card(_row(connection, action_id, lock=True), now, None))


def _locked_pressed(
    connection: Connection, invocation_id: str, who: Who, bot_id: int
) -> tuple[sa.Row, capabilities.Ready | None] | None:
    """The asker's card and its capability under `confirm`'s locks; None when there is none or not theirs."""
    found = _find(connection, invocation_id)
    if found is None or not _mine(found, who):
        return None
    _lock(connection, found.tenant_id, found.integration_id)
    # The card's tenant, integration and capability never change: asked before the card is locked.
    ready = _usable(connection, found, bot_id, lock=True)
    row = _row(connection, found.id, lock=True)
    return (row, ready) if _mine(row, who) else None


def start_next(connection: Connection, *, invocation_id: str, who: Who, bot_id: int, now: datetime) -> Stepped | None:
    """Pressing "next", before the business system is asked: the caller commits what is written here, whatever after.

    Only a form's card `form` or `draft` changes; any other is answered as it
    is. At its expiry it is expired. A `draft` goes back to its form as "edit"
    sends it, its contact details deleted, so that an answer lost on the way
    never leaves the old ones to be sent. Then it is cancelled with `CLOSED`
    or `RISK_CHANGED` when its capability is not usable now or not what the
    card was made with; left as it is, `HELD`, when a card of the same person
    and capability holds it back (C-3); otherwise `ask` is what to preview.
    None when there is no such card or it is not the asker's.
    """
    locked = _locked_pressed(connection, invocation_id, who, bot_id)
    if locked is None:
        return None
    row, ready = locked
    before = _card(row, now, ready is not None)
    if row.address_rule is None or row.status not in WAITING:
        return Stepped(before, before)
    expiring = _expiring(row, now)
    if expiring:
        return Stepped(before, _card(_write(connection, row, expiring, now), now, None))
    if row.status == DRAFT:
        row = _write(connection, row, _back_to_form(now), now)
    changed = _form_changed(ready, row)
    if changed is not None:
        return Stepped(before, _card(_write(connection, row, changed, now), now, None))
    owner = Who(row.channel_id, row.conversation_id, row.subject)
    if _holding_back(connection, owner, row.capability, now, lock=True, besides=row.id) is not None:
        return Stepped(before, _card(row, now, None), HELD)
    ask = Ask(ready, row.invocation_id, row.risk, row.address_rule, input_of(row.input), asked_at=now)
    return Stepped(before, _card(row, now, None), ask=ask)


def next_accepted(
    connection: Connection,
    *,
    ask: Ask,
    who: Who,
    bot_id: int,
    summary: str,
    preview_token: str | None,
    contact: contacts.Contact,
    now: datetime,
) -> Stepped | None:
    """The business system previewed the form's card as `summary`: judged again under the locks (12.9).

    A card no longer a `form` is answered as it is, this answer dropped. At its
    expiry it is expired, whenever "next" was pressed. Cancelled with `CLOSED`
    or `RISK_CHANGED` as `start_next` has it. Left a `form`, `NO_ANSWER`, when
    the capability's address or tenant_ref is not the one `ask` went to, the
    same person sent the same capability since `ask` was asked for and it did
    not fail, or the preview token has a lone surrogate; `HELD` when C-3 holds
    it back. Otherwise its contact details are kept and it is a `draft`: the
    summary as the other side wrote it, its lone surrogates alone made U+FFFD,
    created when `ask` was asked for, expiring `CARD_MINUTES` after `now`.

    Details that cannot be encrypted raise `contact_store.CannotSeal`: the
    caller rolls back and takes it as no answer. None when there is no such
    card or it is not the asker's.
    """
    locked = _locked_pressed(connection, ask.invocation_id, who, bot_id)
    if locked is None:
        return None
    row, ready = locked
    before = _card(row, now, ready is not None)
    if row.address_rule is None or row.status != FORM or actual_of(row, now).status == EXPIRED:
        return Stepped(before, _card(_write(connection, row, _expiring(row, now), now), now, ready is not None))
    changed = _form_changed(ready, row)
    if changed is not None:
        return Stepped(before, _card(_write(connection, row, changed, now), now, None))
    owner = Who(row.channel_id, row.conversation_id, row.subject)
    asked = ask.ready.capability
    if (
        (ready.capability.base_url, ready.capability.tenant_ref) != (asked.base_url, asked.tenant_ref)
        or has_lone_surrogate(preview_token)
        or _sent_since(connection, owner, row.capability, ask.asked_at, besides=row.id)
    ):
        return Stepped(before, before, NO_ANSWER)
    if _holding_back(connection, owner, row.capability, now, lock=True, besides=row.id) is not None:
        return Stepped(before, before, HELD)
    after = _write(connection, row, {
        "status": DRAFT,
        "summary": cleaned(summary),
        "preview_token": preview_token,
        "created_at": integrations._sql(ask.asked_at),
        "expires_at": integrations._sql(now + timedelta(minutes=CARD_MINUTES)),
    }, now)
    contact_store.write_contact(
        connection,
        tenant_id=row.tenant_id,
        integration_id=row.integration_id,
        channel_id=row.channel_id,
        conversation_id=row.conversation_id,
        subject=row.subject,
        capability=row.capability,
        invocation_id=row.invocation_id,
        contact=contact,
        now=now,
    )
    return Stepped(before, _card(after, now, None))


def next_refused(
    connection: Connection, *, invocation_id: str, who: Who, bot_id: int, reason: str | None, now: datetime
) -> Stepped | None:
    """The business system said plainly it will not take the form's card: judged again under the locks (12.9).

    A `form` is cancelled with `REFUSED` and the reason as its result text, as
    the other side wrote it, its lone surrogates alone made U+FFFD; so too when
    its capability closed or changed meanwhile, as the reason says more. At its
    expiry it is expired instead, whenever "next" was pressed. Any other card
    is answered as it is. No contact details were ever kept for it. None when
    there is no such card or it is not the asker's.
    """
    row = _locked_mine(connection, invocation_id, who)
    if row is None:
        return None
    before = _view(connection, row, bot_id, now, lock=False)
    values = _expiring(row, now)
    if not values and row.address_rule is not None and row.status == FORM:
        values = {"status": CANCELLED, "error_code": REFUSED, "result_text": cleaned(reason)}
    after = _write(connection, row, values, now)
    return Stepped(before, _view(connection, after, bot_id, now, lock=False))


def edit(
    connection: Connection, *, invocation_id: str, who: Who, bot_id: int, version: object, now: datetime
) -> Stepped | None:
    """Pressing "edit" on a form's card: a `draft` goes back to its form, its contact details deleted (12.9).

    At its expiry it is expired. Details missing or unreadable send it back
    whatever the version; details kept under another version than the one
    pressed on leave it as it is, `CHANGED` (C-5). Any other card, a `draft`
    with no form included, is answered as it is. None when there is no such
    card or it is not the asker's.
    """
    row = _locked_mine(connection, invocation_id, who)
    if row is None:
        return None
    before = _view(connection, row, bot_id, now, lock=False)
    if row.address_rule is None or row.status != DRAFT:
        return Stepped(before, before)
    values = _expiring(row, now)
    if not values:
        reading = contact_store.read_contact(connection, row.invocation_id, lock=True)
        if reading.found and reading.version != version:
            return Stepped(before, before, CHANGED)
        values = _back_to_form(now)
    after = _write(connection, row, values, now)
    return Stepped(before, _view(connection, after, bot_id, now, lock=False))


def confirm(
    connection: Connection, *, invocation_id: str, who: Who, bot_id: int, now: datetime, version: object = None
) -> Confirmed | None:
    """Pressing "confirm" on a card, judged under the locks as 15.13's table has it, in its order.

    None when there is no such card or it is not the asker's. A `draft` is
    expired at its expiry; cancelled with `CLOSED` when its capability is not
    usable now, with `RISK_CHANGED` when the level in effect is not the card's,
    and with no code when a card of the same person and capability holds it
    back or was sent since this one was asked for and did not fail; otherwise
    `sending`, to be sent. An actual `unknown` not late is checked again when
    its capability is usable, under its own level, input and preview token, and
    has the code `CLOSED` when not; a late one is only written `unknown`. Any
    other card is left as it is.

    A form's `draft` (DESIGN_CONTACT_FORM.md 12.9) is judged in this order: its
    expiry; `CLOSED` or `RISK_CHANGED` as `start_next` has them, its address
    rule included; details missing or unreadable, cancelled with no code;
    details kept under another `version` than the one pressed on, or none
    pressed on, left as it is, `CHANGED` (C-5); held back or sent since as
    above. Through, it is sent with its details, their moment sent kept. Every
    cancellation and expiry deletes them. Checking a form's card again sends
    the same details whatever the version; with none readable it sends
    nothing and is left as it is, never to be checked again.
    """
    found = _find(connection, invocation_id)
    if found is None or not _mine(found, who):
        return None
    _lock(connection, found.tenant_id, found.integration_id)
    # The card's tenant, integration and capability never change: asked before the card is locked.
    ready = _usable(connection, found, bot_id, lock=True)
    row = _row(connection, found.id, lock=True)
    if not _mine(row, who):
        return None
    before = _card(row, now, ready is not None)
    state = actual_of(row, now)
    form = row.address_rule is not None
    send = None
    if row.status == DRAFT:
        owner = Who(row.channel_id, row.conversation_id, row.subject)
        if state.status == EXPIRED:
            values: dict[str, Any] = {"status": EXPIRED}
        elif form and (changed := _form_changed(ready, row)) is not None:
            values = changed
        elif ready is None:
            values = {"status": CANCELLED, "error_code": CLOSED}
        elif ready.capability.effective_risk != row.risk:
            values = {"status": CANCELLED, "error_code": RISK_CHANGED}
        elif form and not (reading := contact_store.read_contact(connection, row.invocation_id, lock=True)).found:
            values = {"status": CANCELLED}
        elif form and reading.version != version:
            return Confirmed(before, before, None, CHANGED)
        elif _holding_back(connection, owner, row.capability, now, lock=True, besides=row.id) is not None or (
            _sent_since(connection, owner, row.capability, row.created_at, besides=row.id)
        ):
            values = {"status": CANCELLED}
        else:
            values = {"status": SENDING, "sent_at": integrations._sql(now)}
            contact = None
            if form:
                contact = reading.contact
                contact_store.record_sent(connection, row.invocation_id, now)
            send = Send(
                ready, row.invocation_id, row.risk, input_of(row.input), row.preview_token, again=False,
                contact=contact,
            )
    elif state.status == UNKNOWN:
        if state.late:
            values = {"status": UNKNOWN}
        elif ready is None:
            values = {"status": UNKNOWN, "error_code": CLOSED}
        elif form and not (reading := contact_store.read_contact(connection, row.invocation_id, lock=True)).found:
            # Never sent without the details: an answer saying none were given would be written as not done.
            values = {"status": UNKNOWN}
        else:
            values = {"status": UNKNOWN, "error_code": None}
            send = Send(
                ready, row.invocation_id, row.risk, input_of(row.input), row.preview_token, again=True,
                contact=reading.contact if form else None,
            )
    else:
        values = {}
    after = _write(connection, row, values, now)
    return Confirmed(before, _card(after, now, ready is not None), send)


def record_answer(
    connection: Connection, *, invocation_id: str, answer: client.Answer, bot_id: int, now: datetime
) -> Card | None:
    """What the business system answered for a card sent, written as 15.13's table has it; the card after.

    Only a card the database still has `sending` or `unknown` changes, so a
    callback that came first is never written over; its `pending_id`, if it has
    none, is filled in all the same. None when there is no such card.

    A form's card (DESIGN_CONTACT_FORM.md 7 and 12.10) failing on its first
    sending with `NOT_TAKEN` has its details deleted with it; any other answer
    keeps them. An `ok` answer's `ref`, written as the contract says, is kept
    with them, a callback having come first or not; one written otherwise is
    not, and it is done all the same. With its details deleted by the command,
    the status alone is written: no text and no `ref`. Unreadable ones change
    nothing of this.
    """
    found = _find(connection, invocation_id)
    if found is None:
        return None
    integrations._lock_tenant_shared(connection, found.tenant_id)
    row = _row(connection, found.id, lock=True)
    reading = None
    if row.address_rule is not None and row.status not in UNSENT_ACTION_STATUSES:
        reading = contact_store.read_contact(connection, row.invocation_id, lock=True)
    if row.status in (SENDING, UNKNOWN):
        values = answered(row.status, answer) or {}
        if row.pending_id is not None:
            values.pop("pending_id", None)
        if reading is not None and reading.outcome == contact_store.MISSING and "result_text" in values:
            values["result_text"] = None
    elif (
        row.status not in UNSENT_ACTION_STATUSES
        and row.pending_id is None
        and answer.outcome == client.ANSWERED
        and answer.status == "pending_confirmation"
    ):
        values = {"pending_id": cleaned(answer.pending_id)}
    else:
        values = {}
    after = _write(connection, row, values, now)
    if reading is not None and reading.outcome != contact_store.MISSING:
        if row.status == SENDING and answer.outcome in NOT_TAKEN:
            contact_store.delete_contact(connection, row.invocation_id)
        elif answer.outcome == client.ANSWERED and answer.status == "ok":
            ref = contacts.answer_ref(answer.data)
            if ref is not None:
                contact_store.record_ref(connection, row.invocation_id, ref)
    # Without a lock: the integration's and the capability's rows come before a card's in the lock order.
    return _view(connection, after, bot_id, now, lock=False)


def _locked_mine(connection: Connection, invocation_id: str, who: Who) -> sa.Row | None:
    """The asker's card under the tenant's shared lock and its own FOR UPDATE; None when there is none or not theirs."""
    found = _find(connection, invocation_id)
    if found is None or not _mine(found, who):
        return None
    integrations._lock_tenant_shared(connection, found.tenant_id)
    row = _row(connection, found.id, lock=True)
    return row if _mine(row, who) else None


def cancel(connection: Connection, *, invocation_id: str, who: Who, bot_id: int, now: datetime) -> Cancelled | None:
    """Pressing "cancel": a `draft` or `form` is cancelled, or expired at its expiry; any other card is left as it is.

    A form's card has its contact details deleted with it. None when there is
    no such card or it is not the asker's.
    """
    row = _locked_mine(connection, invocation_id, who)
    if row is None:
        return None
    before = _view(connection, row, bot_id, now, lock=False)
    values: dict[str, Any] = {}
    if row.status in WAITING:
        values = {"status": EXPIRED if actual_of(row, now).status == EXPIRED else CANCELLED}
    after = _write(connection, row, values, now)
    return Cancelled(before, _view(connection, after, bot_id, now, lock=False))


def record_callback(
    connection: Connection,
    *,
    integration_id: int,
    invocation_id: object,
    outcome: str,
    callback_id: str,
    pending_id: str | None,
    message: str | None,
    now: datetime,
) -> Called | None:
    """A callback's result (8, 15.13) for the card of this invocation id and integration; None when there is none.

    A card never sent is none. One `sending`, `unknown` or `pending` takes the
    result, the callback's id, no code, the `pending_id` if it has none, and the
    message as its result text, or none: "approved" is not to stand over
    "waiting for staff". One with the same result already is left as it is
    (`SAME`); one with another is too, and logged (`KEPT`).

    A form's card whose details were deleted by the command takes the result
    with no message (DESIGN_CONTACT_FORM.md 12.10); one whose details are kept,
    readable or not, takes it as any other card does.
    """
    status = callback_status(outcome)
    found = _find(connection, invocation_id)
    if found is None or found.integration_id != integration_id or found.status in UNSENT_ACTION_STATUSES:
        return None
    integrations._lock_tenant_shared(connection, found.tenant_id)
    row = _row(connection, found.id, lock=True)
    if row.status in UNSENT_ACTION_STATUSES:
        return None
    if row.status == status:
        return Called(SAME, _card(row, now, None))
    if row.status not in OPEN:
        logger.error(
            "business action %s: a callback said %s, it is %s already; the first is kept", row.invocation_id, status,
            row.status,
        )
        return Called(KEPT, _card(row, now, None))
    if row.address_rule is not None and contact_store.read_contact(
        connection, row.invocation_id, lock=True
    ).outcome == contact_store.MISSING:
        message = None
    values: dict[str, Any] = {
        "status": status, "callback_id": callback_id, "error_code": None, "result_text": cleaned(message),
    }
    if row.pending_id is None and pending_id is not None:
        values["pending_id"] = cleaned(pending_id)
    return Called(WRITTEN, _card(_write(connection, row, values, now), now, None))


def cards_to_clear(connection: Connection, now: datetime) -> list[int]:
    """The cards the cleaning thread clears at `now`, by id: a `draft` or `form` at its expiry or after, and an
    actual `unknown` `RECHECK_HOURS` after it was first sent that still has its input or preview token.

    A plain read, locking nothing: each is cleared on its own by `clear_card`.
    """
    late = integrations._sql(now - timedelta(hours=RECHECK_HOURS))
    return list(
        connection.execute(
            sa.select(ACTION.c.id)
            .where(
                sa.or_(
                    sa.and_(ACTION.c.status.in_(WAITING), ACTION.c.expires_at <= integrations._sql(now)),
                    sa.and_(
                        ACTION.c.status.in_((SENDING, UNKNOWN)),
                        ACTION.c.sent_at <= late,
                        sa.or_(ACTION.c.input.is_not(None), ACTION.c.preview_token.is_not(None)),
                    ),
                )
            )
            .order_by(ACTION.c.id)
        ).scalars()
    )


def clear_card(connection: Connection, action_id: int, now: datetime) -> bool:
    """One card cleared by its primary key, only while it is still what `cards_to_clear` found; whether it was.

    A `draft` or `form` at its expiry is `expired`, finished at its expiry, its
    input and preview token emptied, and a form's card its contact details
    deleted in the same transaction; an unknown that can no longer be sent has
    only those two emptied, its status left, and its details kept, as they were
    handed over. Each update has its condition, so a card pressed meanwhile and
    sent is never written expired.
    """
    at = integrations._sql(now)
    expired = connection.execute(
        ACTION.update()
        .where(ACTION.c.id == action_id, ACTION.c.status.in_(WAITING), ACTION.c.expires_at <= at)
        .values(status=EXPIRED, finished_at=ACTION.c.expires_at, input=None, preview_token=None, updated_at=at)
    ).rowcount
    if expired:
        row = connection.execute(
            sa.select(ACTION.c.invocation_id, ACTION.c.address_rule).where(ACTION.c.id == action_id)
        ).one()
        if row.address_rule is not None:
            contact_store.delete_contact(connection, row.invocation_id)
        return True
    emptied = connection.execute(
        ACTION.update()
        .where(
            ACTION.c.id == action_id,
            ACTION.c.status.in_((SENDING, UNKNOWN)),
            ACTION.c.sent_at <= integrations._sql(now - timedelta(hours=RECHECK_HOURS)),
            sa.or_(ACTION.c.input.is_not(None), ACTION.c.preview_token.is_not(None)),
        )
        .values(input=None, preview_token=None, updated_at=at)
    ).rowcount
    return bool(emptied)


def _reading(connection: Connection, card: Card) -> contact_store.Reading:
    """A form's card's details, read without a lock; missing where they should be is logged, by the invocation id."""
    reading = contact_store.read_contact(connection, card.invocation_id)
    if reading.outcome == contact_store.MISSING and card.status in HOLDS_CONTACT:
        logger.warning("business action %s: %s, its contact details are missing", card.invocation_id, card.status)
    return reading


def _shown(card: Card, now: datetime, reading: contact_store.Reading | None = None) -> Shown:
    """The card as the window has it; a form's card with its details as `reading` found them, none if not read."""
    found = reading is not None and reading.found
    return Shown(
        invocation_id=card.invocation_id,
        status=card.status,
        error_code=card.error_code,
        summary=card.summary,
        # What pending_confirmation brought is stored there; the window has it only when it differs (15.6).
        result_text=None if card.result_text == card.summary else card.result_text,
        expires_in=seconds_left(card.expires_at, now) if card.status in WAITING else None,
        # A form's card is checked again only with the details it was sent with (DESIGN_CONTACT_FORM.md 12.9).
        can_recheck=card.can_recheck and (card.address_rule is None or found),
        member=card.subject is not None,
        seen=card.seen_at is not None,
        form=card.address_rule,
        brief=card.brief,
        contact=reading.contact if found else None,
        version=reading.version if found else None,
        ref=None if reading is None else reading.ref,
    )


def shown(card: Card, now: datetime, connection: Connection | None = None) -> Shown:
    """One card as the window's list gives it, for the flow to answer a press with (CHAT-TASK-196).

    With `connection`, a form's card has its details read as the list reads
    them; without, it has none and cannot be checked again. A card with no
    form is the same either way.
    """
    if connection is None or card.address_rule is None:
        return _shown(card, now)
    return _shown(card, now, _reading(connection, card))


def window_cards(connection: Connection, *, who: Who, bot_id: int, now: datetime) -> list[Shown]:
    """The window's list (15.6, 15.13), oldest first: the asker's cards `listed` has. Read without a lock.

    A member's from any of their conversations, but those never sent only
    from this one; an anonymous visitor's from this conversation only. A form's
    card has its details as `shown` with a connection reads them: one that
    cannot be read leaves the others as they are, and nothing is written.
    """
    here = ACTION.c.conversation_id == who.conversation_id
    rows = connection.execute(
        sa.select(ACTION)
        .where(
            _same_person(who),
            sa.or_(ACTION.c.status.not_in(UNSENT_ACTION_STATUSES), here),
            # Wider than `listed`, which judges each row: only to read no more than is needed.
            sa.or_(
                sa.and_(
                    ACTION.c.status.in_(WAITING),
                    ACTION.c.expires_at > integrations._sql(now - timedelta(minutes=WITHDRAWN_MINUTES)),
                ),
                ACTION.c.sent_at > integrations._sql(now - timedelta(days=OPEN_DAYS)),
                ACTION.c.finished_at > integrations._sql(now - timedelta(days=UNTOLD_DAYS)),
                ACTION.c.seen_at > integrations._sql(now - timedelta(minutes=TOLD_MINUTES)),
            ),
        )
        .order_by(ACTION.c.id)
    ).all()
    usable: dict[tuple[int, str], bool] = {}
    shown = []
    for row in rows:
        if not _mine(row, who) or not listed(
            row.status, sent_at=row.sent_at, expires_at=row.expires_at, finished_at=row.finished_at,
            seen_at=row.seen_at, now=now,
        ):
            continue
        answer = None
        if _needs_usable(row, now):
            key = (row.integration_id, row.capability)
            if key not in usable:
                usable[key] = _usable(connection, row, bot_id, lock=False) is not None
            answer = usable[key]
        card = _card(row, now, answer)
        shown.append(_shown(card, now, None if card.address_rule is None else _reading(connection, card)))
    return shown


def report_seen(connection: Connection, *, invocation_id: str, who: Who, bot_id: int, now: datetime) -> Seen | None:
    """The window showed the card's result: `seen_at` written the first time only, for a result in `SEEABLE`.

    A card the database still has as a `draft` at its expiry is expired in
    the same step and then seen: the cleaning thread runs only every few
    minutes. None when there is no such card or it is not the asker's.
    """
    row = _locked_mine(connection, invocation_id, who)
    if row is None:
        return None
    values: dict[str, Any] = {}
    status = row.status
    if status in WAITING and actual_of(row, now).status == EXPIRED:
        values["status"] = status = EXPIRED
    wrote = row.seen_at is None and status in SEEABLE
    if wrote:
        values["seen_at"] = integrations._sql(now)
    after = _write(connection, row, values, now)
    return Seen(wrote, _view(connection, after, bot_id, now, lock=False))


def recent(connection: Connection, *, who: Who, now: datetime) -> list[Recent]:
    """The last `RECENT` writes the model is told of, newest first by `created_at`; read without a lock.

    A member's sent from any of their conversations count, those never sent
    only from this one, a card a new one took the place of too.
    """
    rows = connection.execute(
        sa.select(ACTION.c.capability, ACTION.c.status, ACTION.c.sent_at, ACTION.c.expires_at, ACTION.c.error_code,
                  ACTION.c.summary)
        .where(
            _same_person(who),
            sa.or_(ACTION.c.status.not_in(UNSENT_ACTION_STATUSES), ACTION.c.conversation_id == who.conversation_id),
        )
        .order_by(ACTION.c.created_at.desc(), ACTION.c.id.desc())
        .limit(RECENT)
    ).all()
    return [Recent(row.capability, actual_of(row, now).status, row.error_code, row.summary) for row in rows]
