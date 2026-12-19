"""The handover state in `customer_conversation`, read and written (CHAT-TASK-031).

Through the runtime engine of app.tenancy.db. `change` is the one way the state
is written while the app runs: in one transaction it makes sure the row is
there, locks it, applies the caller's rule to what it locked and writes the
result back. The rule is any function of (row, now) -- the caller binds the
rest, `functools.partial(rules.request, via="customer", idle_seconds=...)` --
and this module knows none of them by name.

The row is made sure of with INSERT ... ON DUPLICATE KEY UPDATE of an
assignment that changes nothing, not INSERT IGNORE: on a duplicate key IGNORE
takes a shared lock, which the FOR UPDATE after it then has to upgrade, and
three connections writing one conversation for the first time at once
deadlock on that. A deadlock that happens all the same runs the whole
transaction again, at most `DEADLOCK_RETRIES` more times.

Moments are naive datetimes in the container's local time, as
services/clock.py writes them, stored in DATETIME(3). The caller's moment is
cut to the millisecond (cut, not rounded, as migration 0002's `_now`) before a
rule sees it, and every moment of a row is cut the same way before it is
written, so the row returned is the row stored. Every comparison is with the
caller's moment, never the database's NOW().

`updated_at` only moves later: a row written is given the later of the
moment and what it had, so a later moment another write left -- a message's,
say -- is kept.

`message_at` moves a conversation's `last_message_at` on (CHAT-TASK-063,
DESIGN_WORKBENCH.md 0.4 7.4 step 1, 5.8, W-11), on a channel whose effective
handover is the workbench only, assigning or not: the workbench lists those
channels' conversations alone (D-9). 7.4's step 1 names no channel; on any
other it reads and writes nothing, so a message alone leaves no row there.
Given the moment the customer wrote, it moves `last_customer_message_at` on to
that in the same UPDATE (CHAT-TASK-075, 0.5 7.4 step 1, D-30, W-23), so the
page never sees the message without the window it opened; not given, that
column is left alone.

`mark_pushed` is the row of a conversation pushed to the CRM (CHAT-TASK-098,
DESIGN_CRM_LINK.md 6.4 and section 15 point 3), on whatever channel the push
is from: the CRM's copy needs the row's id as its `conversation_ref`, and the
row's `crm_pushed` is how a later deletion knows to tell the CRM (6.5). So a
conversation the CRM is told of has a row, one with the AI made if there was
none -- the one way a conversation on a channel the workbench does not list
gets a row before anybody takes it over. A row already marked is only read; one
not yet marked has `crm_pushed` set and nothing else, `updated_at` included,
since the workbench reads that as "something changed".

`set_crm_owner` writes the owner the CRM gives (CHAT-TASK-100, DESIGN_CRM_LINK.md
0.3 L-3 and 6.1 point 4), from the answer to an event or the CRM's notice: on
every channel of the instance linked to the CRM, the rows whose customer_ref
is the customer's number or BSUID, filed as `user_store.identity` files them.
One conditional UPDATE judges and writes, so whichever of two writes comes
first, the older moment never overwrites the newer; of two in the same
millisecond the later one stands. No row is made. `crm_owner_set_at` is the
CRM's moment in UTC, kept and compared as the CRM gave it -- one later than now
included, since the CRM promises each moment of a contact is later than the
last -- and never against `updated_at`, which is local time and moves on only
when the owner is another one. `crm_owner` is the one check of what the CRM
may give, for both sources.

Any database error is raised as `ConversationUnavailable`, which names neither
the customer nor MySQL's own words -- those can quote a number -- and is raised
`from None`; `message_at` logs it in one line instead. A ValueError of a rule
is raised as it is, and nothing is written.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.conversations import rules
from app.conversations.rules import Handover
from app.services.user_store import identity
from app.tenancy import db as tenancy_db
from app.tenancy.resolve import ResolvedChannel

logger = logging.getLogger(__name__)

TABLE = "customer_conversation"
# A channel's effective handover whose conversations the workbench lists (tenancy/models.py's HANDOVERS).
WORKBENCH = "workbench"
# MySQL's error numbers.
ER_DUP_ENTRY = 1062
ER_LOCK_DEADLOCK = 1213
# How many more times a transaction that deadlocked is run.
DEADLOCK_RETRIES = 2
# How many times `mark_pushed` reads the row again after it went away under it.
PUSHED_ATTEMPTS = 4

# A rule as `change` applies it: the locked row and the moment, to the row as it should be.
Rule = Callable[[Handover, datetime], Handover]

_COLUMNS = "state, via, since, last_human_at, expires_at, hold, round_no"

_ENSURE = sa.text(
    f"INSERT INTO {TABLE} (tenant_id, channel_id, customer_ref, state, hold, round_no, updated_at)"
    " VALUES (:tenant_id, :channel_id, :customer_ref, 'ai', 0, 0, :updated_at)"
    " ON DUPLICATE KEY UPDATE id = id"
)
_LOCK = sa.text(
    f"SELECT id, {_COLUMNS} FROM {TABLE}"
    " WHERE channel_id = :channel_id AND customer_ref = :customer_ref FOR UPDATE"
)
_GET = sa.text(
    f"SELECT {_COLUMNS} FROM {TABLE} WHERE channel_id = :channel_id AND customer_ref = :customer_ref"
)
_UPDATE = sa.text(
    f"UPDATE {TABLE} SET state = :state, via = :via, since = :since, last_human_at = :last_human_at,"
    " expires_at = :expires_at, hold = :hold, round_no = :round_no,"
    " updated_at = GREATEST(updated_at, :updated_at) WHERE id = :id"
)
_MESSAGED = sa.text(
    f"UPDATE {TABLE} SET last_message_at = GREATEST(COALESCE(last_message_at, :at), :at),"
    " updated_at = GREATEST(updated_at, :at) WHERE channel_id = :channel_id AND customer_ref = :customer_ref"
)
_CUSTOMER_MESSAGED = sa.text(
    f"UPDATE {TABLE} SET last_message_at = GREATEST(COALESCE(last_message_at, :at), :at),"
    " last_customer_message_at = GREATEST(COALESCE(last_customer_message_at, :customer_at), :customer_at),"
    " updated_at = GREATEST(updated_at, :at) WHERE channel_id = :channel_id AND customer_ref = :customer_ref"
)
_IN_PROGRESS = sa.text(
    f"SELECT customer_ref, {_COLUMNS} FROM {TABLE}"
    " WHERE channel_id = :channel_id AND state <> 'ai' AND expires_at > :now"
    " ORDER BY since DESC, id DESC LIMIT :limit"
)
# Only rounds the assignment has no part in (`round_origin` empty): the rest are
# the workbench loop's (CHAT-TASK-056), which ends them with the assignment's half.
_EXPIRED = sa.text(
    f"SELECT id FROM {TABLE} WHERE state <> 'ai' AND expires_at <= :now AND round_origin IS NULL"
    " ORDER BY expires_at, id LIMIT :limit"
)
_LOCK_EXPIRED = sa.text(f"SELECT id, round_origin, {_COLUMNS} FROM {TABLE} WHERE id = :id FOR UPDATE")
_INSERT = sa.text(
    f"INSERT INTO {TABLE} (tenant_id, channel_id, customer_ref, {_COLUMNS}, updated_at)"
    " VALUES (:tenant_id, :channel_id, :customer_ref, :state, :via, :since, :last_human_at,"
    " :expires_at, :hold, :round_no, :updated_at)"
)
_PUSHED_ROWS = sa.text(
    f"SELECT id, customer_ref, crm_pushed FROM {TABLE}"
    " WHERE channel_id = :channel_id AND customer_ref IN :customer_refs"
).bindparams(sa.bindparam("customer_refs", expanding=True))
# `_ENSURE`'s row, marked as pushed.
_ENSURE_PUSHED = sa.text(
    f"INSERT INTO {TABLE} (tenant_id, channel_id, customer_ref, state, hold, round_no, crm_pushed, updated_at)"
    " VALUES (:tenant_id, :channel_id, :customer_ref, 'ai', 0, 0, 1, :updated_at)"
    " ON DUPLICATE KEY UPDATE id = id"
)
_MARK_PUSHED = sa.text(f"UPDATE {TABLE} SET crm_pushed = 1 WHERE id = :id AND crm_pushed = 0")
# The CRM's owner, on the rows of the linked channels it is not older than. A
# single-table UPDATE assigns left to right, so `updated_at` is judged on the
# owner as it was; compared as bytes, since the column's collation may not be.
_SET_CRM_OWNER = sa.text(
    f"UPDATE {TABLE} SET"
    " updated_at = CASE WHEN CAST(crm_owner_ref AS BINARY) <=> CAST(:owner_ref AS BINARY)"
    " THEN updated_at ELSE GREATEST(updated_at, :now) END,"
    " crm_owner_ref = :owner_ref, crm_owner_set_at = :set_at"
    " WHERE customer_ref IN :customer_refs"
    " AND channel_id IN (SELECT id FROM channel WHERE crm_linked = 1)"
    " AND (crm_owner_set_at IS NULL OR crm_owner_set_at <= :set_at)"
).bindparams(sa.bindparam("customer_refs", expanding=True))

# An owner the CRM may give: 1 to 64 visible ASCII characters, no space.
_CRM_OWNER_REF = re.compile(r"[\x21-\x7e]{1,64}")


class ConversationUnavailable(RuntimeError):
    """The conversation could not be read or written; nothing was changed.

    The message names what was being done, the exception's type and MySQL's
    error number, and never the customer or MySQL's own words.
    """


def _moment(at: datetime | None) -> datetime | None:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if at is None:
        return None
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _stored(row: Handover) -> Handover:
    """`row` with every moment cut to the millisecond: as it will read back."""
    return replace(
        row,
        since=_moment(row.since),
        last_human_at=_moment(row.last_human_at),
        expires_at=_moment(row.expires_at),
    )


def _limit(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError(f"the limit must be a whole number above 0, not {limit!r}")
    return limit


def _handover(row) -> Handover:
    return Handover(
        state=row.state,
        via=row.via,
        since=row.since,
        last_human_at=row.last_human_at,
        expires_at=row.expires_at,
        hold=bool(row.hold),
        round_no=row.round_no,
    )


def _values(row: Handover) -> dict:
    return {
        "state": row.state,
        "via": row.via,
        "since": row.since,
        "last_human_at": row.last_human_at,
        "expires_at": row.expires_at,
        "hold": row.hold,
        "round_no": row.round_no,
    }


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _transaction(what: str, work: Callable[[Connection], object]):
    """`work` in one transaction, run again on a deadlock; any database error as ConversationUnavailable."""
    for attempt in range(1 + DEADLOCK_RETRIES):
        try:
            with tenancy_db.runtime_engine().begin() as connection:
                return work(connection)
        except tenancy_db.InstanceError:
            raise ConversationUnavailable(f"cannot {what}: no usable database is configured") from None
        except sa.exc.SQLAlchemyError as error:
            code = _error_code(error)
            if code == ER_LOCK_DEADLOCK and attempt < DEADLOCK_RETRIES:
                continue
            cause = type(getattr(error, "orig", None) or error).__name__
            raise ConversationUnavailable(f"cannot {what} ({cause}, MySQL error {code})") from None


def _update(connection: Connection, row_id: int, row: Handover, now: datetime) -> None:
    connection.execute(_UPDATE, {**_values(row), "updated_at": now, "id": row_id})


def get(channel: ResolvedChannel, customer_ref: str) -> Handover | None:
    """The conversation's handover state on `channel`, or None when it has no row."""

    def work(connection: Connection) -> Handover | None:
        found = connection.execute(
            _GET, {"channel_id": channel.id, "customer_ref": customer_ref}
        ).first()
        return None if found is None else _handover(found)

    return _transaction("read the conversation", work)


