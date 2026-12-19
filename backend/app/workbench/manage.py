"""A supervisor's settings, and what every supervisor's change stands on (CHAT-TASK-084).

DESIGN_WORKBENCH.md 0.5 section 5.4, D-8, D-14, the end of 7.2, section 8 and
a part of W-14. Plain, synchronous functions, each given who is logged in
(CHAT-TASK-076's `views.Viewer`) and the moment, for the endpoints to call;
the groups and members (CHAT-TASK-090) and the categories (CHAT-TASK-085)
make their changes through the shared part here.

- `read_settings`, for a colleague and a supervisor alike: the base way of
  choosing, the default group (its id and name; there may be none) and the
  four numbers. A plain read; None when the tenant has no settings row.
- `update_settings`, a supervisor's alone: all six are given. The way is
  `round_robin` or `least_busy`; the menu wait 30 to 600 seconds, going away
  when inactive 300 to 7200, taking back on time 60 to 3600, and at most 1 to
  50 conversations (D-14); anything else is `INVALID_SETTINGS`, judged before
  the database is touched. The default group must be the tenant's and not
  deleted (`GROUP_NOT_FOUND`); none is allowed only while there is none now,
  and from one to none is `DEFAULT_GROUP_REQUIRED`. What is timing already
  stays as it is: its due moments are on its rows (7.3). A change writes
  `updated_at` and its record, the action `assignment_settings.update` and
  the target the tenant's id, the table's key. Committed, a limit raised has
  the tenant's queue chosen for again (`assignment.fill_openings`, the end of
  7.2); its failure is logged in one line and left to the background loop.

The shared part, `change`: each change is one transaction of its own,
through CHAT-TASK-049's `operations.transaction` (run again whole on a
deadlock), its locks in that task's order by `operations.lock` -- the
tenant's settings row exclusive, the tenant's row shared, then the accounts
and the groups asked for -- the tenant's row never exclusive. Under the locks
the operator is read again, shared, and one who is no longer the tenant's
supervisor, enabled and not past their expiry, is refused as
`SUPERVISOR_ONLY`. A change that must come first in its transaction --
deleting a group, `bulk.delete_group`, which takes the same locks itself --
is given as `first`: run before the locks, its result handed to the work, and
the operator judged only after it. A refusal, that one or the caller's, rolls the whole
transaction back and is answered as a result carrying its fixed reason, never
raised. A change that changes something writes one config_change row
(`record`): the actor `workbench:` and the username, the target the table's
name and the row's id, and `changes` each column that changed, from and to;
no reason, which the supervisor does not fill in on the page. One that would
change nothing succeeds and writes nothing. This module only ever inserts
into config_change.

Any database error, no usable database configured included, is raised as
`ManageUnavailable`, worded as CHAT-TASK-076's `ViewsUnavailable` (which it
is): what was being done, the error's type and MySQL's number. The caller
gives the moment; no clock is read here. Moments are naive datetimes in the
container's local time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy import db as tenancy_db
from app.tenancy.models import STRATEGIES, WORKBENCH_ROLES, ConfigChange
from app.workbench import assignment, operations, views

logger = logging.getLogger(__name__)

T = TypeVar("T")

CONFIG_CHANGE = ConfigChange.__table__

_AGENT, SUPERVISOR = WORKBENCH_ROLES
# The actor of a supervisor's record: this, then the username (section 8, R-9.31).
ACTOR_PREFIX = "workbench:"

# Why a change was refused, with nothing changed.
SUPERVISOR_ONLY = "supervisor_only"
INVALID_SETTINGS = "invalid_settings"
GROUP_NOT_FOUND = "group_not_found"
DEFAULT_GROUP_REQUIRED = "default_group_required"
REASONS = (SUPERVISOR_ONLY, INVALID_SETTINGS, GROUP_NOT_FOUND, DEFAULT_GROUP_REQUIRED)

# The settings' record.
SETTINGS_TABLE = "assignment_settings"
SETTINGS_UPDATE = "assignment_settings.update"
# The four numbers and their bounds, both allowed (D-14).
NUMBERS = {
    "menu_wait_seconds": (30, 600),
    "idle_away_seconds": (300, 7200),
    "reply_timeout_seconds": (60, 3600),
    "max_auto_assigned": (1, 50),
}
# The columns a supervisor sets, in the order the record gives them.
SETTINGS_COLUMNS = ("strategy", "default_group_id", *NUMBERS)

_SETTINGS = sa.text(
    "SELECT s.strategy, s.default_group_id, g.name AS default_group_name, s.menu_wait_seconds,"
    " s.idle_away_seconds, s.reply_timeout_seconds, s.max_auto_assigned, s.updated_at"
    " FROM assignment_settings s LEFT JOIN agent_group g ON g.id = s.default_group_id"
    " WHERE s.tenant_id = :tenant_id"
)
# Under the locks: the operator's row is shared already, this reads its name.
_SHARE_USERNAME = sa.text("SELECT username FROM workbench_account WHERE id = :id FOR SHARE")
_UPDATE_SETTINGS = sa.text(
    "UPDATE assignment_settings SET strategy = :strategy, default_group_id = :default_group_id,"
    " menu_wait_seconds = :menu_wait_seconds, idle_away_seconds = :idle_away_seconds,"
    " reply_timeout_seconds = :reply_timeout_seconds, max_auto_assigned = :max_auto_assigned,"
    " updated_at = :now WHERE tenant_id = :tenant_id"
)


class ManageUnavailable(views.ViewsUnavailable):
    """The database could not be read or written; nothing was changed.

    The message names what was being done, the error's type and MySQL's
    number, and never MySQL's own words.
    """


# -- what is answered ---------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    """The tenant's settings (section 5.4). `default_group`: None when there is none."""

    strategy: str
    default_group: views.Named | None
    menu_wait_seconds: int
    idle_away_seconds: int
    reply_timeout_seconds: int
    max_auto_assigned: int
    updated_at: datetime


