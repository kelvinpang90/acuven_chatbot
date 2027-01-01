"""Configuring tenants: what Acuven staff do, one function per operation (CHAT-TASK-009).

DESIGN.md section 5.4 and SCHEMA_PHASE0.md sections 2 and 3. The operator
commands (CHAT-010), the Demo tenant's migration (011), the onboarding script
(024) and, later, the customers' own back office all call these, and keep no
rules of their own. CHAT-009 laid the common part -- the actor, the one
refusal, the config_change record -- with the tenant, the Meta App and the
re-encryption of the credentials; CHAT-027 added the bots and the channels on
the same common part. CHAT-TASK-071 added two checks on a handover change,
judged under the same locks (DESIGN_WORKBENCH.md section 9): a channel that
assigns must stay with the workbench (R-9.32), and only a WhatsApp channel can
go to it (D-24). CHAT-TASK-094 added a third: a channel linked to the CRM
stays with the workbench too (DESIGN_CRM_LINK.md section 5); linking and
unlinking are app.workbench.crm_link's. A tenant or channel can be given any
of the models' `HANDOVERS` (section 15 rules 15 and 21): since migration 0014
crm_inbox is not one of them, and no row holds it. CHAT-TASK-173 added one on
a reply scope: a channel answered from the phone app answers everyone only
once a colleague can be told that a customer waits (DESIGN_WAITING_NOTICE.md
section 5), judged as the check before a deploy judges it.

A bot's or a channel's write locks its tenant's row first and only then its own
row, so two operations on one tenant's bots and channels run one after the
other. Once the tenant is locked, every read a rule is judged on -- a bot's
status, a channel still answering with a bot, a Meta App being there -- is a
locking read too: under MySQL's REPEATABLE READ a plain read sees the
transaction's first snapshot, not what another connection has committed since.

Phone numbers are personal data (the design's gate): only their digits are
stored, and no message here quotes one.

Every write runs on the caller's Connection, in the caller's transaction, and
neither commits nor rolls back: the change and its config_change record are
kept or dropped together. A row about to change is read under a row lock
(SELECT ... FOR UPDATE) in the same operation, so what it is compared with is
the row as it is now, not a snapshot the caller's transaction took earlier.
This module only ever inserts into config_change; the rows past their
tenant's retention are deleted by the daily cleanup on the production instance
(app.workbench.retention).

A value that fails its check, or a rule broken, raises `Refused` (or one of its
subclasses) before anything is written, naming what is wrong. The vault's own
errors -- no key configured, a value no key opens -- are not refusals and pass
through as they are.

A credential arrives as a plaintext argument, goes to the vault, and only its
ciphertext is written. No record or message here carries one: in config_change
an encrypted column is only ever the string "changed". Two reads hand one back
for a Graph request (CHAT-030): `check_onboarding` the Meta App's secret and
`channel_access` a channel's business token, each in a field its object's repr
leaves out.

Onboarding a number (CHAT-030) waits on a person and on Graph, so it is split
across transactions: `check_onboarding` judges what can be judged before the
one-time code is spent, `connect_channel` writes the channel once the code is
a token, and judges the tenant again, under its lock. Subscribing a channel
and requesting a coexistence number's sync (CHAT-023) are only recorded here;
the requests themselves are the commands'.

A web chat channel (DESIGN_WEB_CHAT.md section 4.1, CHAT-TASK-162) is found by
its `site_key`, not a phone_number_id, so the operations on a WhatsApp channel
never reach one; it has operations of its own, locking in the same order. Its
bot declares no tool but `request_human_help` (D-4): judged when the channel is
made, when its bot is changed and when a bot one uses is imported again.

A bot listing business system capabilities answers on WhatsApp only while
each of them is given there: in the stored manifest of the tenant's
integration of its kind, not verifying, and one of the catalog pack's three
roles, read now and needing no member (DESIGN_CAPABILITY_PACKS.md 14.5,
CHAT-TASK-245; DESIGN_INTEGRATION.md I-9 before it, CHAT-TASK-188). Any other
keeps it to web chat channels. Judged at both ends, disabled channels and
bots counted, by app.integrations.capabilities' `off_whatsapp`: importing it,
and choosing a WhatsApp channel's bot in `_chosen_bot`; an integration
disabled or a capability not open yet is no matter, as each use is judged
again. A channel's identity token keys are app.integrations.channel_identity's.

A bot whose content is managed on the page (DESIGN_SELF_SERVICE_CONTENT.md
15.6, CHAT-TASK-226) is not imported until it is taken back; handing it over
and taking it back are app.content.service's. Importing's two channel checks
are `check_bot_channels`, which publishing takes too, each refusal of its own
subclass.
"""
from __future__ import annotations

import re
import secrets
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.engine import Connection

from app.bots.registry import BotConfig
from app.services.clock import sql_timestamp
from app.tenancy import db, vault, whatsapp_onboard
from app.tenancy.models import (
    BOT_SELECTIONS,
    CHANNEL_KINDS,
    HANDOVERS,
    ON_OFF,
    PAGE_MANAGED,
    REPLY_SCOPES,
    TENANT_KINDS,
    TENANT_STATUSES,
    WHATSAPP_LINK,
    Bot,
    BotContent,
    ChatbotInstance,
    Channel,
    ConfigChange,
    MetaApp,
    Tenant,
)

TENANT = Tenant.__table__
META_APP = MetaApp.__table__
BOT = Bot.__table__
BOT_CONTENT = BotContent.__table__
CHANNEL = Channel.__table__
CONFIG_CHANGE = ConfigChange.__table__
INSTANCE_TABLE = ChatbotInstance.__tablename__
# The instance record's one row (its CHECK allows no other), which re-encrypting
# is recorded against: the credentials it moves belong to the whole instance.
INSTANCE_ROW = 1

ACTOR_CHARS = CONFIG_CHANGE.c.actor.type.length
SLUG_CHARS = TENANT.c.slug.type.length
TENANT_NAME_CHARS = TENANT.c.name.type.length
APP_ID_CHARS = META_APP.c.app_id.type.length
APP_NAME_CHARS = META_APP.c.name.type.length
DEFAULT_RETENTION_MONTHS = 12
# What SMALLINT UNSIGNED holds; no tighter limit is set here.
MAX_RETENTION_MONTHS = 65535
# A new tenant's status: always this, never an argument.
ACTIVE = "active"
# The tenant kind that only the demo instance may have, and that instance's name.
DEMO = "demo"
DEFAULT_RECENT = 50
MAX_RECENT = 500
# What an encrypted column records in `changes`, in place of any value.
CHANGED = "changed"
ER_DUP_ENTRY = 1062

BOT_KEY_CHARS = BOT.c.bot_key.type.length
META_ID_CHARS = CHANNEL.c.phone_number_id.type.length
WHATSAPP, WEBCHAT = CHANNEL_KINDS
SINGLE, MENU = BOT_SELECTIONS
# The handover whose channels can assign their conversations (R-9.1, R-9.32).
WORKBENCH = "workbench"
# The handover whose colleagues are told on WhatsApp that a customer waits (DESIGN_WAITING_NOTICE.md).
PHONE_APP = "phone_app"
DISABLED = "disabled"
# A new channel answers nobody until someone sets who (R-6.2).
NOBODY = "nobody"
EVERYONE = "everyone"
DEFAULT_DAILY_LIMIT = 100
# What INT UNSIGNED holds; no tighter limit is set here.
MAX_DAILY_LIMIT = 4294967295
MIN_NUMBER_DIGITS = 8
MAX_NUMBER_DIGITS = 15
# A web chat channel's whole site, each day (K-5): in the code, not the column's default.
DEFAULT_SITE_DAILY_LIMIT = 1000
MAX_ORIGINS = 10
PRIVACY_URL_CHARS = CHANNEL.c.privacy_url.type.length
# The one tool a web chat channel's bot may declare (D-4).
WEB_CHAT_TOOLS = ("request_human_help",)
# Where a bot's configuration lists the business system capabilities it uses,
# which keep it to web chat channels unless each is given on WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5).
BOT_CAPABILITIES = "capabilities"
SITE_KEY_PREFIX = "ws_"
SITE_KEY_HEX_DIGITS = 24
# The one host the demo instance also takes over http, for a local test page (section 4.1).
LOCALHOST = "localhost"

# ASCII only: `[a-z0-9]` rather than `\w` or `\d`, which take other scripts' letters and digits.
SLUG = re.compile(rf"[a-z0-9][a-z0-9-]{{0,{SLUG_CHARS - 1}}}")
APP_ID = re.compile(rf"[0-9]{{1,{APP_ID_CHARS}}}")
META_ID = re.compile(rf"[0-9]{{1,{META_ID_CHARS}}}")
BOT_KEY = re.compile(rf"[a-z0-9_-]{{1,{BOT_KEY_CHARS}}}")
# The country code first, as Meta's callbacks carry it: `+60 12-345 6789` is 60123456789.
NUMBER = re.compile(rf"[1-9][0-9]{{{MIN_NUMBER_DIGITS - 1},{MAX_NUMBER_DIGITS - 1}}}")
# What people write around a number's digits, and is taken out before it is checked.
NUMBER_PUNCTUATION = str.maketrans("", "", " +-()")
# Control, format (zero-width and the like) and lone surrogates.
REFUSED_CATEGORIES = ("Cc", "Cf", "Cs")
SITE_KEY = re.compile(rf"{SITE_KEY_PREFIX}[0-9a-f]{{{SITE_KEY_HEX_DIGITS}}}")
# An origin once lowercased: a scheme, a host and an optional port, and nothing after them.
ORIGIN = re.compile(r"(?P<scheme>[a-z]+)://(?P<host>[^/:?#@\\]*)(?::(?P<port>[0-9]*))?")
# An ASCII domain name; a label of other scripts is written in punycode (`xn--`).
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
MAX_DOMAIN_CHARS = 253
PORT = re.compile(r"[1-9][0-9]{0,4}")
MAX_PORT = 65535
DEFAULT_HTTPS_PORT = "443"


class Refused(Exception):
    """The operation was refused and nothing was written; the message names what is wrong."""


class NotFound(Refused):
    """No row has the slug, app_id, bot_key, phone_number_id or site_key given."""


class AlreadyExists(Refused):
    """A row already has the slug, app_id, phone_number_id or site_key given."""


class WebChatToolsRefused(Refused):
    """A bot a web chat channel answers with would declare a tool it may not (D-4)."""


