"""The Demo instance's workbench acceptance tenant and its fake conversations (CHAT-TASK-091).

DESIGN_BROWSER_ACCEPTANCE.md 0.2, section 4 step 2 and B-1, B-4: one `demo`
tenant of its own, 工作台验收, whose default handover is the workbench; one
channel on the Demo's Meta App already in the database (another one would have
its verify token taken by the callbacks too), with bot selection menu, no
coexistence, answering nobody (`reply_scope` as a new channel has it), not
assigning, and handed over to the workbench of its own -- so that the
tenant's default changing later does not make it a second CRM inbox channel,
which would stop every CRM reply and hand-back of the industry demo. Its
phone_number_id and WABA id are fake and start with 0, its display number
starts with 999, a country code given to no country, and its business token
is plainly a placeholder of ASCII letters and hyphens: a request header takes
nothing else, and a send by mistake is then refused rather than of unknown
result. No bot, account, group or template is made. An operator runs it in
the Demo container as `python -m app.tenancy.cli demo seed-acceptance`;
nothing else in the app uses this module.

Two fake customers, `ZZ.ACCEPT0001` and `ZZ.ACCEPT0002` (`ZZ` is no country,
as app.tasks.seed_console says; not its `ZZ.SEED`, which it deletes every
night), each with one conversation: a `customer_conversation` row with the AI
(state `ai`, no round), whose customer last wrote three days before the run,
so the 24-hour window is closed; and six `chat_messages`, written here, the
customer and the bot in turn, the customer first, a few minutes apart, the
customer's last one at that moment. Its latest message time is the run's, so
the daily cleanup keeps it; that is newer than the last message shown, as
accepted.

Run again, the tenant and the channel are left as they are; a conversation's
row only has `last_message_at` and `updated_at` moved forward to the run's
moment, and nothing else -- a round in progress included. A customer with
messages on the channel already gets none again: a row the cleanup deleted
is made again, its customer's last message time read from the newest of the
customer's own messages there. A row whose messages someone deleted gets them
again, as when new, and its `last_customer_message_at` that of the newest
written; that is the one case it is changed in.

Everything is checked before anything is written, and refused naming what is
wrong: a database whose instance record is not the demo's, a Meta App not
there, a tenant with the slug that is not a demo tenant or whose default
handover is not the workbench, the fake phone_number_id on another tenant's
channel or another Meta App, and a channel whose handover in effect is not the
workbench, that assigns, or that answers anyone: someone has used it for
something else, and it is not set back here. A tenant or channel not active is
neither refused nor changed; what is done says so.

The tenant and the channel are written through the tenant services, so each is
recorded in config_change; the conversations and messages by this module's own
SQL. All of it on the caller's Connection, in the caller's transaction: this
module neither commits nor rolls back. What only a service can check on the
way (the vault's key) is raised after earlier writes, and is the caller's to
roll back. No message or result here carries the business token or any
message's text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.tenancy import db, service
from app.tenancy.models import Channel, CustomerConversation

# The workbench acceptance tenant.
SLUG = "workbench-acceptance"
NAME = "工作台验收"
HANDOVER = service.WORKBENCH

# Fake, and plain to see: Meta's ids do not start with 0, and no country has 999.
PHONE_NUMBER_ID = "0000000910001"
WABA_ID = "0000000910002"
DISPLAY_NUMBER = "99900091001"
# ASCII letters, digits and hyphens only, so a request header takes it and Meta refuses it.
BUSINESS_TOKEN = "PLACEHOLDER-not-a-real-business-token"

# How long before the run each customer last wrote: the 24-hour window is closed.
LAST_WROTE_BEFORE = timedelta(days=3)

# chat_messages' values for a WhatsApp text, as app.services.audit writes them.
MESSAGE_CHANNEL = "whatsapp"
TEXT = "text"
USER = "user"
ASSISTANT = "assistant"
# With the AI, and no round (DESIGN_WORKBENCH.md 5.8).
AI = "ai"

CONVERSATION = CustomerConversation.__table__
CHANNEL = Channel.__table__
# Not in the models (migrations/env.py): only the columns written and read here.
MESSAGES = sa.table(
    "chat_messages",
    sa.column("id"),
    sa.column("conversation_id"),
    sa.column("key_id"),
    sa.column("channel"),
    sa.column("bot_id"),
    sa.column("role"),
    sa.column("content"),
    sa.column("source"),
    sa.column("created_at"),
    sa.column("tenant_id"),
    sa.column("channel_id"),
    sa.column("customer_ref"),
)

# What became of each part.
CREATED = "created"
KEPT = "kept"
REFRESHED = "refreshed"
# A conversation whose row was there and its messages not: they were written again.
REFILLED = "refilled"
# A conversation whose messages were there and its row not: the row was made again.
RECREATED = "recreated"


@dataclass(frozen=True)
class Line:
    """One message: who wrote it, its text, and when, in seconds from the customer's last message."""

    role: str
    content: str = field(repr=False)
    offset: int


