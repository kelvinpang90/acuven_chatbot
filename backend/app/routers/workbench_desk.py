"""The workbench's reads: changes, the list, one conversation, its originals, its templates, the team, notices, presence (CHAT-TASK-078).

DESIGN_WORKBENCH.md 0.5 section 8, D-32, the end of 7.3, and W-12's
endpoints, over CHAT-TASK-076's `app.workbench.views` and CHAT-TASK-077's
`app.workbench.desk`, whose rules these do not repeat. Mounted with the
sign-in (`workbench.py`), only when WORKBENCH_ENABLED is on, on either
instance (`main.py`).

The common rules are the sign-in's, by its dependencies and helpers: no
session in force is 401 not_authenticated; a session with a temporary password
is 403 password_change_required; the two that change something also want the
anti-forgery header, else 403 csrf_failed; every answer carries Cache-Control:
no-store; a database error is 503 database_unreachable, naming nothing; every
read and write runs on the threadpool, never on the event loop. An error is
`{"detail": <code>}`, never the request's values: a query parameter written
badly, or given twice, is 422 invalid_request; an id in the path that is not a
positive integer, or is past what an id holds, is 404 not_found, as one not
there or not seen is. Parameters not named here are ignored.

Moments are given in the container's local time with its offset, to the
millisecond, as the sign-in's `expires_at`. `since` takes the same writing,
and a `+` sent unencoded, which arrives as a space, is read as a `+`; one
without an offset, or one too early or too late to be converted, is 422.

What counts as an operation (7.3), moving `idle_due_at` on through
`desk.touch` once the endpoint has succeeded: opening a conversation and
paging back through its messages, unless `background` is exactly `1` (D-32;
any other value is as if not given); reading its templates; marking a notice
read; going online or away. The changes, the list, the team and the list of
notices do not count, nor does an original, nor a 404.

The operations' endpoints (`workbench_actions.py`, CHAT-TASK-083) share
`changing`, `viewer_of`, `path_id`, `invalid`, `operation` and `as_json`.

Every answer is a JSON object; the fields are the result dataclasses' own,
every one given, by the same names (W-18 builds on these):

- A *summary*: `id`, `channel_id`, `customer_ref`, `state`, `via`, `since`,
  `hold`, `last_message_at`, `updated_at`, `assignee`, `assigned_at`,
  `group`, `waiting_for_group`, `queued_at`, `reply_due_at`, `phone_touched`,
  `assigning`. A *named* (a colleague, group or category): `id`, `name`;
  either may be null where it stands.
- `GET /changes?since=&held=`: `held` the ids of the conversations of
  channels linked to the CRM the page has in hand, separated by commas, at
  most 200 of them counted by the commas (one given twice counts twice), each
  an id as in the path; not given, or empty, none (DESIGN_CRM_LINK.md 6.3).
  One written badly, 201 or more, or `held` given twice, is 422. Answers
  `read_at` (give it back as `since` next time), `conversations` (summaries;
  empty when `too_many`), `too_many`, `colleagues` (`id`, `username`,
  `presence`, `in_hand`), `unread_notices`, `marked_seen`, `gone` (the ids
  held the viewer does not see now, one not there alike, each once, smallest
  first; given when `too_many` too, and only ever ids the page gave).
- `GET /conversations?view=&group=&channel=&cursor=`: `view` one of `mine`,
  `queue`, `requested`, `human`, `all` (the default); `group` a group's id,
  used with `queue` only; `channel` a channel's id; `cursor` a `next_page`
  given before, of the same view. Answers `read_at`, `conversations`
  (summaries), `next_page` (null on the last), `channels` (`id`,
  `display_number`, `assignment_enabled`), `groups` (named).
- `GET /conversations/{id}?before=&background=`: `before` a message's id to
  page back from. Answers `summary`, `messages` (`id`, `role`, `body`,
  `source`, `created_at`, `agent` named or null, `media`: null, or `kind`,
  `filename`, `bytes`, `status`, `inline`), `has_older`, `events`
  (`id`, `round_no`, `kind`, `from_account`, `to_account`, `from_group`,
  `to_group`, `actor_kind`, `actor_account`, `reason`, `category`,
  `created_at`), `window_closes_at`, `unsent` (`id`, `idempotency_key`,
  `body`, `status`, `created_at`); a page further back has `events`,
  `window_closes_at` and `unsent` null, and so is `window_closes_at` when the
  customer has not written.
- `GET /conversations/{id}/messages/{message id}/media?download=`
  (CHAT-TASK-148, DESIGN_FULL_RECORD.md 4.2): the message's original, as a
  file, not JSON; `download` only `1`, else 422. The conversation not seen,
  the message not of it, no original, one not `stored`: all one 404
  not_found. A row stored whose file is not on disk is 404 as well, and an
  error is logged naming the row's id alone. One shown in place (`inline`) is
  given as the type recognised, `Content-Disposition: inline`; any other as
  application/octet-stream, `attachment`, a PDF or a web page too, and with
  `download=1` every one is `attachment`. The file name is the customer's, as
  it was sent, else the kind, `-`, the message's id and, for a type
  recognised, its suffix; Starlette escapes it. A `Range` is answered 206, one
  not satisfiable 416, one written badly 400. Every one of these, 200 too,
  carries `X-Content-Type-Options: nosniff`, `Content-Security-Policy:
  default-src 'none'; sandbox` and `Cache-Control: private, no-store`; an
  error in JSON carries the common no-store. No operation: the page loads its
  images by itself.
- `GET /conversations/{id}/templates`: `templates` (`id`, `name`,
  `language`, `body`, `slot_count`).
- `GET /team`: `members` (`id`, `username`, `role`, `platform_staff`,
  `presence`, `in_hand`, `groups` named).
- `GET /notices?before=`: `before` a notice's id to page back from. Answers
  `notices` (`id`, `kind`, `conversation_id`, `group`, `subject`,
  `created_at`, `read_at`), `next_before` (null on the last).
- `POST /notices/{id}/read`: 204, no body; one not the viewer's is 404.
- `PUT /presence` with `{"presence": "online" | "away"}`, JSON of at most
  4096 bytes (else 415 or 422, as the login's): `account_id`, `refused`,
  `was`, `presence`, `openings` (`conversation_id`, `outcome`, `account_id`,
  `reason`; null unless going online from away chose for the queue). An
  account that has meanwhile been disabled or has expired is changed in
  nothing and answered 401 not_authenticated.
"""
from __future__ import annotations

