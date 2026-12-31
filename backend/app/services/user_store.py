from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field, fields

from app.config import settings
from app.services import phone
from app.session_store import MAX_HISTORY_MESSAGES, Message, ToolCall
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# Followed by the channel's id and the identity (CHAT-TASK-014): one number on
# two channels is two customers, who never see each other (DESIGN.md section 9,
# R-2.3). The channel is the turn's, `resolve.filing_channel`.
KEY_PREFIX = "chat:user:"

# A customer who came back the next morning should be recognised; one from a
# demo two months ago should not still be on file. Seven days, pushed forward on
# every write, so an active conversation never expires underneath itself.
DEFAULT_TTL_SECONDS = 7 * 24 * 60 * 60

# A web chat visitor (DESIGN_WEB_CHAT.md D-6, D-7): `web-` and the first 40
# hexadecimal digits of the SHA-256 of their credential, filed as it is. Their
# record lives 24 hours from the last write, in Redis or in memory, whatever
# the store's own lifetime: past it the conversation is over and the
# credential with it.
WEB_VISITOR = re.compile(r"web-[0-9a-f]{40}")
WEB_VISITOR_TTL_SECONDS = 24 * 60 * 60

# The member a web chat conversation belongs to (DESIGN_INTEGRATION.md 15.12):
# a token's `sub`, 1 to 128 visible ASCII characters.
WEB_MEMBER = re.compile(r"[\x21-\x7e]{1,128}")

# Redis is one hop away on data_net, so a second is already generous. The
# customer is watching a typing indicator while this runs: waiting out a default
# multi-second timeout on a box that is down would be worse than having no
# profile at all.
CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0

# Once it has failed, stop paying that timeout on every single message. Thirty
# seconds is short enough that a Redis restarted mid-demo is picked back up
# within a couple of turns, without anyone touching this service.
RETRY_AFTER_SECONDS = 30.0

# How many records `everyone` will read. A ceiling rather than a page, because
# the one caller wants "who is in a person's hands right now" and a demo has
# never had more customers than this in a week. Past it the console would be
# showing a list nobody could work through anyway.
MAX_ENUMERATED = 500


@dataclass
class WebLast:
    """A web chat conversation's last answer (DESIGN_WEB_CHAT.md section 13, rule 3).

    The `message_id` the visitor's browser gave the sentence, the reply it was
    given and whether that was the fixed answer to asking for a person. A
    sentence sent again is answered from here, not asked of the model twice.
    On the record so it lives and goes with it; never sent to the model.

    With business systems (DESIGN_INTEGRATION.md 15.17, CHAT-TASK-216), the
    invocation id of the card the sentence made, and whether a card was held
    back: a sentence sent again is given the card as it is now. A record
    written before them has neither.
    """

    message_id: str
    reply: str
    person: bool = False
    action: str | None = None
    held: bool = False


