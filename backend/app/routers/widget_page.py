"""The web chat's page and files (CHAT-TASK-170).

DESIGN_WEB_CHAT.md W-1 to W-3, 5.3 and the last paragraph of section 13.
Mounted with the endpoints of `routers/widget.py`, only when WEB_CHAT_ENABLED
is on (`main.py`); off, every path here is the framework's own 404. There are
four names under `/widget/v1/` and no others: the files are read from
`app/widget/` by those names, so no path a browser sends can reach any other
file, `..` and its escapes included.

- `loader.js` is the script a website embeds; cached five minutes.
- `frame` is the page the loader puts in its iframe. Never cached. Its CSP
  forbids everything by default and lets scripts, styles and requests come
  from this origin only; `frame-ancestors` is the channel's websites. A
  site_key not in the channel service's form is not looked up; no such
  channel, or a channel or tenant not active, is 404, and a database that
  cannot be read 503, both with `frame-ancestors 'none'`. Nothing from the
  query is written into the page: the window reads its site_key and language
  from its own address. The page names the commit it was built from in place
  of `COMMIT`, for the window's two files.
- `chat.js` and `chat.css` are the window's own; cached for good when the
  query's `v` is the commit running, else not at all. A build without a commit
  (empty, or the setting's default `unknown`) is never cached for good.

Every answer carries `X-Content-Type-Options: nosniff`.
"""
from __future__ import annotations

import html
import logging
import re
from functools import cache
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from app.config import settings
from app.tenancy import resolve

logger = logging.getLogger(__name__)

PREFIX = "/widget/v1"
router = APIRouter(prefix=PREFIX)

FILES = Path(__file__).resolve().parent.parent / "widget"

# What frame.html says in place of the commit, everywhere it is needed.
COMMIT = "{{COMMIT}}"
# The setting's default, when the build was given no commit.
NO_COMMIT = "unknown"

NOSNIFF = {"X-Content-Type-Options": "nosniff"}
NO_STORE = "no-store"
LOADER_CACHE = "public, max-age=300"
FOR_GOOD = "public, max-age=31536000, immutable"

JAVASCRIPT = "text/javascript; charset=utf-8"
CSS = "text/css; charset=utf-8"
HTML = "text/html; charset=utf-8"

# An allowed origin as the channel service keeps them; anything else is left out
# of frame-ancestors rather than written into the header.
ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
NONE = "'none'"

NOT_FOUND = "Not found"
UNAVAILABLE = "Unavailable"


@cache
def _file(name: str) -> str:
    return (FILES / name).read_text(encoding="utf-8")


def _commit() -> str | None:
    """The commit running, or None for a build without one."""
    sha = (settings.git_sha or "").strip()
    return None if not sha or sha == NO_COMMIT else sha


def frame_policy(ancestors: str) -> str:
    """The frame's CSP, embeddable by `ancestors` (`'none'`, or origins separated by spaces)."""
    return "; ".join(
        (
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "connect-src 'self'",
            "base-uri 'none'",
            "form-action 'none'",
            f"frame-ancestors {ancestors}",
        )
    )


def _ancestors(channel: resolve.ResolvedChannel) -> str:
    origins = [origin for origin in channel.allowed_origins if ORIGIN.fullmatch(origin)]
    return " ".join(origins) if origins else NONE


def _answer(body: str, media_type: str, cache_control: str, *, status: int = 200, policy: str | None = None):
    headers = {**NOSNIFF, "Cache-Control": cache_control}
    if policy is not None:
        headers["Content-Security-Policy"] = policy
    return Response(body, status_code=status, media_type=media_type, headers=headers)


def _frame_refused(status: int, text: str) -> Response:
    return _answer(text, "text/plain; charset=utf-8", NO_STORE, status=status, policy=frame_policy(NONE))


def _versioned(request: Request, name: str, media_type: str) -> Response:
    commit = _commit()
    current = commit is not None and request.query_params.get("v") == commit
    return _answer(_file(name), media_type, FOR_GOOD if current else NO_STORE)


@router.get("/loader.js")
def loader() -> Response:
    """The script a website embeds: the button and the window's frame."""
    return _answer(_file("loader.js"), JAVASCRIPT, LOADER_CACHE)


@router.get("/frame")
async def frame(request: Request) -> Response:
    """The window's page, embeddable only by the channel's websites."""
    site_key = request.query_params.get("site_key")
    if not isinstance(site_key, str) or not resolve.SITE_KEY.fullmatch(site_key):
        return _frame_refused(404, NOT_FOUND)
    try:
        channel = await run_in_threadpool(resolve.find_web_channel, site_key)
    except resolve.ChannelUnavailable as error:
        # Its message names the site_key, which is public, and no secret.
        logger.warning("web chat frame: %s", error)
        return _frame_refused(503, UNAVAILABLE)
    if channel is None or channel.status != resolve.ACTIVE or channel.tenant_status != resolve.ACTIVE:
        return _frame_refused(404, NOT_FOUND)
    version = html.escape(quote(_commit() or NO_COMMIT, safe=""), quote=True)
    page = _file("frame.html").replace(COMMIT, version)
    return _answer(page, HTML, NO_STORE, policy=frame_policy(_ancestors(channel)))


@router.get("/chat.js")
def chat_js(request: Request) -> Response:
    """The window's script."""
    return _versioned(request, "chat.js", JAVASCRIPT)


@router.get("/chat.css")
def chat_css(request: Request) -> Response:
    """The window's styles."""
    return _versioned(request, "chat.css", CSS)
