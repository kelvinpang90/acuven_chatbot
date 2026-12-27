"""Telling a colleague on WhatsApp that a customer is waiting for a person.

DESIGN_WAITING_NOTICE.md sections 2 and 4. On a channel its colleagues answer
from the WhatsApp Business app, nobody has the workbench open to see that a
customer asked for a person, so the channel's `admin_numbers` are sent a
template. `tell` is a pass of it, one part of each round of the background loop
(services/handover.py): `claim` decides and claims, then `send` sends. Before a
deploy, `check_configuration` refuses a channel that answers everyone and has
no one to tell, or nothing to tell them with; `lacking` is that judgement for
one channel, which tenancy.service also makes before a channel answers everyone.

A conversation is waiting while its state is `requested` and its round has not
expired: a colleague's reply makes it `human`, and it is told of no more. In
one round it is told of twice at the most -- as soon as it is waiting, and
once more `REMIND_AFTER` into the round. `person_noticed_at`, the moment it was
last taken up, says which of the two are done: before the round began, neither;
before the second fell due, the first.

A channel sends one notice in `LIMIT` at the most. Those that fall due within
it wait, and then go in one: the notice names the customer who asked last of
those due, by the last four digits of their number, and says how many are
waiting on the channel, those already told of included.

`claim` writes the moment and commits before anything is sent, so of two
processes one sends, and a process that stops in between misses that notice
rather than sends it twice. The moment stands whatever comes of the sending:
the second notice is the retry of the first, and nothing is sent again before
it. It is written, too, on a channel
with no number or no template registered, where there is nothing to send: said
in the log once for each notice rather than on every pass.

The channel's row is locked first, and alone in its statement, so that every
plain read after it sees what the process before committed. A takeover being
written on the channel meanwhile waits for it, as its INSERT checks the
channel's row, so the lock is taken only on a channel with a notice due and
held for these few statements, never while anything is sent. The conversations
are read plainly, and each is written only if its round is still the one read
and still waiting. With `store.set_crm_owner` running on the instance too, a
claim can still be the one MySQL picks to end a deadlock: nothing is written
then, and it is claimed on the next pass. `updated_at` is left alone, as it is what the workbench
reads for "something changed".

A notice is not the customer's conversation: it is not written there, nor shown
on the console, nor told to the CRM. The log names channels by id and Meta's
answer by its HTTP status: never a number, the last four digits included, nor
Meta's own words, which can quote one. Moments are the caller's, naive in the container's local time.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.config import settings
from app.services import phone, whatsapp
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# channel_template.purpose of the notice, and its parameters: the last four digits, how many wait.
PURPOSE = "person_waiting"
SLOTS = 2
# How far into a round the second notice falls due.
REMIND_AFTER = timedelta(minutes=30)
# A channel's notices are at least this far apart.
LIMIT = timedelta(minutes=5)
# What stands for the last four digits of a customer who hides their number behind a username.
NO_NUMBER = "(hidden)"

# The channels this is for: active, answered from the phone app, not assigning.
_FOR_PHONE = (
    "ch.status = 'active' AND t.status = 'active' AND ch.assignment_enabled = 0"
    " AND COALESCE(ch.handover, t.default_handover) = 'phone_app'"
)
_WAITING = "c.state = 'requested' AND c.expires_at > :now AND c.since <= :now"
_CHANNELS = sa.text(
    "SELECT DISTINCT c.channel_id FROM customer_conversation c"
    " JOIN channel ch ON ch.id = c.channel_id JOIN tenant t ON t.id = ch.tenant_id"
    f" WHERE {_WAITING} AND {_FOR_PHONE}"
    " AND (c.person_noticed_at IS NULL OR c.person_noticed_at < c.since"
    " OR (c.since <= :remind_since AND c.person_noticed_at < c.since + INTERVAL :remind_seconds SECOND))"
    " ORDER BY c.channel_id"
)
# Alone, and before any plain read: see the module's own words.
_LOCK_CHANNEL = sa.text("SELECT id FROM channel WHERE id = :id FOR UPDATE")
_CHANNEL = sa.text(
    "SELECT ch.id, ch.phone_number_id, ch.admin_numbers FROM channel ch JOIN tenant t ON t.id = ch.tenant_id"
    f" WHERE ch.id = :id AND {_FOR_PHONE}"
).columns(admin_numbers=sa.JSON)
_ROUNDS = sa.text(
    "SELECT c.id, c.customer_ref, c.since, c.person_noticed_at FROM customer_conversation c"
    f" WHERE c.channel_id = :channel_id AND {_WAITING} ORDER BY c.since, c.id"
)
# Of every conversation of the channel, those no longer waiting included.
_LAST_NOTICE = sa.text(
    "SELECT MAX(person_noticed_at) FROM customer_conversation WHERE channel_id = :channel_id"
)
_TEMPLATE = sa.text(
    "SELECT id, name, language, slot_count FROM channel_template"
    f" WHERE channel_id = :channel_id AND purpose = '{PURPOSE}' AND status = 'active'"
)
_TAKE_UP = sa.text(
    "UPDATE customer_conversation SET person_noticed_at = :now"
    " WHERE id = :id AND state = 'requested' AND since = :since"
)
# The channels a customer nobody expects can ask for a person on, and the numbers each has to tell.
_CONFIGURED = sa.text(
    "SELECT ch.id, ch.admin_numbers FROM channel ch JOIN tenant t ON t.id = ch.tenant_id"
    f" WHERE {_FOR_PHONE} AND ch.reply_scope = 'everyone' ORDER BY ch.id"
).columns(admin_numbers=sa.JSON)
# The parameters of a channel's active template for it; none without one.
_SLOTS = (
    "SELECT slot_count FROM channel_template"
    f" WHERE channel_id = :channel_id AND purpose = '{PURPOSE}' AND status = 'active'"
)
_READ_SLOTS = sa.text(_SLOTS)
_SHARE_SLOTS = sa.text(_SLOTS + " FOR SHARE")

# As `whatsapp.send_raw`: the payload and the channel to send it on.
Send = Callable[[dict, resolve.ResolvedChannel], Any]


@dataclass(frozen=True)
class Round:
    """A conversation waiting for a person: when it began to, and when it was last taken up."""

    id: int
    customer_ref: str = field(repr=False)
    since: datetime
    noticed_at: datetime | None


@dataclass(frozen=True)
class Notice:
    """One channel's notice, claimed, to be sent to each of `numbers` after the commit."""

    channel_id: int
    phone_number_id: str
    template_name: str
    language: str
    waiting: int
    ending: str = field(repr=False)
    numbers: tuple[str, ...] = field(repr=False)

    @property
    def params(self) -> list[str]:
        """The template's parameters, in its order."""
        return [self.ending, str(self.waiting)]


