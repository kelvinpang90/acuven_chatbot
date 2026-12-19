"""A supervisor's groups and their members (CHAT-TASK-090).

DESIGN_WORKBENCH.md 0.5 section 5.5, D-16, 6.3's 「删除组」, the end of 7.2,
section 8, section 10 and a part of W-14. Plain, synchronous functions, each
given who is logged in (CHAT-TASK-076's `views.Viewer`) and the moment, for
the endpoints to call. Who may change, the locks, the record and what is
done with a refusal or a database error are CHAT-TASK-084's shared part
(manage.py's `change`, `record` and `read`), not a second one here.

- `read_groups`, for a colleague and a supervisor alike: the tenant's groups
  not deleted, by id, each with its name, whether it is the default group and
  its members by username -- each member's id, username and whether they are
  enabled (not disabled and not past their expiry at the moment given).
- `create_group`, `rename_group`, `set_members`, `delete_group`: a
  supervisor's alone. A group that is not there, another tenant's or deleted
  is `GROUP_NOT_FOUND`.

A name is kept with its first and last whitespace off, and is then 1 to 64
characters, none of them a control character or a line or paragraph
separator (Unicode's Cc, Zl, Zp: a newline, a tab), and no four or more
whitespace characters in a row (`str.isspace`, the ideographic space too):
it is a reminder template's parameter (D-16), and Meta refuses those. Written
wrong, it is `INVALID_NAME`, judged before the database is touched. No other
group of the tenant not deleted may have the same name, both with their
first and last whitespace off and casefolded (`NAME_TAKEN`): the names are
read under the locks and compared in Python, never by MySQL's collation. A
group deleted does not count, nor the group renamed itself.

The members are given whole, as the accounts' ids: one given twice counts
once, and more than 200 after that is `TOO_MANY_MEMBERS`, judged before the
database; an id that is not an int is the caller's mistake, `ValueError`.
Every one must be the tenant's, and each one new to the group enabled and not
past their expiry, else `MEMBER_NOT_FOUND`; one already in it stays whatever
they are now. Whoever is taken out keeps the conversations they have (R-9.7).

Deleting a group is `bulk.delete_group`, first in the transaction (it takes
the locks itself), and only then is the operator judged, a refusal rolling
all of it back; that function's refusals are answered as they are.

Each change that changes something writes one config_change row: the action
`agent_group.create` or `agent_group.rename` with the `name`,
`agent_group.set_members` with the `account_ids` before and after (smallest
first), `agent_group.delete` with `deleted_at` and `conversations_moved` --
how many conversations joined the default group's, from 0. One that would
change nothing succeeds and writes nothing. This module only ever adds
config_change rows, through `manage.record`.

Committed: when someone was put into a group, or a group was deleted, the
tenant's queue is chosen for again (`assignment.fill_openings`, the end of
7.2); its failure is logged in one line and left to the background loop. A
deletion whose conversations took the default group's queue from empty to
not (`queued_moved` and `default_queue_was_empty`) then has the supervisors
told, `followup.notify`'s `default_group_id` -- after choosing, so a queue
emptied by it tells no one -- and the WhatsApp reminders it claimed are in
the result, for the caller to send with `followup.remind` once it has
answered.

Any database error, no usable database configured included, is
`manage.ManageUnavailable`. The caller gives the moment; no clock is read
here. Moments are naive datetimes in the container's local time, cut to the
millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy import db as tenancy_db
from app.tenancy.models import AgentGroup, AgentGroupMember
from app.workbench import assignment, bulk, followup, manage, views
from app.workbench.notices_whatsapp import Claim

GROUP = AgentGroup.__table__
MEMBER = AgentGroupMember.__table__

# Why a change was refused, with nothing changed; and bulk.delete_group's own.
SUPERVISOR_ONLY = manage.SUPERVISOR_ONLY
GROUP_NOT_FOUND = manage.GROUP_NOT_FOUND
INVALID_NAME = "invalid_name"
NAME_TAKEN = "name_taken"
TOO_MANY_MEMBERS = "too_many_members"
MEMBER_NOT_FOUND = "member_not_found"
REASONS = (
    SUPERVISOR_ONLY,
    GROUP_NOT_FOUND,
    INVALID_NAME,
    NAME_TAKEN,
    TOO_MANY_MEMBERS,
    MEMBER_NOT_FOUND,
    bulk.DEFAULT_GROUP,
    bulk.GROUP_HAS_CATEGORIES,
    bulk.NO_DEFAULT_GROUP,
)

# The records (section 8, R-9.31).
TABLE = "agent_group"
CREATE = "agent_group.create"
RENAME = "agent_group.rename"
SET_MEMBERS = "agent_group.set_members"
DELETE = "agent_group.delete"

# A name: at most this many characters, its first and last whitespace off (VARCHAR(64), 5.5).
NAME_LENGTH = 64
# Control characters, line and paragraph separators: a template parameter cannot hold them.
BAD_CATEGORIES = ("Cc", "Zl", "Zp")
# This many whitespace characters in a row, or more, Meta refuses in a parameter.
SPACES_IN_A_ROW = 4
# At most this many members a group, after one given twice is counted once.
MEMBERS_LIMIT = 200

_DEFAULT_GROUP = sa.text("SELECT default_group_id FROM assignment_settings WHERE tenant_id = :tenant_id")
_GROUPS = sa.text("SELECT id, name FROM agent_group WHERE tenant_id = :tenant_id AND deleted_at IS NULL ORDER BY id")
_MEMBERS = sa.text(
    "SELECT m.group_id, a.id, a.username, a.disabled_at, a.expires_at FROM agent_group_member m"
    " JOIN agent_group g ON g.id = m.group_id JOIN workbench_account a ON a.id = m.account_id"
    " WHERE g.tenant_id = :tenant_id AND g.deleted_at IS NULL AND a.tenant_id = :tenant_id"
)
# Under the locks, so it is the latest committed and not the transaction's snapshot.
_SHARE_NAMES = sa.text("SELECT id, name FROM agent_group WHERE tenant_id = :tenant_id AND deleted_at IS NULL FOR SHARE")
_RENAME = sa.text("UPDATE agent_group SET name = :name WHERE id = :id")
_LOCK_MEMBERS = sa.text("SELECT account_id FROM agent_group_member WHERE group_id = :group_id FOR UPDATE")
_REMOVE_MEMBERS = sa.text(
    "DELETE FROM agent_group_member WHERE group_id = :group_id AND account_id IN :ids"
).bindparams(sa.bindparam("ids", expanding=True))


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _id(value: object, what: str) -> int:
    # bool is an int to Python, and True is no id.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"the {what}'s id must be an int")
    return value


def _recorded(value: Any) -> Any:
    """A value as `changes` keeps it: a moment spelled as services/clock.py spells one."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return value


