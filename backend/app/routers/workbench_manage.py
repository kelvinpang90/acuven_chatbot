"""The supervisor's endpoints: the settings, the groups and their members, the categories (CHAT-TASK-086).

DESIGN_WORKBENCH.md 0.5 section 8, the end of 7.3 and W-14's endpoints, over
CHAT-TASK-084's `app.workbench.manage`, CHAT-TASK-090's `app.workbench.groups`
and CHAT-TASK-085's `app.workbench.categories`, whose rules these do not
repeat. Mounted with the sign-in and the reads, only when WORKBENCH_ENABLED is
on, on either instance (`main.py`).

The common rules are the reads' (`workbench_desk.py`): no session in force is
401 not_authenticated; a session with a temporary password is 403
password_change_required; those that change something also want the
anti-forgery header, else 403 csrf_failed; every answer carries
Cache-Control: no-store; a database error is 503 database_unreachable, naming
nothing; an id in the path that is not a positive integer, or is past what an
id holds, is 404 not_found, as a group or category not there, another
tenant's or deleted is. An error is `{"detail": <code>}`, never the request's
values.

The reads are a colleague's and a supervisor's alike. Every change is a
supervisor's alone: anyone else is 403 supervisor_only before the id in the
path or the body is looked at, and nothing is changed.

A body is a JSON object of at most 4096 bytes (else 415
unsupported_media_type or 422 invalid_request, as the login's); a field not
named here is 422. An id is a JSON positive integer, a number a JSON integer,
`true`, `false` and `1.0` being neither; a text that holds an unpaired
surrogate is written badly. The DELETEs read no body and want no media type.

- `GET /settings`: `strategy`, `default_group` (`id`, `name`; null when there
  is none), `menu_wait_seconds`, `idle_away_seconds`,
  `reply_timeout_seconds`, `max_auto_assigned`, `updated_at`; 404 not_found
  when the tenant has no settings.
- `PUT /settings` with all six of `strategy`, `default_group_id` (an id or
  null), `menu_wait_seconds`, `idle_away_seconds`, `reply_timeout_seconds`
  and `max_auto_assigned`: the settings as `GET` gives them, 200.
- `GET /groups`: `groups`, each `id`, `name`, `default` (whether it is the
  default group), `members` (`id`, `username`, `enabled`).
- `POST /groups` with `{"name": <text>}`: the group, 201. `PATCH
  /groups/{id}` with `{"name": <text>}`: the group, 200. `PUT
  /groups/{id}/members` with `{"account_ids": [<id>, ...]}`, the members
  whole: the group, 200. A group answered is as one of `GET`'s, read again
  once the change is committed; one deleted meanwhile is 404 not_found.
- `DELETE /groups/{id}`: 204, no body.
- `GET /categories`: `categories`, in the menu's order, each `id`, `name`,
  `description` (null when none), `group` (`id`, `name`), `position`.
- `POST /categories` with `name` and `group_id`, and `description` (a text or
  null) and `position` (a number) if wanted: the category, 201. `PATCH
  /categories/{id}` with at least one of those four, the rest left as they
  are; `description` null clears it, the other three are never null: the
  category, 200. A category answered is as one of `GET`'s.
- `DELETE /categories/{id}`: 204, no body.

Not done, `{"detail": <code>}` by `STATUSES`: the group or category in the
path not there, or any category not there, 404 not_found; the default group or the category's group not
there 404 group_not_found; a member not there or not enabled 404
member_not_found; the numbers out of their bounds, a name or a description
written badly, a position out of its bounds or more than 200 members 422
invalid_request; `name_taken`, `default_group`, `group_has_categories`,
`no_default_group`, `too_many_categories` and `default_group_required` 409,
and any other reason the rules give 409 as given; `supervisor_only` 403, the
operator no longer the tenant's supervisor when the rules read them again.

What counts as an operation (7.3), moving `idle_due_at` on through
`desk.touch`: each change once it is done, one that changed nothing too.
The reads do not count, nor does anything refused. The WhatsApp reminders a
deletion of a group claimed are sent with `followup.remind` after the answer,
on the threadpool; their failure is logged and changes nothing in it.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.background import BackgroundTask

from app.routers import workbench, workbench_desk
from app.routers.workbench import NO_STORE, SignedIn
from app.routers.workbench_desk import as_json, changing, viewer_of
from app.tenancy import db as tenancy_db
from app.workbench import bulk, categories, followup, groups, manage, views

logger = logging.getLogger(__name__)

T = TypeVar("T")

router = APIRouter(prefix="/api/workbench")

NOT_FOUND = workbench_desk.NOT_FOUND
CONFLICT = 409

# The fields each body may have.
SETTINGS_FIELDS = manage.SETTINGS_COLUMNS
GROUP_FIELDS = ("name",)
MEMBERS_FIELDS = ("account_ids",)
CATEGORY_FIELDS = categories.COLUMNS
CATEGORY_REQUIRED = ("name", "group_id")

# What the rules judge written badly: answered as a body written badly.
WRITTEN_BADLY = frozenset(
    {
        manage.INVALID_SETTINGS,
        groups.INVALID_NAME,
        groups.TOO_MANY_MEMBERS,
        categories.INVALID_NAME,
        categories.INVALID_DESCRIPTION,
        categories.INVALID_POSITION,
    }
)
# What each reason the rules give is answered with; one not here is CONFLICT.
STATUSES = {
    manage.SUPERVISOR_ONLY: 403,
    manage.GROUP_NOT_FOUND: 404,
    groups.MEMBER_NOT_FOUND: 404,
    categories.CATEGORY_NOT_FOUND: 404,
    **dict.fromkeys(WRITTEN_BADLY, 422),
    groups.NAME_TAKEN: CONFLICT,
    categories.NAME_TAKEN: CONFLICT,
    bulk.DEFAULT_GROUP: CONFLICT,
    bulk.GROUP_HAS_CATEGORIES: CONFLICT,
    bulk.NO_DEFAULT_GROUP: CONFLICT,
    categories.TOO_MANY_CATEGORIES: CONFLICT,
    manage.DEFAULT_GROUP_REQUIRED: CONFLICT,
}


def _not_found() -> Exception:
    return workbench.refusal(404, NOT_FOUND)


def _refused(reason: str, *, in_path: str | None = None) -> Exception:
    """Not done: the reason's status and detail; `in_path`, the reason that the one in the path is not there.

    A category not there is always 404 not_found, the only category a change names being the one in its path.
    """
    if reason in (in_path, categories.CATEGORY_NOT_FOUND):
        return _not_found()
    detail = workbench.INVALID_REQUEST if reason in WRITTEN_BADLY else reason
    return workbench.refusal(STATUSES.get(reason, CONFLICT), detail)


def _supervisor(signed: SignedIn) -> views.Viewer:
    """The viewer, when a supervisor's session; else 403 supervisor_only, before anything else is looked at."""
    viewer = viewer_of(signed)
    if viewer.role != manage.SUPERVISOR:
        raise workbench.refusal(403, manage.SUPERVISOR_ONLY)
    return viewer


