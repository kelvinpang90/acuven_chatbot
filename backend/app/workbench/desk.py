"""The workbench's desk: the changes, the team, one's own notices, going online and away (CHAT-TASK-077).

DESIGN_WORKBENCH.md 0.5 section 8, D-11, D-32, the end of 7.2, 7.3, and the
second half of W-12. Plain, synchronous functions, each given who is logged
in (CHAT-TASK-076's `views.Viewer`) and the moment, for CHAT-TASK-078's
endpoints to call; what counts as an operation is theirs to decide.

- `changes` (D-11): of the conversations the viewer sees (`views.visible`),
  the summaries of those whose `updated_at` is not before the moment given
  back minus five minutes, by `updated_at` and then id, earliest first; each
  colleague of the team's state and conversations in hand; the viewer's
  unread notices; and the moment read at, the `now` given, taken before the
  reads, for the page to give back next time. The five minutes overlap
  because `updated_at` is taken before the lock is waited for: one taken
  first can be committed later, and only the later ones would miss it; the
  loop's batches, the queue's fallback and a deadlock run again can share
  one moment among several commits one after another, so it is wider than
  one 50-second lock wait. One committed later still than that is missed,
  and the page reading the list again every five minutes (W-18) fills it in,
  as accepted. So the same conversation comes several times running, and
  the page tells by id and `updated_at` the ones that did not change. More
  than `CHANGES_LIMIT` and none are given, only `too_many`: the page reads
  the list again. A moment given back later than now is taken as now; one so
  early that the overlap goes past what a moment can hold is the earliest,
  not an error. The same call marks the page open: `last_seen_at`, when it
  is empty or 10 seconds or more ago (5.1); a failure there is logged in one
  line, and the changes are given all the same. `held` (DESIGN_CRM_LINK.md
  6.3, CHAT-TASK-097): the ids of the conversations of linked channels the
  page has in hand, at most `CHANGES_LIMIT`; `gone` is those of them the
  viewer does not see now, one not there counted the same, each once,
  smallest first. They are judged by `views.visible`'s one condition in the
  same transaction as the changes, whatever the channel, whenever the owner
  changed and however many the changes are; only ids the page gave are ever
  given back. None held, nothing more is read and `gone` is empty.
- `team`: the tenant's accounts enabled and not past their expiry, by
  username: role, whether Acuven staff's, presence, the conversations in
  hand (the rows the account is `assignee_id` of, 5.8's end), and the groups
  not deleted they are in, by name.
- `notices` and `mark_notice_read`: the viewer's own, fifty a page from the
  largest id, `before` an id to page back from, read and unread alike; ids,
  kinds and moments, the group's and the colleague's names, never a
  customer's number or a message. Marking one read: only one's own, another's
  and one not there answered alike, as None; one read already is read again
  with its moment unchanged.
- `go_online` and `go_away`: online writes `presence`, `last_seen_at` and
  `idle_due_at` (now plus the tenant's idle time at that moment) in one
  update, so a moment left from before cannot have the loop make them away
  again at once; one online already is written all the same. Committed, one
  who was away has the tenant's queue chosen for (`assignment.fill_openings`,
  the end of 7.2); its failure is logged in one line -- the tenant's and the
  account's ids, the error's type -- and left to the loop. A conversation
  going to them from the queue tells the customer nothing and writes no
  notice. Away writes `presence` only; the conversations in their hands stay
  (R-9.25). A disabled account, or one past its expiry, is not changed and
  the result says so.
- `touch`, one operation (7.3): `idle_due_at` written as now plus the
  tenant's idle time at that moment, `presence` left; a failure is logged in
  one line and not raised.

Each function opens its own transactions, calls no model and sends nothing.
Every write to the account's row is a small transaction of its own, through
`operations.transaction`, that updates that row only and takes no other
lock: the tenant's idle time is a plain read. Choosing (`assignment.assign`)
shares every account row of the tenant and then locks the chosen one's
exclusive, which can deadlock with these; one rolled back is run again
whole. Reads take no lock: one transaction, one snapshot. Any database
error, no usable database configured included, is raised as
`DeskUnavailable`, worded as CHAT-TASK-076's `ViewsUnavailable` (which it
is): what was being done, the error's type and MySQL's number. No
customer's number is in an error, a log line or a result's repr. Moments
are naive datetimes in the container's local time, as the database keeps
them.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy import db as tenancy_db
from app.tenancy.models import PRESENCES, AssignmentSettings
from app.workbench import assignment, operations, views

logger = logging.getLogger(__name__)

T = TypeVar("T")

ONLINE, AWAY = PRESENCES
# How far before the moment given back the changes look (D-11), and how many they give at most.
OVERLAP = timedelta(minutes=5)
CHANGES_LIMIT = 200
# The page is marked open at most this often (5.1).
SEEN_EVERY = timedelta(seconds=10)
NOTICE_PAGE_SIZE = 50
# DATETIME's earliest; a lower bound before it is no bound.
EARLIEST = datetime(1000, 1, 1)
# The tenant's idle time when it has no settings row: the column's default (5.4).
DEFAULT_IDLE_AWAY_SECONDS = int(AssignmentSettings.__table__.c.idle_away_seconds.server_default.arg)

# Why presence was not changed.
ACCOUNT_NOT_FOUND = "account_not_found"
ACCOUNT_DISABLED = "account_disabled"
ACCOUNT_EXPIRED = "account_expired"
REFUSALS = (ACCOUNT_NOT_FOUND, ACCOUNT_DISABLED, ACCOUNT_EXPIRED)


class DeskUnavailable(views.ViewsUnavailable):
    """The database could not be read or written; nothing was answered.

    The message names what was being done, the error's type and MySQL's
    number, and never a customer's number, a text or MySQL's own words.
    """


# -- what is answered ---------------------------------------------------------------------


@dataclass(frozen=True)
class Colleague:
    """A colleague of the team as the changes give them: presence and conversations in hand."""

    id: int
    username: str
    presence: str
    in_hand: int


@dataclass(frozen=True)
class Changes:
    """What changed since the moment given back.

    `read_at`: the moment to give back next time. `conversations`: empty when
    `too_many`. `marked_seen`: `last_seen_at` was written by this call.
    `gone`: the ids held that the viewer no longer sees, smallest first.
    """

    read_at: datetime
    conversations: tuple[views.Summary, ...]
    too_many: bool
    colleagues: tuple[Colleague, ...]
    unread_notices: int
    marked_seen: bool
    gone: tuple[int, ...] = ()


@dataclass(frozen=True)
class Member:
    """One of the team (section 8's `/team`)."""

    id: int
    username: str
    role: str
    platform_staff: bool
    presence: str
    in_hand: int
    groups: tuple[views.Named, ...]


@dataclass(frozen=True)
class Notice:
    """One of the viewer's notices (5.10): ids and moments only."""

    id: int
    kind: str
    conversation_id: int | None
    group: views.Named | None
    subject: views.Named | None
    created_at: datetime
    read_at: datetime | None


@dataclass(frozen=True)
class NoticePage:
    """A page of notices, largest id first. `next_before`: the id to page back from, None on the last."""

    notices: tuple[Notice, ...]
    next_before: int | None


@dataclass(frozen=True)
class PresenceChange:
    """What going online or away came to.

    `refused`: None when written, else one of `REFUSALS` and nothing was
    changed. `was` and `presence`: before and now (None when not found).
    `openings`: what choosing for the queue did after going online from
    away; None when it was not tried or failed.
    """

    account_id: int
    refused: str | None = None
    was: str | None = None
    presence: str | None = None
    openings: tuple[assignment.Selection, ...] | None = None

    @property
    def done(self) -> bool:
        return self.refused is None


# -- the rules, without a database ----------------------------------------------------------


def _moment(at: object, what: str = "the moment") -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError(f"{what} must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _id(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int")
    return value


def changed_from(since: datetime, now: datetime) -> datetime | None:
    """The earliest `updated_at` the changes give: `since`, no later than now, less the overlap.

    None: from the earliest, the overlap going past what a moment holds.
    """
    try:
        lower = min(since, now) - OVERLAP
    except OverflowError:
        return None
    return None if lower < EARLIEST else lower


def _named(id_: int | None, name: str | None) -> views.Named | None:
    return None if id_ is None else views.Named(id_, name)


def _expired(expires_at: datetime | None, now: datetime) -> bool:
    """Past the expiry from the moment itself on, as section 4.2 has it."""
    return expires_at is not None and expires_at <= now


# -- in the database --------------------------------------------------------------------------


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _unavailable(what: str, error: Exception) -> DeskUnavailable:
    if isinstance(error, tenancy_db.InstanceError):
        return DeskUnavailable(f"cannot {what} (InstanceError, MySQL error None)")
    cause = type(getattr(error, "orig", None) or error).__name__
    return DeskUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})")


