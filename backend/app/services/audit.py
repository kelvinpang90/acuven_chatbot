from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.config import settings
from app.services.clock import sql_timestamp
from app.services.mysql_url import connect as _default_connect
from app.services.mysql_url import dsn as _mysql_dsn
from app.tenancy import resolve

if TYPE_CHECKING:
    from app.services.user_store import UserProfile

logger = logging.getLogger(__name__)

WHATSAPP = "whatsapp"
# The two web channels, kept apart: `web` is the operator's own chat page, a
# demo of the bots; `webchat` is the window embedded on a tenant's website,
# whose visitors' conversations are kept for good, never by the retention
# (DESIGN_WEB_CHAT.md K-3, 4.3).
WEB = "web"
WEBCHAT = "webchat"

# How a customer's words reached us. Worth a column of its own because "they
# spoke it" and "they tapped it off a list" are two of the things a demo is
# meant to prove, and by the time a message is recorded they all look alike --
# a voice note is transcribed into plain text before anything downstream sees
# it, a list tap is resolved into the sentence it stands for, and a photo or a
# PDF is left behind as the line that stood in for it.
TEXT = "text"
VOICE = "voice"
INTERACTIVE = "interactive"
IMAGE = "image"
DOCUMENT = "document"
# The kinds nothing downstream reads, filed since every message is
# (DESIGN_FULL_RECORD F-6); `other` is any kind Meta sends that we do not know.
VIDEO = "video"
STICKER = "sticker"
LOCATION = "location"
CONTACTS = "contacts"
REACTION = "reaction"
OTHER = "other"
# Not how a customer's words reached us but who wrote the reply: the one row type
# where "assistant" is a person at the console rather than the model. The
# customer cannot tell the difference, which is the point of task 20 -- so this
# column is the only place the difference is kept at all.
HUMAN = "human"
# The same, typed by an agent in the CRM's inbox rather than at the console
# (task 41.3). Which agent is on the `crm.reply` tool row beside it: this column
# is sixteen characters, and a name is not a kind of source.
CRM_AGENT = "crm_agent"

# The console's ring buffer holds 200 events and forgets them on restart; this is
# the copy that outlives the demo. Long values are still capped, because one
# runaway tool output should cost its own row's tail, not the row.
MAX_CONTENT_CHARS = 64_000
MAX_TOOL_OUTPUT_CHARS = 64_000

# Same posture as the user store: once writing has failed, stop paying the
# timeout on every message and try again in half a minute.
RETRY_AFTER_SECONDS = 30.0

# The three tables are the migrations' (0001 builds them, 0003 adds whose tenant,
# channel and customer each row is); nothing here creates them (Q-15). A
# database without them fails a write like any other: one warning, the row
# dropped, another try in half a minute.


def new_conversation_id() -> str:
    return str(uuid.uuid4())


@dataclass
class Turn:
    """Who this exchange belongs to, for as long as it is being handled.

    A tool call knows its own name and arguments but not whose conversation it is
    in -- the console has emitted them without an owner since task 3, which is
    exactly why its feed cannot be filed. Carrying the owner in a ContextVar
    keeps `events.emit` and the tool functions untouched: production handles each
    inbound message in its own context (a threadpool call or an asyncio task,
    both of which copy one), so two customers writing at once cannot see each
    other's turn.
    """

    conversation_id: str
    key_id: str
    channel: str
    bot_id: str
    # The row a tool call or a usage line hangs off: the customer message being
    # answered. Set when that message is written -- or, for one filed on
    # arrival, when the turn opens -- so anything recorded before then is
    # unattached rather than attached to the wrong turn.
    message_id: int | None = None
    # The tenant and channel the turn is served on (CHAT-TASK-017), from
    # `resolve.turn_channel()`. None outside a turn on a channel, and the rows
    # are written all the same. Whose customer it is goes in as `key_id`.
    tenant_id: int | None = None
    channel_id: int | None = None


_turn: ContextVar[Turn | None] = ContextVar("audit_turn", default=None)


@dataclass
class _Arrival:
    """The row a customer's message was filed as the moment it arrived (DESIGN_FULL_RECORD F-1, F-2).

    Per message, not per turn: handling one message opens and closes several
    turns, and each of them that records the customer's words means this row.
    `rewrite` is decided when it is filed, never read off the source -- a form
    and a tapped button are both `interactive`, and only the form's row takes
    the sentence it comes to. `row_id` is None while nothing is written.
    """

    content: str
    source: str
    rewrite: bool
    row_id: int | None = None


_arrival: ContextVar[_Arrival | None] = ContextVar("audit_arrival", default=None)


