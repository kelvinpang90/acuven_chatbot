"""A colleague's reply in two steps, written to the database (CHAT-TASK-050).

DESIGN_WORKBENCH.md 0.4 sections 5.11, 5.12 and 6.3, D-18, D-28 and the reply
half of W-06. Sending is the caller's, between the two (W-13):

1. `record`: in one transaction, the same key on the same conversation looked
   up, the precondition checked, the conversation claimed when it is no
   one's (a supervisor's too: it is then theirs, R-9.11), and the reply kept
   as `pending` with the round it is in after that. Text and template
   messages alike; a template's text is filled in by the caller from the
   one registered.
2. `report`: what came of sending it -- sent, refused by Meta, or no answer --
   in a transaction of its own.

The same key again (5.11): `sent` is answered as sent before and not to be
sent again, whoever has the conversation now; `pending` and `unknown` are
refused with reasons of their own; `failed` may be sent again, the
precondition checked again and the text, round and `created_at` those of this
time (the loop marks a reply `unknown` by its `created_at`, W-09, and the old
one would be marked at once). A key another colleague used is refused, and
that before anything else. The key is looked up after the conversation's row
is locked, without a gap lock: the reply is inserted, and the one already
there read when the key is taken. When the precondition then does not hold
the insert is rolled back with the rest -- no `pending` is left behind, or the
key would be taken for one being sent ever after. A replier who is no account
of the tenant's inserts nothing (its foreign key would fail): the key is then
read with a locking read, refused as taken when it is, else as not found.

A reply's status (5.11, D-28): `pending` becomes `sent`, `failed` or
`unknown`; one the loop marked `unknown` becomes `sent` when it turns out it
was sent, `failed` when Meta refused it, and stays when there is still no
answer; `sent` and `failed` stay whatever is reported, and the report is
answered with them. A report whose `created_at` is not the reply's is about an
earlier time it was sent: it is ignored and logged. `failed` is written only
when Meta said no, so that time is settled and never turns into sent: sending
again with the same key sends once, and nothing of the earlier time lands on
the later.

Sent, as 6.3's 回复成功 (CHAT-TASK-048's `rounds.reply_sent`), in one
transaction: the message is written to `chat_messages` (`assistant`, source
`workbench`, `agent_account_id` who wrote it, `key_id` the customer's,
channel `whatsapp`, at the report's moment; the audit conversation and the
bot the caller's, the tenant, channel and customer the conversation's); the
reply is `sent` with `sent_at` and its text emptied; `last_message_at` moved
on. `last_message_at` and `updated_at` only move later: a later moment
written while this waited for the lock is kept. Refused or no answer: the
reply's status only, its text kept, the conversation as it is -- the claim
stays, and its timer runs on.

What is sent may be checked first (CHAT-TASK-080, DESIGN_WORKBENCH.md 0.5
section 8 「先看幂等键」): `record` is given either the text or `prepare`, a
function of the transaction's connection and the conversation's row as
locked that answers a reason to refuse or `Prepared`, the text and, for the
caller, what sending takes (a template's name, language and parameters).
It is called only when the reply is really to be sent -- a new key, or a
`failed` one sent again -- after the key is looked up and the replier and the
assignment checked (a replier who is not the holder is `not_holder`, as
before), and before anything is claimed, begun or kept; once a time, again
when a deadlock runs the whole transaction again. A key `sent`, `pending`,
`unknown` or another colleague's is answered as before without calling it.
Its refusal rolls the transaction back -- nothing claimed, no round begun, no
`pending` left, a `failed` reply as it was -- and is given as it is, with who
has the conversation now. A new reply is inserted with no text first, and
the text written in the same transaction. What sending takes is handed back
in the result as it came: never stored, never in the repr. app.workbench.
outgoing has the two checks, a text's and a template's.

No assignment record is written for a reply sent (CHAT-TASK-048): 5.9 has no
kind for it, who replied is in `chat_messages` and here, and 6.3's "every
row writes one" does not hold for it, as docs/TODO.md says.

A channel that does not assign, or a round going on with no `round_origin`
(section 8, D-23): any enabled account replies, nothing of the bottom half
and no record is written. With no round going on, `record` starts one first
with conversations/rules.py's `act` (via `workbench`, as claiming does where
the channel assigns); one going on is left. A reply sent renews it with
`act` while it is the same round. The idle time is the handover's
(settings.handover_idle_seconds). `report` tells such a round by the
conversation's row as locked, as `record` does. A round over on a channel that assigns is
claimed, not this.

On a channel linked to the CRM (DESIGN_CRM_LINK.md L-4, 6.3), `record` checks
`operations.in_reach` on the rows as locked, before the key is looked up and
before anything else: a colleague who is not the conversation's owner now is
`CONVERSATION_NOT_FOUND`, as for another tenant's, nothing inserted and
nothing said of who has it -- with a new key or one used before. A replier
who is no account of the tenant's skips it, as before. `report` does not
check it: a reply kept is sent and its outcome written whoever owns the
conversation by then.

The locks are CHAT-TASK-049's (`operations.lock`, taken by `operations.hold`,
which claiming and handing back share), and a deadlock runs the whole
transaction again (`operations.transaction`). A plain read first says
whether the channel assigns. Where it does not, the settings row is not
locked: the tenant's row (shared), the channel's (shared, its switch checked
again), the conversation's. The conversation's row first would deadlock with
the commands that change a channel, and with switching assignment off
(CHAT-TASK-053), and writing a reply or a message checks its foreign key on
the tenant's row. Either way, a switch that turned out the other way under
the lock rolls back and starts again the other way. `agent_outbound` rows
come after the conversation's: `report` finds the reply's conversation by a
plain read, locks the conversation, then the reply.

`record` answers with the assignment as the reply was kept (`assignee_id`,
`assigned_at`), which the caller gives `report` back: `rounds.reply_sent`
tells by it whether a supervisor's reply found the conversation given to
someone else on the way. A claim by a reply tells the customer nothing
(D-26). One that first ended a lapsed round someone else had frees their
room: after the commit, `operations.fill_openings`. Both steps answer with
the conversation's row before and after, for the caller to push the change,
and with whether the channel's row as locked says it is linked to the CRM, so
that the caller pushes to the CRM (app.workbench.crm_copy, CHAT-TASK-099)
without reading it again.

Neither the message's text nor the customer's number is in an error, a log
line or a result's repr; a database error is raised as `ReplyUnavailable`,
whose message names its type and MySQL's number only. Sending, the bot's
history and marking `unknown` after 60 seconds are not here; the 24-hour
window and the templates are app.workbench.outgoing's, called by `prepare`.
The caller gives the moment; no clock is read here. Moments are naive
datetimes in the container's local time, cut to the millisecond.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.config import settings as app_settings
from app.conversations import rules as handover_rules
from app.conversations import store
from app.tenancy.models import AgentOutbound
from app.workbench import operations, rounds

logger = logging.getLogger(__name__)

OUTBOUND = AgentOutbound.__table__
T = TypeVar("T")

# agent_outbound.status.
PENDING = "pending"
SENT = "sent"
FAILED = "failed"
UNKNOWN = "unknown"
STATUSES = (PENDING, SENT, FAILED, UNKNOWN)
# What came of sending it: sent, Meta said no, no answer at all (a timeout, a broken connection).
REJECTED = "rejected"
NO_ANSWER = "no_answer"
OUTCOMES = (SENT, REJECTED, NO_ANSWER)

# Why nothing was done.
CONVERSATION_NOT_FOUND = operations.CONVERSATION_NOT_FOUND
ACTOR_NOT_FOUND = operations.ACTOR_NOT_FOUND
ACTOR_DISABLED = operations.ACTOR_DISABLED
ACTOR_EXPIRED = operations.ACTOR_EXPIRED
NOT_HOLDER = rounds.NOT_HOLDER  # someone else has it, and the replier is no supervisor
KEY_TAKEN = "key_taken"  # another colleague's key on this conversation
REPLY_PENDING = "reply_pending"  # the same key, being sent (the API's 409 「正在发送」)
REPLY_UNKNOWN = "reply_unknown"  # the same key, not known to be sent: check, and use a new key
REPLY_NOT_FOUND = "reply_not_found"
REASONS = (
    CONVERSATION_NOT_FOUND,
    ACTOR_NOT_FOUND,
    ACTOR_DISABLED,
    ACTOR_EXPIRED,
    NOT_HOLDER,
    KEY_TAKEN,
    REPLY_PENDING,
    REPLY_UNKNOWN,
    REPLY_NOT_FOUND,
)

# chat_messages, as services/audit.py writes a colleague's reply.
ROLE = "assistant"
SOURCE = "workbench"
CHANNEL = "whatsapp"
KEY_CHARS = 64
# agent_outbound.body is a TEXT.
BODY_BYTES = 65_535
AUDIT_CONVERSATION_CHARS = 36
BOT_ID_CHARS = 32
# How many times a transaction starts again the other way when the channel's switch turned.
SWITCH_TRIES = operations.SWITCH_TRIES
# A failed reply sent again is kept at least this much after the time before.
RESEND_STEP = timedelta(milliseconds=1)

_PLACE = sa.text("SELECT tenant_id, channel_id FROM customer_conversation WHERE id = :id")
_LOCK_CONVERSATION = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
_REPLY_PLACE = sa.text("SELECT tenant_id, customer_conversation_id, account_id FROM agent_outbound WHERE id = :id")
_LOCK_REPLY = sa.text(
    "SELECT id, account_id, status, round_no, created_at FROM agent_outbound WHERE id = :id FOR UPDATE"
)
_LOCK_KEY = sa.text(
    "SELECT id, account_id, status, round_no, created_at FROM agent_outbound"
    " WHERE customer_conversation_id = :conversation_id AND idempotency_key = :key FOR UPDATE"
)
_BODY = sa.text("SELECT body FROM agent_outbound WHERE id = :id")
_ROUND = sa.text("UPDATE agent_outbound SET round_no = :round_no WHERE id = :id")
# A reply inserted before its text was known: the text, and the round, written in.
_FILL = sa.text("UPDATE agent_outbound SET body = :body, round_no = :round_no WHERE id = :id")
_AGAIN = sa.text(
    "UPDATE agent_outbound SET status = 'pending', body = :body, round_no = :round_no, created_at = :created_at,"
    " sent_at = NULL WHERE id = :id"
)
_STATUS = sa.text("UPDATE agent_outbound SET status = :status WHERE id = :id")
_SENT = sa.text("UPDATE agent_outbound SET status = 'sent', sent_at = :now, body = NULL WHERE id = :id")
_MESSAGE = sa.text(
    "INSERT INTO chat_messages (conversation_id, key_id, channel, bot_id, role, content, source, created_at,"
    " tenant_id, channel_id, customer_ref, agent_account_id)"
    " VALUES (:conversation_id, :customer_ref, :channel, :bot_id, :role, :content, :source, :now,"
    " :tenant_id, :channel_id, :customer_ref, :account_id)"
)
# A round begun by a reply where the channel does not assign: the top half alone.
_START = sa.text(
    "UPDATE customer_conversation SET state = :state, via = :via, since = :since, last_human_at = :last_human_at,"
    " expires_at = :expires_at, hold = :hold, round_no = :round_no, updated_at = GREATEST(updated_at, :now)"
    " WHERE id = :id"
)
# A reply sent in the round going on.
_REPLIED = sa.text(
    "UPDATE customer_conversation SET state = :state, last_human_at = :last_human_at, expires_at = :expires_at,"
    " reply_due_at = :reply_due_at, round_last_replier_id = :round_last_replier_id,"
    " last_message_at = GREATEST(COALESCE(last_message_at, :now), :now), updated_at = GREATEST(updated_at, :now)"
    " WHERE id = :id"
)
# A reply sent in a round not assigned (section 8, D-23): the top half alone.
_ACTED = sa.text(
    "UPDATE customer_conversation SET state = :state, last_human_at = :last_human_at, expires_at = :expires_at,"
    " last_message_at = GREATEST(COALESCE(last_message_at, :now), :now), updated_at = GREATEST(updated_at, :now)"
    " WHERE id = :id"
)
# A reply sent after its round: the message alone.
_MESSAGED = sa.text(
    "UPDATE customer_conversation SET last_message_at = GREATEST(COALESCE(last_message_at, :now), :now),"
    " updated_at = GREATEST(updated_at, :now) WHERE id = :id"
)


class ReplyUnavailable(RuntimeError):
    """The database could not record the reply; nothing was changed.

    The message names what was being done, the error's type and MySQL's
    number, and never the text, the customer or MySQL's own words.
    """


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _key(key: object) -> str:
    if not isinstance(key, str) or not 1 <= len(key) <= KEY_CHARS:
        raise ValueError(f"the idempotency key must be text of 1 to {KEY_CHARS} characters")
    return key


def check_body(body: object) -> str:
    """The text, unchanged; ValueError when it is not one a reply can keep. The messages never quote it."""
    if not isinstance(body, str) or not body.strip():
        raise ValueError("the reply's text must be text, and not empty")
    if len(body.encode("utf-8")) > BODY_BYTES:
        raise ValueError(f"the reply's text is at most {BODY_BYTES} bytes in UTF-8")
    return body


def _text(value: object, what: str, limit: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > limit or (not value and not empty):
        raise ValueError(f"the {what} must be text of {0 if empty else 1} to {limit} characters")
    return value


def _expired(account: Mapping[str, Any], now: datetime) -> bool:
    return account["expires_at"] is not None and account["expires_at"] <= now


def _error_code(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def next_status(status: str, outcome: str) -> str | None:
    """The reply's status once `outcome` is reported of it; None when it stays as it is."""
    if status not in STATUSES or outcome not in OUTCOMES:
        raise ValueError(f"a status is one of {', '.join(STATUSES)} and an outcome one of {', '.join(OUTCOMES)}")
    if status in (SENT, FAILED):
        return None
    if outcome == SENT:
        return SENT
    if outcome == REJECTED:
        return FAILED
    return UNKNOWN if status == PENDING else None


