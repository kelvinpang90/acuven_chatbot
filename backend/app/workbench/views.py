"""What the workbench reads of its conversations: the list, one conversation, its templates (CHAT-TASK-076).

DESIGN_WORKBENCH.md 0.5 section 8, D-9 and D-29 to D-31, and the first half of
W-12. Plain, synchronous functions, each given who is looking (a
`Viewer`: tenant, account, role) and the moment, each answering with
dataclasses; the endpoints are CHAT-TASK-078's, the changes, the team, the
notices and presence CHAT-TASK-077's.

Who sees a conversation is one condition, `visible`, which every read here
and CHAT-TASK-077's go through: the conversation is the viewer's tenant's, on
a WhatsApp channel of that tenant whose handover -- the channel's own, else the
tenant's default -- is the workbench (D-9). A disabled channel is still seen.
A conversation not seen and one not there are answered alike, as None. On a
channel linked to the CRM (DESIGN_CRM_LINK.md L-4, 6.3) it is narrowed, in
`visible` alone: a supervisor sees all of it, a colleague only those whose
`crm_owner_ref` is the `crm_user_ref` of their account, byte for byte, an
empty one on either side matching nothing. The role and the reference are
read from the account's row as it is now, not the viewer's, so a change of
role shows at once. The channels and groups the list is filtered by are not
narrowed.

A conversation's summary, the same in the list, the detail and the changes:
no message's text, but whether it is handled as assigned now -- the channel
assigns and `operations.unassigned_round` says no (D-23), the very test the
operations make -- for the page to choose its buttons by. CHAT-TASK-077's
changes read it the same way, by `SUMMARY_SELECT` and `summary`, and check
who is looking by `check_viewer`.

The list (`conversations`): mine, the queue (of one group, if given), asking
for a person (`requested`), taken over (`human`), or all, each of one channel
if given; a group or channel not there or another tenant's leaves it empty.
The queue runs from the round begun earliest, then by id; the rest from the
latest message, `updated_at` standing in where there is none, then by id from
the largest. Fifty a page, and an opaque marker for the next; a marker this
did not give is a ValueError. Something changing between pages can repeat or
skip a conversation: the page drops repeats by id and the changes fill the
gaps, as accepted. With it: the moment read at (the moment given, taken before
the reads), and the tenant's channels and groups not deleted, to filter by.

One conversation (`conversation`): its summary and fifty of its messages, from
`chat_messages` rows of its channel and customer with channel `whatsapp` (the
web demo files its turns under the number typed in, and stays out), newest
fifty first and given oldest first; `before` pages back from a message's id.
The first page also has the latest hundred assignment records, given oldest
first, every colleague, group and category by id and name, disabled or
deleted ones too; when the 24-hour window closes (`last_customer_message_at`
plus 24 hours, None when that is empty; whether it has closed is the
caller's); and the viewer's own replies not sent (D-31): `pending`, `failed`
or `unknown`, written in the last 24 hours, oldest first. Another's are never
given, to a supervisor neither. A page further back has none of the three.

Each message has its original (`media`, CHAT-TASK-148, DESIGN_FULL_RECORD.md
4.2), None when it has none: its kind, the customer's file name, its size, its
status and whether the page shows or plays it in place (`inline`): stored, and
of a type of `message_media.RECOGNISED_TYPES` its kind is shown as -- an image
or a sticker an `image/` one, an audio an `audio/` one, a video `video/mp4`, a
document never. MEDIA_STORE_ENABLED is not looked at: what was stored is seen
when it is off. Neither the storage name, Meta's id, the type recognised nor
the attempts are given.

One original (`media`): the stored original of a message of a conversation
`viewer` sees, the message read on the same condition as the detail's; None
when the conversation is not seen, the message is not of it, it has no
original or its original is not `stored`, all alike. Where its file is, is
`message_media.path_of`'s, the caller's.

The templates (`templates`, D-29): the conversation's channel's, for
`agent_reply`, active, by name and language.

Its summary alone (`one`, CHAT-TASK-081): what a reply or a template sent
reads first, to see the conversation as the list does, and again after, to
answer who has it now.

Each function takes the runtime engine of app.tenancy.db itself and reads in
one transaction, plainly: no lock and no write, all of it the same snapshot.
Not through the audit log's reads, which answer an error with an empty list
that would read as no messages. Any database error, no usable database
configured included, is raised as `ViewsUnavailable`, naming only what was
being done, the error's type and MySQL's number; this module logs nothing, and
no customer's number, message text or idempotency key is in an error or a
result's repr. Moments are naive datetimes in the container's local time, as
the database keeps them; putting a timezone on them is the endpoints'.
"""
from __future__ import annotations

