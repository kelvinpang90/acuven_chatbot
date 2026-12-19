"""A supervisor's conversation categories (CHAT-TASK-085).

DESIGN_WORKBENCH.md 0.5 section 5.6, D-13, section 8 and a part of W-14.
Plain, synchronous functions, each given who is logged in (CHAT-TASK-076's
`views.Viewer`) and the moment, for the endpoints to call. Who may change,
the locks, the record and what is done with a refusal or a database error are
CHAT-TASK-084's shared part (manage.py's `change`, `record` and `read`), not a
second one here.

- `read_categories`, for a colleague and a supervisor alike: the tenant's
  categories not deleted, by `position` and then id -- the menu's order
  (grouping.py) -- each with its id, name, description, group (id and name)
  and position.
- `create_category`, `update_category`, `delete_category`: a supervisor's
  alone. A category that is not there, another tenant's or deleted is
  `CATEGORY_NOT_FOUND`. Updating changes only what is given (`UNCHANGED`, the
  default, leaves a column as it is); deleting writes `deleted_at`, so the
  assignment records still name it.

A name is kept with its first and last whitespace off, and is then 1 to 24
characters (D-13: a WhatsApp list row's title), none of them a control
character (Unicode's Cc); and the whole of it may not be a number
`grouping.menu_number` reads (full width too): the customer typing a number
is first taken as a row of the menu, and would get another category. Written
wrong, it is `INVALID_NAME`. No other category of the tenant not deleted may
have the same name, compared as grouping.py recognises a name the customer
typed -- first and last whitespace off, casefolded, in Python and never by
MySQL's collation -- for the customer typing it would only ever get the
first (`NAME_TAKEN`). A category deleted does not count, nor the one updated
itself.

A description may be left out (None); otherwise it is kept with its first and
last whitespace off, at most 255 characters and none a control character,
empty kept as none; written wrong, `INVALID_DESCRIPTION`. The position is a
whole number from 0 to 32767 (`INVALID_POSITION`); a category created without
one goes last, one more than the largest of those not deleted -- never past
32767 -- or 0 when there are none. Each of those is judged before the
database is touched. The group must be the tenant's and not deleted
(`GROUP_NOT_FOUND`), judged on its row locked shared, after the settings row:
`bulk.delete_group` takes the settings row first as well, so a group being
deleted and a category being pointed to it are one after the other, never
both. A tenant has at most ten categories not deleted (D-13), counted under
the locks (`TOO_MANY_CATEGORIES`).

What a customer's menu not yet answered keeps is the categories' ids;
one deleted since and then tapped is grouping.py's to deal with, as it does
now. No conversation is touched here.

Each change that changes something writes one config_change row, the target
the `conversation_category` row: `conversation_category.create` with every
column set, from none; `conversation_category.update` with each column that
changed, from and to; `conversation_category.delete` with `deleted_at`. One
that would change nothing succeeds and writes nothing. This module only ever
adds config_change rows, through `manage.record`.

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

from app.tenancy.models import ConversationCategory
from app.workbench import grouping, manage, views

CATEGORY = ConversationCategory.__table__

# Why a change was refused, with nothing changed.
SUPERVISOR_ONLY = manage.SUPERVISOR_ONLY
GROUP_NOT_FOUND = manage.GROUP_NOT_FOUND
CATEGORY_NOT_FOUND = "category_not_found"
INVALID_NAME = "invalid_name"
INVALID_DESCRIPTION = "invalid_description"
INVALID_POSITION = "invalid_position"
NAME_TAKEN = "name_taken"
TOO_MANY_CATEGORIES = "too_many_categories"
REASONS = (
    SUPERVISOR_ONLY,
    GROUP_NOT_FOUND,
    CATEGORY_NOT_FOUND,
    INVALID_NAME,
    INVALID_DESCRIPTION,
    INVALID_POSITION,
    NAME_TAKEN,
    TOO_MANY_CATEGORIES,
)

# The records (section 8, R-9.31).
TABLE = "conversation_category"
CREATE = "conversation_category.create"
UPDATE = "conversation_category.update"
DELETE = "conversation_category.delete"

# A name: at most this many characters, its first and last whitespace off (VARCHAR(24), D-13).
NAME_LENGTH = 24
# A description: at most this many (VARCHAR(255), 5.6).
DESCRIPTION_LENGTH = 255
# Control characters: neither a menu row's title nor the model's sentence holds them.
BAD_CATEGORY = "Cc"
# The position: SMALLINT, from 0.
POSITION_LOWEST = 0
POSITION_HIGHEST = 32767
# At most this many not deleted a tenant (D-13), the menu's rows.
CATEGORIES_LIMIT = grouping.MAX_CATEGORIES
# The columns a supervisor sets, in the order the record gives them.
COLUMNS = ("name", "description", "group_id", "position")

_CATEGORY_SELECT = (
    "SELECT c.id, c.name, c.description, c.group_id, g.name AS group_name, c.position"
    " FROM conversation_category c JOIN agent_group g ON g.id = c.group_id"
)
# In the menu's order, grouping.py's: position, then id.
_CATEGORIES = sa.text(
    _CATEGORY_SELECT + " WHERE c.tenant_id = :tenant_id AND c.deleted_at IS NULL ORDER BY c.position, c.id"
)
# Under the locks, so it is the latest committed and not the transaction's snapshot.
_SHARE_CATEGORY = sa.text(_CATEGORY_SELECT + " WHERE c.id = :id FOR SHARE")
_SHARE_LIVE = sa.text(
    "SELECT id, name, position FROM conversation_category WHERE tenant_id = :tenant_id AND deleted_at IS NULL"
    " FOR SHARE"
)
# A plain read: a category's tenant never changes, and another tenant's row is not locked.
_CATEGORY_TENANT = sa.text("SELECT tenant_id FROM conversation_category WHERE id = :id")
_LOCK_CATEGORY = sa.text(
    "SELECT id, tenant_id, name, description, group_id, position, deleted_at FROM conversation_category"
    " WHERE id = :id FOR UPDATE"
)
_DELETE = sa.text("UPDATE conversation_category SET deleted_at = :now WHERE id = :id")


class _Unchanged:
    """What an update leaves as it is: a column not given."""

    def __repr__(self) -> str:
        return "UNCHANGED"


UNCHANGED: Any = _Unchanged()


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
class Category:
    """A category not deleted, and the group it goes to."""

    id: int
    name: str
    description: str | None
    group: views.Named
    position: int


@dataclass(frozen=True)
class CategoryChange:
    """What creating, updating or deleting a category came to.

    `refused`: None when it was done, else one of `REASONS` and nothing was
    changed. `changed`: something was written. `category_id`: the category,
    the new one's when created; None when refused. `category`: as committed
    after creating or updating; None when refused or deleted.
    """

    refused: str | None = None
    changed: bool = False
    category_id: int | None = None
    category: Category | None = None

    @property
    def done(self) -> bool:
        return self.refused is None


# -- the rules, without a database ----------------------------------------------------------


def _clean_text(text: str) -> str | None:
    text = text.strip()
    if any(unicodedata.category(character) == BAD_CATEGORY for character in text):
        return None
    return text


def clean_name(name: object) -> str | None:
    """The name as kept, its first and last whitespace off; None when it is written wrong."""
    if not isinstance(name, str):
        return None
    name = _clean_text(name)
    if name is None or not 1 <= len(name) <= NAME_LENGTH:
        return None
    if grouping.menu_number(name) is not None:
        return None
    return name


def description_written_wrong(description: object) -> bool:
    """Whether the description is neither none nor text of at most 255 characters without a control character."""
    if description is None:
        return False
    if not isinstance(description, str):
        return True
    description = _clean_text(description)
    return description is None or len(description) > DESCRIPTION_LENGTH


def clean_description(description: str | None) -> str | None:
    """A description not written wrong as kept: its first and last whitespace off, empty as none."""
    if description is None:
        return None
    return description.strip() or None


def valid_position(position: object) -> bool:
    """A whole number from 0 to 32767."""
    if isinstance(position, bool) or not isinstance(position, int):
        return False
    return POSITION_LOWEST <= position <= POSITION_HIGHEST


def name_key(name: str) -> str:
    """What two names are compared by, as grouping.py recognises a name typed: whitespace off, casefolded."""
    return name.strip().casefold()


def name_taken(name: str, others: Iterable[tuple[int, str]], *, own_id: int | None = None) -> bool:
    """Whether a category of `others`, (id, name) each and not `own_id`, has the same name."""
    key = name_key(name)
    return any(category_id != own_id and name_key(other) == key for category_id, other in others)


def last_position(positions: Iterable[int]) -> int:
    """Where a category created without a position goes: after the largest, never past 32767; 0 for none."""
    positions = list(positions)
    if not positions:
        return POSITION_LOWEST
    return min(max(positions) + 1, POSITION_HIGHEST)


# -- reading ---------------------------------------------------------------------------------


def _category(row: Mapping[str, Any]) -> Category:
    return Category(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        group=views.Named(row["group_id"], row["group_name"]),
        position=row["position"],
    )


def read_categories(viewer: views.Viewer) -> tuple[Category, ...]:
    """The tenant's categories not deleted, in the menu's order, for a colleague or a supervisor."""
    viewer = views.check_viewer(viewer)
    rows = manage.read(
        "read the categories",
        lambda connection: connection.execute(_CATEGORIES, {"tenant_id": viewer.tenant_id}).mappings().all(),
    )
    return tuple(_category(row) for row in rows)


# -- changing --------------------------------------------------------------------------------


def _live(connection: Connection, tenant_id: int) -> list[Mapping[str, Any]]:
    return list(connection.execute(_SHARE_LIVE, {"tenant_id": tenant_id}).mappings())


def _group_live(supervisor: manage.Supervisor, group_id: int) -> bool:
    """The group as locked is the tenant's and not deleted."""
    group = supervisor.locked.groups.get(group_id)
    return group is not None and group["deleted_at"] is None


