"""The original of a message's photo, voice note, video, sticker or file, kept on disk (CHAT-TASK-146).

DESIGN_FULL_RECORD.md 4.1, M-1 to M-6. Nothing calls this module yet; the
next task wires it into the inbound message, the phone's echo, what we send,
and the startup.

Registering: `media_of` reads what a message carries -- a customer's, a
colleague's echo from the phone, or one we sent, all three the same shape --
and `register` writes one `message_media` row, `pending`, due at once, its
`storage_name` chosen there. It never raises: a row not written is a line of
log, and the message goes on as it would have.

Fetching: `fetch_due` takes the earliest row due, claims it by pushing its
`next_try_at` ten minutes on with a conditional update (so two processes at
once, as during a deploy, never fetch one twice), asks Meta for the download
address and fetches it with the channel's token -- https only, no redirect
followed -- writing it to a temporary file as it comes, which is synced and
renamed before the row is marked `stored`. A row marked `stored`, `failed` or
`too_large` moves its conversation's `updated_at` on, in the same transaction,
so the workbench reads it again; `last_message_at` is not touched. The moment
`now` only picks and claims: every moment written after a download is read
from `clock` there and then, so a conversation moved on during the download is
still moved past.

What does not come is tried again after 1, 5, 15 and 60 minutes, then every 6
hours, and once 6 days have gone since the row was made it is `failed`: Meta
keeps a file 7 days. A disabled channel, or one whose token changed, is tried
the same way. More than 100 MB, as Meta says or as it comes, is `too_large`;
a download is given 5 minutes. Under MEDIA_DIR less than 5 GB left, or no
MEDIA_DIR at all, nothing is claimed and an error is logged, each at most once
in 10 minutes; one customer (channel and `customer_ref`) whose originals
stored today come past 300 MB with this one waits until 00:05 tomorrow, not
counted as an attempt.

Files: MEDIA_DIR/{instance}/{channel id}/{storage_name}, `storage_name` being
`YYYY-MM/` and 32 random hex digits, a download in progress the same and
`.` 8 random hex digits `.part`. MEDIA_DIR itself is never made: not there is
the volume not mounted. What is under it is, directories 0700 and files 0600.

The thread: `start` runs `fetch_due` over and over on a daemon thread, 5
seconds apart when nothing is due, woken by `register`; `stop` lets it finish
the chunk it is writing, at most 5 seconds. A row stopped half way is not an
attempt: its claim lapses and it is taken again. One large file holds up the
rest for at most 5 minutes, accepted.

Logged: a row's id, a channel's id, an error's type and an HTTP status --
never a number, a file name, an address or a token. httpx logs every address
it asks at INFO, so its records, and httpcore's, are dropped while this module
is fetching on that thread, and nobody else's.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from tempfile import mkstemp

import httpx
import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.config import settings
from app.services.whatsapp import GRAPH_API_BASE
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import operations

logger = logging.getLogger(__name__)

KINDS = ("image", "video", "audio", "document", "sticker")
OCTET_STREAM = "application/octet-stream"
# What the first bytes of a stored original can be recognised as; anything
# else is OCTET_STREAM. CHAT-TASK-148 shows these in the page and only these.
RECOGNISED_TYPES = (
    "image/jpeg",
    "image/png",
    "image/webp",
    "audio/ogg",
    "audio/mpeg",
    "audio/aac",
    "audio/mp4",
    "video/mp4",
)

MAX_BYTES = 100 * 1024 * 1024
DAILY_BYTES = 300 * 1024 * 1024
MIN_FREE_BYTES = 5 * 1024 * 1024 * 1024
FETCH_SECONDS = 5 * 60
# Each answer from Meta, within the five minutes.
REQUEST_TIMEOUT_SECONDS = 30.0
SNIFF_BYTES = 16
CLAIM = timedelta(minutes=10)
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=60))
LATER_DELAY = timedelta(hours=6)
GIVE_UP_AFTER = timedelta(days=6)
# When a customer past today's allowance is tried again: tomorrow at this time.
TOMORROW_AT = clock_time(0, 5)
IDLE_SECONDS = 5.0
STOP_SECONDS = 5.0
SAY_EVERY = timedelta(minutes=10)
FILENAME_CHARS = 255
MIME_CHARS = 127
DIR_MODE = 0o700
FILE_MODE = 0o600

# What `fetch_due` came to; None is nothing due, or nothing to be done this round.
STORED = "stored"
FAILED = "failed"
TOO_LARGE = "too_large"
RETRY = "retry"  # not this time; tried again later
POSTPONED = "postponed"  # the customer's allowance for today is used
STOPPED = "stopped"  # `stop` was asked; the claim lapses
TAKEN = "taken"  # another process claimed it first
GONE = "gone"  # the row went, or moved on, during the download: the file is deleted
UNMARKED = "unmarked"  # stored, but the row could not be marked: the file stays, done again later

_MONTH = r"\d{4}-(?:0[1-9]|1[0-2])"
STORAGE_NAME = re.compile(rf"{_MONTH}/[0-9a-f]{{32}}")
PARTIAL_NAME = re.compile(rf"{_MONTH}/[0-9a-f]{{32}}\.[0-9a-f]{{8}}\.part")
# Meta's media ids are digits; anything that would not sit in a URL's path as it is, is not one.
META_ID = re.compile(r"[0-9A-Za-z_-]{1,255}")
TRANSPORT_ERRORS = (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError)

# Replaced by the tests: the moment written after a download, the five minutes, the free space, Meta.
clock = datetime.now
monotonic = time.monotonic
transport: httpx.BaseTransport | None = None


def free_bytes(path: str) -> int:
    return shutil.disk_usage(path).free


# -- where the files are -------------------------------------------------------------------


def instance_dir() -> Path:
    """This instance's directory under MEDIA_DIR; InstanceError when CHATBOT_ENV names none."""
    return Path(settings.media_dir) / tenancy_db.require_env(settings.chatbot_env)


