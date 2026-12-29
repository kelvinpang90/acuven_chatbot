"""The one tool that is about the conversation rather than about the business.

Every other tool answers a question or writes a record. This one stops the bot
talking: it is the answer to "and when it cannot cope?", which is the last thing
anybody asks before buying. Kept out of `local.py` because that module is the
light-tier bots' stand-in back offices, and this belongs to every bot that has
tools at all.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from anthropic import beta_tool

from app.services import handover
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import local
from app.workbench import intake, rounds

logger = logging.getLogger(__name__)

# -- handing over to a person (task 20) ----------------------------------------

HANDED_OVER = (
    "A colleague has been brought in and will answer from here. Tell the customer "
    "plainly that you are passing them to a colleague who will take it from here, "
    "in one short sentence -- if it is because a system could not be checked, that "
    "sentence says so -- and then stop -- do not attempt the request yourself, "
    "do not promise what the colleague will decide, and do not ask them anything "
    "else. Everything they say from now on goes to that person, not to you."
)
# What the history keeps of that (CHAT-130). Left as it was said, it would tell
# the bot to stop on every later turn, the ones it does answer included: a
# customer waiting in the queue is told to keep asking it things.
HANDED_OVER_EARLIER = (
    "A colleague was asked to take this request, and the customer was told so. "
    "If the customer writes again and you are the one answering, help them as usual."
)
NO_ONE_TO_HAND_TO = (
    "There is nobody to hand this conversation to on this channel, so it stays "
    "with you. Do not tell the customer you are transferring them. Say what you "
    "can and cannot do, and offer to take their details so somebody can call back."
)
# What the history keeps of that: a database that did not answer says it too, and
# it may answer the next time a person is asked for.
NO_ONE_EARLIER = (
    "Nobody could be brought in at that moment, and the conversation stayed with "
    "you. That may have changed: if the customer asks for a person again, try again."
)


# -- on a channel that assigns (CHAT-TASK-069) -----------------------------------
#
# DESIGN_WORKBENCH.md 0.4 section 7.4 「转人工工具」, D-19 and D-27. The webhook
# readies a `Turn` for the message it is answering, on a channel that assigns,
# before the model is asked; that, and not whether there is a customer, is what
# sends the tool this way -- the web chat has a customer too, and runs on the
# demo channel. The tool takes CHAT-TASK-066's first step, committed there and
# then, and leaves the result in the turn for the webhook: the line the
# customer is told is the second step's, once the model has finished speaking,
# in place of the bot's own words.


@dataclass
class Turn:
    """One inbound message's turn on a channel that assigns, as the webhook readied it for the tool.

    `file`: the webhook's merged save of the customer's record, done before
    the first step commits so the message is on file while the model is
    asked; False is another conversation by now (`menu` was sent meanwhile).
    `clock`: the webhook's time function. The tool fills in the rest:
    `told`, what the model was told the first time, the same every time
    after; `answer`, the first step's `Answer` when it began a round or found
    one going on, with the `engine` it ran on and the `reason` given;
    `handover`, the channel turned out not to assign, so the turn is the
    existing handover's from here on; `gone`, another conversation by now,
    found before the first step, so nothing is sent.
    """

    tenant_id: int
    channel_id: int
    customer_ref: str
    clock: Callable[[], datetime]
    file: Callable[[], bool]
    told: str | None = None
    answer: intake.Answer | None = None
    engine: object = None
    reason: str = ""
    handover: bool = False
    gone: bool = False


# The turn the webhook readied; None outside one -- the web chat, the console.
_turn: ContextVar[Turn | None] = ContextVar("human_assigning_turn", default=None)


@contextmanager
def assigning(turn: Turn) -> Iterator[Turn]:
    """Run the block -- the model's turn -- with `turn` readied for the tool; what was set before is back after."""
    token = _turn.set(turn)
    try:
        yield turn
    finally:
        _turn.reset(token)


def _channel_assigns() -> bool:
    """Whether the channel being served assigns, as it was resolved (up to `resolve.CACHE_SECONDS` old)."""
    channel = resolve.turn_channel()
    return channel is not None and channel.assignment_enabled