def resent_at(previous: datetime, now: datetime) -> datetime:
    """When a failed reply sent again is kept: `now`, and at least a millisecond after the time before."""
    return max(_moment(now), _moment(previous) + RESEND_STEP)


# -- the transaction and the locks ------------------------------------------------------------


class _Undone(Exception):
    """Refused after something was written: roll it back, and answer with `result`."""

    def __init__(self, result: object) -> None:
        super().__init__("refused")
        self.result = result


def _run(engine: Engine, what: str, work: Callable[[Connection], T]) -> T:
    """`work` in `operations.switching`, again when the switch turned; a database error as ReplyUnavailable."""
    try:
        return operations.switching(engine, work)
    except _Undone as undone:
        return undone.result
    except operations.SwitchKeptTurning:
        raise ReplyUnavailable(f"cannot {what}: the channel's assignment switch kept turning") from None
    except sa.exc.SQLAlchemyError as error:
        cause = type(getattr(error, "orig", None) or error).__name__
        raise ReplyUnavailable(f"cannot {what} ({cause}, MySQL error {_error_code(error)})") from None


def _conversation(connection: Connection, conversation_id: int) -> dict[str, Any]:
    return dict(connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().one())


# -- the first step ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Recorded:
    """What keeping a reply came to.

    `refused`: None when it was done, else one of `REASONS` and nothing was
    changed. `status`: `pending`, to be sent now; `sent`, the same key sent
    before and not to be sent again. `outbound_id`, `created_at` and
    `round_no`: the reply's, `created_at` to be given back to `report`.
    `assignee_id` and `assigned_at`: the conversation's assignment as the
    reply was kept (refused: who has it now), to be given back to `report`.
    `claimed`: the reply claimed the conversation, which tells the customer
    nothing (D-26). `before` and `after`: the conversation's row as locked and as committed
    (None when it is not the tenant's; left out of the repr, it holds the
    customer's number). `freed_account_id`: whose lapsed round the claim
    ended; `openings`: what filling the queue then did, None when it was not
    tried or failed. `send`: `Prepared.send` as `prepare` gave it, when this
    reply is to be sent now; left out of the repr. `linked`: to be sent now,
    whether the channel's row as locked says it is linked to the CRM.
    """

    conversation_id: int
    refused: str | None = None
    status: str | None = None
    outbound_id: int | None = None
    created_at: datetime | None = None
    round_no: int | None = None
    assignee_id: int | None = None
    assigned_at: datetime | None = None
    claimed: bool = False
    before: dict[str, Any] | None = field(default=None, repr=False)
    after: dict[str, Any] | None = field(default=None, repr=False)
    freed_account_id: int | None = None
    openings: tuple | None = None
    send: Any = field(default=None, repr=False)
    linked: bool = False

    @property
    def done(self) -> bool:
        return self.refused is None

    @property
    def to_send(self) -> bool:
        return self.refused is None and self.status == PENDING

    @property
    def already_sent(self) -> bool:
        return self.refused is None and self.status == SENT