def is_stored_name(name: object) -> bool:
    """Whether `name` is a `storage_name`: `YYYY-MM/` and 32 hex digits, relative to a channel's directory."""
    return isinstance(name, str) and STORAGE_NAME.fullmatch(name) is not None


def is_partial_name(name: object) -> bool:
    """Whether `name` is a download in progress: a `storage_name`, `.`, 8 hex digits and `.part`."""
    return isinstance(name, str) and PARTIAL_NAME.fullmatch(name) is not None


def path_of(channel_id: int, storage_name: str) -> Path:
    """Where the channel's original named `storage_name` is; ValueError for a name that is not ours."""
    if isinstance(channel_id, bool) or not isinstance(channel_id, int) or channel_id <= 0:
        raise ValueError("a channel's id is a positive whole number")
    if not is_stored_name(storage_name):
        raise ValueError("not a storage name of this module's")
    month, name = storage_name.split("/")
    return instance_dir() / str(channel_id) / month / name


def _partial_path(final: Path) -> Path:
    return final.with_name(f"{final.name}.{secrets.token_hex(4)}.part")


def _make_dirs(final: Path) -> None:
    """The instance's, the channel's and the month's directories, 0700; MEDIA_DIR itself must be there."""
    if not os.path.isdir(settings.media_dir):
        raise FileNotFoundError("MEDIA_DIR is not there")
    for directory in (final.parent.parent.parent, final.parent.parent, final.parent):
        try:
            directory.mkdir(mode=DIR_MODE)
        except FileExistsError:
            continue
        os.chmod(directory, DIR_MODE)


def _sync_dir(directory: Path) -> None:
    """The rename on disk too, where the system lets a directory be synced."""
    if os.name != "posix":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# -- what a message carries -----------------------------------------------------------------


@dataclass(frozen=True)
class Media:
    """An original a message carries: its kind, Meta's id, the type and file name it was sent with."""

    kind: str
    meta_media_id: str
    mime_type: str | None = None
    filename: str | None = None


