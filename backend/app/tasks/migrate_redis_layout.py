"""Move the Demo's customer records under the industry demo channel (CHAT-TASK-014).

`python -m app.tasks.migrate_redis_layout`, once, in the Demo container, after
the deploy that files a customer under their channel: `chat:user:{identity}`
becomes `chat:user:{channel id}:{identity}`, the channel being the industry
demo tenant's one. Until it has run, the Demo's visitors start from the menu
as new ones would.

Like the operator commands (CHAT-TASK-010), it first checks that CHATBOT_ENV
names an instance and that the database's instance record says the same; and
then that it is the demo, the only instance with records of the old shape.

What it does to each old key -- one with a single part after `chat:user:`:
  - moves it, with the time it had left to live (none, if it had none);
  - leaves it where it is when the new key already holds a record, which was
    written since the deploy and is not overwritten; counted as skipped;
  - skips it when it expires while being moved; counted as skipped.
Run again, it finds only the ones it left, and leaves them again.

Nothing is changed when REDIS_URL is empty, Redis cannot be reached, or the
industry demo channel cannot be found; the exit code is then 1. No message
carries a customer's number or a URL.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

import sqlalchemy as sa

from app.config import settings
from app.services.user_store import KEY_PREFIX
from app.tenancy import db, resolve

PROG = "python -m app.tasks.migrate_redis_layout"
FEATURE = "the Redis layout migration"
DEMO = "demo"
OK = 0
FAILED = 1

# Run by a person at a prompt, not in a customer's turn: it can wait longer
# than the stores do.
CONNECT_TIMEOUT_SECONDS = 5.0
OPERATION_TIMEOUT_SECONDS = 5.0
SCAN_COUNT = 500

# What PTTL answers for a key with no expiry.
NO_EXPIRY = -1


class Refused(Exception):
    """Nothing was changed, and the message says why."""


@dataclass
class Report:
    moved: int = 0
    # The new key already held a record: the old one is left where it is.
    kept: int = 0
    # Gone between being found and being moved.
    expired: int = 0

    @property
    def skipped(self) -> int:
        return self.kept + self.expired

    def lines(self, channel_id: int) -> list[str]:
        return [
            f"moved {self.moved} customer record(s) to {KEY_PREFIX}{channel_id}:",
            f"skipped {self.skipped}: {self.kept} already had a record under the new key "
            f"(the old key is kept), {self.expired} expired while being moved",
        ]


def _default_client(url: str):
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


_client_factory = _default_client


def _check_instance(url: str | None, env: str) -> None:
    """InstanceError unless the database's instance record names `env`, as the operator commands check it."""
    engine = db.engine_from_url(url, feature=FEATURE)
    try:
        with engine.connect() as connection:
            if not db.has_instance_table(connection):
                raise db.InstanceError(
                    f"this database has no {db.INSTANCE_TABLE} table: the migrations have not run "
                    "against it; refusing to use it"
                )
            db.check_instance(db.recorded_env(connection), env)
    except sa.exc.SQLAlchemyError as error:
        raise db.InstanceError(
            f"cannot read the instance record from the database {db.URL_VAR} names "
            f"({type(error).__name__}); refusing to use it"
        ) from None
    finally:
        engine.dispose()


def _old_keys(client) -> list[str]:
    """Every `chat:user:{identity}`, and none already moved: those have a channel id before the identity."""
    return [
        key
        for key in client.scan_iter(match=f"{KEY_PREFIX}*", count=SCAN_COUNT)
        if ":" not in key[len(KEY_PREFIX):]
    ]


def move(client, channel_id: int) -> Report:
    """Move every old key under `channel_id`; what happened, counted."""
    report = Report()
    # Listed before anything moves, so a key is never met twice in one SCAN.
    for old in _old_keys(client):
        new = f"{KEY_PREFIX}{channel_id}:{old[len(KEY_PREFIX):]}"
        left = client.pttl(old)
        raw = client.get(old)
        if raw is None or (left != NO_EXPIRY and left <= 0):
            report.expired += 1
            continue
        expiry = {} if left == NO_EXPIRY else {"px": left}
        if not client.set(new, raw, nx=True, **expiry):
            report.kept += 1
            continue
        client.delete(old)
        report.moved += 1
    return report


def migrate() -> tuple[int, Report]:
    """Check, then move; the industry demo channel's id and the report. Refused before anything changes."""
    env = db.require_env(settings.chatbot_env or None)
    if env != DEMO:
        raise Refused(f"only the {DEMO} instance has records to move; this is {env}")
    _check_instance(settings.mysql_url, env)
    try:
        channel = resolve.demo_channel()
    except resolve.ChannelUnavailable as error:
        raise Refused(f"no industry demo channel to move the records under: {error}") from None
    if not settings.redis_url:
        raise Refused("REDIS_URL is not set, so there is no Redis to migrate")
    try:
        client = _client_factory(settings.redis_url)
        client.ping()
    except Exception as error:
        raise Refused(f"cannot reach Redis ({type(error).__name__})") from None
    return channel.id, move(client, channel.id)


def _fail(message: str) -> int:
    print(f"{PROG}: error: {message}", file=sys.stderr)
    return FAILED


def main() -> int:
    try:
        channel_id, report = migrate()
    except (Refused, db.InstanceError) as error:
        return _fail(f"{error}; nothing was changed")
    except Exception as error:
        # Not its message, which could quote a key, and a key carries a number.
        # Whatever was moved before it stays moved, and a second run finishes.
        return _fail(f"stopped by {type(error).__name__}; run it again to move the rest")
    for line in report.lines(channel_id):
        print(line)
    return OK


if __name__ == "__main__":
    sys.exit(main())