@dataclass
class UserProfile:
    """What we remember about one customer, across conversations.

    The phone number is the identity wherever we are given one: WhatsApp puts it
    on every inbound message and from task 33 the web chat asks for one, so both
    channels reach the same record.

    Since 2026 Meta lets a customer hide their number behind a username, and
    those arrive with no phone number at all. Such a record is filed under the
    BSUID instead -- which is why what the record is keyed on is its own field
    rather than something read off `phone`.
    """

    # What this record is filed under: the phone number where we have one, the
    # BSUID where we do not.
    key_id: str
    # The number itself, and its absence is meaningful: both back offices are
    # searched by phone, so a record without one cannot be looked up in either.
    phone: str | None = None
    # Meta's business-scoped user id. Unique per business portfolio, stable
    # across a username change, present on every inbound message.
    user_id: str | None = None
    # The handle the customer picked. Worth greeting them by, but never an
    # identity: Meta lets them change it whenever they like.
    username: str | None = None
    bot_id: str | None = None
    # Which run of a demo the audit log files this customer's messages under. A
    # fresh one every time a demo is picked or `menu` starts the customer over,
    # so a transcript reads back as the conversation it was rather than as one
    # endless thread stretching across a week and four industries. Absent on
    # records written before the audit log existed; `audit.begin_for` fills it.
    conversation_id: str | None = None
    display_name: str | None = None
    # Worth its weight on the second visit alone: the bot can open in the
    # language they used last time instead of guessing.
    language: str | None = None
    # The two that actually cost something to rebuild. Holding the ids means the
    # back offices are not re-searched every turn, and -- the reason they are
    # here -- that a second enquiry cannot land on a different customer than the
    # first one did.
    erp_customer_id: str | None = None
    crm_contact_id: str | None = None
    first_seen: float = 0.0
    last_seen: float = 0.0
    # When a person took this conversation off the bot, or 0 for "the bot has
    # it". On the record rather than in `session_store` -- which is where the
    # plan put it -- because that store is this process's memory and nothing
    # else's: a redeploy mid-demo would drop the flag and the bot would start
    # answering over the top of whoever was typing. Seven days of Redis is the
    # wrong lifetime for it too, but far less wrong than one uvicorn restart.
    handover_since: float = 0.0
    # And the last time the PERSON holding it did something -- see
    # `handover.active`. Separate from `handover_since` because the two answer
    # different questions: the console shows how long a customer has been held,
    # and the ceiling asks whether anybody is still there.
    handover_active_at: float = 0.0
    history: list[Message] = field(default_factory=list)
    # Free-form and keyed by bot id, deliberately unschematised: what is worth
    # remembering differs per industry (a delivery address for retail, a budget
    # for property), and four of the five bots have no tools yet. Fixing fields
    # now would be inventing them for scenes nobody has written. tasks/todo.md
    # task 31 lists what each bot is expected to keep when its turn comes.
    profile: dict[str, dict] = field(default_factory=dict)
    # The last order this customer's bot placed, and the conversation it was in:
    # a second one in the same conversation is asked about first (`tools/erp.py`,
    # DESIGN_RETAIL_CHECKS.md). "" is one that may or may not have gone in.
    ordered_no: str | None = None
    ordered_in: str | None = None
    # The member a web chat conversation belongs to, or None for an anonymous
    # one (DESIGN_INTEGRATION.md 5.2, 15.12, CHAT-TASK-193). Written once, when
    # the conversation is opened, and changed nowhere after. Not in the repr.
    # One that cannot be read costs the whole record (`_deserialise`): read as
    # None it would be a member's conversation that nobody checks.
    web_member: str | None = field(default=None, repr=False)
    # The conversation whose last call of the model failed, or None
    # (DESIGN_AI_INTERFACE.md 4.3, CHAT-TASK-177): a second failure in the same
    # one hands it over. See `ai_failure`.
    ai_failed_in: str | None = None
    # A web chat visitor's last answer (CHAT-TASK-164); None on everyone else's
    # record, and on a visitor's before their first.
    web_last: WebLast | None = None

    def add_message(
        self, role: str, content: str, tools: list[ToolCall] | None = None, photo_read: bool = False
    ) -> None:
        """Append a turn, keeping the same window the in-memory session uses."""
        self.history.append(Message(role=role, content=content, tools=list(tools or ()), photo_read=photo_read))
        del self.history[: max(0, len(self.history) - MAX_HISTORY_MESSAGES)]


_FIELD_NAMES = {f.name for f in fields(UserProfile)}


def is_web_visitor(identifier: object) -> bool:
    """Whether `identifier` is a web chat visitor's id, the whole string (`WEB_VISITOR`)."""
    return isinstance(identifier, str) and WEB_VISITOR.fullmatch(identifier) is not None


def is_web_member(value: object) -> bool:
    """Whether `value` has the form of a web chat member (`WEB_MEMBER`), the whole string."""
    return isinstance(value, str) and WEB_MEMBER.fullmatch(value) is not None