def _read(what: str, work: Callable[[Connection], T]) -> T:
    """`work` in one transaction of plain reads; any database error as DeskUnavailable."""
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            with connection.begin():
                return work(connection)
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise _unavailable(what, error) from None


def _write(what: str, work: Callable[[Connection], T]) -> T:
    """`work` in a transaction of its own, run again on a deadlock; any database error as DeskUnavailable."""
    try:
        return operations.transaction(tenancy_db.runtime_engine(), work)
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise _unavailable(what, error) from None


def _quietly(what: str, viewer: views.Viewer, work: Callable[[Connection], T]) -> T | None:
    """`work` as `_write` runs it; a failure logged in one line, the ids and the error's type, and None returned."""
    try:
        return operations.transaction(tenancy_db.runtime_engine(), work)
    except Exception as error:  # the caller's answer does not wait on this
        logger.warning(
            "%s for account %s of tenant %s failed (%s)",
            what,
            viewer.account_id,
            viewer.tenant_id,
            type(error).__name__,
        )
        return None


_TEAM = sa.text(
    "SELECT id, username, role, platform_staff, presence FROM workbench_account"
    " WHERE tenant_id = :tenant_id AND disabled_at IS NULL AND (expires_at IS NULL OR expires_at > :now)"
    " ORDER BY username, id"
)
_IN_HAND = sa.text(
    "SELECT assignee_id, COUNT(*) AS in_hand FROM customer_conversation"
    " WHERE tenant_id = :tenant_id AND assignee_id IS NOT NULL GROUP BY assignee_id"
)
_MEMBERSHIPS = sa.text(
    "SELECT m.account_id, g.id, g.name FROM agent_group_member m JOIN agent_group g ON g.id = m.group_id"
    " WHERE g.tenant_id = :tenant_id AND g.deleted_at IS NULL ORDER BY g.name, g.id"
)
_UNREAD = sa.text(
    "SELECT COUNT(*) FROM workbench_notice WHERE tenant_id = :tenant_id AND account_id = :account_id"
    " AND read_at IS NULL"
)
_SEEN = sa.text(
    "UPDATE workbench_account SET last_seen_at = :now WHERE id = :account_id AND tenant_id = :tenant_id"
    " AND (last_seen_at IS NULL OR last_seen_at <= :due)"
)
_IDLE_AWAY = sa.text("SELECT idle_away_seconds FROM assignment_settings WHERE tenant_id = :tenant_id")
_LOCK_ACCOUNT = sa.text(
    "SELECT id, presence, disabled_at, expires_at FROM workbench_account"
    " WHERE id = :account_id AND tenant_id = :tenant_id FOR UPDATE"
)
_ONLINE = sa.text(
    "UPDATE workbench_account SET presence = :online, last_seen_at = :now, idle_due_at = :idle_due_at"
    " WHERE id = :account_id"
)
_AWAY = sa.text("UPDATE workbench_account SET presence = :away WHERE id = :account_id")
_TOUCH = sa.text(
    "UPDATE workbench_account SET idle_due_at = :idle_due_at WHERE id = :account_id AND tenant_id = :tenant_id"
)
_NOTICES = (
    "SELECT n.id, n.kind, n.customer_conversation_id, n.group_id, g.name AS group_name,"
    " n.subject_account_id, s.username AS subject_username, n.created_at, n.read_at"
    " FROM workbench_notice n"
    " LEFT JOIN agent_group g ON g.id = n.group_id"
    " LEFT JOIN workbench_account s ON s.id = n.subject_account_id"
    " WHERE n.tenant_id = :tenant_id AND n.account_id = :account_id"
)
_READ_NOTICE = sa.text(
    "UPDATE workbench_notice SET read_at = :now WHERE id = :id AND tenant_id = :tenant_id"
    " AND account_id = :account_id AND read_at IS NULL"
)
_OWN_NOTICE = sa.text(
    "SELECT read_at FROM workbench_notice WHERE id = :id AND tenant_id = :tenant_id AND account_id = :account_id"
)