import base64
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.services import message_media
from app.tenancy import db as tenancy_db
from app.workbench import operations, rounds

T = TypeVar("T")

# The list's filters.
MINE = "mine"
QUEUE = "queue"
REQUESTED = "requested"
HUMAN = "human"
ALL = "all"
FILTERS = (MINE, QUEUE, REQUESTED, HUMAN, ALL)

PAGE_SIZE = 50
MESSAGE_PAGE_SIZE = 50
EVENT_LIMIT = 100
# The 24-hour window (D-30), and how far back one's replies not sent are given (D-31).
WINDOW = timedelta(hours=24)
UNSENT_FOR = timedelta(hours=24)
UNSENT_STATUSES = ("pending", "failed", "unknown")

# What the workbench shows (D-9, D-24): WhatsApp channels handed over to it.
CHANNEL_KIND = "whatsapp"
HANDOVER = "workbench"
# chat_messages.channel of a WhatsApp turn; the web demo's is `web`.
MESSAGE_CHANNEL = "whatsapp"
TEMPLATE_PURPOSE = "agent_reply"
TEMPLATE_ACTIVE = "active"

_BAD_MARKER = "the page marker is not one the list gave"
# Far longer than any marker given: a filter, a moment and an id.
_MARKER_CHARS = 200


class ViewsUnavailable(RuntimeError):
    """The database could not be read; nothing was answered.

    The message names what was being done, the error's type and MySQL's
    number, and never a customer's number, a text, a key or MySQL's own words.
    """


@dataclass(frozen=True)
class Viewer:
    """Who is looking: the tenant and account of the session, and its role."""

    tenant_id: int
    account_id: int
    role: str


# -- who sees what --------------------------------------------------------------------

# The tables `visible` reads, by the names it reads them under.
FROM_VISIBLE = (
    " FROM customer_conversation c"
    " JOIN channel ch ON ch.id = c.channel_id"
    " JOIN tenant t ON t.id = ch.tenant_id"
)


def _visible_channel(viewer: Viewer) -> tuple[str, dict[str, Any]]:
    """Of `visible`, the channel's half: the tenant's, WhatsApp, handed over to the workbench."""
    return (
        "ch.tenant_id = :visible_tenant_id AND ch.kind = :visible_kind"
        " AND COALESCE(ch.handover, t.default_handover) = :visible_handover",
        {"visible_tenant_id": viewer.tenant_id, "visible_kind": CHANNEL_KIND, "visible_handover": HANDOVER},
    )


# Of `visible`, the CRM's half (DESIGN_CRM_LINK.md L-4, 6.3): the channel not linked, or the viewer's account,
# as its row is now, a supervisor or the conversation's owner. A NULL on either side is no match.
_VISIBLE_OWNER = (
    "(NOT ch.crm_linked OR EXISTS (SELECT 1 FROM workbench_account va"
    " WHERE va.id = :visible_account_id AND va.tenant_id = :visible_tenant_id"
    " AND (va.role = :visible_supervisor OR va.crm_user_ref = c.crm_owner_ref)))"
)


def visible(viewer: Viewer) -> tuple[str, dict[str, Any]]:
    """The one condition on which conversations `viewer` sees, over `FROM_VISIBLE`'s `c`, `ch` and `t`.

    The SQL to put in a WHERE and the values it binds. The conversation is
    the viewer's tenant's, and its channel one `_visible_channel` lets
    through; the channel's status is not looked at. On a channel linked to
    the CRM, the viewer's account row says: a supervisor sees all, a
    colleague those whose `crm_owner_ref` is their `crm_user_ref`
    (`operations.in_reach` is the same rule).
    """
    channel, params = _visible_channel(viewer)
    params = {**params, "visible_account_id": viewer.account_id, "visible_supervisor": rounds.SUPERVISOR}
    return f"c.tenant_id = :visible_tenant_id AND {channel} AND {_VISIBLE_OWNER}", params


