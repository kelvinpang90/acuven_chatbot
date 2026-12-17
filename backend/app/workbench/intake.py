"""The customer asks for a person, answers the menu, or asks again in the queue, on a channel that assigns (CHAT-TASK-066).

DESIGN_WORKBENCH.md 0.4 sections 7.4, 7.1's step 6, 6.3, 11 and the flow of
W-11: CHAT-TASK-051's operations, 055's grouping, 062's reading, 064's lines
and 061's notices strung together, for the webhook and the handover tool to
call (CHAT-TASK-067 to 069 wire them in). Three functions, each answering
three things in an `Answer`: what the customer is to be sent (`say`: one of
section 11's lines, the category menu, or nothing), whether the bot goes on
to answer the message in hand (`answers`), and the supervisors' WhatsApp
reminders to send this time (`claims`). Nothing is sent here, and the
customer's record is not written.

- `ask`, the first step of asking for a person: CHAT-TASK-051's `request`
  alone, committed then and there (D-27); a round begun is `STARTED`, nothing
  said yet and the bot not answering -- the line is the second step's. A
  round going on is dealt with as it stands: in the queue, the 仍在排队 line,
  and the bot does not answer this message; a round a colleague started is
  the customer's asking in it (`customer_asks`), nothing said; waiting for its
  group, assigned or held, nothing said. (A message once the menu is out is
  given to `answer_menu` first, and does not get here.) A channel that does
  not assign after all -- on in the cache, off in the database -- is
  `HANDOVER`: the existing handover service's, nothing changed.
- `after_asking`, the second step: the first's `Answer`, the customer's latest
  messages and the reason. A round that went straight to a colleague or into
  the queue is told the line of the first step's commit, not read again: one
  taken by a colleague in these seconds is still told it went to the queue,
  on purpose. One waiting for its group is judged (055's `judge_first`): a
  group set is told its line, cannot tell is the menu. Void -- the round no
  longer waiting for its group while the model was asked -- is told nothing,
  and the bot answers as the conversation stands (7.1 step 6: in the queue it
  does). A round ended meanwhile (`menu`, `#bot`) is not answered and not
  begun again: the customer has the menu's reply already, or a colleague just
  ended it on purpose. 7.1 step 6, read word for word, would have the bot
  answer; this differs on purpose. Another round begun meanwhile is answered
  as that round stands. Everything else: the bot does not answer this
  message. Two steps, since the handover tool records first and asks for the
  category only once the model has finished speaking.
- `answer_menu`: the next message once the menu is out -- its text, or the
  row of the list tapped -- to 055's `answer_menu`. A message with no text (an
  image with no caption, a sticker, a form) is passed as none: CHAT-TASK-054
  never asks the model with no message and answers cannot tell, so it goes to
  the default group; nothing else is judged here. Passed to a colleague: their
  line, the message only recorded. In the queue: the queue's line first, then
  the bot answers the message. Void: nothing said, answered as the
  conversation stands. Anything but the menu out is `NOTHING`: not this
  function's, the caller goes on as it would.

After each commit that put the conversation in a queue, CHAT-TASK-061's
`notify` writes the page notices and claims the WhatsApp reminders; those
are not sent here but handed back, for the caller to send after the
customer's line went out, so the customer never waits on them. The first
step's claims are kept by the caller until the second step's line went out.
A notice that fails takes nothing from the answer.

A database error, or a tenant with no default group, is `FAILED`: nothing
said, the bot does not answer, and one line of log -- the tenant, the channel
or the conversation, the error's type; never the customer's number or what
they said. A first step committed and a second that failed is grouped by the
loop on time (`grouping_due_at`); a first step that went straight to a
colleague or the queue and a process stopped before the second tells no one
the line, on purpose -- the conversation is looked after all the same.

The model and the notices are outside the assignment's transactions; the
operations called see to that. The moment is the caller's time function's
(`clock`, naive local datetimes), read afresh for each operation; the model's
time is measured by it too.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.engine import Engine

from app.workbench import answering, customer_texts, followup, grouping, inbound, operations, rounds
from app.workbench.notices_whatsapp import Claim

logger = logging.getLogger(__name__)

# What came of it.
HANDOVER = "handover"  # the channel does not assign: the existing handover service's, nothing changed
STARTED = "started"  # `ask`: a round began; the line is `after_asking`'s
GOING_ON = "going_on"  # `ask`: a round is going on already
ASSIGNED = "assigned"  # the round went to a colleague
QUEUED = "queued"  # the round is in its group's queue
MENU = "menu"  # `after_asking`: cannot tell, the menu to send
VOID = "void"  # the round was no longer what the result was for; nothing changed
NOTHING = "nothing"  # nothing for this function to do
FAILED = "failed"  # a database error, or no default group: nothing said, not answered
OUTCOMES = (HANDOVER, STARTED, GOING_ON, ASSIGNED, QUEUED, MENU, VOID, NOTHING, FAILED)

# What the customer is told: section 11's lines, by name, or the menu.
SAY_ASSIGNED = "assigned"
SAY_QUEUED = "queued"
SAY_STILL_QUEUED = "still_queued"
SAY_MENU = "menu"
LINES = {
    SAY_ASSIGNED: customer_texts.ASSIGNED,
    SAY_QUEUED: customer_texts.QUEUED,
    SAY_STILL_QUEUED: customer_texts.STILL_QUEUED,
}

# The caller's time function: the moment, a naive datetime in the container's local time.
Clock = Callable[[], datetime]


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the time function must give a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _clock(clock: object) -> Clock:
    if not callable(clock):
        raise TypeError("the clock must be a function that gives the time")
    return clock


def _now(clock: Clock) -> datetime:
    return _moment(clock())


# -- the answer ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """What the caller is to do with the message in hand.

    `outcome`: one of `OUTCOMES`. `say`: one of the `SAY_` names, or None for
    nothing; `LINES` has the words, and with `SAY_MENU` the rows are in
    `menu` (`customer_texts.menu_message`). `answers`: whether the bot goes
    on to answer this message. `claims`: the WhatsApp reminders to send
    (`followup.remind`) once the customer's line went out; left out of the
    repr. `conversation_id` and `round_no`: the row's, when there is one.
    `asked`: `ask`'s result from CHAT-TASK-051, for `after_asking`;
    `grouped`: CHAT-TASK-055's. Neither repr holds the customer's number.
    """

    outcome: str
    say: str | None = None
    answers: bool = False
    menu: tuple[grouping.MenuRow, ...] = ()
    claims: tuple[Claim, ...] = field(default=(), repr=False)
    conversation_id: int | None = None
    round_no: int | None = None
    asked: inbound.Result | None = None
    grouped: grouping.Result | None = None


def _failed(what: str, tenant_id: int, where: str, error: Exception) -> Answer:
    logger.error(
        "intake: cannot %s for tenant %s, %s (%s); the customer is told nothing and the bot does not answer",
        what,
        tenant_id,
        where,
        type(error).__name__,
    )
    return Answer(FAILED)


def _notify(engine: Engine, tenant_id: int, conversation_id: int, clock: Clock) -> tuple[Claim, ...]:
    """The page notices of a conversation just queued, and the reminders claimed; never raises."""
    try:
        return tuple(followup.notify(engine, tenant_id=tenant_id, now=_now(clock), queued_ids=(conversation_id,)))
    except Exception as error:  # the assignment is committed; the customer is told all the same
        logger.error(
            "intake: the notices of conversation %s were not written (%s)", conversation_id, type(error).__name__
        )
        return ()


def _answered_as_it_stands(situation: str) -> bool:
    """Whether the bot answers a conversation in `grouping`'s `situation` (6.1)."""
    return situation in (grouping.NO_ROUND, grouping.IN_QUEUE)


