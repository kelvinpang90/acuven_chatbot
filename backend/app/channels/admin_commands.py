"""Management commands from a channel's admin numbers (CHAT-TASK-019).

DESIGN.md section 3, the management command channel, moved from acuven_aichat's
app/admin.py: a message from one of the channel's `admin_numbers` is a
colleague's command, not a customer's message. The webhook asks `is_admin`
before the allowlist and runs `handle` in a turn on the channel, off the
request. Three commands:

- `#list`: the channel's customers seen in the last 24 hours, newest first, at
  most 10, numbered.
- `#hold <number or index>`: kept with the colleagues for 30 days (`handover.park`).
- `#bot <number or index>`: given back to the AI now (`handover.end`).

Anything else is answered with the usage. An index is one or two digits and
names a row of this admin number's latest `#list` on this channel, for 10
minutes; a number has at least as many digits as one can (`MIN_NUMBER_DIGITS`),
and anything between, such as the last four digits a waiting customer's notice
gives, is answered with the usage.

On a channel that assigns (CHAT-TASK-070, DESIGN_WORKBENCH.md 0.4 6.3), as
the cached channel says: `#hold` is CHAT-TASK-051's `inbound.from_phone` with
`hold`, and `#bot` its `inbound.end_round`, `actor_kind` `admin_number` and
reason `bot_command` -- no round to end is `ALREADY_AI`, and a round over that
the loop has not ended yet is ended and `GIVEN_BACK`. Switched off since the
channel was read, they are `NOT_ASSIGNING` and the handover service does it as
on any other channel; just switched on, the handover service does it until the
cache says otherwise (D-23). What the admin number is told is the same either
way, and `#list` reads the handover service on every channel.

A command marks its message id seen (`session_store.is_duplicate_message`) and
nothing else: no daily count, no typing indicator, no audit, no customer record
written, nothing to the CRM about the message itself -- a hold or a hand-back
still tells the CRM, as `handover` does for every change. A command that fails,
or that ran while `user_store` was skipping Redis (whose "nobody" then means
"not in memory"), is answered with `FAILED` and one line in the log.

No line logged here carries a customer's number, an admin number, a message id
(which encodes a number) or what anybody wrote.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime

from app.services import handover, whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import inbound, rounds

logger = logging.getLogger(__name__)

LIST = "#list"
HOLD = "#hold"
BOT = "#bot"
# assignment_event.reason of a round `#bot` ended.
BOT_COMMAND = "bot_command"

USAGE = "\n".join(
    (
        "管理指令：",
        "#list — 最近 24 小时的会话",
        "#hold 编号或号码 — 挂起 30 天，AI 不回复",
        "#bot 编号或号码 — 立即交还给 AI",
        "编号来自最近一次 #list，10 分钟内有效。",
    )
)
FAILED = "指令没有执行成功，请稍后再试。"
EXPIRED = "编号已过期，请先发 #list。"
NO_SUCH_INDEX = "没有 {index} 号会话，请先发 #list 看编号。"
NOBODY_RECENT = "最近 24 小时没有会话。"
HELD = "已挂起 …{tail}：30 天内 AI 不会回复。发 #bot 可随时交还。"
ALREADY_AI = "…{tail} 本来就由 AI 回复。"
GIVEN_BACK = "已交还 …{tail} 给 AI：顾客下一条消息由 AI 回复。"

# How far back `#list` looks, and how many it shows.
RECENT_SECONDS = 24 * 60 * 60
MAX_LISTED = 10
# How long the numbering of a `#list` can be used.
INDEX_SECONDS = 10 * 60
# An argument this many digits or fewer is an index.
MAX_INDEX_DIGITS = 2
# The fewest digits a number has, as app.tenancy.service has it for the numbers registered.
MIN_NUMBER_DIGITS = 8
# How much of the last message a `#list` row shows, and how much of the number.
SUMMARY_CHARS = 20
TAIL_DIGITS = 4

MODE_LABELS = {
    handover.MODE_HOLD: "[挂起]",
    handover.MODE_HUMAN: "[人工]",
    handover.MODE_REQUESTED: "[等人工]",
    handover.MODE_AI: "[AI]",
}

_NOT_A_DIGIT = re.compile(r"[^0-9]")

# (channel id, admin number) -> (when it was listed, the identities in its order).
# In this process's memory: production and the demo are one process each, and a
# restart only means sending `#list` again. Locked: the commands run on the
# webhook's thread pool, several at once.
_listings: dict[tuple[int, str], tuple[float, tuple[str, ...]]] = {}
_listings_lock = threading.Lock()


class _NotCarriedOut(RuntimeError):
    """The command cannot be trusted to have done what it says; its reason names nobody."""


def _now() -> float:
    """Unix seconds now: the same clock as `last_seen`."""
    return time.time()


def _digits(value) -> str:
    return _NOT_A_DIGIT.sub("", value) if isinstance(value, str) else ""


def is_admin(channel, number) -> bool:
    """Whether `number`, its digits, is exactly one of `channel`'s admin numbers; none means nobody's."""
    digits = _digits(number)
    return bool(digits) and any(digits == admin for admin in channel.admin_numbers)


def forget_listings() -> None:
    """Forget every `#list` numbering (for tests)."""
    with _listings_lock:
        _listings.clear()


def handle(message: dict) -> None:
    """Carry out one admin number's message on the turn's channel and answer them.

    A message id seen before is not carried out again. The answer goes to the
    number the message came from; one that cannot be sent is a line in the log.
    """
    channel = resolve.filing_channel()
    message_id = message.get("id")
    if message_id and session_store.is_duplicate_message(message_id):
        logger.info("Skipped a repeated management command on %r", channel.phone_number_id)
        return
    admin = _digits(message.get("from"))
    try:
        reply = _carry_out(channel, admin, message)
    except _NotCarriedOut as refused:
        logger.error("A management command on %r was not carried out: %s", channel.phone_number_id, refused)
        reply = FAILED
    except Exception as failure:
        # The type only: an error's own words could quote a number.
        logger.error(
            "A management command on %r was not carried out (%s)", channel.phone_number_id, type(failure).__name__
        )
        reply = FAILED
    try:
        whatsapp.send_raw(whatsapp.build_text_message(admin, reply))
    except Exception as failure:
        logger.error(
            "Could not answer a management command on %r (%s)", channel.phone_number_id, type(failure).__name__
        )


def _check_online() -> None:
    if user_store.offline():
        raise _NotCarriedOut("the customer store is skipping Redis, so what it reads cannot be trusted")


def _carry_out(channel, admin: str, message: dict) -> str:
    """The answer to `message`, having done what it asks."""
    if message.get("type") != "text":
        return USAGE
    text = str((message.get("text") or {}).get("body") or "").strip()
    command, _, argument = text.partition(" ")
    command = command.lower()
    if command == LIST:
        _check_online()
        return _list(channel, admin)
    if command not in (HOLD, BOT) or not argument.strip():
        return USAGE
    digits = _digits(argument)
    if not digits or MAX_INDEX_DIGITS < len(digits) < MIN_NUMBER_DIGITS:
        return USAGE
    if len(digits) <= MAX_INDEX_DIGITS:
        found = _listed(channel, admin, int(digits))
        if found is None:
            return EXPIRED
        if isinstance(found, int):
            return NO_SUCH_INDEX.format(index=found)
        target = found
    else:
        target = digits
    _check_online()
    profile = user_store.get_or_create(target)
    _check_online()
    tail = _tail(profile)
    if channel.assignment_enabled:
        done = _assigned(channel, profile.key_id, command)
        if done.applies:
            if command == HOLD:
                return HELD.format(tail=tail)
            return GIVEN_BACK.format(tail=tail) if done.changed else ALREADY_AI.format(tail=tail)
    if command == HOLD:
        if not handover.park(profile, reason=HOLD):
            raise _NotCarriedOut("the hold was not written")
        return HELD.format(tail=tail)
    if handover.mode(profile) == handover.MODE_AI:
        return ALREADY_AI.format(tail=tail)
    if not handover.end(profile):
        raise _NotCarriedOut("the hand-back was not written")
    return GIVEN_BACK.format(tail=tail)


def _assigned(channel, customer_ref: str, command: str) -> inbound.Result:
    """`#hold` or `#bot` as CHAT-TASK-051 does it on a channel that assigns; `NOT_ASSIGNING`: the handover service's."""
    engine = tenancy_db.runtime_engine()
    if command == HOLD:
        return inbound.from_phone(
            engine, tenant_id=channel.tenant_id, channel_id=channel.id, customer_ref=customer_ref, now=_moment(), hold=True
        )
    return inbound.end_round(
        engine,
        tenant_id=channel.tenant_id,
        channel_id=channel.id,
        customer_ref=customer_ref,
        now=_moment(),
        actor_kind=rounds.ADMIN_NUMBER,
        reason=BOT_COMMAND,
    )


