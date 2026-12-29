"""The workbench's sign-in: logging in, the session, logging out and changing one's password (CHAT-TASK-045).

DESIGN_WORKBENCH.md sections 4.1, 4.2 and 8, the endpoints of W-03, built on
app.workbench.sessions (CHAT-TASK-041). Mounted only when WORKBENCH_ENABLED is
on, on either instance (`main.py`).

Every database read and every digest runs on the threadpool, never on the
event loop. A whole login and a whole change of password each count as one
digest, and at most two run at once; the others wait on the event loop,
holding no thread. Logins past their checks and not yet answered are at most
ten, and the eleventh is turned away; a change of password waits and is not
counted among them.

The source address is the X-Real-IP header the edge proxy writes, when there
is exactly one and it is an address; else the connection's peer, else
`unknown`. sessions normalizes it.

Every answer carries Cache-Control: no-store, and an error is
`{"detail": <code>}`: never the request's values, an exception's words, a
token or a password. Nothing here logs a password or a token.

Logging in from the CRM (CHAT-TASK-097, DESIGN_CRM_LINK.md 6.2 steps 3 to 6):
`POST /session/crm` with `{"token": "…"}`, the one-time token the CRM signed,
checked by app.workbench.crm_login with CRM_LOGIN_SECRET and, while it is set
too, CRM_LOGIN_SECRET_PREVIOUS; the previous key alone is no key. Refused as
a login is: cross-site 403 cross_site_request, not JSON 415, a body past 4096
bytes, not a JSON object or without `token` as text of 1 to 4096 characters
422 invalid_request, other fields ignored; none of these writes a login
record. It runs on the threadpool, is no digest and takes no place among the
digests or the logins in flight. Any failure, no key configured among them,
is one 401 invalid_credentials, locked out 429 login_locked, never saying
which. Logged in, as a login: the cookie set, the browser's earlier session
revoked (failing to is no failure), and the answer `GET /session`'s with
`open_conversation`: the id of the token's conversation when this account
sees it (`views.one`), else null -- none named, not seen or failing to be
read alike, the login succeeding all the same. It wants no anti-forgery
header: there is no session yet. An account bound to a CRM user changing its
password is 403 password_not_used.

Who is signed in, for a page come from the CRM (CHAT-TASK-126,
DESIGN_CRM_LINK.md 6.2 and section 15, rule 10): the answers of
`POST /session`, `POST /session/crm` and `GET /session` carry
`crm_user_ref`, the signed-in account's own CRM user as stored, null for an
account bound to none, the key always there. The page compares it with the
CRM user it came for, to tell whether the one signed in is the same person.
Only these three answers, the account's own, carry it; nothing here logs it.

A session made with a temporary password may use only these five endpoints:
every other workbench endpoint takes its session from `password_changed`,
which refuses one with 403 password_change_required.

The desk's endpoints (`workbench_desk.py`, CHAT-TASK-078), the actions'
(`workbench_actions.py`, CHAT-TASK-083) and the supervisor's
(`workbench_manage.py`, CHAT-TASK-086) share the session's dependencies here
and these: `local_now`, `refusal`, `unreachable`, `check_media_type`,
`json_object`, `json_fields` and `iso_moment`.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from app.config import settings
from app.workbench import auth, crm_login, sessions, views

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workbench")

COOKIE = "__Host-workbench_session"
COOKIE_MAX_AGE = int(sessions.SESSION_LIFETIME.total_seconds())
CSRF_HEADER = "X-CSRF-Token"
SOURCE_HEADER = "X-Real-IP"
NO_STORE = {"Cache-Control": "no-store"}

# The request body of a login or a change of password, in bytes.
MAX_BODY_BYTES = 4096
JSON_MEDIA_TYPE = "application/json"
# Each field: its least and most characters. Any other field is ignored.
LOGIN_FIELDS = {"tenant": (1, 64), "username": (1, 64), "password": (1, 256)}
PASSWORD_FIELDS = {"current_password": (1, 256), "new_password": (1, 256)}
CRM_LOGIN_FIELDS = {"token": (1, MAX_BODY_BYTES)}

# Digests at once, logins and changes of password together; logins in flight.
DIGESTS_AT_ONCE = 2
LOGINS_IN_FLIGHT = 10
# Where an app keeps its two limits.
LIMITS_STATE = "workbench_limits"

# The codes an error answers with.
CROSS_SITE_REQUEST = "cross_site_request"
UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
INVALID_REQUEST = "invalid_request"
LOGIN_BUSY = "login_busy"
LOGIN_LOCKED = "login_locked"
INVALID_CREDENTIALS = "invalid_credentials"
NOT_AUTHENTICATED = "not_authenticated"
CSRF_FAILED = "csrf_failed"
PASSWORD_CHANGE_REQUIRED = "password_change_required"
BAD_CURRENT_PASSWORD = "bad_current_password"
WEAK_PASSWORD = "weak_password"
PASSWORD_NOT_USED = "password_not_used"
DATABASE_UNREACHABLE = "database_unreachable"


def local_now() -> datetime:
    """The moment, in the container's local time, without a timezone, as sessions takes it."""
    return datetime.now()


