"""A channel found by its phone_number_id, with the credentials it sends with (CHAT-TASK-012).

DESIGN.md section 5.2 point 4: a message goes out, and a file comes in, on the
channel's own phone_number_id and business token, not on the process's
WHATSAPP_* settings. `find_channel` reads the channel, its tenant and its Meta
App through the runtime engine of app.tenancy.db, opens the two credentials
with the vault, and keeps the answer -- "no such number" included -- for at
most `CACHE_SECONDS`, so a token changed through the tenant services is used
within that long without a restart.

The statuses are carried as they are and decide nothing here: the webhook
treats a channel that is not active, or whose tenant is not, as no channel
(CHAT-TASK-013).

The channel a turn serves (CHAT-TASK-013, DESIGN.md section 5.2 point 1): the
webhook runs each inbound message inside `serving(channel)`, and a sender given
no channel uses `turn_channel()` -- per turn, a context variable, the way the
outbox and notify keep theirs. `verify_tokens` is every Meta App's verify
token, for the webhook's subscription check; it is not on the channel.

The industry demo channel (CHAT-TASK-014): the one active WhatsApp channel of
the industry demo tenant, whose slug the bots registry names. `demo_channel`
finds it; none, or more than one, is ChannelUnavailable, and only a channel
found is remembered. The web chat, the console, the automatic demo and the
demo data run in a turn on it (CHAT-TASK-015), and the console sends from it.
The customer stores file under the turn's channel, which `filing_channel`
gives them; outside a turn there is none, and they raise.

Whom the AI answers (CHAT-TASK-018): the channel carries its `reply_scope` and
`reply_numbers` as they are, and app.channels.allowlist decides; the numbers
are left out of repr, as the credentials are.

Whether the number is also in the WhatsApp Business app (CHAT-TASK-023): the
channel carries `coexistence`, and the webhook writes a number's sync down only
when it is true.

Who sends management commands (CHAT-TASK-019): the channel carries its
`admin_numbers`, and app.channels.admin_commands decides; left out of repr too.

Whether the channel assigns (CHAT-TASK-062): the channel carries
`assignment_enabled`, and app.workbench.answering reads it to choose the way an
inbound message goes; it is as old as the cached channel.

Whether the channel is linked to the CRM (CHAT-TASK-098, DESIGN_CRM_LINK
section 6.4): the channel carries `crm_linked`, and app.services.crm_events
pushes a linked channel's conversations, and no other channel's, whatever its
handover (CHAT-TASK-158). It is as old as the cached channel too.

Which bot answers (DESIGN.md section 5.1, one bot to a channel): the channel
carries its `bot_selection` and, when that is single, the `bot_key` of its bot;
the webhook reads them. menu is the demo number's alone.

A channel found by its id (CHAT-TASK-064): a sender with no message in hand
knows the conversation's channel by its row's id. `channel_by_id` reads that
row's phone_number_id alone and then asks `find_channel`, so the credentials
are opened in one place and the answer is as old as that cache. No such id is
None; so is a number that, cached, is another channel's by now.

A web chat channel found by its site_key (CHAT-TASK-164, DESIGN_WEB_CHAT.md
4.1 and 4.2): `find_web_channel` reads it on a query of its own, with no Meta
App joined and nothing decrypted -- it has neither -- and keeps the answer for
`CACHE_SECONDS` as `find_channel` does. A site_key not in the form the channel
service makes them is no channel and is not looked up. Its Meta fields
(`phone_number_id`, `app_id` and the two credentials) are empty strings, and
`kind` says it is a web chat channel; the WhatsApp senders refuse it. Its
statuses are carried as they are, as a WhatsApp channel's: the caller decides.
`find_channel` and `channel_by_id` never answer one: it has no
phone_number_id.

A read that fails, or a credential that cannot be opened, raises
ChannelUnavailable and is not remembered: a database that cannot be read is not
a number nobody has. No message or repr here carries a credential or the
database's URL.
"""
from __future__ import annotations

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

import sqlalchemy as sa

from app.bots import registry as bots_registry
from app.tenancy import db as tenancy_db
from app.tenancy import vault
from app.tenancy.models import Bot, Channel, MetaApp, Tenant