def _moment() -> datetime:
    """The moment, as the conversation table keeps one: the container's local time, no timezone."""
    return datetime.now()


def _listed(channel, admin: str, index: int) -> str | int | None:
    """Row `index` of this admin's latest `#list` here: its identity, `index` when out of range, None when expired."""
    key = (channel.id, admin)
    with _listings_lock:
        entry = _listings.get(key)
        if entry is None or _now() - entry[0] > INDEX_SECONDS:
            _listings.pop(key, None)
            return None
        listed = entry[1]
    if not 1 <= index <= len(listed):
        return index
    return listed[index - 1]


def _list(channel, admin: str) -> str:
    """`#list`, its numbering kept for this admin on this channel."""
    now = _now()
    recent = [profile for profile in user_store.everyone() if now - profile.last_seen <= RECENT_SECONDS]
    _check_online()
    recent = sorted(recent, key=lambda profile: profile.last_seen, reverse=True)[:MAX_LISTED]
    lines = [
        " ".join(
            (
                f"{number})",
                f"…{_tail(profile)}",
                f"「{_summary(profile)}」",
                _ago(now - profile.last_seen),
                MODE_LABELS[handover.mode(profile)],
            )
        )
        for number, profile in enumerate(recent, start=1)
    ]
    with _listings_lock:
        _listings[(channel.id, admin)] = (now, tuple(profile.key_id for profile in recent))
    return "\n".join(lines) if lines else NOBODY_RECENT


def _tail(profile) -> str:
    return (profile.phone or profile.key_id)[-TAIL_DIGITS:]


def _summary(profile) -> str:
    """The start of the last message on file, its whitespace run together; empty without one."""
    if not profile.history:
        return ""
    said = " ".join(profile.history[-1].content.split())
    return said if len(said) <= SUMMARY_CHARS else f"{said[:SUMMARY_CHARS]}…"


def _ago(seconds: float) -> str:
    if seconds < 60:
        return "刚刚"
    if seconds < 60 * 60:
        return f"{int(seconds // 60)} 分钟前"
    return f"{int(seconds // 3600)} 小时前"
