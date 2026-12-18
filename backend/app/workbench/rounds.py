"""A round of a conversation on a channel that assigns, as rules that touch no database (CHAT-TASK-048).

DESIGN_WORKBENCH.md 0.4 sections 5.8, 5.9 and 6.1 to 6.3, the rule half of
W-06: starting a round when the customer asks for a person, claiming and
taking over, transferring to a colleague and a supervisor's assignment,
transferring to a group, a reply sent, the customer asking for a person in a
round they did not start, an echo from the phone and `#hold`, taking a
conversation back, and ending a round (handing back is ending, checked first).

Each function takes the conversation's row (both halves), whoever acts, the
colleague or group it goes to, the tenant's times and the caller's moment,
and returns an `Outcome`: the row as it should be, the `assignment_event`
records to write in order, whether `assignment.assign` is to choose next,
and what the customer is told once it is committed. A precondition that does
not hold is answered with one of the fixed reasons below, and then nothing
changes: the row given, no record. The caller has checked that the channel
assigns; the transaction, the locks, `updated_at` and each record's
`tenant_id`, conversation and `created_at` (the same moment) are the
caller's (CHAT-TASK-049 to 051).

Whether a round is in progress is not the expiry alone. A round waiting for
its group, queued, or waiting for its first reply goes on past `expires_at`
(7.3: the idle expiry gives way to the other three timers); only a round with
none of the three and its expiry passed is over. One a day in the queue, or
past its grouping time, that the loop has not handled yet is still going on:
a colleague claiming it or the customer writing now is done as usual, and
whoever has the lock first wins. So conversations/rules.py's `in_progress`
cannot be used here; the top half is written as its request, act, hold and
end write it, moments only moving later, and that file is unchanged.

A round over and not yet ended by the loop is ended first, by every function
but taking back, handing back, ending and a reply sent: reason `idle_expired`,
`actor_kind` `system`, the round's last replier kept as `last_agent_id`. The
function then goes on from the ended row, so the old assignment counts for
nothing; when the precondition then holds both steps' changes and records
are given together, and when it does not, neither is.

A round going on with no `round_origin` began before the channel assigned
(D-23): everything but a reply sent, an echo or `#hold`, and ending it is
refused, and those three change only the top half, ending alone recording.
Claiming and handing it back are done on the top half alone by
app.workbench.operations, as on a channel that does not assign (section 8,
W-13). One over already is ended first as above, and is no such round.

The records (5.9 gives the values; how they are laid out is this):

- Every new round (the customer asking, a takeover, a transfer or
  assignment or transfer to a group with no round, an echo, `#hold`) is
  `round_started` first, then the operation's own record. The customer's and
  an echo's are `system`, `#hold`'s `admin_number`, the rest the operator's.
- Claiming is `assigned`: reason `takeover` with no round going on (an
  expired one included), `claim` with one going on that is no one's.
- A transfer or assignment from a colleague is `transferred`; to one who had
  none, `assigned`, no reason. To a group is `transferred` with the groups
  either side, and `from_account_id` when someone had it.
- A round's origin turned from `staff` to `customer` is an `origin_changed`
  of its own.
- An echo is `phone_reply` (`system`), `#hold` the same kind
  (`admin_number`).
- Taking back is `reclaimed`, reason and `actor_kind` the caller's; a group
  set to the default for it is a `group_set` (`default_group`, `auto`); a
  round not the customer's is then ended, `round_ended` with the same reason.
  An expired row taken back is ended alone, its one record.
- Ending is `round_ended`, reason and operator the caller's, from whoever
  had it.
- A reply sent records nothing: 5.9 has no kind for it, `chat_messages`
  keeps who replied, and the assignment has not changed.

Moments are naive datetimes in the container's local time, cut to the
millisecond as DATETIME(3) keeps them; no clock is read here.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

AI = "ai"
REQUESTED = "requested"
HUMAN = "human"
# round_origin.
CUSTOMER = "customer"
STAFF = "staff"
# workbench_account.role, and the operator's actor_kind.
AGENT = "agent"
SUPERVISOR = "supervisor"
ROLES = (AGENT, SUPERVISOR)
# ck_assignment_event_actor_kind, spelt here rather than taken from the
# models, which import the database.
AUTO = "auto"
TIMEOUT = "timeout"
ADMIN_NUMBER = "admin_number"
SYSTEM = "system"
ACTOR_KINDS = (AGENT, SUPERVISOR, AUTO, TIMEOUT, ADMIN_NUMBER, SYSTEM)
# Who started a round, as `via` records it.
VIA_CUSTOMER = "customer"
VIA_TOOL = "tool"
VIA_PHONE = "phone_app"
VIA_WORKBENCH = "workbench"
VIA_ADMIN = "admin"
VIAS = (VIA_CUSTOMER, VIA_TOOL, VIA_PHONE, "crm", VIA_WORKBENCH, "console", VIA_ADMIN)
# How long `#hold` keeps a conversation with the colleagues, at the least.
HOLD_DURATION = timedelta(days=30)

# assignment_event.kind, those written here.
ROUND_STARTED = "round_started"
GROUP_SET = "group_set"
ASSIGNED = "assigned"
TRANSFERRED = "transferred"
RECLAIMED = "reclaimed"
PHONE_REPLY = "phone_reply"
ORIGIN_CHANGED = "origin_changed"
ROUND_ENDED = "round_ended"
# assignment_event.reason, those written here.
DEFAULT_GROUP = "default_group"
CLAIM = "claim"
TAKEOVER = "takeover"
HANDBACK = "handback"
IDLE_EXPIRED = "idle_expired"

# What the customer is told once it is committed (section 11).
TELL_NOTHING = "nothing"
# 「分到了同事」: claimed or assigned while waiting for the group (D-26).
TELL_ASSIGNED = "assigned"
# As the choice that follows came out: assigned, or queued.
TELL_BY_CHOICE = "by_choice"

# Why nothing was done.
NOT_ASSIGNING = "not_assigning"  # a round going on that began before the channel assigned (D-23)
ROUND_IN_PROGRESS = "round_in_progress"
NO_ROUND = "no_round"
ALREADY_ASSIGNED = "already_assigned"
NOT_HOLDER = "not_holder"  # neither the colleague who has it nor a supervisor
SUPERVISOR_ONLY = "supervisor_only"
TARGET_DISABLED = "target_disabled"
TARGET_EXPIRED = "target_expired"
TARGET_IS_ASSIGNEE = "target_is_assignee"
ALREADY_IN_GROUP = "already_in_group"
NOT_STAFF_ROUND = "not_staff_round"
NO_ASSIGNEE = "no_assignee"
ROUND_OVER = "round_over"  # a reply sent after its round ended or another began
REASONS = (
    NOT_ASSIGNING,
    ROUND_IN_PROGRESS,
    NO_ROUND,
    ALREADY_ASSIGNED,
    NOT_HOLDER,
    SUPERVISOR_ONLY,
    TARGET_DISABLED,
    TARGET_EXPIRED,
    TARGET_IS_ASSIGNEE,
    ALREADY_IN_GROUP,
    NOT_STAFF_ROUND,
    NO_ASSIGNEE,
    ROUND_OVER,
)


@dataclass(frozen=True)
class Conversation:
    """A `customer_conversation` row as the rules see it: the top half, then the bottom.

    The defaults are a conversation with no row yet.
    """

    state: str = AI
    via: str | None = None
    since: datetime | None = None
    last_human_at: datetime | None = None
    expires_at: datetime | None = None
    hold: bool = False
    round_no: int = 0
    round_origin: str | None = None
    group_id: int | None = None
    grouping_due_at: datetime | None = None
    menu_options: tuple[int, ...] | None = None
    queued_at: datetime | None = None
    assignee_id: int | None = None
    assigned_at: datetime | None = None
    reply_due_at: datetime | None = None
    phone_touched: bool = False
    round_last_replier_id: int | None = None
    last_agent_id: int | None = None


@dataclass(frozen=True)
class Account:
    """A colleague as the rules see them: who acts, or whom a conversation goes to."""

    id: int
    role: str
    disabled_at: datetime | None = None
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.role not in ROLES:
            raise ValueError(f"the role must be one of {', '.join(ROLES)}, not {self.role!r}")


@dataclass(frozen=True)
class Settings:
    """The times a round is written with, in seconds.

    `idle_seconds` is the handover's (settings.handover_idle_seconds), the
    other two the tenant's assignment_settings.
    """

    idle_seconds: float
    reply_timeout_seconds: float
    menu_wait_seconds: float


@dataclass(frozen=True)
class Event:
    """One `assignment_event` to write; the caller adds the tenant, the conversation and `created_at`."""

    kind: str
    round_no: int
    actor_kind: str
    actor_account_id: int | None = None
    from_account_id: int | None = None
    to_account_id: int | None = None
    from_group_id: int | None = None
    to_group_id: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class Outcome:
    """What an operation comes to.

    `choose`: call `assignment.assign` next, in the same transaction; with
    `queued_at` set on the row, as just queued (`just_queued=True`). `tell`:
    one of the `TELL_` values. `refused`: one of `REASONS`, and then `row` is
    the row given and `events` empty.
    """

    row: Conversation
    events: tuple[Event, ...] = field(default=())
    choose: bool = False
    tell: str = TELL_NOTHING
    refused: str | None = None


# -- helpers ------------------------------------------------------------------------------


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _seconds(value: float, name: str) -> timedelta:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError(f"{name} must be a number of seconds above 0, not {value!r}")
    return timedelta(seconds=value)


def _actor_kind(actor_kind: str) -> str:
    if actor_kind not in ACTOR_KINDS:
        raise ValueError(f"the actor kind must be one of {', '.join(ACTOR_KINDS)}, not {actor_kind!r}")
    return actor_kind


def _refuse(row: Conversation, reason: str) -> Outcome:
    return Outcome(row, refused=reason)


def in_progress(row: Conversation, now: datetime) -> bool:
    """Whether a round is going on at `now`.

    Not with the AI, and waiting for its group, queued, waiting for its first
    reply, or else not yet past `expires_at`.
    """
    if row.state == AI:
        return False
    if row.grouping_due_at is not None or row.queued_at is not None or row.reply_due_at is not None:
        return True
    return row.expires_at > now


def lapsed(row: Conversation, now: datetime) -> bool:
    """Whether the row has a round that is over and that nobody has ended yet."""
    return row.state != AI and not in_progress(row, now)


def _end(row: Conversation, actor_kind: str, actor_account_id: int | None, reason: str | None) -> Outcome:
    """The round ends: the AI's again, the bottom half empty but the colleague before (6.3 结束一轮)."""
    last_agent = row.last_agent_id if row.round_last_replier_id is None else row.round_last_replier_id
    ended = Conversation(round_no=row.round_no, last_agent_id=last_agent)
    event = Event(
        ROUND_ENDED,
        row.round_no,
        actor_kind,
        actor_account_id,
        from_account_id=row.assignee_id,
        reason=reason,
    )
    return Outcome(ended, (event,))