def media_of(message: object) -> Media | None:
    """The original `message` carries; None for any other kind, none, or a shape that does not read.

    A customer's message, a colleague's echo and one we sent all keep it in the
    block named by `type`. Never raises.
    """
    if not isinstance(message, dict):
        return None
    kind = message.get("type")
    if not isinstance(kind, str) or kind not in KINDS:
        return None
    block = message.get(kind)
    if not isinstance(block, dict):
        return None
    media_id = block.get("id")
    if not isinstance(media_id, str) or META_ID.fullmatch(media_id) is None:
        return None
    mime_type = block.get("mime_type")
    mime_type = mime_type.strip() if isinstance(mime_type, str) and mime_type.strip() else None
    filename = block.get("filename")
    filename = filename.strip()[:FILENAME_CHARS] if isinstance(filename, str) and filename.strip() else None
    return Media(kind, media_id, mime_type, filename)


def sniff(head: bytes, kind: str) -> str:
    """The type the first bytes say, one of `RECOGNISED_TYPES`, else OCTET_STREAM; what the sender said is not asked.

    MP4 and M4A are the one container (`ftyp` at bytes 5 to 8): `audio/mp4` for
    an `audio`, `video/mp4` otherwise. QuickTime and 3GP brands, and AMR, are
    not recognised: a browser mostly cannot play them.
    """
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"ID3"):
        return "audio/mpeg"
    if head[4:8] == b"ftyp" and len(head) >= 12:
        brand = head[8:12]
        if brand.startswith(b"qt") or brand.startswith(b"3g"):
            return OCTET_STREAM
        return "audio/mp4" if kind == "audio" else "video/mp4"
    if len(head) >= 2 and head[0] == 0xFF:
        second = head[1]
        # ADTS: twelve bits of sync, then the layer, always 00.
        if second & 0xF6 == 0xF0:
            return "audio/aac"
        # An MPEG audio frame: eleven bits of sync, a version that is not reserved, a layer that is not.
        if second & 0xE0 == 0xE0 and (second >> 3) & 0b11 != 0b01 and (second >> 1) & 0b11 != 0b00:
            return "audio/mpeg"
    return OCTET_STREAM


# -- the rows -------------------------------------------------------------------------------

_REGISTER = sa.text(
    "INSERT INTO message_media (tenant_id, channel_id, chat_message_id, kind, mime_type, filename, storage_name,"
    " meta_media_id, status, attempts, next_try_at, created_at) VALUES (:tenant_id, :channel_id,"
    " :chat_message_id, :kind, :mime_type, :filename, :storage_name, :meta_media_id, 'pending', 0, :now, :now)"
)
_DUE = sa.text(
    "SELECT m.id, m.channel_id, m.kind, m.storage_name, m.meta_media_id, m.attempts, m.next_try_at,"
    " m.created_at, c.customer_ref FROM message_media m JOIN chat_messages c ON c.id = m.chat_message_id"
    " WHERE m.status = 'pending' AND m.next_try_at <= :now ORDER BY m.next_try_at, m.id LIMIT 1"
)
_CLAIM = sa.text(
    "UPDATE message_media SET next_try_at = :until WHERE id = :id AND status = 'pending' AND next_try_at = :seen"
)
_STORED_TODAY = sa.text(
    "SELECT COALESCE(SUM(m.bytes), 0) FROM message_media m JOIN chat_messages c ON c.id = m.chat_message_id"
    " WHERE m.channel_id = :channel_id AND c.customer_ref = :customer_ref AND m.status = 'stored'"
    " AND m.stored_at >= :day AND m.stored_at < :next_day"
)
# A row the daily cleanup has just marked `failed` is stored all the same: the file is there.
_MARK_STORED = sa.text(
    "UPDATE message_media SET status = 'stored', bytes = :bytes, mime_type = :mime_type, stored_at = :at,"
    " next_try_at = NULL WHERE id = :id AND status IN ('pending', 'failed')"
)
_STATUS = sa.text("SELECT status FROM message_media WHERE id = :id")
_AGAIN = sa.text(
    "UPDATE message_media SET attempts = attempts + 1, next_try_at = :next WHERE id = :id AND status = 'pending'"
)
_GIVE_UP = sa.text(
    "UPDATE message_media SET status = 'failed', attempts = attempts + :attempted, next_try_at = NULL"
    " WHERE id = :id AND status = 'pending'"
)
_MARK_TOO_LARGE = sa.text(
    "UPDATE message_media SET status = 'too_large', bytes = :bytes, next_try_at = NULL"
    " WHERE id = :id AND status = 'pending'"
)
_HOLD = sa.text("UPDATE message_media SET next_try_at = :next WHERE id = :id AND status = 'pending'")
# Only later: a conversation already moved past `at` keeps its moment.
_TOUCH = sa.text(
    "UPDATE customer_conversation SET updated_at = GREATEST(updated_at, :at)"
    " WHERE channel_id = :channel_id AND customer_ref = :customer_ref"
)
# What a row may be, after a download nobody could mark, for its file to stay.
_KEEPS_FILE = ("pending", "failed", "stored")


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _registered_type(mime_type: object) -> str:
    if isinstance(mime_type, str) and 0 < len(mime_type) <= MIME_CHARS:
        return mime_type
    return OCTET_STREAM


