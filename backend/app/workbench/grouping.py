"""Setting a round's group: the model's answer, the menu's, or the time running out (CHAT-TASK-055).

DESIGN_WORKBENCH.md 0.4 section 7.1, 6.3's 定组, D-13, D-27 and the rest of
W-08. CHAT-TASK-051's `inbound.request` commits a round that waits for its
group (`grouping_due_at` set); this goes on from there, for W-11 and W-09 to
call:

- `judge_first`: the first judgement. The tenant's categories not deleted are
  read, the model is asked (CHAT-TASK-054's `classify.classify`, or the
  caller's stand-in) outside any transaction, and then the result is written
  in a transaction of its own. A category judged goes to its group
  (`group_set`, `category`, with `category_id`). Cannot tell: the menu --
  `grouping_due_at` written again as the moment plus the menu wait the
  settings have then, the categories' ids in the menu's order in
  `menu_options`, a `menu_sent` record -- and the result carries the menu's
  rows for the caller to send after the commit. The rows are the categories
  read again in that transaction. A category judged and deleted while the
  model was asked counts as cannot tell; with every category deleted by then
  the round goes to the default group. A round whose menu is out already
  (`menu_options` not empty) is void: one menu a round. A round past its
  grouping time that the loop has not handled yet takes the category judged,
  and without one goes to the default group, with no menu.
- `answer_menu`: the customer's next message once the menu is out. First,
  without the model (`recognise`): a row of the list tapped, the whole
  message a number that is a row of the menu sent, or the whole message the
  name of a category not deleted goes to that category's group, `menu_choice`.
  Anything else, or a category deleted since, is judged once more from this
  message alone (a deleted row tapped: from that row's title) -- `category` --
  and still cannot tell, or a category deleted meanwhile, is the default
  group, `default_group`. No second menu.
- `group_when_due`: for the loop. Checked again under the lock: still waiting
  for its group with `grouping_due_at` not after the moment. The default
  group, `menu_timeout` when the menu was out and `default_group` when it was
  not (the process stopped while the model was asked); its `group_set` alone
  is `timeout`.

`menu_options` not empty is the menu out. 6.3 commits it before the menu is
sent, so a message after the commit but before the menu arrives, or after a
menu that failed to send, is answered as `answer_menu` answers it (not
recognised, judged once more, never stuck), and the time running out is
`menu_timeout` too: accepted, on purpose.

Each sets the group and then chooses (`assignment.assign`) in the same
transaction, with CHAT-TASK-049's locks in their order (`operations.lock`);
the records here are `auto` but the one above, and choosing writes its own.
The default group wanted and missing is `DefaultGroupMissing`, with nothing
changed, as CHAT-TASK-051 has it.

No model is called inside a transaction. When the result is written and the
row is no longer waiting for its group, or its `round_no` changed, or its
channel no longer assigns, the result is void: nothing changed, and the
result says how the conversation stands now (`situation`) for the caller to
deal with the message in hand (7.1 step 6). Two messages answering the menu
at once: the first to get the lock sets the group and the second is void. A
message while the menu is not out yet is not this module's: the caller only
records it -- here it is void, `JUDGING`.

The menu's rows are titled with the categories' names; each row's id is
`MENU_ROW_PREFIX` and the category's id, and `category_of_row` reads it back,
so a tap on the menu is told apart from the other lists' rows (`sku:`, the
demos' ids). A tenant has at most ten categories (D-13); past ten, the first
ten in order are used and a line is logged.

Sending, what the customer is told, and dispatching a tap in the webhook are
the caller's (W-11); the loop itself is W-09's. The caller gives the moment
and a clock (`time.monotonic`, say); the clock only measures how long the
model took, which is added to the moment. No other clock is read here.
Moments are naive datetimes in the container's local time, cut to the
millisecond as DATETIME(3) keeps them. Neither errors nor log lines quote
what the customer said or their number.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.workbench import assignment, classify, inbound, operations, rounds

logger = logging.getLogger(__name__)

EVENT = operations.EVENT

# D-13: a WhatsApp list has ten rows at most.
MAX_CATEGORIES = 10
# A menu row's id: this, then the category's id.
MENU_ROW_PREFIX = "wb-category:"

# assignment_event.kind, those written here.
MENU_SENT = "menu_sent"
GROUP_SET = rounds.GROUP_SET
# assignment_event.reason of a `group_set`.
CATEGORY = "category"
MENU_CHOICE = "menu_choice"
MENU_TIMEOUT = "menu_timeout"
DEFAULT_GROUP = rounds.DEFAULT_GROUP

# What came of it.
ASSIGNED = "assigned"  # the group set, and a colleague chosen
QUEUED = "queued"  # the group set, and in its queue
MENU = "menu"  # `judge_first`: cannot tell, the menu to send
VOID = "void"  # nothing changed: the row is no longer what the result was for
NOT_DUE = "not_due"  # `group_when_due`: not waiting for its group, or not yet due; nothing changed
OUTCOMES = (ASSIGNED, QUEUED, MENU, VOID, NOT_DUE)

# How the conversation stands, for the caller to deal with the message in hand (6.1, 7.4).
NOT_FOUND = "not_found"  # not the tenant's
NOT_ASSIGNING = operations.NOT_ASSIGNING  # the channel does not assign, or a round from before it did
NO_ROUND = "no_round"  # with the AI, or its round over
JUDGING = "judging"  # waiting for its group, the menu not out: the message is only recorded
MENU_OUT = "menu_out"  # waiting for its group, the menu out: the message is `answer_menu`'s
IN_QUEUE = QUEUED
WITH_COLLEAGUE = ASSIGNED
HELD = "held"  # a round going on, with no one, not queued, not waiting
SITUATIONS = (NOT_FOUND, NOT_ASSIGNING, NO_ROUND, JUDGING, MENU_OUT, IN_QUEUE, WITH_COLLEAGUE, HELD)

_CONVERSATION_PLACE = sa.text("SELECT tenant_id, channel_id FROM customer_conversation WHERE id = :id")
_LOCK_CONVERSATION = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
_CATEGORY_QUERY = (
    "SELECT id, name, description, group_id FROM conversation_category"
    " WHERE tenant_id = :tenant_id AND deleted_at IS NULL ORDER BY position, id"
)
# Before the model: a plain read, on a connection closed before it is asked.
_CATEGORIES = sa.text(_CATEGORY_QUERY)
# In the transaction: a locking read, the latest committed, not the snapshot.
_SHARE_CATEGORIES = sa.text(_CATEGORY_QUERY + " FOR SHARE")
# `updated_at` only moves later: a later moment a message left is kept.
_SET_GROUP = sa.text(
    "UPDATE customer_conversation SET group_id = :group_id, updated_at = GREATEST(updated_at, :now) WHERE id = :id"
)
_SEND_MENU = sa.text(
    "UPDATE customer_conversation SET grouping_due_at = :due, menu_options = :options,"
    " updated_at = GREATEST(updated_at, :now) WHERE id = :id"
)
_DIGITS = re.compile(r"[0-9]+")
# More digits than this, with the leading zeros gone, is past any menu.
_MAX_DIGITS = 9


class GroupingUnavailable(RuntimeError):
    """The database could not do it; nothing was changed.

    The message names what was being done, the error's type and MySQL's
    number, and never the customer, what they said, or MySQL's own words.
    """


class DefaultGroupMissing(inbound.DefaultGroupMissing):
    """The round was to go to the default group and the tenant has none: nothing was written."""

    def __init__(self, tenant_id: int) -> None:
        RuntimeError.__init__(self, f"the tenant {tenant_id} has no default group; no group was set")
        self.tenant_id = tenant_id


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _whole(value: object, name: str, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"{name} must be a whole number of at least {least}")
    return value


def _text(value: object, name: str) -> str | None:
    """`value` unchanged, when None or text. The message never quotes it."""
    if value is not None and not isinstance(value, str):
        raise TypeError(f"{name} must be None or text")
    return value


# -- the menu, without a database ----------------------------------------------------------


class Category(NamedTuple):
    """A category not deleted, as the menu and the model see it, and the group it goes to."""

    id: int
    name: str
    description: str | None
    group_id: int


class MenuRow(NamedTuple):
    """One row of the menu: its id in the list, its title (the category's name), the category."""

    id: str
    title: str
    category_id: int


def menu_row_id(category_id: int) -> str:
    """The id of the menu's row for the category."""
    return f"{MENU_ROW_PREFIX}{_whole(category_id, 'the category id', 1)}"


def category_of_row(row_id: object) -> int | None:
    """The category a tapped row's id names, or None when it is not a row of this menu."""
    if not isinstance(row_id, str) or not row_id.startswith(MENU_ROW_PREFIX):
        return None
    number = row_id[len(MENU_ROW_PREFIX):]
    if not _DIGITS.fullmatch(number) or number.startswith("0") or len(number) > 20:
        return None
    return int(number)


def capped(categories: Sequence[Category], tenant_id: int | None = None) -> tuple[Category, ...]:
    """The first `MAX_CATEGORIES` of `categories`, in their order; past that a line is logged."""
    if len(categories) > MAX_CATEGORIES:
        logger.warning(
            "tenant %s has %s categories not deleted; the menu and the model have the first %s",
            tenant_id,
            len(categories),
            MAX_CATEGORIES,
        )
    return tuple(categories[:MAX_CATEGORIES])


def menu_rows(categories: Sequence[Category]) -> tuple[MenuRow, ...]:
    """The menu's rows, in the order given (`position`, then id): what `menu_options` keeps, row by row."""
    return tuple(MenuRow(menu_row_id(category.id), category.name, category.id) for category in categories)


def halfwidth(text: str) -> str:
    """Full-width ASCII forms and the ideographic space as their half-width selves; the rest unchanged."""
    return "".join(
        chr(ord(char) - 0xFEE0) if 0xFF01 <= ord(char) <= 0xFF5E else " " if char == "　" else char
        for char in text
    )


def menu_number(text: object) -> int | None:
    """The number the whole message is -- spaces either side off, full width made half -- or None.

    Only 0 to 9 count; leading zeros are dropped. A number of more digits
    than any menu could reach is None too.
    """
    if not isinstance(text, str):
        return None
    digits = halfwidth(text.strip()).strip()
    if not _DIGITS.fullmatch(digits):
        return None
    significant = digits.lstrip("0")
    if len(significant) > _MAX_DIGITS:
        return None
    return int(significant or "0")


def recognise(
    menu: Sequence[int], categories: Sequence[Category], *, text: str | None = None, row_id: str | None = None
) -> int | None:
    """The category the answer to the menu names, without the model, or None (7.1 step 4).

    `menu`: `menu_options`, the categories' ids as the rows were sent.
    `categories`: the tenant's not deleted now, in order (`position`, then
    id). A row tapped (`row_id`) counts when its category is not deleted,
    in the menu sent or not. Otherwise the text: a number that is a row of
    the menu, from 1, whose category is not deleted; else the name of a
    category not deleted, spaces either side off and case aside, the first
    in order when two share it.
    """
    live = {category.id for category in categories}
    if row_id is not None:
        chosen = category_of_row(row_id)
        return chosen if chosen in live else None
    if not isinstance(text, str):
        return None
    number = menu_number(text)
    if number is not None and 1 <= number <= len(menu) and menu[number - 1] in live:
        return menu[number - 1]
    wanted = text.strip().casefold()
    if not wanted:
        return None
    for category in categories:
        if category.name.strip().casefold() == wanted:
            return category.id
    return None


def situation(row: Mapping[str, Any] | None, assigns: bool, now: datetime) -> str:
    """How the conversation stands at `now`, for the caller to deal with the message in hand (6.1)."""
    if row is None:
        return NOT_FOUND
    if not assigns:
        return NOT_ASSIGNING
    rules_row = operations.rules_row(row)
    if not rounds.in_progress(rules_row, now):
        return NO_ROUND
    if rules_row.round_origin is None:
        return NOT_ASSIGNING
    if rules_row.grouping_due_at is not None:
        return MENU_OUT if rules_row.menu_options else JUDGING
    if rules_row.queued_at is not None:
        return IN_QUEUE
    if rules_row.assignee_id is not None:
        return WITH_COLLEAGUE
    return HELD


# -- the result ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    """What setting the group came to.

    `outcome`: one of `OUTCOMES`; `situation`: one of `SITUATIONS`, the
    conversation's as it stands now. `before` and `after`: the row as locked
    and as committed, the same when nothing changed, None when it is not the
    tenant's; left out of the repr. `group_id`, `category_id` and `reason`:
    the `group_set` written. `menu`: the rows to send, with `MENU`.
    `selection`: what choosing did.
    """

    outcome: str
    situation: str
    conversation_id: int
    round_no: int | None = None
    before: dict[str, Any] | None = field(default=None, repr=False)
    after: dict[str, Any] | None = field(default=None, repr=False)
    group_id: int | None = None
    category_id: int | None = None
    reason: str | None = None
    assignee_id: int | None = None
    queued_group_id: int | None = None
    selection: assignment.Selection | None = None
    menu: tuple[MenuRow, ...] = ()

    @property
    def changed(self) -> bool:
        return self.outcome in (ASSIGNED, QUEUED, MENU)


# -- the transaction -----------------------------------------------------------------------


@dataclass(frozen=True)
class _Held:
    """What setting the group stands on, all locked: the tenant's settings, the switch, the row."""

    connection: Connection
    tenant_id: int
    settings: Mapping[str, Any]
    assigns: bool
    before: dict[str, Any]


@dataclass(frozen=True)
class _Unrecognised:
    """The answer to the menu names no category: judge it, against these."""

    categories: tuple[Category, ...]


def _run(engine: Engine, what: str, work: Callable[[Connection], Any]) -> Any:
    try:
        return operations.transaction(engine, work)
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise GroupingUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})") from None


