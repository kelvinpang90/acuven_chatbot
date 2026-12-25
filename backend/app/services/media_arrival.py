"""A message's original registered beside its row (CHAT-TASK-147, DESIGN_FULL_RECORD.md 4.1 M-3, M-7).

The one rule the three places that file a message with a file share: a
customer's on arrival (the webhook's `_file_arrival`), one the AI sent once
Meta has it (`_file_sent`, by the id our upload got) and a colleague's from the
phone (`app.channels.echo`). Registered only when MEDIA_STORE_ENABLED is on,
the channel's effective handover -- its tenant's default included, as the
resolved channel has it -- is the workbench, the message has its row in
`chat_messages`, and `message_media.media_of` reads an original off it. Short
of any of these nothing is registered, and nothing said.

`message_media.register` writes one row and wakes the fetching thread; nothing
here waits on Meta. Never raises: a row not written is a line of log naming
the channel and the kind of failure, and the message goes on as it would have.
"""
from __future__ import annotations

import logging
from datetime import datetime

from app.config import settings
from app.conversations import store as conversation_store
from app.services import message_media
from app.tenancy import resolve

logger = logging.getLogger(__name__)


def register(chat_message_id: int | None, channel: resolve.ResolvedChannel | None, message: object) -> bool:
    """The original `message` carries, registered against row `chat_message_id`; False when it was not."""
    try:
        if not settings.media_store_enabled:
            return False
        if channel is None or channel.handover != conversation_store.WORKBENCH:
            return False
        if chat_message_id is None:
            return False
        media = message_media.media_of(message)
        if media is None:
            return False
        return message_media.register(chat_message_id, channel, media, _now())
    except Exception as error:  # the message goes on without its original
        logger.error(
            "An original on channel %s was not registered (%s)", getattr(channel, "id", None), type(error).__name__
        )
        return False


def _now() -> datetime:
    """The moment, as the tables keep one: the container's local time, no timezone."""
    return datetime.now()
