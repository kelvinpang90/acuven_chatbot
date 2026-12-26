"""Who answers a conversation, as rules that touch no database (CHAT-TASK-031).

DESIGN.md section 8.1 and DESIGN_WORKBENCH.md sections 5.8 (top half), 6.2, 6.3
and 7.3's idle expiry, for phase 0: no assignment, so only the top half of the
row. Whether the AI answers is the state alone (section 6.1, last point).

Each rule takes the row as it is (None: no row yet, the same as the AI with no
round ever) and the caller's moment, then what else it needs, and returns the
row as it should be. Nothing is read here -- no clock, no settings: the caller
gives the moment and the idle time (settings.handover_idle_seconds), so a test
can give any.

A round is in progress while the state is not `ai` and its expiry is still
ahead; one whose expiry has passed and that nobody has ended yet counts as
ended already. A colleague's action moves the expiry, and the moment it is
counted from, only ever later: two actions that arrive out of order, or one
that arrives after a later round began, never shorten anything. A customer's
own message is no colleague's action and is no rule here.

Every row a rule returns keeps the four CHECKs of migration 0004.

Moments are naive datetimes in the container's local time, as
services/clock.py writes them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

AI = "ai"
REQUESTED = "requested"
HUMAN = "human"
STATES = (AI, REQUESTED, HUMAN)
# Who started the round: ck_customer_conversation_via of migration 0004,
# spelt here rather than taken from the models, which import the database.
# `crm` is no longer written: it stays for the rows a CRM colleague once took
# over, which still carry it.
VIAS = ("customer", "tool", "phone_app", "crm", "workbench", "console", "admin")
# How long `#hold` keeps a conversation with the colleagues, at the least.
HOLD_DURATION = timedelta(days=30)


@dataclass(frozen=True)
class Handover:
    """The top half of a `customer_conversation` row: its handover state."""

    state: str = AI
    via: str | None = None
    since: datetime | None = None
    last_human_at: datetime | None = None
    expires_at: datetime | None = None
    hold: bool = False
    round_no: int = 0


# A conversation that has no row yet.
NO_ROW = Handover()


def _idle(idle_seconds: float) -> timedelta:
    if (
        isinstance(idle_seconds, bool)
        or not isinstance(idle_seconds, (int, float))
        or not math.isfinite(idle_seconds)
        or idle_seconds <= 0
    ):
        raise ValueError(f"the idle time must be a number of seconds above 0, not {idle_seconds!r}")
    return timedelta(seconds=idle_seconds)


def _check_via(via: str) -> None:
    if via not in VIAS:
        raise ValueError(f"via must be one of {', '.join(VIAS)}, not {via!r}")


def in_progress(row: Handover | None, now: datetime) -> bool:
    """Whether a round is under way at `now`: not with the AI, and not yet expired."""
    return row is not None and row.state != AI and row.expires_at > now


def held(row: Handover | None) -> bool:
    """Whether the row is not with the AI, expired or not: what the phone app's hand-back checks."""
    return row is not None and row.state != AI


def _start(row: Handover | None, now: datetime, via: str, idle: timedelta, state: str) -> Handover:
    """A new round: every column of the top half written afresh, nothing kept from the last one."""
    return Handover(
        state=state,
        via=via,
        since=now,
        last_human_at=now if state == HUMAN else None,
        expires_at=now + idle,
        hold=False,
        round_no=(row or NO_ROW).round_no + 1,
    )


def request(row: Handover | None, now: datetime, via: str, idle_seconds: float) -> Handover:
    """The customer, or a tool for them, asks for a person.

    Without a round in progress one starts, waiting for a colleague. With one,
    the row is returned as it is: a customer who asks again while waiting has
    not started anything new.
    """
    idle = _idle(idle_seconds)
    _check_via(via)
    if in_progress(row, now):
        return row
    return _start(row, now, via, idle, REQUESTED)


def act(row: Handover | None, now: datetime, via: str, idle_seconds: float) -> Handover:
    """A colleague acted: a takeover or reply on the workbench or the console, an echo from the phone.

    In a round, the colleagues have it, and it lasts the idle time from their
    latest action -- the latest of the one recorded, the round's start and
    `now`, so nothing goes back. A held round's expiry is not shortened.
    A lower idle time so takes effect from the next action. Without a round
    in progress, one starts already with the colleagues.
    """
    idle = _idle(idle_seconds)
    _check_via(via)
    if not in_progress(row, now):
        return _start(row, now, via, idle, HUMAN)
    last = max(moment for moment in (row.last_human_at, row.since, now) if moment is not None)
    expires = last + idle
    if row.hold:
        expires = max(expires, row.expires_at)
    return replace(row, state=HUMAN, last_human_at=last, expires_at=expires)


def hold(row: Handover | None, now: datetime, via: str, idle_seconds: float) -> Handover:
    """`#hold`: as `act`, and kept with the colleagues for `HOLD_DURATION` at the least.

    The expiry is the latest of that, the idle time from now and the one the
    round had, so it too only moves later.
    """
    acted = act(row, now, via, idle_seconds)
    candidates = [now + HOLD_DURATION, now + _idle(idle_seconds), acted.expires_at]
    if in_progress(row, now):
        candidates.append(row.expires_at)
    return replace(acted, hold=True, expires_at=max(candidates))


def end(row: Handover | None, now: datetime) -> Handover | None:
    """The round ends and the AI answers again; `now` is unused, there for the signature.

    The round's number stays, so the next one counts on from it. A row with
    the AI already is returned as it is, and no row stays no row.
    """
    if row is None or row.state == AI:
        return row
    return replace(row, state=AI, via=None, since=None, last_human_at=None, expires_at=None, hold=False)