def _locked_category(connection: Connection, supervisor: manage.Supervisor, category_id: int) -> dict[str, Any] | None:
    """The category, locked, when it is the tenant's and not deleted."""
    if connection.execute(_CATEGORY_TENANT, {"id": category_id}).scalar() != supervisor.tenant_id:
        return None
    row = connection.execute(_LOCK_CATEGORY, {"id": category_id}).mappings().first()
    if row is None or row["tenant_id"] != supervisor.tenant_id or row["deleted_at"] is not None:
        return None
    return dict(row)


def _committed(connection: Connection, category_id: int) -> Category:
    return _category(connection.execute(_SHARE_CATEGORY, {"id": category_id}).mappings().one())


def create_category(
    viewer: views.Viewer,
    *,
    name: str,
    group_id: int,
    description: str | None = None,
    position: int | None = None,
    now: datetime,
) -> CategoryChange:
    """A supervisor creates a category; without a position it goes last. Refused as one of `REASONS`."""
    viewer = views.check_viewer(viewer)
    group_id = _id(group_id, "group")
    now = _moment(now)
    name = clean_name(name)
    if name is None:
        return CategoryChange(refused=INVALID_NAME)
    if description_written_wrong(description):
        return CategoryChange(refused=INVALID_DESCRIPTION)
    description = clean_description(description)
    if position is not None and not valid_position(position):
        return CategoryChange(refused=INVALID_POSITION)

    def work(connection: Connection, supervisor: manage.Supervisor) -> Category | manage.Refused:
        if not _group_live(supervisor, group_id):
            return manage.Refused(GROUP_NOT_FOUND)
        live = _live(connection, supervisor.tenant_id)
        if len(live) >= CATEGORIES_LIMIT:
            return manage.Refused(TOO_MANY_CATEGORIES)
        if name_taken(name, ((row["id"], row["name"]) for row in live)):
            return manage.Refused(NAME_TAKEN)
        wanted = {
            "name": name,
            "description": description,
            "group_id": group_id,
            "position": last_position(row["position"] for row in live) if position is None else position,
        }
        category_id = connection.execute(
            CATEGORY.insert().values(tenant_id=supervisor.tenant_id, **wanted)
        ).inserted_primary_key[0]
        manage.record(
            connection,
            supervisor,
            action=CREATE,
            target_type=TABLE,
            target_id=category_id,
            changes=manage.differences(dict.fromkeys(COLUMNS), wanted, COLUMNS),
            now=now,
        )
        return _committed(connection, category_id)

    done = manage.change("create the category", viewer, now=now, work=work, group_ids=(group_id,))
    if isinstance(done, manage.Refused):
        return CategoryChange(refused=done.reason)
    return CategoryChange(changed=True, category_id=done.id, category=done)


