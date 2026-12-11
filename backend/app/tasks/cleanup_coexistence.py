"""Delete coexistence sync files past their tenant's retention (CHAT-TASK-022).

`python -m app.tasks.cleanup_coexistence`, in either instance's container. Like
the Redis layout migration, it first checks that CHATBOT_ENV names an instance
and that the database's instance record says the same; then it reads, once,
every channel's id and its tenant's retention_months -- disabled channels and
tenants that are not active included, since their files are kept for as long
as anyone else's. When any of that fails, nothing is deleted and the exit
code is 1.

It looks only at {COEXISTENCE_DIR}/{CHATBOT_ENV}/{channel id}/, for a channel
the database has, and deletes only a regular file named exactly
{field}-{YYYYMMDD}.jsonl (`channels/coexistence.py`) with a real date earlier
than the channel's cutoff: today, retention_months calendar months back, on
the last day of that month when it has no such day. A file of the cutoff day
itself is kept. A cutoff before the year 1 deletes nothing of that channel.

Left untouched, and counted: symbolic links, anything it does not recognise,
and the directory of a channel the database does not have -- counted once,
whatever is in it. It counts what is directly in the instance's directory and
in each channel's, and goes no deeper. No directory is no files: the report
is zeros and the exit code 0. A file it cannot delete is reported by name and
the rest are still deleted; the exit code is then 1.
"""
from __future__ import annotations

import calendar
import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import sqlalchemy as sa

from app.channels.coexistence import SYNC_FIELDS
from app.config import settings
from app.tenancy import db
from app.tenancy.models import Channel, Tenant

PROG = "python -m app.tasks.cleanup_coexistence"
FEATURE = "the coexistence cleanup"
OK = 0
FAILED = 1

# Run by a person or a timer, not in a customer's turn: it can wait longer than
# the app's own reads, but not for ever on a server that says nothing.
READ_TIMEOUT_SECONDS = 30.0

_FILE_NAME = re.compile(rf"({'|'.join(map(re.escape, SYNC_FIELDS))})-([0-9]{{8}})\.jsonl")


@dataclass
class Report:
    deleted: int = 0
    kept: int = 0
    # Symbolic links, names it does not recognise, channels the database does not have.
    untouched: int = 0
    failed: int = 0

    def lines(self) -> list[str]:
        lines = [
            f"deleted {self.deleted} file(s) past their tenant's retention",
            f"kept {self.kept} file(s) still within it",
            f"left {self.untouched} untouched: symbolic links, names that are not a sync file "
            "or not a channel of this database",
        ]
        if self.failed:
            lines.append(f"failed to delete {self.failed} file(s); run it again")
        return lines


def _today() -> date:
    """Today in the container's local time, the day the files are named by."""
    return date.today()


def cutoff(today: date, months: int) -> date | None:
    """`today`, `months` calendar months back; None when that is before the year 1.

    The same day of the month, or the month's last day when it is shorter.
    """
    index = today.year * 12 + today.month - 1 - months
    year, month = divmod(index, 12)
    if year < 1:
        return None
    month += 1
    return date(year, month, min(today.day, calendar.monthrange(year, month)[1]))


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


def _read_retention(url: str | None, env: str) -> dict[str, int]:
    """Every channel's id, as its directory is named, and its tenant's retention_months.

    InstanceError unless the database's instance record names `env`, as the
    Redis layout migration checks it, or when anything cannot be read.
    """
    engine = db.engine_from_url(url, feature=FEATURE, read_timeout=READ_TIMEOUT_SECONDS)
    try:
        with engine.connect() as connection:
            if not db.has_instance_table(connection):
                raise db.InstanceError(
                    f"this database has no {db.INSTANCE_TABLE} table: the migrations have not run "
                    "against it; refusing to use it"
                )
            db.check_instance(db.recorded_env(connection), env)
            rows = connection.execute(
                sa.select(Channel.id, Tenant.retention_months).join(Tenant, Tenant.id == Channel.tenant_id)
            ).all()
    except sa.exc.SQLAlchemyError as error:
        raise db.InstanceError(
            f"cannot read the channels and their retention from the database {db.URL_VAR} names "
            f"({type(error).__name__}); refusing to use it"
        ) from None
    finally:
        engine.dispose()
    return {str(channel_id): months for channel_id, months in rows}


def _clean_channel(directory: Path, before: date | None, report: Report) -> None:
    with os.scandir(directory) as entries:
        for entry in sorted(entries, key=lambda entry: entry.name):
            day = file_date(entry.name)
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or day is None:
                report.untouched += 1
            elif before is None or day >= before:
                report.kept += 1
            else:
                try:
                    os.unlink(entry.path)
                except OSError as error:
                    report.failed += 1
                    print(
                        f"{PROG}: error: cannot delete {directory.name}/{entry.name} ({type(error).__name__})",
                        file=sys.stderr,
                    )
                else:
                    report.deleted += 1


def clean(instance_dir: Path, retention: dict[str, int], today: date) -> Report:
    """Delete what is past its retention under `instance_dir`; what was found, counted."""
    report = Report()
    if not instance_dir.exists():
        return report
    with os.scandir(instance_dir) as entries:
        listed = sorted(entries, key=lambda entry: entry.name)
    for entry in listed:
        if entry.is_symlink() or not entry.is_dir(follow_symlinks=False) or entry.name not in retention:
            report.untouched += 1
            continue
        _clean_channel(Path(entry.path), cutoff(today, retention[entry.name]), report)
    return report


def _fail(message: str) -> int:
    print(f"{PROG}: error: {message}", file=sys.stderr)
    return FAILED


def main() -> int:
    try:
        env = db.require_env(settings.chatbot_env or None)
        retention = _read_retention(settings.mysql_url, env)
    except db.InstanceError as error:
        return _fail(f"{error}; nothing was deleted")
    except Exception as error:
        return _fail(f"cannot read the channels ({type(error).__name__}); nothing was deleted")
    try:
        report = clean(Path(settings.coexistence_dir) / env, retention, _today())
    except Exception as error:
        # Whatever was deleted before it stays deleted, and a second run finishes.
        return _fail(f"stopped by {type(error).__name__}; run it again to finish")
    for line in report.lines():
        print(line)
    return FAILED if report.failed else OK


if __name__ == "__main__":
    sys.exit(main())