def _in_hand(connection: Connection, tenant_id: int) -> dict[int, int]:
    return {row.assignee_id: row.in_hand for row in connection.execute(_IN_HAND, {"tenant_id": tenant_id})}


def _team_rows(connection: Connection, tenant_id: int, now: datetime) -> list[sa.Row]:
    return connection.execute(_TEAM, {"tenant_id": tenant_id, "now": now}).all()


def _idle_due_at(connection: Connection, tenant_id: int, now: datetime) -> datetime:
    """Now plus the tenant's idle time as it is: a plain read, which locks nothing."""
    seconds = connection.execute(_IDLE_AWAY, {"tenant_id": tenant_id}).scalar()
    return now + timedelta(seconds=DEFAULT_IDLE_AWAY_SECONDS if seconds is None else seconds)


# -- the changes ------------------------------------------------------------------------------


def _held(held: object) -> frozenset[int]:
    """The ids held, as a set; refused before anything is read when they are not at most 200 ids."""
    if isinstance(held, (str, bytes)) or not isinstance(held, (tuple, list, frozenset, set)):
        raise TypeError("the ids held must be a sequence of ints")
    if len(held) > CHANGES_LIMIT:
        raise ValueError(f"at most {CHANGES_LIMIT} ids may be held")
    return frozenset(_id(id_, "an id held") for id_ in held)


