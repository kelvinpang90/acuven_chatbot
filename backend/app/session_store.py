from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date

from app.config import settings
from app.tenancy import resolve

logger = logging.getLogger(__name__)

MAX_HISTORY_TURNS = 20
MAX_HISTORY_MESSAGES = MAX_HISTORY_TURNS * 2

# The keys (CHAT-TASK-014), each with the instance and the channel in it: the
# Demo and production may one day share a Redis (DESIGN.md section 4), and one
# number on two channels is two customers (section 9).
#   chat:seen:{instance}:{channel id}:{message id}
#   chat:daily:{instance}:{channel id}:{customer}:{YYYY-MM-DD}
#   chat:sent:{instance}:{channel id}:{message id}  (CHAT-TASK-037)
SEEN_PREFIX = "chat:seen:"
DAILY_PREFIX = "chat:daily:"
SENT_PREFIX = "chat:sent:"

# Meta retries a message for a day at most; two covers it with room. A count
# lives past its own day for the same two, and no longer. A sent id is kept as
# long as a seen one: its echo, if Meta ever sends one, comes within the same.
KEPT_SECONDS = 2 * 24 * 60 * 60

# The same bargain as `user_store`, for the same customer watching the typing
# indicator: a second to connect, a second to answer, and after a failure thirty
# seconds of memory before Redis is tried again.
CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0
RETRY_AFTER_SECONDS = 30.0


@dataclass
class ToolCall:
    """One tool the model called on the way to a reply, and what it was told."""

    id: str
    name: str
    input: dict
    output: str
    is_error: bool = False


@dataclass
class Message:
    role: str  # "user" | "assistant"
    content: str
    # What an assistant message rests on, in the order it was called. Without it
    # the next turn sees a claim with nothing behind it, and Haiku 5.5 takes such
    # claims back: on 2026-12-20 it told a customer it had never searched what it
    # had searched a minute before.
    tools: list[ToolCall] = field(default_factory=list)
    # On an assistant message: the model's own answer to a photo it was shown.
    # The history keeps no picture, and a "[photo]" in it may be one that only a
    # colleague saw.
    photo_read: bool = False


def _default_client(url: str):
    # Imported here, as in `user_store` (which this module cannot import: it
    # imports this one), so a deployment without the package degrades to memory.
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


# Read once, at import. An empty REDIS_URL means memory only, which is what the
# test suite and anyone running this without the shared infrastructure get.
_redis_url = settings.redis_url
_client_factory = _default_client


