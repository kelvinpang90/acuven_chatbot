"""The web chat's limits, its conversation lock and its processing slots (CHAT-TASK-165).

DESIGN_WEB_CHAT.md 5.1 step 4, A-1, A-4 and section 6. Nothing calls this yet.

Counting a sentence goes the conversation, the source address, the whole site,
in that order, and a step that refuses stops there: the steps after it count
nothing, so a refused sentence does not eat the site's allowance. The source
has two steps of its own, a minute before a day. The answer is `OK`, `MINUTE`
or `DAY`. Opening a conversation is counted apart, per source and day, and is
`OK` or `DAY`. A step that refuses does not count the refused sentence itself.
A card's "check again" counts in the source's minute only, the same count a
sentence's minute step keeps (`count_minute`, CHAT-TASK-197).

A day is the server's local date. A minute runs 60 seconds from its first
sentence, not the clock's minute, so "try again in a minute" always works.
Every count expires by itself, its expiry set in the same Redis step as the
count, and no key holding a source lives longer than 24 hours. The source is
normalised as the workbench's login does it (an IPv6 address by its /64) and
only its SHA-256 goes into a key; neither is ever logged.

The lock keeps one sentence of a conversation in hand at a time (A-1): 90
seconds, holding the sentence's `message_id` and a random value, released only
by whoever holds that value. The slots are this process's alone, 8 at once
(A-4); a full house is said at once, never waited for. Both come as context
managers, released however the block is left.

In Redis as app.session_store is, with its bargain: a second to connect, a
second to answer, and after a failure thirty seconds of this process's memory
before Redis is tried again. The keys carry the instance and the channel.
Nothing here raises for a Redis that fails. A lock taken in one and released
while the other is in use is looked for in both.

The contact form's counts (DESIGN_CONTACT_FORM.md 5.3 and 12.3, CHAT-TASK-230)
go apart. A submission counts the person, a member by the channel and the
SHA-256 of the subject, 10 a day, else the source by the channel, 30 a day,
and the integration by its id, the caller's daily number else 200: both in
one Redis step, and one of them full counts neither. Looking whether they are
full counts nothing. A "next" step counts the source's minute, the very count
a sentence's keeps, then the source's 60 a day. These answer `UNAVAILABLE` for
a Redis that fails, or while the counts above are in memory, and never count
in memory themselves: a restart would start them again. Only with no Redis set
at all (tests, a laptop) do they count in memory. Their failure is logged on
its own line and sends nothing else to memory. An integration's first 80%
(rounded up) and its last allowance of the day are logged once each, with the
integration's id and the numbers only.
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date

from app.config import settings
from app.tenancy import resolve
from app.workbench.sessions import normalize_source

logger = logging.getLogger(__name__)

# What a count answers.
OK = "ok"
MINUTE = "minute"
DAY = "day"
# The contact form's counts only: Redis is set and cannot be used.
UNAVAILABLE = "unavailable"

# The keys, each with the instance and the channel in it, as app.session_store's:
#   chat:web-conversation:{instance}:{channel id}:{visitor id}:{YYYY-MM-DD}
#   chat:web-source-minute:{instance}:{channel id}:{source digest}
#   chat:web-source-day:{instance}:{channel id}:{source digest}:{YYYY-MM-DD}
#   chat:web-source-new:{instance}:{channel id}:{source digest}:{YYYY-MM-DD}
#   chat:web-site:{instance}:{channel id}:{YYYY-MM-DD}
#   chat:web-site-full:{instance}:{channel id}:{YYYY-MM-DD}  (the day's error is logged)
#   chat:web-lock:{instance}:{channel id}:{visitor id}
# The contact form's; an integration's by its own id, as it may serve more channels:
#   chat:web-submit-member:{instance}:{channel id}:{subject digest}:{YYYY-MM-DD}
#   chat:web-submit-source:{instance}:{channel id}:{source digest}:{YYYY-MM-DD}
#   chat:web-submit-integration:{instance}:{integration id}:{YYYY-MM-DD}
#   chat:web-step-day:{instance}:{channel id}:{source digest}:{YYYY-MM-DD}
CONVERSATION_PREFIX = "chat:web-conversation:"
SOURCE_MINUTE_PREFIX = "chat:web-source-minute:"
SOURCE_DAY_PREFIX = "chat:web-source-day:"
SOURCE_NEW_PREFIX = "chat:web-source-new:"
SITE_PREFIX = "chat:web-site:"
SITE_FULL_PREFIX = "chat:web-site-full:"
LOCK_PREFIX = "chat:web-lock:"
SUBMIT_MEMBER_PREFIX = "chat:web-submit-member:"
SUBMIT_SOURCE_PREFIX = "chat:web-submit-source:"
SUBMIT_INTEGRATION_PREFIX = "chat:web-submit-integration:"
STEP_DAY_PREFIX = "chat:web-step-day:"

# Section 6. A conversation's own is the channel's `daily_limit`, else the
# WhatsApp default as app.session_store's; the site's is the channel's
# `site_daily_limit`, else K-5's 1,000, written here and not in the database.
SOURCE_MINUTE_LIMIT = 10
SOURCE_DAY_LIMIT = 100
SOURCE_NEW_CONVERSATION_LIMIT = 50
SITE_DAILY_LIMIT = 1000
# DESIGN_CONTACT_FORM.md 5.3: an integration's is the caller's, else 200.
SUBMIT_MEMBER_LIMIT = 10
SUBMIT_SOURCE_LIMIT = 30
SUBMIT_INTEGRATION_LIMIT = 200
STEP_DAY_LIMIT = 60

MINUTE_SECONDS = 60
# A day's count needs no longer than its day, and a source's may not (4.3).
DAY_SECONDS = 24 * 60 * 60
LOCK_SECONDS = 90
SLOTS = 8

# How often the memory drops what has expired.
SWEEP_SECONDS = 60.0

CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0
RETRY_AFTER_SECONDS = 30.0

# Count one unless at the limit; the expiry is set on the first, or on a key
# found without one, in the same step. 1 counted, 0 refused.
COUNT_SCRIPT = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
if count >= tonumber(ARGV[1]) then
  return 0
end
redis.call('INCR', KEYS[1])
if redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return 1
"""