def changes(viewer: views.Viewer, *, since: datetime, now: datetime, held=()) -> Changes:
    """What changed for `viewer` since `since`, the `read_at` the page was last given (D-11).

    `now` is the moment read at, taken before anything is read. The page is
    marked open on the way, at most every 10 seconds; that failing is logged
    and the changes given all the same. `held`: the ids the page has in hand,
    of which `gone` gives those not seen now (DESIGN_CRM_LINK.md 6.3).
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    since = _moment(since, "the moment given back")
    held = _held(held)
    lower = changed_from(since, now)
    visible, visible_params = views.visible(viewer)
    where, params = visible, dict(visible_params)
    if lower is not None:
        where += " AND c.updated_at >= :changed_from"
        params["changed_from"] = lower
    statement = sa.text(
        f"{views.SUMMARY_SELECT} WHERE {where} ORDER BY c.updated_at, c.id LIMIT {CHANGES_LIMIT + 1}"
    )
    seen_statement = sa.text(
        f"SELECT c.id{views.FROM_VISIBLE} WHERE {visible} AND c.id IN :held"
    ).bindparams(sa.bindparam("held", expanding=True))

    def work(connection: Connection) -> tuple:
        rows = connection.execute(statement, params).mappings().all()
        team = _team_rows(connection, viewer.tenant_id, now)
        in_hand = _in_hand(connection, viewer.tenant_id)
        unread = connection.execute(
            _UNREAD, {"tenant_id": viewer.tenant_id, "account_id": viewer.account_id}
        ).scalar_one()
        too_many = len(rows) > CHANGES_LIMIT
        conversations = () if too_many else tuple(views.summary(row, now) for row in rows)
        colleagues = tuple(Colleague(row.id, row.username, row.presence, in_hand.get(row.id, 0)) for row in team)
        gone = ()
        if held:
            still_seen = set(connection.execute(seen_statement, {**visible_params, "held": sorted(held)}).scalars())
            gone = tuple(sorted(held - still_seen))
        return conversations, too_many, colleagues, unread, gone

    conversations, too_many, colleagues, unread, gone = _read("read the changes", work)

    def seen(connection: Connection) -> bool:
        values = {"now": now, "due": now - SEEN_EVERY, "account_id": viewer.account_id, "tenant_id": viewer.tenant_id}
        return connection.execute(_SEEN, values).rowcount > 0

    marked = _quietly("marking the page seen", viewer, seen)
    return Changes(
        read_at=now,
        conversations=conversations,
        too_many=too_many,
        colleagues=colleagues,
        unread_notices=unread,
        marked_seen=bool(marked),
        gone=gone,
    )


# -- the team ---------------------------------------------------------------------------------


def team(viewer: views.Viewer, *, now: datetime) -> tuple[Member, ...]:
    """The tenant's accounts enabled and not past their expiry at `now`, by username."""
    viewer = views.check_viewer(viewer)
    now = _moment(now)

    def work(connection: Connection) -> tuple[Member, ...]:
        rows = _team_rows(connection, viewer.tenant_id, now)
        in_hand = _in_hand(connection, viewer.tenant_id)
        groups: dict[int, list[views.Named]] = {}
        for row in connection.execute(_MEMBERSHIPS, {"tenant_id": viewer.tenant_id}):
            groups.setdefault(row.account_id, []).append(views.Named(row.id, row.name))
        return tuple(
            Member(
                id=row.id,
                username=row.username,
                role=row.role,
                platform_staff=bool(row.platform_staff),
                presence=row.presence,
                in_hand=in_hand.get(row.id, 0),
                groups=tuple(groups.get(row.id, ())),
            )
            for row in rows
        )

    return _read("read the team", work)


# -- one's own notices --------------------------------------------------------------------------