# How long one number's channel, once read, is answered from memory.
CACHE_SECONDS = 5.0

# Values of the tenancy tables (app.tenancy.models), spelt here rather than
# taken from the tenancy service, which only the cli and the seed import.
ACTIVE = "active"
WHATSAPP = "whatsapp"
WEBCHAT = "webchat"
# A site_key as the channel service makes them: `ws_` and 24 lowercase hexadecimal digits.
SITE_KEY = re.compile(r"ws_[0-9a-f]{24}")
# The bot selection of a channel answered by one bot, its `bot_key`.
SINGLE = "single"


class ChannelUnavailable(RuntimeError):
    """The channel could not be read or its credentials opened; nothing was sent.

    The cause is kept (`raise ... from`), and the message names neither a
    credential nor the database's URL.
    """


@dataclass(frozen=True)
class ResolvedChannel:
    """One channel as sending and fetching media need it.

    New fields go at the end. The credentials are left out of repr (and so of
    str), so a channel printed into a log or an error does not print them.
    """

    id: int
    phone_number_id: str
    status: str
    tenant_id: int
    tenant_slug: str
    tenant_status: str
    # The Meta App's own id at Meta, not the row's.
    app_id: str
    business_token: str = field(repr=False)
    app_secret: str = field(repr=False)
    # The effective handover (CHAT-TASK-029): the channel's own, else its
    # tenant's default. None only on a channel built without it.
    handover: str | None = None
    # How many messages a day one customer may send on this channel
    # (CHAT-TASK-014). None only on a channel built without it.
    daily_limit: int | None = None
    # Whom the AI answers (CHAT-TASK-018): nobody, listed or everyone. None
    # only on a channel built without it, and answers nobody.
    reply_scope: str | None = None
    # The numbers a listed channel answers, digits only. Left out of repr: a
    # customer's number is personal data.
    reply_numbers: tuple[str, ...] = field(default=(), repr=False)
    # Whether the number is also used in the WhatsApp Business app
    # (CHAT-TASK-023): only then is its sync written down. False on a channel
    # built without it.
    coexistence: bool = False
    # The colleagues' numbers whose messages are management commands
    # (CHAT-TASK-019), digits only; none means nobody's are. Left out of repr,
    # as the reply numbers are.
    admin_numbers: tuple[str, ...] = field(default=(), repr=False)
    # Whether the channel assigns its conversations (CHAT-TASK-062,
    # DESIGN_WORKBENCH.md 5.7). Up to `CACHE_SECONDS` old: it only says which
    # way an inbound message goes, and an assignment checks the channel again
    # under its locks. False on a channel built without it.
    assignment_enabled: bool = False
    # Whether the channel is linked to the CRM (CHAT-TASK-098, DESIGN_CRM_LINK
    # 6.4): its conversations are pushed to the CRM. Up to `CACHE_SECONDS`
    # old, as the rest. False on a channel built without it.
    crm_linked: bool = False
    # Which bot answers: `single`, the one of `bot_key`; `menu`, the one the
    # customer picks. None only on a channel built without it, and is `menu`'s.
    bot_selection: str | None = None
    bot_key: str | None = None
    # Which kind of channel (CHAT-TASK-164): a web chat channel's Meta fields
    # are empty strings, and nothing is sent to Meta on it.
    kind: str = WHATSAPP
    # A web chat channel's own (DESIGN_WEB_CHAT.md 4.1); None, or none, on a
    # WhatsApp channel. The contact number is left out of repr, as the others.
    site_key: str | None = None
    allowed_origins: tuple[str, ...] = ()
    contact_number: str | None = field(default=None, repr=False)
    privacy_url: str | None = None
    site_daily_limit: int | None = None


def _opened(data: bytes, table: str, column: str, owner: str) -> str:
    """The plaintext of one credential; `owner` names its row for the error, as "the channel '...'"."""
    try:
        return vault.decrypt(data, table=table, column=column).plaintext
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"cannot open {table}.{column} of {owner} ({type(error).__name__})"
        ) from error


# A channel's effective handover: its own, else its tenant's default.
_HANDOVER = sa.func.coalesce(Channel.handover, Tenant.default_handover)