def _settle(row: Conversation, now: datetime) -> tuple[Conversation, tuple[Event, ...]]:
    """The row to go on from: one over and not yet ended is ended first, with its record."""
    if lapsed(row, now):
        ended = _end(row, SYSTEM, None, IDLE_EXPIRED)
        return ended.row, ended.events
    return row, ()


def _unassigned_round(row: Conversation) -> bool:
    """A round going on that began before the channel assigned (D-23); `row` is settled."""
    return row.state != AI and row.round_origin is None


def _holds(row: Conversation, actor: Account) -> bool:
    """The colleague who has it, or a supervisor."""
    return actor.role == SUPERVISOR or actor.id == row.assignee_id


def _start(row: Conversation, now: datetime, *, state: str, via: str, idle: timedelta, origin: str) -> Conversation:
    """A new round on a row with none: the top half written afresh, the colleague before kept."""
    return Conversation(
        state=state,
        via=via,
        since=now,
        last_human_at=now if state == HUMAN else None,
        expires_at=now + idle,
        round_no=row.round_no + 1,
        round_origin=origin,
        last_agent_id=row.last_agent_id,
    )


def _act(row: Conversation, now: datetime, idle: timedelta) -> Conversation:
    """A colleague acted in the round going on: the idle time from their latest action, nothing moving back."""
    last = max(moment for moment in (row.last_human_at, row.since, now) if moment is not None)
    expires = last + idle
    if row.hold:
        expires = max(expires, row.expires_at)
    return replace(row, state=HUMAN, last_human_at=last, expires_at=expires)