# -- what is answered ---------------------------------------------------------------------


@dataclass(frozen=True)
class Named:
    """A colleague, group or category: its id and its name (a colleague's, the username)."""

    id: int
    name: str | None


@dataclass(frozen=True)
class Summary:
    """A conversation as the list, the detail and the changes show it.

    `waiting_for_group`: the round has no group yet (`grouping_due_at` set).
    `reply_due_at`: when it is taken back if not first replied to.
    `assigning`: the channel assigns and the round is no unassigned one (D-23).
    """

    id: int
    channel_id: int
    customer_ref: str = field(repr=False)
    state: str
    via: str | None
    since: datetime | None
    hold: bool
    last_message_at: datetime | None
    updated_at: datetime
    assignee: Named | None
    assigned_at: datetime | None
    group: Named | None
    waiting_for_group: bool
    queued_at: datetime | None
    reply_due_at: datetime | None
    phone_touched: bool
    assigning: bool


@dataclass(frozen=True)
class ChannelChoice:
    """A channel the tenant's list can be filtered by."""

    id: int
    display_number: str
    assignment_enabled: bool


@dataclass(frozen=True)
class ConversationList:
    """A page of the list. `next_page`: the marker for the next, None on the last."""

    read_at: datetime
    conversations: tuple[Summary, ...]
    next_page: str | None
    channels: tuple[ChannelChoice, ...]
    groups: tuple[Named, ...]


@dataclass(frozen=True)
class MessageMedia:
    """A message's original as the page shows it. `filename`: the customer's, None when none was sent."""

    kind: str
    filename: str | None = field(repr=False)
    bytes: int | None
    status: str
    inline: bool


@dataclass(frozen=True)
class Message:
    """One message. `agent`: the colleague who sent it from the workbench, else None; `media`: its original."""

    id: int
    role: str
    body: str = field(repr=False)
    source: str
    created_at: datetime
    agent: Named | None
    media: MessageMedia | None = None


@dataclass(frozen=True)
class StoredMedia:
    """A stored original, for the endpoint that gives it. `id`: its `message_media` row's; `mime_type`: as recognised."""

    id: int
    message_id: int
    channel_id: int
    kind: str
    filename: str | None = field(repr=False)
    mime_type: str
    storage_name: str = field(repr=False)
    inline: bool


@dataclass(frozen=True)
class Event:
    """One assignment record (section 5.9)."""

    id: int
    round_no: int
    kind: str
    from_account: Named | None
    to_account: Named | None
    from_group: Named | None
    to_group: Named | None
    actor_kind: str
    actor_account: Named | None
    reason: str | None
    category: Named | None
    created_at: datetime


@dataclass(frozen=True)
class UnsentReply:
    """One of the viewer's own replies not sent (D-31)."""

    id: int
    idempotency_key: str = field(repr=False)
    body: str | None = field(repr=False)
    status: str
    created_at: datetime


@dataclass(frozen=True)
class ConversationDetail:
    """One conversation, and a page of its messages, given oldest first.

    `has_older`: there are messages before the first given. `events`,
    `window_closes_at` and `unsent` are the first page's: on a page further
    back `events` and `unsent` are None, and so is `window_closes_at`.
    """

    summary: Summary
    messages: tuple[Message, ...]
    has_older: bool
    events: tuple[Event, ...] | None
    window_closes_at: datetime | None
    unsent: tuple[UnsentReply, ...] | None

    @property
    def first_page(self) -> bool:
        return self.events is not None


@dataclass(frozen=True)
class Template:
    """A template a colleague may send in the conversation (D-29)."""

    id: int
    name: str
    language: str
    body: str = field(repr=False)
    slot_count: int


