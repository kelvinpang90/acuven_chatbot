"""The background loop's other four timers: presence, accounts expiring, replies of unknown outcome (CHAT-TASK-057).

DESIGN_WORKBENCH.md 0.4 section 7.3's last four rows and the second half of
W-09. Four functions for the loop to call, each with the moment of its pass:

- `away_when_inactive`: `presence` online and `idle_due_at` not after the
  moment (7.3 无操作) -- written away.
- `away_when_page_gone`: `presence` online and `last_seen_at` 70 seconds or
  more before the moment (7.3 页面断开) -- written away. The page says it is
  open at most every 10 seconds, so the line is 60 seconds and those 10; a
  page seen less than 70 seconds ago is left online (R-9.24). An account
  whose page never asked has no `last_seen_at`, and only the first timer
  makes it away.
- `expire_accounts`: `expires_at` not after the moment and not disabled
  (7.3 账号到期) -- CHAT-TASK-052's `accounts.expire_account`, and nothing
  else: it locks, checks again, disables, revokes the sessions and takes the
  conversations back (6.3 账号停用或到期) in a transaction of its own. The
  result names the conversations taken back with the account's tenant
  (`TakenBack`), for the loop to tell the supervisors of a queue.
- `mark_replies_unknown`: `agent_outbound` rows `pending` and kept more than
  60 seconds before the moment (7.3 回复结果不明) -- `unknown` (D-28). Sending
  times out after 10 seconds, so one being sent is never reached; one kept
  exactly 60 seconds before is not yet. The reply's text, the conversation
  and its record are left as they are: the colleague checks it themselves,
  and it is never sent again from here.

Going away moves nothing in the colleague's hands (R-9.25) and chooses
nothing: it only takes them out of the next choices.

Each looks for the due rows with a plain read, earliest due first and at
most `limit` of them, on every channel whether it assigns or not, then
handles them one by one, each in a transaction of its own
(CHAT-TASK-049's `operations.transaction`, run again on a deadlock). Going
away takes the locks in their order (`operations.lock`: the tenant's
settings row, the tenant's, then the account's, exclusive), so it waits
for any choice, operation, reply or disabling under way in the tenant and
never the other way round; a tenant with no settings row has nothing to
choose, and only the account's row is locked. A login locks the account's
row and then shares the tenant's, which this never holds exclusive. A reply
is locked alone, its row only: the reply's own steps lock the conversation
and then the reply, and this waits on neither. Under the lock the row is
read again -- still online and still due, or still `pending` and still more
than 60 seconds old -- and when it no longer is, nothing at all is written:
an operation, going online, a page asking, the report of the sending or
another process got there first. So the same moment twice, or two
processes at once, do it once.

A row that fails is logged in one line -- its id, the timer, the error's
type -- and the rest go on; the result lists it. Neither a log line nor an
error quotes a customer's number or what anyone said: MySQL's own words
could, and are never used. The loop itself, the four conversation timers,
the notices, the endpoints and the tables are not here. The caller gives
the moment; no clock is read here. Moments are naive datetimes in the
container's local time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.workbench import accounts, assignment, operations, replies

logger = logging.getLogger(__name__)

# The four timers, as results and log lines name them.
INACTIVE = "inactive"
PAGE_GONE = "page_gone"
ACCOUNT_EXPIRY = "account_expiry"
REPLY_OUTCOME = "reply_outcome"
TIMERS = (INACTIVE, PAGE_GONE, ACCOUNT_EXPIRY, REPLY_OUTCOME)

# workbench_account.presence.
ONLINE = assignment.ONLINE
AWAY = accounts.AWAY
# agent_outbound.status.
PENDING = replies.PENDING
UNKNOWN = replies.UNKNOWN
# A page not seen for this long is gone (7.3: 60 seconds, and the 10 between two askings).
PAGE_GONE_AFTER = timedelta(seconds=70)
# A reply still `pending` more than this long after it was kept was cut off on the way (D-28).
UNKNOWN_AFTER = timedelta(seconds=60)
# How many due rows one call handles at most.
BATCH = 200

# The plain reads: the due rows, earliest due first.
_FIND_INACTIVE = sa.text(
    "SELECT id, tenant_id FROM workbench_account WHERE presence = :online AND idle_due_at <= :now"
    " ORDER BY idle_due_at, id LIMIT :limit"
)
_FIND_PAGE_GONE = sa.text(
    "SELECT id, tenant_id FROM workbench_account WHERE presence = :online AND last_seen_at <= :cutoff"
    " ORDER BY last_seen_at, id LIMIT :limit"
)
_FIND_EXPIRED = sa.text(
    "SELECT id, tenant_id FROM workbench_account WHERE disabled_at IS NULL AND expires_at <= :now"
    " ORDER BY expires_at, id LIMIT :limit"
)
_FIND_PENDING = sa.text(
    "SELECT id, tenant_id FROM agent_outbound WHERE status = :pending AND created_at < :cutoff"
    " ORDER BY created_at, id LIMIT :limit"
)
# Locking reads: the row as committed, not the transaction's snapshot from before the lock.
_LOCK_ACCOUNT = sa.text(
    "SELECT id, tenant_id, presence, idle_due_at, last_seen_at FROM workbench_account WHERE id = :id FOR UPDATE"
)
_LOCK_REPLY = sa.text("SELECT id, tenant_id, status, created_at FROM agent_outbound WHERE id = :id FOR UPDATE")
_AWAY = sa.text("UPDATE workbench_account SET presence = :away WHERE id = :id")
_UNKNOWN = sa.text("UPDATE agent_outbound SET status = :unknown WHERE id = :id")


class PresenceUnavailable(RuntimeError):
    """The due rows could not be read; nothing was changed.

    The message names the timer, the error's type and MySQL's number, and
    never a customer or MySQL's own words.
    """


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("the limit must be a whole number above 0")
    return limit


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


# -- the rules, without a database ----------------------------------------------------------


def _inactive(account: Mapping[str, Any], now: datetime) -> bool:
    """Online, and no operation since before `idle_due_at` (7.3 无操作)."""
    due = account["idle_due_at"]
    return account["presence"] == ONLINE and due is not None and due <= now


def _page_gone(account: Mapping[str, Any], now: datetime) -> bool:
    """Online, and the page last seen 70 seconds or more ago (7.3 页面断开)."""
    seen = account["last_seen_at"]
    return account["presence"] == ONLINE and seen is not None and seen + PAGE_GONE_AFTER <= now


def _cut_off(reply: Mapping[str, Any], now: datetime) -> bool:
    """Still `pending`, kept more than 60 seconds ago (7.3 回复结果不明)."""
    return reply["status"] == PENDING and reply["created_at"] + UNKNOWN_AFTER < now


# -- the results ------------------------------------------------------------------------------


class TakenBack(NamedTuple):
    """The conversations an account past its expiry had taken back, and whose: for the notices (CHAT-TASK-065)."""

    tenant_id: int
    account_id: int
    conversation_ids: tuple[int, ...]


@dataclass(frozen=True)
class Swept:
    """What one call came to.

    `timer`: one of `TIMERS`. `found`: how many due rows the plain read
    found. `done`: the rows changed, in the order handled -- accounts' ids,
    or for `REPLY_OUTCOME` the replies'; `failed`: those that raised, and
    were left as they were. `expired`: `expire_accounts`'s, what
    `accounts.expire_account` did for each in `done`, the conversations it
    took back among it. `taken_back`: `expire_accounts`'s too, the same
    conversations with the account's tenant, one for each in `done`.
    """

    timer: str
    found: int = 0
    done: tuple[int, ...] = ()
    failed: tuple[int, ...] = ()
    expired: tuple[accounts.AccountChange, ...] = ()
    taken_back: tuple[TakenBack, ...] = ()


# -- in the database --------------------------------------------------------------------------


class _Due(NamedTuple):
    """A due row as the plain read found it."""

    id: int
    tenant_id: int


def _find(engine: Engine, timer: str, statement: sa.TextClause, params: Mapping[str, Any]) -> list[_Due]:
    """The due rows, by a plain read on a connection closed again; nothing is locked."""
    try:
        with engine.connect() as connection:
            rows = connection.execute(statement, dict(params)).all()
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise PresenceUnavailable(
            f"cannot read the rows due for the {timer} timer ({cause}, MySQL error {_error_code(error)})"
        ) from None
    return [_Due(row.id, row.tenant_id) for row in rows]


def _each(
    timer: str, what: str, found: list[_Due], handle: Callable[[_Due], Any]
) -> tuple[list[tuple[_Due, Any]], list[int]]:
    """`handle` on each row in turn; a failure logged in one line and the rest gone on with.

    Returns those done, each with what came of it (None: nothing to do), and the ids of those that failed.
    """
    done, failed = [], []
    for due in found:
        try:
            outcome = handle(due)
        except Exception as error:  # one row never holds up the others; the next pass tries it again
            logger.warning(
                "the %s timer failed on %s %s of tenant %s (%s); left as it was",
                timer,
                what,
                due.id,
                due.tenant_id,
                type(error).__name__,
            )
            failed.append(due.id)
            continue
        if outcome is not None:
            done.append((due, outcome))
    return done, failed


def _away(
    engine: Engine, timer: str, found: list[_Due], now: datetime, due: Callable[[Mapping[str, Any], datetime], bool]
) -> Swept:
    """Each account written away when, locked, it is still online and `due`."""

    def work(connection: Connection, account: _Due) -> bool | None:
        # The tenant's locks first, in their order; with no settings row there is nothing to wait for.
        operations.lock(connection, tenant_id=account.tenant_id, write_account_ids=(account.id,))
        row = connection.execute(_LOCK_ACCOUNT, {"id": account.id}).mappings().first()
        if row is None or row["tenant_id"] != account.tenant_id or not due(row, now):
            return None
        connection.execute(_AWAY, {"id": account.id, "away": AWAY})
        return True

    done, failed = _each(
        timer, "account", found, lambda account: operations.transaction(engine, lambda c: work(c, account))
    )
    return Swept(timer, found=len(found), done=tuple(account.id for account, _ in done), failed=tuple(failed))


def away_when_inactive(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each account online with no operation since before its `idle_due_at` written away (7.3 无操作)."""
    now = _moment(now)
    limit = _limit(limit)
    found = _find(engine, INACTIVE, _FIND_INACTIVE, {"online": ONLINE, "now": now, "limit": limit})
    return _away(engine, INACTIVE, found, now, _inactive)