def _grouped(
    engine: Engine, grouped: grouping.Result, tenant_id: int, clock: Clock, *, answers_queued: bool, void_answers: bool
) -> Answer:
    """What a group set, a menu, or a void result is to the customer and the bot."""
    common = {"conversation_id": grouped.conversation_id, "round_no": grouped.round_no, "grouped": grouped}
    if grouped.outcome == grouping.ASSIGNED:
        return Answer(ASSIGNED, SAY_ASSIGNED, **common)
    if grouped.outcome == grouping.QUEUED:
        claims = _notify(engine, tenant_id, grouped.conversation_id, clock)
        return Answer(QUEUED, SAY_QUEUED, answers_queued, claims=claims, **common)
    if grouped.outcome == grouping.MENU:
        return Answer(MENU, SAY_MENU, menu=grouped.menu, **common)
    return Answer(VOID, None, void_answers, **common)


# -- the three -------------------------------------------------------------------------------


def ask(
    engine: Engine,
    *,
    tenant_id: int,
    channel_id: int,
    customer_ref: str,
    clock: Clock,
    via: str = rounds.VIA_CUSTOMER,
) -> Answer:
    """The first step of asking for a person, in words (`via` `customer`) or through the tool (`tool`).

    `STARTED`: a round began and is committed; nothing said, not answered,
    and the `Answer` is `after_asking`'s. With the round straight in a
    queue, `claims` are the reminders to keep until the second step's line
    went out. `GOING_ON`: a round is going on -- in the queue,
    `SAY_STILL_QUEUED`; otherwise nothing said. Not answered either way.
    `HANDOVER`: the channel does not assign. `FAILED`: see the module.
    """
    clock = _clock(clock)
    now = _now(clock)
    try:
        asked = inbound.request(
            engine, tenant_id=tenant_id, channel_id=channel_id, customer_ref=customer_ref, now=now, via=via
        )
    except (inbound.InboundUnavailable, inbound.DefaultGroupMissing) as error:
        return _failed("start a round", tenant_id, f"channel {channel_id}", error)
    if not asked.applies:
        return Answer(HANDOVER)
    common = {"conversation_id": asked.conversation_id, "round_no": asked.round_no, "asked": asked}
    if asked.outcome != inbound.ROUND_IN_PROGRESS:
        claims = _notify(engine, tenant_id, asked.conversation_id, clock) if asked.outcome == inbound.QUEUED else ()
        return Answer(STARTED, claims=claims, **common)

    row = operations.rules_row(asked.before)
    if answering.situation(row, now) == answering.QUEUED:
        return Answer(GOING_ON, SAY_STILL_QUEUED, **common)
    if row.round_origin == rounds.STAFF:
        try:
            changed = inbound.customer_asks(
                engine, tenant_id=tenant_id, channel_id=channel_id, customer_ref=customer_ref, now=_now(clock)
            )
        except inbound.InboundUnavailable as error:
            return _failed("give the round to the customer", tenant_id, f"conversation {asked.conversation_id}", error)
        if not changed.applies:
            return Answer(HANDOVER)
    return Answer(GOING_ON, **common)