class WhatsAppCapabilitiesRefused(Refused):
    """A bot that could answer on WhatsApp would list a capability not given there (DESIGN_CAPABILITY_PACKS.md 14.5)."""


@dataclass(frozen=True)
class Outcome:
    """What a write did: the row's primary key, and whether it changed (and so was recorded)."""

    id: int
    changed: bool


@dataclass(frozen=True)
class Reencrypted:
    """For each `table.column`, rows re-encrypted and rows already on the current key."""

    columns: dict[str, vault.Tally]
    changed: bool


@dataclass
class KeyCount:
    """One column's rows by the key that opens them; `unreadable`: neither configured key does."""

    current: int = 0
    previous: int = 0
    unreadable: int = 0


@dataclass(frozen=True)
class TenantView:
    id: int
    slug: str
    name: str
    kind: str
    status: str
    default_handover: str
    retention_months: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MetaAppView:
    """A Meta App without its credentials: only whether each one is there."""

    id: int
    app_id: str
    name: str
    has_app_secret: bool
    has_verify_token: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ChangeView:
    id: int
    tenant_id: int | None
    actor: str
    action: str
    target_type: str
    target_id: int
    changes: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class BotView:
    id: int
    bot_key: str
    status: str
    config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ChannelView:
    """A channel without its business token: only whether one is there.

    `app_id` is the Meta App's, `bot_key` the bot's it answers with (None for a menu),
    `crm_linked` whether it is linked to the CRM (DESIGN_CRM_LINK.md section 5).
    A web chat channel has none of the Meta fields and the last five, which a
    WhatsApp channel has none of (DESIGN_WEB_CHAT.md section 4.1).
    `knows_members` is whether it has an identity token key (DESIGN_INTEGRATION.md
    15.9), never the key.
    """

    id: int
    kind: str
    app_id: str | None
    phone_number_id: str | None
    waba_id: str | None
    display_number: str | None
    has_business_token: bool
    coexistence: bool
    reply_scope: str
    reply_numbers: list[str]
    admin_numbers: list[str]
    daily_limit: int
    handover: str | None
    verification: str | None
    bot_selection: str
    bot_key: str | None
    status: str
    created_at: datetime
    updated_at: datetime
    crm_linked: bool = False
    site_key: str | None = None
    allowed_origins: list[str] | None = None
    contact_number: str | None = None
    privacy_url: str | None = None
    site_daily_limit: int | None = None
    knows_members: bool = False


@dataclass(frozen=True)
class WebChannel:
    """What `create_web_channel` made: the channel's id and the site_key its pages are embedded with."""

    id: int
    site_key: str


@dataclass(frozen=True)
class Onboarding:
    """What a number's onboarding needs before its code is exchanged: the Meta App's secret."""

    # repr=False: an object printed into a log must not print the credential.
    app_secret: str = field(repr=False)


@dataclass(frozen=True)
class ChannelAccess:
    """What a Graph request for a channel needs: its business token and its WABA's id."""

    business_token: str = field(repr=False)
    waba_id: str


@dataclass(frozen=True)
class Connected:
    """What `connect_channel` did: created the channel, or replaced its business token, and how it is now."""

    id: int
    created: bool
    status: str
    reply_scope: str


# --- checks, without a database


def check_actor(actor: object) -> str:
    """Who is making the change, without surrounding whitespace."""
    if not isinstance(actor, str) or not actor.strip():
        raise Refused("the actor is required: say who is making this change")
    actor = actor.strip()
    if len(actor) > ACTOR_CHARS:
        raise Refused(f"the actor is at most {ACTOR_CHARS} characters; this one is {len(actor)}")
    return actor


def check_slug(slug: object) -> str:
    if not isinstance(slug, str) or not SLUG.fullmatch(slug):
        raise Refused(
            f"the slug must be 1 to {SLUG_CHARS} lowercase letters, digits and hyphens, "
            f"starting with a letter or a digit; got {slug!r}"
        )
    return slug


def check_name(name: object, what: str, limit: int) -> str:
    """`name` without surrounding whitespace, which is what is stored."""
    if not isinstance(name, str):
        raise Refused(f"the {what} must be text")
    name = name.strip()
    if not 1 <= len(name) <= limit:
        raise Refused(
            f"the {what} must be 1 to {limit} characters without surrounding whitespace; "
            f"it is {len(name)}"
        )
    return name


def check_choice(value: object, choices: tuple[str, ...], what: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise Refused(f"the {what} must be one of {', '.join(choices)}; got {value!r}")
    return value


def check_retention_months(months: object) -> int:
    # bool is an int to Python, and True is not a number of months.
    whole = isinstance(months, int) and not isinstance(months, bool)
    if not whole or not 1 <= months <= MAX_RETENTION_MONTHS:
        raise Refused(
            f"the retention must be a whole number of months from 1 to {MAX_RETENTION_MONTHS}; "
            f"got {months!r}"
        )
    return months


def check_app_id(app_id: object) -> str:
    if not isinstance(app_id, str) or not APP_ID.fullmatch(app_id):
        raise Refused(f"a Meta app_id is 1 to {APP_ID_CHARS} digits; got {app_id!r}")
    return app_id


def check_credential(value: object, what: str) -> str:
    """A credential the vault will take. The messages never quote it."""
    if not isinstance(value, str):
        raise Refused(f"the {what} must be text")
    if not value:
        raise Refused(f"the {what} cannot be empty")
    for char in value:
        if char.isspace():
            raise Refused(f"the {what} cannot contain whitespace")
        if unicodedata.category(char) in REFUSED_CATEGORIES:
            raise Refused(f"the {what} cannot contain control or invisible characters")
    size = len(value.encode("utf-8"))
    if size > vault.MAX_PLAINTEXT_BYTES:
        raise Refused(
            f"the {what} is at most {vault.MAX_PLAINTEXT_BYTES} bytes in UTF-8; this one is {size}"
        )
    return value


def check_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RECENT:
        raise Refused(f"the number of changes to list must be 1 to {MAX_RECENT}; got {limit!r}")
    return limit


def check_meta_id(value: object, what: str) -> str:
    """A phone_number_id or a waba_id, as Meta gives it."""
    if not isinstance(value, str) or not META_ID.fullmatch(value):
        raise Refused(f"a {what} is 1 to {META_ID_CHARS} digits; got {value!r}")
    return value


def check_number(number: object, what: str) -> str:
    """A phone number's digits, which is what is stored. The messages never quote it."""
    if not isinstance(number, str):
        raise Refused(f"the {what} must be text")
    digits = number.translate(NUMBER_PUNCTUATION)
    if not NUMBER.fullmatch(digits):
        raise Refused(
            f"the {what} must be {MIN_NUMBER_DIGITS} to {MAX_NUMBER_DIGITS} digits, the country "
            "code first and not starting with 0, once spaces, '+', hyphens and brackets are taken out"
        )
    return digits


def check_numbers(numbers: object, what: str) -> list[str]:
    """Each number's digits, in the order given, each one once. Empty is a list too."""
    # A string is a sequence as well, of characters: not what is meant.
    if not isinstance(numbers, (list, tuple)):
        raise Refused(f"the {what} must be a list of phone numbers")
    kept: list[str] = []
    for position, number in enumerate(numbers, 1):
        digits = check_number(number, f"number {position} of the {what}")
        if digits not in kept:
            kept.append(digits)
    return kept


def check_daily_limit(limit: object) -> int:
    whole = isinstance(limit, int) and not isinstance(limit, bool)
    if not whole or not 1 <= limit <= MAX_DAILY_LIMIT:
        raise Refused(
            f"the daily limit must be a whole number from 1 to {MAX_DAILY_LIMIT}; got {limit!r}"
        )
    return limit


def check_flag(value: object, what: str) -> bool:
    # 1 and "yes" are not taken for True: a flag is said as one.
    if not isinstance(value, bool):
        raise Refused(f"{what} must be true or false; got {value!r}")
    return value


def check_handover(handover: object) -> str | None:
    """A channel's own handover, or None for its tenant's default."""
    return None if handover is None else check_choice(handover, HANDOVERS, "channel handover")


def workbench_allowed(kind: str) -> bool:
    """Whether a channel of `kind` may be handed over to the workbench (D-24): only WhatsApp's, for now.

    A channel of another kind -- the web channel comes before the workbench
    takes it -- would leave the person the customer asked for with no one to see it.
    """
    return kind == WHATSAPP


def effective_handover(channel_handover: str | None, default_handover: str) -> str:
    """A channel's handover: its own, or its tenant's default when it has none (Q-03)."""
    return default_handover if channel_handover is None else channel_handover


def check_bot_key(bot_key: object) -> str:
    if not isinstance(bot_key, str) or not BOT_KEY.fullmatch(bot_key):
        raise Refused(
            f"a bot_key is 1 to {BOT_KEY_CHARS} lowercase letters, digits, underscores and "
            f"hyphens; got {bot_key!r}"
        )
    return bot_key


def check_bot_config(config: object) -> tuple[str, dict[str, Any]]:
    """The bot_key, its configuration's `id`, and every field of the checked `BotConfig`."""
    if isinstance(config, BotConfig):
        # Checked again: a model's fields can have been assigned since it was made.
        config = config.model_dump()
    try:
        bot = BotConfig.model_validate(config)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in problem['loc']) or 'the configuration'}: {problem['msg']}"
            for problem in error.errors()
        )
        raise Refused(f"the bot configuration is not a valid BotConfig: {problems}") from None
    return check_bot_key(bot.id), bot.model_dump(mode="json")


def check_bot_tools(config: object, env: str) -> tuple[str, dict[str, Any]]:
    """`check_bot_config`'s result, once every tool the bot declares is in the instance `env`'s catalogue.

    The same check the app makes at start and at each call (CHAT-TASK-027), made
    here so a bot the instance could not run is refused before it is written.
    """
    # Imported here: at the top it would pull every tool and the sending modules
    # into the operator commands.
    from app.tools.registry import check_tools

    bot_key, stored = check_bot_config(config)
    try:
        check_tools(BotConfig.model_validate(stored), env)
    except ValueError as error:
        raise Refused(str(error)) from None
    return bot_key, stored