def _ttl_for(key_id: str, default: int) -> int:
    """How long the record filed as `key_id` lives from a write: a web chat visitor's 24 hours."""
    return WEB_VISITOR_TTL_SECONDS if is_web_visitor(key_id) else default


def identity(identifier: str) -> str:
    """The filing identity for a phone number or a BSUID.

    `+60 17-394 8123` from a CRM record, `60173948123` from a WhatsApp webhook
    and `017-3948123` typed into the web chat are one customer, and the whole
    point of task 33 is that the number typed on a laptop finds the history from
    a phone. `phone.to_e164_digits` is what makes those three agree -- dropping
    the punctuation alone leaves the national form filed under a key of its own,
    which is the form a Malaysian is most likely to type.

    A BSUID is passed through whole. Reducing it to digits would throw away the
    country-code prefix that makes it unique, and there is no second spelling of
    one to reconcile: Meta issues the string, not a person typing it.

    A web chat visitor's id is recognised first and passed through as it is,
    whole or not at all: read as a number, its digits would be some stranger's.
    """
    if is_web_visitor(identifier):
        return identifier
    if phone.is_bsuid(identifier):
        return identifier.strip()
    digits = phone.to_e164_digits(identifier)
    if not digits:
        # Blank would file every anonymous visitor into one shared record, i.e.
        # show one customer another customer's conversation. Refuse instead.
        raise ValueError("a user profile needs a phone number or a user id")
    return digits


def _channel_prefix() -> str:
    """Where this channel's records start: `chat:user:{channel id}:`."""
    return f"{KEY_PREFIX}{resolve.filing_channel().id}:"


def _key(identifier: str) -> str:
    # The identity first, so a blank one is refused before any channel is looked for.
    filed_as = identity(identifier)
    return f"{_channel_prefix()}{filed_as}"


def _serialise(profile: UserProfile) -> str:
    return json.dumps(asdict(profile), ensure_ascii=False)


def _tool_calls(stored) -> list[ToolCall]:
    """The calls filed with a message, or none of them if any cannot be replayed.

    The Messages API refuses a malformed tool block the way it refuses an empty
    message (see `_deserialise`), so the words are kept without them instead.
    """
    if not isinstance(stored, list):
        return []
    calls = []
    for call in stored:
        if not (
            isinstance(call, dict)
            and all(isinstance(call.get(name), str) for name in ("id", "name", "output"))
            and call["id"]
            and call["name"]
            and isinstance(call.get("input"), dict)
        ):
            return []
        calls.append(
            ToolCall(
                id=call["id"],
                name=call["name"],
                input=call["input"],
                output=call["output"],
                is_error=bool(call.get("is_error")),
            )
        )
    return calls


def _web_last(data) -> WebLast | None:
    """The last answer as written, or None for none or one that cannot be read.

    One that cannot be read costs a sentence sent again its second answer, not
    the visitor their conversation. A card's id that is not text is no card.
    """
    if not isinstance(data, dict):
        return None
    message_id, reply = data.get("message_id"), data.get("reply")
    if not isinstance(message_id, str) or not isinstance(reply, str):
        return None
    action = data.get("action")
    return WebLast(
        message_id=message_id, reply=reply, person=data.get("person") is True,
        action=action if isinstance(action, str) and action else None, held=data.get("held") is True,
    )