def _first_step(turn: Turn, customer, reason: str) -> str:
    """The first step of asking for a person for `turn`, its result left in it; what the model is told."""
    if not turn.file():
        # `menu` meanwhile: a conversation that is no longer this one is not handed over.
        turn.gone = True
        logger.info("request_human_help on channel %s: another conversation by now; no round begun",
                    turn.channel_id)
        return NO_ONE_TO_HAND_TO
    try:
        engine = tenancy_db.runtime_engine()
    except tenancy_db.InstanceError as error:
        logger.error("request_human_help on channel %s: no database (%s); no round begun",
                     turn.channel_id, type(error).__name__)
        return NO_ONE_TO_HAND_TO
    answer = intake.ask(
        engine,
        tenant_id=turn.tenant_id,
        channel_id=turn.channel_id,
        customer_ref=turn.customer_ref,
        clock=turn.clock,
        via=rounds.VIA_TOOL,
    )
    logger.info("request_human_help on channel %s: %s", turn.channel_id, answer.outcome)
    if answer.outcome == intake.HANDOVER:
        # Switched off since the channel was read: the existing handover's, as on any other.
        turn.handover = True
        if customer is None or not handover.begin(customer, reason=reason, via=handover.VIA_TOOL):
            return NO_ONE_TO_HAND_TO
        return HANDED_OVER
    if answer.outcome in (intake.STARTED, intake.GOING_ON):
        turn.answer, turn.engine, turn.reason = answer, engine, reason
        return HANDED_OVER
    # A database error, or no default group: the bot says what it can, honestly.
    return NO_ONE_TO_HAND_TO


@beta_tool
def request_human_help(reason: str) -> str:
    """Hand this conversation to a human colleague and stop answering.

    Call this when the customer asks for a person, or when what they want is
    outside what your tools can do and guessing would be worse than waiting --
    a request to change something already dispatched, a complaint that needs a
    decision, a price only a manager can give.

    This is not a soft option and not an apology: once it is called, everything
    the customer writes goes to a person and you say nothing further until that
    person hands the conversation back. So do not call it to get out of a
    question you can answer, and do not call it twice.

    Args:
        reason: Why this needs a person, in one line, for the colleague who is
            about to pick it up cold. What the customer asked for and anything
            you have already established -- they can see the conversation, so
            do not repeat it, tell them what it adds up to.
    """
    customer = local.customer()
    reason = str(reason or "").strip()
    return hand_over(customer, reason)


def hand_over(customer, reason: str) -> str:
    """Hand `customer`'s conversation to a person, as the tool does; what the model would be told.

    The tool's, and `ai_failure`'s when the AI cannot go on (DESIGN_AI_INTERFACE.md
    4.3): one way to a person on a channel that assigns or not, the colleagues'
    reminders with it. `HANDED_OVER` when it was handed over.
    """
    turn = _turn.get()
    if turn is not None:
        # Only the first call of a turn counts; a second is told what the first was.
        if turn.told is None:
            turn.told = _first_step(turn, customer, reason)
        return turn.told
    if customer is None:
        # The web chat, and any other caller with no conversation a person could
        # be dropped into. Better to say so than to let the bot promise a
        # colleague who will never arrive.
        logger.info("request_human_help called with no customer to hand over")
        return NO_ONE_TO_HAND_TO
    if _channel_assigns():
        # The web chat on a channel that assigns: it has nowhere to take the
        # second step, and the assignment is WhatsApp's alone for now (D-24).
        logger.info("request_human_help called outside the webhook on a channel that assigns; no round begun")
        return NO_ONE_TO_HAND_TO
    # The record the router is holding for this turn, not a copy of it: the
    # router saves that object when the turn ends, and a flag set on anything
    # else is a flag that object is about to overwrite. See `handover.begin`.
    if not handover.begin(customer, reason=reason, via=handover.VIA_TOOL):
        return NO_ONE_TO_HAND_TO
    return HANDED_OVER


TOOLS = [request_human_help]