import dataclasses
import logging
import os
import stat
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.responses import FileResponse
from starlette.types import Message, Receive, Scope, Send

from app.routers import workbench
from app.routers.workbench import NO_STORE, SignedIn
from app.services import message_media
from app.tenancy import db as tenancy_db
from app.workbench import desk, views

T = TypeVar("T")

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workbench")

NOT_FOUND = "not_found"
# The largest id there is: BIGINT's. Its digits, for reading no longer text than that.
MAX_ID = 2**63 - 1
_ID_DIGITS = len(str(MAX_ID))
# Far longer than any moment written to the millisecond with an offset.
_SINCE_CHARS = 64
# The one value of `background` that makes a read of the detail no operation (D-32).
BACKGROUND = "1"
PRESENCE_FIELDS = {"presence": (1, max(len(presence) for presence in desk.PRESENCES))}
# The one value of `download` there is.
DOWNLOAD = "1"
# What every answer giving an original carries, its own 400 and 416 too (4.2).
ORIGINAL_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cache-Control": "private, no-store",
}
# The suffix of a file name made up, by the type recognised.
SUFFIXES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "audio/ogg": "ogg",
    "audio/mpeg": "mp3",
    "audio/aac": "aac",
    "audio/mp4": "m4a",
    "video/mp4": "mp4",
}


def invalid() -> Exception:
    return workbench.refusal(422, workbench.INVALID_REQUEST)


def _not_found() -> Exception:
    return workbench.refusal(404, NOT_FOUND)


def viewer_of(signed: SignedIn) -> views.Viewer:
    session = signed.session
    return views.Viewer(session.tenant_id, session.account_id, session.role)


async def changing(
    signed: SignedIn = Depends(workbench.password_changed),
    checked: SignedIn = Depends(workbench.csrf_checked),
) -> SignedIn:
    """`password_changed` and `csrf_checked` both; the session is read once."""
    return signed


# -- what is given --------------------------------------------------------------------


def _positive(text: str) -> int | None:
    """The positive integer `text` writes in ASCII digits, no larger than `MAX_ID`; else None."""
    if not text or len(text) > _ID_DIGITS or not (text.isascii() and text.isdigit()):
        return None
    value = int(text)
    return value if 0 < value <= MAX_ID else None


def path_id(text: str) -> int:
    """An id in the path; 404 not_found when it is none."""
    value = _positive(text)
    if value is None:
        raise _not_found()
    return value


def _query(request: Request, name: str) -> str | None:
    """The query parameter `name`, None when not given; 422 when given more than once."""
    given = request.query_params.getlist(name)
    if len(given) > 1:
        raise invalid()
    return given[0] if given else None