def away_when_page_gone(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each account online whose page was last seen 70 seconds or more ago written away (7.3 页面断开)."""
    now = _moment(now)
    limit = _limit(limit)
    params = {"online": ONLINE, "cutoff": now - PAGE_GONE_AFTER, "limit": limit}
    found = _find(engine, PAGE_GONE, _FIND_PAGE_GONE, params)
    return _away(engine, PAGE_GONE, found, now, _page_gone)


def expire_accounts(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each account past its expiry and not disabled, disabled by `accounts.expire_account` (7.3 账号到期).

    That function checks again under its own locks; one it finds no longer
    due -- disabled meanwhile, its expiry moved, or done by another process
    -- is not in `done`.
    """
    now = _moment(now)
    limit = _limit(limit)
    found = _find(engine, ACCOUNT_EXPIRY, _FIND_EXPIRED, {"now": now, "limit": limit})

    def handle(account: _Due) -> accounts.AccountChange | None:
        change = accounts.expire_account(engine, account_id=account.id, now=now)
        return change if change.changed else None

    done, failed = _each(ACCOUNT_EXPIRY, "account", found, handle)
    return Swept(
        ACCOUNT_EXPIRY,
        found=len(found),
        done=tuple(account.id for account, _ in done),
        failed=tuple(failed),
        expired=tuple(change for _, change in done),
        taken_back=tuple(TakenBack(account.tenant_id, account.id, change.reclaimed) for account, change in done),
    )


def mark_replies_unknown(engine: Engine, *, now: datetime, limit: int = BATCH) -> Swept:
    """Each reply still `pending` more than 60 seconds after it was kept marked `unknown` (7.3 回复结果不明, D-28)."""
    now = _moment(now)
    limit = _limit(limit)
    params = {"pending": PENDING, "cutoff": now - UNKNOWN_AFTER, "limit": limit}
    found = _find(engine, REPLY_OUTCOME, _FIND_PENDING, params)

    def work(connection: Connection, reply: _Due) -> bool | None:
        row = connection.execute(_LOCK_REPLY, {"id": reply.id}).mappings().first()
        if row is None or not _cut_off(row, now):
            # Reported, or sent again with a later `created_at`, since it was found.
            return None
        connection.execute(_UNKNOWN, {"id": reply.id, "unknown": UNKNOWN})
        return True

    done, failed = _each(
        REPLY_OUTCOME, "reply", found, lambda reply: operations.transaction(engine, lambda c: work(c, reply))
    )
    return Swept(REPLY_OUTCOME, found=len(found), done=tuple(reply.id for reply, _ in done), failed=tuple(failed))