def check_bot_choice(bot_selection: object, bot_key: object) -> tuple[str, str | None]:
    """How a channel chooses its bot: one bot_key with `single`, none with `menu`."""
    bot_selection = check_choice(bot_selection, BOT_SELECTIONS, "bot selection")
    if bot_selection == SINGLE:
        if bot_key is None:
            raise Refused(f"a channel with bot selection {SINGLE} needs the bot_key of its bot")
        return bot_selection, check_bot_key(bot_key)
    if bot_key is not None:
        raise Refused(f"a channel with bot selection {MENU} has no bot of its own; give no bot_key")
    return bot_selection, None


def new_site_key() -> str:
    """A web chat channel's public identifier: `ws_` and 24 random hexadecimal digits."""
    return SITE_KEY_PREFIX + secrets.token_hex(SITE_KEY_HEX_DIGITS // 2)


def check_site_key(site_key: object) -> str:
    """A site_key as `new_site_key` makes them; any other is not found, without being quoted."""
    if not isinstance(site_key, str) or not SITE_KEY.fullmatch(site_key):
        raise NotFound(
            f"no web chat channel has the site_key given: a site_key is {SITE_KEY_PREFIX} and "
            f"{SITE_KEY_HEX_DIGITS} lowercase hexadecimal digits"
        )
    return site_key


def _is_domain(host: str) -> bool:
    """An ASCII domain name, not an IP address: an IPv4 address's last label is all digits."""
    labels = host.split(".")
    return (
        len(host) <= MAX_DOMAIN_CHARS
        and all(DOMAIN_LABEL.fullmatch(label) for label in labels)
        and not labels[-1].isdigit()
    )


def check_origin(origin: object, what: str, demo: bool) -> str:
    """An origin as stored: `https://host[:port]` lowercased and without the default port.

    With `demo`, `http://localhost:port` too, kept with its port as written.
    """
    if not isinstance(origin, str):
        raise Refused(f"{what} must be text")
    if not origin.isascii():
        raise Refused(
            f"{what} must be ASCII: write a domain name of other scripts in punycode (xn--...); got {origin!r}"
        )
    found = ORIGIN.fullmatch(origin.lower())
    if found is None or "*" in origin:
        raise Refused(
            f"{what} must be exactly https://host or https://host:port, with no wildcard, path, query, "
            f"user or trailing slash; got {origin!r}"
        )
    scheme, host, port = found["scheme"], found["host"], found["port"]
    if port is not None and not (PORT.fullmatch(port) and int(port) <= MAX_PORT):
        raise Refused(f"{what} has a port that is not 1 to {MAX_PORT}, written without leading zeros; got {origin!r}")
    if scheme == "http" and demo and host == LOCALHOST:
        if port is None:
            raise Refused(f"{what} is http://{LOCALHOST} without a port: write the port it is served on")
        return f"{scheme}://{host}:{port}"
    if scheme != "https":
        local = f"; only the {DEMO} instance also takes http://{LOCALHOST}:port" if scheme == "http" else ""
        raise Refused(f"{what} must be https{local}; got {origin!r}")
    if not _is_domain(host):
        raise Refused(f"{what} must name its host by an ASCII domain name, not an IP address; got {origin!r}")
    if port is None or port == DEFAULT_HTTPS_PORT:
        return f"https://{host}"
    return f"https://{host}:{port}"


def check_origins(origins: object, demo: bool) -> list[str]:
    """The sites that may embed a web chat channel, each as `check_origin` stores it, in the order given.

    Two that come to the same site once stored are refused, not merged.
    """
    if not isinstance(origins, (list, tuple)):
        raise Refused("the allowed origins must be a list of origins")
    if not 1 <= len(origins) <= MAX_ORIGINS:
        raise Refused(f"the allowed origins must be 1 to {MAX_ORIGINS}; there are {len(origins)}")
    kept: list[str] = []
    for position, origin in enumerate(origins, 1):
        stored = check_origin(origin, f"origin {position} of the allowed origins", demo)
        if stored in kept:
            raise Refused(
                f"origin {position} of the allowed origins is origin {kept.index(stored) + 1} again: {stored!r}"
            )
        kept.append(stored)
    return kept


def check_privacy_url(url: object) -> str:
    """The privacy policy's https address, as given."""
    if not isinstance(url, str):
        raise Refused("the privacy URL must be text")
    if not 1 <= len(url) <= PRIVACY_URL_CHARS:
        raise Refused(f"the privacy URL must be 1 to {PRIVACY_URL_CHARS} characters; it is {len(url)}")
    if any(char.isspace() or unicodedata.category(char) in REFUSED_CATEGORIES for char in url):
        raise Refused("the privacy URL cannot contain whitespace, control or invisible characters")
    try:
        parts = urlsplit(url)
        # `port` is read here: a port that is not a number raises ValueError.
        https = parts.scheme == "https" and bool(parts.hostname) and parts.port != 0
    except ValueError:
        https = False
    if not https:
        raise Refused(f"the privacy URL must be an https address; got {url!r}")
    if "@" in parts.netloc:
        raise Refused("the privacy URL cannot carry a user or password")
    return url


def check_site_daily_limit(limit: object) -> int:
    whole = isinstance(limit, int) and not isinstance(limit, bool)
    if not whole or not 1 <= limit <= MAX_DAILY_LIMIT:
        raise Refused(
            f"the site daily limit must be a whole number from 1 to {MAX_DAILY_LIMIT}; got {limit!r}"
        )
    return limit


def web_chat_refused_tools(config: dict[str, Any]) -> list[str]:
    """The tools a stored bot configuration declares that a web chat channel's bot may not (D-4), each once."""
    refused: list[str] = []
    for tool in config.get("tools") or []:
        if tool not in WEB_CHAT_TOOLS and tool not in refused:
            refused.append(tool)
    return refused


def bot_capabilities(config: object) -> list[str]:
    """The business system capabilities a stored bot configuration lists, each once (DESIGN_INTEGRATION.md 15.9).

    Guarded as the configuration is read when it is used: one stored before
    the field, or not a list, lists none, and an entry that is not text is skipped.
    """
    listed = config.get(BOT_CAPABILITIES) if isinstance(config, dict) else None
    if not isinstance(listed, list):
        return []
    return list(dict.fromkeys(name for name in listed if isinstance(name, str)))


# --- writing


def _is_encrypted(column: str) -> bool:
    return column.endswith(vault.ENC_SUFFIX)


def _created(values: dict[str, Any]) -> dict[str, Any]:
    """`changes` for a new row: every column this operation wrote, from nothing."""
    return {
        column: CHANGED if _is_encrypted(column) else {"from": None, "to": value}
        for column, value in values.items()
    }


def _differences(row: sa.Row, values: dict[str, Any]) -> dict[str, Any]:
    """`changes` for the columns of `values` whose value is not what `row` has."""
    current = row._mapping
    return {
        column: {"from": current[column], "to": value}
        for column, value in values.items()
        if current[column] != value
    }


def _record(
    connection: Connection,
    *,
    actor: str,
    action: str,
    target_type: str,
    target_id: int,
    tenant_id: int | None,
    changes: dict[str, Any],
    at: str,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=action,
            target_type=target_type,
            target_id=target_id,
            changes=changes,
            created_at=at,
        )
    )


def _insert(connection: Connection, table: sa.Table, values: dict[str, Any], unique: str, taken: str) -> int:
    """The new row's id; AlreadyExists, saying `taken`, when `unique` refuses it."""
    try:
        return connection.execute(table.insert().values(**values)).inserted_primary_key[0]
    except sa.exc.IntegrityError as error:
        # MySQL's message quotes the duplicate and the statement would carry
        # every value: neither is passed on, so `from None`.
        if error.orig.args[:1] == (ER_DUP_ENTRY,) and unique in str(error.orig):
            raise AlreadyExists(taken) from None
        raise


def _seal(plaintext: str, column: sa.Column) -> bytes:
    return vault.encrypt(plaintext, table=column.table.name, column=column.name)


def _lock_tenant(connection: Connection, slug: str) -> sa.Row:
    row = connection.execute(sa.select(TENANT).where(TENANT.c.slug == slug).with_for_update()).first()
    if row is None:
        raise NotFound(f"no tenant has the slug {slug!r}")
    return row


def _lock_meta_app(connection: Connection, app_id: str) -> int:
    found = connection.execute(
        sa.select(META_APP.c.id).where(META_APP.c.app_id == app_id).with_for_update()
    ).scalar()
    if found is None:
        raise NotFound(f"no Meta App has the app_id {app_id!r}")
    return found


def _recorded_instance(connection: Connection) -> str | None:
    """The instance the database's own record names, or None without one; CHATBOT_ENV is not asked."""
    return db.recorded_env(connection) if db.has_instance_table(connection) else None


def _require_demo_instance(connection: Connection) -> None:
    """The database's own instance record says demo; the process's CHATBOT_ENV is not asked."""
    recorded = _recorded_instance(connection)
    if recorded != DEMO:
        where = (
            f"this database has no {INSTANCE_TABLE} record" if recorded is None
            else f"this database is the {recorded} instance's"
        )
        raise Refused(f"a {DEMO} tenant can only be created in the {DEMO} instance; {where}")


def create_tenant(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    name: str,
    kind: str,
    default_handover: str,
    retention_months: int = DEFAULT_RETENTION_MONTHS,
) -> Outcome:
    """A new tenant, always active. Every column is written here, none left to its default."""
    actor = check_actor(actor)
    values = {
        "slug": check_slug(slug),
        "name": check_name(name, "tenant name", TENANT_NAME_CHARS),
        "kind": check_choice(kind, TENANT_KINDS, "tenant kind"),
        "status": ACTIVE,
        "default_handover": check_choice(default_handover, HANDOVERS, "default handover"),
        "retention_months": check_retention_months(retention_months),
    }
    if values["kind"] == DEMO:
        _require_demo_instance(connection)
    at = sql_timestamp()
    tenant_id = _insert(
        connection,
        TENANT,
        {**values, "created_at": at, "updated_at": at},
        "uq_tenant_slug",
        f"a tenant with the slug {slug!r} already exists",
    )
    _record(
        connection,
        actor=actor,
        action="tenant.create",
        target_type=TENANT.name,
        target_id=tenant_id,
        tenant_id=tenant_id,
        changes=_created(values),
        at=at,
    )
    return Outcome(tenant_id, True)


