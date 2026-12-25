"""The originals' part of the daily cleanup (CHAT-TASK-149, DESIGN_FULL_RECORD.md 4.4).

retention.py calls these, and nothing else does; it says when, on which
instance, in what order and within what time. MEDIA_STORE_ENABLED is not asked:
what is due goes, the switch off or on (M-7). Every file's path, and every
judgement of a name, is services/message_media.py's (CHAT-TASK-146): its
`instance_dir`, `path_of`, `is_stored_name` and `is_partial_name`, nothing else.
A file already not there is deleted, so one deleted half-way is not left for
tomorrow day after day.

- `message_files`: the originals of a batch of 9's messages, deleted before the
  messages are; the messages whose file could not be are given back, to be
  kept and left out of the day's next reads.
- `expire` (12, the demo's alone): `stored` rows made before `EXPIRE_AFTER`
  (from when the message came, not when its original did): the file deleted,
  then the row `expired`; the message's row stays (K-3). A file not deleted
  keeps its row `stored` until tomorrow. The conversation's row is not moved:
  4.1 moves it for three statuses only, and a page open shows `expired` once
  the conversation is opened again.
- `give_up` (13): `pending` rows made before `GIVE_UP_AFTER`, `failed`, each in
  a transaction of its own that moves its conversation's `updated_at` on to the
  moment read there and then, never back, as 146 does; `last_message_at` is not
  touched. One being downloaded is marked too, and the download marks it
  `stored` when it is done, accepted.
- `sweep_files` (14): under this instance's directory, `{channel id}/{YYYY-MM}/`
  and nothing else, the files of ours last modified before `UNCLAIMED_AFTER`
  whose row is not there or is neither `pending` nor `stored`, asked of the
  database `NAMES` at a time, none of a batch deleted when it cannot be asked;
  and a download's temporary file as old, row or none. Anything else --
  symbolic links, other names, other directories -- is left and counted. No
  MEDIA_DIR, or no directory of this instance's, is no files.

12 and 13 read the smallest ids first, `batch` rows at a time and at most
`batches` times a day, the condition once more in the UPDATE; 14 has no ceiling
of its own. All three look at `out_of_time` before each batch, 13 before each
row too and 14 before each file; then they stop and say they are not finished.
Logged: counts, rows' and channels' ids and errors' types -- never a number nor
a customer's file name.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.config import settings
from app.services import message_media
from app.workbench import operations

logger = logging.getLogger(__name__)

# How long the demo keeps an original (K-3), how long one may stay `pending` (M-4),
# how old a file nobody claims has to be.
EXPIRE_AFTER = timedelta(days=90)
GIVE_UP_AFTER = message_media.GIVE_UP_AFTER
UNCLAIMED_AFTER = timedelta(days=1)
# The files' names asked of the database at once.
NAMES = 500
# A month's directory is one that a storage name can begin with.
_ANY_NAME = "0" * 32

# Replaced by the tests: the moment a conversation is moved on to.
clock = datetime.now

_OF_MESSAGES = sa.text(
    "SELECT chat_message_id, channel_id, storage_name FROM message_media WHERE chat_message_id IN :ids"
    " ORDER BY chat_message_id"
).bindparams(sa.bindparam("ids", expanding=True))
_STORED_DUE = sa.text(
    "SELECT id, channel_id, storage_name FROM message_media"
    " WHERE status = 'stored' AND created_at < :cutoff AND id > :after ORDER BY id LIMIT :limit"
)
_EXPIRE = sa.text(
    "UPDATE message_media SET status = 'expired' WHERE id IN :ids AND status = 'stored' AND created_at < :cutoff"
).bindparams(sa.bindparam("ids", expanding=True))
_PENDING_DUE = sa.text(
    "SELECT m.id, m.channel_id, c.customer_ref FROM message_media m JOIN chat_messages c ON c.id = m.chat_message_id"
    " WHERE m.status = 'pending' AND m.created_at < :cutoff AND m.id > :after ORDER BY m.id LIMIT :limit"
)
_GIVE_UP = sa.text(
    "UPDATE message_media SET status = 'failed', next_try_at = NULL"
    " WHERE id = :id AND status = 'pending' AND created_at < :cutoff"
)
# Only later, as message_media.py's: a conversation already moved past `at` keeps its moment.
_TOUCH = sa.text(
    "UPDATE customer_conversation SET updated_at = GREATEST(updated_at, :at)"
    " WHERE channel_id = :channel_id AND customer_ref = :customer_ref"
)
# The rows that keep their file.
_CLAIMED = sa.text(
    "SELECT channel_id, storage_name FROM message_media WHERE storage_name IN :names"
    " AND status IN ('pending', 'stored')"
).bindparams(sa.bindparam("names", expanding=True))


@dataclass
class Tally:
    """What one of 12 to 14 came to: rows changed or files deleted, files not deleted, an error's type, not finished."""

    done: int = 0
    not_deleted: int = 0
    error: str | None = None
    unfinished: bool = False