def _staff_round(row: Conversation, now: datetime, actor: Account, settings: Settings) -> tuple[Conversation, Event]:
    """A round started by a colleague taking it, or a supervisor assigning it, from the AI."""
    started = _start(
        row, now, state=HUMAN, via=VIA_WORKBENCH, idle=_seconds(settings.idle_seconds, "idle_seconds"), origin=STAFF
    )
    return started, Event(ROUND_STARTED, started.round_no, actor.role, actor.id)


def _hand_to(row: Conversation, account_id: int, now: datetime, settings: Settings) -> Conversation:
    """`account_id` has it from `now`, timed for the first reply unless a phone replied this round."""
    timeout = _seconds(settings.reply_timeout_seconds, "reply_timeout_seconds")
    return replace(
        row,
        assignee_id=account_id,
        assigned_at=now,
        reply_due_at=None if row.phone_touched else now + timeout,
        grouping_due_at=None,
        menu_options=None,
        queued_at=None,
    )


def _target_refusal(target: Account, row: Conversation, now: datetime) -> str | None:
    if target.disabled_at is not None:
        return TARGET_DISABLED
    if target.expires_at is not None and target.expires_at <= now:
        return TARGET_EXPIRED
    if target.id == row.assignee_id:
        return TARGET_IS_ASSIGNEE
    return None