def after_asking(
    engine: Engine,
    asked: Answer,
    *,
    messages: Sequence[str],
    clock: Clock,
    reason: str | None = None,
    judge: grouping.Judge | None = None,
) -> Answer:
    """The second step: what the customer is told of the round `ask` began.

    `asked`: `ask`'s `Answer`; anything but `STARTED` is `NOTHING`.
    `messages`: the customer's latest, oldest first; `reason`: the handover
    tool's. `judge`: the model, `classify.classify` unless given.

    `ASSIGNED` or `QUEUED`: their line, not answered; `claims` only when the
    round went into the queue here, `ask` having handed back its own. `MENU`:
    the menu, not answered. `VOID`: nothing said, answered as the
    conversation stands -- but not when its round ended meanwhile.
    `FAILED`: see the module.
    """
    clock = _clock(clock)
    started = asked.asked if asked.outcome == STARTED else None
    if started is None:
        return Answer(NOTHING)
    common = {"conversation_id": started.conversation_id, "round_no": started.round_no, "asked": started}
    if started.outcome == inbound.ASSIGNED:
        return Answer(ASSIGNED, SAY_ASSIGNED, **common)
    if started.outcome == inbound.QUEUED:
        return Answer(QUEUED, SAY_QUEUED, **common)

    tenant_id = started.after["tenant_id"]
    try:
        grouped = grouping.judge_first(
            engine,
            tenant_id=tenant_id,
            conversation_id=started.conversation_id,
            round_no=started.round_no,
            messages=messages,
            reason=reason,
            now=_now(clock),
            clock=clock,
            judge=judge,
        )
    except (grouping.GroupingUnavailable, inbound.DefaultGroupMissing) as error:
        return _failed("set the group", tenant_id, f"conversation {started.conversation_id}", error)
    # Its round ended meanwhile and none begun since: no round, and the same round number.
    ended = grouped.situation == grouping.NO_ROUND and grouped.round_no == started.round_no
    void_answers = _answered_as_it_stands(grouped.situation) and not ended
    return _grouped(engine, grouped, tenant_id, clock, answers_queued=False, void_answers=void_answers)


def answer_menu(
    engine: Engine,
    *,
    tenant_id: int,
    channel_id: int,
    customer_ref: str,
    clock: Clock,
    text: str | None = None,
    row_id: str | None = None,
    row_title: str | None = None,
    judge: grouping.Judge | None = None,
) -> Answer:
    """The customer's next message once the menu is out: `text`, or the row `row_id` (`row_title`) tapped.

    `customer_ref` as `user_store.identity` gives it. A message with no text
    is `text` None. `ASSIGNED`: their line, not answered. `QUEUED`: the
    queue's line, then answered. `VOID`: nothing said, answered as the
    conversation stands. `NOTHING`: the menu is not out; `answers` is 6.1's
    as read, and the message the caller's to deal with as it would.
    `HANDOVER`: the channel does not assign after all. `FAILED`: see the
    module.
    """
    clock = _clock(clock)
    reading = answering.read(channel_id, customer_ref, _now(clock), engine=engine)
    if reading.situation == answering.UNREADABLE:
        return Answer(FAILED)  # `read` logged it
    common = {"conversation_id": reading.conversation_id, "round_no": reading.round_no}
    if reading.situation != answering.MENU_OUT:
        return Answer(NOTHING, None, reading.answers, **common)
    try:
        grouped = grouping.answer_menu(
            engine,
            tenant_id=tenant_id,
            conversation_id=reading.conversation_id,
            round_no=reading.round_no,
            now=_now(clock),
            clock=clock,
            text=text,
            row_id=row_id,
            row_title=row_title,
            judge=judge,
        )
    except (grouping.GroupingUnavailable, inbound.DefaultGroupMissing) as error:
        return _failed("set the group from the menu", tenant_id, f"conversation {reading.conversation_id}", error)
    if grouped.outcome == grouping.VOID and grouped.situation == grouping.NOT_ASSIGNING:
        return Answer(HANDOVER, grouped=grouped, **common)
    void_answers = _answered_as_it_stands(grouped.situation)
    return _grouped(engine, grouped, tenant_id, clock, answers_queued=True, void_answers=void_answers)