def update_category(
    viewer: views.Viewer,
    category_id: int,
    *,
    name: str = UNCHANGED,
    description: str | None = UNCHANGED,
    group_id: int = UNCHANGED,
    position: int = UNCHANGED,
    now: datetime,
) -> CategoryChange:
    """A supervisor changes what is given of a category, the rest as it is; nothing changed writes nothing.

    A description of None or only whitespace clears it. Refused, as one of
    `REASONS`, with nothing changed.
    """
    viewer = views.check_viewer(viewer)
    category_id = _id(category_id, "category")
    now = _moment(now)
    given: dict[str, Any] = {}
    if name is not UNCHANGED:
        given["name"] = clean_name(name)
        if given["name"] is None:
            return CategoryChange(refused=INVALID_NAME)
    if description is not UNCHANGED:
        if description_written_wrong(description):
            return CategoryChange(refused=INVALID_DESCRIPTION)
        given["description"] = clean_description(description)
    if group_id is not UNCHANGED:
        given["group_id"] = _id(group_id, "group")
    if position is not UNCHANGED:
        if not valid_position(position):
            return CategoryChange(refused=INVALID_POSITION)
        given["position"] = position

    def work(connection: Connection, supervisor: manage.Supervisor) -> tuple[bool, Category] | manage.Refused:
        before = _locked_category(connection, supervisor, category_id)
        if before is None:
            return manage.Refused(CATEGORY_NOT_FOUND)
        if "group_id" in given and not _group_live(supervisor, given["group_id"]):
            return manage.Refused(GROUP_NOT_FOUND)
        changes = manage.differences(before, {**before, **given}, [column for column in COLUMNS if column in given])
        if "name" in changes:
            live = _live(connection, supervisor.tenant_id)
            if name_taken(given["name"], ((row["id"], row["name"]) for row in live), own_id=category_id):
                return manage.Refused(NAME_TAKEN)
        if changes:
            connection.execute(
                CATEGORY.update()
                .where(CATEGORY.c.id == category_id)
                .values(**{column: change["to"] for column, change in changes.items()})
            )
            manage.record(
                connection,
                supervisor,
                action=UPDATE,
                target_type=TABLE,
                target_id=category_id,
                changes=changes,
                now=now,
            )
        return bool(changes), _committed(connection, category_id)

    done = manage.change(
        "change the category",
        viewer,
        now=now,
        work=work,
        group_ids=(given["group_id"],) if "group_id" in given else (),
    )
    if isinstance(done, manage.Refused):
        return CategoryChange(refused=done.reason)
    changed, category = done
    return CategoryChange(changed=changed, category_id=category_id, category=category)


def delete_category(viewer: views.Viewer, category_id: int, *, now: datetime) -> CategoryChange:
    """A supervisor deletes a category: written deleted, so the assignment records still name it.

    The conversations are not touched: a menu not yet answered that has it
    is grouping.py's to deal with. Refused, as one of `REASONS`.
    """
    viewer = views.check_viewer(viewer)
    category_id = _id(category_id, "category")
    now = _moment(now)

    def work(connection: Connection, supervisor: manage.Supervisor) -> None | manage.Refused:
        if _locked_category(connection, supervisor, category_id) is None:
            return manage.Refused(CATEGORY_NOT_FOUND)
        connection.execute(_DELETE, {"id": category_id, "now": now})
        manage.record(
            connection,
            supervisor,
            action=DELETE,
            target_type=TABLE,
            target_id=category_id,
            changes={"deleted_at": {"from": None, "to": _recorded(now)}},
            now=now,
        )
        return None

    done = manage.change("delete the category", viewer, now=now, work=work)
    if isinstance(done, manage.Refused):
        return CategoryChange(refused=done.reason)
    return CategoryChange(changed=True, category_id=category_id)