# -- what is answered ---------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    """A colleague in a group. `enabled`: not disabled and not past their expiry at the moment given."""

    id: int
    username: str
    enabled: bool


@dataclass(frozen=True)
class Group:
    """A group not deleted, its members by username."""

    id: int
    name: str
    default: bool
    members: tuple[Member, ...]


@dataclass(frozen=True)
class GroupChange:
    """What creating, renaming or setting the members of a group came to.

    `refused`: None when it was done, else one of `REASONS` and nothing was
    changed. `changed`: something was written. `group_id`: the group, the new
    one's when created; None when refused. `name`: as kept, after creating or
    renaming. `account_ids`: the members as committed, smallest first, after
    setting them. `openings`: what choosing for the queue did after someone
    was put in; None when it was not tried or failed.
    """

    refused: str | None = None
    changed: bool = False
    group_id: int | None = None
    name: str | None = None
    account_ids: tuple[int, ...] | None = None
    openings: tuple[assignment.Selection, ...] | None = None

    @property
    def done(self) -> bool:
        return self.refused is None


@dataclass(frozen=True)
class GroupDeletion:
    """What deleting a group came to.

    `refused`: None when it was done, else one of `REASONS` and nothing was
    changed. `deleted`: `bulk.delete_group`'s result, None when refused.
    `openings`: what choosing for the queue did; None when it failed.
    `claims`: the WhatsApp reminders to send with `followup.remind`.
    """

    refused: str | None = None
    deleted: bulk.GroupDeleted | None = None
    openings: tuple[assignment.Selection, ...] | None = None
    claims: tuple[Claim, ...] = ()

    @property
    def done(self) -> bool:
        return self.refused is None


# -- the rules, without a database ----------------------------------------------------------