# -- what is given --------------------------------------------------------------------


async def _body(request: Request, allowed: Iterable[str]) -> dict:
    """The body, a JSON object of at most 4096 bytes with no field but `allowed`; else 415 or 422."""
    workbench.check_media_type(request)
    given = await workbench.json_object(request)
    if not set(given) <= set(allowed):
        raise workbench_desk.invalid()
    return given


def _required(given: dict, names: Sequence[str]) -> None:
    if any(name not in given for name in names):
        raise workbench_desk.invalid()


def _whole(value: object) -> int:
    # bool is an int to Python, and `true` is no number.
    if isinstance(value, bool) or not isinstance(value, int):
        raise workbench_desk.invalid()
    return value


def _id(value: object) -> int:
    value = _whole(value)
    if not 0 < value <= workbench_desk.MAX_ID:
        raise workbench_desk.invalid()
    return value


def _text(value: object) -> str:
    """A text that can be written in UTF-8: no unpaired surrogate."""
    if not isinstance(value, str):
        raise workbench_desk.invalid()
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise workbench_desk.invalid() from None
    return value


def _ids(value: object) -> list[int]:
    if not isinstance(value, list):
        raise workbench_desk.invalid()
    return [_id(item) for item in value]


# -- what is answered -----------------------------------------------------------------