@dataclass(frozen=True)
class Prepared:
    """What `prepare` says is to be sent: the text kept, and what sending it takes, for the caller.

    Neither is in the repr: the text is the customer's to read, and `send` may hold a template's parameters.
    """

    body: str = field(repr=False)
    send: Any = field(default=None, repr=False)


# `prepare`: the transaction's connection and the conversation's row as locked; a reason, or what is to be sent.
Prepare = Callable[[Connection, Mapping[str, Any]], "Prepared | str"]


def _prepared(answer: object) -> Prepared | str:
    """`prepare`'s answer, checked: a reason as it is, or a Prepared whose text a reply can keep."""
    if isinstance(answer, str):
        if not answer:
            raise ValueError("a reason to refuse must say something")
        return answer
    if not isinstance(answer, Prepared):
        raise ValueError("prepare must answer a reason or a Prepared")
    check_body(answer.body)
    return answer


def _insert_or_find(
    connection: Connection, values: dict[str, Any]
) -> tuple[int | None, Mapping[str, Any] | None]:
    """The reply inserted, its id; or, its key taken on the conversation, the reply already there, locked."""
    try:
        return connection.execute(OUTBOUND.insert().values(**values)).inserted_primary_key[0], None
    except sa.exc.IntegrityError as error:
        # MySQL's message quotes the key: not passed on.
        if _error_code(error) != store.ER_DUP_ENTRY:
            raise
    key = {"conversation_id": values["customer_conversation_id"], "key": values["idempotency_key"]}
    return None, connection.execute(_LOCK_KEY, key).mappings().one()