def begin(*, conversation_id: str, key_id: str, channel: str, bot_id: str) -> None:
    served = resolve.turn_channel()
    arrival = _arrival.get()
    _turn.set(
        Turn(
            conversation_id=conversation_id,
            key_id=key_id,
            channel=channel,
            bot_id=bot_id,
            # So a turn that never records the customer's words again -- they
            # are on file already -- still hangs its tool calls and usage there.
            message_id=arrival.row_id if arrival else None,
            tenant_id=served.tenant_id if served else None,
            channel_id=served.id if served else None,
        )
    )


def begin_for(profile: "UserProfile", channel: str) -> None:
    """Open a turn for this customer, minting a conversation id if they have none.

    Both channels come through here so that "when does a customer get a
    conversation id" is answered once. It has to cope with a profile that
    predates the audit log -- those are live in Redis for seven days at a time --
    which is why the id is filled in on use rather than only at creation.

    The caller still has to `user_store.save(profile)` for a minted id to
    outlive the request; a turn that is never saved simply files its rows under
    an id nothing else refers to, which is a worse transcript, not a wrong one.
    """
    if not profile.conversation_id:
        profile.conversation_id = new_conversation_id()
    begin(
        conversation_id=profile.conversation_id,
        key_id=profile.key_id,
        channel=channel,
        bot_id=profile.bot_id or "",
    )


def close() -> None:
    _turn.set(None)


def current() -> Turn | None:
    return _turn.get()


