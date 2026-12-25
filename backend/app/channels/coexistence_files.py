"""Which coexistence sync files are past their day, and deleting them (CHAT-TASK-022, CHAT-TASK-136).

The one implementation of what tasks/cleanup_coexistence.py, run by hand, and
workbench/retention.py's daily cleanup, on production, delete and keep.
Under an instance's directory, {COEXISTENCE_DIR}/{instance}/, it looks only at
{channel id}/ for a channel the caller knows, and deletes only a regular file
named exactly {field}-{YYYYMMDD}.jsonl (`channels/coexistence.py`) with a real
date earlier than the day it is given for that channel. A file of that day
itself is kept; no day (a cutoff before the year 1) deletes nothing.

Left untouched, and counted: symbolic links, anything it does not recognise,
and the directory of a channel the caller does not know -- counted once,
whatever is in it. It counts what is directly in the instance's directory and
in each channel's, and goes no deeper. No directory is no files.

A file it cannot delete is handed to the caller and the rest are still
deleted; a directory it cannot read is raised, for the caller to stop or go on.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Container
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.channels.coexistence import SYNC_FIELDS

_FILE_NAME = re.compile(rf"({'|'.join(map(re.escape, SYNC_FIELDS))})-([0-9]{{8}})\.jsonl")


@dataclass
class Counts:
    deleted: int = 0
    kept: int = 0
    # Symbolic links, names it does not recognise, channels the caller does not know.
    untouched: int = 0
    failed: int = 0


def file_date(name: str) -> date | None:
    """The day a sync file of this name was written, or None when it is not one."""
    match = _FILE_NAME.fullmatch(name)
    if match is None:
        return None
    digits = match.group(2)
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return None


def channel_dirs(instance_dir: Path, channels: Container[str], counts: Counts) -> list[tuple[str, Path]]:
    """The directories of the `channels` under `instance_dir`, by name, in order; the rest there counted untouched."""
    if not instance_dir.exists():
        return []
    with os.scandir(instance_dir) as entries:
        listed = sorted(entries, key=lambda entry: entry.name)
    found = []
    for entry in listed:
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False) or entry.name not in channels:
            counts.untouched += 1
        else:
            found.append((entry.name, Path(entry.path)))
    return found


def clean_channel(
    directory: Path,
    before: date | None,
    counts: Counts,
    *,
    failed: Callable[[str, OSError], None],
    stop: Callable[[], bool] | None = None,
) -> bool:
    """Delete the sync files in `directory` earlier than `before`; False when `stop` said so before a file.

    A file that cannot be deleted is counted and given to `failed` with its
    name; the rest still go.
    """
    with os.scandir(directory) as entries:
        listed = sorted(entries, key=lambda entry: entry.name)
    for entry in listed:
        day = file_date(entry.name)
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or day is None:
            counts.untouched += 1
        elif before is None or day >= before:
            counts.kept += 1
        else:
            if stop is not None and stop():
                return False
            try:
                os.unlink(entry.path)
            except OSError as error:
                counts.failed += 1
                failed(entry.name, error)
            else:
                counts.deleted += 1
    return True