@dataclass(frozen=True)
class FakeConversation:
    customer_ref: str
    conversation_id: str
    # Oldest first.
    lines: tuple[Line, ...]


CONVERSATIONS = (
    FakeConversation(
        "ZZ.ACCEPT0001",
        "00000000-0091-4000-8000-000000000001",
        (
            Line(USER, "你好，请问你们周末营业吗？", -400),
            Line(ASSISTANT, "您好！我们周六、周日都营业，时间与平日相同。请问还有什么可以帮您？", -370),
            Line(USER, "我上周订的货还没到，可以帮我查一下吗？", -240),
            Line(ASSISTANT, "可以的。请告诉我您的订单编号，我帮您查看配送进度。", -210),
            Line(USER, "我找不到订单编号了，能请同事帮我看看吗？", 0),
            Line(ASSISTANT, "好的，我已经记下您的问题，稍后会由同事跟进，请留意这里的消息。", 30),
        ),
    ),
    FakeConversation(
        "ZZ.ACCEPT0002",
        "00000000-0091-4000-8000-000000000002",
        (
            Line(USER, "Hi, do you deliver on public holidays?", -420),
            Line(ASSISTANT, "Hello! We deliver every day except on a few major public holidays. Anything else I can help with?", -390),
            Line(USER, "Can I change the delivery time of an order I already placed?", -260),
            Line(ASSISTANT, "Yes, it can be changed up to a day before it is due. Which order would you like to change?", -230),
            Line(USER, "I would rather talk to someone about it, please.", 0),
            Line(ASSISTANT, "Of course. I have noted your request, and a colleague will follow up here shortly.", 25),
        ),
    ),
)


@dataclass(frozen=True)
class Done:
    """One part: what it is, its row's id, what this run did with it, and anything to say of it."""

    what: str
    id: int
    state: str
    # Whether config_change records it.
    recorded: bool = False
    note: str = ""


@dataclass(frozen=True)
class Seeded:
    tenant: Done
    channel: Done
    # In the order of CONVERSATIONS.
    conversations: list[Done]


def _moment(now: object) -> datetime:
    """`now` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(now, datetime) or now.tzinfo is not None:
        raise TypeError("the moment must be a datetime in the container's local time, without a timezone")
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _require_demo_instance(connection: Connection) -> None:
    """The database's own instance record says demo; the process's CHATBOT_ENV is not asked."""
    recorded = db.recorded_env(connection) if db.has_instance_table(connection) else None
    if recorded != service.DEMO:
        where = (
            f"this database has no {db.INSTANCE_TABLE} record" if recorded is None
            else f"this database is the {recorded} instance's"
        )
        raise service.Refused(f"the workbench acceptance tenant is only made in the {service.DEMO} instance; {where}")


def _find_tenant(connection: Connection) -> service.TenantView | None:
    try:
        return service.get_tenant(connection, SLUG)
    except service.NotFound:
        return None


def _has_meta_app(connection: Connection, app_id: str) -> bool:
    return any(app.app_id == app_id for app in service.list_meta_apps(connection))


def _find_channel(connection: Connection) -> tuple[str, service.ChannelView] | None:
    """The slug of the tenant whose channel has the fake phone_number_id, and the channel."""
    for tenant in service.list_tenants(connection):
        for channel in service.list_channels(connection, tenant.slug):
            if channel.phone_number_id == PHONE_NUMBER_ID:
                return tenant.slug, channel
    return None


def _assigns(connection: Connection, channel_id: int) -> bool:
    """The channel's `assignment_enabled`, which its ChannelView does not carry."""
    found = connection.execute(sa.select(CHANNEL.c.assignment_enabled).where(CHANNEL.c.id == channel_id)).scalar_one()
    return bool(found)


