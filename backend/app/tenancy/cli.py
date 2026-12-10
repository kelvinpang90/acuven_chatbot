"""The operator commands Acuven staff run in the container (CHAT-TASK-010).

DESIGN.md section 5.4 and R-8.1: `python -m app.tenancy.cli <group> <command>`.
Each operation of the tenant services (CHAT-009, CHAT-027) is one command here,
and a few read-only ones look at what is configured. The onboarding script
(024) and the workbench's operator commands add their subcommands to this one.
`demo seed` (CHAT-011) is not one operation but several: it writes the Demo
instance's own tenant through `app.tenancy.seed_demo`, and takes --actor itself.

This module keeps no rules of its own and runs no SQL: it parses the arguments,
reads the credentials and files, calls the service layer in one transaction,
commits or rolls back, and prints what happened. Every check is the service's.

Before any command, CHATBOT_ENV has to name an instance and the database's
instance record has to say the same one (`app.tenancy.db`), or nothing is done.

Credentials are never arguments, where the shell's history and the process
list would keep them: they are read from standard input, without echo when it
is a terminal and one per line when it is not. No output or error here carries
one, nor the connection string. Phone numbers are printed only by the commands
that show a tenant, as SCHEMA_PHASE0.md allows; none is ever logged.

Exit codes: 0 done, 2 a usage error, 1 anything else, always without a
traceback. An unexpected error is reported by its type alone, since the
driver's and SQLAlchemy's messages can quote the values a statement was given.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.tenancy import db, seed_demo, service, vault

PROG = "python -m app.tenancy.cli"
FEATURE = "the operator commands"
OK = 0
FAILED = 1
USAGE_ERROR = 2

# The credentials, by the name a prompt or an error gives them.
APP_SECRET = "app secret"
VERIFY_TOKEN = "verify token"
BUSINESS_TOKEN = "business token"
# Where a bot's configuration, read from --file, goes among the inputs.
CONFIG = "config"
FLAGS = {"true": True, "false": False}

GROUPS = {
    "tenant": "tenants, and the record of configuration changes",
    "meta-app": "the Meta Apps the instance's channels are reached through",
    "bot": "a tenant's bots",
    "channel": "a tenant's WhatsApp channels",
    "credentials": "the encrypted credentials: re-encrypting and checking them",
    "demo": "the Demo instance's own industry demo tenant",
}


class Failure(Exception):
    """An input this module could not read; the message says which, never what it held."""


@dataclass
class Result:
    """What a command prints once its transaction is committed, and its exit code."""

    lines: list[str]
    code: int = OK


Run = Callable[[Connection, argparse.Namespace, dict[str, Any]], Result]


@dataclass(frozen=True)
class Command:
    group: str
    name: str
    help: str
    arguments: Callable[[argparse.ArgumentParser], None]
    run: Run
    # The service operation this command is, for those that change something: they take --actor.
    operation: Callable[..., Any] | None = None
    # Read from standard input in this order.
    credentials: tuple[str, ...] = ()
    reads_bot_file: bool = False
    # Said after `help` in the command's own --help.
    description: str = ""


# --- reading the inputs


def read_credentials(names: tuple[str, ...]) -> dict[str, str]:
    """Each credential in `names`, in order, without surrounding whitespace; never echoed."""
    stdin = sys.stdin
    interactive = stdin.isatty()
    found: dict[str, str] = {}
    for name in names:
        if interactive:
            try:
                value = getpass.getpass(f"{name}: ")
            except EOFError:
                raise Failure(f"no {name} was given") from None
        else:
            value = stdin.readline()
            if not value:
                raise Failure(
                    f"standard input ended before the {name}: give {', then '.join(names)}, one per line"
                )
        # Takes the line's end too, a Windows "\r\n" included.
        value = value.strip()
        if not value:
            raise Failure(f"the {name} is empty")
        found[name] = value
    return found


def read_bot_file(path: str) -> Any:
    """The JSON in the file at `path`, as it is; whether it is a bot's configuration is the service's to say."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise Failure(f"the bot configuration file {path} does not exist") from None
    except UnicodeDecodeError:
        raise Failure(f"the bot configuration file {path} is not UTF-8 text, so not JSON") from None
    except OSError as error:
        raise Failure(f"cannot read the bot configuration file {path}: {error.strerror}") from None
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise Failure(
            f"the bot configuration file {path} is not valid JSON: {error.msg} "
            f"at line {error.lineno} column {error.colno}"
        ) from None