def _query_id(request: Request, name: str) -> int | None:
    text = _query(request, name)
    if text is None:
        return None
    value = _positive(text)
    if value is None:
        raise invalid()
    return value


def _held(request: Request) -> tuple[int, ...]:
    """The ids `held` gives, as given, duplicates kept; empty when not given or empty; else 422."""
    text = _query(request, "held")
    if not text:
        return ()
    items = text.split(",")
    if len(items) > desk.CHANGES_LIMIT:
        raise invalid()
    held = tuple(_positive(item) for item in items)
    if None in held:
        raise invalid()
    return held


def read_moment(text: str | None) -> datetime:
    """A moment with its offset, as `iso_moment` writes it, as the container's local time without one; else 422.

    A space stands for a `+` sent unencoded: no moment written so has one.
    """
    if text is None or len(text) > _SINCE_CHARS:
        raise invalid()
    try:
        given = datetime.fromisoformat(text.replace(" ", "+"))
    except ValueError:
        raise invalid() from None
    if given.utcoffset() is None:
        raise invalid()
    try:
        return given.astimezone().replace(tzinfo=None)
    except (OverflowError, ValueError, OSError):
        raise invalid() from None


def _background(request: Request) -> bool:
    return request.query_params.getlist("background") == [BACKGROUND]


def _download(request: Request) -> bool:
    """Whether `download=1` was given; 422 for any other value, or given twice."""
    given = _query(request, "download")
    if given is not None and given != DOWNLOAD:
        raise invalid()
    return given is not None


# -- what is answered -----------------------------------------------------------------


def as_json(value: Any) -> Any:
    """A result as JSON: a dataclass by its fields, a tuple as a list, a moment by `iso_moment`."""
    if isinstance(value, datetime):
        return workbench.iso_moment(value)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {field.name: as_json(getattr(value, field.name)) for field in dataclasses.fields(value)}
    if isinstance(value, (tuple, list)):
        return [as_json(item) for item in value]
    return value


def _answer(content: dict) -> JSONResponse:
    return JSONResponse(content, headers=NO_STORE)


async def _run(work: Callable[..., T], *args, **kwargs) -> T:
    """`work` on the threadpool; a database error as 503."""
    try:
        return await run_in_threadpool(work, *args, **kwargs)
    except views.ViewsUnavailable as error:  # desk.DeskUnavailable is one too
        raise workbench.unreachable(error) from None


class OriginalResponse(FileResponse):
    """A FileResponse whose start carries ORIGINAL_HEADERS, whatever it answers.

    Its own 400 and 416 for a range written badly or past the file are
    answers of their own, without the headers given: these are put on as the
    start is sent, in place of any of the same names.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        names = {name.lower().encode("latin-1") for name in ORIGINAL_HEADERS}
        added = [(name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in ORIGINAL_HEADERS.items()]

        async def guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                kept = [(name, value) for name, value in message.get("headers", ()) if name.lower() not in names]
                message = {**message, "headers": kept + added}
            await send(message)

        await super().__call__(scope, receive, guarded)


def _filename(found: views.StoredMedia) -> str:
    """The customer's file name as sent; else the kind and the message's id, with the suffix of a type recognised."""
    if found.filename:
        return found.filename
    made = f"{found.kind}-{found.message_id}"
    suffix = SUFFIXES.get(found.mime_type)
    return f"{made}.{suffix}" if suffix else made


def _on_disk(found: views.StoredMedia) -> tuple[Path, os.stat_result] | None:
    """The original's file and what the system says of it; None, and an error naming the row alone, when it is not there."""
    try:
        path = message_media.path_of(found.channel_id, found.storage_name)
        stat_result = os.stat(path)
    except (OSError, ValueError, tenancy_db.InstanceError):
        stat_result = None
    if stat_result is None or not stat.S_ISREG(stat_result.st_mode):
        logger.error("workbench: the original %s is stored but its file is not there", found.id)
        return None
    return path, stat_result


async def operation(viewer: views.Viewer) -> None:
    """One operation (7.3), after the endpoint succeeded. desk.touch logs its own failure and never raises."""
    await run_in_threadpool(desk.touch, viewer, now=workbench.local_now())


# -- the endpoints ----------------------------------------------------------------------