def _not_active(what: str, status: str) -> str:
    return "" if status == service.ACTIVE else f"the {what} is {status}, and is left so"


def _check_channel(connection: Connection, tenant: service.TenantView, channel: service.ChannelView, app_id: str) -> None:
    """Refused unless the channel there is still as this module made it, in what matters to it."""
    named = f"the channel with the phone_number_id {PHONE_NUMBER_ID!r}"
    if channel.app_id != app_id:
        raise service.Refused(
            f"{named} is reached through the Meta App {channel.app_id!r}, not {app_id!r}; this command does not move it"
        )
    handover = service.effective_handover(channel.handover, tenant.default_handover)
    if handover != HANDOVER:
        raise service.Refused(
            f"{named} is handed over to {handover}, not the {HANDOVER}: someone has used it for something else, "
            "and this command does not set it back"
        )
    if _assigns(connection, channel.id):
        raise service.Refused(
            f"{named} assigns its conversations: someone has used it for something else, "
            "and this command does not set it back"
        )
    if channel.reply_scope != service.NOBODY:
        raise service.Refused(
            f"{named} answers {channel.reply_scope}, not {service.NOBODY}: someone has used it for something else, "
            "and this command does not set it back"
        )


def _insert_messages(
    connection: Connection, tenant_id: int, channel_id: int, fake: FakeConversation, last_wrote: datetime
) -> datetime:
    """The conversation's messages, oldest first; the moment of the customer's last one."""
    connection.execute(
        MESSAGES.insert(),
        [
            {
                "conversation_id": fake.conversation_id,
                "key_id": fake.customer_ref,
                "channel": MESSAGE_CHANNEL,
                "bot_id": "",
                "role": line.role,
                "content": line.content,
                "source": TEXT,
                "created_at": last_wrote + timedelta(seconds=line.offset),
                "tenant_id": tenant_id,
                "channel_id": channel_id,
                "customer_ref": fake.customer_ref,
            }
            for line in fake.lines
        ],
    )
    return max(last_wrote + timedelta(seconds=line.offset) for line in fake.lines if line.role == USER)


def _conversation(
    connection: Connection, tenant_id: int, channel_id: int, fake: FakeConversation, now: datetime
) -> Done:
    """One fake customer's conversation row and messages, as the module's docstring says."""
    what = f"conversation of {fake.customer_ref!r} on channel {PHONE_NUMBER_ID!r}"
    row = connection.execute(
        sa.select(CONVERSATION)
        .where(CONVERSATION.c.channel_id == channel_id, CONVERSATION.c.customer_ref == fake.customer_ref)
        .with_for_update()
    ).first()
    mine = sa.and_(MESSAGES.c.channel_id == channel_id, MESSAGES.c.customer_ref == fake.customer_ref)
    there = connection.execute(sa.select(sa.func.count()).select_from(MESSAGES).where(mine)).scalar_one()
    if there:
        written = False
        last_wrote = connection.execute(
            sa.select(sa.func.max(MESSAGES.c.created_at)).where(mine, MESSAGES.c.role == USER)
        ).scalar()
    else:
        written = True
        last_wrote = _insert_messages(connection, tenant_id, channel_id, fake, now - LAST_WROTE_BEFORE)

    if row is None:
        conversation_id = connection.execute(
            CONVERSATION.insert().values(
                tenant_id=tenant_id,
                channel_id=channel_id,
                customer_ref=fake.customer_ref,
                state=AI,
                round_no=0,
                last_message_at=now,
                updated_at=now,
                last_customer_message_at=last_wrote,
            )
        ).inserted_primary_key[0]
        return Done(what, conversation_id, CREATED if written else RECREATED)

    # Only ever forward: a row touched since, by a clock ahead of this one, keeps its moment.
    values = {}
    if row.last_message_at is None or row.last_message_at < now:
        values["last_message_at"] = now
    if row.updated_at < now:
        values["updated_at"] = now
    if written:
        values["last_customer_message_at"] = last_wrote
    if values:
        connection.execute(CONVERSATION.update().where(CONVERSATION.c.id == row.id).values(**values))
    if written:
        return Done(what, row.id, REFILLED)
    return Done(what, row.id, REFRESHED if values else KEPT)