class AuditStore:
    """Every message, tool call and token bill, on disk, for as long as we keep it.

    Deliberately unlike `user_store` in one respect: there is no in-memory
    fallback. A profile held in memory still does its job -- the bot remembers
    the customer until the container restarts -- but an audit row held in memory
    is a record that will be lost while looking like it was kept. If MySQL is
    down the row is dropped and the log says so.

    What they share is the rule that matters: nothing here may take the demo
    down. Every call is wrapped, every failure opens a circuit for half a minute,
    and the caller is never told, because there is nothing a caller could do
    about it in the middle of answering a customer.

    One connection behind one lock. FastAPI runs these sync paths on its
    threadpool and a PyMySQL connection is not thread-safe, so the choice is a
    pool, a connection per thread, or a lock. At demo volume -- the busiest
    moment this has to survive is three people in a room writing at once, each
    costing a few sub-millisecond inserts -- the lock is the one with no moving
    parts.
    """

    def __init__(self, url: str, connect=None) -> None:
        self._url = url
        self._connect = connect or _default_connect
        self._lock = threading.Lock()
        self._conn = None
        self._offline_until = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self._url)

    def record_message(
        self,
        *,
        turn: Turn,
        role: str,
        content: str,
        source: str = TEXT,
        at: float | None = None,
    ) -> int | None:
        """Write one side of an exchange; returns its row id, or None if unwritten."""
        return self._write(*_message_insert(turn, role, content, source, at))

    def record_arrival(
        self, *, turn: Turn, content: str, source: str, at: float | None = None
    ) -> int | None:
        """Write a customer's message as it arrives; its row id, or None if unwritten (F-3).

        The one write tried twice: a connection that went stale between two
        messages is opened again and the row written on it. Failing twice, or
        with the log already down, it is dropped as any other row is, and the
        circuit opened.
        """
        return self._write_twice(*_message_insert(turn, "user", content, source, at))

    def update_message(
        self, *, turn: Turn, row_id: int, content: str | None = None, source: str | None = None
    ) -> None:
        """Move row `row_id` to `turn`'s conversation and demo; its words and source too, when given."""
        if content is None:
            self._write(
                "UPDATE chat_messages SET conversation_id = %s, bot_id = %s WHERE id = %s AND key_id = %s",
                (turn.conversation_id, turn.bot_id, row_id, turn.key_id),
            )
            return
        self._write(
            "UPDATE chat_messages SET conversation_id = %s, bot_id = %s, content = %s, source = %s"
            " WHERE id = %s AND key_id = %s",
            (turn.conversation_id, turn.bot_id, content[:MAX_CONTENT_CHARS], source, row_id, turn.key_id),
        )

    def record_tool_call(
        self,
        *,
        turn: Turn,
        tool: str,
        tool_use_id: str,
        input: dict | None,
        output: str | None,
        duration_ms: int | None,
        status: str,
        at: float | None = None,
    ) -> None:
        self._write(
            "INSERT INTO tool_calls"
            " (conversation_id, key_id, message_id, tool, tool_use_id, input, output,"
            "  duration_ms, status, created_at, tenant_id, channel_id, customer_ref)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                turn.conversation_id,
                turn.key_id,
                turn.message_id,
                tool[:64],
                tool_use_id[:64],
                _json_or_none(input),
                None if output is None else output[:MAX_TOOL_OUTPUT_CHARS],
                duration_ms,
                status,
                _timestamp(at),
                *_owner(turn),
            ),
        )

    def record_usage(
        self,
        *,
        turn: Turn,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_write_tokens: int,
        cache_read_tokens: int,
        cost_myr: float,
        at: float | None = None,
    ) -> None:
        self._write(
            "INSERT INTO model_usage"
            " (conversation_id, key_id, message_id, bot_id, model, input_tokens,"
            "  output_tokens, cache_write_tokens, cache_read_tokens, cost_myr, created_at,"
            "  tenant_id, channel_id, customer_ref)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                turn.conversation_id,
                turn.key_id,
                turn.message_id,
                turn.bot_id,
                model[:64],
                input_tokens,
                output_tokens,
                cache_write_tokens,
                cache_read_tokens,
                cost_myr,
                _timestamp(at),
                *_owner(turn),
            ),
        )

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        """Read rows back. Returns [] when the log is off or unreachable."""
        import pymysql.cursors

        with self._lock:
            conn = self._connection()
            if conn is None:
                return []
            try:
                with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                    cursor.execute(sql, params)
                    return list(cursor.fetchall())
            except Exception as failure:
                self._go_offline("read failed", failure)
                return []

    def reset(self) -> None:
        """Drop the connection and re-close the circuit. Tests."""
        with self._lock:
            self._conn = None
            self._offline_until = 0.0

    def _write(self, sql: str, params: tuple) -> int | None:
        with self._lock:
            conn = self._connection()
            if conn is None:
                return None
            try:
                with conn.cursor() as cursor:
                    cursor.execute(sql, params)
                    return cursor.lastrowid
            except Exception as failure:
                self._go_offline("write failed", failure)
                return None

    def _write_twice(self, sql: str, params: tuple) -> int | None:
        """`_write`, connecting afresh and trying once more if the first try fails.

        Not tried at all while the circuit is open. The second failure opens
        it, with `_go_offline`'s line, and one more of its own at error that
        names the kind of failure only: nothing of the customer's.
        """
        with self._lock:
            if not self._url or time.time() < self._offline_until:
                return None
            failure: Exception | None = None
            for _ in range(2):
                try:
                    conn = self._open()
                    if conn is None:
                        return None
                    with conn.cursor() as cursor:
                        cursor.execute(sql, params)
                        return cursor.lastrowid
                except Exception as error:
                    failure = error
                    self._conn = None
            self._go_offline("write failed", failure)
            logger.error(
                "a customer's message was not filed on arrival, twice (%s)", type(failure).__name__
            )
            return None

    def _open(self):
        """The connection, pinged; None for a URL that will never work. Raises what connecting
        or pinging raised. Holds the lock."""
        if self._conn is None:
            dsn = _mysql_dsn(self._url, feature="the audit log")
            if dsn is None:
                self._offline_until = float("inf")
                return None
            self._conn = self._connect(dsn)
        self._conn.ping(reconnect=True)
        return self._conn

    def _connection(self):
        """A usable connection, or None meaning "drop this row". Holds the lock."""
        if not self._url or time.time() < self._offline_until:
            return None
        if self._conn is None:
            dsn = _mysql_dsn(self._url, feature="the audit log")
            if dsn is None:
                # A malformed URL will not fix itself in thirty seconds, so this
                # one stays down until the process restarts with a good one.
                self._offline_until = float("inf")
                return None
            try:
                self._conn = self._connect(dsn)
            except Exception as failure:
                self._go_offline("could not connect", failure)
                return None
        try:
            # Cheap, and the alternative is losing the first row after every idle
            # period longer than MySQL's wait_timeout -- which, between two
            # demos, is every one of them.
            self._conn.ping(reconnect=True)
        except Exception as failure:
            self._go_offline("ping failed", failure)
            return None
        return self._conn

    def _go_offline(self, reason: str, failure: Exception | None = None) -> None:
        """Stop trying for half a minute, and say why in one line.

        One line, not a traceback. The driver's own message is the whole
        diagnosis -- `(1045, "Access denied for user ...")` says more than the
        eleven frames above it -- and a stack dump per failure buries the demo's
        own log lines, which are what anyone reading this file came for. The
        frames were never actionable: they are always the same path through
        pymysql.
        """
        self._conn = None
        self._offline_until = time.time() + RETRY_AFTER_SECONDS
        logger.warning(
            "audit log unavailable, dropping rows: %s%s",
            reason,
            f": {failure}" if failure else "",
        )


# This log's own name for it, kept because every call site and two tests already
# use it. The rule it carries moved to services/clock.py in task 23, where the
# verticals share it rather than keeping a second copy to drift from.
_timestamp = sql_timestamp