# -- reading --------------------------------------------------------------------------


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _id(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int")
    return value


def check_viewer(viewer: object) -> Viewer:
    if not isinstance(viewer, Viewer):
        raise TypeError("the viewer must be a Viewer")
    _id(viewer.tenant_id, "the viewer's tenant")
    _id(viewer.account_id, "the viewer's account")
    if viewer.role not in rounds.ROLES:
        raise ValueError(f"the viewer's role must be one of {', '.join(rounds.ROLES)}")
    return viewer


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _read(what: str, work: Callable[[Connection], T]) -> T:
    """`work` in one transaction of plain reads; any database error as ViewsUnavailable."""
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            with connection.begin():
                return work(connection)
    except tenancy_db.InstanceError:
        raise ViewsUnavailable(f"cannot {what} (InstanceError, MySQL error None)") from None
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise ViewsUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})") from None


def _named(id_: int | None, name: str | None) -> Named | None:
    return None if id_ is None else Named(id_, name)


SUMMARY_SELECT = (
    "SELECT c.*, ch.assignment_enabled AS channel_assigns, a.username AS assignee_username,"
    " g.name AS group_name, COALESCE(c.last_message_at, c.updated_at) AS sort_at"
    + FROM_VISIBLE
    + " LEFT JOIN workbench_account a ON a.id = c.assignee_id"
    " LEFT JOIN agent_group g ON g.id = c.group_id"
)


def summary(row: Mapping[str, Any], now: datetime) -> Summary:
    assigning = bool(row["channel_assigns"]) and not operations.unassigned_round(operations.rules_row(row), now)
    return Summary(
        id=row["id"],
        channel_id=row["channel_id"],
        customer_ref=row["customer_ref"],
        state=row["state"],
        via=row["via"],
        since=row["since"],
        hold=bool(row["hold"]),
        last_message_at=row["last_message_at"],
        updated_at=row["updated_at"],
        assignee=_named(row["assignee_id"], row["assignee_username"]),
        assigned_at=row["assigned_at"],
        group=_named(row["group_id"], row["group_name"]),
        waiting_for_group=row["grouping_due_at"] is not None,
        queued_at=row["queued_at"],
        reply_due_at=row["reply_due_at"],
        phone_touched=bool(row["phone_touched"]),
        assigning=assigning,
    )


def _one(connection: Connection, viewer: Viewer, conversation_id: int) -> Mapping[str, Any] | None:
    """The conversation's row with its summary's columns, or None when the viewer does not see it."""
    where, params = visible(viewer)
    statement = sa.text(f"{SUMMARY_SELECT} WHERE {where} AND c.id = :conversation_id")
    return connection.execute(statement, {**params, "conversation_id": conversation_id}).mappings().first()


# -- the list -----------------------------------------------------------------------------


def _marker(show: str, at: datetime, id_: int) -> str:
    text = json.dumps([show, at.isoformat(timespec="milliseconds"), id_], separators=(",", ":"))
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _read_marker(marker: object, show: str) -> tuple[datetime, int]:
    """The moment and id a marker of the filter `show` carries on from; ValueError for any other."""
    if not isinstance(marker, str) or not marker or len(marker) > _MARKER_CHARS:
        raise ValueError(_BAD_MARKER)
    try:
        text = base64.urlsafe_b64decode(marker + "=" * (-len(marker) % 4)).decode("utf-8")
        kind, at, id_ = json.loads(text)
        moment = datetime.fromisoformat(at)
    except (ValueError, TypeError):  # a bad base64 or UTF-8 is a ValueError too
        raise ValueError(_BAD_MARKER) from None
    if kind != show or moment.tzinfo is not None or isinstance(id_, bool) or not isinstance(id_, int):
        raise ValueError(_BAD_MARKER)
    return moment, id_


_CHANNELS = (
    "SELECT ch.id, ch.display_number, ch.assignment_enabled FROM channel ch JOIN tenant t ON t.id = ch.tenant_id"
)
_GROUPS = sa.text(
    "SELECT id, name FROM agent_group WHERE tenant_id = :tenant_id AND deleted_at IS NULL ORDER BY name, id"
)