def record(
    engine: Engine,
    *,
    tenant_id: int,
    conversation_id: int,
    account_id: int,
    idempotency_key: str,
    body: str | None = None,
    prepare: Prepare | None = None,
    now: datetime,
) -> Recorded:
    """Keep the colleague's reply to send, claiming the conversation on the way (6.3 回复（第一步）).

    Given `body`, that text is kept. Given `prepare` instead, it is called
    when the reply is really to be sent, as the module says, and its text
    kept; its reason, refused with, is in `refused` as it is.
    """
    now = _moment(now)
    key = _key(idempotency_key)
    if (body is None) == (prepare is None):
        raise ValueError("give the reply's text or a function preparing it, not both and not neither")
    if prepare is not None and not callable(prepare):
        raise ValueError("prepare must be a function of the connection and the conversation's row")
    if body is not None:
        body = check_body(body)

    def work(connection: Connection) -> Recorded:
        place = connection.execute(_PLACE, {"id": conversation_id}).first()
        if place is None or place.tenant_id != tenant_id:
            return Recorded(conversation_id, refused=CONVERSATION_NOT_FOUND)
        held = operations.hold(
            connection,
            tenant_id=tenant_id,
            channel_id=place.channel_id,
            conversation_id=conversation_id,
            account_ids=(account_id,),
        )
        before = held.conversation
        if before is None:
            return Recorded(conversation_id, refused=CONVERSATION_NOT_FOUND)
        actor = held.accounts.get(account_id)
        # Before the key: one the replier does not see now is not there, whatever key it is tried with.
        if actor is not None and not operations.in_reach(held.linked, actor, before):
            return Recorded(conversation_id, refused=CONVERSATION_NOT_FOUND)
        if actor is None:
            # Not the tenant's account: nothing inserted (its foreign key would fail), the key looked up all the
            # same, since another colleague's key is refused before anything else.
            looked_up = {"conversation_id": conversation_id, "key": key}
            existing = connection.execute(_LOCK_KEY, looked_up).mappings().first()
            taken = existing is not None and existing["account_id"] != account_id
            return Recorded(
                conversation_id,
                refused=KEY_TAKEN if taken else ACTOR_NOT_FOUND,
                assignee_id=before["assignee_id"],
                assigned_at=before["assigned_at"],
                before=before,
                after=before,
            )
        outbound_id, existing = _insert_or_find(
            connection,
            {
                "tenant_id": tenant_id,
                "customer_conversation_id": conversation_id,
                "account_id": account_id,
                "idempotency_key": key,
                "body": body,
                "status": PENDING,
                "round_no": before["round_no"],
                "created_at": now,
            },
        )

        def refuse(reason: str) -> Recorded:
            result = Recorded(
                conversation_id,
                refused=reason,
                assignee_id=before["assignee_id"],
                assigned_at=before["assigned_at"],
                before=before,
                after=before,
            )
            if outbound_id is not None:
                raise _Undone(result)
            return result

        if existing is not None:
            if existing["account_id"] != account_id:
                return refuse(KEY_TAKEN)
            if existing["status"] == SENT:
                return Recorded(
                    conversation_id,
                    status=SENT,
                    outbound_id=existing["id"],
                    created_at=existing["created_at"],
                    round_no=existing["round_no"],
                    assignee_id=before["assignee_id"],
                    assigned_at=before["assigned_at"],
                    before=before,
                    after=before,
                )
            if existing["status"] == PENDING:
                return refuse(REPLY_PENDING)
            if existing["status"] == UNKNOWN:
                return refuse(REPLY_UNKNOWN)

        if actor["disabled_at"] is not None:
            return refuse(ACTOR_DISABLED)
        if _expired(actor, now):
            return refuse(ACTOR_EXPIRED)

        # Judged first, written only once what is sent is known.
        claim = started = None
        row = operations.rules_row(before)
        if held.assigning and not operations.unassigned_round(row, now):
            holder = None if rounds.lapsed(row, now) else row.assignee_id
            if holder is None:
                settings = operations.rules_settings(held.settings)
                claim = rounds.claim(row, now, operations.rules_account(actor), settings, by_reply=True)
                if claim.refused is not None:
                    return refuse(claim.refused)
            elif holder != account_id and actor["role"] != rounds.SUPERVISOR:
                return refuse(NOT_HOLDER)
        else:
            # Not assigned (section 8, D-23): a round begun when none is going on, one going on left.
            top = operations.handover_row(before)
            if not handover_rules.in_progress(top, now):
                started = handover_rules.act(top, now, rounds.VIA_WORKBENCH, app_settings.handover_idle_seconds)

        text, send = body, None
        if prepare is not None:
            prepared = _prepared(prepare(connection, before))
            if isinstance(prepared, str):
                # The whole transaction rolled back: the reply inserted, or nothing at all.
                raise _Undone(
                    Recorded(
                        conversation_id,
                        refused=prepared,
                        assignee_id=before["assignee_id"],
                        assigned_at=before["assigned_at"],
                        before=before,
                        after=before,
                    )
                )
            text, send = prepared.body, prepared.send

        claimed = claim is not None
        if claimed:
            operations.write(connection, tenant_id=tenant_id, conversation_id=conversation_id, outcome=claim, now=now)
        if started is not None:
            connection.execute(
                _START,
                {
                    "id": conversation_id,
                    "now": now,
                    "state": started.state,
                    "via": started.via,
                    "since": started.since,
                    "last_human_at": started.last_human_at,
                    "expires_at": started.expires_at,
                    "hold": started.hold,
                    "round_no": started.round_no,
                },
            )

        after = _conversation(connection, conversation_id)
        if existing is None:
            created_at = now
            if body is None:
                connection.execute(_FILL, {"id": outbound_id, "body": text, "round_no": after["round_no"]})
            elif after["round_no"] != before["round_no"]:
                connection.execute(_ROUND, {"id": outbound_id, "round_no": after["round_no"]})
        else:
            outbound_id = existing["id"]
            created_at = resent_at(existing["created_at"], now)
            connection.execute(
                _AGAIN, {"id": outbound_id, "body": text, "round_no": after["round_no"], "created_at": created_at}
            )
        return Recorded(
            conversation_id,
            status=PENDING,
            outbound_id=outbound_id,
            created_at=created_at,
            round_no=after["round_no"],
            assignee_id=after["assignee_id"],
            assigned_at=after["assigned_at"],
            claimed=claimed,
            before=before,
            after=after,
            freed_account_id=operations.freed(before, after),
            send=send,
            linked=held.linked,
        )

    result = _run(engine, "record the reply", work)
    if result.freed_account_id is not None:
        openings = operations.fill_openings(engine, tenant_id=tenant_id, conversation_id=conversation_id, now=now)
        result = replace(result, openings=openings)
    return result