def _answer(content: Any, status_code: int = 200) -> JSONResponse:
    return JSONResponse(content, status_code=status_code, headers=NO_STORE)


async def _run(work: Callable[..., T], *args, **kwargs) -> T:
    """`work` on the threadpool; a database error as 503."""
    try:
        return await run_in_threadpool(work, *args, **kwargs)
    except views.ViewsUnavailable as error:  # manage.ManageUnavailable is one
        raise workbench.unreachable(error) from None


def _group(viewer: views.Viewer, group_id: int) -> groups.Group | None:
    """The group as `read_groups` gives it; None when it is not there."""
    found = groups.read_groups(viewer, now=workbench.local_now())
    return next((group for group in found if group.id == group_id), None)


async def _group_answer(viewer: views.Viewer, change: groups.GroupChange, status_code: int = 200) -> JSONResponse:
    """A group change done: an operation, then the group read again."""
    await workbench_desk.operation(viewer)
    group = await _run(_group, viewer, change.group_id)
    if group is None:
        raise _not_found()
    return _answer(as_json(group), status_code)


def _remind(claims: tuple) -> None:
    """After the answer: the WhatsApp reminders a deletion claimed. Raises nothing."""
    try:
        followup.remind(tenancy_db.runtime_engine(), claims)
    except Exception as error:  # the group is deleted and the page notices are there
        logger.warning("reminding the supervisors after a group was deleted failed (%s)", type(error).__name__)


def _deleted() -> Response:
    return Response(status_code=204, headers=NO_STORE)


# -- the settings -----------------------------------------------------------------------