def change(
    channel: ResolvedChannel, customer_ref: str, rule: Rule, now: datetime
) -> tuple[Handover, Handover]:
    """Apply `rule` to the conversation's locked row; the row before and after.

    A conversation without a row gets one with the AI first, and that is the
    row before. The row is written, with `updated_at` moved on, only if the
    rule changed it; a rule that changes nothing is a change that succeeded.
    """
    now = _moment(now)

    def work(connection: Connection) -> tuple[Handover, Handover]:
        key = {"channel_id": channel.id, "customer_ref": customer_ref}
        connection.execute(_ENSURE, {**key, "tenant_id": channel.tenant_id, "updated_at": now})
        locked = connection.execute(_LOCK, key).one()
        before = _handover(locked)
        after = _stored(rule(before, now))
        if after != before:
            _update(connection, locked.id, after, now)
        return before, after

    return _transaction("change the conversation", work)


def message_at(
    channel: ResolvedChannel, customer_ref: str, at: datetime, customer_at: datetime | None = None
) -> None:
    """Move the conversation's `last_message_at` and `updated_at` on to `at`; never back.

    Given `customer_at`, the moment the customer wrote, `last_customer_message_at`
    is moved on to it in the same UPDATE, never back either; not given, that
    column is not touched. Only on a channel whose effective handover is the
    workbench; on any other it returns at once, with nothing read or written.
    A conversation without a row gets one with the AI first. No other column
    of the row is touched. A database error is logged in one line, without
    the customer, and not raised: the message in hand goes on all the same.
    """
    if channel.handover != WORKBENCH:
        return
    at = _moment(at)
    customer_at = _moment(customer_at)

    def work(connection: Connection) -> None:
        key = {"channel_id": channel.id, "customer_ref": customer_ref}
        connection.execute(_ENSURE, {**key, "tenant_id": channel.tenant_id, "updated_at": at})
        if customer_at is None:
            connection.execute(_MESSAGED, {**key, "at": at})
        else:
            connection.execute(_CUSTOMER_MESSAGED, {**key, "at": at, "customer_at": customer_at})

    try:
        _transaction("move the conversation's last message on", work)
    except ConversationUnavailable as error:
        logger.warning("on channel %s: %s; left as it was", channel.id, error)


