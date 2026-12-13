"""Move the handovers in progress from the customer records into the conversation table (CHAT-TASK-033).

`python -m app.tasks.migrate_handover`, once, after the deploy of CHAT-TASK-032,
which reads the handover state off `customer_conversation` alone
(DESIGN_WORKBENCH.md D-1). A takeover that was running on a customer's record
in Redis (`handover_since`, `handover_active_at`) at that moment is not seen
until this has run.

Like the operator commands (CHAT-TASK-010), it first checks that CHATBOT_ENV
names an instance and that the database's instance record says the same. Both
instances may run it; production simply has nothing to move.

Redis is read with SCAN directly, not through `user_store`: that stops at 500
records and falls back to this process's memory when Redis fails. Each
`chat:user:{channel id}:{identity}` is counted once, in the first of these that
fits it:
  - unreadable: a key of another shape, or a value that is no customer record;
  - no handover: `handover_since` empty or 0;
  - expired: the idle time from `handover_active_at` (from `handover_since`
    where that is empty or 0) is not ahead of now;
  - skipped: the key's channel is not in the database, or the conversation has
    a row already -- written since the deploy, handed back included, so the
    table is right about it -- and it is left exactly as it is;
  - moved: a row is inserted with round 1 under way since `handover_since`,
    `human` with `last_human_at` at `handover_active_at` where that is later
    than `handover_since`, `requested` otherwise. A takeover the CRM's reply
    began cannot be told apart from a request on the old record, and is moved
    as one: in phase 0 the two answer, expire and read to the CRM the same.
Run again, every one it moved has a row and is skipped.

The records in Redis are not changed; their two old fields are left for a later
clean-up. Nothing is changed when REDIS_URL is empty, Redis cannot be reached,
or the database cannot be used; the exit code is then 1. No message carries a
customer's number or a URL.
"""
from __future__ import annotations

import json
import math
import sys
import time
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa

from app.config import settings
from app.conversations import rules, store
from app.conversations.rules import Handover
from app.services.user_store import KEY_PREFIX
from app.tenancy import db
from app.tenancy.models import Channel

PROG = "python -m app.tasks.migrate_handover"
FEATURE = "the handover migration"
OK = 0
FAILED = 1

# Run by a person at a prompt, not in a customer's turn: it can wait longer
# than the stores do.
CONNECT_TIMEOUT_SECONDS = 5.0
OPERATION_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 5.0
SCAN_COUNT = 500


class Refused(Exception):
    """Nothing was changed, and the message says why."""


@dataclass
class Report:
    unreadable: int = 0
    no_handover: int = 0
    expired: int = 0
    # The channel is not in the database, or the conversation has a row already.
    skipped: int = 0
    moved: int = 0

    def lines(self) -> list[str]:
        return [
            f"unreadable: {self.unreadable} (a key of another shape, or no customer record)",
            f"no handover: {self.no_handover}",
            f"expired: {self.expired}",
            f"skipped: {self.skipped} (a channel not in the database, or a conversation row already there)",
            f"moved: {self.moved}",
        ]


@dataclass(frozen=True)
class _Record:
    """What is read off one key: where it is filed, and the two old moments in Unix seconds (0: none)."""

    channel_id: int
    customer_ref: str
    since: float
    active_at: float


def _default_client(url: str):
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


_client_factory = _default_client


def _now() -> float:
    """Unix seconds now, as the old fields were written."""
    return time.time()


def _local(seconds: float) -> datetime:
    """Unix seconds as the table keeps a moment: the container's local time, no timezone."""
    return datetime.fromtimestamp(seconds)


def _channels(url: str | None, env: str) -> dict[int, int]:
    """Every channel's tenant, by the channel's id, once the instance record says `env`; else InstanceError."""
    engine = db.engine_from_url(url, feature=FEATURE, read_timeout=READ_TIMEOUT_SECONDS)
    try:
        with engine.connect() as connection:
            if not db.has_instance_table(connection):
                raise db.InstanceError(
                    f"this database has no {db.INSTANCE_TABLE} table: the migrations have not run "
                    "against it; refusing to use it"
                )
            db.check_instance(db.recorded_env(connection), env)
            rows = connection.execute(sa.select(Channel.id, Channel.tenant_id)).all()
            return {row.id: row.tenant_id for row in rows}
    except sa.exc.SQLAlchemyError as error:
        raise db.InstanceError(
            f"cannot read the instance record and the channels from the database {db.URL_VAR} names "
            f"({type(error).__name__}); refusing to use it"
        ) from None
    finally:
        engine.dispose()