@dataclass(frozen=True)
class Refused:
    """A change refused, with its fixed reason (one of `REASONS`, or the caller's own)."""

    reason: str


@dataclass(frozen=True)
class SettingsChange:
    """What changing the settings came to.

    `refused`: None when it was done, else one of `REASONS` and nothing was
    changed. `changed`: something was written. `settings`: as committed, None
    when refused. `openings`: what choosing for the queue did after a limit
    raised; None when it was not tried or failed.
    """

    refused: str | None = None
    changed: bool = False
    settings: Settings | None = None
    openings: tuple[assignment.Selection, ...] | None = None

    @property
    def done(self) -> bool:
        return self.refused is None


@dataclass(frozen=True)
class Supervisor:
    """Who is changing, as `change` found them under the locks, and what it locked.

    `actor`: the config_change actor. `locked`: `operations.lock`'s rows -- the
    settings row as committed, the accounts and groups asked for that are the
    tenant's. `first`: what `change`'s `first` came to; None when there was none.
    """

    tenant_id: int
    account_id: int
    username: str
    locked: operations.Locked
    first: Any = None

    @property
    def actor(self) -> str:
        return f"{ACTOR_PREFIX}{self.username}"

    @property
    def settings(self) -> Mapping[str, Any]:
        return self.locked.settings


# -- the rules, without a database ----------------------------------------------------------


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def valid_settings(wanted: Mapping[str, object]) -> bool:
    """Whether the six are as section 5.4 and D-14 allow; the default group is judged against the database."""
    if wanted["strategy"] not in STRATEGIES:
        return False
    group = wanted["default_group_id"]
    if group is not None and not _whole(group):
        return False
    return all(_whole(wanted[column]) and low <= wanted[column] <= high for column, (low, high) in NUMBERS.items())


def differences(before: Mapping[str, Any], after: Mapping[str, Any], columns: Iterable[str]) -> dict[str, Any]:
    """Each of `columns` whose value is not the same in `before` and `after`, as `{"from": ..., "to": ...}`."""
    return {
        column: {"from": before[column], "to": after[column]}
        for column in columns
        if before[column] != after[column]
    }