def _change_tenant(
    connection: Connection,
    actor: str,
    slug: str,
    operation: str,
    values: dict[str, Any],
    judge: Callable[[Connection, sa.Row], None] | None = None,
) -> Outcome:
    """The tenant's columns set to `values` and recorded; `judge`, under the tenant's lock, may refuse a change first."""
    row = _lock_tenant(connection, slug)
    changes = _differences(row, values)
    if not changes:
        return Outcome(row.id, False)
    if judge is not None:
        judge(connection, row)
    at = sql_timestamp()
    connection.execute(
        TENANT.update()
        .where(TENANT.c.id == row.id)
        .values(**{column: values[column] for column in changes}, updated_at=at)
    )
    _record(
        connection,
        actor=actor,
        action=f"{TENANT.name}.{operation}",
        target_type=TENANT.name,
        target_id=row.id,
        tenant_id=row.id,
        changes=changes,
        at=at,
    )
    return Outcome(row.id, True)


def set_tenant_status(connection: Connection, *, actor: str, slug: str, status: str) -> Outcome:
    """Any of the three statuses from any other. What a status does at run time is not decided here."""
    actor = check_actor(actor)
    values = {"status": check_choice(status, TENANT_STATUSES, "tenant status")}
    return _change_tenant(connection, actor, check_slug(slug), "set_status", values)


def _refuse_handover(
    whose: str, kind: str, assignment_enabled: bool, crm_linked: bool, before: str, after: str
) -> None:
    """Refused when a channel's handover, as it takes effect, goes from `before` to `after` against R-9.32 or D-24,
    or ends up other than the workbench while the channel is linked to the CRM (DESIGN_CRM_LINK.md section 5, L-1).

    Otherwise staying what it is never is: only a change is judged.
    """
    if crm_linked and after != WORKBENCH:
        raise Refused(
            f"{whose} is linked to the CRM: switch its CRM link off first, which sets the handover it is to "
            f"have, before its handover becomes {after}"
        )
    if after == before:
        return
    if assignment_enabled and after != WORKBENCH:
        raise Refused(
            f"{whose} assigns its conversations: switch its assignment off "
            f"(assignment disable) before its handover becomes {after}"
        )
    if after == WORKBENCH and not workbench_allowed(kind):
        raise Refused(f"{whose} is a {kind} channel: only a {WHATSAPP} channel can be handed over to the {WORKBENCH}")


def set_tenant_default_handover(
    connection: Connection, *, actor: str, slug: str, default_handover: str
) -> Outcome:
    """Refused when a channel following the default would end up against R-9.32 or D-24, or off the workbench
    while linked to the CRM, naming the channel.

    Only the channels without a handover of their own follow it; they are read
    under a shared lock, after the tenant's.
    """
    actor = check_actor(actor)
    values = {"default_handover": check_choice(default_handover, HANDOVERS, "default handover")}

    def judge(connection: Connection, tenant: sa.Row) -> None:
        following = connection.execute(
            sa.select(CHANNEL.c.phone_number_id, CHANNEL.c.kind, CHANNEL.c.assignment_enabled, CHANNEL.c.crm_linked)
            .where(CHANNEL.c.tenant_id == tenant.id, CHANNEL.c.handover.is_(None))
            .order_by(CHANNEL.c.id)
            .with_for_update(read=True)
        ).all()
        for channel in following:
            _refuse_handover(
                f"the channel with the phone_number_id {channel.phone_number_id!r}, which follows the default of "
                f"the tenant {tenant.slug!r},",
                channel.kind,
                bool(channel.assignment_enabled),
                bool(channel.crm_linked),
                tenant.default_handover,
                values["default_handover"],
            )

    return _change_tenant(connection, actor, check_slug(slug), "set_default_handover", values, judge)


def set_tenant_retention_months(
    connection: Connection, *, actor: str, slug: str, retention_months: int
) -> Outcome:
    actor = check_actor(actor)
    values = {"retention_months": check_retention_months(retention_months)}
    return _change_tenant(connection, actor, check_slug(slug), "set_retention_months", values)


def create_meta_app(
    connection: Connection, *, actor: str, app_id: str, name: str, app_secret: str, verify_token: str
) -> Outcome:
    """A new Meta App, its two credentials encrypted by the vault."""
    actor = check_actor(actor)
    app_id = check_app_id(app_id)
    name = check_name(name, "Meta App name", APP_NAME_CHARS)
    app_secret = check_credential(app_secret, "app secret")
    verify_token = check_credential(verify_token, "verify token")
    values = {
        "app_id": app_id,
        "name": name,
        "app_secret_enc": _seal(app_secret, META_APP.c.app_secret_enc),
        "verify_token_enc": _seal(verify_token, META_APP.c.verify_token_enc),
    }
    at = sql_timestamp()
    app = _insert(
        connection,
        META_APP,
        {**values, "created_at": at, "updated_at": at},
        "uq_meta_app_app_id",
        f"a Meta App with the app_id {app_id!r} already exists",
    )
    _record(
        connection,
        actor=actor,
        action="meta_app.create",
        target_type=META_APP.name,
        target_id=app,
        tenant_id=None,
        changes=_created(values),
        at=at,
    )
    return Outcome(app, True)


def _replace_credential(
    connection: Connection, actor: str, app_id: str, column: sa.Column, plaintext: str, operation: str
) -> Outcome:
    """Always a change: the old value is not decrypted to compare."""
    app = _lock_meta_app(connection, app_id)
    sealed = _seal(plaintext, column)
    at = sql_timestamp()
    connection.execute(
        META_APP.update().where(META_APP.c.id == app).values(**{column.name: sealed}, updated_at=at)
    )
    _record(
        connection,
        actor=actor,
        action=f"{META_APP.name}.{operation}",
        target_type=META_APP.name,
        target_id=app,
        tenant_id=None,
        changes={column.name: CHANGED},
        at=at,
    )
    return Outcome(app, True)


def set_meta_app_secret(connection: Connection, *, actor: str, app_id: str, app_secret: str) -> Outcome:
    actor = check_actor(actor)
    app_id = check_app_id(app_id)
    app_secret = check_credential(app_secret, "app secret")
    return _replace_credential(
        connection, actor, app_id, META_APP.c.app_secret_enc, app_secret, "set_app_secret"
    )


def set_meta_app_verify_token(
    connection: Connection, *, actor: str, app_id: str, verify_token: str
) -> Outcome:
    actor = check_actor(actor)
    app_id = check_app_id(app_id)
    verify_token = check_credential(verify_token, "verify token")
    return _replace_credential(
        connection, actor, app_id, META_APP.c.verify_token_enc, verify_token, "set_verify_token"
    )


def reencrypt_credentials(connection: Connection, *, actor: str) -> Reencrypted:
    """Every credential the previous key opens, moved onto the current one (`vault.reencrypt`).

    Refused unless a previous key is configured: without one there is nothing
    to move, and a run would report every row current -- exactly what a
    finished rotation reports, when in fact the new setting never reached the
    process. Recorded once, against the instance, listing only the columns
    that had rows re-encrypted; how many is returned, not recorded.
    """
    actor = check_actor(actor)
    if not vault.previous_key_configured():
        raise Refused(
            f"{vault.PREVIOUS_KEY_VAR} is not set in this process: set it to the old key and "
            "recreate the container so the process reads it, then re-encrypt"
        )
    report = vault.reencrypt(connection)
    changes = {name: CHANGED for name, tally in report.items() if tally.reencrypted}
    if changes:
        _record(
            connection,
            actor=actor,
            action=f"{INSTANCE_TABLE}.reencrypt",
            target_type=INSTANCE_TABLE,
            target_id=INSTANCE_ROW,
            tenant_id=None,
            changes=changes,
            at=sql_timestamp(),
        )
    return Reencrypted(report, bool(changes))


# --- bots and channels


def _lock_tenant_by_id(connection: Connection, tenant_id: int) -> sa.Row:
    return connection.execute(sa.select(TENANT).where(TENANT.c.id == tenant_id).with_for_update()).one()


def _lock_bot(connection: Connection, tenant: sa.Row, bot_key: str) -> sa.Row | None:
    return connection.execute(
        sa.select(BOT).where(BOT.c.tenant_id == tenant.id, BOT.c.bot_key == bot_key).with_for_update()
    ).first()


def _no_bot(tenant: sa.Row, bot_key: str) -> NotFound:
    return NotFound(f"the tenant {tenant.slug!r} has no bot with the bot_key {bot_key!r}")


def _lock_channel(connection: Connection, phone_number_id: str) -> tuple[sa.Row, sa.Row]:
    """The channel's tenant and then the channel, each under a row lock, in that order.

    The tenant is found by a plain read first: a channel's tenant never changes,
    and locking the channel before its tenant would take the two in the other order.
    """
    tenant_id = connection.execute(
        sa.select(CHANNEL.c.tenant_id).where(CHANNEL.c.phone_number_id == phone_number_id)
    ).scalar()
    if tenant_id is None:
        raise NotFound(f"no channel has the phone_number_id {phone_number_id!r}")
    tenant = _lock_tenant_by_id(connection, tenant_id)
    channel = connection.execute(
        sa.select(CHANNEL).where(CHANNEL.c.phone_number_id == phone_number_id).with_for_update()
    ).one()
    return tenant, channel


def _active_bot(connection: Connection, tenant: sa.Row, bot_key: str, lock: bool = True) -> sa.Row:
    """The tenant's bot `bot_key`, its id and configuration, read under a shared lock unless `lock` is false;
    refused unless it is active."""
    query = sa.select(BOT.c.id, BOT.c.status, BOT.c.config).where(
        BOT.c.tenant_id == tenant.id, BOT.c.bot_key == bot_key
    )
    if lock:
        query = query.with_for_update(read=True)
    found = connection.execute(query).first()
    if found is None:
        raise _no_bot(tenant, bot_key)
    if found.status != ACTIVE:
        raise Refused(
            f"the bot {bot_key!r} of the tenant {tenant.slug!r} is {found.status}: "
            "a channel can only answer with an active bot"
        )
    return found


def _off_whatsapp(connection: Connection, tenant: sa.Row, config: object, lock: bool) -> list[str]:
    """Each business system capability the bot configuration lists that keeps its bot off WhatsApp, said with
    its reason's code and meaning (DESIGN_CAPABILITY_PACKS.md 14.5); empty when it lists none, or none does."""
    names = bot_capabilities(config)
    if not names:
        return []
    # Imported here: app.integrations.capabilities imports this module.
    from app.integrations import capabilities

    return [
        f"{off.name} ({off.reason}: {capabilities.OFF_WHATSAPP_SAID[off.reason]})"
        for off in capabilities.off_whatsapp(connection, tenant_id=tenant.id, names=names, lock=lock)
    ]