def _seconds(value) -> float | None:
    """An old field as Unix seconds, 0 for empty; None when it is no moment at all."""
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _read(key: str, raw: str | None) -> _Record | None:
    """The record under `key`, or None when the key has another shape or the value is no customer record."""
    channel, _, identity = key[len(KEY_PREFIX):].partition(":")
    if not (channel.isascii() and channel.isdigit()) or not identity or ":" in identity:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    # As `user_store` reads it: a record from before `key_id` has its phone.
    customer_ref = data.get("key_id") or data.get("phone")
    since = _seconds(data.get("handover_since"))
    active_at = _seconds(data.get("handover_active_at"))
    if not isinstance(customer_ref, str) or not customer_ref or since is None or active_at is None:
        return None
    return _Record(int(channel), customer_ref, since, active_at)


def _round(record: _Record, idle_seconds: float) -> Handover:
    """Round 1, as the old fields had it. Raises OverflowError, OSError or ValueError for a moment out of range."""
    since = _local(record.since)
    expires_at = _local((record.active_at or record.since) + idle_seconds)
    if record.active_at > record.since:
        return Handover(
            state=rules.HUMAN, since=since, last_human_at=_local(record.active_at),
            expires_at=expires_at, round_no=1,
        )
    return Handover(state=rules.REQUESTED, since=since, expires_at=expires_at, round_no=1)


def move(client, channels: dict[int, int], now: float, idle_seconds: float) -> Report:
    """Move every handover in progress at `now` into the table; what happened, counted."""
    report = Report()
    moment = _local(now)
    for key in client.scan_iter(match=f"{KEY_PREFIX}*", count=SCAN_COUNT):
        record = _read(key, client.get(key))
        if record is None:
            report.unreadable += 1
            continue
        if not record.since:
            report.no_handover += 1
            continue
        try:
            row = _round(record, idle_seconds)
        except (OverflowError, OSError, ValueError):
            report.unreadable += 1
            continue
        if (record.active_at or record.since) + idle_seconds <= now:
            report.expired += 1
            continue
        tenant_id = channels.get(record.channel_id)
        if tenant_id is None:
            report.skipped += 1
            continue
        if store.insert_if_absent(tenant_id, record.channel_id, record.customer_ref, row, moment):
            report.moved += 1
        else:
            report.skipped += 1
    return report


def migrate() -> Report:
    """Check, then move; the report. Refused before anything changes."""
    env = db.require_env(settings.chatbot_env or None)
    channels = _channels(settings.mysql_url, env)
    if not settings.redis_url:
        raise Refused("REDIS_URL is not set, so there is no Redis to read the handovers from")
    try:
        client = _client_factory(settings.redis_url)
        client.ping()
    except Exception as error:
        raise Refused(f"cannot reach Redis ({type(error).__name__})") from None
    return move(client, channels, _now(), settings.handover_idle_seconds)


def _fail(message: str) -> int:
    print(f"{PROG}: error: {message}", file=sys.stderr)
    return FAILED


def main() -> int:
    try:
        report = migrate()
    except (Refused, db.InstanceError) as error:
        return _fail(f"{error}; nothing was changed")
    except store.ConversationUnavailable as error:
        # Its message names neither the customer nor MySQL's own words.
        return _fail(f"stopped: {error}; run it again to move the rest")
    except Exception as error:
        # Not its message, which could quote a key, and a key carries a number.
        # Whatever was moved before it stays moved, and a second run finishes.
        return _fail(f"stopped by {type(error).__name__}; run it again to move the rest")
    for line in report.lines():
        print(line)
    return OK


if __name__ == "__main__":
    sys.exit(main())