def _pushed_row(channel: ResolvedChannel, customer_refs: list[str]):
    """Of the rows of `customer_refs` on `channel`, the first in their order; None when none has one."""

    def work(connection: Connection):
        rows = {
            row.customer_ref: row
            for row in connection.execute(_PUSHED_ROWS, {"channel_id": channel.id, "customer_refs": customer_refs})
        }
        return next((rows[ref] for ref in customer_refs if ref in rows), next(iter(rows.values()), None))

    return _transaction("read the conversation", work)


def _make_pushed(channel: ResolvedChannel, customer_ref: str, now: datetime) -> None:
    """A row with the AI for the conversation, marked as pushed, unless it has one already."""

    def work(connection: Connection) -> None:
        connection.execute(
            _ENSURE_PUSHED,
            {"tenant_id": channel.tenant_id, "channel_id": channel.id, "customer_ref": customer_ref, "updated_at": now},
        )

    _transaction("make the conversation's row", work)


def _mark_pushed(row_id: int) -> bool:
    """Set `crm_pushed` on row `row_id` if it is still there unmarked; whether it was."""

    def work(connection: Connection) -> bool:
        return connection.execute(_MARK_PUSHED, {"id": row_id}).rowcount > 0

    return _transaction("mark the conversation as pushed", work)


