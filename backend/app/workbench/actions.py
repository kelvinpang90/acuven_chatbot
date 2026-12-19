"""Claiming, transferring, assigning and handing back, for whoever is logged in (CHAT-TASK-082).

DESIGN_WORKBENCH.md 0.5 section 6.3, sections 10 and 11, D-26 and W-13's part
of it. Five public functions -- `claim`, `transfer`, `transfer_to_group`,
`assign` and `handback` -- each given who is acting (`views.Viewer`), the
conversation, the colleague or group it goes to, and the moment; and `finish`,
for after the answer. No endpoint here.

In one synchronous call:

1. The conversation is read as the viewer sees it (`views.one`); not seen and
   not there are one and the same `CONVERSATION_NOT_FOUND`, and nothing is done.
2. The operation, app.workbench.operations's, with the viewer's account as the
   one acting. Refused, its reason is answered as it is.
3. Done, and this operation put the conversation in a queue -- in one after it,
   with `queued_at` or `group_id` other than before it, so going from one
   group's queue to another's counts -- the page notices are written
   (`followup.notify`), which claims the supervisors' WhatsApp reminders too.
   Nothing else writes one.
4. The conversation's summary as it is after (`views.one` read again), done or
   refused, for the endpoint to say who has it now. One that cannot be read is
   None and a line in the log; what was done stays done.

On a channel linked to the CRM (DESIGN_CRM_LINK.md L-10, 6.4, CHAT-TASK-099),
as the channel's row was locked by the operation (`operations.Result.linked`),
a done operation that changed the row's top half -- claiming, handing back --
is pushed to the CRM as `handover_changed` (app.workbench.crm_copy) after the
commit and before the answer, at the request's moment: it is only queued, and
nothing is sent. Refused, or the top half as it was, nothing is pushed; on a
channel not linked nothing is pushed and nothing is read for it. A push that
fails is a line in the log and changes nothing of the answer.

Nothing is sent before the answer. What is slow is carried in the result for
`finish`, which the caller calls after answering: first the customer is told
the line the operation gave (`telling.tell`; `operations.TELL_ASSIGNED` or
`TELL_QUEUED`, nothing for `TELL_NOTHING`), then the reminders claimed are
sent (`followup.remind`). `finish` raises nothing: one failing does not stop
the other, and each is a line in the log. A process stopped after the answer
and before `finish` is done leaves the customer one line short and a
supervisor one WhatsApp short, the page notice there; accepted, on purpose.

A database error in the operation itself, no usable database configured, and
the channel's switch turning every time it was tried
(`operations.SwitchKeptTurning`) are raised as `ActionUnavailable` (a
`views.ViewsUnavailable`), naming what was being done, the error's type and
MySQL's number, never MySQL's own words; reading the conversation first raises
`views.ViewsUnavailable` as it is. A log line names the conversation and the
error's type; never the customer, who is in no result's repr either.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app.tenancy import db as tenancy_db
from app.workbench import crm_copy, followup, operations, telling, views
from app.workbench.notices_whatsapp import Claim

logger = logging.getLogger(__name__)

# Why nothing was done, besides `operations.REASONS`.
CONVERSATION_NOT_FOUND = operations.CONVERSATION_NOT_FOUND

# The line `finish` tells the customer, by what the operation gave.
_LINES = {operations.TELL_ASSIGNED: telling.ASSIGNED, operations.TELL_QUEUED: telling.QUEUED}


class ActionUnavailable(views.ViewsUnavailable):
    """The operation could not be done in the database; nothing was answered.

    The message names what was being done, the error's type and MySQL's
    number, and never a customer's number or MySQL's own words.
    """


@dataclass(frozen=True)
class _Later:
    """What `finish` does after the answer: the line to tell the customer, then the reminders claimed."""

    engine: Engine = field(repr=False)
    channel_id: int | None
    customer_ref: str | None = field(repr=False)
    line: str | None
    claims: tuple[Claim, ...]


@dataclass(frozen=True)
class Action:
    """What an operation came to.

    `refused`: None when it was done, else why not, and nothing was changed.
    `summary`: the conversation as it is after; None when not seen, or not
    read. `tell`: one of `operations.TELLS`, what `finish` tells the customer.
    `queued`: this put the conversation in a queue, and the page notices were
    asked for.
    """

    conversation_id: int
    refused: str | None = None
    summary: views.Summary | None = None
    tell: str = operations.TELL_NOTHING
    queued: bool = False
    later: _Later | None = field(default=None, repr=False, compare=False)

    @property
    def done(self) -> bool:
        return self.refused is None


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _id(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int")
    return value


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def put_in_queue(before: dict[str, Any] | None, after: dict[str, Any] | None) -> bool:
    """Whether it is in a queue after and was not in that one, from that moment, before."""
    if before is None or after is None or after["queued_at"] is None:
        return False
    return after["queued_at"] != before["queued_at"] or after["group_id"] != before["group_id"]


# -- the five ----------------------------------------------------------------------------------------


def claim(viewer: views.Viewer, conversation_id: int, *, now: datetime) -> Action:
    """The viewer takes a conversation that is no one's (6.3 认领、主动接手)."""
    return _act(
        viewer,
        conversation_id,
        now,
        "claim the conversation",
        lambda engine, **ids: operations.claim(engine, **ids),
    )