# -- the rules, without a database ----------------------------------------------------------


def due(waiting: Round, now: datetime) -> bool:
    """Whether a notice of the round is due at `now`: its first, or its second once `REMIND_AFTER` in."""
    if waiting.noticed_at is None or waiting.noticed_at < waiting.since:
        return True
    second = waiting.since + REMIND_AFTER
    return waiting.noticed_at < second <= now


def limited(last_notice_at: datetime | None, now: datetime) -> bool:
    """Whether the channel's last notice holds back another at `now`."""
    return last_notice_at is not None and now < last_notice_at + LIMIT


def ending(customer_ref: str) -> str:
    """The last four digits of the customer's number, or `NO_NUMBER` for one known by a user id alone."""
    if phone.is_bsuid(customer_ref):
        return NO_NUMBER
    return phone.digits(customer_ref)[-4:] or NO_NUMBER


# -- claiming ------------------------------------------------------------------------------


def _moment(now: datetime) -> datetime:
    """`now` cut to the millisecond, as DATETIME(3) keeps it."""
    if now.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _take_up(connection: Connection, rounds: Sequence[Round], now: datetime) -> list[Round]:
    """Write `now` on each of `rounds` still waiting; those it was written on."""
    return [
        one
        for one in rounds
        if connection.execute(_TAKE_UP, {"id": one.id, "since": one.since, "now": now}).rowcount == 1
    ]