# A submission: count the person (KEYS[1]) and the integration (KEYS[2]) one
# each unless either is at its limit, expiries as COUNT_SCRIPT's.
# {1 counted or 0 refused, the integration's count after it}.
SUBMIT_SCRIPT = """
local person = tonumber(redis.call('GET', KEYS[1]) or '0')
local used = tonumber(redis.call('GET', KEYS[2]) or '0')
if person >= tonumber(ARGV[1]) or used >= tonumber(ARGV[2]) then
  return {0, used}
end
redis.call('INCR', KEYS[1])
used = redis.call('INCR', KEYS[2])
for _, key in ipairs(KEYS) do
  if redis.call('TTL', key) < 0 then
    redis.call('EXPIRE', key, ARGV[3])
  end
end
return {1, used}
"""

# Whether a submission would be counted, counting nothing. 1 room, 0 full.
SUBMIT_LOOK_SCRIPT = """
local person = tonumber(redis.call('GET', KEYS[1]) or '0')
local used = tonumber(redis.call('GET', KEYS[2]) or '0')
if person >= tonumber(ARGV[1]) or used >= tonumber(ARGV[2]) then
  return 0
end
return 1
"""

# Take the lock, or say who holds it: '' taken, else the holder's value.
TAKE_SCRIPT = """
if redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', ARGV[2]) then
  return ''
end
return redis.call('GET', KEYS[1]) or ''
"""

# Release the lock only if the value is still ours.
RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


class ConversationBusy(RuntimeError):
    """Another sentence of the conversation is in hand. `same_message`: it is this very one."""

    def __init__(self, same_message: bool) -> None:
        super().__init__("the conversation is still answering this sentence" if same_message
                         else "the conversation is answering another sentence")
        self.same_message = same_message