def clean_name(name: object) -> str | None:
    """The name as kept, its first and last whitespace off; None when it is written wrong."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if not 1 <= len(name) <= NAME_LENGTH:
        return None
    in_a_row = 0
    for character in name:
        if unicodedata.category(character) in BAD_CATEGORIES:
            return None
        in_a_row = in_a_row + 1 if character.isspace() else 0
        if in_a_row >= SPACES_IN_A_ROW:
            return None
    return name


def name_key(name: str) -> str:
    """What two names are compared by: their first and last whitespace off, casefolded."""
    return name.strip().casefold()


def name_taken(name: str, others: Iterable[tuple[int, str]], *, own_id: int | None = None) -> bool:
    """Whether a group of `others`, (id, name) each and not `own_id`, has the same name."""
    key = name_key(name)
    return any(group_id != own_id and name_key(other) == key for group_id, other in others)


def member_ids(account_ids: Iterable[object]) -> tuple[int, ...]:
    """The members given, each once, smallest first; `ValueError` for one that is not an int."""
    ids = set()
    for account_id in account_ids:
        if isinstance(account_id, bool) or not isinstance(account_id, int):
            raise ValueError("each member's account id must be an int")
        ids.add(account_id)
    return tuple(sorted(ids))


def enabled(account: Mapping[str, Any], now: datetime) -> bool:
    """Not disabled, and not past their expiry."""
    if account["disabled_at"] is not None:
        return False
    return account["expires_at"] is None or account["expires_at"] > now


# -- reading ---------------------------------------------------------------------------------


def read_groups(viewer: views.Viewer, *, now: datetime) -> tuple[Group, ...]:
    """The tenant's groups not deleted, by id, for a colleague or a supervisor; members by username."""
    viewer = views.check_viewer(viewer)
    now = _moment(now)

    def work(connection: Connection) -> tuple[Any, list[Any], list[Any]]:
        params = {"tenant_id": viewer.tenant_id}
        default = connection.execute(_DEFAULT_GROUP, params).scalar()
        return default, connection.execute(_GROUPS, params).all(), connection.execute(_MEMBERS, params).mappings().all()

    default, groups, members = manage.read("read the groups", work)
    by_group: dict[int, list[Member]] = {}
    for row in members:
        by_group.setdefault(row["group_id"], []).append(Member(row["id"], row["username"], enabled(row, now)))
    return tuple(
        Group(
            id=group.id,
            name=group.name,
            default=group.id == default,
            members=tuple(sorted(by_group.get(group.id, ()), key=lambda member: (member.username, member.id))),
        )
        for group in groups
    )


# -- changing --------------------------------------------------------------------------------


def _names(connection: Connection, tenant_id: int) -> list[tuple[int, str]]:
    return [(row.id, row.name) for row in connection.execute(_SHARE_NAMES, {"tenant_id": tenant_id})]


def _live(supervisor: manage.Supervisor, group_id: int) -> Mapping[str, Any] | None:
    """The group as locked, when it is the tenant's and not deleted."""
    group = supervisor.locked.groups.get(group_id)
    return None if group is None or group["deleted_at"] is not None else group


def create_group(viewer: views.Viewer, *, name: str, now: datetime) -> GroupChange:
    """A supervisor creates a group, with no members; refused as one of `REASONS` with nothing changed."""
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    name = clean_name(name)
    if name is None:
        return GroupChange(refused=INVALID_NAME)

    def work(connection: Connection, supervisor: manage.Supervisor) -> int | manage.Refused:
        if name_taken(name, _names(connection, supervisor.tenant_id)):
            return manage.Refused(NAME_TAKEN)
        group_id = connection.execute(
            GROUP.insert().values(tenant_id=supervisor.tenant_id, name=name, created_at=now)
        ).inserted_primary_key[0]
        manage.record(
            connection,
            supervisor,
            action=CREATE,
            target_type=TABLE,
            target_id=group_id,
            changes={"name": {"from": None, "to": name}},
            now=now,
        )
        return group_id

    done = manage.change("create the group", viewer, now=now, work=work)
    if isinstance(done, manage.Refused):
        return GroupChange(refused=done.reason)
    return GroupChange(changed=True, group_id=done, name=name)


def rename_group(viewer: views.Viewer, group_id: int, *, name: str, now: datetime) -> GroupChange:
    """A supervisor renames a group; the same name as now succeeds and writes nothing."""
    viewer = views.check_viewer(viewer)
    group_id = _id(group_id, "group")
    now = _moment(now)
    name = clean_name(name)
    if name is None:
        return GroupChange(refused=INVALID_NAME)

    def work(connection: Connection, supervisor: manage.Supervisor) -> bool | manage.Refused:
        group = _live(supervisor, group_id)
        if group is None:
            return manage.Refused(GROUP_NOT_FOUND)
        if group["name"] == name:
            return False
        if name_taken(name, _names(connection, supervisor.tenant_id), own_id=group_id):
            return manage.Refused(NAME_TAKEN)
        connection.execute(_RENAME, {"name": name, "id": group_id})
        manage.record(
            connection,
            supervisor,
            action=RENAME,
            target_type=TABLE,
            target_id=group_id,
            changes={"name": {"from": group["name"], "to": name}},
            now=now,
        )
        return True

    done = manage.change("rename the group", viewer, now=now, work=work, group_ids=(group_id,))
    if isinstance(done, manage.Refused):
        return GroupChange(refused=done.reason)
    return GroupChange(changed=done, group_id=group_id, name=name)