def _categories(connection: Connection, statement: sa.TextClause, tenant_id: int) -> tuple[Category, ...]:
    return tuple(
        Category(row.id, row.name, row.description, row.group_id)
        for row in connection.execute(statement, {"tenant_id": tenant_id})
    )


def _read_categories(engine: Engine, tenant_id: int) -> tuple[Category, ...]:
    """The tenant's categories not deleted, before the model is asked; the connection is closed again."""
    try:
        with engine.connect() as connection:
            return _categories(connection, _CATEGORIES, tenant_id)
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise GroupingUnavailable(f"cannot read the categories ({cause}, MySQL error {_error_code(error)})") from None


def _conversation(connection: Connection, conversation_id: int) -> dict[str, Any]:
    return dict(connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().one())


def _hold(connection: Connection, tenant_id: int, conversation_id: int) -> _Held | Result:
    """The locks in their order; a `VOID` result when there is nothing of the tenant's to hold."""
    place = connection.execute(_CONVERSATION_PLACE, {"id": conversation_id}).first()
    if place is None or place.tenant_id != tenant_id:
        return Result(VOID, NOT_FOUND, conversation_id)
    locked = operations.lock(
        connection, tenant_id=tenant_id, channel_id=place.channel_id, conversation_ids=(conversation_id,)
    )
    if locked is None:
        return Result(VOID, NOT_ASSIGNING, conversation_id)
    before = locked.conversations.get(conversation_id)
    if before is None:
        return Result(VOID, NOT_FOUND, conversation_id)
    assigns = locked.channel is not None and bool(locked.channel["assignment_enabled"])
    return _Held(connection, tenant_id, locked.settings, assigns, before)


