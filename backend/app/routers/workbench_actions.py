"""The workbench's operations: reply, send a template, claim, transfer, assign, hand back (CHAT-TASK-083).

DESIGN_WORKBENCH.md 0.5 section 8, the end of 7.3 and W-13's endpoints, over
CHAT-TASK-081's `app.workbench.sending` and CHAT-TASK-082's
`app.workbench.actions`, whose rules these do not repeat. Mounted with the
sign-in and the reads, only when WORKBENCH_ENABLED is on, on either instance
(`main.py`).

All six are `POST /api/workbench/conversations/{id}/<name>`. The common rules
are the reads' (`workbench_desk.py`): no session in force is 401
not_authenticated; a session with a temporary password is 403
password_change_required; the anti-forgery header is wanted, else 403
csrf_failed; every answer carries Cache-Control: no-store; a database error
(`views.ViewsUnavailable` or `replies.ReplyUnavailable`, which are not one
another's) is 503 database_unreachable, naming nothing; an id in the path that
is not a positive integer is 404 not_found, as a conversation not there or not
seen is. An error never carries the request's values.

The body, where one is read, is a JSON object (else 415 unsupported_media_type
or 422 invalid_request, as the login's); fields not named here are ignored.
An id is a JSON positive integer, `true` and `false` not being one; `key` is 1
to 64 of the ASCII lower-case letters, digits, `-` and `_` (no capitals: the
table compares keys without regard to case, so two keys differing in case
alone would be one); a text, the reply's or a parameter, that holds an
unpaired surrogate and so cannot be written in UTF-8 is written badly. The
reply's and the template's bodies are at most 65,536 bytes (4096 characters
past ASCII, each escaped at its longest, fit), the others 4096.

- `reply`: `{"text": <text>, "key": <key>}`. A text empty once its surrounding
  whitespace is taken off is 422 text_empty, one longer than WhatsApp takes 422
  text_too_long.
- `template`: `{"template_id": <id>, "params": [<text>, ...], "key": <key>}`,
  at most 10 parameters.
- `claim`, `handback`: no body read, and no media type wanted.
- `transfer`: `{"account_id": <id>}` to a colleague or `{"group_id": <id>}` to a
  group; exactly one of the two (one that is null counts as not given).
- `assign`: `{"account_id": <id>}`. Only a supervisor's session may: anyone
  else is 403 `{"detail": "supervisor_only", "summary": null}` before the
  conversation is looked at, so one not seen is 403 too.

Done, 200:

- `reply` and `template`: `status` (`sent`, `failed` or `unknown`; one not
  sent is a 200 too, and the page reads `status`, so a 5xx is not replaced by
  a proxy on the way), `reply_id`, `claimed`, `summary`. The same key sent
  before is `sent`, `claimed` false, and nothing is sent again.
- The other four: `summary`.

A *summary* is the reads' (`workbench_desk.py`), as the conversation is after;
null when it could not be read.

Not done: `{"detail": <code>, "summary": <summary>}`, the summary saying who
has it now (its `assignee`), by `STATUSES`: a conversation not seen is 404
`{"detail": "not_found"}` alone; the one acting not found, disabled or
expired since the session was read is 401 not_authenticated; `supervisor_only`
403; `target_not_found` and `group_not_found` 404; `text_empty` and
`text_too_long` 422; any other reason the rules give -- those in `STATUSES` and
any not there -- 409, its `detail` the reason as the rules give it
(`not_holder`, `already_assigned`, `not_assigning`, `no_round`,
`already_in_group`, `target_is_assignee`, `target_disabled`, `target_expired`,
`key_taken`, `reply_pending`, `reply_unknown`, `window_closed`,
`template_not_available`, `template_params_invalid`, `channel_not_active`
and the rest).

A reply or a template is kept, sent and its outcome kept in one call on the
threadpool, which goes on to its end if the page goes away meanwhile. The
customer's line and the supervisors' reminders a claim, transfer, assignment
or handing back gave (`actions.finish`) are done after the answer, on the
threadpool; their failure is logged and changes nothing in the answer.

What counts as an operation (7.3), moving `idle_due_at` on through
`desk.touch`: each of the six once it is done -- `sent`, `failed` and
`unknown` alike, and the same key sent before. Nothing refused counts.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask

from app.routers import workbench, workbench_desk
from app.routers.workbench import NO_STORE, SignedIn
from app.routers.workbench_desk import as_json, changing, viewer_of
from app.workbench import actions, operations, outgoing, replies, rounds, sending, views

T = TypeVar("T")

router = APIRouter(prefix="/api/workbench")

# A reply's or a template's body, in bytes: 4096 characters past ASCII fit, each escaped at its longest.
TEXT_BODY_BYTES = 64 * 1024
MAX_PARAMS = 10
_KEY = re.compile(r"[a-z0-9_-]{1,64}")

NOT_FOUND = workbench_desk.NOT_FOUND
CONFLICT = 409

# What each reason the rules give is answered with; one not here is CONFLICT.
STATUSES = {
    operations.CONVERSATION_NOT_FOUND: 404,
    operations.ACTOR_NOT_FOUND: 401,
    operations.ACTOR_DISABLED: 401,
    operations.ACTOR_EXPIRED: 401,
    rounds.SUPERVISOR_ONLY: 403,
    operations.TARGET_NOT_FOUND: 404,
    operations.GROUP_NOT_FOUND: 404,
    sending.TEXT_EMPTY: 422,
    sending.TEXT_TOO_LONG: 422,
    rounds.NOT_ASSIGNING: CONFLICT,
    rounds.ROUND_IN_PROGRESS: CONFLICT,
    rounds.NO_ROUND: CONFLICT,
    rounds.ALREADY_ASSIGNED: CONFLICT,
    rounds.NOT_HOLDER: CONFLICT,
    rounds.TARGET_DISABLED: CONFLICT,
    rounds.TARGET_EXPIRED: CONFLICT,
    rounds.TARGET_IS_ASSIGNEE: CONFLICT,
    rounds.ALREADY_IN_GROUP: CONFLICT,
    rounds.NOT_STAFF_ROUND: CONFLICT,
    rounds.NO_ASSIGNEE: CONFLICT,
    rounds.ROUND_OVER: CONFLICT,
    replies.KEY_TAKEN: CONFLICT,
    replies.REPLY_PENDING: CONFLICT,
    replies.REPLY_UNKNOWN: CONFLICT,
    replies.REPLY_NOT_FOUND: CONFLICT,
    outgoing.CHANNEL_NOT_ACTIVE: CONFLICT,
    outgoing.WINDOW_CLOSED: CONFLICT,
    outgoing.TEMPLATE_NOT_AVAILABLE: CONFLICT,
    outgoing.TEMPLATE_PARAMS_INVALID: CONFLICT,
}
# The detail answered in place of the reason.
_DETAILS = {
    operations.CONVERSATION_NOT_FOUND: NOT_FOUND,
    operations.ACTOR_NOT_FOUND: workbench.NOT_AUTHENTICATED,
    operations.ACTOR_DISABLED: workbench.NOT_AUTHENTICATED,
    operations.ACTOR_EXPIRED: workbench.NOT_AUTHENTICATED,
}


# -- what is given --------------------------------------------------------------------


async def _body(request: Request, limit: int) -> dict:
    workbench.check_media_type(request)
    return await workbench.json_object(request, limit)


def _written(text: str) -> bool:
    """Whether `text` can be written in UTF-8: no unpaired surrogate."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _text(value: object) -> str:
    if not isinstance(value, str) or not _written(value):
        raise workbench_desk.invalid()
    return value