# -- the operations -----------------------------------------------------------------------


def start_round(
    row: Conversation,
    now: datetime,
    settings: Settings,
    *,
    via: str = VIA_CUSTOMER,
    default_group_id: int | None = None,
) -> Outcome:
    """The customer, or the tool for them, asks for a person with no round going on (6.3 开始一轮).

    `default_group_id` is given when the tenant has no categories: the round
    goes to it at once (`group_set`, `default_group`, `auto`), and
    `grouping_due_at` is `now` as `assignment.assign` wants a row waiting for
    its group, which it clears; it is to choose, and the customer is told as
    that comes out. Not given: the round waits for its group until the menu
    wait is up, and the categories are judged after the commit.
    """
    now = _moment(now)
    if via not in (VIA_CUSTOMER, VIA_TOOL):
        raise ValueError(f"a round the customer asks for is via {VIA_CUSTOMER} or {VIA_TOOL}, not {via!r}")
    settled, events = _settle(row, now)
    if settled.state != AI:
        return _refuse(row, ROUND_IN_PROGRESS)
    idle = _seconds(settings.idle_seconds, "idle_seconds")
    started = _start(settled, now, state=REQUESTED, via=via, idle=idle, origin=CUSTOMER)
    events += (Event(ROUND_STARTED, started.round_no, SYSTEM),)
    if default_group_id is None:
        wait = _seconds(settings.menu_wait_seconds, "menu_wait_seconds")
        return Outcome(replace(started, grouping_due_at=now + wait), events)
    started = replace(started, group_id=default_group_id, grouping_due_at=now)
    events += (Event(GROUP_SET, started.round_no, AUTO, to_group_id=default_group_id, reason=DEFAULT_GROUP),)
    return Outcome(started, events, choose=True, tell=TELL_BY_CHOICE)


def claim(row: Conversation, now: datetime, actor: Account, settings: Settings, *, by_reply: bool = False) -> Outcome:
    """`actor` takes a conversation that is no one's (6.3 认领、主动接手).

    With no round going on, one starts with them (`staff`, `human`). The
    group stays as it is; the state of a round going on too (D-6). Claimed
    while waiting for its group, the customer is told it went to a colleague
    (D-26) -- unless `by_reply`, a reply claiming it on the way, which
    follows at once.
    """
    now = _moment(now)
    settled, events = _settle(row, now)
    if _unassigned_round(settled):
        return _refuse(row, NOT_ASSIGNING)
    if settled.assignee_id is not None:
        return _refuse(row, ALREADY_ASSIGNED)
    waiting = settled.grouping_due_at is not None
    if settled.state == AI:
        base, started = _staff_round(settled, now, actor, settings)
        events += (started,)
        reason = TAKEOVER
    else:
        base, reason = settled, CLAIM
    claimed = _hand_to(base, actor.id, now, settings)
    events += (Event(ASSIGNED, claimed.round_no, actor.role, actor.id, to_account_id=actor.id, reason=reason),)
    tell = TELL_ASSIGNED if waiting and not by_reply else TELL_NOTHING
    return Outcome(claimed, events, tell=tell)