def _channel_query() -> sa.Select:
    """Every channel with its tenant and Meta App, in the columns `_resolved` reads."""
    return (
        sa.select(
            Channel.id,
            Channel.phone_number_id,
            Channel.status,
            Tenant.id.label("tenant_id"),
            Tenant.slug,
            Tenant.status.label("tenant_status"),
            MetaApp.app_id,
            Channel.business_token_enc,
            MetaApp.app_secret_enc,
            _HANDOVER.label("handover"),
            Channel.daily_limit,
            Channel.reply_scope,
            Channel.reply_numbers,
            Channel.coexistence,
            Channel.admin_numbers,
            Channel.assignment_enabled,
            Channel.crm_linked,
            Channel.bot_selection,
            Bot.bot_key,
        )
        .join(Tenant, Channel.tenant_id == Tenant.id)
        .join(MetaApp, Channel.meta_app_id == MetaApp.id)
        # Outer: a channel whose customers pick from the menu has no bot.
        .outerjoin(Bot, Channel.bot_id == Bot.id)
    )


def _resolved(row) -> ResolvedChannel:
    """One row of `_channel_query` as a channel, its credentials opened."""
    owner = f"the channel {row.phone_number_id!r}"
    return ResolvedChannel(
        id=row.id,
        phone_number_id=row.phone_number_id,
        status=row.status,
        tenant_id=row.tenant_id,
        tenant_slug=row.slug,
        tenant_status=row.tenant_status,
        app_id=row.app_id,
        business_token=_opened(row.business_token_enc, "channel", "business_token_enc", owner),
        app_secret=_opened(row.app_secret_enc, "meta_app", "app_secret_enc", owner),
        handover=row.handover,
        daily_limit=row.daily_limit,
        reply_scope=row.reply_scope,
        reply_numbers=tuple(str(number) for number in row.reply_numbers or ()),
        coexistence=bool(row.coexistence),
        admin_numbers=tuple(str(number) for number in row.admin_numbers or ()),
        assignment_enabled=bool(row.assignment_enabled),
        crm_linked=bool(row.crm_linked),
        bot_selection=row.bot_selection,
        bot_key=row.bot_key,
    )


def read_channel(phone_number_id: str) -> ResolvedChannel | None:
    """The channel with `phone_number_id`, read now; None when no channel has it."""
    query = _channel_query().where(Channel.phone_number_id == phone_number_id)
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            row = connection.execute(query).first()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise ChannelUnavailable(
            f"cannot read the channel {phone_number_id!r} from the database ({type(error).__name__})"
        ) from error
    if row is None:
        return None
    return _resolved(row)


def _web_channel_query() -> sa.Select:
    """Every web chat channel with its tenant and bot; no Meta App, which it has none of."""
    return (
        sa.select(
            Channel.id,
            Channel.status,
            Tenant.id.label("tenant_id"),
            Tenant.slug,
            Tenant.status.label("tenant_status"),
            _HANDOVER.label("handover"),
            Channel.daily_limit,
            Channel.reply_scope,
            Channel.reply_numbers,
            Channel.coexistence,
            Channel.admin_numbers,
            Channel.assignment_enabled,
            Channel.crm_linked,
            Channel.bot_selection,
            Bot.bot_key,
            Channel.site_key,
            Channel.allowed_origins,
            Channel.contact_number,
            Channel.privacy_url,
            Channel.site_daily_limit,
        )
        .join(Tenant, Channel.tenant_id == Tenant.id)
        .outerjoin(Bot, Channel.bot_id == Bot.id)
        .where(Channel.kind == WEBCHAT)
    )


