"""When a person takes the conversation off the bot, and when they give it back.

The answer to the last question anybody asks before buying this: "and when it
cannot cope?" The demo's answer is that the bot stops talking, a human types,
and the customer never sees the join -- which is why nothing here sends the
customer an announcement on the way in or out. The only message they get is the
one a person wrote.

Where the state lives is the one decision worth reading twice. It rode on the
customer's record in Redis (`handover_since`, `handover_active_at`) until
CHAT-TASK-032; it is now the conversation's row in `customer_conversation`, one
row per customer on a channel, read and written through `app.conversations`
(DESIGN_WORKBENCH.md D-1). The row is found by the record's `key_id` on the
turn's channel, `resolve.filing_channel`. The two fields on the record are no
longer written or read here: they are left for the command that moves them into
the table (CHAT-TASK-033).

The database is a hard dependency from here on. A row that cannot be read is
read as a person holding the conversation, and the bot does not answer that
message -- better silent than talking over a colleague (D-1).

Each committed change is told once, as a `Change` handed to every subscriber
(`subscribe`, CHAT-TASK-021): the CRM's `handover_changed` and the console's
span are two of them, registered at the bottom of this module.

The demo number is a pure Cloud API number with no WhatsApp Business App behind
it, so -- unlike the company's own service line -- there is no phone anybody can
pick up to answer it. The person types on the console. `routers/console.py` is
the other half of this.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from functools import partial

from app.config import settings
from app.console import events
from app.conversations import rules, store
from app.conversations.rules import Handover
from app.conversations.store import ConversationUnavailable
from app.services import crm_events, person_notice
from app.services.language import Localized
from app.services.user_store import MAX_ENUMERATED, user_store
from app.tenancy import resolve
from app.workbench import loop as workbench_loop
from app.workbench import retention

logger = logging.getLogger(__name__)

# Drawn on the console as a tool span, the way every other thing worth watching
# is: the room sees the line appear the moment the bot goes quiet, which is the
# half of scene 3 that happens on the big screen rather than on the phone.
HANDOVER_TOOL = "handover"

# Who started a round, as the row records it (CHAT-TASK-021). `begin` is the
# customer's way in, and the tool's, each naming itself; `touch` is the
# console's reply, `hold` the CRM's and the console's takeover, `park` a
# management number's `#hold` (CHAT-TASK-019).
VIA_CUSTOMER = "customer"
VIA_TOOL = "tool"
VIA_CONSOLE = "console"
VIA_CRM = "crm"
VIA_ADMIN = "admin"

# What `mode` answers: held by `#hold`, with a colleague, waiting for one, or
# with the AI.
MODE_HOLD = "hold"
MODE_HUMAN = rules.HUMAN
MODE_REQUESTED = rules.REQUESTED
MODE_AI = rules.AI

# How long a takeover survives without the person doing anything.
#
# It exists because the first version had no ceiling at all -- the flag rode on
# the customer's record for seven days. The round-1 note called that an accepted
# edge, mitigated by the console banner; round two took that apart, because the
# banner is visible only to a console that is open, with the right token, on the
# day, and nobody is at one next week. Both of round one's other findings trace
# back to it.
#
# Measured from the last thing the PERSON did, not from when they took over. A
# ceiling on the whole takeover cuts off a colleague who is still mid-sentence at
# two hours and one minute, which is the wrong half to be strict with.
#
# And only the person's own actions count. A customer who keeps typing is not
# evidence that anybody is reading -- that is precisely the shape of the failure
# this ceiling exists for, a takeover nobody is attending and a customer being
# ignored rather than answered.
#
# The number itself lives in `settings.handover_idle_seconds` (env
# HANDOVER_IDLE_SECONDS) so the VPS can change it with a restart rather than a
# deploy. The expiry it gives is worked out when a round starts or a colleague
# acts, and written on the row (DESIGN_WORKBENCH.md 7.3): a new value applies
# from the next takeover or the next action, not to the ones already running.

# How often the background loop ends the takeovers that have lapsed, and how
# many at most each time (DESIGN_WORKBENCH.md D-10, 7.3): a takeover is given
# back at most about this long after its expiry.
EXPIRY_INTERVAL_SECONDS = 5.0
EXPIRY_BATCH = 500

# The loop's thread once started; see `start_expiry_loop`.
_expiry_thread: threading.Thread | None = None

# What the customer is told when they ask for a person, in the language they
# asked in (task 38.1: "找人工客服" used to get all three) -- and the only line
# either side of this sends automatically: going back to the bot says nothing at
# all, because a customer who is told "the robot is back" has been shown the join.
HANDED_OVER_MESSAGE = Localized(
    zh="好的，我帮您转接同事，请稍等一下。",
    en="Of course - I'm passing you to a colleague now, one moment.",
    ms="Baik, saya sambungkan anda kepada rakan sekerja saya, sekejap ya.",
)

# The record objects `begin` was given in the inbound message being handled;
# None outside one. See `turn`.
_begun: ContextVar[list | None] = ContextVar("handover_begun", default=None)


@dataclass(frozen=True)
class Change:
    """One committed change to a conversation's takeover, as its subscribers are told it.

    `function` is the one that made it: `begin`, `touch`, `hold`, `release`,
    `end` or `park`. `before` is the row as it was, `after` as committed. `at`
    is the moment the CRM is told: `release`'s caller's, the moment the round
    ended for `end`, the start for `begin`, the colleague's action for the rest.
    """

    function: str
    profile: object
    before: Handover
    after: Handover
    at: float
    reason: str = ""


# Everyone told of a change, in the order they subscribed (DESIGN.md 8.1: one
# internal event per change, each channel subscribing to what it needs).
_subscribers: list[Callable[[Change], None]] = []


def subscribe(subscriber: Callable[[Change], None]) -> None:
    """Tell `subscriber` every change committed from here on, after those already subscribed."""
    _subscribers.append(subscriber)


def _notify(change: Change) -> None:
    """Hand `change` to each subscriber in turn; one that fails is a line in the log, not the caller's problem."""
    for subscriber in list(_subscribers):
        try:
            subscriber(change)
        except Exception as error:
            # The type only, and no key: the customer is somebody's number.
            logger.error("a handover subscriber failed on %s: %s", change.function, type(error).__name__)