def notices(viewer: views.Viewer, *, now: datetime, before: int | None = None) -> NoticePage:
    """A page of the viewer's own notices, read or not, from the largest id; `before` pages back from an id."""
    viewer = views.check_viewer(viewer)
    _moment(now)
    params: dict[str, Any] = {"tenant_id": viewer.tenant_id, "account_id": viewer.account_id}
    sql = _NOTICES
    if before is not None:
        params["before"] = _id(before, "the notice")
        sql += " AND n.id < :before"
    statement = sa.text(f"{sql} ORDER BY n.id DESC LIMIT {NOTICE_PAGE_SIZE + 1}")

    def work(connection: Connection) -> NoticePage:
        rows = connection.execute(statement, params).all()
        shown = rows[:NOTICE_PAGE_SIZE]
        return NoticePage(
            notices=tuple(
                Notice(
                    id=row.id,
                    kind=row.kind,
                    conversation_id=row.customer_conversation_id,
                    group=_named(row.group_id, row.group_name),
                    subject=_named(row.subject_account_id, row.subject_username),
                    created_at=row.created_at,
                    read_at=row.read_at,
                )
                for row in shown
            ),
            next_before=shown[-1].id if len(rows) > NOTICE_PAGE_SIZE else None,
        )

    return _read("read the notices", work)


def mark_notice_read(viewer: views.Viewer, notice_id: int, *, now: datetime) -> datetime | None:
    """Marks one of the viewer's own notices read; its `read_at`, earlier if read already.

    None: not the viewer's, or not there; nothing was changed.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    params = {"id": _id(notice_id, "the notice"), "tenant_id": viewer.tenant_id, "account_id": viewer.account_id}

    def work(connection: Connection) -> datetime | None:
        connection.execute(_READ_NOTICE, {**params, "now": now})
        return connection.execute(_OWN_NOTICE, params).scalar()

    return _write("mark the notice read", work)


# -- online and away --------------------------------------------------------------------------


def _presence(viewer: views.Viewer, now: datetime, presence: str, what: str) -> PresenceChange:
    """The account's row locked alone, checked, and written `presence` (online: with its two moments)."""

    def work(connection: Connection) -> PresenceChange:
        row = connection.execute(
            _LOCK_ACCOUNT, {"account_id": viewer.account_id, "tenant_id": viewer.tenant_id}
        ).first()
        if row is None:
            return PresenceChange(viewer.account_id, refused=ACCOUNT_NOT_FOUND)
        if row.disabled_at is not None:
            refused = ACCOUNT_DISABLED
        elif _expired(row.expires_at, now):
            refused = ACCOUNT_EXPIRED
        else:
            refused = None
        if refused is not None:
            return PresenceChange(viewer.account_id, refused=refused, was=row.presence, presence=row.presence)
        if presence == ONLINE:
            idle_due_at = _idle_due_at(connection, viewer.tenant_id, now)
            connection.execute(
                _ONLINE,
                {"online": ONLINE, "now": now, "idle_due_at": idle_due_at, "account_id": viewer.account_id},
            )
        else:
            connection.execute(_AWAY, {"away": AWAY, "account_id": viewer.account_id})
        return PresenceChange(viewer.account_id, was=row.presence, presence=presence)

    return _write(what, work)


def go_online(viewer: views.Viewer, *, now: datetime) -> PresenceChange:
    """The viewer online, with `last_seen_at` and `idle_due_at` new; from away, the tenant's queue chosen for.

    Choosing failing is logged and left to the loop; going online still succeeded.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    change = _presence(viewer, now, ONLINE, "go online")
    if not change.done or change.was == ONLINE:
        return change
    try:
        openings = tuple(assignment.fill_openings(tenancy_db.runtime_engine(), tenant_id=viewer.tenant_id, now=now))
    except Exception as error:  # online is committed; the loop fills the queue too
        logger.warning(
            "choosing for the queue of tenant %s after account %s went online failed (%s); left to the loop",
            viewer.tenant_id,
            viewer.account_id,
            type(error).__name__,
        )
        return change
    return PresenceChange(change.account_id, was=change.was, presence=change.presence, openings=openings)


def go_away(viewer: views.Viewer, *, now: datetime) -> PresenceChange:
    """The viewer away; the conversations in their hands stay (R-9.25)."""
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    return _presence(viewer, now, AWAY, "go away")


def touch(viewer: views.Viewer, *, now: datetime) -> bool:
    """One operation (7.3): `idle_due_at` now plus the tenant's idle time, `presence` left.

    False when it failed, which is logged in one line and not raised.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)

    def work(connection: Connection) -> bool:
        idle_due_at = _idle_due_at(connection, viewer.tenant_id, now)
        params = {"idle_due_at": idle_due_at, "account_id": viewer.account_id, "tenant_id": viewer.tenant_id}
        connection.execute(_TOUCH, params)
        return True

    return bool(_quietly("moving the idle time on", viewer, work))