def unix_now() -> float:
    """The Unix moment, in seconds, a CRM token's claims are compared with."""
    return time.time()


def crm_login_keys() -> list[str]:
    """The keys a CRM token is checked with: none without the current one, as crm_send_secret's pair."""
    if not settings.crm_login_secret:
        return []
    return [key for key in (settings.crm_login_secret, settings.crm_login_secret_previous) if key]


def iso_moment(at: datetime) -> str:
    """A moment as stored, the container's local time, with its offset, to the millisecond (services/clock.py)."""
    return at.astimezone().isoformat(timespec="milliseconds")


def _cookie(token: str, max_age: int) -> str:
    """The Set-Cookie value: the `__Host-` rules, no Domain."""
    return f"{COOKIE}={token}; HttpOnly; Max-Age={max_age}; Path=/; SameSite=Strict; Secure"


SET_COOKIE_CLEARED = _cookie("", 0)


def refusal(status: int, code: str, *, clear_cookie: bool = False) -> HTTPException:
    headers = dict(NO_STORE)
    if clear_cookie:
        headers["Set-Cookie"] = SET_COOKIE_CLEARED
    return HTTPException(status_code=status, detail=code, headers=headers)


def unreachable(error: Exception) -> HTTPException:
    """503 database_unreachable, for a SessionsUnavailable, a ViewsUnavailable or a ReplyUnavailable."""
    # Their messages name no secret; the answer names nothing at all.
    logger.warning("workbench: %s", error)
    return refusal(503, DATABASE_UNREACHABLE)


@dataclass
class _Limits:
    digests: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(DIGESTS_AT_ONCE))
    logins: int = 0


def _limits(request: Request) -> _Limits:
    """The app's limits, made on first use. An app serves on one event loop."""
    state = request.app.state
    limits = getattr(state, LIMITS_STATE, None)
    if limits is None:
        limits = _Limits()
        setattr(state, LIMITS_STATE, limits)
    return limits


# -- the source ------------------------------------------------------------------


def source_address(request: Request) -> str:
    """X-Real-IP when it is there exactly once and is an address; else the peer; else `unknown`.

    As given: sessions normalizes it.
    """
    given = request.headers.getlist(SOURCE_HEADER)
    if len(given) == 1:
        try:
            ipaddress.ip_address(given[0])
        except ValueError:
            pass
        else:
            return given[0]
    if request.client is not None and request.client.host:
        return request.client.host
    return sessions.UNKNOWN_SOURCE


# -- the body --------------------------------------------------------------------