@contextmanager
def turn() -> Iterator[None]:
    """Run the block as one inbound message's turn, remembering what it hands over itself.

    The webhook re-reads the conversation after the model answers, to drop an
    answer a person took over from meanwhile. With the state in one row, the
    copy it re-reads and the copy it held read the same thing, so the row
    cannot say whether this turn's own `request_human_help` started the round
    -- the record object can: the tool is given the very object the turn
    holds, and the console reads its own. What was set before is back on the
    way out, so a turn inside a turn keeps its own.
    """
    token = _begun.set([])
    try:
        yield
    finally:
        _begun.reset(token)


def begun_this_turn(profile) -> bool:
    """Whether `begin` succeeded on this very record object in the turn in progress."""
    begun = _begun.get()
    return profile is not None and begun is not None and any(entry is profile for entry in begun)


def _remember_begun(profile) -> None:
    begun = _begun.get()
    if begun is not None:
        begun.append(profile)


def _now() -> float:
    """Unix seconds now: every moment written here is read from this one clock."""
    return time.time()


def _local(seconds: float) -> datetime:
    """Unix seconds as the table keeps a moment: the container's local time, no timezone."""
    return datetime.fromtimestamp(seconds)


def _seconds(moment: datetime) -> float:
    """A moment off the row, back in Unix seconds."""
    return moment.timestamp()


def _row(profile) -> Handover | None:
    """The conversation's row on the turn's channel, or None when it has none. Raises ConversationUnavailable."""
    return store.get(resolve.filing_channel(), profile.key_id)


def _change(profile, rule, at: float) -> tuple[Handover, Handover]:
    """`rule` applied to the conversation's locked row as of `at`. Raises ConversationUnavailable."""
    return store.change(resolve.filing_channel(), profile.key_id, rule, _local(at))