def _claim_channel(connection: Connection, channel_id: int, now: datetime) -> Notice | None:
    """Claim the channel's notice in the caller's transaction; None when there is none to send."""
    connection.execute(_LOCK_CHANNEL, {"id": channel_id})
    channel = connection.execute(_CHANNEL, {"id": channel_id}).first()
    if channel is None:
        return None
    rounds = [
        Round(row.id, row.customer_ref, row.since, row.person_noticed_at)
        for row in connection.execute(_ROUNDS, {"channel_id": channel_id, "now": now})
    ]
    owed = [one for one in rounds if due(one, now)]
    if not owed or limited(connection.execute(_LAST_NOTICE, {"channel_id": channel_id}).scalar(), now):
        return None
    taken = _take_up(connection, owed, now)
    if not taken:
        return None
    numbers = tuple(dict.fromkeys(str(number) for number in channel.admin_numbers or ()))
    if not numbers:
        logger.error("%s: the channel %s has no admin numbers to tell; nothing sent", PURPOSE, channel_id)
        return None
    template = connection.execute(_TEMPLATE, {"channel_id": channel_id}).first()
    if template is None:
        logger.error("%s: the channel %s has no active template for it; nothing sent", PURPOSE, channel_id)
        return None
    if template.slot_count != SLOTS:
        logger.error(
            "%s: the template %s of the channel %s has %s parameters, not %s; nothing sent",
            PURPOSE, template.id, channel_id, template.slot_count, SLOTS,
        )
        return None
    return Notice(
        channel_id=channel_id,
        phone_number_id=channel.phone_number_id,
        template_name=template.name,
        language=template.language,
        # Those a colleague answered since they were read are waiting no longer.
        waiting=len(rounds) - (len(owed) - len(taken)),
        # `rounds` are oldest first.
        ending=ending(taken[-1].customer_ref),
        numbers=numbers,
    )


def claim(engine: Engine, now: datetime) -> tuple[Notice, ...]:
    """Claim what is due at `now`, each channel in a transaction of its own; the notices to send.

    A database error on one channel is a line in the log, and its notice is
    due again on the next pass; the other channels go on. One reading which
    channels have any due is raised.
    """
    now = _moment(now)
    with engine.connect() as connection:
        channel_ids = connection.execute(
            _CHANNELS,
            {"now": now, "remind_since": now - REMIND_AFTER, "remind_seconds": int(REMIND_AFTER.total_seconds())},
        ).scalars().all()
    notices = []
    for channel_id in channel_ids:
        try:
            with engine.begin() as connection:
                notice = _claim_channel(connection, channel_id, now)
        except sa.exc.SQLAlchemyError as error:
            # The type only: MySQL's own words could quote a customer.
            logger.error(
                "%s: nothing claimed on the channel %s (%s)",
                PURPOSE, channel_id, type(getattr(error, "orig", None) or error).__name__,
            )
            continue
        if notice is not None:
            notices.append(notice)
    return tuple(notices)


# -- sending, after the commit --------------------------------------------------------------


def _send_one(send: Send, payload: dict, channel: resolve.ResolvedChannel) -> bool:
    """Send once, never again; whether Meta took it. Logged, and nothing raised."""
    try:
        send(payload, channel)
    except whatsapp.WhatsAppSendError as failure:
        logger.error("%s: Meta refused a notice on the channel %s (HTTP %s)", PURPOSE, channel.id, failure.status_code)
        return False
    except Exception as failure:
        logger.error("%s: a notice on the channel %s failed (%s)", PURPOSE, channel.id, type(failure).__name__)
        return False
    return True