def _result(outcome: str, held: _Held, after: dict[str, Any], now: datetime, **more) -> Result:
    queued_group = after["group_id"] if after["queued_at"] is not None else None
    return Result(
        outcome,
        situation(after, held.assigns, now),
        after["id"],
        round_no=after["round_no"],
        before=held.before,
        after=after,
        assignee_id=after["assignee_id"],
        queued_group_id=queued_group,
        **more,
    )


def _void(held: _Held, now: datetime, outcome: str = VOID) -> Result:
    return _result(outcome, held, held.before, now)


def _menu_options(row: Mapping[str, Any]) -> tuple[int, ...]:
    return operations.rules_row(row).menu_options or ()


def _waiting(held: _Held, round_no: int | None) -> bool:
    """Still the customer's round waiting for its group, on a channel that assigns; of `round_no` when given."""
    row = operations.rules_row(held.before)
    return (
        held.assigns
        and row.state != rounds.AI
        and row.round_origin == rounds.CUSTOMER
        and not row.phone_touched
        and row.assignee_id is None
        and row.queued_at is None
        and row.grouping_due_at is not None
        and (round_no is None or row.round_no == round_no)
    )


def _find(categories: Sequence[Category], category_id: int | None) -> Category | None:
    return next((category for category in categories if category.id == category_id), None)