def _started(before: Handover, after: Handover) -> bool:
    """Whether the change began a round: a lapsed one nobody had ended, begun again, included."""
    return after.round_no > before.round_no


def begin(profile, reason: str = "", *, via: str = VIA_CUSTOMER) -> bool:
    """Take this conversation off the bot, waiting for a colleague. False if
    there is nobody on file, or if the database did not take it.

    `via` is who asked: the customer in their own words, or `VIA_TOOL` for the
    model's `request_human_help`.

    Already in a person's hands is not an error and not a second event: a
    customer who asks twice while waiting has not asked for anything new. A
    takeover that has lapsed is not in anybody's hands, though, even before
    anything has ended it: asking again starts a new one. Task 40.0.

    True is remembered against this record object for the turn in progress
    (see `turn`).
    """
    if profile is None:
        logger.warning("asked to hand over a customer who is not on file")
        return False
    rule = partial(rules.request, via=via, idle_seconds=settings.handover_idle_seconds)
    try:
        before, after = _change(profile, rule, _now())
    except ConversationUnavailable as error:
        logger.error("handover of %s not started, the conversation was not written: %s", profile.key_id, error)
        return False
    _remember_begun(profile)
    if _started(before, after):
        _notify(Change("begin", profile, before, after, _seconds(after.since), reason))
    return True


def _console_on_start(profile, reason: str) -> None:
    """Tell the console and the log that a round began."""
    key_id = profile.key_id
    events.emit(
        type=events.TOOL_START,
        tool=HANDOVER_TOOL,
        tool_use_id=key_id,
        input={"customer": profile.display_name or key_id, "reason": reason},
        # Named outright: this is usually pressed on the console, where nobody
        # is being served and the context would file it under no one.
        key_id=key_id,
    )
    logger.info("handover started for %s: %s", key_id, reason or "(no reason given)")


def end(profile) -> bool:
    """Give it back to the bot. False if nobody held it, or if the database did not take it.

    Held is the row not being with the AI, lapsed or not. The customer is told
    nothing. They were never told a robot had them in the first place, and
    "the machine is back now" is the one sentence that would turn a seamless
    handover into a visible one.
    """
    if profile is None:
        return False
    at = _now()
    try:
        before, after = _change(profile, rules.end, at)
    except ConversationUnavailable as error:
        logger.error("handover of %s not ended, the conversation was not written: %s", profile.key_id, error)
        return False
    if not rules.held(before):
        return False
    _notify(Change("end", profile, before, after, at))
    return True


def _console_on_end(profile, before: Handover, at: float) -> None:
    """Tell the console and the log that the round `before` ended at `at`.

    How long it was held is counted from `before.since`, and is 0 where there
    is none -- a CRM hand-back of a conversation somebody had just ended.
    """
    key_id = profile.key_id
    held_for = max(0, int(at - _seconds(before.since))) if before.since is not None else 0
    events.emit(
        type=events.TOOL_END,
        tool=HANDOVER_TOOL,
        tool_use_id=key_id,
        output=f"{profile.display_name or key_id}: back with the bot after {held_for}s",
        duration_ms=held_for * 1000,
        status="ok",
        key_id=key_id,
    )
    logger.info("handover ended for %s after %ss", key_id, held_for)


def touch(profile) -> bool:
    """Record that the person holding this conversation is still here.

    Called when they send something from the console, and by nothing else. The
    clock this feeds is the answer to "is anybody still reading?", and only
    their own actions are evidence of that -- see `settings.handover_idle_seconds`.

    Only a round in progress is renewed, and that is decided on the row as it
    is locked, not on an earlier read: a takeover that lapsed or was handed back
    in between is not taken over again by a reply that was meant for the old
    one. True if it was renewed; False if there was nothing to renew or the
    database did not take it.
    """
    if profile is None:
        return False
    idle_seconds = settings.handover_idle_seconds
    renewed = [False]

    def renew_in_progress(row: Handover, now: datetime) -> Handover:
        # Set on every call: a transaction run again after a deadlock calls it again.
        renewed[0] = rules.in_progress(row, now)
        return rules.act(row, now, VIA_CONSOLE, idle_seconds) if renewed[0] else row

    try:
        before, after = _change(profile, renew_in_progress, _now())
    except ConversationUnavailable as error:
        logger.error("handover of %s not renewed, the conversation was not written: %s", profile.key_id, error)
        return False
    if not renewed[0]:
        return False
    # Told even when the rule left the row as it was: a renewal, as each always was.
    _notify(Change("touch", profile, before, after, _seconds(after.last_human_at)))
    return True