def _to_colleague(
    row: Conversation, now: datetime, actor: Account, target: Account, settings: Settings, *, supervisor_only: bool
) -> Outcome:
    now = _moment(now)
    settled, events = _settle(row, now)
    if _unassigned_round(settled):
        return _refuse(row, NOT_ASSIGNING)
    if supervisor_only:
        if actor.role != SUPERVISOR:
            return _refuse(row, SUPERVISOR_ONLY)
    elif not _holds(settled, actor):
        return _refuse(row, NOT_HOLDER)
    refusal = _target_refusal(target, settled, now)
    if refusal is not None:
        return _refuse(row, refusal)
    waiting = settled.grouping_due_at is not None
    previous = settled.assignee_id
    if settled.state == AI:
        base, started = _staff_round(settled, now, actor, settings)
        events += (started,)
    else:
        base = settled
    moved = _hand_to(base, target.id, now, settings)
    if previous is None:
        events += (Event(ASSIGNED, moved.round_no, actor.role, actor.id, to_account_id=target.id),)
    else:
        events += (
            Event(TRANSFERRED, moved.round_no, actor.role, actor.id, from_account_id=previous, to_account_id=target.id),
        )
        # Someone judged it needs a person (R-9.15).
        if moved.round_origin == STAFF and not moved.phone_touched:
            moved = replace(moved, round_origin=CUSTOMER)
            events += (Event(ORIGIN_CHANGED, moved.round_no, actor.role, actor.id),)
    return Outcome(moved, events, tell=TELL_ASSIGNED if waiting else TELL_NOTHING)


def transfer(row: Conversation, now: datetime, actor: Account, target: Account, settings: Settings) -> Outcome:
    """The colleague who has it, or a supervisor, gives it to `target` (6.3 转给同事).

    `target` is the tenant's -- the caller's to check -- enabled, not expired
    and not the one who has it now; away is allowed (R-9.13).
    """
    return _to_colleague(row, now, actor, target, settings, supervisor_only=False)


def assign(row: Conversation, now: datetime, actor: Account, target: Account, settings: Settings) -> Outcome:
    """A supervisor gives it to `target`, whatever it is doing (6.3 主管指定, R-9.13); `target` as for `transfer`."""
    return _to_colleague(row, now, actor, target, settings, supervisor_only=True)


def transfer_to_group(row: Conversation, now: datetime, actor: Account, group_id: int, settings: Settings) -> Outcome:
    """The colleague who has it, or a supervisor, puts it in `group_id`'s queue (6.3 转给组).

    With no round going on, one starts that the customer is taken to have
    asked for (`requested`). Queued from `now` -- a new group is a new wait --
    and to choose next; one a phone replied to this round is left with no one
    instead. Refused for a conversation in that group already and no one's,
    which would only restart its wait. Put there while waiting for its
    group, the customer is told as the choice comes out.
    """
    now = _moment(now)
    settled, events = _settle(row, now)
    if _unassigned_round(settled):
        return _refuse(row, NOT_ASSIGNING)
    if not _holds(settled, actor):
        return _refuse(row, NOT_HOLDER)
    if settled.state != AI and settled.group_id == group_id and settled.assignee_id is None:
        return _refuse(row, ALREADY_IN_GROUP)
    waiting = settled.grouping_due_at is not None
    if settled.state == AI:
        idle = _seconds(settings.idle_seconds, "idle_seconds")
        base = _start(settled, now, state=REQUESTED, via=VIA_WORKBENCH, idle=idle, origin=CUSTOMER)
        events += (Event(ROUND_STARTED, base.round_no, actor.role, actor.id),)
    else:
        base = settled
    moved = replace(
        base,
        group_id=group_id,
        assignee_id=None,
        assigned_at=None,
        reply_due_at=None,
        grouping_due_at=None,
        menu_options=None,
        queued_at=None if base.phone_touched else now,
    )
    events += (
        Event(
            TRANSFERRED,
            moved.round_no,
            actor.role,
            actor.id,
            from_account_id=settled.assignee_id,
            from_group_id=settled.group_id,
            to_group_id=group_id,
        ),
    )
    if moved.round_origin == STAFF and not moved.phone_touched:
        moved = replace(moved, round_origin=CUSTOMER)
        events += (Event(ORIGIN_CHANGED, moved.round_no, actor.role, actor.id),)
    return Outcome(
        moved, events, choose=not moved.phone_touched, tell=TELL_BY_CHOICE if waiting else TELL_NOTHING
    )