def _chosen_bot(
    connection: Connection,
    tenant: sa.Row,
    bot_selection: str,
    bot_key: str | None,
    lock: bool = True,
    channel: str = "a WhatsApp channel",
) -> int | None:
    """The `bot_id` a WhatsApp channel with this selection is to have.

    Refused when the bot chosen lists a business system capability not given
    on WhatsApp, or for a menu while any of the tenant's bots does, disabled
    or not: enabled again, it would be offered without being judged again
    (DESIGN_CAPABILITY_PACKS.md 14.5). With `lock`, the bots, the
    integrations and the capabilities are read under shared locks after the
    tenant's; without, plain reads. `channel` names the channel in the refusal.
    """
    if bot_selection == MENU:
        if tenant.kind != DEMO:
            raise Refused(
                f"bot selection {MENU} is only for {DEMO} tenants; the tenant {tenant.slug!r} is {tenant.kind}"
            )
        query = sa.select(BOT.c.bot_key, BOT.c.config).where(BOT.c.tenant_id == tenant.id).order_by(BOT.c.id)
        if lock:
            query = query.with_for_update(read=True)
        using = [
            f"the bot {bot.bot_key!r}: {'; '.join(off)}"
            for bot in connection.execute(query).all()
            if (off := _off_whatsapp(connection, tenant, bot.config, lock))
        ]
        if using:
            raise Refused(
                f"these bots of the tenant {tenant.slug!r}, disabled ones counted, use business system capabilities "
                f"not given on WhatsApp: {'; and '.join(using)}; so {channel} cannot offer the {MENU}"
            )
        return None
    bot = _active_bot(connection, tenant, bot_key, lock)
    off = _off_whatsapp(connection, tenant, bot.config, lock)
    if off:
        raise Refused(
            f"the bot {bot_key!r} of the tenant {tenant.slug!r} uses business system capabilities not given on "
            f"WhatsApp: {'; '.join(off)}; so it cannot answer on {channel}"
        )
    return bot.id


def _change(
    connection: Connection, actor: str, table: sa.Table, row: sa.Row, operation: str, values: dict[str, Any]
) -> Outcome:
    """A bot's or a channel's columns set to `values`, recorded with what changed; nothing when nothing did."""
    changes = _differences(row, values)
    if not changes:
        return Outcome(row.id, False)
    at = sql_timestamp()
    connection.execute(
        table.update()
        .where(table.c.id == row.id)
        .values(**{column: values[column] for column in changes}, updated_at=at)
    )
    _record(
        connection,
        actor=actor,
        action=f"{table.name}.{operation}",
        target_type=table.name,
        target_id=row.id,
        tenant_id=row.tenant_id,
        changes=changes,
        at=at,
    )
    return Outcome(row.id, True)


def _refuse_capabilities_on_whatsapp(
    connection: Connection, tenant: sa.Row, row: sa.Row | None, bot_key: str, stored: dict[str, Any]
) -> None:
    """Refused when the configuration lists a capability not given on WhatsApp and the bot `row` (None for a new
    one) could answer there: a WhatsApp channel's bot, or the tenant has a menu; disabled channels too
    (DESIGN_CAPABILITY_PACKS.md 14.5).

    The channels, and then the integrations and the capabilities, are read
    under shared locks, after the tenant's and the bot's.
    """
    names = bot_capabilities(stored)
    if not names:
        return
    whatsapp = CHANNEL.c.kind == WHATSAPP
    own = (
        connection.execute(
            sa.select(CHANNEL.c.phone_number_id)
            .where(CHANNEL.c.bot_id == row.id, whatsapp)
            .order_by(CHANNEL.c.id)
            .with_for_update(read=True)
        ).scalars().all()
        if row is not None
        else []
    )
    menus = connection.execute(
        sa.select(CHANNEL.c.phone_number_id)
        .where(CHANNEL.c.tenant_id == tenant.id, CHANNEL.c.bot_selection == MENU, whatsapp)
        .order_by(CHANNEL.c.id)
        .with_for_update(read=True)
    ).scalars().all()
    listed = []
    if own:
        listed.append(f"it answers on these WhatsApp channels (phone_number_id): {', '.join(own)}")
    if menus:
        listed.append(
            f"the tenant {tenant.slug!r} has these channels offering the {MENU} (phone_number_id): {', '.join(menus)}"
        )
    if not listed:
        return
    off = _off_whatsapp(connection, tenant, stored, lock=True)
    if off:
        raise WhatsAppCapabilitiesRefused(
            f"the new configuration of the bot {bot_key!r} of the tenant {tenant.slug!r} uses business system "
            f"capabilities not given on WhatsApp: {'; '.join(off)}; and {'; and '.join(listed)}, disabled ones "
            "counted; nothing is imported"
        )


def check_bot_channels(
    connection: Connection, tenant: sa.Row, row: sa.Row | None, bot_key: str, stored: dict[str, Any]
) -> None:
    """Refused when the channels the bot `row` (None for a new one) answers on would not take the configuration
    `stored`: `WebChatToolsRefused` for a tool a web chat channel's bot may not declare (D-4),
    `WhatsAppCapabilitiesRefused` for a capability not given on WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5).

    `bot import`'s two checks, which publishing takes too (DESIGN_SELF_SERVICE_CONTENT.md 15.6). Called with
    the tenant and the bot locked; the channels, then the integrations and the capabilities, are read under
    shared locks, disabled ones counted.
    """
    if row is not None:
        refused = web_chat_refused_tools(stored)
        if refused:
            sites = connection.execute(
                sa.select(CHANNEL.c.site_key)
                .where(CHANNEL.c.bot_id == row.id, CHANNEL.c.kind == WEBCHAT)
                .order_by(CHANNEL.c.id)
                .with_for_update(read=True)
            ).scalars().all()
            if sites:
                raise WebChatToolsRefused(
                    f"the bot {bot_key!r} of the tenant {tenant.slug!r} answers on these web chat channels "
                    f"(site_key): {', '.join(sites)}, whose bot declares no tool but {', '.join(WEB_CHAT_TOOLS)}; "
                    f"the new configuration declares {', '.join(refused)}; nothing is imported"
                )
    _refuse_capabilities_on_whatsapp(connection, tenant, row, bot_key, stored)


def _refuse_page_managed(connection: Connection, tenant: sa.Row, bot_key: str) -> None:
    """Refused while the bot's content is managed on the page (DESIGN_SELF_SERVICE_CONTENT.md C-3, C-14).

    Read under a shared lock after the tenant's and the bot's, whether the bot is there yet or not.
    """
    managed_by = connection.execute(
        sa.select(BOT_CONTENT.c.managed_by)
        .where(BOT_CONTENT.c.tenant_id == tenant.id, BOT_CONTENT.c.bot_key == bot_key)
        .with_for_update(read=True)
    ).scalar()
    if managed_by == PAGE_MANAGED:
        raise Refused(
            f"the bot {bot_key!r} of the tenant {tenant.slug!r} is managed on the page: take it back to the "
            "commands first (bot-content disable); nothing is imported"
        )


def import_bot(connection: Connection, *, actor: str, slug: str, config: Any) -> Outcome:
    """The tenant's bot `config["id"]`, new and active, or its configuration replaced whole.

    Replacing leaves the bot's status as it is. A bot declaring a tool the
    instance the database is recorded as does not have is refused (CHAT-TASK-035),
    as is any import into a database without an instance record. So is a new
    configuration declaring a tool other than `request_human_help` for a bot a
    web chat channel answers with, disabled or not (DESIGN_WEB_CHAT.md D-4),
    naming the tools and the channels. A configuration listing a business
    system capability not given on WhatsApp is refused for a bot a WhatsApp
    channel answers with, and in a tenant with a channel offering the menu,
    disabled or not (DESIGN_CAPABILITY_PACKS.md 14.5): enabled again, a
    channel is not judged again. It names each such capability and why.
    A bot whose content is managed on the page is refused, whether it is
    there yet or not, until it is taken back (DESIGN_SELF_SERVICE_CONTENT.md 15.6).
    """
    actor = check_actor(actor)
    slug = check_slug(slug)
    check_bot_config(config)
    env = _recorded_instance(connection)
    if env is None:
        raise Refused(
            f"this database has no {INSTANCE_TABLE} record, so which tools its instance has is not known; "
            "no bot is imported"
        )
    bot_key, stored = check_bot_tools(config, env)
    tenant = _lock_tenant(connection, slug)
    row = _lock_bot(connection, tenant, bot_key)
    _refuse_page_managed(connection, tenant, bot_key)
    check_bot_channels(connection, tenant, row, bot_key, stored)
    if row is not None:
        return _change(connection, actor, BOT, row, "import", {"config": stored})
    values = {"tenant_id": tenant.id, "bot_key": bot_key, "config": stored, "status": ACTIVE}
    at = sql_timestamp()
    bot = _insert(
        connection,
        BOT,
        {**values, "created_at": at, "updated_at": at},
        "uq_bot_tenant_id_bot_key",
        f"the tenant {slug!r} already has a bot with the bot_key {bot_key!r}",
    )
    _record(
        connection,
        actor=actor,
        action=f"{BOT.name}.import",
        target_type=BOT.name,
        target_id=bot,
        tenant_id=tenant.id,
        changes=_created(values),
        at=at,
    )
    return Outcome(bot, True)


def set_bot_status(connection: Connection, *, actor: str, slug: str, bot_key: str, status: str) -> Outcome:
    """Refused to disable a bot an active channel answers with alone, naming the channel.

    A WhatsApp channel is named by its phone_number_id, a web chat channel by its site_key.
    """
    actor = check_actor(actor)
    slug = check_slug(slug)
    bot_key = check_bot_key(bot_key)
    status = check_choice(status, ON_OFF, "bot status")
    tenant = _lock_tenant(connection, slug)
    row = _lock_bot(connection, tenant, bot_key)
    if row is None:
        raise _no_bot(tenant, bot_key)
    if status == DISABLED and row.status != DISABLED:
        answering = connection.execute(
            sa.select(CHANNEL.c.kind, CHANNEL.c.phone_number_id, CHANNEL.c.site_key)
            .where(
                CHANNEL.c.bot_id == row.id,
                CHANNEL.c.bot_selection == SINGLE,
                CHANNEL.c.status == ACTIVE,
            )
            .order_by(CHANNEL.c.id)
            .with_for_update(read=True)
        ).all()
        numbers = [channel.phone_number_id for channel in answering if channel.kind == WHATSAPP]
        sites = [channel.site_key for channel in answering if channel.kind == WEBCHAT]
        listed = []
        if numbers:
            listed.append(f"these active channels (phone_number_id): {', '.join(numbers)}")
        if sites:
            listed.append(f"these active web chat channels (site_key): {', '.join(sites)}")
        if listed:
            raise Refused(
                f"the bot {bot_key!r} of the tenant {slug!r} is the one bot of {'; and of '.join(listed)}; "
                "give each another bot or disable it first"
            )
    return _change(connection, actor, BOT, row, "set_status", {"status": status})