def hold(profile, reason: str = "", *, via: str = VIA_CRM) -> dict | None:
    """Start a takeover already with a colleague, or renew the one in progress:
    a person replying from the CRM (task 41.3), or taking it over on the
    console (`VIA_CONSOLE`, CHAT-TASK-021).

    Returns the takeover as the CRM is told it, `crm_state` plus `occurred_at`
    (the row's `last_human_at`), worked out from the row as it was committed --
    the very value `handover_changed` was queued with, so the answer and the
    event agree (contract R3). None when the database did not take it: then no
    event was queued either, and the answer must not report one.
    """
    if profile is None:
        return None
    rule = partial(rules.act, via=via, idle_seconds=settings.handover_idle_seconds)
    try:
        before, after = _change(profile, rule, _now())
    except ConversationUnavailable as error:
        logger.error("handover of %s not held, the conversation was not written: %s", profile.key_id, error)
        return None
    occurred_at = _seconds(after.last_human_at)
    _notify(Change("hold", profile, before, after, occurred_at, reason))
    return {**_crm_state(after), "occurred_at": crm_events.utc(occurred_at)}


def park(profile, reason: str = "") -> bool:
    """`#hold` from a management number (CHAT-TASK-019): keep the conversation
    with the colleagues for 30 days at the least.

    031's hold rule. `via` is `admin` only when this starts a round; one
    already in progress keeps its own. Told to the CRM and the console as
    `hold` tells them. False when the database did not take it, and then
    nothing is told.
    """
    if profile is None:
        return False
    rule = partial(rules.hold, via=VIA_ADMIN, idle_seconds=settings.handover_idle_seconds)
    try:
        before, after = _change(profile, rule, _now())
    except ConversationUnavailable as error:
        # Not the customer: the command's caller logs nobody's number.
        logger.error("a management hold was not written: %s", error)
        return False
    _notify(Change("park", profile, before, after, _seconds(after.last_human_at), reason))
    return True


def release(profile, at: float) -> dict | None:
    """Give a held conversation back as of `at`, for the CRM's hand-back.

    `at` is the caller's: the hand-back answers with the same moment the event
    carries (task 42.1). Not checked first -- the caller has -- so it always
    ends as of `at` and always tells the CRM, even when someone else ended it
    a moment before. Returns `crm_state` as the committed row has it, or None
    when the database did not take it.
    """
    try:
        before, after = _change(profile, rules.end, at)
    except ConversationUnavailable as error:
        logger.error("handover of %s not released, the conversation was not written: %s", profile.key_id, error)
        return None
    _notify(Change("release", profile, before, after, at))
    return _crm_state(after)


def crm_state(profile) -> dict:
    """This customer's takeover as the CRM is told it: `active` and `expires_at`.

    Read off the row. Raises ConversationUnavailable when it cannot be read.
    """
    return _crm_state(_row(profile))


def _crm_state(row: Handover | None) -> dict:
    """`row` as the CRM is told it: held, lapsed or not, and the expiry on the row."""
    if rules.held(row):
        return {"active": True, "expires_at": crm_events.utc(_seconds(row.expires_at))}
    return {"active": False, "expires_at": None}


def _tell_crm(profile, at: float, row: Handover) -> None:
    """Queue this customer's takeover state for the CRM (task 40.2).

    Called where the state really changes -- a takeover starting, being renewed,
    ending -- and nowhere else, and only once the database has committed it: a
    change that did not land is not told. A takeover that lapses is not pushed
    from here: the contract has the CRM read `expires_at` rather than wait to be
    told.

    `at` is the moment of the change, the one written on the row. Letting the
    queue read its own clock instead was a second reading that could land in
    the next second -- and a CRM send answers with this moment and the event
    must carry the same one (task 41.3, contract section 5). `row` is the row
    as committed, so the state told is the state stored. The record's `key_id`
    goes with it: the conversation the event names is the row just changed
    (CHAT-TASK-098).
    """
    crm_events.enqueue(
        "handover_changed",
        crm_events.visitor_for(profile),
        occurred_at=at,
        key_id=profile.key_id,
        handover=_crm_state(row),
    )