def reply_sent(
    row: Conversation,
    now: datetime,
    replier: Account,
    settings: Settings,
    *,
    round_no: int,
    assignee_id: int | None,
    assigned_at: datetime | None,
) -> Outcome:
    """A colleague's reply was sent (6.3 回复成功, the second step).

    `round_no`, `assignee_id` and `assigned_at` are the row's as the reply
    was recorded (`agent_outbound.round_no`, and the assignment then). Only
    the same round, still going on, is changed: `human`, the colleague's
    action, and on an assigned round the last replier. The wait for the first
    reply ends when the one who has it now replied, or a supervisor while
    the assignment is exactly as it was recorded -- the same, not later or
    earlier, since both moments were taken before waiting for the lock: one
    taken back and given to someone else meanwhile keeps that one's timer.
    A round over, or another round, is `ROUND_OVER` and unchanged; that is
    not an error -- the message is in the record all the same (the caller's).
    No assignment record is written.
    """
    now = _moment(now)
    if not in_progress(row, now) or row.round_no != round_no:
        return _refuse(row, ROUND_OVER)
    replied = _act(row, now, _seconds(settings.idle_seconds, "idle_seconds"))
    if row.round_origin is None:
        return Outcome(replied)
    replied = replace(replied, round_last_replier_id=replier.id)
    unchanged = (row.assignee_id, row.assigned_at) == (assignee_id, assigned_at)
    if replier.id == row.assignee_id or (replier.role == SUPERVISOR and unchanged):
        replied = replace(replied, reply_due_at=None)
    return Outcome(replied)


def customer_asks(row: Conversation, now: datetime) -> Outcome:
    """The customer asks for a person in a round they did not start (6.3 顾客在接手中明说要人工, R-9.15).

    Only a `staff` round no phone replied to, which then has a colleague: it
    becomes the customer's. No menu, nothing told.
    """
    now = _moment(now)
    settled, events = _settle(row, now)
    if settled.state == AI:
        return _refuse(row, NO_ROUND)
    if _unassigned_round(settled):
        return _refuse(row, NOT_ASSIGNING)
    if settled.round_origin != STAFF or settled.phone_touched or settled.assignee_id is None:
        return _refuse(row, NOT_STAFF_ROUND)
    changed = replace(settled, round_origin=CUSTOMER)
    return Outcome(changed, events + (Event(ORIGIN_CHANGED, changed.round_no, SYSTEM),))


def _from_phone(row: Conversation, now: datetime, settings: Settings, *, via: str, actor_kind: str, hold: bool) -> Outcome:
    now = _moment(now)
    if via not in VIAS:
        raise ValueError(f"via must be one of {', '.join(VIAS)}, not {via!r}")
    idle = _seconds(settings.idle_seconds, "idle_seconds")
    settled, events = _settle(row, now)
    if settled.state == AI:
        top = _start(settled, now, state=HUMAN, via=via, idle=idle, origin=STAFF)
        events += (Event(ROUND_STARTED, top.round_no, actor_kind),)
    else:
        top = _act(settled, now, idle)
    if hold:
        longest = [now + HOLD_DURATION, now + idle, top.expires_at]
        if settled.state != AI:
            longest.append(settled.expires_at)
        top = replace(top, hold=True, expires_at=max(longest))
    if top.round_origin is None:
        # A round from before the channel assigned (D-23): the top half only.
        return Outcome(top, events)
    touched = replace(
        top, phone_touched=True, reply_due_at=None, queued_at=None, grouping_due_at=None, menu_options=None
    )
    return Outcome(touched, events + (Event(PHONE_REPLY, touched.round_no, actor_kind),))