@router.get("/changes")
async def changes(request: Request, signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """What changed since `since`, the `read_at` given last time (D-11), and which of `held` are gone. No operation."""
    since = read_moment(_query(request, "since"))
    held = _held(request)
    found = await _run(desk.changes, viewer_of(signed), since=since, now=workbench.local_now(), held=held)
    return _answer(as_json(found))


@router.get("/conversations")
async def conversations(request: Request, signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """A page of the list, by view and channel. No operation."""
    show = _query(request, "view")
    if show is None:
        show = views.ALL
    elif show not in views.FILTERS:
        raise invalid()
    group_id = _query_id(request, "group")
    channel_id = _query_id(request, "channel")
    page = _query(request, "cursor")
    try:
        found = await _run(
            views.conversations,
            viewer_of(signed),
            now=workbench.local_now(),
            show=show,
            group_id=group_id if show == views.QUEUE else None,
            channel_id=channel_id,
            page=page,
        )
    except ValueError:  # a cursor the list did not give, refused before anything is read
        raise invalid() from None
    return _answer(as_json(found))


@router.get("/conversations/{conversation_id}")
async def conversation(
    conversation_id: str, request: Request, signed: SignedIn = Depends(workbench.password_changed)
) -> JSONResponse:
    """One conversation and a page of its messages. An operation, unless `background=1` (D-32)."""
    found_id = path_id(conversation_id)
    before = _query_id(request, "before")
    viewer = viewer_of(signed)
    found = await _run(views.conversation, viewer, found_id, now=workbench.local_now(), before=before)
    if found is None:
        raise _not_found()
    if not _background(request):
        await operation(viewer)
    return _answer(as_json(found))


@router.get("/conversations/{conversation_id}/messages/{message_id}/media")
async def original(
    conversation_id: str, message_id: str, request: Request, signed: SignedIn = Depends(workbench.password_changed)
) -> Response:
    """A message's stored original, as a file, a range of it if asked. No operation: the page loads images itself."""
    found_conversation = path_id(conversation_id)
    found_message = path_id(message_id)
    download = _download(request)
    found = await _run(views.media, viewer_of(signed), found_conversation, found_message, now=workbench.local_now())
    if found is None:
        raise _not_found()
    # FileResponse answers a file not there with a 500: whether it is, is asked first.
    on_disk = await run_in_threadpool(_on_disk, found)
    if on_disk is None:
        raise _not_found()
    path, stat_result = on_disk
    return OriginalResponse(
        path,
        media_type=found.mime_type if found.inline else message_media.OCTET_STREAM,
        filename=_filename(found),
        stat_result=stat_result,
        content_disposition_type="inline" if found.inline and not download else "attachment",
    )


@router.get("/conversations/{conversation_id}/templates")
async def templates(conversation_id: str, signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """The templates a colleague may send in the conversation (D-29). An operation."""
    found_id = path_id(conversation_id)
    viewer = viewer_of(signed)
    found = await _run(views.templates, viewer, found_id, now=workbench.local_now())
    if found is None:
        raise _not_found()
    await operation(viewer)
    return _answer({"templates": as_json(found)})


@router.get("/team")
async def team(signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """The tenant's accounts enabled and not expired. No operation."""
    found = await _run(desk.team, viewer_of(signed), now=workbench.local_now())
    return _answer({"members": as_json(found)})


@router.get("/notices")
async def notices(request: Request, signed: SignedIn = Depends(workbench.password_changed)) -> JSONResponse:
    """A page of one's own notices. No operation."""
    before = _query_id(request, "before")
    found = await _run(desk.notices, viewer_of(signed), now=workbench.local_now(), before=before)
    return _answer(as_json(found))


@router.post("/notices/{notice_id}/read")
async def read_notice(notice_id: str, signed: SignedIn = Depends(changing)) -> Response:
    """Mark one of one's own notices read. An operation."""
    found_id = path_id(notice_id)
    viewer = viewer_of(signed)
    read_at = await _run(desk.mark_notice_read, viewer, found_id, now=workbench.local_now())
    if read_at is None:
        raise _not_found()
    await operation(viewer)
    return Response(status_code=204, headers=NO_STORE)


@router.put("/presence")
async def presence(request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """Go online or away; the presence as it now is. An operation."""
    workbench.check_media_type(request)
    wanted = (await workbench.json_fields(request, PRESENCE_FIELDS))["presence"]
    if wanted not in desk.PRESENCES:
        raise invalid()
    go = desk.go_online if wanted == desk.ONLINE else desk.go_away
    viewer = viewer_of(signed)
    change = await _run(go, viewer, now=workbench.local_now())
    if not change.done:
        # Disabled or expired since the session was read: the session is no longer in force.
        raise workbench.refusal(401, workbench.NOT_AUTHENTICATED)
    await operation(viewer)
    return _answer(as_json(change))