def send(notices: Iterable[Notice], *, send: Send | None = None) -> int:
    """Send each notice once to each of its numbers, in no transaction; how many Meta took.

    One that fails is a line in the log, and the rest go on. `send` is
    `whatsapp.send_raw` unless given.
    """
    send_raw = whatsapp.send_raw if send is None else send
    sent = 0
    for notice in notices:
        try:
            channel = resolve.find_channel(notice.phone_number_id)
        except Exception as error:
            logger.error("%s: the channel %s cannot be read (%s)", PURPOSE, notice.channel_id, type(error).__name__)
            continue
        if channel is None or channel.id != notice.channel_id:
            logger.error("%s: the channel %s is not found to send on", PURPOSE, notice.channel_id)
            continue
        taken = sum(
            _send_one(
                send_raw,
                whatsapp.build_template_message(number, notice.template_name, notice.language, notice.params),
                channel,
            )
            for number in notice.numbers
        )
        if taken:
            logger.info("%s: %s waiting on the channel %s, told %s", PURPOSE, notice.waiting, channel.id, taken)
        sent += taken
    return sent


def tell(now: datetime) -> int:
    """One pass at `now`: claim what is due and send it; how many messages Meta took.

    Raises what reading the due channels raises, for the loop to log.
    """
    return send(claim(tenancy_db.runtime_engine(), now))


# -- before a deploy ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Lack:
    """What a channel lacks to tell a colleague with: `says` it, and `misshapen` when its template has to be replaced."""

    says: str
    misshapen: bool = False


def lacking(connection: Connection, channel_id: int, admin_numbers: Any, *, lock: bool = False) -> Lack | None:
    """What the channel with these `admin_numbers` lacks to tell a colleague with, or None.

    The template is read under a shared lock with `lock`, for a caller that has
    locked the channel's row (tenancy.service): a plain read would see its
    transaction's snapshot, not a template another connection disabled since.
    """
    if not admin_numbers:
        return Lack("no admin numbers (channel set-admin-numbers)")
    slot_count = connection.execute(_SHARE_SLOTS if lock else _READ_SLOTS, {"channel_id": channel_id}).scalar()
    if slot_count is None:
        return Lack(f"no active {PURPOSE} template (channel-template add --purpose {PURPOSE})")
    if slot_count != SLOTS:
        return Lack(f"a {PURPOSE} template with {slot_count} parameters, not {SLOTS}", misshapen=True)
    return None


def check_configuration() -> None:
    """Nothing, if every channel answered from the phone that takes everyone can tell a colleague; else InstanceError.

    For the switch check before a deploy. A channel that answers listed
    numbers only is not asked: those are test numbers, and their owner knows.
    Channels are named by id. Its own engine, closed after, as
    `check_database`'s.
    """
    engine = tenancy_db.engine_from_url(
        settings.mysql_url, feature="the waiting customers' check", read_timeout=tenancy_db.CHECK_READ_TIMEOUT_SECONDS
    )
    try:
        with engine.connect() as connection:
            lacks = [
                f"channel {row.id} has {lack.says}"
                for row in connection.execute(_CONFIGURED).all()
                if (lack := lacking(connection, row.id, row.admin_numbers))
            ]
    except sa.exc.SQLAlchemyError as error:
        raise tenancy_db.InstanceError(
            f"cannot read the channels from the database {tenancy_db.URL_VAR} names ({type(error).__name__})"
        ) from error
    finally:
        engine.dispose()
    if lacks:
        raise tenancy_db.InstanceError(
            "a customer who asks for a person would wait with nobody told: "
            f"{'; '.join(lacks)}. Set it with python -m app.tenancy.cli, or let the channel answer listed numbers only"
        )