def _deserialise(raw: str) -> UserProfile | None:
    try:
        data = json.loads(raw)
        # Empty turns are dropped on the way in, not merely kept out on the way
        # out. The Messages API rejects an empty text block, so one such turn on
        # file makes every later message from that number fail for as long as the
        # record lives -- seven days of a customer getting nothing but the
        # apology, fixable only by deleting their key by hand. Healing on read
        # means the records already spoiled recover by themselves.
        history = [
            Message(
                role=m["role"],
                content=m["content"],
                tools=_tool_calls(m.get("tools")),
                photo_read=m.get("photo_read") is True,
            )
            for m in data.get("history", [])
            if (m.get("content") or "").strip()
        ]
        # Unknown keys are dropped rather than passed on: a record written by a
        # newer build and read by an older container should cost us a field, not
        # a TypeError in the middle of a demo.
        known = {k: v for k, v in data.items() if k in _FIELD_NAMES}
        # Records written before what a record is filed under became a field of
        # its own carry a phone number and nothing else. They are live in Redis
        # for seven days at a time, so reading one has to mean recognising the
        # customer, not forgetting them and starting the demo over.
        key_id = known.get("key_id") or known.get("phone")
        if not key_id:
            logger.warning("discarding a user profile with nothing to file it under")
            return None
        # Absent, on a record written before it existed, is anonymous; one in
        # another form is no record at all, and is not quoted.
        member = known.get("web_member")
        if member is not None and not is_web_member(member):
            logger.warning("discarding a user profile whose web chat member cannot be read")
            return None
        return UserProfile(
            **{**known, "key_id": key_id, "history": history, "web_last": _web_last(known.get("web_last"))}
        )
    except (TypeError, ValueError, KeyError):
        logger.warning("discarding an unreadable user profile", exc_info=True)
        return None


def _default_client(url: str):
    # Imported here, not at module scope, so a deployment without the package --
    # or without a Redis at all -- degrades to memory instead of failing to boot.
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