def supervising(account: Mapping[str, Any] | None, now: datetime) -> bool:
    """A supervisor who may change: there, enabled and not past their expiry."""
    if account is None or account["role"] != SUPERVISOR or account["disabled_at"] is not None:
        return False
    return account["expires_at"] is None or account["expires_at"] > now


# -- in the database --------------------------------------------------------------------------


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _unavailable(what: str, error: Exception) -> ManageUnavailable:
    if isinstance(error, tenancy_db.InstanceError):
        return ManageUnavailable(f"cannot {what} (InstanceError, MySQL error None)")
    cause = type(getattr(error, "orig", None) or error).__name__
    return ManageUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})")


class _RolledBack(Exception):
    """A refusal on its way out of the transaction, so that nothing of it is kept."""

    def __init__(self, refused: Refused):
        super().__init__(refused.reason)
        self.refused = refused


def record(
    connection: Connection,
    supervisor: Supervisor,
    *,
    action: str,
    target_type: str,
    target_id: int,
    changes: Mapping[str, Any],
    now: datetime,
) -> None:
    """The change's config_change row, in the caller's transaction. Only for a change that changed something."""
    if not changes:
        raise ValueError("a change that changed nothing is not recorded")
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=supervisor.tenant_id,
            actor=supervisor.actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            changes=dict(changes),
            created_at=now,
        )
    )


def change(
    what: str,
    viewer: views.Viewer,
    *,
    now: datetime,
    work: Callable[[Connection, Supervisor], T | Refused],
    account_ids: Iterable[int] = (),
    group_ids: Iterable[int] = (),
    first: Callable[[Connection], Any] | None = None,
) -> T | Refused:
    """`work` as a supervisor's change, in a transaction of its own; a `Refused` answered with all of it rolled back.

    The locks are `operations.lock`'s, the accounts in `account_ids` and the
    groups in `group_ids` shared, then the operator's username read again.
    `first`, when given, is run before all of that, first in the transaction;
    a `Refused` from it is answered as it is, else what it came to is the
    supervisor's `first`. `work` is given the supervisor; it and `first` must
    start from nothing each time: on a deadlock they are run again whole. Any
    database error is `ManageUnavailable`.
    """
    account_ids = tuple(account_ids)
    group_ids = tuple(group_ids)

    def attempt(connection: Connection) -> T:
        before = None
        if first is not None:
            before = first(connection)
            if isinstance(before, Refused):
                raise _RolledBack(before)
        locked = operations.lock(
            connection,
            tenant_id=viewer.tenant_id,
            read_account_ids=(viewer.account_id, *account_ids),
            group_ids=group_ids,
        )
        # No settings row: no account either (5.4), so no supervisor.
        account = None if locked is None else locked.accounts.get(viewer.account_id)
        if not supervising(account, now):
            raise _RolledBack(Refused(SUPERVISOR_ONLY))
        username = connection.execute(_SHARE_USERNAME, {"id": viewer.account_id}).scalar_one()
        done = work(connection, Supervisor(viewer.tenant_id, viewer.account_id, username, locked, before))
        if isinstance(done, Refused):
            raise _RolledBack(done)
        return done

    try:
        return operations.transaction(tenancy_db.runtime_engine(), attempt)
    except _RolledBack as rolled_back:
        return rolled_back.refused
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise _unavailable(what, error) from None


def _settings(row: Mapping[str, Any]) -> Settings:
    group = row["default_group_id"]
    return Settings(
        strategy=row["strategy"],
        default_group=None if group is None else views.Named(group, row["default_group_name"]),
        menu_wait_seconds=row["menu_wait_seconds"],
        idle_away_seconds=row["idle_away_seconds"],
        reply_timeout_seconds=row["reply_timeout_seconds"],
        max_auto_assigned=row["max_auto_assigned"],
        updated_at=row["updated_at"],
    )