def create_channel(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    app_id: str,
    phone_number_id: str,
    waba_id: str,
    display_number: str,
    business_token: str,
    bot_selection: str,
    bot_key: str | None = None,
    coexistence: bool = False,
    handover: str | None = None,
    daily_limit: int = DEFAULT_DAILY_LIMIT,
) -> Outcome:
    """A new WhatsApp channel, active and answering nobody (R-6.2) until its reply scope is set.

    Every column but `verification` and `assignment_enabled` is written here,
    none left to its default; `verification` stays empty, as it is throughout
    phase 0, and `assignment_enabled` off (migration 0007's default). The
    business token is encrypted by the vault.
    """
    actor = check_actor(actor)
    slug = check_slug(slug)
    app_id = check_app_id(app_id)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    waba_id = check_meta_id(waba_id, "waba_id")
    display_number = check_number(display_number, "display number")
    business_token = check_credential(business_token, "business token")
    bot_selection, bot_key = check_bot_choice(bot_selection, bot_key)
    coexistence = check_flag(coexistence, "coexistence")
    handover = check_handover(handover)
    daily_limit = check_daily_limit(daily_limit)
    tenant = _lock_tenant(connection, slug)
    app = _lock_meta_app(connection, app_id)
    bot_id = _chosen_bot(
        connection, tenant, bot_selection, bot_key,
        channel=f"the channel with the phone_number_id {phone_number_id!r}",
    )
    values = {
        "tenant_id": tenant.id,
        "kind": WHATSAPP,
        "meta_app_id": app,
        "phone_number_id": phone_number_id,
        "waba_id": waba_id,
        "display_number": display_number,
        "business_token_enc": _seal(business_token, CHANNEL.c.business_token_enc),
        "coexistence": coexistence,
        "reply_scope": NOBODY,
        "reply_numbers": [],
        "admin_numbers": [],
        "daily_limit": daily_limit,
        "handover": handover,
        "bot_selection": bot_selection,
        "bot_id": bot_id,
        "status": ACTIVE,
    }
    at = sql_timestamp()
    channel = _insert(
        connection,
        CHANNEL,
        {**values, "created_at": at, "updated_at": at},
        "uq_channel_phone_number_id",
        f"a channel with the phone_number_id {phone_number_id!r} already exists",
    )
    _record(
        connection,
        actor=actor,
        action=f"{CHANNEL.name}.create",
        target_type=CHANNEL.name,
        target_id=channel,
        tenant_id=tenant.id,
        changes=_created(values),
        at=at,
    )
    return Outcome(channel, True)


def _change_channel(
    connection: Connection, actor: str, phone_number_id: str, operation: str, values: dict[str, Any]
) -> Outcome:
    _tenant, row = _lock_channel(connection, phone_number_id)
    return _change(connection, actor, CHANNEL, row, operation, values)


def set_channel_business_token(
    connection: Connection, *, actor: str, phone_number_id: str, business_token: str
) -> Outcome:
    """Always a change: the old token is not decrypted to compare."""
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    business_token = check_credential(business_token, "business token")
    _tenant, row = _lock_channel(connection, phone_number_id)
    column = CHANNEL.c.business_token_enc
    sealed = _seal(business_token, column)
    at = sql_timestamp()
    connection.execute(
        CHANNEL.update().where(CHANNEL.c.id == row.id).values(**{column.name: sealed}, updated_at=at)
    )
    _record(
        connection,
        actor=actor,
        action=f"{CHANNEL.name}.set_business_token",
        target_type=CHANNEL.name,
        target_id=row.id,
        tenant_id=row.tenant_id,
        changes={column.name: CHANGED},
        at=at,
    )
    return Outcome(row.id, True)


def _refuse_nobody_told(connection: Connection, tenant: sa.Row, row: sa.Row) -> None:
    """Refused when the channel, answered from the phone app and not assigning, has no one to tell that a
    customer waits for a person, or nothing to tell them with (DESIGN_WAITING_NOTICE.md section 5).

    The check before a deploy's own judgement (services.person_notice), its
    template read under a shared lock. A channel or tenant not active is
    judged too: it would answer everyone once enabled again.
    """
    # Imported here: at the top it would pull the sending modules into the operator commands.
    from app.services import person_notice

    if effective_handover(row.handover, tenant.default_handover) != PHONE_APP or row.assignment_enabled:
        return
    lack = person_notice.lacking(connection, row.id, row.admin_numbers, lock=True)
    if lack is None:
        return
    replace = (
        f"; disable it (channel-template disable) first, then register one with {person_notice.SLOTS} parameters"
        if lack.misshapen
        else ""
    )
    raise Refused(
        f"the channel with the phone_number_id {row.phone_number_id!r} is answered from the phone app and has "
        f"{lack.says}{replace}: a customer who asks for a person would wait with nobody told, so it cannot "
        f"answer {EVERYONE} yet"
    )


def set_channel_reply_scope(
    connection: Connection,
    *,
    actor: str,
    phone_number_id: str,
    reply_scope: str,
    reply_numbers: list[str] | None = None,
) -> Outcome:
    """Who the AI answers. With `reply_numbers` the list is replaced whole; without, kept.

    `listed` with an empty list is allowed, and answers nobody. The list is kept
    whatever the scope becomes, so going back to `listed` finds it again.
    Becoming `everyone` is refused on a channel answered from the phone app and
    not assigning while it lacks a number to tell or the template to tell it
    with; one already answering everyone is not judged again.
    """
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    values: dict[str, Any] = {"reply_scope": check_choice(reply_scope, REPLY_SCOPES, "reply scope")}
    if reply_numbers is not None:
        values["reply_numbers"] = check_numbers(reply_numbers, "reply numbers")
    tenant, row = _lock_channel(connection, phone_number_id)
    if values["reply_scope"] == EVERYONE and row.reply_scope != EVERYONE:
        _refuse_nobody_told(connection, tenant, row)
    return _change(connection, actor, CHANNEL, row, "set_reply_scope", values)


def set_channel_admin_numbers(
    connection: Connection, *, actor: str, phone_number_id: str, admin_numbers: list[str]
) -> Outcome:
    """The colleagues' numbers that may send admin commands, replaced whole; empty turns them off."""
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    values = {"admin_numbers": check_numbers(admin_numbers, "admin numbers")}
    return _change_channel(connection, actor, phone_number_id, "set_admin_numbers", values)


def set_channel_handover(
    connection: Connection, *, actor: str, phone_number_id: str, handover: str | None
) -> Outcome:
    """The channel's own handover; None follows the tenant's default (Q-03).

    Refused when the handover it ends up with is no longer the workbench while
    it assigns (R-9.32), or becomes the workbench on a channel not WhatsApp's
    (D-24); one that takes effect the same as before is not. While it is
    linked to the CRM, any that takes effect other than the workbench is
    refused (DESIGN_CRM_LINK.md section 5); one that is still the workbench is not.
    """
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    values = {"handover": check_handover(handover)}
    tenant, row = _lock_channel(connection, phone_number_id)
    if row.handover != values["handover"]:
        _refuse_handover(
            f"the channel with the phone_number_id {phone_number_id!r}",
            row.kind,
            bool(row.assignment_enabled),
            bool(row.crm_linked),
            effective_handover(row.handover, tenant.default_handover),
            effective_handover(values["handover"], tenant.default_handover),
        )
    return _change(connection, actor, CHANNEL, row, "set_handover", values)


def set_channel_bot(
    connection: Connection, *, actor: str, phone_number_id: str, bot_selection: str, bot_key: str | None = None
) -> Outcome:
    """`single` with an active bot of the channel's tenant, or `menu` (demo tenants only) with none.

    Neither while the bot, or for a menu any of the tenant's, lists a business system capability not given on
    WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5).
    """
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    bot_selection, bot_key = check_bot_choice(bot_selection, bot_key)
    tenant, row = _lock_channel(connection, phone_number_id)
    bot_id = _chosen_bot(
        connection, tenant, bot_selection, bot_key,
        channel=f"the channel with the phone_number_id {phone_number_id!r}",
    )
    values = {"bot_selection": bot_selection, "bot_id": bot_id}
    return _change(connection, actor, CHANNEL, row, "set_bot", values)


def set_channel_daily_limit(
    connection: Connection, *, actor: str, phone_number_id: str, daily_limit: int
) -> Outcome:
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    values = {"daily_limit": check_daily_limit(daily_limit)}
    return _change_channel(connection, actor, phone_number_id, "set_daily_limit", values)


def set_channel_coexistence(
    connection: Connection, *, actor: str, phone_number_id: str, coexistence: bool
) -> Outcome:
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    values = {"coexistence": check_flag(coexistence, "coexistence")}
    return _change_channel(connection, actor, phone_number_id, "set_coexistence", values)


def set_channel_status(connection: Connection, *, actor: str, phone_number_id: str, status: str) -> Outcome:
    """Refused to make a channel active again while the one bot it answers with is disabled."""
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    status = check_choice(status, ON_OFF, "channel status")
    tenant, row = _lock_channel(connection, phone_number_id)
    if status == ACTIVE and row.status != ACTIVE and row.bot_selection == SINGLE:
        bot = connection.execute(
            sa.select(BOT.c.bot_key, BOT.c.status).where(BOT.c.id == row.bot_id).with_for_update(read=True)
        ).one()
        if bot.status != ACTIVE:
            raise Refused(
                f"the channel with the phone_number_id {phone_number_id!r} answers with the bot "
                f"{bot.bot_key!r} of the tenant {tenant.slug!r}, which is {bot.status}: "
                "enable the bot or give the channel another one first"
            )
    return _change(connection, actor, CHANNEL, row, "set_status", {"status": status})