def _now() -> datetime:
    """`clock` cut to the millisecond, as DATETIME(3) keeps it."""
    at = clock()
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _remove(path: str | os.PathLike) -> None:
    """The file deleted; one already not there is deleted too (4.4)."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _delete(channel_id: int, storage_name: str) -> str | None:
    """A row's original deleted, or not there; None, else the error's type."""
    try:
        _remove(message_media.path_of(channel_id, storage_name))
    except Exception as error:  # the row is kept, and tried again tomorrow
        return type(error).__name__
    return None


def _rowcount(connection: Connection, statement: sa.TextClause, params: dict) -> int:
    return connection.execute(statement, params).rowcount


# -- 9: the messages' originals -----------------------------------------------------------------


def message_files(engine: Engine, message_ids: Iterable[int]) -> tuple[int, set[int]]:
    """The originals of the messages deleted: how many, and the messages whose original was not."""
    ids = list(message_ids)
    if not ids:
        return 0, set()
    with engine.connect() as connection:
        rows = connection.execute(_OF_MESSAGES, {"ids": ids}).all()
    deleted, kept = 0, set()
    for message_id, channel_id, storage_name in rows:
        error = _delete(channel_id, storage_name)
        if error is None:
            deleted += 1
            continue
        logger.error(
            "the daily cleanup could not delete the original of message %s (%s); the message stays until tomorrow",
            message_id,
            error,
        )
        kept.add(message_id)
    return deleted, kept


# -- 12: the demo's originals past 90 days ------------------------------------------------------


def expire(
    engine: Engine,
    now: datetime,
    tally: Tally,
    *,
    out_of_time: Callable[[], bool],
    batch: int,
    batches: int,
) -> None:
    """The `stored` originals made before `now` less `EXPIRE_AFTER`: their files deleted, then the rows `expired`."""
    cutoff = now - EXPIRE_AFTER
    after = 0
    # One read more than the batches: whether anything is left once they are spent.
    for count in range(batches + 1):
        if out_of_time():
            tally.unfinished = True
            return
        with engine.connect() as connection:
            rows = connection.execute(_STORED_DUE, {"cutoff": cutoff, "after": after, "limit": batch}).all()
        if not rows:
            return
        if count == batches:
            tally.unfinished = True
            return
        # A row whose file stays is behind `after` now: not read again today.
        after = rows[-1][0]
        ids = []
        for media_id, channel_id, storage_name in rows:
            error = _delete(channel_id, storage_name)
            if error is None:
                ids.append(media_id)
                continue
            logger.error(
                "the daily cleanup could not delete the original %s on channel %s (%s); it stays until tomorrow",
                media_id,
                channel_id,
                error,
            )
            tally.not_deleted += 1
        if ids:
            tally.done += operations.transaction(
                engine, partial(_rowcount, statement=_EXPIRE, params={"ids": ids, "cutoff": cutoff})
            )


# -- 13: the originals never fetched in 6 days ----------------------------------------------------


def _give_up_one(connection: Connection, *, media_id: int, channel_id: int, customer_ref: str | None,
                 cutoff: datetime) -> bool:
    """The row `failed` if it is still `pending` and due, and then its conversation moved on; whether it was."""
    if not connection.execute(_GIVE_UP, {"id": media_id, "cutoff": cutoff}).rowcount:
        return False
    if customer_ref is not None:
        connection.execute(_TOUCH, {"at": _now(), "channel_id": channel_id, "customer_ref": customer_ref})
    return True


def give_up(
    engine: Engine,
    now: datetime,
    tally: Tally,
    *,
    out_of_time: Callable[[], bool],
    batch: int,
    batches: int,
) -> None:
    """The `pending` originals made before `now` less `GIVE_UP_AFTER`, `failed`, one transaction each."""
    cutoff = now - GIVE_UP_AFTER
    after = 0
    for count in range(batches + 1):
        if out_of_time():
            tally.unfinished = True
            return
        with engine.connect() as connection:
            rows = connection.execute(_PENDING_DUE, {"cutoff": cutoff, "after": after, "limit": batch}).all()
        if not rows:
            return
        if count == batches:
            tally.unfinished = True
            return
        for media_id, channel_id, customer_ref in rows:
            if out_of_time():
                tally.unfinished = True
                return
            given_up = operations.transaction(
                engine,
                partial(_give_up_one, media_id=media_id, channel_id=channel_id, customer_ref=customer_ref,
                        cutoff=cutoff),
            )
            tally.done += int(given_up)
        after = rows[-1][0]


# -- 14: the files nobody claims ------------------------------------------------------------------


def _is_channel(name: str) -> bool:
    """A channel's directory: its id as `path_of` writes it, digits without a leading zero."""
    return name.isascii() and name.isdigit() and name[0] != "0"