@router.get("/settings")
async def read_settings(signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """The tenant's settings. No operation."""
    found = await _run(manage.read_settings, viewer_of(signed))
    if found is None:
        raise _not_found()
    return _answer(as_json(found))


@router.put("/settings")
async def update_settings(request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor sets all six. An operation once done."""
    viewer = _supervisor(signed)
    given = await _body(request, SETTINGS_FIELDS)
    _required(given, SETTINGS_FIELDS)
    default_group_id = given["default_group_id"]
    change = await _run(
        manage.update_settings,
        viewer,
        strategy=_text(given["strategy"]),
        default_group_id=None if default_group_id is None else _id(default_group_id),
        **{name: _whole(given[name]) for name in manage.NUMBERS},
        now=workbench.local_now(),
    )
    if not change.done:
        raise _refused(change.refused)
    await workbench_desk.operation(viewer)
    return _answer(as_json(change.settings))


# -- the groups -------------------------------------------------------------------------


@router.get("/groups")
async def read_groups(signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """The tenant's groups and their members. No operation."""
    found = await _run(groups.read_groups, viewer_of(signed), now=workbench.local_now())
    return _answer({"groups": as_json(found)})


@router.post("/groups")
async def create_group(request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor creates a group, with no members. An operation once done."""
    viewer = _supervisor(signed)
    given = await _body(request, GROUP_FIELDS)
    _required(given, GROUP_FIELDS)
    change = await _run(groups.create_group, viewer, name=_text(given["name"]), now=workbench.local_now())
    if not change.done:
        raise _refused(change.refused)
    return await _group_answer(viewer, change, 201)


@router.patch("/groups/{group_id}")
async def rename_group(group_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor renames a group. An operation once done."""
    viewer = _supervisor(signed)
    found_id = workbench_desk.path_id(group_id)
    given = await _body(request, GROUP_FIELDS)
    _required(given, GROUP_FIELDS)
    change = await _run(groups.rename_group, viewer, found_id, name=_text(given["name"]), now=workbench.local_now())
    if not change.done:
        raise _refused(change.refused, in_path=groups.GROUP_NOT_FOUND)
    return await _group_answer(viewer, change)


@router.put("/groups/{group_id}/members")
async def set_members(group_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor gives a group's members whole. An operation once done."""
    viewer = _supervisor(signed)
    found_id = workbench_desk.path_id(group_id)
    given = await _body(request, MEMBERS_FIELDS)
    _required(given, MEMBERS_FIELDS)
    change = await _run(
        groups.set_members, viewer, found_id, account_ids=_ids(given["account_ids"]), now=workbench.local_now()
    )
    if not change.done:
        raise _refused(change.refused, in_path=groups.GROUP_NOT_FOUND)
    return await _group_answer(viewer, change)


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str, signed: SignedIn = Depends(changing)) -> Response:
    """A supervisor deletes a group; its conversations join the default group's. An operation once done."""
    viewer = _supervisor(signed)
    found_id = workbench_desk.path_id(group_id)
    deletion = await _run(groups.delete_group, viewer, found_id, now=workbench.local_now())
    if not deletion.done:
        raise _refused(deletion.refused, in_path=groups.GROUP_NOT_FOUND)
    await workbench_desk.operation(viewer)
    if not deletion.claims:
        return _deleted()
    # The reminders after the answer; a sync task runs on the threadpool.
    return Response(status_code=204, headers=NO_STORE, background=BackgroundTask(_remind, deletion.claims))


# -- the categories ---------------------------------------------------------------------


def _category_fields(given: dict) -> dict[str, Any]:
    """What is given of a category, each as the rules take it."""
    fields: dict[str, Any] = {}
    if "name" in given:
        fields["name"] = _text(given["name"])
    if "description" in given:
        fields["description"] = None if given["description"] is None else _text(given["description"])
    if "group_id" in given:
        fields["group_id"] = _id(given["group_id"])
    if "position" in given:
        fields["position"] = _whole(given["position"])
    return fields


@router.get("/categories")
async def read_categories(signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """The tenant's categories, in the menu's order. No operation."""
    found = await _run(categories.read_categories, viewer_of(signed))
    return _answer({"categories": as_json(found)})


@router.post("/categories")
async def create_category(request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor creates a category; without a position it goes last. An operation once done."""
    viewer = _supervisor(signed)
    given = await _body(request, CATEGORY_FIELDS)
    _required(given, CATEGORY_REQUIRED)
    change = await _run(categories.create_category, viewer, **_category_fields(given), now=workbench.local_now())
    if not change.done:
        raise _refused(change.refused)
    await workbench_desk.operation(viewer)
    return _answer(as_json(change.category), 201)


@router.patch("/categories/{category_id}")
async def update_category(category_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor changes what is given of a category. An operation once done."""
    viewer = _supervisor(signed)
    found_id = workbench_desk.path_id(category_id)
    given = await _body(request, CATEGORY_FIELDS)
    if not given:
        raise workbench_desk.invalid()
    change = await _run(
        categories.update_category, viewer, found_id, **_category_fields(given), now=workbench.local_now()
    )
    if not change.done:
        raise _refused(change.refused, in_path=categories.CATEGORY_NOT_FOUND)
    await workbench_desk.operation(viewer)
    return _answer(as_json(change.category))


@router.delete("/categories/{category_id}")
async def delete_category(category_id: str, signed: SignedIn = Depends(changing)) -> Response:
    """A supervisor deletes a category. An operation once done."""
    viewer = _supervisor(signed)
    found_id = workbench_desk.path_id(category_id)
    change = await _run(categories.delete_category, viewer, found_id, now=workbench.local_now())
    if not change.done:
        raise _refused(change.refused, in_path=categories.CATEGORY_NOT_FOUND)
    await workbench_desk.operation(viewer)
    return _deleted()
