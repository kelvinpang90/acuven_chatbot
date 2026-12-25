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
  of a text takes over again and is filed as a line of its own, `[edited]` and
  the new text; media takes over and is filed as `message_lines` words a
  customer's (DESIGN_FULL_RECORD F-5), its original registered against that
  line (`media_arrival`, CHAT-TASK-147). Neither goes into the history, nor to
  the CRM. Every line filed from here is `human`: anything else is shown as
  the AI's. A conversation id minted for one is saved with the record before
  the line is filed, and a record that had one is not saved, so nothing
  another thread wrote meanwhile is undone.

Every echo, whatever takeover the channel otherwise uses (Q-27). An echo id
seen before, one we sent ourselves (CHAT-TASK-037), and a revoke are skipped --
a revoked message does not undo the takeover or the hand-back it caused.

On a channel that assigns (CHAT-TASK-070, DESIGN_WORKBENCH.md 0.4 6.3 and
R-9.29), as the cached channel says: the reply is CHAT-TASK-051's
`inbound.from_phone` and `#bot` its `inbound.end_round`, `actor_kind`
`system` and reason `bot_command`, both by the record's `key_id`. Switched off
since the channel was read, they are `NOT_ASSIGNING` and the handover service
does it as on any other channel; just switched on, the handover service does
it until the cache says otherwise (D-23). A colleague's reply leaves the queue
alone, so nothing here fills it: `from_phone` does what an opening calls for.

On a workbench channel, assigning or not, the conversation's last message
moves on (CHAT-TASK-063) once an echo was carried out whole: a text, blank
too, or media. Not an edit, which is an old message, nor `#bot`, and nothing
for an echo raised to be sent again.

Whatever fails is raised, so the webhook answers 500 and Meta sends it again;
the id's mark is taken back first so that the retry is not skipped. The
takeover is told to the CRM by `handover`, as before. The colleague's words,
once they are in the customer's history and the audit log, are the CRM's
`phone_reply` (DESIGN_CRM_LINK.md 6.4 and section 14, CHAT-TASK-099), queued
here with `crm_events.enqueue`, which decides whether the channel is the
CRM's: the echo's id and its text, at the echo's own moment, now when it has
none that reads. Exactly the echoes written down as a reply are pushed: not a
blank one or media, an edit, a revoke, `#bot`, a repeat or one we sent. A push
that fails changes nothing of the echo.

No line logged here carries a customer's number, an echo id (which encodes a
number) or what anybody wrote.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime

from app.conversations import store as conversation_store
from app.services import audit, crm_events, handover, media_arrival, message_lines
from app.services.user_store import identity, user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import inbound, rounds

logger = logging.getLogger(__name__)

BOT = "#bot"
# Who started the round, as the row records it (rules.VIAS).
VIA_PHONE_APP = "phone_app"
REASON = "a colleague replied from the WhatsApp Business app"
REVOKE = message_lines.REVOKE
EDIT = message_lines.EDIT
# What an edited text is filed under, ahead of its new words (DESIGN_FULL_RECORD section 3).
EDITED_MARKER = message_lines.EDITED_MARKER
# assignment_event.reason of a round `#bot` ended.
BOT_COMMAND = "bot_command"
# The CRM's event for a colleague's reply from the phone (DESIGN_CRM_LINK.md 6.4).
PHONE_REPLY = "phone_reply"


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
    now = _now()
    if text is not None and text.lower() == BOT:
        # A record nobody saved does as well: the row is found by `key_id`.
        if not _assigned_end(channel, profile.key_id, now):
            if not handover.end(profile) and handover.held(profile):
                raise EchoNotHandled("the hand-back was not written")
        logger.info("A colleague gave a conversation on %r back to the AI from the phone", channel.phone_number_id)
        return

    if not _assigned_reply(channel, profile.key_id, now):
        if handover.hold(profile, reason=REASON, via=VIA_PHONE_APP) is None:
            raise EchoNotHandled("the takeover was not written")
    if text is None or kind == EDIT:
        line = _line_only(echo, text)
        if line is not None:
            _file_only(to, line, echo, channel)
        if kind != EDIT:
            _last_message(channel, profile.key_id, now)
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
    _tell_crm(echo, message_id, text, profile, channel)
    _last_message(channel, profile.key_id, now)
    logger.info("A colleague replied to a conversation on %r from the phone", channel.phone_number_id)