def conversations(
    viewer: Viewer,
    *,
    now: datetime,
    show: str = ALL,
    group_id: int | None = None,
    channel_id: int | None = None,
    page: str | None = None,
) -> ConversationList:
    """A page of the conversations `viewer` sees, filtered by `show` (one of `FILTERS`).

    `group_id` only with `QUEUE`; `channel_id` with any. `page`: the
    `next_page` of the page before, of the same filter; one that is not is a
    ValueError, before anything is read.
    """
    viewer = check_viewer(viewer)
    now = _moment(now)
    if show not in FILTERS:
        raise ValueError(f"the filter must be one of {', '.join(FILTERS)}")
    if group_id is not None:
        if show != QUEUE:
            raise ValueError("only the queue is filtered by group")
        _id(group_id, "the group")
    if channel_id is not None:
        _id(channel_id, "the channel")
    after = None if page is None else _read_marker(page, show)

    where, params = visible(viewer)
    conditions = [where]
    if show == MINE:
        conditions.append("c.assignee_id = :account_id")
        params["account_id"] = viewer.account_id
    elif show == QUEUE:
        conditions.append("c.queued_at IS NOT NULL")
        if group_id is not None:
            conditions.append("c.group_id = :group_id")
            params["group_id"] = group_id
    elif show == REQUESTED:
        conditions.append(f"c.state = '{rounds.REQUESTED}'")
    elif show == HUMAN:
        conditions.append(f"c.state = '{rounds.HUMAN}'")
    if channel_id is not None:
        conditions.append("c.channel_id = :channel_id")
        params["channel_id"] = channel_id
    if show == QUEUE:
        sort, later, order = "c.since", ">", "c.since, c.id"
    else:
        sort, later, order = "COALESCE(c.last_message_at, c.updated_at)", "<", "sort_at DESC, c.id DESC"
    if after is not None:
        conditions.append(f"({sort} {later} :after_at OR ({sort} = :after_at AND c.id {later} :after_id))")
        params["after_at"], params["after_id"] = after
    statement = sa.text(
        f"{SUMMARY_SELECT} WHERE {' AND '.join(conditions)} ORDER BY {order} LIMIT {PAGE_SIZE + 1}"
    )
    channel_where, channel_params = _visible_channel(viewer)
    channels_statement = sa.text(f"{_CHANNELS} WHERE {channel_where} ORDER BY ch.id")

    def work(connection: Connection) -> ConversationList:
        rows = connection.execute(statement, params).mappings().all()
        channels = connection.execute(channels_statement, channel_params).all()
        groups = connection.execute(_GROUPS, {"tenant_id": viewer.tenant_id}).all()
        shown = rows[:PAGE_SIZE]
        next_page = None
        if len(rows) > PAGE_SIZE:
            last = shown[-1]
            next_page = _marker(show, last["since"] if show == QUEUE else last["sort_at"], last["id"])
        return ConversationList(
            read_at=now,
            conversations=tuple(summary(row, now) for row in shown),
            next_page=next_page,
            channels=tuple(ChannelChoice(row.id, row.display_number, bool(row.assignment_enabled)) for row in channels),
            groups=tuple(Named(row.id, row.name) for row in groups),
        )

    return _read("list the conversations", work)


# -- one conversation ---------------------------------------------------------------------

