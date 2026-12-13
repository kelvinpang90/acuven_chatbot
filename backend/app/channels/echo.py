"""A colleague's reply from the phone on a coexistence number (CHAT-TASK-038).

DESIGN.md section 3, taking over by echo, sections 8.1 and 8.3, and Q-27,
moved from acuven_aichat's app/handover.py and the echo branch of its
callback: what a colleague sends a customer from the WhatsApp Business app
comes back to us as an `smb_message_echoes` echo, the customer's number in
`to`. The webhook hands each echo of a coexistence channel, for a customer the
channel answers and not one of its admin numbers, to `handle`, which runs on
the request's thread pool.

- `#bot`, any case, gives the conversation back to the AI now (`handover.end`).
- Anything else is a colleague's action: the conversation goes to them, `via`
  `phone_app` (`handover.hold`), and what they wrote goes into the customer's
  history, as the model will be replayed it once the AI has it back. An edit
  takes over again without writing a second line; media takes over only.

Every echo, whatever takeover the channel otherwise uses (Q-27). An echo id
seen before, one we sent ourselves (CHAT-TASK-037), and a revoke are skipped --
a revoked message does not undo the takeover or the hand-back it caused.

Whatever fails is raised, so the webhook answers 500 and Meta sends it again;
the id's mark is taken back first so that the retry is not skipped. Nothing
the CRM is told here but what `handover` tells it: the colleague's words are
the CRM link's `phone_reply` (L-T4), not this task's.

No line logged here carries a customer's number, an echo id (which encodes a
number) or what anybody wrote.
"""
from __future__ import annotations

import logging

from app.services import audit, handover
from app.services.user_store import identity, user_store
from app.session_store import session_store
from app.tenancy import resolve

logger = logging.getLogger(__name__)

BOT = "#bot"
# Who started the round, as the row records it (rules.VIAS).
VIA_PHONE_APP = "phone_app"
REASON = "a colleague replied from the WhatsApp Business app"
REVOKE = "revoke"
EDIT = "edit"


class EchoNotHandled(RuntimeError):
    """An echo could not be carried out whole; its reason names nobody."""


def handle(echo: dict, channel: resolve.ResolvedChannel) -> None:
    """Carry out one echo on `channel`, the whole of it a turn there. Raises when it was not."""
    with resolve.serving(channel):
        _handle(echo, channel)


def _handle(echo: dict, channel: resolve.ResolvedChannel) -> None:
    message_id = echo.get("id")
    to = echo.get("to")
    if not isinstance(message_id, str) or not message_id or not isinstance(to, str):
        logger.warning("Skipped an echo on %r with no id or no recipient", channel.phone_number_id)
        return
    try:
        identity(to)
    except ValueError:
        logger.warning("Skipped an echo on %r whose recipient is nobody we can file", channel.phone_number_id)
        return
    if session_store.is_duplicate_message(message_id):
        logger.info("Skipped a repeated echo on %r", channel.phone_number_id)
        return
    try:
        _carry_out(echo, message_id, to, channel)
    except Exception:
        try:
            session_store.forget_message(message_id)
        except Exception as failure:
            # Kept, so Meta's retry is skipped as a repeat: accepted.
            logger.error(
                "Could not take back the mark of a failed echo on %r (%s)",
                channel.phone_number_id,
                type(failure).__name__,
            )
        raise


def _check_online() -> None:
    if user_store.offline():
        raise EchoNotHandled("the customer store is skipping Redis, so what it reads and writes cannot be trusted")


def _carry_out(echo: dict, message_id: str, to: str, channel: resolve.ResolvedChannel) -> None:
    if session_store.was_sent(channel, message_id):
        logger.info("Skipped the echo of a message we sent on %r", channel.phone_number_id)
        return
    kind = echo.get("type")
    if kind == REVOKE:
        logger.info("Skipped a revoked message's echo on %r", channel.phone_number_id)
        return
    text = _echo_text(echo)

    _check_online()
    profile = user_store.get_or_create(to)
    _check_online()
    if text is not None and text.lower() == BOT:
        # A record nobody saved does as well: the row is found by `key_id`.
        if not handover.end(profile) and handover.held(profile):
            raise EchoNotHandled("the hand-back was not written")
        logger.info("A colleague gave a conversation on %r back to the AI from the phone", channel.phone_number_id)
        return

    if handover.hold(profile, reason=REASON, via=VIA_PHONE_APP) is None:
        raise EchoNotHandled("the takeover was not written")
    if text is None or kind == EDIT:
        logger.info("A colleague took a conversation on %r from the phone", channel.phone_number_id)
        return

    # Read again: the record as it is now, not as it was before the takeover.
    profile = user_store.get_or_create(to)
    _check_online()
    # Before the save, so a conversation id minted here is saved with the record.
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        profile.add_message("assistant", text)
        if not user_store.save(profile):
            # Before the audit row, so Meta's retry does not write a second one.
            raise EchoNotHandled("the colleague's reply was not saved")
        audit.record_message("assistant", text, audit.HUMAN)
    finally:
        audit.close()
    logger.info("A colleague replied to a conversation on %r from the phone", channel.phone_number_id)


def _echo_text(echo: dict) -> str | None:
    """What the colleague wrote, stripped: a text's body, or an edit's new text; None for anything else or blank."""
    kind = echo.get("type")
    if kind == "text":
        block = echo.get("text")
    elif kind == EDIT:
        edit = echo.get("edit")
        message = edit.get("message") if isinstance(edit, dict) else None
        if not isinstance(message, dict) or message.get("type") != "text":
            return None
        block = message.get("text")
    else:
        return None
    body = block.get("body") if isinstance(block, dict) else None
    if not isinstance(body, str):
        return None
    return body.strip() or None