def _id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= workbench_desk.MAX_ID:
        raise workbench_desk.invalid()
    return value


def _key(value: object) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise workbench_desk.invalid()
    return value


def _params(value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_PARAMS:
        raise workbench_desk.invalid()
    return [_text(param) for param in value]


# -- what is answered -----------------------------------------------------------------


async def _run(work: Callable[..., T], *args, **kwargs) -> T:
    """`work` in one call on the threadpool; a database error as 503."""
    try:
        return await run_in_threadpool(work, *args, **kwargs)
    except (views.ViewsUnavailable, replies.ReplyUnavailable) as error:  # actions.ActionUnavailable is the first
        raise workbench.unreachable(error) from None


def refused(reason: str, summary: views.Summary | None) -> JSONResponse:
    """Not done: the reason's status, its detail, and who has it now; a conversation not seen, 404 alone."""
    content: dict[str, Any] = {"detail": _DETAILS.get(reason, reason)}
    if reason != operations.CONVERSATION_NOT_FOUND:
        content["summary"] = as_json(summary)
    return JSONResponse(content, status_code=STATUSES.get(reason, CONFLICT), headers=NO_STORE)


async def _delivered(viewer: views.Viewer, delivery: sending.Delivery) -> JSONResponse:
    if not delivery.done:
        return refused(delivery.refused, delivery.summary)
    await workbench_desk.operation(viewer)
    return JSONResponse(
        {
            "status": delivery.status,
            "reply_id": delivery.outbound_id,
            "claimed": delivery.claimed,
            "summary": as_json(delivery.summary),
        },
        headers=NO_STORE,
    )


async def _acted(viewer: views.Viewer, action: actions.Action) -> JSONResponse:
    if not action.done:
        return refused(action.refused, action.summary)
    await workbench_desk.operation(viewer)
    # The customer's line and the reminders after the answer; a sync task runs on the threadpool.
    return JSONResponse(
        {"summary": as_json(action.summary)}, headers=NO_STORE, background=BackgroundTask(actions.finish, action)
    )


# -- the endpoints ----------------------------------------------------------------------


@router.post("/conversations/{conversation_id}/reply")
async def reply(conversation_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """Send a reply in words while the 24-hour window is open. An operation once kept."""
    found_id = workbench_desk.path_id(conversation_id)
    given = await _body(request, TEXT_BODY_BYTES)
    text, key = _text(given.get("text")), _key(given.get("key"))
    viewer = viewer_of(signed)
    delivery = await _run(
        sending.reply_text, viewer, found_id, idempotency_key=key, text=text, now=workbench.local_now()
    )
    return await _delivered(viewer, delivery)


@router.post("/conversations/{conversation_id}/template")
async def template(conversation_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """Send one of the channel's `agent_reply` templates, the window open or not. An operation once kept."""
    found_id = workbench_desk.path_id(conversation_id)
    given = await _body(request, TEXT_BODY_BYTES)
    template_id, params, key = _id(given.get("template_id")), _params(given.get("params")), _key(given.get("key"))
    viewer = viewer_of(signed)
    delivery = await _run(
        sending.send_template,
        viewer,
        found_id,
        idempotency_key=key,
        template_id=template_id,
        params=params,
        now=workbench.local_now(),
    )
    return await _delivered(viewer, delivery)


@router.post("/conversations/{conversation_id}/claim")
async def claim(conversation_id: str, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """Take a conversation that is no one's. An operation once done."""
    found_id = workbench_desk.path_id(conversation_id)
    viewer = viewer_of(signed)
    action = await _run(actions.claim, viewer, found_id, now=workbench.local_now())
    return await _acted(viewer, action)


@router.post("/conversations/{conversation_id}/transfer")
async def transfer(conversation_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """Give it to a colleague, or to a group's queue. An operation once done."""
    found_id = workbench_desk.path_id(conversation_id)
    given = await _body(request, workbench.MAX_BODY_BYTES)
    account_id, group_id = given.get("account_id"), given.get("group_id")
    if (account_id is None) == (group_id is None):
        raise workbench_desk.invalid()
    viewer = viewer_of(signed)
    if account_id is not None:
        action = await _run(actions.transfer, viewer, found_id, target_id=_id(account_id), now=workbench.local_now())
    else:
        action = await _run(
            actions.transfer_to_group, viewer, found_id, group_id=_id(group_id), now=workbench.local_now()
        )
    return await _acted(viewer, action)


@router.post("/conversations/{conversation_id}/assign")
async def assign(conversation_id: str, request: Request, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """A supervisor gives it to a colleague. An operation once done."""
    found_id = workbench_desk.path_id(conversation_id)
    viewer = viewer_of(signed)
    if viewer.role != rounds.SUPERVISOR:
        # Before the conversation is looked at: one not seen is refused the same.
        return refused(rounds.SUPERVISOR_ONLY, None)
    given = await _body(request, workbench.MAX_BODY_BYTES)
    target_id = _id(given.get("account_id"))
    action = await _run(actions.assign, viewer, found_id, target_id=target_id, now=workbench.local_now())
    return await _acted(viewer, action)


@router.post("/conversations/{conversation_id}/handback")
async def handback(conversation_id: str, signed: SignedIn = Depends(changing)) -> JSONResponse:
    """Give it back to the AI. An operation once done."""
    found_id = workbench_desk.path_id(conversation_id)
    viewer = viewer_of(signed)
    action = await _run(actions.handback, viewer, found_id, now=workbench.local_now())
    return await _acted(viewer, action)