def phone_reply(row: Conversation, now: datetime, settings: Settings, *, via: str = VIA_PHONE) -> Outcome:
    """An echo of a reply from the phone app (6.3 手机回音, R-9.29).

    The colleagues have it; whoever has it keeps it, but its timer, the
    queue and the wait for a group are gone, and nothing is chosen for it
    again this round. With no round going on, one starts (`staff`).
    """
    return _from_phone(row, now, settings, via=via, actor_kind=SYSTEM, hold=False)


def hold_command(row: Conversation, now: datetime, settings: Settings, *, via: str = VIA_ADMIN) -> Outcome:
    """`#hold` from a management number: as `phone_reply`, and kept for `HOLD_DURATION` at the least."""
    return _from_phone(row, now, settings, via=via, actor_kind=ADMIN_NUMBER, hold=True)


def reclaim(
    row: Conversation,
    now: datetime,
    *,
    actor_kind: str,
    reason: str | None,
    default_group_id: int | None = None,
    actor_account_id: int | None = None,
) -> Outcome:
    """Take a conversation back from the colleague who has it: on time (W-09), or their account disabled (W-07).

    Whether it is due, and whether it is theirs, are the caller's to check.
    A phone replied to this round: no one's, and left so. The customer's
    round: no one's, in the default group when it had none
    (`default_group_id`, required then), queued from `now` and to choose. A
    round not the customer's: ended. One over and not yet ended: ended
    (`idle_expired`), not queued.
    """
    now = _moment(now)
    actor_kind = _actor_kind(actor_kind)
    previous = row.assignee_id
    if previous is None:
        return _refuse(row, NO_ASSIGNEE)
    if lapsed(row, now):
        return _end(row, SYSTEM, None, IDLE_EXPIRED)
    freed = replace(row, assignee_id=None, assigned_at=None, reply_due_at=None)
    events = (Event(RECLAIMED, row.round_no, actor_kind, actor_account_id, from_account_id=previous, reason=reason),)
    if row.phone_touched:
        return Outcome(freed, events)
    if row.round_origin == CUSTOMER:
        if freed.group_id is None:
            if default_group_id is None:
                raise ValueError("a conversation with no group goes to the default group: give default_group_id")
            freed = replace(freed, group_id=default_group_id)
            events += (Event(GROUP_SET, row.round_no, AUTO, to_group_id=default_group_id, reason=DEFAULT_GROUP),)
        return Outcome(replace(freed, queued_at=now), events, choose=True)
    ended = _end(row, actor_kind, actor_account_id, reason)
    return Outcome(ended.row, events + ended.events)


def end_round(
    row: Conversation, now: datetime, *, actor_kind: str, reason: str | None, actor_account_id: int | None = None
) -> Outcome:
    """End the round, over or not (6.3 结束一轮): the loop's idle expiry, the queue's, `#bot`, `menu`.

    Whoever has it is not checked; handing back is `handback`.
    """
    _moment(now)
    actor_kind = _actor_kind(actor_kind)
    if row.state == AI:
        return _refuse(row, NO_ROUND)
    return _end(row, actor_kind, actor_account_id, reason)


def handback(row: Conversation, now: datetime, actor: Account) -> Outcome:
    """The colleague who has it, or a supervisor, gives it back to the AI: ending the round, `handback`.

    Checked against the assignment on the row as it is, over or not.
    """
    now = _moment(now)
    if row.state == AI:
        return _refuse(row, NO_ROUND)
    if in_progress(row, now) and row.round_origin is None:
        return _refuse(row, NOT_ASSIGNING)
    if not _holds(row, actor):
        return _refuse(row, NOT_HOLDER)
    return _end(row, actor.role, actor.id, HANDBACK)