def _resolved_web(row) -> ResolvedChannel:
    """One row of `_web_channel_query` as a channel, its Meta fields empty."""
    return ResolvedChannel(
        id=row.id,
        phone_number_id="",
        status=row.status,
        tenant_id=row.tenant_id,
        tenant_slug=row.slug,
        tenant_status=row.tenant_status,
        app_id="",
        business_token="",
        app_secret="",
        handover=row.handover,
        daily_limit=row.daily_limit,
        reply_scope=row.reply_scope,
        reply_numbers=tuple(str(number) for number in row.reply_numbers or ()),
        coexistence=bool(row.coexistence),
        admin_numbers=tuple(str(number) for number in row.admin_numbers or ()),
        assignment_enabled=bool(row.assignment_enabled),
        crm_linked=bool(row.crm_linked),
        bot_selection=row.bot_selection,
        bot_key=row.bot_key,
        kind=WEBCHAT,
        site_key=row.site_key,
        allowed_origins=tuple(str(origin) for origin in row.allowed_origins or ()),
        contact_number=row.contact_number,
        privacy_url=row.privacy_url,
        site_daily_limit=row.site_daily_limit,
    )


def read_web_channel(site_key: str) -> ResolvedChannel | None:
    """The web chat channel with `site_key`, read now; None when no channel has it."""
    query = _web_channel_query().where(Channel.site_key == site_key)
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            row = connection.execute(query).first()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise ChannelUnavailable(
            f"cannot read the web chat channel {site_key!r} from the database ({type(error).__name__})"
        ) from error
    if row is None:
        return None
    return _resolved_web(row)


def read_channel_number(channel_id: int) -> str | None:
    """The phone_number_id of the channel with `channel_id`, read now; None when no channel has that id."""
    query = sa.select(Channel.phone_number_id).where(Channel.id == channel_id)
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            return connection.execute(query).scalar()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise ChannelUnavailable(
            f"cannot read the channel {channel_id} from the database ({type(error).__name__})"
        ) from error


def read_demo_channel() -> ResolvedChannel:
    """The industry demo channel, read now.

    The one active WhatsApp channel of the industry demo tenant, if the tenant
    is active. None, or more than one, is ChannelUnavailable: the customers
    filed there are nobody else's to borrow.
    """
    slug = bots_registry.demo_tenant()
    query = (
        _channel_query()
        .where(
            Tenant.slug == slug,
            Channel.kind == WHATSAPP,
            Channel.status == ACTIVE,
            Tenant.status == ACTIVE,
        )
        .order_by(Channel.phone_number_id)
    )
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            rows = connection.execute(query).all()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise ChannelUnavailable(
            f"cannot read the industry demo channel from the database ({type(error).__name__})"
        ) from error
    if not rows:
        raise ChannelUnavailable(f"the tenant {slug!r} has no active WhatsApp channel, or is not active")
    if len(rows) > 1:
        numbers = ", ".join(repr(row.phone_number_id) for row in rows)
        raise ChannelUnavailable(
            f"the tenant {slug!r} has more than one active WhatsApp channel ({numbers}); none is chosen"
        )
    return _resolved(rows[0])


def read_verify_tokens() -> tuple[str, ...]:
    """Every Meta App's verify token, read now, in the order the apps were added."""
    query = sa.select(MetaApp.app_id, MetaApp.verify_token_enc).order_by(MetaApp.id)
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            rows = connection.execute(query).all()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise ChannelUnavailable(
            f"cannot read the Meta Apps from the database ({type(error).__name__})"
        ) from error
    return tuple(
        _opened(row.verify_token_enc, "meta_app", "verify_token_enc", f"the Meta App {row.app_id!r}")
        for row in rows
    )


# A phone_number_id -> when its channel was read (time.monotonic) and what it was.
_cache: dict[str, tuple[float, ResolvedChannel | None]] = {}
# A site_key -> when its web chat channel was read (time.monotonic) and what it was.
_web_cache: dict[str, tuple[float, ResolvedChannel | None]] = {}
# When the verify tokens were read, and what they were; None until they are.
_verify_tokens_cache: tuple[float, tuple[str, ...]] | None = None
# When the industry demo channel was found, and what it was; None until it is.
_demo_cache: tuple[float, ResolvedChannel] | None = None


def clear_cache() -> None:
    """Forget every channel and the verify tokens, so the next lookup reads them again (for tests)."""
    global _verify_tokens_cache, _demo_cache
    _cache.clear()
    _web_cache.clear()
    _verify_tokens_cache = None
    _demo_cache = None


