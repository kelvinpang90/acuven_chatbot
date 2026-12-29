"""The Demo instance's industry demo tenant, written into its database (CHAT-TASK-011).

DESIGN.md section 5.5: one `demo` tenant, 行业演示, with the Demo's Meta App,
the demo number's channel (`bot_selection=menu`, answering everyone) and the
five industry bots imported from `bots/data/*.json`. A new tenant's default
handover is the workbench, the CRM inbox no longer being one that can be given
(CHAT-TASK-152); the channel follows it, and is not linked to the CRM. An operator runs it in the
Demo container as `python -m app.tenancy.cli demo seed`; nothing else in the app
uses this module, except that CHAT-TASK-028 finds the tenant by `SLUG`.

Everything is written through the tenant services (CHAT-009, CHAT-027) on the
caller's Connection, in the caller's transaction: this module runs no SQL of
its own, and neither commits nor rolls back.

Run it again and it writes nothing new. The tenant, the Meta App and the
channel, once there, are left exactly as they are -- credentials, reply scope,
handover and daily limit included -- and only checked to be this tenant's: a
tenant `industry-demo` that is not a demo tenant, or a channel on the demo
number that belongs to another tenant or another Meta App, is refused before
anything is written. The bots are imported from their files every time, and the
service leaves a bot whose file has not changed as it is, unrecorded.

The credentials and the demo number's phone_number_id are the ones the process
already has in its settings (WHATSAPP_*), never arguments. A value is required
only when what needs it is to be created; a missing or invalid one is refused
naming the setting or argument, and no message quotes a credential.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.engine import Connection

from app.bots.registry import DATA_DIR
from app.config import settings
from app.tenancy import service

# The Demo's industry demo tenant; CHAT-TASK-028 reads its bots and tools by this slug.
SLUG = "industry-demo"
NAME = "行业演示"
DEFAULT_HANDOVER = service.WORKBENCH
# DESIGN.md 5.5's reply list `*`.
REPLY_SCOPE = "everyone"

# Where each value comes from, as a refusal names it.
APP_SECRET_VAR = "WHATSAPP_APP_SECRET"
VERIFY_TOKEN_VAR = "WHATSAPP_VERIFY_TOKEN"
ACCESS_TOKEN_VAR = "WHATSAPP_ACCESS_TOKEN"
PHONE_NUMBER_ID_VAR = "WHATSAPP_PHONE_NUMBER_ID"
DAILY_LIMIT_VAR = "WHATSAPP_DAILY_MSG_LIMIT"
APP_NAME_ARG = "--app-name"
WABA_ID_ARG = "--waba-id"
DISPLAY_NUMBER_ARG = "--display-number"

# What became of each part.
CREATED = "created"
KEPT = "kept"
IMPORTED = "imported"
REPLACED = "replaced"
UNCHANGED = "unchanged"


@dataclass(frozen=True)
class Done:
    """One part of the tenant: what it is, its row's id, and what this run did with it."""

    what: str
    id: int
    state: str


@dataclass(frozen=True)
class Seeded:
    tenant: Done
    meta_app: Done
    channel: Done
    # In the order of their files' names.
    bots: list[Done]


def _given(value: Any, name: str, needed_for: str, check: Callable[[Any], Any]) -> Any:
    """`value` as `check` returns it; refused naming `name` when it is missing or invalid."""
    if value is None or value == "":
        raise service.Refused(f"{name} is not set: it is needed to create {needed_for}")
    try:
        return check(value)
    except service.Refused as error:
        # The services' messages never quote a credential.
        raise service.Refused(f"{name}: {error}") from None


def _bot_files(bots_dir: Path) -> list[tuple[str, Any]]:
    """Each JSON file's name and content, by name, each checked as the service will check it.

    Its tools too, against the Demo's catalogue: the seed only writes into the
    Demo instance, and import_bot refuses a tool the instance does not have.
    """
    paths = sorted(bots_dir.glob("*.json"))
    if not paths:
        raise service.Refused(f"there are no bot configuration files (*.json) in {bots_dir}")
    found = []
    for path in paths:
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise service.Refused(f"the bot configuration file {path.name} is not valid UTF-8 JSON") from None
        try:
            # Checked before anything is written; import_bot checks it again.
            service.check_bot_tools(config, service.DEMO)
        except service.Refused as error:
            raise service.Refused(f"{path.name}: {error}") from None
        found.append((path.name, config))
    return found


def _find_tenant(connection: Connection) -> service.TenantView | None:
    try:
        return service.get_tenant(connection, SLUG)
    except service.NotFound:
        return None


def _find_meta_app(connection: Connection, app_id: str) -> service.MetaAppView | None:
    return next((app for app in service.list_meta_apps(connection) if app.app_id == app_id), None)


def _find_channel(connection: Connection, phone_number_id: str) -> tuple[str, service.ChannelView] | None:
    """The slug of the tenant whose channel has `phone_number_id`, and the channel."""
    for tenant in service.list_tenants(connection):
        for channel in service.list_channels(connection, tenant.slug):
            if channel.phone_number_id == phone_number_id:
                return tenant.slug, channel
    return None