def mark_pushed(
    channel: ResolvedChannel,
    customer_refs: Sequence[str],
    now: datetime,
    new_ref: Callable[[], str] | None = None,
) -> int:
    """The id of the conversation's row on `channel`, marked as pushed to the CRM (CHAT-TASK-098).

    The row is the first of `customer_refs`, in their order, that has one on
    `channel`. When none has, one with the AI is made under `new_ref()` --
    asked only then, and expected not to raise -- or, without it, the first of
    `customer_refs`, its `updated_at` `now` and the rest as `change` makes a
    row. A row not marked yet has `crm_pushed` set and no other column,
    `updated_at` included; one marked already is only read. A row that went
    away between the read and the mark (the daily cleanup) is looked for
    again, and made again where there is none: the id given is of a row that
    is there, and marked. Any database error is raised as
    ConversationUnavailable; so is a row that keeps going away.
    """
    refs = list(dict.fromkeys(ref for ref in customer_refs if ref))
    if not refs:
        raise ValueError("a conversation is found by a customer_ref, and none was given")
    now = _moment(now)
    made_as = None
    for _ in range(PUSHED_ATTEMPTS):
        found = _pushed_row(channel, refs)
        if found is None:
            if made_as is None:
                made_as = refs[0] if new_ref is None else new_ref()
                if made_as not in refs:
                    refs.append(made_as)
            _make_pushed(channel, made_as, now)
            continue
        if found.crm_pushed or _mark_pushed(found.id):
            return found.id
    raise ConversationUnavailable("cannot mark the conversation as pushed: its row kept going away")