def _entries(directory: str | os.PathLike) -> list[os.DirEntry]:
    with os.scandir(directory) as entries:
        return sorted(entries, key=lambda entry: entry.name)


def _is_directory(entry: os.DirEntry) -> bool:
    return not entry.is_symlink() and entry.is_dir(follow_symlinks=False)


@dataclass
class _Walk:
    untouched: int = 0


def _not_read(tally: Tally, channel: str, error: OSError) -> None:
    logger.error(
        "the daily cleanup could not read the originals' directory of channel %s (%s); the rest go on",
        channel,
        type(error).__name__,
    )
    tally.error = type(error).__name__


def _old_files(root: Path, line: float, tally: Tally, walk: _Walk) -> Iterator[tuple[int, str, str, bool]]:
    """(channel id, name under the channel's directory, path, a temporary file) of each of ours modified before `line`."""
    for channel in _entries(root):
        if not _is_directory(channel) or not _is_channel(channel.name):
            walk.untouched += 1
            continue
        try:
            months = _entries(channel.path)
        except OSError as error:  # the next channel all the same
            _not_read(tally, channel.name, error)
            continue
        for month in months:
            if not _is_directory(month) or not message_media.is_stored_name(f"{month.name}/{_ANY_NAME}"):
                walk.untouched += 1
                continue
            try:
                files = _entries(month.path)
            except OSError as error:
                _not_read(tally, channel.name, error)
                continue
            for entry in files:
                name = f"{month.name}/{entry.name}"
                stored = message_media.is_stored_name(name)
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or not (
                    stored or message_media.is_partial_name(name)
                ):
                    walk.untouched += 1
                    continue
                try:
                    modified = entry.stat(follow_symlinks=False).st_mtime
                except FileNotFoundError:
                    continue
                except OSError as error:
                    _not_read(tally, channel.name, error)
                    continue
                if modified < line:
                    yield int(channel.name), name, entry.path, not stored


def _remove_file(tally: Tally, channel_id: int, path: str) -> None:
    try:
        _remove(path)
    except OSError as error:  # the next file all the same; this one is tried again tomorrow
        logger.error(
            "the daily cleanup could not delete a file nobody claims on channel %s (%s); the rest go on",
            channel_id,
            type(error).__name__,
        )
        tally.not_deleted += 1
        return
    tally.done += 1


def _claimed(engine: Engine, names: list[str]) -> set[tuple[int, str]]:
    with engine.connect() as connection:
        return {(channel_id, name) for channel_id, name in connection.execute(_CLAIMED, {"names": names}).all()}


def _unclaimed(
    engine: Engine, files: list[tuple[int, str, str]], tally: Tally, out_of_time: Callable[[], bool]
) -> bool:
    """The files of a batch whose row does not keep them, deleted; False when the time ran out."""
    if out_of_time():
        return False
    try:
        claimed = _claimed(engine, sorted({name for _, name, _ in files}))
    except Exception as error:  # none of this batch is deleted; tomorrow asks again
        logger.error(
            "the daily cleanup could not read the rows of %s originals' files (%s); none of them is deleted",
            len(files),
            type(error).__name__,
        )
        tally.error = type(error).__name__
        return True
    for channel_id, name, path in files:
        if (channel_id, name) in claimed:
            continue
        if out_of_time():
            return False
        _remove_file(tally, channel_id, path)
    return True


def sweep_files(engine: Engine, now: datetime, tally: Tally, *, out_of_time: Callable[[], bool]) -> None:
    """14: this instance's files of ours older than `now` less `UNCLAIMED_AFTER` that no row keeps, and old temporary files."""
    if not os.path.isdir(settings.media_dir):
        return
    root = message_media.instance_dir()
    if not os.path.isdir(root):
        return
    line = (now - UNCLAIMED_AFTER).timestamp()
    walk = _Walk()
    waiting: list[tuple[int, str, str]] = []
    try:
        for channel_id, name, path, temporary in _old_files(root, line, tally, walk):
            if temporary:
                if out_of_time():
                    tally.unfinished = True
                    return
                _remove_file(tally, channel_id, path)
                continue
            waiting.append((channel_id, name, path))
            if len(waiting) == NAMES:
                if not _unclaimed(engine, waiting, tally, out_of_time):
                    tally.unfinished = True
                    return
                waiting = []
        if waiting and not _unclaimed(engine, waiting, tally, out_of_time):
            tally.unfinished = True
    finally:
        if walk.untouched:
            logger.warning(
                "the daily cleanup left %s entries under the originals' directory untouched:"
                " symbolic links and names that are not the originals'",
                walk.untouched,
            )