def seed(
    connection: Connection,
    *,
    actor: str,
    app_id: str,
    app_name: str | None = None,
    waba_id: str | None = None,
    display_number: str | None = None,
    bots_dir: Path = DATA_DIR,
) -> Seeded:
    """The industry demo tenant, its Meta App, the demo number's channel and the bots in `bots_dir`.

    The arguments, the settings, the bot files and who owns what is already
    there are checked first, and nothing is written until they pass. What only a
    service can check on the way (the vault's key, the instance) is raised after
    earlier writes, and is the caller's to roll back.
    """
    actor = service.check_actor(actor)
    app_id = service.check_app_id(app_id)
    phone_number_id = settings.whatsapp_phone_number_id
    bots = _bot_files(bots_dir)

    tenant = _find_tenant(connection)
    if tenant is not None and tenant.kind != service.DEMO:
        raise service.Refused(
            f"the tenant {SLUG!r} already exists and is {tenant.kind}, not {service.DEMO}; "
            "this command does not change it"
        )
    app = _find_meta_app(connection, app_id)
    found = _find_channel(connection, phone_number_id) if phone_number_id else None
    if found is not None:
        owner, channel = found
        if owner != SLUG:
            raise service.Refused(
                f"the channel with the phone_number_id {phone_number_id!r} belongs to the tenant "
                f"{owner!r}, not {SLUG!r}; this command does not move it"
            )
        if channel.app_id != app_id:
            raise service.Refused(
                f"the channel with the phone_number_id {phone_number_id!r} is reached through the "
                f"Meta App {channel.app_id!r}, not {app_id!r}; this command does not move it"
            )

    if app is None:
        needed_for = f"the Meta App {app_id!r}"
        app_name = _given(
            app_name, APP_NAME_ARG, needed_for,
            lambda value: service.check_name(value, "Meta App name", service.APP_NAME_CHARS),
        )
        app_secret = _given(
            settings.whatsapp_app_secret, APP_SECRET_VAR, needed_for,
            lambda value: service.check_credential(value, "app secret"),
        )
        verify_token = _given(
            settings.whatsapp_verify_token, VERIFY_TOKEN_VAR, needed_for,
            lambda value: service.check_credential(value, "verify token"),
        )
    if found is None:
        needed_for = "the demo number's channel"
        phone_number_id = _given(
            phone_number_id, PHONE_NUMBER_ID_VAR, needed_for,
            lambda value: service.check_meta_id(value, "phone_number_id"),
        )
        waba_id = _given(waba_id, WABA_ID_ARG, needed_for, lambda value: service.check_meta_id(value, "waba_id"))
        display_number = _given(
            display_number, DISPLAY_NUMBER_ARG, needed_for,
            lambda value: service.check_number(value, "display number"),
        )
        business_token = _given(
            settings.whatsapp_access_token, ACCESS_TOKEN_VAR, needed_for,
            lambda value: service.check_credential(value, "business token"),
        )
        daily_limit = _given(settings.whatsapp_daily_msg_limit, DAILY_LIMIT_VAR, needed_for, service.check_daily_limit)

    what = f"tenant {SLUG!r} ({NAME}, {service.DEMO})"
    if tenant is None:
        outcome = service.create_tenant(
            connection, actor=actor, slug=SLUG, name=NAME, kind=service.DEMO, default_handover=DEFAULT_HANDOVER
        )
        tenant_done = Done(what, outcome.id, CREATED)
    else:
        tenant_done = Done(what, tenant.id, KEPT)

    what = f"Meta App {app_id!r}"
    if app is None:
        outcome = service.create_meta_app(
            connection, actor=actor, app_id=app_id, name=app_name, app_secret=app_secret, verify_token=verify_token
        )
        app_done = Done(what, outcome.id, CREATED)
    else:
        app_done = Done(what, app.id, KEPT)

    what = f"channel {phone_number_id!r}"
    if found is None:
        outcome = service.create_channel(
            connection,
            actor=actor,
            slug=SLUG,
            app_id=app_id,
            phone_number_id=phone_number_id,
            waba_id=waba_id,
            display_number=display_number,
            business_token=business_token,
            bot_selection=service.MENU,
            coexistence=False,
            daily_limit=daily_limit,
        )
        service.set_channel_reply_scope(
            connection, actor=actor, phone_number_id=phone_number_id, reply_scope=REPLY_SCOPE
        )
        channel_done = Done(
            f"{what} (bot selection {service.MENU}, answering {REPLY_SCOPE})", outcome.id, CREATED
        )
    else:
        channel_done = Done(what, found[1].id, KEPT)

    there = {bot.bot_key for bot in service.list_bots(connection, SLUG)}
    bots_done = []
    for name, config in bots:
        try:
            outcome = service.import_bot(connection, actor=actor, slug=SLUG, config=config)
        except service.Refused as error:
            raise service.Refused(f"{name}: {error}") from None
        # Imported, so a valid configuration with its bot_key in `id`.
        bot_key = config["id"]
        if bot_key not in there:
            state = IMPORTED
        else:
            state = REPLACED if outcome.changed else UNCHANGED
        there.add(bot_key)
        bots_done.append(Done(f"bot {bot_key!r} from {name}", outcome.id, state))

    return Seeded(tenant_done, app_done, channel_done, bots_done)