class NoSlot(RuntimeError):
    """All of this process's processing slots are taken."""


@dataclass(frozen=True)
class ConversationLock:
    """A lock taken: its key, and the value only its taker knows (left out of repr)."""

    key: str
    message_id: str
    value: str = field(repr=False)


def _default_client(url: str):
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


_redis_url = settings.redis_url
_client_factory = _default_client
# The one clock here, for the days, the minutes and the memory's expiries.
_clock = time.time


def source_digest(source: object) -> str:
    """The SHA-256 of the source as the workbench's login normalises it: what a key holds."""
    return hashlib.sha256(normalize_source(source).encode("utf-8", "replace")).hexdigest()


def subject_digest(subject: str) -> str:
    """The SHA-256 of a member's subject: what a key holds."""
    return hashlib.sha256(subject.encode("utf-8", "replace")).hexdigest()


def _today() -> str:
    return date.fromtimestamp(_clock()).isoformat()


def _number(reply: object) -> int:
    """A script's integer, 0 or more; anything else is a Redis answering wrong, ValueError."""
    if isinstance(reply, bool) or not isinstance(reply, (int, str, bytes)):
        raise ValueError("an unexpected answer")
    value = int(reply)
    if value < 0:
        raise ValueError("an unexpected answer")
    return value


def _flag(reply: object) -> bool:
    """A script's 1 or 0, or ValueError."""
    value = _number(reply)
    if value > 1:
        raise ValueError("an unexpected answer")
    return value == 1


def _counted_and_used(reply: object) -> tuple[bool, int]:
    """SUBMIT_SCRIPT's answer, or ValueError."""
    if not isinstance(reply, (list, tuple)) or len(reply) != 2:
        raise ValueError("an unexpected answer")
    return _flag(reply[0]), _number(reply[1])