def register(chat_message_id: int, channel: resolve.ResolvedChannel, media: Media, now: datetime) -> bool:
    """One `pending` row for `media` of the message, due at `now`; False, and a line of log, when it was not written."""
    try:
        at = _moment(now)
        params = {
            "tenant_id": channel.tenant_id,
            "channel_id": channel.id,
            "chat_message_id": chat_message_id,
            "kind": media.kind,
            "mime_type": _registered_type(media.mime_type),
            "filename": media.filename,
            "storage_name": f"{at:%Y-%m}/{secrets.token_hex(16)}",
            "meta_media_id": media.meta_media_id,
            "now": at,
        }
        operations.transaction(tenancy_db.runtime_engine(), lambda connection: connection.execute(_REGISTER, params))
    except Exception as error:  # the message goes on without its original
        logger.error(
            "An original on channel %s was not registered (%s)", getattr(channel, "id", None), type(error).__name__
        )
        return False
    _wake.set()
    return True


# -- the guards -----------------------------------------------------------------------------

# Which error was last logged when, so that each is said at most once in SAY_EVERY.
_last_said: dict[str, datetime] = {}


def _say(key: str, message: str) -> None:
    at = clock()
    last = _last_said.get(key)
    if last is None or at - last >= SAY_EVERY or at < last:
        logger.error(message)
        _last_said[key] = at


def _disk_ready() -> bool:
    """Whether MEDIA_DIR is there with 5 GB left; if not, an error, at most once in 10 minutes each."""
    root = settings.media_dir
    if not os.path.isdir(root):
        _say("missing", "MEDIA_DIR is not there (is the volume mounted?); no original is fetched")
        return False
    try:
        free = free_bytes(root)
    except OSError as error:
        _say("missing", f"MEDIA_DIR cannot be read ({type(error).__name__}); no original is fetched")
        return False
    if free < MIN_FREE_BYTES:
        _say("full", "Less than 5 GB is left under MEDIA_DIR; no original is fetched until there is more")
        return False
    return True


# -- fetching -------------------------------------------------------------------------------


class _NotFetched(Exception):
    """Not this time; `reason` is an error's type or a status, nothing else."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _TooLarge(Exception):
    """Past MAX_BYTES; `reported` is Meta's size when that is what said so, else None."""

    def __init__(self, reported: int | None):
        super().__init__()
        self.reported = reported


class _OverToday(Exception):
    """The customer's originals stored today would come past DAILY_BYTES with this one."""


class _Stopped(Exception):
    """`stop` was asked between two chunks."""


@dataclass(frozen=True)
class Fetched:
    size: int
    mime_type: str


# Per thread: whether httpx's records are dropped, and the thread's stop request (none on a caller's own thread).
_local = threading.local()