def read(what: str, work: Callable[[Connection], T]) -> T:
    """`work` in one transaction of plain reads, for a colleague or a supervisor; any database error `ManageUnavailable`."""
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            with connection.begin():
                return work(connection)
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise _unavailable(what, error) from None


def read_settings(viewer: views.Viewer) -> Settings | None:
    """The tenant's settings, for a colleague or a supervisor; None when the tenant has no settings row."""
    viewer = views.check_viewer(viewer)
    row = read(
        "read the settings",
        lambda connection: connection.execute(_SETTINGS, {"tenant_id": viewer.tenant_id}).mappings().first(),
    )
    return None if row is None else _settings(row)


def update_settings(
    viewer: views.Viewer,
    *,
    strategy: str,
    default_group_id: int | None,
    menu_wait_seconds: int,
    idle_away_seconds: int,
    reply_timeout_seconds: int,
    max_auto_assigned: int,
    now: datetime,
) -> SettingsChange:
    """A supervisor sets all six (section 5.4, D-14); the queue chosen for again when the limit went up.

    Refused, as one of `REASONS`, with nothing changed. The same six as now
    succeed and write nothing. Choosing for the queue failing is logged and
    left to the loop; the change still succeeded.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    wanted = {
        "strategy": strategy,
        "default_group_id": default_group_id,
        "menu_wait_seconds": menu_wait_seconds,
        "idle_away_seconds": idle_away_seconds,
        "reply_timeout_seconds": reply_timeout_seconds,
        "max_auto_assigned": max_auto_assigned,
    }
    if not valid_settings(wanted):
        return SettingsChange(refused=INVALID_SETTINGS)

    def work(connection: Connection, supervisor: Supervisor) -> tuple[dict[str, Any], dict[str, Any]] | Refused:
        before = supervisor.settings
        if default_group_id is None:
            if before["default_group_id"] is not None:
                return Refused(DEFAULT_GROUP_REQUIRED)
        else:
            group = supervisor.locked.groups.get(default_group_id)
            if group is None or group["deleted_at"] is not None:
                return Refused(GROUP_NOT_FOUND)
        changes = differences(before, wanted, SETTINGS_COLUMNS)
        if changes:
            connection.execute(_UPDATE_SETTINGS, {**wanted, "now": now, "tenant_id": supervisor.tenant_id})
            record(
                connection,
                supervisor,
                action=SETTINGS_UPDATE,
                target_type=SETTINGS_TABLE,
                target_id=supervisor.tenant_id,
                changes=changes,
                now=now,
            )
        after = connection.execute(_SETTINGS, {"tenant_id": supervisor.tenant_id}).mappings().one()
        return changes, dict(after)

    done = change(
        "change the settings",
        viewer,
        now=now,
        work=work,
        group_ids=() if default_group_id is None else (default_group_id,),
    )
    if isinstance(done, Refused):
        return SettingsChange(refused=done.reason)
    changes, after = done
    result = SettingsChange(changed=bool(changes), settings=_settings(after))
    limit = changes.get("max_auto_assigned")
    if limit is None or limit["to"] <= limit["from"]:
        return result
    openings = fill_openings(viewer, now=now, after="raised the limit")
    if openings is None:
        return result
    return SettingsChange(changed=True, settings=result.settings, openings=openings)


def fill_openings(viewer: views.Viewer, *, now: datetime, after: str) -> tuple[assignment.Selection, ...] | None:
    """Once a change is committed, the tenant's queue chosen for again (the end of 7.2); None when that failed.

    The failure is logged in one line, `after` saying what the change was,
    and left to the background loop; the change still succeeded.
    """
    try:
        return tuple(assignment.fill_openings(tenancy_db.runtime_engine(), tenant_id=viewer.tenant_id, now=now))
    except Exception as error:  # the change is committed; the loop fills the queue too
        logger.warning(
            "choosing for the queue of tenant %s after account %s %s failed (%s); left to the loop",
            viewer.tenant_id,
            viewer.account_id,
            after,
            type(error).__name__,
        )
        return None