def _message_insert(turn: Turn, role: str, content: str, source: str, at: float | None) -> tuple[str, tuple]:
    """The INSERT of one chat message, and its values."""
    return (
        "INSERT INTO chat_messages"
        " (conversation_id, key_id, channel, bot_id, role, content, source, created_at,"
        "  tenant_id, channel_id, customer_ref)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            turn.conversation_id,
            turn.key_id,
            turn.channel,
            turn.bot_id,
            role,
            content[:MAX_CONTENT_CHARS],
            source,
            _timestamp(at),
            *_owner(turn),
        ),
    )


def _owner(turn: Turn) -> tuple[int | None, int | None, str]:
    """The last three values of every INSERT: tenant_id, channel_id, customer_ref."""
    return (turn.tenant_id, turn.channel_id, turn.key_id)


def _json_or_none(value: dict | None) -> str | None:
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        # A tool argument that will not serialise should cost its own column, not
        # the row that says the tool was called at all.
        logger.warning("could not serialise tool input for the audit log", exc_info=True)
        return None


# An empty MYSQL_URL means the audit log is off, which is what the test suite and
# anyone running this without the shared infrastructure get.
audit_store = AuditStore(settings.mysql_url)


def arrive(content: str, source: str, *, rewrite: bool) -> int | None:
    """File the customer's message as it arrives, against the turn in flight (F-1); kept for the message.

    `rewrite`: a later step's words take the row's place -- a voice note's
    transcript, the sentence a form comes to. Otherwise the words filed here
    stay the row's, whatever a later step records: a location sent at the menu
    is not overwritten by the menu's line for it. Kept even when nothing could
    be written, so the later step's row has these words too (F-3).

    Returns the row's id, None when nothing was written (CHAT-TASK-147).
    """
    arrival = _Arrival(content=content, source=source, rewrite=rewrite)
    _arrival.set(arrival)
    turn = _turn.get()
    if turn is None or not audit_store.enabled:
        return None
    arrival.row_id = audit_store.record_arrival(turn=turn, content=content, source=source)
    return arrival.row_id


def forget_arrival() -> None:
    """No message's row any more: at the start of handling one, and when it is done."""
    _arrival.set(None)


def record_message(role: str, content: str, source: str = TEXT) -> int | None:
    """File one message against the turn in flight. Does nothing outside one.

    The customer's words, with their message filed on arrival: that row, moved
    to this turn's conversation and demo, and given these words only where it
    was to be (`arrive`). Without one -- the web chat, or a write that failed
    -- a row of its own, as ever.

    Returns the id of the row the message is, None when none was written
    (CHAT-TASK-147); a caller that has no use for it ignores it.
    """
    turn = _turn.get()
    if turn is None or not audit_store.enabled:
        return None
    arrival = _arrival.get() if role == "user" else None
    if arrival is not None and not arrival.rewrite:
        content, source = arrival.content, arrival.source
    if arrival is not None and arrival.row_id is not None:
        if arrival.rewrite:
            audit_store.update_message(turn=turn, row_id=arrival.row_id, content=content, source=source)
        else:
            audit_store.update_message(turn=turn, row_id=arrival.row_id)
        # Whatever the update changed: a row whose words did not change is
        # still this one, and MySQL counts it as no row affected.
        turn.message_id = arrival.row_id
        return arrival.row_id
    row_id = audit_store.record_message(turn=turn, role=role, content=content, source=source)
    if row_id is not None:
        turn.message_id = row_id
        if arrival is not None:
            arrival.row_id = row_id
    return row_id


def record_tool_call(
    *,
    tool: str,
    tool_use_id: str,
    input: dict | None = None,
    output: str | None = None,
    duration_ms: int | None = None,
    status: str = "ok",
) -> None:
    turn = _turn.get()
    if turn is None or not audit_store.enabled:
        return
    audit_store.record_tool_call(
        turn=turn,
        tool=tool,
        tool_use_id=tool_use_id,
        input=input,
        output=output,
        duration_ms=duration_ms,
        status=status,
    )


def record_usage(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_write_tokens: int,
    cache_read_tokens: int,
    cost_myr: float,
) -> None:
    """File one API call's bill. One row per call, not per reply.

    A reply that runs a tool loop makes several calls, each resending the whole
    prompt. Rows per call sum back to a total; a total cannot be taken apart into
    calls -- and "how many round trips did that answer take" is the question the
    console is trying to answer on screen.
    """
    turn = _turn.get()
    if turn is None or not audit_store.enabled:
        return
    audit_store.record_usage(
        turn=turn,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_write_tokens=cache_write_tokens,
        cache_read_tokens=cache_read_tokens,
        cost_myr=cost_myr,
    )
