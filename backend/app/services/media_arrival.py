"""Whether a message's original is registered, and registering it (CHAT-TASK-147).

DESIGN_FULL_RECORD.md 4.1, M-3, M-7 and "all three sources are kept": the
customer's message, a colleague's echo from the phone, and a file we sent. The
three places call `register` once the message has its row in chat_messages,
and the rule is the same for all of them (`original_of`):

- MEDIA_STORE_ENABLED is on;
- the channel's effective handover -- its own, else its tenant's default, as
  `resolve` reads it -- is the workbench: only the workbench shows an original;
- the message has a row, and so its id;
- `message_media.media_of` reads an original off the message.

Short of any one, nothing is registered and nothing is said. Registering is one
insert in the instance's database, never a call to Meta: the fetching is the
thread's. It never raises, and nothing about the message changes with it.
"""
from __future__ import annotations

import logging
from datetime import datetime

from app.config import settings
from app.conversations import store as conversation_store
from app.services import message_media
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# The moment a row is registered at; replaced by the tests.
clock = datetime.now


def original_of(
    chat_message_id: int | None, channel: resolve.ResolvedChannel | None, message: object
) -> message_media.Media | None:
    """The original to register for row `chat_message_id` on `channel`; None when any of the four does not hold."""
    if not settings.media_store_enabled:
        return None
    if channel is None or channel.handover != conversation_store.WORKBENCH:
        return None
    if isinstance(chat_message_id, bool) or not isinstance(chat_message_id, int) or chat_message_id <= 0:
        return None
    return message_media.media_of(message)


def register(chat_message_id: int | None, channel: resolve.ResolvedChannel | None, message: object) -> bool:
    """Register the original `message` carries against its row, when `original_of` says so; whether it was. Never raises."""
    try:
        media = original_of(chat_message_id, channel, message)
        if media is None:
            return False
        return message_media.register(chat_message_id, channel, media, clock())
    except Exception as error:  # the message goes on without its original
        logger.error(
            "An original on channel %s was not registered (%s)", getattr(channel, "id", None), type(error).__name__
        )
        return False