def check_media_type(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != JSON_MEDIA_TYPE:
        raise refusal(415, UNSUPPORTED_MEDIA_TYPE)


async def json_object(request: Request, limit: int = MAX_BODY_BYTES) -> dict:
    """The body, a JSON object of at most `limit` bytes; else 422."""
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > limit:
        raise refusal(422, INVALID_REQUEST)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise refusal(422, INVALID_REQUEST)
    try:
        parsed = json.loads(bytes(body))
    except (ValueError, RecursionError):
        raise refusal(422, INVALID_REQUEST) from None
    if not isinstance(parsed, dict):
        raise refusal(422, INVALID_REQUEST)
    return parsed


async def json_fields(request: Request, wanted: dict[str, tuple[int, int]]) -> dict[str, str]:
    """The wanted fields of a JSON object of at most 4096 bytes, each text of its length; else 422."""
    parsed = await json_object(request)
    found = {}
    for name, (least, most) in wanted.items():
        value = parsed.get(name)
        if not isinstance(value, str) or not least <= len(value) <= most:
            raise refusal(422, INVALID_REQUEST)
        found[name] = value
    return found


# -- the session -----------------------------------------------------------------


@dataclass(frozen=True)
class SignedIn:
    """The session the request's cookie stands for, and its token. Its repr does not name the token."""

    token: str = field(repr=False)
    session: sessions.CurrentSession


async def signed_in(request: Request) -> SignedIn:
    """The request's session in force; 401 not_authenticated without one, 503 when the database fails."""
    token = request.cookies.get(COOKIE)
    if not token:
        raise refusal(401, NOT_AUTHENTICATED)
    try:
        session = await run_in_threadpool(sessions.current_session, token, local_now())
    except sessions.SessionsUnavailable as error:
        raise unreachable(error) from None
    if session is None:
        raise refusal(401, NOT_AUTHENTICATED)
    return SignedIn(token, session)


async def csrf_checked(request: Request, signed: SignedIn = Depends(signed_in)) -> SignedIn:
    """`signed_in`, and the anti-forgery header must be the session's: 403 csrf_failed otherwise."""
    if not auth.csrf_matches(signed.token, request.headers.get(CSRF_HEADER)):
        raise refusal(403, CSRF_FAILED)
    return signed


async def password_changed(signed: SignedIn = Depends(signed_in)) -> SignedIn:
    """`signed_in`, and not with a temporary password: 403 password_change_required otherwise.

    For every workbench endpoint but the five here (section 4.2).
    """
    if signed.session.temporary_password:
        raise refusal(403, PASSWORD_CHANGE_REQUIRED)
    return signed


def _described(token: str, session: sessions.CurrentSession) -> dict:
    return {
        "username": session.username,
        "role": session.role,
        "must_change_password": session.temporary_password,
        "expires_at": iso_moment(session.expires_at),
        "csrf_token": auth.csrf_token(token),
        "crm_user_ref": session.crm_user_ref,
    }


def _revoke_if_in_force(token: str, now: datetime) -> None:
    """Revoke the session `token` stands for, if it is still in force. Never raises."""
    try:
        if sessions.current_session(token, now) is not None:
            sessions.logout(token, now)
    except Exception as error:
        # The login has succeeded whatever happens here; the type alone names nothing secret.
        logger.warning("workbench: the earlier session was not revoked (%s)", type(error).__name__)


# -- the endpoints ---------------------------------------------------------------


def _check_same_site(request: Request) -> None:
    if request.headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
        raise refusal(403, CROSS_SITE_REQUEST)


def _open_conversation(session: sessions.CurrentSession, conversation_id: int | None) -> int | None:
    """The conversation the token names, when the account sees it; else None. Never raises."""
    if conversation_id is None:
        return None
    viewer = views.Viewer(session.tenant_id, session.account_id, session.role)
    try:
        found = views.one(viewer, conversation_id, now=local_now())
    except Exception as error:
        # The login has succeeded whatever happens here; the type alone names nothing secret.
        logger.warning("workbench: the conversation to open was not read (%s)", type(error).__name__)
        return None
    return None if found is None else found.id


@router.post("/session")
async def log_in(request: Request) -> JSONResponse:
    """Log in with a tenant slug, a username and a password; the session in a cookie."""
    _check_same_site(request)
    check_media_type(request)
    given = await json_fields(request, LOGIN_FIELDS)

    limits = _limits(request)
    if limits.logins >= LOGINS_IN_FLIGHT:
        raise refusal(503, LOGIN_BUSY)
    limits.logins += 1
    try:
        async with limits.digests:
            result = await run_in_threadpool(
                sessions.login,
                slug=given["tenant"],
                username=given["username"],
                password=given["password"],
                source=source_address(request),
                now=local_now(),
            )
    except sessions.SessionsUnavailable as error:
        raise unreachable(error) from None
    finally:
        limits.logins -= 1

    if result.outcome == sessions.LOCKED_OUT:
        raise refusal(429, LOGIN_LOCKED)
    if result.outcome != sessions.LOGGED_IN:
        raise refusal(401, INVALID_CREDENTIALS)

    earlier = request.cookies.get(COOKIE)
    if earlier:
        await run_in_threadpool(_revoke_if_in_force, earlier, local_now())
    return JSONResponse(
        _described(result.token, result.session),
        headers={**NO_STORE, "Set-Cookie": _cookie(result.token, COOKIE_MAX_AGE)},
    )


@router.post("/session/crm")
async def log_in_from_the_crm(request: Request) -> JSONResponse:
    """Log in with the one-time token the CRM signed; the session in a cookie and the conversation to open."""
    _check_same_site(request)
    check_media_type(request)
    given = await json_fields(request, CRM_LOGIN_FIELDS)

    try:
        result = await run_in_threadpool(
            crm_login.login,
            token=given["token"],
            keys=crm_login_keys(),
            source=source_address(request),
            now=local_now(),
            unix_now=unix_now(),
        )
    except sessions.SessionsUnavailable as error:
        raise unreachable(error) from None

    if result.outcome == sessions.LOCKED_OUT:
        raise refusal(429, LOGIN_LOCKED)
    if result.outcome != sessions.LOGGED_IN:
        raise refusal(401, INVALID_CREDENTIALS)

    earlier = request.cookies.get(COOKIE)
    if earlier:
        await run_in_threadpool(_revoke_if_in_force, earlier, local_now())
    opening = await run_in_threadpool(_open_conversation, result.session, result.conversation_id)
    return JSONResponse(
        {**_described(result.token, result.session), "open_conversation": opening},
        headers={**NO_STORE, "Set-Cookie": _cookie(result.token, COOKIE_MAX_AGE)},
    )


@router.get("/session")
async def current(signed: SignedIn = Depends(signed_in)) -> JSONResponse:
    """The account signed in: username, role, whether it must change its password, expiry, anti-forgery token.

    And its own CRM user, null when bound to none.
    """
    return JSONResponse(_described(signed.token, signed.session), headers=NO_STORE)


@router.delete("/session")
async def log_out(signed: SignedIn = Depends(csrf_checked)) -> Response:
    """Revoke the session and clear its cookie."""
    try:
        await run_in_threadpool(sessions.logout, signed.token, local_now())
    except sessions.SessionsUnavailable as error:
        raise unreachable(error) from None
    return Response(status_code=204, headers={**NO_STORE, "Set-Cookie": SET_COOKIE_CLEARED})


@router.post("/password")
async def change_password(request: Request, signed: SignedIn = Depends(csrf_checked)) -> Response:
    """Change one's own password, giving the current one (section 4.2)."""
    check_media_type(request)
    given = await json_fields(request, PASSWORD_FIELDS)

    try:
        async with _limits(request).digests:
            result = await run_in_threadpool(
                sessions.change_password, signed.token, given["current_password"], given["new_password"], local_now()
            )
    except sessions.SessionsUnavailable as error:
        raise unreachable(error) from None

    if result.outcome == sessions.CHANGED:
        return Response(status_code=204, headers=NO_STORE)
    if result.outcome == sessions.WRONG_PASSWORD:
        raise refusal(403, BAD_CURRENT_PASSWORD)
    if result.outcome == sessions.NEW_PASSWORD_REFUSED:
        raise refusal(422, WEAK_PASSWORD)
    if result.outcome == sessions.NO_PASSWORD:
        # Bound to a CRM user: it logs in from the CRM only (DESIGN_CRM_LINK.md 6.2 step 6).
        raise refusal(403, PASSWORD_NOT_USED)
    # The fifth wrong password revoked the session, or it ended meanwhile.
    raise refusal(401, NOT_AUTHENTICATED, clear_cookie=True)