def find_channel(phone_number_id: str) -> ResolvedChannel | None:
    """The channel with `phone_number_id`, read at most `CACHE_SECONDS` ago; None when none has it.

    An empty phone_number_id is no channel's, and is not looked up. Writing an
    answer also drops every expired one, so numbers nobody has, asked for once
    each, do not pile up.
    """
    if not phone_number_id:
        return None
    now = time.monotonic()
    cached = _cache.get(phone_number_id)
    if cached is None or now - cached[0] >= CACHE_SECONDS:
        cached = (now, read_channel(phone_number_id))
        # Copied first: the senders and the webhook call this from several threads.
        for number, (read_at, _) in list(_cache.items()):
            if now - read_at >= CACHE_SECONDS:
                _cache.pop(number, None)
        _cache[phone_number_id] = cached
    return cached[1]


def find_web_channel(site_key: str) -> ResolvedChannel | None:
    """The web chat channel with `site_key`, read at most `CACHE_SECONDS` ago; None when none has it.

    A site_key not in the form `SITE_KEY` is no channel's, and is not looked
    up. Writing an answer drops every expired one, as `find_channel` does.
    """
    if not isinstance(site_key, str) or not SITE_KEY.fullmatch(site_key):
        return None
    now = time.monotonic()
    cached = _web_cache.get(site_key)
    if cached is None or now - cached[0] >= CACHE_SECONDS:
        cached = (now, read_web_channel(site_key))
        for key, (read_at, _) in list(_web_cache.items()):
            if now - read_at >= CACHE_SECONDS:
                _web_cache.pop(key, None)
        _web_cache[site_key] = cached
    return cached[1]


def channel_by_id(channel_id: int) -> ResolvedChannel | None:
    """The channel with `channel_id`: its number read now, the channel as `find_channel` has it.

    None when no channel has the id, or when the channel `find_channel`
    answers for the number is another one -- the number moved between
    channels less than `CACHE_SECONDS` ago. A read that fails is
    ChannelUnavailable, as `find_channel`'s is.
    """
    number = read_channel_number(channel_id)
    if not number:
        return None
    channel = find_channel(number)
    if channel is None or channel.id != channel_id:
        return None
    return channel


def verify_tokens() -> tuple[str, ...]:
    """Every Meta App's verify token, read at most `CACHE_SECONDS` ago."""
    global _verify_tokens_cache
    now = time.monotonic()
    cached = _verify_tokens_cache
    if cached is None or now - cached[0] >= CACHE_SECONDS:
        cached = (now, read_verify_tokens())
        _verify_tokens_cache = cached
    return cached[1]


def demo_channel() -> ResolvedChannel:
    """The industry demo channel, found at most `CACHE_SECONDS` ago.

    Not finding exactly one, like a read that fails, is raised and not
    remembered.
    """
    global _demo_cache
    now = time.monotonic()
    cached = _demo_cache
    if cached is None or now - cached[0] >= CACHE_SECONDS:
        cached = (now, read_demo_channel())
        _demo_cache = cached
    return cached[1]


# The channel the turn in progress serves; None outside one.
_turn_channel: ContextVar[ResolvedChannel | None] = ContextVar("tenancy_turn_channel", default=None)


@contextmanager
def serving(channel: ResolvedChannel | None) -> Iterator[ResolvedChannel | None]:
    """Run the block as a turn on `channel`; None means no turn channel inside it.

    What was set before is back on the way out, however the block ends.
    """
    token = _turn_channel.set(channel)
    try:
        yield channel
    finally:
        _turn_channel.reset(token)


def turn_channel() -> ResolvedChannel | None:
    """The channel the turn in progress serves, or None outside one."""
    return _turn_channel.get()


def filing_channel() -> ResolvedChannel:
    """The channel a customer's record, counts and files are kept under (CHAT-TASK-014).

    The turn's channel, and only that (CHAT-TASK-015): every entry that reads
    or writes a customer runs in a turn on its channel. Outside one is
    ChannelUnavailable, and nothing is guessed.
    """
    channel = turn_channel()
    if channel is None:
        raise ChannelUnavailable(
            "no channel to file the customer under: the caller is not in a turn on any channel"
        )
    return channel