# What the two subscribers below are told of, by the function that made the
# change. Every change is the CRM's -- a round starting, renewed or ending; the
# console is shown a round starting and a round ending, never a renewal.
_CRM_TOLD = ("begin", "touch", "hold", "park", "end", "release")
_STARTS = ("begin", "hold", "park")
_ENDS = ("end", "release")


def _crm_subscriber(change: Change) -> None:
    """The CRM's `handover_changed`, at the change's moment and with the row as committed."""
    if change.function in _CRM_TOLD:
        _tell_crm(change.profile, change.at, change.after)


def _console_subscriber(change: Change) -> None:
    """The console's span: opened when a round begins, closed when one ends."""
    if change.function in _STARTS and _started(change.before, change.after):
        _console_on_start(change.profile, change.reason)
    elif change.function in _ENDS:
        _console_on_end(change.profile, change.before, change.at)


subscribe(_crm_subscriber)
subscribe(_console_subscriber)


def held(profile) -> bool:
    """Whether the conversation is not with the AI, lapsed or not: what the CRM's hand-back checks.

    False for nobody on file, without reading. Raises ConversationUnavailable
    when the row cannot be read.
    """
    if profile is None:
        return False
    return rules.held(_row(profile))


def mode(profile) -> str:
    """Who has this conversation now, for a management number's `#list` (CHAT-TASK-019).

    `MODE_HOLD` for a round `#hold` kept, else the round's state, `MODE_HUMAN`
    or `MODE_REQUESTED`; `MODE_AI` when no round is in progress, a lapsed one
    nobody has ended yet included. `MODE_AI` for nobody on file, without
    reading. Raises ConversationUnavailable when the row cannot be read.
    """
    if profile is None:
        return MODE_AI
    row = _row(profile)
    if not rules.in_progress(row, _local(_now())):
        return MODE_AI
    if row.hold:
        return MODE_HOLD
    return row.state


def active(profile) -> bool:
    """Whether this customer's conversation is in a person's hands right now.

    Lapsed takeovers read as false rather than being ended here: this is asked
    on the hot path of every inbound message, and a read that writes is a read
    that can fail. A row that cannot be read is true, and said in the log: the
    bot stays silent rather than answer over a colleague (D-1).
    """
    if profile is None:
        return False
    try:
        row = _row(profile)
    except ConversationUnavailable as error:
        logger.error("cannot tell whether %s is in a person's hands, so the bot stays quiet: %s", profile.key_id, error)
        return True
    return rules.in_progress(row, _local(_now()))


def waiting() -> list[dict]:
    """Everyone a person has taken over on the turn's channel, for the console to show and answer.

    Read off the table rather than kept as a second list beside it: two places
    holding the same truth is how a customer ends up on a screen that says the
    bot is silent while the bot is answering them. At most
    `user_store.MAX_ENUMERATED`; the name, number and bot from each customer's
    record, and the key alone for one no longer on file. A table that cannot be
    read is an empty list and a line in the log, not an error on the console.
    """
    try:
        rows = store.in_progress(resolve.filing_channel(), _local(_now()), MAX_ENUMERATED)
    except ConversationUnavailable as error:
        logger.error("cannot list the conversations in a person's hands: %s", error)
        return []
    held = []
    for key_id, row in rows:
        profile = user_store.get(key_id)
        held.append(
            {
                "key_id": key_id,
                "display_name": profile.display_name if profile else None,
                "phone": profile.phone if profile else None,
                "bot_id": profile.bot_id if profile else None,
                "since": _seconds(row.since),
            }
        )
    # Newest first. Ascending put the console's default -- `held[0]` -- on the
    # oldest one, which is whichever conversation somebody forgot to hand back
    # last week: every line the owner typed in front of the room would have gone
    # to a stranger. Found by a cold review of task 20.
    return sorted(held, key=lambda row: row["since"], reverse=True)