class WebchatLimits:
    def __init__(self) -> None:
        self._mutex = threading.Lock()
        # A key -> [count, when it expires]; a lock key -> (value, when it
        # expires); a logged day's key -> when it expires. The keys Redis gets.
        self._counts: dict[str, list] = {}
        self._locks: dict[str, tuple[str, float]] = {}
        self._logged: dict[str, float] = {}
        self._swept_at = 0.0
        self._slots = threading.BoundedSemaphore(SLOTS)
        self._url = _redis_url
        self._client_factory = _client_factory
        self._client = None
        self._offline_until = 0.0

    # -- counting ---------------------------------------------------------------

    def count_message(self, channel: resolve.ResolvedChannel, visitor_id: str, source: object) -> str:
        """Count one sentence of `visitor_id`'s conversation from `source`: `OK`, `MINUTE` or `DAY`."""
        scope = f"{settings.chatbot_env}:{channel.id}"
        digest = source_digest(source)
        today = _today()
        conversation_limit = (channel.daily_limit if channel.daily_limit is not None
                              else settings.whatsapp_daily_msg_limit)
        site_limit = channel.site_daily_limit if channel.site_daily_limit is not None else SITE_DAILY_LIMIT

        if not self._count(f"{CONVERSATION_PREFIX}{scope}:{visitor_id}:{today}", conversation_limit, DAY_SECONDS):
            return DAY
        if not self._count(f"{SOURCE_MINUTE_PREFIX}{scope}:{digest}", SOURCE_MINUTE_LIMIT, MINUTE_SECONDS):
            return MINUTE
        if not self._count(f"{SOURCE_DAY_PREFIX}{scope}:{digest}:{today}", SOURCE_DAY_LIMIT, DAY_SECONDS):
            return DAY
        if not self._count(f"{SITE_PREFIX}{scope}:{today}", site_limit, DAY_SECONDS):
            if self._first_today(f"{SITE_FULL_PREFIX}{scope}:{today}"):
                logger.error("web chat channel %s is over its site daily limit of %s", channel.id, site_limit)
            return DAY
        return OK

    def count_minute(self, channel: resolve.ResolvedChannel, source: object) -> str:
        """Count one "check again" from `source` in the source's minute alone: `OK` or `MINUTE`.

        The very count a sentence's minute step keeps, so the two add up; no
        day is counted, as a card unsure must be checkable with the day's
        allowance used up (DESIGN_INTEGRATION.md 9, 15.14).
        """
        key = f"{SOURCE_MINUTE_PREFIX}{settings.chatbot_env}:{channel.id}:{source_digest(source)}"
        return OK if self._count(key, SOURCE_MINUTE_LIMIT, MINUTE_SECONDS) else MINUTE

    def count_new_conversation(self, channel: resolve.ResolvedChannel, source: object) -> str:
        """Count one new conversation from `source`: `OK` or `DAY`."""
        key = f"{SOURCE_NEW_PREFIX}{settings.chatbot_env}:{channel.id}:{source_digest(source)}:{_today()}"
        return OK if self._count(key, SOURCE_NEW_CONVERSATION_LIMIT, DAY_SECONDS) else DAY

    def _count(self, key: str, limit: int, seconds: int) -> bool:
        client = self._redis()
        if client is not None:
            try:
                return bool(int(client.eval(COUNT_SCRIPT, 1, key, limit, seconds)))
            except Exception as exc:
                self._go_offline("count failed", exc)
        now = _clock()
        with self._mutex:
            self._sweep(now)
            entry = self._counts.get(key)
            if entry is None or entry[1] <= now:
                entry = [0, now + seconds]
                self._counts[key] = entry
            if entry[0] >= limit:
                return False
            entry[0] += 1
            return True

    def _first_today(self, key: str) -> bool:
        """Whether the day's mark is new: set where it is looked for next, Redis or memory."""
        now = _clock()
        with self._mutex:
            self._sweep(now)
            if key in self._logged:
                return False
            self._logged[key] = now + DAY_SECONDS
        client = self._redis()
        if client is not None:
            try:
                return bool(client.set(key, "1", nx=True, ex=DAY_SECONDS))
            except Exception as exc:
                self._go_offline("marking the site full failed", exc)
        return True

    # -- the contact form's counts ---------------------------------------------

    def count_submit(self, channel: resolve.ResolvedChannel, integration_id: int, subject: str | None,
                     source: object, integration_limit: int | None = None) -> str:
        """Count one submission to `integration_id`: `OK`, `DAY` or `UNAVAILABLE`.

        The member `subject`'s, or with none the `source`'s, and the
        integration's, both or neither.
        """
        keys, limits = self._submit_keys(channel, integration_id, subject, source, integration_limit)
        if self._url:
            client = self._strict_redis()
            if client is None:
                return UNAVAILABLE
            try:
                counted, used = _counted_and_used(client.eval(SUBMIT_SCRIPT, 2, *keys, *limits, DAY_SECONDS))
            except Exception as exc:
                self._unavailable("counting a submission failed", exc)
                return UNAVAILABLE
        else:
            counted, used = self._both_in_memory(keys, limits, count=True)
        if not counted:
            return DAY
        limit = limits[1]
        if used == limit:
            logger.warning("web chat integration %s has used all %s of its contact submissions today",
                           integration_id, limit)
        elif used == -(-limit * 4 // 5):
            logger.warning("web chat integration %s has used %s of its %s contact submissions today",
                           integration_id, used, limit)
        return OK

    def submit_full(self, channel: resolve.ResolvedChannel, integration_id: int, subject: str | None,
                    source: object, integration_limit: int | None = None) -> str:
        """Whether a submission would be refused, counting nothing: `OK`, `DAY` or `UNAVAILABLE`."""
        keys, limits = self._submit_keys(channel, integration_id, subject, source, integration_limit)
        if not self._url:
            return OK if self._both_in_memory(keys, limits, count=False)[0] else DAY
        client = self._strict_redis()
        if client is None:
            return UNAVAILABLE
        try:
            room = _flag(client.eval(SUBMIT_LOOK_SCRIPT, 2, *keys, *limits))
        except Exception as exc:
            self._unavailable("looking at submissions failed", exc)
            return UNAVAILABLE
        return OK if room else DAY

    def count_contact_step(self, channel: resolve.ResolvedChannel, source: object) -> str:
        """Count one "next" from `source`: `OK`, `MINUTE`, `DAY` or `UNAVAILABLE`.

        The source's minute first, the one sentences count; a minute that
        refuses counts no day.
        """
        scope = f"{settings.chatbot_env}:{channel.id}"
        digest = source_digest(source)
        minute_key = f"{SOURCE_MINUTE_PREFIX}{scope}:{digest}"
        day_key = f"{STEP_DAY_PREFIX}{scope}:{digest}:{_today()}"
        if not self._url:
            if not self._count(minute_key, SOURCE_MINUTE_LIMIT, MINUTE_SECONDS):
                return MINUTE
            return OK if self._count(day_key, STEP_DAY_LIMIT, DAY_SECONDS) else DAY
        client = self._strict_redis()
        if client is None:
            return UNAVAILABLE
        try:
            if not _flag(client.eval(COUNT_SCRIPT, 1, minute_key, SOURCE_MINUTE_LIMIT, MINUTE_SECONDS)):
                return MINUTE
            return OK if _flag(client.eval(COUNT_SCRIPT, 1, day_key, STEP_DAY_LIMIT, DAY_SECONDS)) else DAY
        except Exception as exc:
            self._unavailable("counting a step failed", exc)
            return UNAVAILABLE

    def _submit_keys(self, channel: resolve.ResolvedChannel, integration_id: int, subject: str | None,
                     source: object, integration_limit: int | None) -> tuple[tuple[str, str], tuple[int, int]]:
        """The person's key and the integration's, and their limits."""
        today = _today()
        scope = f"{settings.chatbot_env}:{channel.id}"
        if subject is not None:
            person = (f"{SUBMIT_MEMBER_PREFIX}{scope}:{subject_digest(subject)}:{today}", SUBMIT_MEMBER_LIMIT)
        else:
            person = (f"{SUBMIT_SOURCE_PREFIX}{scope}:{source_digest(source)}:{today}", SUBMIT_SOURCE_LIMIT)
        integration = (f"{SUBMIT_INTEGRATION_PREFIX}{settings.chatbot_env}:{integration_id}:{today}",
                       integration_limit if integration_limit is not None else SUBMIT_INTEGRATION_LIMIT)
        return (person[0], integration[0]), (person[1], integration[1])

    def _both_in_memory(self, keys: tuple[str, str], limits: tuple[int, int], count: bool) -> tuple[bool, int]:
        """SUBMIT_SCRIPT, or with `count` false SUBMIT_LOOK_SCRIPT, in memory. No Redis set only."""
        now = _clock()
        with self._mutex:
            self._sweep(now)
            entries = []
            for key in keys:
                entry = self._counts.get(key)
                entries.append(entry if entry is not None and entry[1] > now else [0, now + DAY_SECONDS])
            if any(entry[0] >= limit for entry, limit in zip(entries, limits)):
                return False, entries[1][0]
            if count:
                for key, entry in zip(keys, entries):
                    entry[0] += 1
                    self._counts[key] = entry
            return True, entries[1][0]

    # -- the conversation's lock -----------------------------------------------

    def take_conversation(self, channel: resolve.ResolvedChannel, visitor_id: str,
                          message_id: str) -> ConversationLock:
        """Take `visitor_id`'s conversation for `message_id`, or ConversationBusy."""
        key = f"{LOCK_PREFIX}{settings.chatbot_env}:{channel.id}:{visitor_id}"
        token = secrets.token_hex(16)
        value = f"{token}:{message_id}"
        holder = None
        client = self._redis()
        if client is not None:
            try:
                holder = client.eval(TAKE_SCRIPT, 1, key, value, LOCK_SECONDS) or ""
            except Exception as exc:
                self._go_offline("taking a lock failed", exc)
        if holder is None:
            holder = self._take_in_memory(key, value)
        if holder:
            raise ConversationBusy(same_message=holder.partition(":")[2] == message_id)
        return ConversationLock(key=key, message_id=message_id, value=value)

    def release_conversation(self, lock: ConversationLock) -> None:
        """Release `lock` if it is still the taker's, in Redis and in memory both."""
        client = self._redis()
        if client is not None:
            try:
                client.eval(RELEASE_SCRIPT, 1, lock.key, lock.value)
            except Exception as exc:
                self._go_offline("releasing a lock failed", exc)
        with self._mutex:
            entry = self._locks.get(lock.key)
            if entry is not None and entry[0] == lock.value:
                del self._locks[lock.key]

    @contextmanager
    def conversation(self, channel: resolve.ResolvedChannel, visitor_id: str,
                     message_id: str) -> Iterator[ConversationLock]:
        """The block holds the conversation; released however it ends. ConversationBusy before it."""
        lock = self.take_conversation(channel, visitor_id, message_id)
        try:
            yield lock
        finally:
            self.release_conversation(lock)

    def _take_in_memory(self, key: str, value: str) -> str:
        now = _clock()
        with self._mutex:
            self._sweep(now)
            entry = self._locks.get(key)
            if entry is not None and entry[1] > now:
                return entry[0]
            self._locks[key] = (value, now + LOCK_SECONDS)
            return ""

    # -- the processing slots ----------------------------------------------------

    def take_slot(self) -> bool:
        """Take one of this process's slots without waiting; False when all are taken."""
        return self._slots.acquire(blocking=False)

    def release_slot(self) -> None:
        self._slots.release()

    @contextmanager
    def processing_slot(self) -> Iterator[None]:
        """The block holds a slot; released however it ends. NoSlot, at once, when all are taken."""
        if not self.take_slot():
            raise NoSlot("every web chat processing slot is taken")
        try:
            yield
        finally:
            self.release_slot()

    # -- Redis and memory --------------------------------------------------------

    def reset(self) -> None:
        """Forget everything held in memory, and re-open the connection. Tests."""
        with self._mutex:
            self._counts.clear()
            self._locks.clear()
            self._logged.clear()
        self._client = None
        self._offline_until = 0.0

    def _sweep(self, now: float) -> None:
        """Drop what has expired from memory, at most once a `SWEEP_SECONDS`. Under the mutex."""
        if now - self._swept_at < SWEEP_SECONDS:
            return
        self._swept_at = now
        self._counts = {key: entry for key, entry in self._counts.items() if entry[1] > now}
        self._locks = {key: entry for key, entry in self._locks.items() if entry[1] > now}
        self._logged = {key: until for key, until in self._logged.items() if until > now}

    def _redis(self):
        """A client to use, or None meaning "go to memory for this one"."""
        if not self._url or _clock() < self._offline_until:
            return None
        if self._client is None:
            try:
                self._client = self._client_factory(self._url)
            except Exception as exc:
                self._go_offline("could not build a client", exc)
                return None
        return self._client

    def _strict_redis(self):
        """A client for the contact form's counts, or None meaning "unavailable", never memory.

        While the other counts are in memory it is None too. A client that
        cannot be built sends nothing else to memory.
        """
        if _clock() < self._offline_until:
            return None
        client = self._client
        if client is None:
            try:
                client = self._client_factory(self._url)
            except Exception as exc:
                self._unavailable("could not build a client", exc)
                return None
            self._client = client
        return client

    def _unavailable(self, reason: str, exc: Exception) -> None:
        # As _go_offline's, the type only; the other counts stay where they are.
        logger.warning("web chat contact limits unavailable: %s (%s)", reason, type(exc).__name__)

    def _go_offline(self, reason: str, exc: Exception) -> None:
        # The exception's type only: its text could carry a key, and a key a digest.
        self._client = None
        self._offline_until = _clock() + RETRY_AFTER_SECONDS
        logger.warning("web chat limits falling back to memory: %s (%s)", reason, type(exc).__name__)


webchat_limits = WebchatLimits()