def _line_only(echo: dict, text: str | None) -> str | None:
    """What an echo kept out of the history is filed as: an edit's `[edited]` line, media's marker; None for nothing.

    Nothing for a blank or misshapen text, nor for an edit to anything but text.
    """
    kind = echo.get("type")
    if kind == EDIT:
        return None if text is None else f"{EDITED_MARKER} {text}"
    if kind == "text":
        return None
    line = message_lines.line_of(echo)
    return None if line is None else line[0]


def _file_only(to: str, line: str, echo: dict, channel: resolve.ResolvedChannel) -> None:
    """File `line` as the colleague's, in the audit log only; a conversation id minted for it saved first.

    Media's original is registered against the row (CHAT-TASK-147); an edit
    carries none.
    """
    profile = user_store.get_or_create(to)
    _check_online()
    minted = not profile.conversation_id
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        if minted and not user_store.save(profile):
            # Before the audit row, so Meta's retry does not write a second one.
            raise EchoNotHandled("the conversation id was not saved")
        row_id = audit.record_message("assistant", line, audit.HUMAN)
    finally:
        audit.close()
    media_arrival.register(row_id, channel, echo)


def _now() -> datetime:
    """The moment, as the conversation table keeps one: the container's local time, no timezone."""
    return datetime.now()


def _tell_crm(echo: dict, message_id: str, text: str, profile, channel: resolve.ResolvedChannel) -> None:
    """The colleague's reply as the CRM's `phone_reply`, at the echo's own moment. Never raises."""
    try:
        crm_events.enqueue(
            PHONE_REPLY,
            crm_events.visitor_for(profile),
            occurred_at=_echo_moment(echo),
            key_id=profile.key_id,
            message={"wa_message_id": message_id, "body": text},
        )
    except Exception as error:  # the reply is written down; the CRM's copy is not worth more
        logger.warning(
            "The CRM was not told of a colleague's reply on %r (%s)", channel.phone_number_id, type(error).__name__
        )


def _echo_moment(echo: dict) -> float | None:
    """When the echo says it was sent, in Unix seconds; None, which is now, when that does not read."""
    stamp = echo.get("timestamp")
    if isinstance(stamp, bool) or not isinstance(stamp, (str, int, float)):
        return None
    try:
        seconds = float(stamp)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _assigned_reply(channel: resolve.ResolvedChannel, customer_ref: str, now: datetime) -> bool:
    """The reply as CHAT-TASK-051's `from_phone`, on a channel that assigns; False: the handover service's to do."""
    if not channel.assignment_enabled:
        return False
    try:
        done = inbound.from_phone(
            tenancy_db.runtime_engine(),
            tenant_id=channel.tenant_id,
            channel_id=channel.id,
            customer_ref=customer_ref,
            now=now,
        )
    except (inbound.InboundUnavailable, tenancy_db.InstanceError) as error:
        raise EchoNotHandled(f"the takeover was not written ({type(error).__name__})") from None
    return done.applies


def _assigned_end(channel: resolve.ResolvedChannel, customer_ref: str, now: datetime) -> bool:
    """`#bot` as CHAT-TASK-051's `end_round`, on a channel that assigns; False: the handover service's to do."""
    if not channel.assignment_enabled:
        return False
    try:
        ended = inbound.end_round(
            tenancy_db.runtime_engine(),
            tenant_id=channel.tenant_id,
            channel_id=channel.id,
            customer_ref=customer_ref,
            now=now,
            actor_kind=rounds.SYSTEM,
            reason=BOT_COMMAND,
        )
    except (inbound.InboundUnavailable, tenancy_db.InstanceError) as error:
        raise EchoNotHandled(f"the hand-back was not written ({type(error).__name__})") from None
    return ended.applies


def _last_message(channel: resolve.ResolvedChannel, customer_ref: str, now: datetime) -> None:
    """Move the conversation's last message on (CHAT-TASK-063); a failure is a line of log, without the customer."""
    if channel.handover != conversation_store.WORKBENCH:
        return
    try:
        conversation_store.message_at(channel, customer_ref, now)
    except Exception as error:
        logger.warning(
            "The last message's moment on %r was not moved on (%s)", channel.phone_number_id, type(error).__name__
        )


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