# -- the second step ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Reported:
    """What reporting a reply's sending came to.

    `refused`: `REPLY_NOT_FOUND` when the reply is not the tenant's, else
    None. `status`: the reply's status now. `changed`: whether anything was
    written; `stale`: the report was about an earlier time it was sent and is
    ignored. `message_id`: the `chat_messages` row written when it was sent.
    `renewed`: whether its round was still going on and was renewed (sent
    only). `before` and `after`: the conversation's row as locked and as
    committed, left out of the repr. `linked`: whether the channel's row as
    locked says it is linked to the CRM; False when refused.
    """

    outbound_id: int
    refused: str | None = None
    conversation_id: int | None = None
    status: str | None = None
    changed: bool = False
    stale: bool = False
    message_id: int | None = None
    renewed: bool = False
    before: dict[str, Any] | None = field(default=None, repr=False)
    after: dict[str, Any] | None = field(default=None, repr=False)
    linked: bool = False

    @property
    def done(self) -> bool:
        return self.refused is None


def report(
    engine: Engine,
    *,
    tenant_id: int,
    outbound_id: int,
    created_at: datetime,
    assignee_id: int | None,
    assigned_at: datetime | None,
    outcome: str,
    now: datetime,
    audit_conversation_id: str,
    bot_id: str,
) -> Reported:
    """What came of sending the reply `record` kept (6.3 回复成功, the second step, or not).

    `created_at`, `assignee_id` and `assigned_at` are `record`'s, given back
    as they came. `audit_conversation_id` and `bot_id` are the audit tables'
    (services/audit.py's `Turn`), written with the message when it was sent.
    """
    now = _moment(now)
    created_at = _moment(created_at)
    assigned_at = None if assigned_at is None else _moment(assigned_at)
    if outcome not in OUTCOMES:
        raise ValueError(f"the outcome must be one of {', '.join(OUTCOMES)}")
    audit_conversation_id = _text(audit_conversation_id, "audit conversation id", AUDIT_CONVERSATION_CHARS)
    bot_id = _text(bot_id, "bot id", BOT_ID_CHARS, empty=True)

    def work(connection: Connection) -> Reported:
        found = connection.execute(_REPLY_PLACE, {"id": outbound_id}).first()
        if found is None or found.tenant_id != tenant_id:
            return Reported(outbound_id, refused=REPLY_NOT_FOUND)
        conversation_id = found.customer_conversation_id
        place = connection.execute(_PLACE, {"id": conversation_id}).one()
        held = operations.hold(
            connection,
            tenant_id=tenant_id,
            channel_id=place.channel_id,
            conversation_id=conversation_id,
            account_ids=(found.account_id,),
        )
        before = held.conversation
        reply = connection.execute(_LOCK_REPLY, {"id": outbound_id}).mappings().one()
        as_it_is = Reported(
            outbound_id,
            conversation_id=conversation_id,
            status=reply["status"],
            before=before,
            after=before,
            linked=held.linked,
        )
        if reply["created_at"] != created_at:
            logger.info(
                "a report on reply %s of conversation %s is about an earlier time it was sent; ignored",
                outbound_id,
                conversation_id,
            )
            return replace(as_it_is, stale=True)
        status = next_status(reply["status"], outcome)
        if status is None:
            return as_it_is
        if status != SENT:
            connection.execute(_STATUS, {"id": outbound_id, "status": status})
            return replace(as_it_is, status=status, changed=True)

        body = connection.execute(_BODY, {"id": outbound_id}).scalar_one()
        message_id = connection.execute(
            _MESSAGE,
            {
                "conversation_id": audit_conversation_id,
                "customer_ref": before["customer_ref"],
                "channel": CHANNEL,
                "bot_id": bot_id,
                "role": ROLE,
                "content": body,
                "source": SOURCE,
                "now": now,
                "tenant_id": before["tenant_id"],
                "channel_id": before["channel_id"],
                "account_id": reply["account_id"],
            },
        ).lastrowid
        connection.execute(_SENT, {"id": outbound_id, "now": now})

        row = operations.rules_row(before)
        assigned = held.assigning and not operations.unassigned_round(row, now)
        renewed = None
        if assigned:
            account = held.accounts.get(reply["account_id"])
            if account is None:
                logger.warning(
                    "the colleague of reply %s of conversation %s is not found; its round is not renewed",
                    outbound_id,
                    conversation_id,
                )
            else:
                replied = rounds.reply_sent(
                    row,
                    now,
                    operations.rules_account(account),
                    operations.rules_settings(held.settings),
                    round_no=reply["round_no"],
                    assignee_id=assignee_id,
                    assigned_at=assigned_at,
                )
                if replied.refused is None:
                    renewed = replied.row
        else:
            # Not assigned (section 8, D-23): the same round, still going on, renewed by `act`; no bottom half.
            top = operations.handover_row(before)
            if handover_rules.in_progress(top, now) and top.round_no == reply["round_no"]:
                acted = handover_rules.act(top, now, rounds.VIA_WORKBENCH, app_settings.handover_idle_seconds)
                connection.execute(
                    _ACTED,
                    {
                        "id": conversation_id,
                        "now": now,
                        "state": acted.state,
                        "last_human_at": acted.last_human_at,
                        "expires_at": acted.expires_at,
                    },
                )
                renewed = acted
        if renewed is None:
            connection.execute(_MESSAGED, {"id": conversation_id, "now": now})
        elif assigned:
            connection.execute(
                _REPLIED,
                {
                    "id": conversation_id,
                    "now": now,
                    "state": renewed.state,
                    "last_human_at": renewed.last_human_at,
                    "expires_at": renewed.expires_at,
                    "reply_due_at": renewed.reply_due_at,
                    "round_last_replier_id": renewed.round_last_replier_id,
                },
            )
        return replace(
            as_it_is,
            status=SENT,
            changed=True,
            message_id=message_id,
            renewed=renewed is not None,
            after=_conversation(connection, conversation_id),
        )

    return _run(engine, "report the reply", work)