def _default_group(held: _Held) -> int:
    group = held.settings["default_group_id"]
    if group is None:
        raise DefaultGroupMissing(held.tenant_id)
    return group


def _record(held: _Held, kind: str, at: datetime, *, actor_kind: str = rounds.AUTO, **columns) -> None:
    held.connection.execute(
        EVENT.insert().values(
            tenant_id=held.tenant_id,
            customer_conversation_id=held.before["id"],
            round_no=held.before["round_no"],
            kind=kind,
            actor_kind=actor_kind,
            created_at=at,
            **columns,
        )
    )


def _set_group(
    held: _Held,
    at: datetime,
    *,
    group_id: int,
    reason: str,
    category_id: int | None = None,
    actor_kind: str = rounds.AUTO,
) -> Result:
    """The group and its `group_set`, then choosing, in the same transaction (6.3 定组, 选人)."""
    conversation_id = held.before["id"]
    held.connection.execute(_SET_GROUP, {"id": conversation_id, "group_id": group_id, "now": at})
    _record(held, GROUP_SET, at, actor_kind=actor_kind, to_group_id=group_id, reason=reason, category_id=category_id)
    selection = assignment.assign(held.connection, conversation_id=conversation_id, now=at)
    after = _conversation(held.connection, conversation_id)
    outcome = ASSIGNED if after["assignee_id"] is not None else QUEUED
    return _result(
        outcome, held, after, at, group_id=group_id, category_id=category_id, reason=reason, selection=selection
    )