class UserStore:
    """Customer profiles in the shared Redis, with memory as the safety net.

    Nothing here may be allowed to take the demo down. Every Redis call falls
    back to an in-process dictionary on failure, which is exactly how this
    service behaved before Redis existed: profiles live until the container
    restarts. Forgetting sooner is a far smaller loss than a cache getting to
    decide whether the bot can answer at all.

    Both backends hold the same serialised JSON, so a caller cannot come to
    depend on holding a live object -- mutating a profile without calling `save`
    loses the change in memory mode too, rather than only once Redis is on.
    """

    def __init__(
        self,
        redis_url: str,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        client_factory=_default_client,
    ) -> None:
        self._url = redis_url
        self._ttl = ttl_seconds
        self._client_factory = client_factory
        self._client = None
        self._offline_until = 0.0
        self._memory: dict[str, tuple[float, str]] = {}

    def get(self, identifier: str) -> UserProfile | None:
        """The record for this number or user id, or None if it is new to us."""
        raw = self._read(_key(identifier))
        return _deserialise(raw) if raw else None

    def get_or_create(self, identifier: str) -> UserProfile:
        """The record for this identifier, or a blank one for a first-timer.

        Nothing is written until `save`, so a wrong number that says one word
        and leaves does not become a stored customer.

        A web chat visitor's has neither a phone number nor a user id: their
        id is neither, and a number on the record is told to the AI as theirs.
        """
        existing = self.get(identifier)
        if existing is not None:
            return existing
        now = time.time()
        key_id = identity(identifier)
        blank = UserProfile(key_id=key_id, first_seen=now, last_seen=now)
        if is_web_visitor(key_id):
            return blank
        if phone.is_bsuid(key_id):
            blank.user_id = key_id
        else:
            blank.phone = key_id
        return blank

    def save(self, profile: UserProfile, *, only_if_present: bool = False) -> bool:
        """Persist the profile and push its expiry seven days out from now.

        Returns whether this write landed where the next read will look: Redis
        when one is configured, memory when none is. False means it fell back to
        memory, and Redis still has whatever it had -- which is what everyone
        reads again once the store is back. Most callers need not care; one
        that tells another system what changed does (task 42.1). Answered for
        this call, not read off `offline()` afterwards, which another thread's
        failure can flip in between.

        A web chat visitor's expiry is 24 hours out instead (`_ttl_for`).

        `only_if_present` writes only over a record still there (DESIGN_WEB_CHAT.md
        section 13, rule 5): one deleted meanwhile -- a conversation ended
        while its answer was coming -- is not written back, in Redis (one SET
        ... XX, so no delete can fall between a check and the write) or in
        memory. Nothing written is False too.
        """
        profile.last_seen = time.time()
        key = _key(profile.key_id)
        raw = _serialise(profile)
        ttl = _ttl_for(profile.key_id, self._ttl)
        client = self._redis()
        if client is not None:
            try:
                if only_if_present:
                    # None when the key is not there; nothing is written then.
                    return bool(client.set(key, raw, ex=ttl, xx=True))
                client.set(key, raw, ex=ttl)
                return True
            except Exception:
                self._go_offline("write failed")
        if only_if_present and self._memory_read(key) is None:
            return False
        self._memory[key] = (time.time() + ttl, raw)
        return not self._url

    def delete(self, identifier: str) -> bool:
        """Forget the record, in Redis and in memory.

        Returns whether it is gone where the next read will look, as `save`
        answers: False means Redis is configured and the delete did not reach
        it, so the record may still be there.
        """
        key = _key(identifier)
        deleted = not self._url
        client = self._redis()
        if client is not None:
            try:
                client.delete(key)
                deleted = True
            except Exception:
                self._go_offline("delete failed")
        self._memory.pop(key, None)
        return deleted

    def everyone(self, *, limit: int = MAX_ENUMERATED) -> list[UserProfile]:
        """Every customer currently on file. Demo-scale only, and only one caller.

        The console asks it who is in a person's hands (`handover.waiting`), and
        it is answered by reading the records rather than by keeping a second
        list beside them -- two places holding the same truth is how a screen
        ends up saying the bot is silent while the bot is answering.

        A SCAN rather than KEYS, and capped, because this is on a five-second
        poll: cheap over a demo's worth of customers and not something to reach
        for over a real one's.

        Only the customers of the channel the records are filed under now: the
        ones on another channel are other customers.
        """
        prefix = _channel_prefix()
        raws: list[str] = []
        client = self._redis()
        if client is not None:
            try:
                for key in client.scan_iter(match=f"{prefix}*", count=limit):
                    raw = client.get(key)
                    if raw:
                        raws.append(raw)
                    if len(raws) >= limit:
                        break
            except Exception:
                self._go_offline("scan failed")
                raws = []
        if client is None or not raws:
            raws = [
                raw
                for key in list(self._memory)
                if key.startswith(prefix) and (raw := self._memory_read(key)) is not None
            ][:limit]

        found = []
        for raw in raws:
            profile = _deserialise(raw)
            if profile is not None:
                found.append(profile)
        return found

    def offline(self) -> bool:
        """Whether Redis is configured but being skipped after a failure.

        While it is, a read that finds nothing means "not in memory", not "not
        on file": the record may well be in Redis. Most callers do not care --
        a customer forgotten for thirty seconds is the bargain this class makes
        -- but one that reports "nobody holds this visitor" to another system
        does (task 42.1, found by its cold review). Without a Redis at all,
        memory is the whole truth and this is False.
        """
        return bool(self._url) and time.time() < self._offline_until

    def reset(self) -> None:
        """Forget everything held in memory and re-open the connection. Tests."""
        self._memory.clear()
        self._client = None
        self._offline_until = 0.0

    def _read(self, key: str) -> str | None:
        client = self._redis()
        if client is not None:
            try:
                return client.get(key)
            except Exception:
                self._go_offline("read failed")
        return self._memory_read(key)

    def _memory_read(self, key: str) -> str | None:
        entry = self._memory.get(key)
        if entry is None:
            return None
        expires_at, raw = entry
        if expires_at <= time.time():
            # The fallback honours the same seven days. Redis would have dropped
            # this key, and a customer who is stale on one backend should not be
            # remembered on the other.
            del self._memory[key]
            return None
        return raw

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
        logger.warning("user store falling back to memory: %s", reason, exc_info=True)


# An empty REDIS_URL means memory only, which is what the test suite and anyone
# running this without the shared infrastructure get.
user_store = UserStore(settings.redis_url)
