"""The Graph requests a WhatsApp number's onboarding makes (CHAT-TASK-024).

DESIGN.md section 3, "接入脚本": the requests of aichat's scripts/onboard.py,
moved into one module for the operator commands (CHAT-TASK-030) to call.
Embedded Signup ends with a code that is good once and for thirty seconds;
`exchange_code` turns it into the long-lived business token. The others find
the number in its WABA, subscribe the App to the WABA, ask Meta for the
coexistence sync, and read the number's state.

Every credential comes in as an argument: nothing here reads settings or the
environment, touches the database or opens stored credentials, and nothing is
printed. The requests are synchronous, for a command line: 20 seconds, no
retry, no redirect followed. The Graph version is this module's own -- the one
aichat onboarded with -- and not the one services/whatsapp.py sends with.

Every failure is GraphFailed. Its message names the action, the HTTP status and
the type, code, error_subcode and fbtrace_id of Meta's error; never Meta's
message (it can quote the token) nor the address (the exchange's carries the
App secret and the code). `unknown` is false only where the request surely did
not arrive or surely did nothing: no connection, a connect or pool timeout, a
3xx or a 4xx, a subscription answered without success. Anything else Meta may
have carried out, so it is true.

httpx and httpcore log a request's full address at INFO and DEBUG, so the two
loggers are held at WARNING while a request is out.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

GRAPH_VERSION = "v26.0"
GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
TIMEOUT_SECONDS = 20.0

SYNC_TYPES = ("history", "smb_app_state_sync")
STATUS_FIELDS = ("display_phone_number", "verified_name", "is_on_biz_app", "platform_type", "quality_rating")

# The loggers that would write a request's full address.
_LOUD_LOGGERS = ("httpx", "httpcore")
# The parts of Meta's error that are safe to repeat; its message is not one.
_ERROR_FIELDS = ("type", "code", "error_subcode", "fbtrace_id")
_MAX_FIELD_CHARS = 64

# Tests put an httpx.MockTransport here; None is the network.
_transport: httpx.BaseTransport | None = None


class GraphFailed(Exception):
    """A Graph request that did not give what it was for.

    `unknown` is false when Meta surely did not do it, true when it may have.
    """

    def __init__(self, message: str, *, unknown: bool):
        super().__init__(message)
        self.unknown = unknown


def exchange_code(*, app_id: str, app_secret: str, code: str) -> str:
    """The business token Embedded Signup's one-time `code` is worth."""
    body = _call(
        "exchange_code",
        "GET",
        "oauth/access_token",
        params={"client_id": app_id, "client_secret": app_secret, "code": code},
    )
    token = body.get("access_token")
    if not isinstance(token, str) or not token:
        raise GraphFailed("exchange_code failed: the answer has no access_token", unknown=True) from None
    return token


def display_number(*, token: str, waba_id: str, phone_number_id: str) -> str | None:
    """The displayed number of `phone_number_id` in the WABA; None if the WABA has no such number."""
    body = _call(
        "phone_numbers",
        "GET",
        f"{waba_id}/phone_numbers",
        token=token,
        params={"fields": "id,display_phone_number", "limit": 100},
    )
    data = body.get("data")
    if not isinstance(data, list):
        raise GraphFailed("phone_numbers failed: the answer's data is not a list", unknown=True) from None
    for item in data:
        if isinstance(item, dict) and str(item.get("id")) == phone_number_id:
            shown = item.get("display_phone_number")
            if not isinstance(shown, str) or not shown:
                raise GraphFailed(
                    "phone_numbers failed: the number has no display_phone_number", unknown=True
                ) from None
            return shown
    return None


def subscribe(*, token: str, waba_id: str) -> None:
    """Subscribe the token's App to the WABA's webhooks."""
    body = _call("subscribe", "POST", f"{waba_id}/subscribed_apps", token=token)
    if body.get("success") is not True:
        raise GraphFailed("subscribe failed: Meta did not answer success", unknown=False) from None


def request_sync(*, token: str, phone_number_id: str, sync_type: str) -> str | None:
    """Ask Meta to send the number's contacts (`smb_app_state_sync`) or history; its request_id."""
    if sync_type not in SYNC_TYPES:
        raise ValueError(f"sync_type must be one of: {', '.join(SYNC_TYPES)}")
    body = _call(
        "sync",
        "POST",
        f"{phone_number_id}/smb_app_data",
        token=token,
        json={"messaging_product": "whatsapp", "sync_type": sync_type},
    )
    request_id = body.get("request_id")
    return request_id if isinstance(request_id, str) else None


def number_status(*, token: str, phone_number_id: str) -> dict[str, Any]:
    """The number's STATUS_FIELDS as Meta has them; a field Meta left out is None."""
    body = _call(
        "status",
        "GET",
        phone_number_id,
        token=token,
        params={"fields": ",".join(STATUS_FIELDS)},
    )
    return {name: body.get(name) for name in STATUS_FIELDS}


def _call(
    action: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Meta's answer, a JSON object; GraphFailed otherwise.

    The failure is raised outside the `except`, so it carries no httpx
    exception -- whose text is the address -- as its context.
    """
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    failure: GraphFailed | None = None
    with _quiet():
        try:
            with httpx.Client(transport=_transport, timeout=TIMEOUT_SECONDS, follow_redirects=False) as client:
                response = client.request(method, f"{GRAPH_BASE}/{path}", params=params, json=json, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            failure = GraphFailed(f"{action} failed: {type(exc).__name__}, not sent", unknown=False)
        except httpx.HTTPError as exc:
            failure = GraphFailed(f"{action} failed: {type(exc).__name__}, Meta may have acted on it", unknown=True)
    if failure is not None:
        raise failure from None

    status = response.status_code
    if not 200 <= status < 300:
        raise GraphFailed(
            f"{action} failed: HTTP {status}{_meta_error(response)}",
            unknown=not 300 <= status < 500,
        ) from None
    body = _json_object(response)
    if body is None:
        raise GraphFailed(f"{action} failed: HTTP {status}, the answer is not a JSON object", unknown=True) from None
    return body


def _json_object(response: httpx.Response) -> dict[str, Any] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _meta_error(response: httpx.Response) -> str:
    """` (type=..., code=...)` from Meta's error, without its message; empty if there is none."""
    body = _json_object(response)
    error = body.get("error") if body is not None else None
    if not isinstance(error, dict):
        return ""
    parts = [
        f"{name}={str(error[name])[:_MAX_FIELD_CHARS]}"
        for name in _ERROR_FIELDS
        if isinstance(error.get(name), (str, int)) and not isinstance(error.get(name), bool)
    ]
    return f" ({', '.join(parts)})" if parts else ""


@contextmanager
def _quiet() -> Iterator[None]:
    """httpx and httpcore at WARNING at least, and back as they were afterwards."""
    loggers = [logging.getLogger(name) for name in _LOUD_LOGGERS]
    levels = [logger.level for logger in loggers]
    for logger in loggers:
        logger.setLevel(max(logger.level, logging.WARNING))
    try:
        yield
    finally:
        for logger, level in zip(loggers, levels):
            logger.setLevel(level)