# --- web chat channels (DESIGN_WEB_CHAT.md section 4.1, CHAT-TASK-162)


def _no_web_channel(site_key: str) -> NotFound:
    return NotFound(f"no web chat channel has the site_key {site_key!r}")


def _lock_web_channel(connection: Connection, site_key: str) -> tuple[sa.Row, sa.Row]:
    """The web chat channel's tenant and then the channel, each under a row lock, in that order, as `_lock_channel`."""
    found = (CHANNEL.c.site_key == site_key, CHANNEL.c.kind == WEBCHAT)
    tenant_id = connection.execute(sa.select(CHANNEL.c.tenant_id).where(*found)).scalar()
    if tenant_id is None:
        raise _no_web_channel(site_key)
    tenant = _lock_tenant_by_id(connection, tenant_id)
    channel = connection.execute(sa.select(CHANNEL).where(*found).with_for_update()).one()
    return tenant, channel


def _web_chat_bot(connection: Connection, tenant: sa.Row, bot_key: str) -> sa.Row:
    """The tenant's bot `bot_key`, read under a shared lock; refused when it declares a tool a web chat channel's may not."""
    bot = connection.execute(
        sa.select(BOT.c.id, BOT.c.status, BOT.c.config)
        .where(BOT.c.tenant_id == tenant.id, BOT.c.bot_key == bot_key)
        .with_for_update(read=True)
    ).first()
    if bot is None:
        raise _no_bot(tenant, bot_key)
    refused = web_chat_refused_tools(bot.config)
    if refused:
        raise Refused(
            f"the bot {bot_key!r} of the tenant {tenant.slug!r} declares {', '.join(refused)}: a web chat "
            f"channel's bot declares no tool but {', '.join(WEB_CHAT_TOOLS)}"
        )
    return bot


def _is_demo_instance(connection: Connection) -> bool:
    """Whether the database's own instance record says demo; the process's CHATBOT_ENV is not asked."""
    return _recorded_instance(connection) == DEMO


def create_web_channel(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    bot_key: str,
    allowed_origins: list[str],
    contact_number: str,
    privacy_url: str,
    site_daily_limit: int = DEFAULT_SITE_DAILY_LIMIT,
) -> WebChannel:
    """A new web chat channel, disabled until it is set up and enabled (D-4), with a new site_key.

    It answers with the tenant's bot `bot_key` alone and hands over to no one,
    only giving the WhatsApp link (D-3). The bot need not be active while the
    channel is not: it has to be when the channel is enabled. The column CHECK
    asks the rest of a web chat channel (D-2), which the defaults give.
    """
    actor = check_actor(actor)
    slug = check_slug(slug)
    bot_key = check_bot_key(bot_key)
    contact_number = check_number(contact_number, "contact number")
    privacy_url = check_privacy_url(privacy_url)
    site_daily_limit = check_site_daily_limit(site_daily_limit)
    allowed_origins = check_origins(allowed_origins, _is_demo_instance(connection))
    tenant = _lock_tenant(connection, slug)
    bot = _web_chat_bot(connection, tenant, bot_key)
    site_key = new_site_key()
    values = {
        "tenant_id": tenant.id,
        "kind": WEBCHAT,
        "site_key": site_key,
        "allowed_origins": allowed_origins,
        "contact_number": contact_number,
        "privacy_url": privacy_url,
        "site_daily_limit": site_daily_limit,
        "daily_limit": DEFAULT_DAILY_LIMIT,
        "handover": WHATSAPP_LINK,
        "bot_selection": SINGLE,
        "bot_id": bot.id,
        "status": DISABLED,
    }
    at = sql_timestamp()
    channel = _insert(
        connection,
        CHANNEL,
        {**values, "created_at": at, "updated_at": at},
        "uq_channel_site_key",
        f"a channel with the site_key {site_key!r} already exists",
    )
    _record(
        connection,
        actor=actor,
        action=f"{CHANNEL.name}.create",
        target_type=CHANNEL.name,
        target_id=channel,
        tenant_id=tenant.id,
        changes=_created(values),
        at=at,
    )
    return WebChannel(channel, site_key)


def _change_web_channel(
    connection: Connection, actor: str, site_key: str, operation: str, values: dict[str, Any]
) -> Outcome:
    _tenant, row = _lock_web_channel(connection, site_key)
    return _change(connection, actor, CHANNEL, row, operation, values)


def set_web_channel_origins(
    connection: Connection, *, actor: str, site_key: str, allowed_origins: list[str]
) -> Outcome:
    """The sites that may embed the channel, replaced whole; another order is a change too."""
    actor = check_actor(actor)
    site_key = check_site_key(site_key)
    values = {"allowed_origins": check_origins(allowed_origins, _is_demo_instance(connection))}
    return _change_web_channel(connection, actor, site_key, "set_origins", values)


def set_web_channel_contact_number(
    connection: Connection, *, actor: str, site_key: str, contact_number: str
) -> Outcome:
    """The number "continue on WhatsApp" goes to."""
    actor = check_actor(actor)
    site_key = check_site_key(site_key)
    values = {"contact_number": check_number(contact_number, "contact number")}
    return _change_web_channel(connection, actor, site_key, "set_contact_number", values)


def set_web_channel_privacy_url(connection: Connection, *, actor: str, site_key: str, privacy_url: str) -> Outcome:
    actor = check_actor(actor)
    site_key = check_site_key(site_key)
    values = {"privacy_url": check_privacy_url(privacy_url)}
    return _change_web_channel(connection, actor, site_key, "set_privacy_url", values)


def set_web_channel_site_daily_limit(
    connection: Connection, *, actor: str, site_key: str, site_daily_limit: int
) -> Outcome:
    """How many messages the whole site is answered each day (K-5)."""
    actor = check_actor(actor)
    site_key = check_site_key(site_key)
    values = {"site_daily_limit": check_site_daily_limit(site_daily_limit)}
    return _change_web_channel(connection, actor, site_key, "set_site_daily_limit", values)


def set_web_channel_bot(connection: Connection, *, actor: str, site_key: str, bot_key: str) -> Outcome:
    """Another bot of the channel's tenant, declaring no tool but `request_human_help`; an active one while the channel is."""
    actor = check_actor(actor)
    site_key = check_site_key(site_key)
    bot_key = check_bot_key(bot_key)
    tenant, row = _lock_web_channel(connection, site_key)
    bot = _web_chat_bot(connection, tenant, bot_key)
    if row.status == ACTIVE and bot.status != ACTIVE:
        raise Refused(
            f"the bot {bot_key!r} of the tenant {tenant.slug!r} is {bot.status}: the web chat channel with the "
            f"site_key {site_key!r} is active, and a channel can only answer with an active bot"
        )
    return _change(connection, actor, CHANNEL, row, "set_bot", {"bot_id": bot.id})


def set_web_channel_status(connection: Connection, *, actor: str, site_key: str, status: str) -> Outcome:
    """Refused to enable the channel while its bot is disabled, as `set_channel_status`."""
    actor = check_actor(actor)
    site_key = check_site_key(site_key)
    status = check_choice(status, ON_OFF, "channel status")
    tenant, row = _lock_web_channel(connection, site_key)
    if status == ACTIVE and row.status != ACTIVE:
        bot = connection.execute(
            sa.select(BOT.c.bot_key, BOT.c.status).where(BOT.c.id == row.bot_id).with_for_update(read=True)
        ).one()
        if bot.status != ACTIVE:
            raise Refused(
                f"the web chat channel with the site_key {site_key!r} answers with the bot "
                f"{bot.bot_key!r} of the tenant {tenant.slug!r}, which is {bot.status}: "
                "enable the bot or give the channel another one first"
            )
    return _change(connection, actor, CHANNEL, row, "set_status", {"status": status})


# --- onboarding a number (CHAT-030)


def _require_active_tenant(tenant: sa.Row) -> None:
    if tenant.status != ACTIVE:
        raise Refused(
            f"the tenant {tenant.slug!r} is {tenant.status}: a number is only onboarded for an {ACTIVE} tenant"
        )


def connect_channel(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    app_id: str,
    phone_number_id: str,
    waba_id: str,
    display_number: str,
    business_token: str,
    bot_selection: str,
    bot_key: str | None = None,
    handover: str | None = None,
) -> Connected:
    """A number's channel once Embedded Signup's code is a business token: created, or its token replaced.

    A phone_number_id with no channel gets one through `create_channel`, with
    coexistence on and answering nobody. One the tenant already has, on the
    same Meta App and WABA, only has its business token replaced through
    `set_channel_business_token`: its bot, handover, status and reply scope stay
    as they are, and `bot_selection`, `bot_key` and `handover` are not used.
    One on another tenant, Meta App or WABA is refused, and nothing changes.

    The tenant is locked first and judged again: the operator was typing since
    `check_onboarding`, and it may have been suspended meanwhile.
    """
    actor = check_actor(actor)
    slug = check_slug(slug)
    app_id = check_app_id(app_id)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    waba_id = check_meta_id(waba_id, "waba_id")
    check_number(display_number, "display number")
    check_credential(business_token, "business token")
    check_bot_choice(bot_selection, bot_key)
    check_handover(handover)
    tenant = _lock_tenant(connection, slug)
    _require_active_tenant(tenant)
    app = _lock_meta_app(connection, app_id)
    # A plain read, as in `_lock_channel`: a channel's tenant never changes, and
    # one another connection adds meanwhile is refused by the unique key.
    tenant_id = connection.execute(
        sa.select(CHANNEL.c.tenant_id).where(CHANNEL.c.phone_number_id == phone_number_id)
    ).scalar()
    if tenant_id is None:
        outcome = create_channel(
            connection,
            actor=actor,
            slug=slug,
            app_id=app_id,
            phone_number_id=phone_number_id,
            waba_id=waba_id,
            display_number=display_number,
            business_token=business_token,
            bot_selection=bot_selection,
            bot_key=bot_key,
            coexistence=True,
            handover=handover,
        )
        return Connected(outcome.id, True, ACTIVE, NOBODY)
    whose = f"the channel with the phone_number_id {phone_number_id!r}"
    if tenant_id != tenant.id:
        raise Refused(f"{whose} belongs to another tenant, not {slug!r}; nothing was changed")
    row = connection.execute(
        sa.select(CHANNEL).where(CHANNEL.c.phone_number_id == phone_number_id).with_for_update()
    ).one()
    if row.meta_app_id != app:
        raise Refused(f"{whose} is reached through another Meta App, not {app_id!r}; nothing was changed")
    if row.waba_id != waba_id:
        raise Refused(f"{whose} is in the WABA {row.waba_id!r}, not {waba_id!r}; nothing was changed")
    outcome = set_channel_business_token(
        connection, actor=actor, phone_number_id=phone_number_id, business_token=business_token
    )
    return Connected(outcome.id, False, row.status, row.reply_scope)


