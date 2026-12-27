"""When the model cannot be called, on WhatsApp: twice in a row, or stopped, a person takes over (DESIGN_AI_INTERFACE.md 4.2, 4.3).

The mark is the record's `ai_failed_in`: the conversation whose last call
failed. A call the interface answered -- refused, cut off, no text, a tool
loop with nothing to show -- clears it (`answered`); one that failed sets it
(`needs_a_person`). A failure in the conversation already marked, or the
interface saying the AI is stopped, hands the conversation over through the
handover tool's own way (`human.hand_over`), and the customer is told
`HANDED_LINE` (`line`). Off (`ai_client.enabled`), nothing is marked, nothing
handed over and nothing said differently.

A record with no conversation id is not counted, nor handed over even when
stopped. Nothing logged here names
the customer or quotes them.
"""
from __future__ import annotations

import logging

from app.services import ai_client
from app.services.language import Localized
from app.services.user_store import UserProfile, user_store
from app.tenancy import resolve

logger = logging.getLogger(__name__)

HANDED_LINE = Localized(
    zh="抱歉，我暂时没法继续处理。已为您转给同事，同事会在这里跟进确认。",
    en="Sorry, I can't continue on my end right now. I've passed this to a colleague, who will follow up with you here.",
    ms=(
        "Maaf, saya tidak dapat teruskan buat masa ini. Saya telah serahkan kepada rakan sekerja saya, "
        "yang akan membuat susulan dengan anda di sini."
    ),
)

# What the colleague picking it up is told.
BLOCKED_REASON = "The AI service has been stopped (AI_SERVICE_BLOCKED), so the bot cannot answer this customer."
FAILED_REASON = "The AI failed twice in a row in this conversation, so the bot cannot answer this customer."


def answered(profile: UserProfile | None) -> None:
    """The interface answered: the mark goes."""
    if profile is not None and profile.ai_failed_in is not None:
        profile.ai_failed_in = None


def down(profile: UserProfile | None) -> bool:
    """Whether the last call in this very conversation failed. False when off."""
    return (
        ai_client.enabled()
        and profile is not None
        and bool(profile.conversation_id)
        and profile.ai_failed_in == profile.conversation_id
    )


def needs_a_person(profile: UserProfile | None, error: BaseException) -> bool:
    """Mark this failure; whether it is one to hand over for: stopped, or the second in a row.

    False when off, and with no record or no conversation on it: that is not a
    WhatsApp conversation (the webhook gives every one an id before the model
    is asked), and there is none to hand over.
    """
    if not ai_client.enabled() or profile is None or not profile.conversation_id:
        return False
    again = down(profile)
    profile.ai_failed_in = profile.conversation_id
    return ai_client.blocked(error) or again


def line(profile: UserProfile | None, error: BaseException) -> Localized | None:
    """`HANDED_LINE` when this failure handed the conversation over, or this turn's model had; else None. None when off.

    On a channel that does not assign, the record is read again first: a
    person has it by now, or it is another bot's or conversation (`menu`
    meanwhile), and nothing is handed over -- the webhook's own check drops
    the turn. Unless this turn's model asked for a person itself.
    """
    if not ai_client.enabled():
        return None
    # Imported here: at the top, either one is an import cycle.
    from app.services import handover
    from app.tools import human

    needed = needs_a_person(profile, error)
    if handover.begun_this_turn(profile):
        return HANDED_LINE
    if not needed or profile is None:
        return None
    channel = resolve.turn_channel()
    assigns = channel is not None and channel.assignment_enabled
    if not assigns and _not_the_bots(profile, handover):
        logger.info("the AI failed in a conversation that is not the bot's by now; not handed over")
        return None
    stopped = ai_client.blocked(error)
    if human.hand_over(profile, BLOCKED_REASON if stopped else FAILED_REASON) != human.HANDED_OVER:
        logger.warning("the AI %s and the conversation could not be handed over", "is stopped" if stopped else "failed again")
        return None
    logger.info("the AI %s; the conversation handed over", "is stopped" if stopped else "failed twice in a row")
    return HANDED_LINE


def _not_the_bots(profile: UserProfile, handover) -> bool:
    """Whether the record as on file now has a person on it, or another bot or conversation than `profile`."""
    on_file = user_store.get(profile.key_id)
    if handover.active(on_file if on_file is not None else profile):
        return True
    if on_file is None:
        return False
    return on_file.bot_id != profile.bot_id or bool(
        on_file.conversation_id and on_file.conversation_id != profile.conversation_id
    )
