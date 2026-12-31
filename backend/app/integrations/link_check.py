"""Opening an order link, as acceptance check 13 does (CHAT-TASK-213).

DESIGN_MORE_PACKS.md 12.5. `open_link` takes a link and the hosts registered
and says, as app.integrations.acceptance takes it, `OPENED`, `NOT_OPENED` or
`ELSEWHERE`. It is a request to the shop's own web site, not to the business
system, so it carries nothing of the contract: no signature, no key, no
customer and no cookie, only a `GET` with the `User-Agent` of
SUPPORT_CONTRACT_V1.md 11.

- A link not of 12.8's form, or whose host is not registered, is not opened,
  and nothing is sent.
- At most MAX_REDIRECTS redirects are followed, each looked at again: `https`,
  no port, no account and a host registered. A relative one is taken from the
  address before it. One to a host not registered is `ELSEWHERE`; one not
  `https` or with a port, with no `Location` or one that cannot be read, a 3xx
  that is not a redirect, and a redirect past the last allowed are
  `NOT_OPENED`. A redirect back to the same address counts all the same.
- A 2xx at the end is opened. At most BODY_BYTES of it are read and reading
  stops there, which is no failure. Any other status is not opened.
- TOTAL_SECONDS is for the whole of it, every redirect and a body sent slowly,
  kept here as app.integrations.client keeps an attempt's: the requests run on
  its pool, and the caller waits for the deadline only, then closes the
  request's client from outside. Past it, not opened.
- Certificates are checked and no proxy is read from the environment. Each
  request has a client of its own, so nothing one answered, a cookie least of
  all, goes with the next.

Logged: the outcome, the redirects followed and the time taken; never the
address. httpx and httpcore records are dropped on the pool's threads, as
app.integrations.client drops them. No exception, repr or result carries it.

Not found out (12.5): a site that answers 2xx to any path opens a broken cart
too, and a registered host may point into a private network.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from concurrent.futures import wait

import httpx

from app.integrations import answers, client
from app.integrations.acceptance import ELSEWHERE, NOT_OPENED, OPENED

logger = logging.getLogger(__name__)

# SUPPORT_CONTRACT_V1.md 11.
USER_AGENT = "AcuvenSupport-LinkCheck"
TOTAL_SECONDS = 10.0
CONNECT_SECONDS = 3.0
MAX_REDIRECTS = 3
BODY_BYTES = 64 * 1024
# The redirects; any other 3xx is not one.
REDIRECTS = (301, 302, 303, 307, 308)

_HEADERS = {
    "Accept": "text/html,*/*",
    "Accept-Encoding": "identity",
    "Connection": "close",
    "User-Agent": USER_AGENT,
}


def _default_transport() -> httpx.BaseTransport:
    return httpx.HTTPTransport(verify=True)


class _Opening:
    def __init__(self, url: httpx.URL, hosts: tuple[str, ...], deadline: float,
                 transport_factory: client.TransportFactory):
        self.url = url
        self.hosts = hosts
        self.deadline = deadline
        self.transport_factory = transport_factory
        self.lock = threading.Lock()
        self.started = False
        self.abandoned = False
        self.client: httpx.Client | None = None
        self.redirects = 0


def open_link(url: object, hosts: Iterable[str] | None, *,
              transport_factory: client.TransportFactory | None = None) -> str:
    """`OPENED`, `NOT_OPENED` or `ELSEWHERE`; nothing is sent for a link not on a host of `hosts`."""
    started = time.monotonic()
    registered = tuple(host.lower() for host in hosts or () if isinstance(host, str))
    if not answers.link_host_allowed(url, registered):
        return _finish(NOT_OPENED, 0, started)
    try:
        first = httpx.URL(url)
    except Exception:  # noqa: BLE001 - its message would carry the address
        return _finish(NOT_OPENED, 0, started)
    opening = _Opening(first, registered, started + TOTAL_SECONDS, transport_factory or _default_transport)
    future = client._pool().submit(_follow, opening)
    wait([future], timeout=TOTAL_SECONDS)
    if future.done():
        return _finish(future.result(), opening.redirects, started)
    with opening.lock:
        opening.abandoned = True
        current = opening.client
        if not opening.started:
            future.cancel()
    if current is not None:
        client._close_from_outside(current)
    return _finish(NOT_OPENED, opening.redirects, started)


def _finish(outcome: str, redirects: int, started: float) -> str:
    level = logging.INFO if outcome == OPENED else logging.WARNING
    logger.log(level, "link check: %s after %d redirects in %.2fs", outcome, redirects,
               time.monotonic() - started)
    return outcome


def _follow(opening: _Opening) -> str:
    """On a pool thread. Never raises."""
    try:
        url = opening.url
        for _ in range(1 + MAX_REDIRECTS):
            said = _get(opening, url)
            if isinstance(said, str):
                return said
            url = said
            where = _where(url, opening.hosts)
            if where is not None:
                return where
            opening.redirects += 1
        return NOT_OPENED
    except Exception:  # noqa: BLE001 - cut off, refused, timed out or closed from outside
        return NOT_OPENED


def _where(url: httpx.URL, hosts: tuple[str, ...]) -> str | None:
    """None while a redirect's address may be asked; else why not."""
    if url.scheme != "https" or url.port is not None or url.userinfo:
        return NOT_OPENED
    # A host not of the first link's form (answers._url) cannot be read, so is no host elsewhere either.
    host = url.raw_host.decode("ascii", "replace")
    if answers._HOST.fullmatch(host) is None:
        return NOT_OPENED
    return None if host.lower() in hosts else ELSEWHERE


def _get(opening: _Opening, url: httpx.URL) -> str | httpx.URL:
    """One `GET`: an outcome, or the address it redirects to."""
    left = opening.deadline - time.monotonic()
    with opening.lock:
        if opening.abandoned or left <= 0:
            return NOT_OPENED
        opening.started = True
        opening.client = httpx.Client(
            transport=opening.transport_factory(), timeout=httpx.Timeout(left, connect=min(CONNECT_SECONDS, left)),
            follow_redirects=False, trust_env=False,
        )
    session = opening.client
    try:
        response = session.send(httpx.Request("GET", url, headers=_HEADERS), stream=True)
        try:
            code = response.status_code
            if 200 <= code <= 299:
                return OPENED if _read(response, opening.deadline) else NOT_OPENED
            location = response.headers.get("location", "").strip()
            if code not in REDIRECTS or not location:
                return NOT_OPENED
            try:
                return url.join(location)
            except Exception:  # noqa: BLE001 - not an address
                return NOT_OPENED
        finally:
            response.close()
    finally:
        session.close()


def _read(response: httpx.Response, deadline: float) -> bool:
    """Up to BODY_BYTES of a 2xx's body: whether it came before the deadline."""
    if not response.is_stream_consumed:
        read = 0
        # Raw: nothing is decoded, so a compressed body cannot grow past the count.
        for piece in response.iter_raw():
            read += len(piece)
            if time.monotonic() > deadline:
                return False
            if read >= BODY_BYTES:
                return True
    return time.monotonic() <= deadline