# Which messages are the conversation's: of its channel and customer, from WhatsApp.
_OF_CONVERSATION = "m.channel_id = :channel_id AND m.customer_ref = :customer_ref AND m.channel = :message_channel"
_MESSAGES = (
    "SELECT m.id, m.role, m.content, m.source, m.created_at, m.agent_account_id, a.username AS agent_username,"
    " mm.kind AS media_kind, mm.filename AS media_filename, mm.bytes AS media_bytes, mm.status AS media_status,"
    " mm.mime_type AS media_type"
    " FROM chat_messages m LEFT JOIN workbench_account a ON a.id = m.agent_account_id"
    " LEFT JOIN message_media mm ON mm.chat_message_id = m.id"
    f" WHERE {_OF_CONVERSATION}"
)
_MEDIA = sa.text(
    "SELECT mm.id, mm.channel_id, mm.kind, mm.filename, mm.mime_type, mm.storage_name, mm.status"
    " FROM chat_messages m JOIN message_media mm ON mm.chat_message_id = m.id"
    f" WHERE m.id = :message_id AND {_OF_CONVERSATION} AND mm.status = :stored"
)
# The recognised types each kind is shown in place as, by their start; a document never is.
_INLINE_PREFIXES = {"image": "image/", "sticker": "image/", "audio": "audio/", "video": "video/mp4"}
_EVENTS = sa.text(
    "SELECT e.id, e.round_no, e.kind, e.actor_kind, e.reason, e.created_at,"
    " e.from_account_id, fa.username AS from_account_name, e.to_account_id, ta.username AS to_account_name,"
    " e.actor_account_id, aa.username AS actor_account_name,"
    " e.from_group_id, fg.name AS from_group_name, e.to_group_id, tg.name AS to_group_name,"
    " e.category_id, cat.name AS category_name"
    " FROM assignment_event e"
    " LEFT JOIN workbench_account fa ON fa.id = e.from_account_id"
    " LEFT JOIN workbench_account ta ON ta.id = e.to_account_id"
    " LEFT JOIN workbench_account aa ON aa.id = e.actor_account_id"
    " LEFT JOIN agent_group fg ON fg.id = e.from_group_id"
    " LEFT JOIN agent_group tg ON tg.id = e.to_group_id"
    " LEFT JOIN conversation_category cat ON cat.id = e.category_id"
    f" WHERE e.customer_conversation_id = :conversation_id ORDER BY e.id DESC LIMIT {EVENT_LIMIT}"
)
_UNSENT = sa.text(
    "SELECT id, idempotency_key, body, status, created_at FROM agent_outbound"
    " WHERE customer_conversation_id = :conversation_id AND account_id = :account_id"
    " AND status IN :statuses AND created_at > :since ORDER BY created_at, id"
).bindparams(sa.bindparam("statuses", expanding=True))


def _event(row) -> Event:
    return Event(
        id=row.id,
        round_no=row.round_no,
        kind=row.kind,
        from_account=_named(row.from_account_id, row.from_account_name),
        to_account=_named(row.to_account_id, row.to_account_name),
        from_group=_named(row.from_group_id, row.from_group_name),
        to_group=_named(row.to_group_id, row.to_group_name),
        actor_kind=row.actor_kind,
        actor_account=_named(row.actor_account_id, row.actor_account_name),
        reason=row.reason,
        category=_named(row.category_id, row.category_name),
        created_at=row.created_at,
    )


def inline(kind: str, status: str, mime_type: str | None) -> bool:
    """Whether the page shows or plays an original in place: stored, and recognised as a type its kind is shown as."""
    if status != message_media.STORED or mime_type not in message_media.RECOGNISED_TYPES:
        return False
    prefix = _INLINE_PREFIXES.get(kind)
    return prefix is not None and mime_type.startswith(prefix)


def _message_media(row) -> MessageMedia | None:
    if row.media_kind is None:
        return None
    return MessageMedia(
        kind=row.media_kind,
        filename=row.media_filename,
        bytes=row.media_bytes,
        status=row.media_status,
        inline=inline(row.media_kind, row.media_status, row.media_type),
    )


def conversation(
    viewer: Viewer, conversation_id: int, *, now: datetime, before: int | None = None
) -> ConversationDetail | None:
    """One conversation `viewer` sees, with a page of its messages; None when it is not seen or not there.

    `before`: the id of a message; the page is of those before it, and has
    no records, window or replies not sent.
    """
    viewer = check_viewer(viewer)
    now = _moment(now)
    _id(conversation_id, "the conversation")
    if before is not None:
        _id(before, "the message")
    messages_statement = sa.text(
        _MESSAGES
        + ("" if before is None else " AND m.id < :before")
        + f" ORDER BY m.id DESC LIMIT {MESSAGE_PAGE_SIZE + 1}"
    )

    def work(connection: Connection) -> ConversationDetail | None:
        row = _one(connection, viewer, conversation_id)
        if row is None:
            return None
        message_params = {
            "channel_id": row["channel_id"],
            "customer_ref": row["customer_ref"],
            "message_channel": MESSAGE_CHANNEL,
        }
        if before is not None:
            message_params["before"] = before
        found = connection.execute(messages_statement, message_params).all()
        messages = tuple(
            Message(
                id=message.id,
                role=message.role,
                body=message.content,
                source=message.source,
                created_at=message.created_at,
                agent=_named(message.agent_account_id, message.agent_username),
                media=_message_media(message),
            )
            for message in reversed(found[:MESSAGE_PAGE_SIZE])
        )
        events = window = unsent = None
        if before is None:
            records = connection.execute(_EVENTS, {"conversation_id": conversation_id}).all()
            events = tuple(_event(record) for record in reversed(records))
            last_wrote = row["last_customer_message_at"]
            window = None if last_wrote is None else last_wrote + WINDOW
            replies = connection.execute(
                _UNSENT,
                {
                    "conversation_id": conversation_id,
                    "account_id": viewer.account_id,
                    "statuses": list(UNSENT_STATUSES),
                    "since": now - UNSENT_FOR,
                },
            ).all()
            unsent = tuple(
                UnsentReply(reply.id, reply.idempotency_key, reply.body, reply.status, reply.created_at)
                for reply in replies
            )
        return ConversationDetail(
            summary=summary(row, now),
            messages=messages,
            has_older=len(found) > MESSAGE_PAGE_SIZE,
            events=events,
            window_closes_at=window,
            unsent=unsent,
        )

    return _read("read the conversation", work)