# --- reporting a write


def _reported(outcome: service.Outcome, says: str, creates: bool) -> Result:
    if creates:
        return Result([f"created {says} (id {outcome.id}); recorded in config_change"])
    if outcome.changed:
        return Result([f"changed {says} (id {outcome.id}); recorded in config_change"])
    return Result([f"nothing changed: {says} already (id {outcome.id}); nothing recorded"])


def _write(
    group: str,
    name: str,
    help: str,
    operation: Callable[..., service.Outcome],
    arguments: Callable[[argparse.ArgumentParser], None],
    values: Callable[[argparse.Namespace, dict[str, Any]], dict[str, Any]],
    says: Callable[[argparse.Namespace], str],
    *,
    creates: bool = False,
    credentials: tuple[str, ...] = (),
    reads_bot_file: bool = False,
    description: str = "",
) -> Command:
    """A command that is one service operation, called with --actor and `values`."""

    def run(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
        outcome = operation(connection, actor=args.actor, **values(args, inputs))
        return _reported(outcome, says(args), creates)

    return Command(
        group,
        name,
        help,
        arguments,
        run,
        operation=operation,
        credentials=credentials,
        reads_bot_file=reads_bot_file,
        description=description,
    )


def _from_stdin(*names: str) -> str:
    return f"Reads the {', then the '.join(names)} from standard input: one per line, or prompted without echo."


# --- the arguments


def _slug(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--slug", required=True, help="the tenant's slug")


def _app_id(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--app-id", required=True, help="the Meta App's app_id")


def _phone_number_id(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--phone-number-id", required=True, help="the channel's phone_number_id")


def _bot_key(parser: argparse.ArgumentParser, required: bool) -> None:
    help = "the bot's bot_key" if required else "the bot's bot_key, with bot selection single"
    parser.add_argument("--bot-key", required=required, default=None, help=help)


def _flag(parser: argparse.ArgumentParser, name: str, help: str, default: str | None = None) -> None:
    parser.add_argument(name, choices=FLAGS, required=default is None, default=default, help=help)


def _tenant_create_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    parser.add_argument("--name", required=True, help="the tenant's name")
    parser.add_argument("--kind", required=True, help="internal, customer or demo")
    parser.add_argument("--default-handover", required=True, help="phone_app, crm_inbox or workbench")
    parser.add_argument(
        "--retention-months",
        type=int,
        default=service.DEFAULT_RETENTION_MONTHS,
        help=f"how long conversations are kept (default {service.DEFAULT_RETENTION_MONTHS})",
    )


def _channel_create_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    _app_id(parser)
    _phone_number_id(parser)
    parser.add_argument("--waba-id", required=True, help="the WhatsApp Business Account's id")
    parser.add_argument("--display-number", required=True, help="the number customers see, country code first")
    parser.add_argument("--bot-selection", required=True, help="single, or menu (demo tenants only)")
    _bot_key(parser, required=False)
    _flag(parser, "--coexistence", "whether the number is also used in the WhatsApp Business app", "false")
    parser.add_argument("--handover", default=None, help="the channel's own handover; without it, the tenant's default")
    parser.add_argument(
        "--daily-limit",
        type=int,
        default=service.DEFAULT_DAILY_LIMIT,
        help=f"replies a day (default {service.DEFAULT_DAILY_LIMIT})",
    )


def _reply_scope_arguments(parser: argparse.ArgumentParser) -> None:
    _phone_number_id(parser)
    parser.add_argument("--reply-scope", required=True, help="nobody, listed or everyone")
    parser.add_argument(
        "--reply-numbers",
        nargs="*",
        default=None,
        metavar="NUMBER",
        help="replaces the reply list whole (none after it empties it); without it the list is kept",
    )


def _admin_numbers_arguments(parser: argparse.ArgumentParser) -> None:
    _phone_number_id(parser)
    parser.add_argument(
        "--admin-numbers",
        nargs="*",
        required=True,
        metavar="NUMBER",
        help="replaces the admin numbers whole; none after it turns admin commands off",
    )


def _handover_arguments(parser: argparse.ArgumentParser) -> None:
    _phone_number_id(parser)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--handover", help="phone_app, crm_inbox or workbench")
    which.add_argument("--tenant-default", action="store_true", help="follow the tenant's default handover")


def _channel_bot_arguments(parser: argparse.ArgumentParser) -> None:
    _phone_number_id(parser)
    parser.add_argument("--bot-selection", required=True, help="single, or menu (demo tenants only)")
    _bot_key(parser, required=False)


def _numbers(numbers: list[str] | None, what: str) -> str:
    """What a list of numbers became, without the numbers."""
    if numbers is None:
        return f"{what} kept"
    return f"{what} replaced" if numbers else f"{what} emptied"


def _bot_choice(args: argparse.Namespace) -> str:
    return f"bot selection {args.bot_selection}" + (f", bot {args.bot_key!r}" if args.bot_key else "")


# --- the read-only commands


def _present(flag: bool) -> str:
    return "present" if flag else "missing"


def _tenant_line(tenant: service.TenantView) -> str:
    return (
        f"{tenant.slug}  id={tenant.id}  name={tenant.name!r}  kind={tenant.kind}  status={tenant.status}  "
        f"default_handover={tenant.default_handover}  retention_months={tenant.retention_months}"
    )


def _list_tenants(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    tenants = service.list_tenants(connection)
    return Result([_tenant_line(tenant) for tenant in tenants] or ["no tenants"])


def _show_tenant(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    tenant = service.get_tenant(connection, args.slug)
    bots = service.list_bots(connection, args.slug)
    channels = service.list_channels(connection, args.slug)
    lines = [_tenant_line(tenant), f"  created {tenant.created_at}, updated {tenant.updated_at}"]
    lines.append(f"bots: {len(bots)}")
    for bot in bots:
        lines.append(
            f"  {bot.bot_key}  id={bot.id}  status={bot.status}  model={bot.config.get('model')}  "
            f"tools={json.dumps(bot.config.get('tools'), ensure_ascii=False)}  updated {bot.updated_at}"
        )
    lines.append(f"channels: {len(channels)}")
    for channel in channels:
        handover = channel.handover or f"the tenant's default ({tenant.default_handover})"
        lines += [
            f"  {channel.phone_number_id}  id={channel.id}  kind={channel.kind}  status={channel.status}  "
            f"app_id={channel.app_id}  waba_id={channel.waba_id}  display_number={channel.display_number}  "
            f"business token {_present(channel.has_business_token)}",
            f"    bot_selection={channel.bot_selection}  bot={channel.bot_key}  handover={handover}  "
            f"verification={channel.verification}  coexistence={str(channel.coexistence).lower()}  "
            f"daily_limit={channel.daily_limit}",
            f"    reply_scope={channel.reply_scope}  reply_numbers={', '.join(channel.reply_numbers) or '(none)'}",
            f"    admin_numbers={', '.join(channel.admin_numbers) or '(none)'}",
        ]
    return Result(lines)


def _list_meta_apps(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    apps = service.list_meta_apps(connection)
    lines = [
        f"{app.app_id}  id={app.id}  name={app.name!r}  app secret {_present(app.has_app_secret)}  "
        f"verify token {_present(app.has_verify_token)}  updated {app.updated_at}"
        for app in apps
    ]
    return Result(lines or ["no Meta Apps"])


def _recent_changes(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    changes = service.recent_changes(connection, slug=args.slug, limit=args.limit)
    lines = [
        f"{change.id}  {change.created_at}  {change.actor}  {change.action}  "
        f"{change.target_type} {change.target_id}  "
        f"{json.dumps(change.changes, ensure_ascii=False, sort_keys=True, default=str)}"
        for change in changes
    ]
    whose = f"the tenant {args.slug!r}" if args.slug else "no tenant"
    return Result(lines or [f"no changes recorded for {whose}"])


def _changes_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--slug", default=None, help="the tenant's; without it, the changes that belong to no tenant")
    parser.add_argument(
        "--limit",
        type=int,
        default=service.DEFAULT_RECENT,
        help=f"how many, newest first (default {service.DEFAULT_RECENT})",
    )


def _check_credentials(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    report = service.check_credentials(connection)
    lines = [
        f"{name}: {count.current} open with the current key, {count.previous} only with the previous key, "
        f"{count.unreadable} with neither"
        for name, count in report.items()
    ]
    if any(count.previous or count.unreadable for count in report.values()):
        lines.append(f"not every credential opens with {vault.KEY_VAR}")
        return Result(lines, FAILED)
    lines.append(f"every credential opens with {vault.KEY_VAR}")
    return Result(lines)


def _reencrypt(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    outcome = service.reencrypt_credentials(connection, actor=args.actor)
    lines = [
        f"{name}: {tally.reencrypted} re-encrypted, {tally.current} already on the current key"
        for name, tally in outcome.columns.items()
    ]
    lines.append("recorded in config_change" if outcome.changed else "nothing re-encrypted; nothing recorded")
    return Result(lines)


def _nothing(parser: argparse.ArgumentParser) -> None:
    pass


# --- the demo tenant


def _demo_seed_arguments(parser: argparse.ArgumentParser) -> None:
    # Not a service operation, so build_parser adds no --actor: it is added here.
    parser.add_argument("--actor", required=True, help="who is making this change, as config_change records it")
    _app_id(parser)
    parser.add_argument("--app-name", default=None, help="the Meta App's name; needed only to create it")
    parser.add_argument(
        "--waba-id", default=None, help="the demo number's WhatsApp Business Account id; needed only to create its channel"
    )
    parser.add_argument(
        "--display-number", default=None,
        help="the demo number as customers see it, country code first; needed only to create its channel",
    )


def _seeded_line(done: seed_demo.Done) -> str:
    return {
        seed_demo.CREATED: f"created {done.what} (id {done.id}); recorded in config_change",
        seed_demo.KEPT: f"already there, left as it was: {done.what} (id {done.id}); nothing recorded",
        seed_demo.IMPORTED: f"imported {done.what} (id {done.id}); recorded in config_change",
        seed_demo.REPLACED: f"replaced {done.what} (id {done.id}); recorded in config_change",
        seed_demo.UNCHANGED: f"nothing changed: {done.what} as its file says already (id {done.id}); nothing recorded",
    }[done.state]


def _demo_seed(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    seeded = seed_demo.seed(
        connection,
        actor=args.actor,
        app_id=args.app_id,
        app_name=args.app_name,
        waba_id=args.waba_id,
        display_number=args.display_number,
    )
    return Result([_seeded_line(done) for done in (seeded.tenant, seeded.meta_app, seeded.channel, *seeded.bots)])


COMMANDS: list[Command] = [
    # tenant
    _write(
        "tenant", "create", "create a tenant, active",
        service.create_tenant, _tenant_create_arguments,
        lambda args, inputs: {
            "slug": args.slug,
            "name": args.name,
            "kind": args.kind,
            "default_handover": args.default_handover,
            "retention_months": args.retention_months,
        },
        lambda args: f"tenant {args.slug!r}",
        creates=True,
    ),
    _write(
        "tenant", "set-status", "set a tenant's status",
        service.set_tenant_status,
        lambda parser: (_slug(parser), parser.add_argument("--status", required=True, help="active, suspended or closed")),
        lambda args, inputs: {"slug": args.slug, "status": args.status},
        lambda args: f"tenant {args.slug!r}: status {args.status}",
    ),
    _write(
        "tenant", "set-default-handover", "set a tenant's default handover",
        service.set_tenant_default_handover,
        lambda parser: (
            _slug(parser),
            parser.add_argument("--default-handover", required=True, help="phone_app, crm_inbox or workbench"),
        ),
        lambda args, inputs: {"slug": args.slug, "default_handover": args.default_handover},
        lambda args: f"tenant {args.slug!r}: default handover {args.default_handover}",
    ),
    _write(
        "tenant", "set-retention-months", "set how long a tenant's conversations are kept",
        service.set_tenant_retention_months,
        lambda parser: (_slug(parser), parser.add_argument("--retention-months", type=int, required=True)),
        lambda args, inputs: {"slug": args.slug, "retention_months": args.retention_months},
        lambda args: f"tenant {args.slug!r}: retention {args.retention_months} months",
    ),
    Command("tenant", "list", "list every tenant", _nothing, _list_tenants),
    Command("tenant", "show", "show a tenant with its bots and channels", _slug, _show_tenant),
    Command(
        "tenant", "changes", "list the latest configuration changes, newest first",
        _changes_arguments, _recent_changes,
    ),
    # meta-app
    _write(
        "meta-app", "create", "add a Meta App",
        service.create_meta_app,
        lambda parser: (_app_id(parser), parser.add_argument("--name", required=True, help="the Meta App's name")),
        lambda args, inputs: {
            "app_id": args.app_id,
            "name": args.name,
            "app_secret": inputs[APP_SECRET],
            "verify_token": inputs[VERIFY_TOKEN],
        },
        lambda args: f"Meta App {args.app_id!r}",
        creates=True,
        credentials=(APP_SECRET, VERIFY_TOKEN),
        description=_from_stdin(APP_SECRET, VERIFY_TOKEN),
    ),
    _write(
        "meta-app", "set-app-secret", "replace a Meta App's app secret",
        service.set_meta_app_secret, _app_id,
        lambda args, inputs: {"app_id": args.app_id, "app_secret": inputs[APP_SECRET]},
        lambda args: f"Meta App {args.app_id!r}: app secret replaced",
        credentials=(APP_SECRET,),
        description=_from_stdin(APP_SECRET),
    ),
    _write(
        "meta-app", "set-verify-token", "replace a Meta App's verify token",
        service.set_meta_app_verify_token, _app_id,
        lambda args, inputs: {"app_id": args.app_id, "verify_token": inputs[VERIFY_TOKEN]},
        lambda args: f"Meta App {args.app_id!r}: verify token replaced",
        credentials=(VERIFY_TOKEN,),
        description=_from_stdin(VERIFY_TOKEN),
    ),
    Command("meta-app", "list", "list every Meta App, without its credentials", _nothing, _list_meta_apps),
    # bot
    _write(
        "bot", "import", "import a bot's configuration into a tenant: a new bot, or its configuration replaced",
        service.import_bot,
        lambda parser: (
            _slug(parser),
            parser.add_argument("--file", required=True, help="the bot's configuration, a JSON file kept outside the repository"),
        ),
        lambda args, inputs: {"slug": args.slug, "config": inputs[CONFIG]},
        lambda args: f"tenant {args.slug!r}: bot from {args.file}",
        reads_bot_file=True,
    ),
    _write(
        "bot", "set-status", "enable or disable a tenant's bot",
        service.set_bot_status,
        lambda parser: (
            _slug(parser),
            _bot_key(parser, required=True),
            parser.add_argument("--status", required=True, help="active or disabled"),
        ),
        lambda args, inputs: {"slug": args.slug, "bot_key": args.bot_key, "status": args.status},
        lambda args: f"tenant {args.slug!r}: bot {args.bot_key!r} status {args.status}",
    ),
    # channel
    _write(
        "channel", "create", "add a WhatsApp channel to a tenant; it answers nobody until its reply scope is set",
        service.create_channel, _channel_create_arguments,
        lambda args, inputs: {
            "slug": args.slug,
            "app_id": args.app_id,
            "phone_number_id": args.phone_number_id,
            "waba_id": args.waba_id,
            "display_number": args.display_number,
            "business_token": inputs[BUSINESS_TOKEN],
            "bot_selection": args.bot_selection,
            "bot_key": args.bot_key,
            "coexistence": FLAGS[args.coexistence],
            "handover": args.handover,
            "daily_limit": args.daily_limit,
        },
        lambda args: f"channel {args.phone_number_id!r} of tenant {args.slug!r}",
        creates=True,
        credentials=(BUSINESS_TOKEN,),
        description=_from_stdin(BUSINESS_TOKEN),
    ),
    _write(
        "channel", "set-business-token", "replace a channel's business token",
        service.set_channel_business_token, _phone_number_id,
        lambda args, inputs: {"phone_number_id": args.phone_number_id, "business_token": inputs[BUSINESS_TOKEN]},
        lambda args: f"channel {args.phone_number_id!r}: business token replaced",
        credentials=(BUSINESS_TOKEN,),
        description=_from_stdin(BUSINESS_TOKEN),
    ),
    _write(
        "channel", "set-reply-scope", "set who a channel's AI answers",
        service.set_channel_reply_scope, _reply_scope_arguments,
        lambda args, inputs: {
            "phone_number_id": args.phone_number_id,
            "reply_scope": args.reply_scope,
            "reply_numbers": args.reply_numbers,
        },
        lambda args: (
            f"channel {args.phone_number_id!r}: reply scope {args.reply_scope}, "
            f"{_numbers(args.reply_numbers, 'reply numbers')}"
        ),
    ),
    _write(
        "channel", "set-admin-numbers", "set the numbers that may send a channel admin commands",
        service.set_channel_admin_numbers, _admin_numbers_arguments,
        lambda args, inputs: {"phone_number_id": args.phone_number_id, "admin_numbers": args.admin_numbers},
        lambda args: f"channel {args.phone_number_id!r}: {_numbers(args.admin_numbers, 'admin numbers')}",
    ),
    _write(
        "channel", "set-handover", "set a channel's own handover, or make it follow its tenant's default",
        service.set_channel_handover, _handover_arguments,
        lambda args, inputs: {"phone_number_id": args.phone_number_id, "handover": args.handover},
        lambda args: f"channel {args.phone_number_id!r}: handover {args.handover or 'the tenant default'}",
    ),
    _write(
        "channel", "set-bot", "set which bot a channel answers with",
        service.set_channel_bot, _channel_bot_arguments,
        lambda args, inputs: {
            "phone_number_id": args.phone_number_id,
            "bot_selection": args.bot_selection,
            "bot_key": args.bot_key,
        },
        lambda args: f"channel {args.phone_number_id!r}: {_bot_choice(args)}",
    ),
    _write(
        "channel", "set-daily-limit", "set a channel's daily limit",
        service.set_channel_daily_limit,
        lambda parser: (_phone_number_id(parser), parser.add_argument("--daily-limit", type=int, required=True)),
        lambda args, inputs: {"phone_number_id": args.phone_number_id, "daily_limit": args.daily_limit},
        lambda args: f"channel {args.phone_number_id!r}: daily limit {args.daily_limit}",
    ),
    _write(
        "channel", "set-coexistence", "set whether a channel's number is also used in the WhatsApp Business app",
        service.set_channel_coexistence,
        lambda parser: (_phone_number_id(parser), _flag(parser, "--coexistence", "true or false")),
        lambda args, inputs: {"phone_number_id": args.phone_number_id, "coexistence": FLAGS[args.coexistence]},
        lambda args: f"channel {args.phone_number_id!r}: coexistence {args.coexistence}",
    ),
    _write(
        "channel", "set-status", "enable or disable a channel",
        service.set_channel_status,
        lambda parser: (_phone_number_id(parser), parser.add_argument("--status", required=True, help="active or disabled")),
        lambda args, inputs: {"phone_number_id": args.phone_number_id, "status": args.status},
        lambda args: f"channel {args.phone_number_id!r}: status {args.status}",
    ),
    # credentials
    Command(
        "credentials", "reencrypt",
        f"move every credential {vault.PREVIOUS_KEY_VAR} opens onto {vault.KEY_VAR}",
        _nothing, _reencrypt, operation=service.reencrypt_credentials,
    ),
    Command(
        "credentials", "check",
        "count, for each encrypted column, the rows each key opens; exits 1 unless the current key opens all",
        _nothing, _check_credentials,
    ),
    # demo
    Command(
        "demo", "seed",
        f"create the {seed_demo.SLUG!r} demo tenant with its Meta App, the demo number's channel and the "
        "industry bots, or import the bots again into the one already there",
        _demo_seed_arguments, _demo_seed,
        description=(
            f"The credentials and the phone_number_id are this process's {seed_demo.APP_SECRET_VAR}, "
            f"{seed_demo.VERIFY_TOKEN_VAR}, {seed_demo.ACCESS_TOKEN_VAR} and {seed_demo.PHONE_NUMBER_ID_VAR}; "
            "a tenant, Meta App or channel already there is left as it is."
        ),
    ),
]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Configure this instance's tenants, Meta Apps, bots and channels (DESIGN.md section 5.4).",
        epilog=(
            f"Connects to {db.URL_VAR}, after checking {db.ENV_VAR} against the database's instance record. "
            "Every command that changes something needs --actor, who is making the change."
        ),
    )
    groups = parser.add_subparsers(dest="group", metavar="GROUP", required=True)
    for group, help in GROUPS.items():
        group_parser = groups.add_parser(group, help=help, description=help)
        commands = group_parser.add_subparsers(dest="name", metavar="COMMAND", required=True)
        for command in COMMANDS:
            if command.group != group:
                continue
            command_parser = commands.add_parser(
                command.name, help=command.help, description=f"{command.help}. {command.description}".strip()
            )
            if command.operation is not None:
                command_parser.add_argument(
                    "--actor", required=True, help="who is making this change, as config_change records it"
                )
            command.arguments(command_parser)
            command_parser.set_defaults(command=command)
    return parser


# --- running a command


def _check_instance(engine: Engine, env: str) -> None:
    """InstanceError unless the database's instance record names `env`; on a connection of its own."""
    try:
        with engine.connect() as connection:
            if not db.has_instance_table(connection):
                raise db.InstanceError(
                    f"this database has no {db.INSTANCE_TABLE} table: the migrations have not run "
                    "against it; refusing to use it"
                )
            db.check_instance(db.recorded_env(connection), env)
    except sa.exc.SQLAlchemyError as error:
        raise db.InstanceError(
            f"cannot read the instance record from the database {db.URL_VAR} names "
            f"({type(error).__name__}); refusing to use it"
        ) from None


def _execute(command: Command, args: argparse.Namespace) -> int:
    env = db.require_env(os.environ.get(db.ENV_VAR))
    engine = db.engine_from_url(os.environ.get(db.URL_VAR), feature=FEATURE)
    try:
        _check_instance(engine, env)
        inputs: dict[str, Any] = read_credentials(command.credentials) if command.credentials else {}
        if command.reads_bot_file:
            inputs[CONFIG] = read_bot_file(args.file)
        # Committed when the command returns, rolled back when it raises.
        with engine.begin() as connection:
            result = command.run(connection, args, inputs)
    finally:
        engine.dispose()
    for line in result.lines:
        print(line)
    return result.code


def _fail(message: str) -> int:
    print(f"{PROG}: error: {message}", file=sys.stderr)
    return FAILED


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = sys.argv[1:] if argv is None else list(argv)
    if not arguments:
        parser.print_help(sys.stderr)
        return USAGE_ERROR
    try:
        args = parser.parse_args(arguments)
    except SystemExit as exit:
        # argparse's own: 0 after --help, 2 for a usage error.
        return exit.code if isinstance(exit.code, int) else USAGE_ERROR
    try:
        return _execute(args.command, args)
    except (service.Refused, db.InstanceError, vault.VaultError, Failure) as error:
        return _fail(str(error))
    except KeyboardInterrupt:
        return _fail("interrupted; nothing was committed")
    except Exception as error:
        # Not its message: the driver's and SQLAlchemy's carry the statement's values.
        return _fail(
            f"the command failed with {type(error).__name__}; its message is not shown, "
            "as it can carry the values the command was given"
        )


if __name__ == "__main__":
    sys.exit(main())
