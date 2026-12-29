"""A coexistence number's sync, kept as Meta sent it (CHAT-TASK-022).

DESIGN.md section 3, history on disk, and section 9, coexistence raw data:
once a number is connected in coexistence, Meta pushes its chat history and
contacts once, and after that every contact a colleague adds or edits in the
WhatsApp Business app. The first push cannot be asked for again short of
connecting the number anew, so each change is appended, whole, to

    {COEXISTENCE_DIR}/{CHATBOT_ENV}/{channel id}/{field}-{YYYYMMDD}.jsonl

one JSON line per change. Only for tracing problems and a later import: none
of it reaches the model or the conversation records. Nothing is parsed or
deduplicated -- a change Meta sends twice is two lines.

The callback (CHAT-023) answers Meta 500 when `record` raises, so that Meta
sends it again: every failure is raised, and a line counts as written only
once it is on the disk. The files past their tenant's retention are deleted
by `channels/coexistence_files.py`: every day on the production instance, by
the daily cleanup (workbench/retention.py), and on either instance when
`tasks/cleanup_coexistence.py` is run.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime
from pathlib import Path

from app.config import settings
from app.tenancy import db

logger = logging.getLogger(__name__)

# The webhook fields whose changes are kept.
SYNC_FIELDS = ("history", "smb_app_state_sync")

# Meta's error for a number whose owner turned history sharing off in the
# WhatsApp Business app: the history push carries this instead of the chats.
HISTORY_SHARING_OFF = 2593109

# One writer at a time in this process, so two changes never share a line.
_lock = threading.Lock()


def _now() -> datetime:
    """This moment in the container's local time, with its offset (services/clock.py's convention)."""
    return datetime.now().astimezone()


def path_for(field: str, channel_id: int, day: datetime) -> Path:
    """The file a change of `field` received on `day` goes to, on this instance."""
    env = db.require_env(settings.chatbot_env or None)
    return Path(settings.coexistence_dir) / env / str(channel_id) / f"{field}-{day:%Y%m%d}.jsonl"


def _errors(value) -> list:
    return value if isinstance(value, list) else []


def history_sharing_off(change) -> bool:
    """Whether `change` carries HISTORY_SHARING_OFF in value.errors or value.history[].errors.

    Anything not shaped as Meta documents it is no error code, never a failure.
    """
    value = change.get("value") if isinstance(change, dict) else None
    if not isinstance(value, dict):
        return False
    errors = _errors(value.get("errors"))
    for item in _errors(value.get("history")):
        if isinstance(item, dict):
            errors = errors + _errors(item.get("errors"))
    return any(
        isinstance(error, dict)
        and type(error.get("code")) is int
        and error["code"] == HISTORY_SHARING_OFF
        for error in errors
    )


def record(field: str, change, channel) -> Path:
    """Append `change`, one item of a callback entry's `changes`, to `channel`'s file for `field`.

    The file is named after `field` alone; the change's own `field` is not
    compared with it. Returns once the line is flushed and synced to the
    disk; whatever fails on the way -- the directory, the write, the sync --
    is raised as it is, and nothing is retried. A file left ending in half a
    line by such a failure gets a newline first, so the change Meta sends
    again is always a whole line of its own. ValueError, with nothing
    written, for a field that is not one of SYNC_FIELDS.
    """
    if field not in SYNC_FIELDS:
        raise ValueError(f"{field!r} is not a coexistence sync field; expected one of {', '.join(SYNC_FIELDS)}")
    now = _now()
    path = path_for(field, channel.id, now)
    line = json.dumps(
        {"received_at": now.isoformat(), "phone_number_id": channel.phone_number_id, "change": change},
        ensure_ascii=False,
    ).encode("utf-8") + b"\n"
    with _lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a+b") as file:
            end = file.seek(0, os.SEEK_END)
            if end:
                file.seek(end - 1)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write(line)
            file.flush()
            os.fsync(file.fileno())
    # Names and sizes only: the content is customers' chats and numbers.
    logger.info(
        "coexistence %s for %s: %d bytes appended to %s", field, channel.phone_number_id, len(line), path.name
    )
    if history_sharing_off(change):
        logger.error(
            "coexistence %s for %s carries Meta error %d: history sharing is off in the WhatsApp Business "
            "app; it has to be turned on within 24 hours of connecting the number, or the history is not sent",
            field,
            channel.phone_number_id,
            HISTORY_SHARING_OFF,
        )
    return path