class _QuietWhileFetching(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not getattr(_local, "quiet", False)


_QUIET = _QuietWhileFetching()
# The loggers that write the records: a filter on a logger holds only for records made on it.
HTTP_LOGGERS = (
    "httpx",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)
for _name in HTTP_LOGGERS:
    if _QUIET not in logging.getLogger(_name).filters:
        logging.getLogger(_name).addFilter(_QUIET)


@contextmanager
def _quiet() -> Iterator[None]:
    before = getattr(_local, "quiet", False)
    _local.quiet = True
    try:
        yield
    finally:
        _local.quiet = before


def _size(value: object) -> int | None:
    """A size as Meta or a header gives it, a whole number or its digits; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


def _https(url: str) -> bool:
    try:
        parsed = httpx.URL(url)
    except (httpx.InvalidURL, TypeError, ValueError):
        return False
    return parsed.scheme == "https" and bool(parsed.host)


def _past(deadline: float) -> None:
    if monotonic() > deadline:
        raise _NotFetched("timed out")


def _stop_asked() -> bool:
    stopping = getattr(_local, "stopping", None)
    return stopping is not None and stopping.is_set()


def _write(out, chunk: bytes) -> None:
    view = memoryview(chunk)
    while view:
        view = view[out.write(view):]


def _download(
    channel: resolve.ResolvedChannel, meta_media_id: str, kind: str, final: Path, room: int | None = None
) -> Fetched:
    """The original into `final`, through a temporary file beside it; `room` is what today still allows, None no limit.

    Raises `_NotFetched`, `_TooLarge`, `_OverToday` or `_Stopped`, the
    temporary file deleted and `final` untouched.
    """
    deadline = monotonic() + FETCH_SECONDS
    headers = {"Authorization": f"Bearer {channel.business_token}"}
    with _quiet(), httpx.Client(
        transport=transport, follow_redirects=False, timeout=REQUEST_TIMEOUT_SECONDS
    ) as client:
        try:
            answer = client.get(f"{GRAPH_API_BASE}/{meta_media_id}", headers=headers)
        except TRANSPORT_ERRORS as error:
            raise _NotFetched(type(error).__name__) from None
        if answer.status_code != 200:
            raise _NotFetched(f"status {answer.status_code}")
        try:
            meta = answer.json()
        except ValueError:
            raise _NotFetched("not JSON") from None
        url = meta.get("url") if isinstance(meta, dict) else None
        if not isinstance(url, str) or not _https(url):
            raise _NotFetched("no https address")
        reported = _size(meta.get("file_size"))
        if reported is not None and reported > MAX_BYTES:
            raise _TooLarge(reported)
        if reported is not None and room is not None and reported > room:
            raise _OverToday()
        _past(deadline)
        _make_dirs(final)
        return _stream(client, url, headers, kind, final, room, deadline)


def _stream(
    client: httpx.Client, url: str, headers: dict, kind: str, final: Path, room: int | None, deadline: float
) -> Fetched:
    partial = _partial_path(final)
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), FILE_MODE)
    renamed = False
    written = 0
    head = b""
    try:
        with open(fd, "wb", buffering=0) as out:
            try:
                with client.stream("GET", url, headers={**headers, "Accept-Encoding": "identity"}) as response:
                    if response.status_code != 200:
                        raise _NotFetched(f"status {response.status_code}")
                    expected = _size(response.headers.get("content-length"))
                    if expected is not None and expected > MAX_BYTES:
                        raise _TooLarge(None)
                    # As they come off the connection, each one read at most 64 KB at a time: no chunk
                    # size here, which would hold them back until that many had gathered.
                    for chunk in response.iter_bytes():
                        written += len(chunk)
                        if written > MAX_BYTES:
                            raise _TooLarge(None)
                        if room is not None and written > room:
                            raise _OverToday()
                        if len(head) < SNIFF_BYTES:
                            head += chunk[: SNIFF_BYTES - len(head)]
                        _write(out, chunk)
                        if _stop_asked():
                            raise _Stopped()
                        _past(deadline)
                    whole = "content-encoding" in response.headers or expected is None or written == expected
                    if not whole:
                        raise _NotFetched("cut short")
            except TRANSPORT_ERRORS as error:
                raise _NotFetched(type(error).__name__) from None
            os.fsync(out.fileno())
        os.replace(partial, final)
        renamed = True
    finally:
        if not renamed:
            try:
                partial.unlink(missing_ok=True)
            except OSError as error:
                logger.error("A temporary original could not be deleted (%s)", type(error).__name__)
    _sync_dir(final.parent)
    return Fetched(written, sniff(head, kind))


def retry_delay(attempts: int) -> timedelta:
    """How long after its `attempts`-th failure a row is tried again."""
    return RETRY_DELAYS[attempts - 1] if 1 <= attempts <= len(RETRY_DELAYS) else LATER_DELAY


def _finish(engine: Engine, row, statement: sa.TextClause, params: dict, at: datetime) -> bool:
    """`statement` on the row and, when it changed it, the conversation moved on to `at`; one transaction."""

    def work(connection: Connection) -> bool:
        changed = connection.execute(statement, {"id": row["id"], **params}).rowcount
        if changed and row["customer_ref"] is not None:
            connection.execute(
                _TOUCH, {"at": at, "channel_id": row["channel_id"], "customer_ref": row["customer_ref"]}
            )
        return bool(changed)

    return operations.transaction(engine, work)


def _give_up(engine: Engine, row, at: datetime, attempted: int) -> str:
    _finish(engine, row, _GIVE_UP, {"attempted": attempted}, at)
    logger.warning("The original %s on channel %s was not fetched in 6 days: failed", row["id"], row["channel_id"])
    return FAILED


def _retry(engine: Engine, row, reason: str) -> str:
    at = _moment(clock())
    if at - row["created_at"] >= GIVE_UP_AFTER:
        return _give_up(engine, row, at, 1)
    attempts = row["attempts"] + 1
    operations.transaction(
        engine, lambda connection: connection.execute(_AGAIN, {"id": row["id"], "next": at + retry_delay(attempts)})
    )
    logger.warning(
        "The original %s on channel %s was not fetched (%s); tried again later", row["id"], row["channel_id"], reason
    )
    return RETRY


def _postpone(engine: Engine, row) -> str:
    at = _moment(clock())
    if at - row["created_at"] >= GIVE_UP_AFTER:
        return _give_up(engine, row, at, 0)
    tomorrow = datetime.combine(at.date() + timedelta(days=1), TOMORROW_AT)
    operations.transaction(engine, lambda connection: connection.execute(_HOLD, {"id": row["id"], "next": tomorrow}))
    logger.info(
        "The original %s on channel %s waits until tomorrow: the customer's originals today come past the limit",
        row["id"],
        row["channel_id"],
    )
    return POSTPONED


def _too_large(engine: Engine, row, reported: int | None) -> str:
    at = _moment(clock())
    size = reported if reported is not None and reported > MAX_BYTES else None
    _finish(engine, row, _MARK_TOO_LARGE, {"bytes": size}, at)
    logger.info("The original %s on channel %s is past 100 MB: too large", row["id"], row["channel_id"])
    return TOO_LARGE


def _room_today(engine: Engine, row) -> int | None:
    """What the customer's originals stored today leave of DAILY_BYTES; None for a message with no customer."""
    if row["customer_ref"] is None:
        return None
    day = datetime.combine(clock().date(), clock_time())
    with engine.connect() as connection:
        stored = connection.execute(
            _STORED_TODAY,
            {
                "channel_id": row["channel_id"],
                "customer_ref": row["customer_ref"],
                "day": day,
                "next_day": day + timedelta(days=1),
            },
        ).scalar()
    return DAILY_BYTES - int(stored or 0)


def _store(engine: Engine, row, final: Path, fetched: Fetched) -> str:
    at = _moment(clock())
    try:
        marked = _finish(
            engine, row, _MARK_STORED, {"bytes": fetched.size, "mime_type": fetched.mime_type, "at": at}, at
        )
        if not marked:
            with engine.connect() as connection:
                status = connection.execute(_STATUS, {"id": row["id"]}).scalar()
    except (sa.exc.SQLAlchemyError, tenancy_db.InstanceError) as error:
        # The file stays; the claim lapses and the next download writes over it.
        logger.error(
            "The original %s on channel %s is stored but its row was not marked (%s)",
            row["id"],
            row["channel_id"],
            type(error).__name__,
        )
        return UNMARKED
    if marked:
        logger.info("The original %s on channel %s is stored", row["id"], row["channel_id"])
        return STORED
    if status in _KEEPS_FILE:
        return STORED if status == "stored" else UNMARKED
    final.unlink(missing_ok=True)
    logger.info("The original %s on channel %s went during its download; its file is deleted", row["id"], row["channel_id"])
    return GONE


def _fetch(engine: Engine, row) -> str:
    try:
        final = path_of(row["channel_id"], row["storage_name"])
        channel = resolve.channel_by_id(row["channel_id"])
        if channel is None:
            raise _NotFetched("no channel")
        fetched = _download(channel, row["meta_media_id"], row["kind"], final, room=_room_today(engine, row))
    except _Stopped:
        logger.info("Fetching the original %s on channel %s was stopped", row["id"], row["channel_id"])
        return STOPPED
    except _TooLarge as large:
        return _too_large(engine, row, large.reported)
    except _OverToday:
        return _postpone(engine, row)
    except _NotFetched as error:
        return _retry(engine, row, error.reason)
    except Exception as error:  # a channel unreadable, the disk, the database: all not this time
        return _retry(engine, row, type(error).__name__)
    return _store(engine, row, final, fetched)


def _due(engine: Engine, now: datetime):
    with engine.connect() as connection:
        return connection.execute(_DUE, {"now": now}).mappings().first()


def fetch_due(now: datetime) -> str | None:
    """Fetch one original due at `now`, the earliest first; what it came to, None when there was nothing to do.

    Nothing is claimed when MEDIA_DIR is not there or has less than 5 GB left.
    A database that cannot be read is raised.
    """
    if not _disk_ready():
        return None
    now = _moment(now)
    engine = tenancy_db.runtime_engine()
    row = _due(engine, now)
    if row is None:
        return None
    claimed = operations.transaction(
        engine,
        lambda connection: connection.execute(
            _CLAIM, {"id": row["id"], "seen": row["next_try_at"], "until": now + CLAIM}
        ).rowcount,
    )
    if not claimed:
        return TAKEN
    return _fetch(engine, row)


# -- the thread -----------------------------------------------------------------------------

_wake = threading.Event()
_thread_lock = threading.Lock()
_thread: threading.Thread | None = None
_stopping = threading.Event()


def _run(stopping: threading.Event) -> None:
    _local.stopping = stopping
    while not stopping.is_set():
        _wake.clear()
        try:
            outcome = fetch_due(clock())
        except Exception as error:  # the next round tries again
            logger.error("Fetching an original failed (%s)", type(error).__name__)
            outcome = None
        if outcome is None and not stopping.is_set():
            _wake.wait(IDLE_SECONDS)


def start() -> threading.Thread | None:
    """The fetching thread, started when MEDIA_STORE_ENABLED is on and none runs; None when it is off."""
    global _thread, _stopping
    if not settings.media_store_enabled:
        return None
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        _stopping = threading.Event()
        _thread = threading.Thread(target=_run, args=(_stopping,), name="message-media", daemon=True)
        _thread.start()
        return _thread


def stop() -> None:
    """Stop the thread after the chunk it is writing; waits at most STOP_SECONDS."""
    global _thread
    with _thread_lock:
        thread, _thread = _thread, None
        _stopping.set()
    _wake.set()
    if thread is not None:
        thread.join(STOP_SECONDS)


def check_configuration() -> None:
    """Off, nothing; on, InstanceError unless MEDIA_DIR is a directory a file can be written in."""
    if not settings.media_store_enabled:
        return
    root = settings.media_dir
    if not os.path.isdir(root):
        raise tenancy_db.InstanceError(
            "MEDIA_STORE_ENABLED is on but MEDIA_DIR is not a directory: is the volume mounted?"
        )
    try:
        fd, name = mkstemp(prefix=".write-check-", dir=root)
        os.close(fd)
        os.unlink(name)
    except OSError as error:
        raise tenancy_db.InstanceError(
            f"MEDIA_STORE_ENABLED is on but nothing can be written under MEDIA_DIR ({type(error).__name__})"
        ) from None
