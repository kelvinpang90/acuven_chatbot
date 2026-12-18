"""What a colleague's reply sends, checked before it is kept (CHAT-TASK-080).

DESIGN_WORKBENCH.md 0.5 section 8 (「可用的模板」「先看幂等键」「24 小时窗口」),
D-29, D-30 and W-13's part of it. Two `replies.record` `prepare` functions:
`text` for a reply in words, `template` for an `agent_reply` template. Each is
called in record's transaction with the conversation's row as locked, only
when the reply is really to be sent, and answers one of `REASONS` or
`replies.Prepared`. Nothing is sent and nothing written here.

Both: the conversation's channel must be active and its tenant not `closed`,
else `CHANNEL_NOT_ACTIVE`; a `suspended` tenant's colleagues still reply
(4.2, D-21). The two are read FOR SHARE, as `record` has locked them already
(the tenant's row, then the channel's), so the order of the locks is not
changed and what is read is the latest committed, not the transaction's
snapshot from before it waited.

`text`: the 24-hour window, judged on the locked row alone --
`last_customer_message_at` plus `views.WINDOW`; empty, or `now` at or past
that moment, is `WINDOW_CLOSED`.

`template`: read by id FOR SHARE; not the conversation's channel's, not
`agent_reply`, disabled or not there are one and the same
`TEMPLATE_NOT_AVAILABLE`. Parameters not as many as the template takes, or
one that is empty once surrounding whitespace is taken off, holds a line
break, a tab or four spaces or more in a row, or is longer than
`MAX_PARAM_CHARS`, or a filled body longer than `MAX_FILLED_CHARS`, are
`TEMPLATE_PARAMS_INVALID` (Meta would refuse them). The window is not looked
at: a template is what is sent when it is closed. The body is filled once:
each placeholder, as app.workbench.templates has them, takes its parameter
as often as it is there, and what a parameter says is never filled in turn.
The parameters are taken trimmed, and the same trimmed ones are given back
to send to Meta as are filled into the body.

The moment is the caller's; no clock is read. Neither a parameter, the body
nor the customer's number is in an error, a log line or a result's repr.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.workbench import replies, templates, views

# Why it is not sent.
CHANNEL_NOT_ACTIVE = "channel_not_active"
WINDOW_CLOSED = "window_closed"
TEMPLATE_NOT_AVAILABLE = "template_not_available"
TEMPLATE_PARAMS_INVALID = "template_params_invalid"
REASONS = (CHANNEL_NOT_ACTIVE, WINDOW_CLOSED, TEMPLATE_NOT_AVAILABLE, TEMPLATE_PARAMS_INVALID)

ACTIVE = "active"
CLOSED = "closed"
# Meta's limits on a parameter, and on a template's body once filled.
MAX_PARAM_CHARS = 1024
MAX_FILLED_CHARS = 4096
# What Meta refuses in a parameter.
_REFUSED_IN_PARAM = re.compile(r"[\n\r\t]| {4,}")
# A placeholder as app.workbench.templates takes them: a number from 1, no leading 0, in double braces.
_PLACEHOLDER = re.compile(r"\{\{([1-9][0-9]*)\}\}")

_SHARE_TENANT = sa.text("SELECT status FROM tenant WHERE id = :id FOR SHARE")
_SHARE_CHANNEL = sa.text("SELECT status FROM channel WHERE id = :id FOR SHARE")
_SHARE_TEMPLATE = sa.text(
    "SELECT channel_id, purpose, name, language, body, slot_count, status FROM channel_template"
    " WHERE id = :id FOR SHARE"
)


@dataclass(frozen=True)
class TemplateSend:
    """What sending a template takes: Meta's name and language for it, and the parameters, trimmed."""

    name: str
    language: str
    params: tuple[str, ...] = field(repr=False)


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def channel_active(connection: Connection, conversation: Mapping[str, Any]) -> bool:
    """Whether the conversation's channel is active and its tenant not closed, as committed."""
    tenant = connection.execute(_SHARE_TENANT, {"id": conversation["tenant_id"]}).scalar()
    channel = connection.execute(_SHARE_CHANNEL, {"id": conversation["channel_id"]}).scalar()
    return tenant is not None and tenant != CLOSED and channel == ACTIVE


def window_open(conversation: Mapping[str, Any], now: datetime) -> bool:
    """Whether the 24-hour window is open at `now` (D-30): closed when empty, and at or past its end."""
    last = conversation["last_customer_message_at"]
    return last is not None and _moment(now) < last + views.WINDOW


def params_valid(params: Sequence[str]) -> bool:
    """Whether Meta takes these parameters, trimmed: none empty, too long, or with what it refuses."""
    return all(
        param and len(param) <= MAX_PARAM_CHARS and not _REFUSED_IN_PARAM.search(param) for param in params
    )


def fill(body: str, params: Sequence[str]) -> str:
    """The body with each placeholder its parameter, at once: what a parameter says is not filled in turn."""

    def slot(found: re.Match) -> str:
        number = int(found.group(1))
        return params[number - 1] if number <= len(params) else found.group()

    return _PLACEHOLDER.sub(slot, body)


def _trimmed(params: object) -> tuple[str, ...]:
    if isinstance(params, (str, bytes)) or not isinstance(params, Sequence):
        raise ValueError("a template's parameters must be a sequence of texts")
    if not all(isinstance(param, str) for param in params):
        raise ValueError("each of a template's parameters must be text")
    return tuple(param.strip() for param in params)


def text(body: str, *, now: datetime) -> replies.Prepare:
    """`prepare` for a reply in words: sent while the channel is active and the window open at `now`."""
    body = replies.check_body(body)
    now = _moment(now)

    def prepare(connection: Connection, conversation: Mapping[str, Any]) -> replies.Prepared | str:
        if not channel_active(connection, conversation):
            return CHANNEL_NOT_ACTIVE
        if not window_open(conversation, now):
            return WINDOW_CLOSED
        return replies.Prepared(body)

    return prepare


def template(template_id: int, params: Sequence[str]) -> replies.Prepare:
    """`prepare` for the channel's `agent_reply` template `template_id`, filled with `params`; window or not."""
    if isinstance(template_id, bool) or not isinstance(template_id, int):
        raise ValueError("a template's id must be a whole number")
    trimmed = _trimmed(params)

    def prepare(connection: Connection, conversation: Mapping[str, Any]) -> replies.Prepared | str:
        if not channel_active(connection, conversation):
            return CHANNEL_NOT_ACTIVE
        found = connection.execute(_SHARE_TEMPLATE, {"id": template_id}).mappings().first()
        if (
            found is None
            or found["channel_id"] != conversation["channel_id"]
            or found["purpose"] != templates.AGENT_REPLY
            or found["status"] != templates.ACTIVE
        ):
            return TEMPLATE_NOT_AVAILABLE
        if len(trimmed) != found["slot_count"] or not params_valid(trimmed):
            return TEMPLATE_PARAMS_INVALID
        filled = fill(found["body"], trimmed)
        if len(filled) > MAX_FILLED_CHARS:
            return TEMPLATE_PARAMS_INVALID
        return replies.Prepared(filled, TemplateSend(found["name"], found["language"], trimmed))

    return prepare