def crm_owner(owner_ref, owner_set_at) -> tuple[str | None, datetime]:
    """The owner and its moment as the CRM gave them, checked: (owner_ref, an aware datetime).

    `owner_ref` is None, no owner, or 1 to 64 visible ASCII characters with
    no space; `owner_set_at` an ISO string with its timezone. Anything else is
    a ValueError saying which of the two, never what it was.
    """
    if owner_ref is not None and not (isinstance(owner_ref, str) and _CRM_OWNER_REF.fullmatch(owner_ref)):
        raise ValueError("owner_ref is neither null nor 1 to 64 visible ASCII characters")
    if not isinstance(owner_set_at, str):
        raise ValueError("owner_set_at is not an ISO moment")
    try:
        at = datetime.fromisoformat(owner_set_at)
    except ValueError:
        raise ValueError("owner_set_at is not an ISO moment") from None
    if at.tzinfo is None:
        raise ValueError("owner_set_at has no timezone")
    try:
        _crm_moment(at)
    except OverflowError:
        raise ValueError("owner_set_at is out of range in UTC") from None
    return owner_ref, at


def _crm_moment(at: datetime) -> datetime:
    """The CRM's moment `at` in UTC, without a timezone, cut to the millisecond, as `crm_owner_set_at` keeps it."""
    if at.tzinfo is None:
        raise ValueError("the CRM's moments carry their timezone")
    utc = at.astimezone(timezone.utc).replace(tzinfo=None)
    return utc.replace(microsecond=utc.microsecond // 1000 * 1000)


def _filed(identifiers: Sequence[str | None]) -> list[str]:
    """`identifiers` as customer records are filed, in order and once each; one that will not file is left out."""
    found = []
    for identifier in identifiers:
        if not identifier or not isinstance(identifier, str):
            continue
        try:
            found.append(identity(identifier))
        except ValueError:
            continue
    return list(dict.fromkeys(found))


def set_crm_owner(
    identifiers: Sequence[str | None], owner_ref: str | None, set_at: datetime, now: datetime
) -> bool:
    """Write the CRM's owner on the customer's rows of every linked channel; whether any row was written.

    `identifiers` are the customer's number and BSUID, either or both; one
    that will not file is as if not given, and with none left nothing is read.
    `owner_ref` None is "no owner". `set_at` is the CRM's moment, with its
    timezone, as `crm_owner` gives it; `now` the container's local time.

    A row is written, both columns at once, when its `crm_owner_set_at` is
    empty or not later than `set_at`; its `updated_at` moves on to `now`,
    never back, only when the owner is another one. A row the condition holds
    for is written even if nothing in it changes. A customer with no row on a
    linked channel gets none. Any database error is raised as
    ConversationUnavailable.
    """
    refs = _filed(identifiers)
    if not refs:
        return False
    set_at = _crm_moment(set_at)
    now = _moment(now)

    def work(connection: Connection) -> bool:
        written = connection.execute(
            _SET_CRM_OWNER, {"customer_refs": refs, "owner_ref": owner_ref, "set_at": set_at, "now": now}
        )
        return written.rowcount > 0

    return _transaction("write the conversation's CRM owner", work)


def in_progress(channel: ResolvedChannel, now: datetime, limit: int) -> list[tuple[str, Handover]]:
    """The conversations on `channel` with a round in progress at `now`, latest started first.

    At most `limit`, each as (customer_ref, row).
    """
    now = _moment(now)
    limit = _limit(limit)

    def work(connection: Connection) -> list[tuple[str, Handover]]:
        found = connection.execute(
            _IN_PROGRESS, {"channel_id": channel.id, "now": now, "limit": limit}
        ).all()
        return [(row.customer_ref, _handover(row)) for row in found]

    return _transaction("list the conversations in progress", work)


def _end_if_expired(row_id: int, now: datetime) -> bool:
    """End the round of row `row_id` if, locked, it is still one that has expired at `now` with no `round_origin`."""

    def work(connection: Connection) -> bool:
        locked = connection.execute(_LOCK_EXPIRED, {"id": row_id}).first()
        if locked is None or locked.round_origin is not None:
            return False
        row = _handover(locked)
        if not rules.held(row) or rules.in_progress(row, now):
            return False
        _update(connection, row_id, rules.end(row, now), now)
        return True

    return _transaction("end an expired conversation", work)


def _expired(now: datetime, limit: int) -> list[int]:
    """The ids of at most `limit` rows with no `round_origin` whose round has expired at `now`, earliest expiry first."""

    def work(connection: Connection) -> list[int]:
        return [row.id for row in connection.execute(_EXPIRED, {"now": now, "limit": limit})]

    return _transaction("find the expired conversations", work)


def end_expired(now: datetime, limit: int) -> int:
    """End at most `limit` rounds that have expired at `now`, on every channel; how many were ended.

    Only rounds with no `round_origin`: a channel that does not assign, a
    round begun before the channel assigned (D-23), one left when assigning
    was switched off. A round of the assignment is CHAT-TASK-056's to end,
    with its records; ending only this top half would break 5.8's third
    constraint. Each row is locked and checked again in a transaction of its
    own, so one a colleague renewed after it was found, or another process
    ended, is left.
    """
    now = _moment(now)
    limit = _limit(limit)
    return sum(_end_if_expired(row_id, now) for row_id in _expired(now, limit))


def insert_if_absent(
    tenant_id: int, channel_id: int, customer_ref: str, row: Handover, now: datetime
) -> bool:
    """Insert `row` for the conversation unless it has one already; whether it was inserted.

    For moving the state in from elsewhere (CHAT-TASK-033), so the round may
    have begun before `now`. A row already there is left exactly as it is.
    """
    now = _moment(now)
    row = _stored(row)

    def work(connection: Connection) -> bool:
        try:
            connection.execute(
                _INSERT,
                {
                    **_values(row),
                    "tenant_id": tenant_id,
                    "channel_id": channel_id,
                    "customer_ref": customer_ref,
                    "updated_at": now,
                },
            )
        except sa.exc.IntegrityError as error:
            if _error_code(error) == ER_DUP_ENTRY:
                return False
            raise
        return True

    return _transaction("insert the conversation", work)