def transfer(viewer: views.Viewer, conversation_id: int, *, target_id: int, now: datetime) -> Action:
    """The viewer, who has it or is a supervisor, gives it to the colleague `target_id` (6.3 转给同事)."""
    _id(target_id, "the colleague")
    return _act(
        viewer,
        conversation_id,
        now,
        "transfer the conversation",
        lambda engine, **ids: operations.transfer(engine, target_id=target_id, **ids),
    )


def transfer_to_group(viewer: views.Viewer, conversation_id: int, *, group_id: int, now: datetime) -> Action:
    """The viewer, who has it or is a supervisor, puts it in the group `group_id`'s queue (6.3 转给组)."""
    _id(group_id, "the group")
    return _act(
        viewer,
        conversation_id,
        now,
        "transfer the conversation to the group",
        lambda engine, **ids: operations.transfer_to_group(engine, group_id=group_id, **ids),
    )


def assign(viewer: views.Viewer, conversation_id: int, *, target_id: int, now: datetime) -> Action:
    """The viewer, a supervisor, gives it to the colleague `target_id` (6.3 主管指定)."""
    _id(target_id, "the colleague")
    return _act(
        viewer,
        conversation_id,
        now,
        "assign the conversation",
        lambda engine, **ids: operations.assign(engine, target_id=target_id, **ids),
    )


def handback(viewer: views.Viewer, conversation_id: int, *, now: datetime) -> Action:
    """The viewer, who has it or is a supervisor, gives it back to the AI (6.3 交还)."""
    return _act(
        viewer,
        conversation_id,
        now,
        "hand the conversation back",
        lambda engine, **ids: operations.handback(engine, **ids),
    )


def _act(
    viewer: views.Viewer,
    conversation_id: int,
    now: datetime,
    what: str,
    operate: Callable[..., operations.Result],
) -> Action:
    viewer = views.check_viewer(viewer)
    _id(conversation_id, "the conversation")
    now = _moment(now)

    if views.one(viewer, conversation_id, now=now) is None:
        return Action(conversation_id, refused=CONVERSATION_NOT_FOUND)

    try:
        engine = tenancy_db.runtime_engine()
        result = operate(
            engine, tenant_id=viewer.tenant_id, conversation_id=conversation_id, actor_id=viewer.account_id, now=now
        )
    except tenancy_db.InstanceError:
        raise ActionUnavailable(f"cannot {what} (InstanceError, MySQL error None)") from None
    except operations.SwitchKeptTurning:
        raise ActionUnavailable(f"cannot {what} (SwitchKeptTurning, MySQL error None)") from None
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise ActionUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})") from None

    if not result.done:
        return Action(conversation_id, refused=result.refused, summary=_summary(viewer, conversation_id, now, what))

    if result.linked:
        # Committed, and before the answer: it is only queued, nothing is sent.
        channel_id = (result.after or {}).get("channel_id")
        crm_copy.handover_changed(channel_id, result.before, result.after, at=now)

    queued = put_in_queue(result.before, result.after)
    claims = followup.notify(engine, tenant_id=viewer.tenant_id, now=now, queued_ids=(conversation_id,)) if queued else ()
    line = _LINES.get(result.tell)
    after = result.after or {}
    later = _Later(
        engine=engine,
        channel_id=after.get("channel_id") if line is not None else None,
        customer_ref=after.get("customer_ref") if line is not None else None,
        line=line,
        claims=tuple(claims),
    )
    return Action(
        conversation_id,
        summary=_summary(viewer, conversation_id, now, what),
        tell=result.tell,
        queued=queued,
        later=later,
    )


def _summary(viewer: views.Viewer, conversation_id: int, now: datetime, what: str) -> views.Summary | None:
    """The conversation as it is now; None, and a line in the log, when it cannot be read."""
    try:
        return views.one(viewer, conversation_id, now=now)
    except Exception as error:  # the operation is settled; only who has it now is missing
        logger.warning(
            "the summary of conversation %s cannot be read after the attempt to %s (%s)",
            conversation_id,
            what,
            type(error).__name__,
        )
        return None


# -- after the answer --------------------------------------------------------------------------------


def finish(action: Action) -> None:
    """After the answer: tell the customer the line the operation gave, then send the reminders claimed.

    Raises nothing; one failing does not stop the other, and each is a line
    in the log with the conversation's id and the error's type.
    """
    later = getattr(action, "later", None)
    if not isinstance(later, _Later):
        return
    conversation_id = getattr(action, "conversation_id", None)
    if later.line is not None:
        try:
            telling.tell(later.channel_id, later.customer_ref, later.line)
        except Exception as error:  # the operation is committed; the customer's line is not worth more
            logger.warning(
                "telling the customer of conversation %s after an operation failed (%s)",
                conversation_id,
                type(error).__name__,
            )
    if later.claims:
        try:
            followup.remind(later.engine, later.claims)
        except Exception as error:  # the page notices are there
            logger.warning(
                "reminding the supervisors of conversation %s after an operation failed (%s)",
                conversation_id,
                type(error).__name__,
            )