def end_expired_round() -> int:
    """The first part of a round of the background loop: give back to the bot what has lapsed by now; how many.

    Every channel at once, at most `EXPIRY_BATCH`, only rounds the assignment
    has no part in (`round_origin` empty): the rest are the workbench's part
    of the round (`workbench_round`). The bot already reads a
    lapsed takeover as nobody's (`active`), so this changes no answer; it puts
    the row back to `ai` so that a lapsed one stops counting as anybody's.
    Nothing is told -- not the CRM, which reads `expires_at` rather than wait
    to be told (see `_tell_crm`), and not the console, which never was told of
    a lapse either. Two processes running this at once end each row once: the
    store locks and checks each row again before it ends it.

    A round that fails is a line in the log and 0, never an exception: the
    loop has to live to run the next one.
    """
    try:
        ended = store.end_expired(_local(_now()), EXPIRY_BATCH)
    except ConversationUnavailable as error:
        logger.error("lapsed takeovers not ended this round: %s", error)
        return 0
    except Exception as error:
        # The type only: an unexpected error's own words could quote a customer.
        logger.error("lapsed takeovers not ended this round: %s", type(error).__name__)
        return 0
    if ended > 0:
        logger.info("ended %d lapsed takeovers", ended)
    return ended


def workbench_round() -> None:
    """The second part of a round: the workbench's timers, queues and notices (CHAT-TASK-065, app.workbench.loop).

    The moment is read from the same clock as the first part's. It raises nothing itself; this catches
    all the same, so the loop lives to run the next round.
    """
    try:
        workbench_loop.run_round(now=_local(_now()))
    except Exception as error:
        # The type only: an unexpected error's own words could quote a customer.
        logger.error("the workbench's part of the round failed: %s", type(error).__name__)


def person_notice_round() -> None:
    """The third part of a round: a colleague told on WhatsApp of the customers waiting for a person
    (DESIGN_WAITING_NOTICE.md, app.services.person_notice).

    On the channels answered from the phone app alone. The moment is read from
    the same clock as the other parts'. Anything it raises is a line in the
    log, so the loop lives to run the next round.
    """
    try:
        person_notice.tell(_local(_now()))
    except Exception as error:
        # The type only: an unexpected error's own words could quote a customer.
        logger.error("telling a colleague who is waiting failed: %s", type(error).__name__)


def retention_round() -> None:
    """The last part of a round: the daily cleanup (CHAT-TASK-088, app.workbench.retention).

    Done once a day from 04:00, by one process; before then it reads nothing.
    The moment is read from the same clock as the other parts'. It raises
    nothing itself; this catches all the same, so the loop lives to run the
    next round.
    """
    try:
        retention.run_daily(now=_local(_now()))
    except Exception as error:
        # The type only: an unexpected error's own words could quote a customer.
        logger.error("the daily cleanup's part of the round failed: %s", type(error).__name__)


def run_expiry_forever(sleep=time.sleep) -> None:
    """The background loop: a round -- the lapsed takeovers, the workbench's part, the customers
    waiting for a person, then the daily cleanup -- then `EXPIRY_INTERVAL_SECONDS` asleep, until the process exits."""
    while True:
        end_expired_round()
        workbench_round()
        person_notice_round()
        retention_round()
        sleep(EXPIRY_INTERVAL_SECONDS)


def start_expiry_loop() -> threading.Thread | None:
    """Start the background loop on a daemon thread, unless there is no database or it already runs."""
    global _expiry_thread
    if not settings.mysql_url:
        logger.info("lapsed takeovers are not ended in the background: MYSQL_URL is empty")
        return None
    if _expiry_thread is not None and _expiry_thread.is_alive():
        return _expiry_thread
    _expiry_thread = threading.Thread(target=run_expiry_forever, name="handover-expiry", daemon=True)
    _expiry_thread.start()
    return _expiry_thread
