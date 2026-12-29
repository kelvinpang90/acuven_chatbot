"""Telling a conversation's customer, from the background, where their request went (CHAT-TASK-064).

DESIGN_WORKBENCH.md 0.4 section 11, D-19 and the end of 7.4: with no message
of the customer's in hand -- the loop setting a group on time, a colleague
coming online -- one of section 11's first two lines is sent: `ASSIGNED`
(passed to a colleague) or `QUEUED` (in the queue). Nothing else is taken.
When to say which is the caller's (CHAT-TASK-065, CHAT-TASK-066).

`tell` takes the conversation's channel by its id, the customer's reference
(`customer_conversation.customer_ref`, the record's `key_id`) and the line. The
channel is read by its id (`resolve.channel_by_id`); one not found, not active,
or whose tenant is not active, sends nothing. In a turn on that channel: the
customer's language off their record, the line sent through
`whatsapp_media.send_message` -- so its message id is remembered on a
coexistence number (7.4) and its echo is not taken for a reply from the phone
-- and once it went out, the conversation's `last_message_at` moved on as
CHAT-TASK-063 has it, and the line written to the record's history and to the
audit log as the bot's own words. The history is written as
`services/notify.py` writes a push's: the record read again just before. A
message of the customer's saved at the same moment can lose one of the two
lines, as it can today; accepted, on purpose.

A customer with no record is sent the line and has `last_message_at` moved on,
and nothing more: no record is made, and nothing is audited, since the audit
log's conversation id lives on the record.

Nothing is tried twice and nothing is raised to the caller: a failure is one
line in the log with the exception's type, never the customer's number or the
line. Call it with no transaction open: it reads and writes the database on
connections of its own, and waits on Meta in between.
"""
from __future__ import annotations

import logging
from datetime import datetime

from app.conversations import store
from app.services import ai_failure, audit, whatsapp, whatsapp_media
from app.services.user_store import user_store
from app.tenancy import resolve
from app.workbench import customer_texts

logger = logging.getLogger(__name__)

# The lines `tell` sends, by name.
ASSIGNED = "assigned"
QUEUED = "queued"
LINES = {ASSIGNED: customer_texts.ASSIGNED, QUEUED: customer_texts.QUEUED}

ACTIVE = resolve.ACTIVE


def _now() -> datetime:
    """The moment, as the conversation table keeps one: the container's local time, no timezone."""
    return datetime.now()


def tell(channel_id: int, customer_ref: str, line: str) -> bool:
    """Send `line` (`ASSIGNED` or `QUEUED`) to the customer of the conversation; whether it went out.

    `channel_id`: the conversation's channel; `customer_ref`: its customer.
    Must be called with no transaction open. A line not one of the two, or
    arguments of the wrong kind, are a ValueError; nothing else is raised --
    a channel that cannot be read or sends nothing, and a send that fails,
    are False and a line in the log.
    """
    if isinstance(channel_id, bool) or not isinstance(channel_id, int) or channel_id < 1:
        raise ValueError("the channel id must be a whole number of at least 1")
    if not isinstance(customer_ref, str) or not customer_ref.strip():
        raise ValueError("the customer must be named")
    if line not in LINES:
        raise ValueError(f"only {ASSIGNED!r} and {QUEUED!r} are told from here")

    try:
        channel = resolve.channel_by_id(channel_id)
    except Exception as error:
        logger.error(
            "telling a customer %s on channel %s: the channel cannot be read (%s)", line, channel_id, type(error).__name__
        )
        return False
    if channel is None:
        logger.error("telling a customer %s: no channel %s; nothing sent", line, channel_id)
        return False
    if channel.status != ACTIVE or channel.tenant_status != ACTIVE:
        logger.info("telling a customer %s: channel %s or its tenant is not active; nothing sent", line, channel_id)
        return False

    with resolve.serving(channel):
        return _tell(channel, customer_ref, line)


def _tell(channel: resolve.ResolvedChannel, customer_ref: str, line: str) -> bool:
    """In a turn on `channel`: send, then the last message's moment, then the history and the audit log."""
    try:
        profile = user_store.get(customer_ref)
        # The AI down in this conversation: the line it was handed over with
        # instead (DESIGN_AI_INTERFACE.md 4.3).
        said = ai_failure.HANDED_LINE if ai_failure.down(profile) else LINES[line]
        text = said.pick(profile.language if profile is not None else None)
        whatsapp_media.send_message(whatsapp.build_text_message(customer_ref, text), channel)
    except Exception as error:
        logger.warning(
            "telling a customer %s on channel %s: not sent, not tried again (%s)", line, channel.id, type(error).__name__
        )
        return False

    # Logs its own failure, and raises none.
    store.message_at(channel, customer_ref, _now())
    if profile is not None:
        _remember(channel, customer_ref, line, text)
    return True


def _remember(channel: resolve.ResolvedChannel, customer_ref: str, line: str, text: str) -> None:
    """The line in the customer's history and in the audit log, as `notify._remember` files a push.

    The record is read again first; gone by now, nothing is written.
    """
    try:
        profile = user_store.get(customer_ref)
        if profile is None:
            return
        profile.add_message("assistant", text)
        user_store.save(profile)
        audit.begin_for(profile, audit.WHATSAPP)
        try:
            audit.record_message("assistant", text, audit.TEXT)
        finally:
            audit.close()
    except Exception as error:
        logger.warning(
            "telling a customer %s on channel %s: sent, but not filed (%s)", line, channel.id, type(error).__name__
        )