def one(viewer: Viewer, conversation_id: int, *, now: datetime) -> Summary | None:
    """The summary of one conversation `viewer` sees; None when it is not seen or not there."""
    viewer = check_viewer(viewer)
    now = _moment(now)
    _id(conversation_id, "the conversation")

    def work(connection: Connection) -> Summary | None:
        row = _one(connection, viewer, conversation_id)
        return None if row is None else summary(row, now)

    return _read("read the conversation's summary", work)


def media(viewer: Viewer, conversation_id: int, message_id: int, *, now: datetime) -> StoredMedia | None:
    """The stored original of a message of a conversation `viewer` sees; None for any other, all alike."""
    viewer = check_viewer(viewer)
    _moment(now)
    _id(conversation_id, "the conversation")
    _id(message_id, "the message")
    where, params = visible(viewer)
    place = sa.text(f"SELECT c.channel_id, c.customer_ref{FROM_VISIBLE} WHERE {where} AND c.id = :conversation_id")

    def work(connection: Connection) -> StoredMedia | None:
        seen = connection.execute(place, {**params, "conversation_id": conversation_id}).first()
        if seen is None:
            return None
        row = connection.execute(
            _MEDIA,
            {
                "message_id": message_id,
                "channel_id": seen.channel_id,
                "customer_ref": seen.customer_ref,
                "message_channel": MESSAGE_CHANNEL,
                "stored": message_media.STORED,
            },
        ).first()
        if row is None:
            return None
        return StoredMedia(
            id=row.id,
            message_id=message_id,
            channel_id=row.channel_id,
            kind=row.kind,
            filename=row.filename,
            mime_type=row.mime_type,
            storage_name=row.storage_name,
            inline=inline(row.kind, row.status, row.mime_type),
        )

    return _read("read the original", work)


# -- the templates--------------------------------------------------------------------------

_TEMPLATES = sa.text(
    "SELECT id, name, language, body, slot_count FROM channel_template"
    " WHERE channel_id = :channel_id AND purpose = :purpose AND status = :status ORDER BY name, language, id"
)


def templates(viewer: Viewer, conversation_id: int, *, now: datetime) -> tuple[Template, ...] | None:
    """The templates a colleague may send in a conversation `viewer` sees (D-29); None when it is not seen or not there."""
    viewer = check_viewer(viewer)
    _moment(now)
    _id(conversation_id, "the conversation")
    where, params = visible(viewer)
    place = sa.text(f"SELECT c.channel_id{FROM_VISIBLE} WHERE {where} AND c.id = :conversation_id")

    def work(connection: Connection) -> tuple[Template, ...] | None:
        channel_id = connection.execute(place, {**params, "conversation_id": conversation_id}).scalar()
        if channel_id is None:
            return None
        rows = connection.execute(
            _TEMPLATES, {"channel_id": channel_id, "purpose": TEMPLATE_PURPOSE, "status": TEMPLATE_ACTIVE}
        ).all()
        return tuple(Template(row.id, row.name, row.language, row.body, row.slot_count) for row in rows)

    return _read("read the templates", work)