def _default(held: _Held, at: datetime, reason: str = DEFAULT_GROUP, actor_kind: str = rounds.AUTO) -> Result:
    return _set_group(held, at, group_id=_default_group(held), reason=reason, actor_kind=actor_kind)


def _send_menu(held: _Held, at: datetime, categories: Sequence[Category]) -> Result:
    """Cannot tell: the menu, waiting again by the menu wait the settings have now (6.3 定组)."""
    shown = capped(categories, held.tenant_id)
    conversation_id = held.before["id"]
    due = at + timedelta(seconds=held.settings["menu_wait_seconds"])
    options = json.dumps([category.id for category in shown])
    held.connection.execute(_SEND_MENU, {"id": conversation_id, "due": due, "options": options, "now": at})
    _record(held, MENU_SENT, at)
    after = _conversation(held.connection, conversation_id)
    return _result(MENU, held, after, at, menu=menu_rows(shown))


# -- the model, outside any transaction -----------------------------------------------------


# As `classify.classify`: the categories, the customer's messages, the reason; a category's id or None.
Judge = Callable[..., Any]
# The caller's clock, read before and after the model: seconds, or datetimes.
Clock = Callable[[], Any]


def _elapsed(clock: Clock, started: Any) -> timedelta:
    """How long since `started` by the caller's clock: seconds, or datetimes; never below nothing."""
    gone = clock() - started
    if not isinstance(gone, timedelta):
        gone = timedelta(seconds=gone)
    return max(gone, timedelta(0))