def set_members(viewer: views.Viewer, group_id: int, *, account_ids: Iterable[int], now: datetime) -> GroupChange:
    """A supervisor gives a group's members whole; those put in have the queue chosen for once committed.

    Refused, as one of `REASONS`, with nothing changed; the same members as
    now succeed and write nothing. Whoever is taken out keeps what they have.
    """
    viewer = views.check_viewer(viewer)
    group_id = _id(group_id, "group")
    now = _moment(now)
    wanted = member_ids(account_ids)
    if len(wanted) > MEMBERS_LIMIT:
        return GroupChange(refused=TOO_MANY_MEMBERS)

    def work(connection: Connection, supervisor: manage.Supervisor) -> tuple[bool, bool] | manage.Refused:
        if _live(supervisor, group_id) is None:
            return manage.Refused(GROUP_NOT_FOUND)
        before = tuple(sorted(connection.execute(_LOCK_MEMBERS, {"group_id": group_id}).scalars()))
        accounts = supervisor.locked.accounts
        added = sorted(set(wanted) - set(before))
        removed = sorted(set(before) - set(wanted))
        if any(account_id not in accounts for account_id in wanted):
            return manage.Refused(MEMBER_NOT_FOUND)
        if not all(enabled(accounts[account_id], now) for account_id in added):
            return manage.Refused(MEMBER_NOT_FOUND)
        if not added and not removed:
            return False, False
        if removed:
            connection.execute(_REMOVE_MEMBERS, {"group_id": group_id, "ids": removed})
        if added:
            connection.execute(
                MEMBER.insert(),
                [{"group_id": group_id, "account_id": account_id, "created_at": now} for account_id in added],
            )
        manage.record(
            connection,
            supervisor,
            action=SET_MEMBERS,
            target_type=TABLE,
            target_id=group_id,
            changes={"account_ids": {"from": list(before), "to": list(wanted)}},
            now=now,
        )
        return True, bool(added)

    done = manage.change(
        "set the group's members", viewer, now=now, work=work, account_ids=wanted, group_ids=(group_id,)
    )
    if isinstance(done, manage.Refused):
        return GroupChange(refused=done.reason)
    changed, put_in = done
    result = GroupChange(changed=changed, group_id=group_id, account_ids=wanted)
    if not put_in:
        return result
    openings = manage.fill_openings(viewer, now=now, after="put someone into a group")
    return GroupChange(changed=True, group_id=group_id, account_ids=wanted, openings=openings)


def delete_group(viewer: views.Viewer, group_id: int, *, now: datetime) -> GroupDeletion:
    """A supervisor deletes a group, its conversations joining the default group's (6.3 删除组, R-9.7).

    `bulk.delete_group` first in the transaction, then the operator judged;
    refused, as one of `REASONS`, with nothing changed. Once committed, the
    queue is chosen for, then the supervisors told when the default group's
    queue went from empty to not; the reminders claimed are in the result.
    """
    viewer = views.check_viewer(viewer)
    group_id = _id(group_id, "group")
    now = _moment(now)

    def first(connection: Connection) -> bulk.GroupDeleted | manage.Refused:
        deleted = bulk.delete_group(
            connection, tenant_id=viewer.tenant_id, group_id=group_id, actor_id=viewer.account_id, now=now
        )
        return deleted if deleted.done else manage.Refused(deleted.refused)

    def work(connection: Connection, supervisor: manage.Supervisor) -> bulk.GroupDeleted:
        deleted = supervisor.first
        manage.record(
            connection,
            supervisor,
            action=DELETE,
            target_type=TABLE,
            target_id=group_id,
            changes={
                "deleted_at": {"from": None, "to": _recorded(now)},
                "conversations_moved": {"from": 0, "to": len(deleted.moved)},
            },
            now=now,
        )
        return deleted

    done = manage.change("delete the group", viewer, now=now, work=work, first=first)
    if isinstance(done, manage.Refused):
        return GroupDeletion(refused=done.reason)
    openings = manage.fill_openings(viewer, now=now, after="deleted a group")
    claims: tuple[Claim, ...] = ()
    if done.queued_moved > 0 and done.default_queue_was_empty:
        claims = followup.notify(
            tenancy_db.runtime_engine(), tenant_id=viewer.tenant_id, now=now, default_group_id=done.default_group_id
        )
    return GroupDeletion(deleted=done, openings=openings, claims=claims)