class SessionStore:
    """Which message ids have been handled, and how many messages a customer sent today.

    What a customer said and which demo they are in moved to `user_store` --
    task 32 for WhatsApp, task 33 for the web chat. What is left here is the
    bookkeeping of the webhook itself.

    In Redis since CHAT-TASK-014, so two processes recognise the same retried
    message and count against the same ceiling. Both are kept per channel --
    the turn's, `resolve.filing_channel` -- and the ceiling is the channel's own
    daily limit, else `daily_msg_limit`. Without a Redis, or for thirty seconds
    after it failed, the two dictionaries below stand in, as everything did
    before: then they are this process's alone.

    And which message ids we sent ourselves on a coexistence number
    (CHAT-TASK-037, DESIGN.md sections 3 and 8.3), so the echo of one is not
    taken for a colleague's reply. Kept per channel too, but the channel is
    given: the one `whatsapp.send_raw` sent on, not the turn's.
    """

    def __init__(self, daily_msg_limit: int) -> None:
        self._daily_msg_limit = daily_msg_limit
        # A counting key -> how many; a seen or sent key -> when. The same keys Redis gets.
        self._daily_counts: dict[str, int] = {}
        self._seen_message_ids: dict[str, float] = {}
        self._sent_message_ids: dict[str, float] = {}
        self._url = _redis_url
        self._client_factory = _client_factory
        self._client = None
        self._offline_until = 0.0

    def check_and_increment_daily_count(self, phone_number: str) -> bool:
        """Returns True if this message is within today's limit for the number, False if it should be blocked.

        `phone_number` is used as it is given: the webhook passes the key the
        customer is filed under.
        """
        channel = resolve.filing_channel()
        limit = channel.daily_limit if channel.daily_limit is not None else self._daily_msg_limit
        key = f"{DAILY_PREFIX}{settings.chatbot_env}:{channel.id}:{phone_number}:{date.today().isoformat()}"
        client = self._redis()
        if client is not None:
            try:
                count = client.incr(key)
                if count == 1:
                    client.expire(key, KEPT_SECONDS)
                return count <= limit
            except Exception:
                self._go_offline("count failed")
        count = self._daily_counts.get(key, 0)
        if count >= limit:
            return False
        self._daily_counts[key] = count + 1
        return True

    def is_duplicate_message(self, message_id: str) -> bool:
        """Checks and marks a WhatsApp message id as seen in one call. True means skip it (already processed)."""
        channel = resolve.filing_channel()
        key = f"{SEEN_PREFIX}{settings.chatbot_env}:{channel.id}:{message_id}"
        client = self._redis()
        if client is not None:
            try:
                # One atomic step: two processes given the same retry cannot both win.
                return not client.set(key, "1", nx=True, ex=KEPT_SECONDS)
            except Exception:
                self._go_offline("dedup failed")
        if key in self._seen_message_ids:
            return True
        self._seen_message_ids[key] = time.time()
        return False

    def forget_message(self, message_id: str) -> None:
        """Take back `is_duplicate_message`'s mark, so the same id is handled again (CHAT-TASK-038).

        For a message whose handling failed after it was marked: Meta sends it
        again, and the retry must not be skipped as a repeat. Dropped from
        memory and from Redis both, since the mark may be in either. A Redis
        that fails here is raised after the memory is cleared: the mark is then
        still in Redis, and the caller decides what that costs. While Redis is
        being skipped only the memory is cleared, which is where a mark made
        meanwhile went.
        """
        channel = resolve.filing_channel()
        key = f"{SEEN_PREFIX}{settings.chatbot_env}:{channel.id}:{message_id}"
        self._seen_message_ids.pop(key, None)
        client = self._redis()
        if client is None:
            return
        try:
            client.delete(key)
        except Exception:
            self._go_offline("forgetting a message failed")
            raise

    def mark_sent(self, channel: resolve.ResolvedChannel, message_id: str) -> None:
        """Remember that we sent `message_id` on `channel`."""
        key = f"{SENT_PREFIX}{settings.chatbot_env}:{channel.id}:{message_id}"
        client = self._redis()
        if client is not None:
            try:
                client.set(key, "1", ex=KEPT_SECONDS)
                return
            except Exception:
                self._go_offline("marking a sent message failed")
        self._sent_message_ids[key] = time.time()

    def was_sent(self, channel: resolve.ResolvedChannel, message_id: str) -> bool:
        """Whether we sent `message_id` on `channel`. Reads only.

        Redis first, then memory: an id marked while Redis was down is still
        ours once it is back.
        """
        key = f"{SENT_PREFIX}{settings.chatbot_env}:{channel.id}:{message_id}"
        client = self._redis()
        if client is not None:
            try:
                if client.get(key) is not None:
                    return True
            except Exception:
                self._go_offline("reading a sent message failed")
        return key in self._sent_message_ids

    def reset(self) -> None:
        """Forget every message id and every count held in memory, and re-open the connection. Tests."""
        self._daily_counts.clear()
        self._seen_message_ids.clear()
        self._sent_message_ids.clear()
        self._client = None
        self._offline_until = 0.0

    def _redis(self):
        """A client to use, or None meaning "go to memory for this one"."""
        if not self._url or time.time() < self._offline_until:
            return None
        if self._client is None:
            try:
                self._client = self._client_factory(self._url)
            except Exception:
                self._go_offline("could not build a client")
                return None
        return self._client

    def _go_offline(self, reason: str) -> None:
        self._client = None
        self._offline_until = time.time() + RETRY_AFTER_SECONDS
        logger.warning("session store falling back to memory: %s", reason, exc_info=True)


session_store = SessionStore(daily_msg_limit=settings.whatsapp_daily_msg_limit)