def _judge(
    judge: Judge | None,
    categories: Sequence[Category],
    messages: Sequence[str],
    reason: str | None,
    conversation_id: int,
) -> int | None:
    """The model's answer, or None for cannot tell -- a failure too, logged by its type alone."""
    if not categories:
        return None
    judge = classify.classify if judge is None else judge
    offered = [classify.Category(category.id, category.name, category.description or "") for category in categories]
    try:
        answer = judge(offered, list(messages), reason)
    except Exception as error:  # cannot tell; setting the group is never held up by the model
        logger.warning(
            "judging the category of conversation %s failed (%s); taken as cannot tell",
            conversation_id,
            type(error).__name__,
        )
        return None
    if isinstance(answer, bool) or not isinstance(answer, int):
        return None
    return answer


def _messages(messages: object) -> tuple[str, ...]:
    if isinstance(messages, (str, bytes)) or not isinstance(messages, Sequence):
        raise TypeError("the customer's messages must be a sequence of texts")
    if not all(isinstance(message, str) for message in messages):
        raise TypeError("each of the customer's messages must be text")
    return tuple(messages)


def _clock(clock: object) -> Clock:
    if not callable(clock):
        raise TypeError("the clock must be a function that gives the time")
    return clock


# -- the three ------------------------------------------------------------------------------


def judge_first(
    engine: Engine,
    *,
    tenant_id: int,
    conversation_id: int,
    round_no: int,
    messages: Sequence[str],
    reason: str | None = None,
    now: datetime,
    clock: Clock,
    judge: Judge | None = None,
) -> Result:
    """The first judgement of the round `inbound.request` began (7.1 steps 1 to 4, 6.3 定组).

    `messages`: the customer's latest, oldest first; `reason`: the handover
    tool's. `now`: the moment the call began; the model's time, by `clock`,
    is added to it for the moment the result is written. `judge`: the model,
    `classify.classify` unless given.

    `ASSIGNED` or `QUEUED`: the group set and chosen for. `MENU`: cannot
    tell, the menu's rows in `menu` for the caller to send. `VOID`: nothing
    changed, `situation` how it stands.
    """
    now = _moment(now)
    _whole(tenant_id, "the tenant id", 1)
    _whole(conversation_id, "the conversation id", 1)
    _whole(round_no, "the round number", 1)
    messages = _messages(messages)
    reason = _text(reason, "the reason")
    clock = _clock(clock)

    shown = capped(_read_categories(engine, tenant_id), tenant_id)
    started = clock()
    judged = _judge(judge, shown, messages, reason, conversation_id)
    at = _moment(now + _elapsed(clock, started))

    def work(connection: Connection) -> Result:
        held = _hold(connection, tenant_id, conversation_id)
        if isinstance(held, Result):
            return held
        if not _waiting(held, round_no) or _menu_options(held.before):
            return _void(held, at)
        categories = _categories(connection, _SHARE_CATEGORIES, tenant_id)
        if not categories:
            return _default(held, at)
        chosen = _find(categories, judged)
        if chosen is not None:
            return _set_group(held, at, group_id=chosen.group_id, reason=CATEGORY, category_id=chosen.id)
        if held.before["grouping_due_at"] <= at:
            return _default(held, at)
        return _send_menu(held, at, categories)

    return _run(engine, "set the group", work)