def request_channel_subscription(connection: Connection, *, actor: str, phone_number_id: str) -> Outcome:
    """That the channel's Meta App is to be subscribed to its WABA: one config_change row, nothing else.

    Committed before the request goes out, which may then fail or leave it
    unknown whether Meta did it: the record says it was asked for, not that it happened.
    """
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    _tenant, row = _lock_channel(connection, phone_number_id)
    _record(
        connection,
        actor=actor,
        action=f"{CHANNEL.name}.request_subscription",
        target_type=CHANNEL.name,
        target_id=row.id,
        tenant_id=row.tenant_id,
        changes={},
        at=sql_timestamp(),
    )
    return Outcome(row.id, True)


def request_channel_sync(connection: Connection, *, actor: str, phone_number_id: str, sync_type: str) -> Outcome:
    """That Meta is to push a coexistence channel's `sync_type`: one config_change row, nothing else.

    Refused for a channel without coexistence. As with a subscription, the
    record is committed before the request goes out and says it was asked for,
    not that it happened.
    """
    actor = check_actor(actor)
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    sync_type = check_choice(sync_type, whatsapp_onboard.SYNC_TYPES, "sync type")
    _tenant, row = _lock_channel(connection, phone_number_id)
    if not row.coexistence:
        raise Refused(
            f"the channel with the phone_number_id {phone_number_id!r} has coexistence off: Meta syncs only a "
            "number also used in the WhatsApp Business app; if this one is, turn it on with "
            "channel set-coexistence first"
        )
    _record(
        connection,
        actor=actor,
        action=f"{CHANNEL.name}.request_sync",
        target_type=CHANNEL.name,
        target_id=row.id,
        tenant_id=row.tenant_id,
        changes={"sync_type": sync_type},
        at=sql_timestamp(),
    )
    return Outcome(row.id, True)


# --- reading


def check_credentials(connection: Connection) -> dict[str, KeyCount]:
    """For each `table.column`, how many rows each configured key opens. Reads only."""
    # Asked first, so a missing key is said even when there are no rows to open.
    vault.load_keys()
    report: dict[str, KeyCount] = {}
    for column in vault.encrypted_columns():
        table = column.table.name
        count = report[f"{table}.{column.name}"] = KeyCount()
        for data in connection.execute(sa.select(column).where(column.is_not(None))).scalars():
            try:
                opened = vault.decrypt(data, table=table, column=column.name)
            except vault.CannotDecrypt:
                count.unreadable += 1
                continue
            if opened.key == vault.CURRENT:
                count.current += 1
            else:
                count.previous += 1
    return report


def check_onboarding(
    connection: Connection, slug: str, app_id: str, bot_selection: str, bot_key: str | None = None
) -> Onboarding:
    """Whether a number could be onboarded for this tenant, judged before its one-time code is spent.

    The tenant has to be there and active, the Meta App there, and the bot
    chosen as `create_channel` would have it. Plain reads, without locks:
    nothing is written here, and `connect_channel` judges the tenant again
    under its lock. Returns the Meta App's secret, which the code's exchange needs.
    """
    slug = check_slug(slug)
    app_id = check_app_id(app_id)
    bot_selection, bot_key = check_bot_choice(bot_selection, bot_key)
    tenant = connection.execute(sa.select(TENANT).where(TENANT.c.slug == slug)).first()
    if tenant is None:
        raise NotFound(f"no tenant has the slug {slug!r}")
    _require_active_tenant(tenant)
    column = META_APP.c.app_secret_enc
    sealed = connection.execute(sa.select(column).where(META_APP.c.app_id == app_id)).first()
    if sealed is None:
        raise NotFound(f"no Meta App has the app_id {app_id!r}")
    _chosen_bot(connection, tenant, bot_selection, bot_key, lock=False)
    opened = vault.decrypt(bytes(sealed[0]), table=column.table.name, column=column.name)
    return Onboarding(opened.plaintext)


def channel_access(connection: Connection, phone_number_id: str) -> ChannelAccess:
    """The channel's business token and WABA id, for a Graph request; refused unless it and its tenant are active."""
    phone_number_id = check_meta_id(phone_number_id, "phone_number_id")
    found = connection.execute(
        sa.select(
            CHANNEL.c.business_token_enc,
            CHANNEL.c.waba_id,
            CHANNEL.c.status.label("channel_status"),
            TENANT.c.slug,
            TENANT.c.status.label("tenant_status"),
        )
        .select_from(CHANNEL.join(TENANT, CHANNEL.c.tenant_id == TENANT.c.id))
        .where(CHANNEL.c.phone_number_id == phone_number_id)
    ).first()
    if found is None:
        raise NotFound(f"no channel has the phone_number_id {phone_number_id!r}")
    if found.tenant_status != ACTIVE:
        raise Refused(
            f"the channel with the phone_number_id {phone_number_id!r} belongs to the tenant "
            f"{found.slug!r}, which is {found.tenant_status}"
        )
    if found.channel_status != ACTIVE:
        raise Refused(
            f"the channel with the phone_number_id {phone_number_id!r} is {found.channel_status}: enable it first"
        )
    column = CHANNEL.c.business_token_enc
    opened = vault.decrypt(bytes(found.business_token_enc), table=column.table.name, column=column.name)
    return ChannelAccess(opened.plaintext, found.waba_id)


def list_tenants(connection: Connection) -> list[TenantView]:
    rows = connection.execute(sa.select(TENANT).order_by(TENANT.c.id))
    return [TenantView(**row._mapping) for row in rows]


def get_tenant(connection: Connection, slug: str) -> TenantView:
    slug = check_slug(slug)
    row = connection.execute(sa.select(TENANT).where(TENANT.c.slug == slug)).first()
    if row is None:
        raise NotFound(f"no tenant has the slug {slug!r}")
    return TenantView(**row._mapping)


def _present(column: sa.Column) -> sa.ColumnElement[bool]:
    """Whether `column` holds anything, without reading what."""
    return sa.func.coalesce(sa.func.length(column), 0) > 0


def list_meta_apps(connection: Connection) -> list[MetaAppView]:
    rows = connection.execute(
        sa.select(
            META_APP.c.id,
            META_APP.c.app_id,
            META_APP.c.name,
            _present(META_APP.c.app_secret_enc).label("has_app_secret"),
            _present(META_APP.c.verify_token_enc).label("has_verify_token"),
            META_APP.c.created_at,
            META_APP.c.updated_at,
        ).order_by(META_APP.c.id)
    )
    views = []
    for row in rows:
        found = dict(row._mapping)
        # MySQL answers a comparison with 1 or 0.
        found["has_app_secret"] = bool(found["has_app_secret"])
        found["has_verify_token"] = bool(found["has_verify_token"])
        views.append(MetaAppView(**found))
    return views


def list_bots(connection: Connection, slug: str) -> list[BotView]:
    tenant = get_tenant(connection, slug)
    rows = connection.execute(
        sa.select(
            BOT.c.id, BOT.c.bot_key, BOT.c.status, BOT.c.config, BOT.c.created_at, BOT.c.updated_at
        )
        .where(BOT.c.tenant_id == tenant.id)
        .order_by(BOT.c.id)
    )
    return [BotView(**row._mapping) for row in rows]


def list_channels(connection: Connection, slug: str) -> list[ChannelView]:
    """The tenant's channels, without their business tokens or identity keys: only whether each has one.

    The Meta App is joined outer: a web chat channel has none.
    """
    tenant = get_tenant(connection, slug)
    rows = connection.execute(
        sa.select(
            CHANNEL.c.id,
            CHANNEL.c.kind,
            META_APP.c.app_id,
            CHANNEL.c.phone_number_id,
            CHANNEL.c.waba_id,
            CHANNEL.c.display_number,
            _present(CHANNEL.c.business_token_enc).label("has_business_token"),
            CHANNEL.c.coexistence,
            CHANNEL.c.reply_scope,
            CHANNEL.c.reply_numbers,
            CHANNEL.c.admin_numbers,
            CHANNEL.c.daily_limit,
            CHANNEL.c.handover,
            CHANNEL.c.verification,
            CHANNEL.c.bot_selection,
            BOT.c.bot_key,
            CHANNEL.c.status,
            CHANNEL.c.created_at,
            CHANNEL.c.updated_at,
            CHANNEL.c.crm_linked,
            CHANNEL.c.site_key,
            CHANNEL.c.allowed_origins,
            CHANNEL.c.contact_number,
            CHANNEL.c.privacy_url,
            CHANNEL.c.site_daily_limit,
            _present(CHANNEL.c.identity_key_enc).label("knows_members"),
        )
        .select_from(
            CHANNEL.outerjoin(META_APP, CHANNEL.c.meta_app_id == META_APP.c.id).outerjoin(
                BOT, CHANNEL.c.bot_id == BOT.c.id
            )
        )
        .where(CHANNEL.c.tenant_id == tenant.id)
        .order_by(CHANNEL.c.id)
    )
    views = []
    for row in rows:
        found = dict(row._mapping)
        found["has_business_token"] = bool(found["has_business_token"])
        found["crm_linked"] = bool(found["crm_linked"])
        found["knows_members"] = bool(found["knows_members"])
        views.append(ChannelView(**found))
    return views


def recent_changes(
    connection: Connection, *, slug: str | None = None, limit: int = DEFAULT_RECENT
) -> list[ChangeView]:
    """The newest changes first: the tenant's with `slug`, or with none those of no tenant."""
    limit = check_limit(limit)
    query = sa.select(CONFIG_CHANGE)
    if slug is None:
        query = query.where(CONFIG_CHANGE.c.tenant_id.is_(None))
    else:
        tenant = get_tenant(connection, slug)
        query = query.where(CONFIG_CHANGE.c.tenant_id == tenant.id)
    rows = connection.execute(query.order_by(CONFIG_CHANGE.c.id.desc()).limit(limit))
    return [ChangeView(**row._mapping) for row in rows]
