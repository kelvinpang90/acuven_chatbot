"""Whether the AI answers a conversation on a channel that assigns (CHAT-TASK-062).

DESIGN_WORKBENCH.md 0.4 sections 6.1 and 7.4, D-1, D-23 and the deciding part
of W-11. Three things:

- `situation`, a rule that touches no database: a conversation's row and the
  caller's moment, to which of 6.1's rows it is in -- no round going on,
  waiting for its group with the menu out, waiting for its group with the
  menu not yet out, queued, assigned, or held. Whether a round is going on is
  `rounds.in_progress`: one waiting for its group, queued or waiting for its
  first reply goes on past `expires_at`. The AI answers with no round going
  on and in the queue (`answers`), and not otherwise. `menu_options` not
  empty is the menu out, as app.workbench.grouping has it. A round from
  before the channel assigned (`round_origin` empty, D-23) has no bottom
  half, and is held.
- `read`: the row of a customer on a channel, a plain read -- no lock, no row
  made -- and its situation, with the row's id, `round_no` and
  `round_origin`. No row is no round going on. A database that cannot be read
  is `UNREADABLE`: the AI does not answer (D-1), and a line of log says so,
  naming the channel and the error's type and MySQL's number only: MySQL's
  words, and SQLAlchemy's, can quote the customer's number.
- `silent`, the one question the webhook and the delayed push ask: should the
  bot keep quiet for this customer, on the channel of the turn in progress?
  Outside a turn on a channel, or on one that does not assign, it is the
  existing `handover.active(profile)` and nothing else, its answer as it is.
  On a channel that assigns it is `read` by the customer's reference, with or
  without a record: a stranger on a workbench channel who never chose a demo
  has a row too, and a colleague may have it.

The customer's reference is always the one `user_store.identity` gives, as the
row keeps it; `silent` puts it through `identity` itself. Whether the channel
assigns is the cached channel's (`resolve.ResolvedChannel.assignment_enabled`,
up to `resolve.CACHE_SECONDS` old): it only chooses the way, and an operation
that assigns checks the channel again under its locks (CHAT-TASK-051).

The caller gives the moment to `situation` and `read`; `silent` takes it from
services/handover.py's clock, the one `handover.active` reads, so a test that
moves that clock moves both. Moments are naive datetimes in the container's
local time.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app.services import handover
from app.services.user_store import identity
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import operations, rounds

logger = logging.getLogger(__name__)

# Which of 6.1's rows a conversation is in.
NO_ROUND = "no_round"
MENU_OUT = "menu_out"  # waiting for its group, the menu sent: this message may set it (7.4 step 2)
JUDGING = "judging"  # waiting for its group, the categories being judged: only recorded
QUEUED = "queued"
ASSIGNED = "assigned"
HELD = "held"  # a round going on with none of the three: a phone or `#hold`, or from before the switch
SITUATIONS = (NO_ROUND, MENU_OUT, JUDGING, QUEUED, ASSIGNED, HELD)
# The row could not be read (D-1): not answered.
UNREADABLE = "unreadable"

# Where the AI answers.
ANSWERED = (NO_ROUND, QUEUED)

_READ = sa.text("SELECT * FROM customer_conversation WHERE channel_id = :channel_id AND customer_ref = :customer_ref")


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def situation(row: rounds.Conversation, now: datetime) -> str:
    """Which of 6.1's rows `row` is in at `now`: one of `SITUATIONS`."""
    now = _moment(now)
    if not rounds.in_progress(row, now):
        return NO_ROUND
    if row.grouping_due_at is not None:
        return MENU_OUT if row.menu_options else JUDGING
    if row.queued_at is not None:
        return QUEUED
    if row.assignee_id is not None:
        return ASSIGNED
    return HELD


def answers(which: str) -> bool:
    """Whether the AI answers a conversation in the situation `which` (R-9.9); `UNREADABLE` it does not."""
    return which in ANSWERED


@dataclass(frozen=True)
class Reading:
    """A conversation as `read` found it.

    `situation`: one of `SITUATIONS`, or `UNREADABLE`. `conversation_id`,
    `round_no` and `round_origin`: the row's, None when it has none or could
    not be read.
    """

    situation: str
    conversation_id: int | None = None
    round_no: int | None = None
    round_origin: str | None = None

    @property
    def answers(self) -> bool:
        return answers(self.situation)


def read(channel_id: int, customer_ref: str, now: datetime, *, engine: Engine | None = None) -> Reading:
    """The customer's conversation on `channel_id` at `now`, read without a lock and without making a row.

    `customer_ref` as `user_store.identity` gives it. `engine` None is the
    runtime engine of app.tenancy.db.
    """
    now = _moment(now)
    key = {"channel_id": channel_id, "customer_ref": customer_ref}
    try:
        engine = tenancy_db.runtime_engine() if engine is None else engine
        with engine.connect() as connection:
            found = connection.execute(_READ, key).mappings().first()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        logger.error(
            "cannot read a conversation on channel %s, so the bot stays quiet (%s, MySQL error %s)",
            channel_id,
            cause,
            _error_code(error),
        )
        return Reading(UNREADABLE)
    if found is None:
        return Reading(NO_ROUND)
    return Reading(
        situation(operations.rules_row(found), now),
        conversation_id=found["id"],
        round_no=found["round_no"],
        round_origin=found["round_origin"],
    )


def silent(customer_ref: str, profile=None) -> bool:
    """Whether the bot keeps quiet for this customer on the channel of the turn in progress.

    Outside a turn on a channel, or on one that does not assign: exactly
    `handover.active(profile)`. On one that assigns: not answered by 6.1 at
    handover's now, `profile` or none. `customer_ref` is put through
    `user_store.identity` there, which refuses a blank one.
    """
    channel = resolve.turn_channel()
    if channel is None or not channel.assignment_enabled:
        return handover.active(profile)
    now = handover._local(handover._now())
    return not read(channel.id, identity(customer_ref), now).answers