def answer_menu(
    engine: Engine,
    *,
    tenant_id: int,
    conversation_id: int,
    round_no: int,
    now: datetime,
    clock: Clock,
    text: str | None = None,
    row_id: str | None = None,
    row_title: str | None = None,
    judge: Judge | None = None,
) -> Result:
    """The customer's next message once the menu is out (7.1 step 4, 6.3 定组).

    `text`: what they wrote, None for a message with none; or `row_id` and
    `row_title`, a row of a list they tapped. Recognised without the model,
    `menu_choice`; not, judged once from this message alone -- the row's
    title for a tapped row -- `category`, else the default group,
    `default_group`. `now` and `clock` as for `judge_first`.

    `ASSIGNED` or `QUEUED`: the group set and chosen for. `VOID`: nothing
    changed, `situation` how it stands -- `JUDGING` when the menu is not out
    yet, the message the caller's to record.
    """
    now = _moment(now)
    _whole(tenant_id, "the tenant id", 1)
    _whole(conversation_id, "the conversation id", 1)
    _whole(round_no, "the round number", 1)
    text = _text(text, "the message")
    row_id = _text(row_id, "the row's id")
    row_title = _text(row_title, "the row's title")
    if row_id is not None and text is not None:
        raise ValueError("a message is either text or a row tapped, not both")
    clock = _clock(clock)

    def recognise_work(connection: Connection) -> Result | _Unrecognised:
        held = _hold(connection, tenant_id, conversation_id)
        if isinstance(held, Result):
            return held
        menu = _menu_options(held.before)
        if not _waiting(held, round_no) or not menu:
            return _void(held, now)
        categories = _categories(connection, _SHARE_CATEGORIES, tenant_id)
        chosen = _find(categories, recognise(menu, categories, text=text, row_id=row_id))
        if chosen is not None:
            return _set_group(held, now, group_id=chosen.group_id, reason=MENU_CHOICE, category_id=chosen.id)
        return _Unrecognised(categories)

    first = _run(engine, "set the group from the menu", recognise_work)
    if isinstance(first, Result):
        return first

    said = row_title if row_id is not None else text
    shown = capped(first.categories, tenant_id)
    started = clock()
    judged = _judge(judge, shown, [said] if said else [], None, conversation_id)
    at = _moment(now + _elapsed(clock, started))

    def judged_work(connection: Connection) -> Result:
        held = _hold(connection, tenant_id, conversation_id)
        if isinstance(held, Result):
            return held
        if not _waiting(held, round_no) or not _menu_options(held.before):
            return _void(held, at)
        chosen = _find(_categories(connection, _SHARE_CATEGORIES, tenant_id), judged)
        if chosen is not None:
            return _set_group(held, at, group_id=chosen.group_id, reason=CATEGORY, category_id=chosen.id)
        return _default(held, at)

    return _run(engine, "set the group from the menu", judged_work)


def group_when_due(engine: Engine, *, tenant_id: int, conversation_id: int, now: datetime) -> Result:
    """The default group for a round whose grouping time is up (7.1 step 5, 7.3 定组到时), for the loop.

    `ASSIGNED` or `QUEUED`: `menu_timeout` with the menu out, `default_group`
    without; `actor_kind` `timeout`. `NOT_DUE`: not waiting for its group,
    or not yet due, and nothing changed -- a second call after the first.
    """
    now = _moment(now)
    _whole(tenant_id, "the tenant id", 1)
    _whole(conversation_id, "the conversation id", 1)

    def work(connection: Connection) -> Result:
        held = _hold(connection, tenant_id, conversation_id)
        if isinstance(held, Result):
            return Result(NOT_DUE, held.situation, conversation_id)
        if not _waiting(held, None) or held.before["grouping_due_at"] > now:
            return _void(held, now, NOT_DUE)
        reason = MENU_TIMEOUT if _menu_options(held.before) else DEFAULT_GROUP
        return _default(held, now, reason, rounds.TIMEOUT)

    return _run(engine, "set the default group on time", work)