def seed(connection: Connection, *, actor: str, app_id: str, now: datetime) -> Seeded:
    """The workbench acceptance tenant, its channel on the Meta App `app_id`, and the fake conversations.

    `now` is the run's moment, in the container's local time. The arguments,
    the instance, the Meta App and what is already there are checked first,
    and nothing is written until they pass.
    """
    actor = service.check_actor(actor)
    app_id = service.check_app_id(app_id)
    now = _moment(now)

    _require_demo_instance(connection)
    if not _has_meta_app(connection, app_id):
        raise service.Refused(
            f"no Meta App has the app_id {app_id!r}: the channel goes on the Demo's own, already in the database, "
            "and this command does not create one"
        )
    tenant = _find_tenant(connection)
    if tenant is not None:
        if tenant.kind != service.DEMO:
            raise service.Refused(
                f"the tenant {SLUG!r} already exists and is {tenant.kind}, not {service.DEMO}; "
                "this command does not change it"
            )
        if tenant.default_handover != HANDOVER:
            raise service.Refused(
                f"the tenant {SLUG!r} hands over to {tenant.default_handover} by default, not the {HANDOVER}: "
                "someone has used it for something else, and this command does not set it back"
            )
    found = _find_channel(connection)
    if found is not None:
        owner, channel = found
        if owner != SLUG:
            raise service.Refused(
                f"the channel with the phone_number_id {PHONE_NUMBER_ID!r} belongs to the tenant {owner!r}, "
                f"not {SLUG!r}; this command does not move it"
            )
        # The channel is the tenant's, so the tenant is there.
        _check_channel(connection, tenant, channel, app_id)

    what = f"tenant {SLUG!r} ({NAME}, {service.DEMO}, default handover {HANDOVER})"
    if tenant is None:
        outcome = service.create_tenant(
            connection, actor=actor, slug=SLUG, name=NAME, kind=service.DEMO, default_handover=HANDOVER
        )
        tenant_id = outcome.id
        tenant_done = Done(what, tenant_id, CREATED, recorded=True)
    else:
        tenant_id = tenant.id
        tenant_done = Done(what, tenant_id, KEPT, note=_not_active("tenant", tenant.status))

    what = f"channel {PHONE_NUMBER_ID!r} (bot selection {service.MENU}, handover {HANDOVER}, answering {service.NOBODY})"
    if found is None:
        outcome = service.create_channel(
            connection,
            actor=actor,
            slug=SLUG,
            app_id=app_id,
            phone_number_id=PHONE_NUMBER_ID,
            waba_id=WABA_ID,
            display_number=DISPLAY_NUMBER,
            business_token=BUSINESS_TOKEN,
            bot_selection=service.MENU,
            coexistence=False,
            handover=HANDOVER,
        )
        channel_id = outcome.id
        channel_done = Done(what, channel_id, CREATED, recorded=True)
    else:
        channel_id = found[1].id
        channel_done = Done(what, channel_id, KEPT, note=_not_active("channel", found[1].status))

    conversations = [_conversation(connection, tenant_id, channel_id, fake, now) for fake in CONVERSATIONS]
    return Seeded(tenant_done, channel_done, conversations)
