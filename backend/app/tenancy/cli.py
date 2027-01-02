"""The operator commands Acuven staff run in the container (CHAT-TASK-010).

DESIGN.md section 5.4 and R-8.1: `python -m app.tenancy.cli <group> <command>`.
Each operation of the tenant services (CHAT-009, CHAT-027) is one command here,
and a few read-only ones look at what is configured. The onboarding script
(024) and the workbench's operator commands add their subcommands to this one.
`demo seed` (CHAT-011) is not one operation but several: it writes the Demo
instance's own tenant through `app.tenancy.seed_demo`, and takes --actor itself.
So does `demo seed-acceptance` (CHAT-TASK-091), which writes the Demo's
workbench acceptance tenant and its fake conversations through
`app.tenancy.seed_acceptance`.

This module keeps no rules of its own and runs no SQL: it parses the arguments,
reads the credentials and files, calls the service layer in one transaction,
commits or rolls back, and prints what happened. Every check is the service's.

The commands that onboard a WhatsApp number (CHAT-030: channel exchange,
subscribe and check; CHAT-023: channel sync) wait on the operator and on Graph, and no transaction is
held open while they do: they are given the engine instead of a connection and
open short transactions of their own, each committed before anything is waited
on. The Graph requests are `app.tenancy.whatsapp_onboard`'s.

Before any command, CHATBOT_ENV has to name an instance and the database's
instance record has to say the same one (`app.tenancy.db`), or nothing is done.

The `workbench-account` commands (CHAT-TASK-044, DESIGN_WORKBENCH.md section
4.3) are the eight operations of `app.workbench.accounts`, each with --tenant,
--actor and --reason, the reason passed on as given. Each operation opens and
commits its own transaction, run again on a deadlock (CHAT-TASK-052), so they
are given the engine. Once `disable` is committed, the supervisors are told of
the queues the account's conversations went into (CHAT-TASK-061's
`followup.notify` and `remind`); that failing is a line in the log, and the
command's output and exit code are as they would be without it.
`create-crm` (CHAT-TASK-102, DESIGN_CRM_LINK.md L-8 and L-9) opens an account
bound to a CRM user, given by --crm-user-ref: it has no password, so nothing is
asked for and standard input is not read. The CRM is not asked whether it has
that user. `reset-password` refuses an account bound to a CRM user before the
password is asked for; the other commands take one as any other.

The `assignment` commands (CHAT-TASK-072, DESIGN_WORKBENCH.md section 9 and
W-15) switch a channel's assignment on and off: CHAT-TASK-071's
`app.workbench.switch.enable` and `disable`, each opening its own transaction,
with --phone-number-id, --actor and --reason. A refusal says why and what to do.

The `crm-link` commands (CHAT-TASK-102, DESIGN_CRM_LINK.md section 5 and L-14)
link a channel to the CRM and unlink it: CHAT-TASK-094's
`app.workbench.crm_link.link` and `unlink`, each opening its own transaction,
with --phone-number-id, --actor and --reason; `disable` also needs --handover,
which has no default. What they print -- whether anything changed, the
handover before and after, how many channels stay linked -- is the operation's
result, and what the CRM's side has to do next follows a change, never no
change. A refusal says why and what to do. `tenant show` says whether each
channel is linked.

Every handover argument -- a tenant's default, a channel's own, the one
`crm-link disable` sets -- takes one of `service.HANDOVERS`, the models' list
(DESIGN_CRM_LINK.md section 15 rules 15 and 21); the CRM inbox is not one, the
CRM having no reply box.

The `channel-template` commands (CHAT-TASK-073, DESIGN_WORKBENCH.md sections 5.12,
9 and W-15) register and disable a channel's templates Meta approved:
`app.workbench.templates.add` and `disable`, with --phone-number-id, --actor and
--reason, in the command's one transaction as the channel commands are. `add`
reads the body from a UTF-8 file; the tidying and every check are the module's.

The `web-channel` commands (CHAT-TASK-163, DESIGN_WEB_CHAT.md section 4.1) are
CHAT-TASK-162's seven operations on a web chat channel, in the command's one
transaction as the channel commands are. `create` names the tenant by --slug,
the others the channel by --site-key; the allowed origins are --allowed-origin
given once for each, all of them at once, replacing the list whole. `create`
prints the new site_key and how to enable the channel, which starts disabled.
`tenant show` shows a web chat channel by its own fields, with no Meta ones.

The `integration` commands (CHAT-TASK-189, DESIGN_INTEGRATION.md sections 3.1
and 15.10) are app.integrations.service's six writes, its list and its fetch of
the manifest, an integration named by its tenant's --slug and its --kind.
`generate-key` shows the key it made, once: it refuses standard output that is
not a terminal before the database is reached, and prints the key, with the
public id and version it goes with, only once its transaction is committed, as
every command's output is; a commit that fails shows none. `check` fetches the
manifest at once: it reads the integration in a short transaction of its own,
as `channel check` does, and the service's fetch opens its own; a check that
failed says its error code and where, and exits 1. What the business system
wrote is printed only through `transcribed`. `set-packs`, `set-restricted` and
`packs` (CHAT-TASK-203, DESIGN_CAPABILITY_PACKS.md 13.5) are
app.integrations.pack_service's two writes and its status, each problem printed
by its code and parameters with the module's Chinese and English explanation;
a manifest that cannot be read is said there, and exits 0. `set-link-hosts`
(CHAT-TASK-211, DESIGN_MORE_PACKS.md 12.4) is its write of the hosts order
links may use, --host once for each or --clear. `accept`
(CHAT-TASK-206, 13.6) is app.integrations.acceptance_run's three steps, its
operation pack_service's `store_acceptance`, once for each pack: it holds no
transaction while the business system is asked, and reads test members a and
b and the delivery pack's places from standard input, one line of JSON, only
when a pack it runs needs them, after the database is let go and before
anything is asked (CHAT-TASK-213). It exits 1 when a pack is not stored, or
did not pass. The enquiry, quotes and service packs are run too
(CHAT-TASK-240): --preview-tested, once for each, says their business system
tests that a preview keeps nothing; one not said is unverified, one said that
the run does not check sends nothing.

The `capability` commands (CHAT-TASK-190, DESIGN_INTEGRATION.md 3.3, 15.8 and
15.10) are app.integrations.capabilities' three writes and its list, a
capability named by its integration's --slug and --kind and its --name.
`open` without --review-code only prints what the model will read -- the
title, description, level, whether a member is needed, the input schema as
written -- with the review code and what the operator must be told, changes
nothing and exits 1; with the code it opens. `list` and that printing say each
capability's role and pack and why it cannot be opened now, apart from why it
cannot be used (DESIGN_CAPABILITY_PACKS.md 13.4); one with no role is opened
only with --outside-packs. `web-channel generate-identity-key`
and `revoke-identity-key` are app.integrations.channel_identity's two writes;
generating shows the key as `integration generate-key` does.

The `contact` commands (CHAT-TASK-239, DESIGN_CONTACT_FORM.md 7 and 12.11)
find, show and delete the contact details customers handed over, for Acuven
staff only; the rules are app.integrations.contact_admin's, a tenant named by
its --slug. What `find` looks for is one line of JSON read from standard input,
never an argument, so no phone or email is left in the shell's history; it is
read and checked, as a reason is, before the database is reached, and no
output, error or record carries it. `find` lists the details partly hidden;
`show` gives one in full and is recorded before anything is printed, so a
commit that fails shows nothing; `delete` only lists what it would delete
until given --delete, and says the business system's copy is the merchant's
to delete.

Credentials are never arguments, where the shell's history and the process
list would keep them: they are read from standard input, without echo when it
is a terminal and one per line when it is not. A workbench account's temporary
password is stricter: typed twice at a terminal without echo, and taken exactly
as typed, or refused; never piped in, nor read from the environment. No output
or error here carries one, nor a digest, nor the connection string. Phone numbers are printed only by the commands
that show a tenant and by channel check, which shows the number's display
number, as SCHEMA_PHASE0.md allows; none is ever logged.

Exit codes: 0 done, 2 a usage error, 1 anything else, always without a
traceback. An unexpected error is reported by its type alone, since the
driver's and SQLAlchemy's messages can quote the values a statement was given.
"""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.integrations import (
    acceptance, acceptance_run, capabilities, channel_identity, contact_admin, contacts, pack_service,
)
from app.integrations import manifest as manifests
from app.integrations import packs as pack_rules
from app.integrations import service as integrations
from app.tenancy import db, seed_acceptance, seed_demo, service, vault, whatsapp_onboard
from app.workbench import accounts, crm_link, followup, switch, templates

logger = logging.getLogger(__name__)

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
# The handovers an argument can give, as its help lists them (DESIGN_CRM_LINK.md section 15 rules 15 and 21).
HANDOVER_CHOICES = " or ".join(service.HANDOVERS)

GROUPS = {
    "tenant": "tenants, and the record of configuration changes",
    "meta-app": "the Meta Apps the instance's channels are reached through",
    "bot": "a tenant's bots",
    "channel": "a tenant's WhatsApp channels",
    "web-channel": "a tenant's web chat channels, the chat window on a website",
    "credentials": "the encrypted credentials: re-encrypting and checking them",
    "demo": "the Demo instance's own tenants: the industry demo, and the workbench acceptance tenant",
    "workbench-account": "a tenant's workbench accounts",
    "assignment": "whether a channel assigns its conversations to the workbench's colleagues",
    "channel-template": "the message templates Meta approved for a channel, for the workbench",
    "crm-link": "whether a channel is linked to the CRM, its handover changed with it",
    "integration": (
        "a tenant's business systems: connecting one, its keys in both directions, its manifest and its packs"
    ),
    "capability": "a business system's capabilities: each opened after its review, closed, or tightened",
    "contact": "the contact details customers handed over to a business system: found, shown and deleted",
}
WORKBENCH_ACCOUNT = "workbench-account"
ASSIGNMENT = "assignment"
CHANNEL_TEMPLATE = "channel-template"
CRM_LINK = "crm-link"
WEB_CHANNEL = "web-channel"
INTEGRATION = "integration"
CAPABILITY = "capability"
CONTACT = "contact"


class Failure(Exception):
    """An input this module could not read; the message says which, never what it held."""


@dataclass
class Result:
    """What a command prints once its transaction is committed, and its exit code."""

    lines: list[str]
    code: int = OK


# Given a Connection in the command's one transaction, or the Engine when the command opens its own.
Run = Callable[[Any, argparse.Namespace, dict[str, Any]], Result]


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
    # Given the Engine, not a Connection: it opens short transactions of its own.
    own_transactions: bool = False
    # Prints a secret it made, once: refused before the database unless standard output is a terminal.
    shows_secret: bool = False
    # Reads and checks, before the database is reached, what the command is given beside its arguments.
    before: Callable[[argparse.Namespace], dict[str, Any]] | None = None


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


def read_template_body(path: str) -> str:
    """The text in the file at `path`, as it is; tidying and judging it is app.workbench.templates'."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        raise Failure(f"the template body file {path} does not exist") from None
    except OSError as error:
        raise Failure(f"cannot read the template body file {path}: {error.strerror}") from None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Failure(f"the template body file {path} is not UTF-8 text") from None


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
    parser.add_argument("--default-handover", required=True, help=HANDOVER_CHOICES)
    parser.add_argument(
        "--retention-months",
        type=int,
        default=service.DEFAULT_RETENTION_MONTHS,
        help=f"how long conversations are kept (default {service.DEFAULT_RETENTION_MONTHS})",
    )


# DESIGN_WEB_CHAT.md K-3: the daily cleanup never deletes the web chat's messages (CHAT-TASK-160).
RETENTION_DESCRIPTION = (
    "The web chat's conversations, of the window on a website, are kept for good and not by this retention;"
    " one is deleted by hand when asked (N-4)."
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
    which.add_argument("--handover", help=HANDOVER_CHOICES)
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


# --- web chat channels (CHAT-TASK-163)


def _site_key(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--site-key", required=True, help="the web chat channel's site_key")


def _allowed_origins(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--allowed-origin",
        dest="allowed_origins",
        action="append",
        required=True,
        metavar="ORIGIN",
        help=(
            f"a site that may embed the window, https://host or https://host:port; once for each, 1 to "
            f"{service.MAX_ORIGINS}, all of them: they replace the list whole"
        ),
    )


def _contact_number(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--contact-number", required=True, help="the number \"continue on WhatsApp\" goes to, country code first"
    )


def _privacy_url(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--privacy-url", required=True, help="the privacy policy's https address")


def _web_channel_create_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    _bot_key(parser, required=True)
    _allowed_origins(parser)
    _contact_number(parser)
    _privacy_url(parser)
    parser.add_argument(
        "--site-daily-limit",
        type=int,
        default=service.DEFAULT_SITE_DAILY_LIMIT,
        help=f"messages the whole site is answered a day (default {service.DEFAULT_SITE_DAILY_LIMIT})",
    )


def _web_channel_named(site_key: str) -> str:
    return f"web chat channel {site_key!r}"


def _web_channel_create(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    created = service.create_web_channel(
        connection,
        actor=args.actor,
        slug=args.slug,
        bot_key=args.bot_key,
        allowed_origins=args.allowed_origins,
        contact_number=args.contact_number,
        privacy_url=args.privacy_url,
        site_daily_limit=args.site_daily_limit,
    )
    return Result([
        f"created {_web_channel_named(created.site_key)} of tenant {args.slug!r} (id {created.id}); "
        "recorded in config_change",
        f"site_key {created.site_key}",
        f"the channel is {service.DISABLED}: once it is set up, enable it with {PROG} {WEB_CHANNEL} set-status "
        f"--actor ACTOR --site-key {created.site_key} --status {service.ACTIVE}",
    ])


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


def _web_channel_lines(channel: service.ChannelView) -> list[str]:
    """A web chat channel as stored: no Meta field, and its handover its own, never the tenant's default (D-3)."""
    return [
        f"  {channel.site_key}  id={channel.id}  kind={channel.kind}  status={channel.status}",
        f"    bot={channel.bot_key}  handover={channel.handover}  site_daily_limit={channel.site_daily_limit}",
        f"    allowed_origins={', '.join(channel.allowed_origins or []) or '(none)'}",
        f"    contact_number={channel.contact_number}  privacy_url={channel.privacy_url}",
    ]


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
        if channel.kind == service.WEBCHAT:
            lines += _web_channel_lines(channel)
            continue
        handover = channel.handover or f"the tenant's default ({tenant.default_handover})"
        lines += [
            f"  {channel.phone_number_id}  id={channel.id}  kind={channel.kind}  status={channel.status}  "
            f"app_id={channel.app_id}  waba_id={channel.waba_id}  display_number={channel.display_number}  "
            f"business token {_present(channel.has_business_token)}",
            f"    bot_selection={channel.bot_selection}  bot={channel.bot_key}  handover={handover}  "
            f"verification={channel.verification}  coexistence={str(channel.coexistence).lower()}  "
            f"daily_limit={channel.daily_limit}  crm_linked={'true' if channel.crm_linked else 'false'}",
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


# --- the workbench acceptance tenant (CHAT-TASK-091)

ACCEPTANCE_DESCRIPTION = (
    f"Makes the tenant {seed_acceptance.SLUG!r} ({seed_acceptance.NAME}), a {service.DEMO} tenant whose default "
    f"handover is the {service.WORKBENCH}; one channel on the Meta App --app-id names, which has to be in the "
    f"database already, with bot selection {service.MENU}, answering {service.NOBODY}, handed over to the "
    f"{service.WORKBENCH} of its own and not assigning, its numbers and business token plainly fake, so a "
    "reply sent on it by mistake is refused by Meta; and one conversation with the AI for each of two fake "
    "customers, whose last message was three days ago, so their 24-hour window is closed. No bot, account, "
    "group or template is made. Run again, the tenant and the channel are left as they are, and each "
    "conversation only has its latest message time moved forward to now, so the daily cleanup keeps it; that "
    "is newer than the last message shown, as accepted. Each customer's messages are written once: a "
    "conversation whose row went is made again without them, and only one whose messages went gets them "
    "again. Accepted too: until a newer message comes, the console's summary asked for without a number "
    "points at one of these conversations, and the console's customer list shows the two customers. "
    "Refused, writing nothing: a database that is not the demo instance's, a Meta App not there, a tenant "
    "with the slug that is not a demo tenant or does not hand over to the workbench by default, the fake "
    "phone_number_id on another tenant or Meta App, and a channel someone has handed over elsewhere, set to "
    "assign or to answer someone: it is not set back. A tenant or channel not active is left so, and said. "
    f"Next: open a colleague's account in it with {PROG} {WORKBENCH_ACCOUNT} create --tenant "
    f"{seed_acceptance.SLUG}; never set that account online (B-4)."
)


def _seed_acceptance_arguments(parser: argparse.ArgumentParser) -> None:
    # Not a service operation, so build_parser adds no --actor: it is added here.
    parser.add_argument("--actor", required=True, help="who is making this change, as config_change records it")
    parser.add_argument(
        "--app-id", required=True, help="the app_id of the Demo's Meta App, already in the database"
    )


def _accepted_line(done: seed_acceptance.Done) -> str:
    recorded = "recorded in config_change" if done.recorded else "nothing recorded"
    line = {
        seed_acceptance.CREATED: f"created {done.what} (id {done.id}); {recorded}",
        seed_acceptance.KEPT: f"already there, left as it was: {done.what} (id {done.id}); {recorded}",
        seed_acceptance.REFRESHED: (
            f"already there, only its latest message time moved to now: {done.what} (id {done.id}); {recorded}"
        ),
        seed_acceptance.REFILLED: (
            f"already there without its messages, which are written again: {done.what} (id {done.id}); "
            f"its latest message time moved to now and its customer's last message time set anew; {recorded}"
        ),
        seed_acceptance.RECREATED: (
            f"created again, its messages already there and not written again: {done.what} (id {done.id}); "
            f"{recorded}"
        ),
    }[done.state]
    return f"{line}; {done.note}" if done.note else line


def _seed_acceptance(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    seeded = seed_acceptance.seed(connection, actor=args.actor, app_id=args.app_id, now=_now())
    return Result([_accepted_line(done) for done in (seeded.tenant, seeded.channel, *seeded.conversations)])


# --- onboarding a WhatsApp number (CHAT-030)

# What each input is called, in the order exchange reads them.
CODE = "code"
WABA_ID = "WABA id"
PHONE_NUMBER_ID = "phone_number_id"
# How long after onboarding Meta takes a coexistence number's sync requests.
SYNC_HOURS = 24
CODE_SPENT = "a code is good once and for 30 seconds: go through Embedded Signup again for a new one"
NOT_SAVED = "the business token was not saved: go through Embedded Signup again for a new code"

EXCHANGE_DESCRIPTION = (
    f"Reads Embedded Signup's one-time {CODE} from standard input, without echo at a terminal, and exchanges it "
    f"for the business token at once; then asks for the {WABA_ID} and the {PHONE_NUMBER_ID}, echoed, until the "
    "channel is written or Ctrl-C. When standard input is not a terminal the three are one per line in that "
    "order, and the first failure ends the command. A phone_number_id without a channel gets a new one, with "
    "coexistence on and answering nobody; one this tenant already has on the same Meta App and WABA only has "
    "its business token replaced. "
    "Everything is checked before the code is asked for, so a number that already has a channel needs "
    "--bot-selection, --bot-key and --handover that pass the checks too, although they then change nothing: "
    "whether it has one is known only once the code is spent, and refusing too much wastes no code. This is "
    "meant. A tenant with no active bot needs one enabled with bot set-status first. "
    f"Mind: a second channel of the {seed_demo.SLUG} tenant stops the demo entry. A coexistence number's syncs "
    f"can be requested only within {SYNC_HOURS} hours of onboarding, and Meta gives each once: after channel "
    "subscribe, run "
    + " and ".join(f"channel sync --sync-type {sync_type}" for sync_type in whatsapp_onboard.SYNC_TYPES)
    + "."
)


class _Retry(Exception):
    """One try at the WABA id and phone_number_id that failed; the message says why, never a credential."""


def _channel_exchange_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    _app_id(parser)
    parser.add_argument("--bot-selection", required=True, help="single, or menu (demo tenants only)")
    _bot_key(parser, required=False)
    parser.add_argument(
        "--handover", default=None, help="a new channel's own handover, as with channel create; without it, the tenant's default"
    )


def _read_line(name: str, interactive: bool) -> str:
    """One value without surrounding whitespace, echoed at a terminal; EOFError once the input has ended."""
    if interactive:
        return input(f"{name}: ").strip()
    value = sys.stdin.readline()
    if not value:
        raise EOFError
    return value.strip()


def _connect(engine: Engine, args: argparse.Namespace, token: str, waba_id: str, phone_number_id: str) -> service.Connected:
    """One try: the number confirmed to be in the WABA, then the channel written in a transaction of its own."""
    try:
        service.check_meta_id(waba_id, "waba_id")
        service.check_meta_id(phone_number_id, "phone_number_id")
        shown = whatsapp_onboard.display_number(token=token, waba_id=waba_id, phone_number_id=phone_number_id)
    except (service.Refused, whatsapp_onboard.GraphFailed) as error:
        raise _Retry(str(error)) from None
    if shown is None:
        raise _Retry(f"the WABA {waba_id!r} has no number with the phone_number_id {phone_number_id!r}")
    try:
        with engine.begin() as connection:
            return service.connect_channel(
                connection,
                actor=args.actor,
                slug=args.slug,
                app_id=args.app_id,
                phone_number_id=phone_number_id,
                waba_id=waba_id,
                display_number=shown,
                business_token=token,
                bot_selection=args.bot_selection,
                bot_key=args.bot_key,
                handover=args.handover,
            )
    except (service.Refused, vault.VaultError) as error:
        raise _Retry(str(error)) from None
    except Exception as error:
        # Not its message: the driver's and SQLAlchemy's carry the statement's values.
        raise _Retry(
            f"writing the channel failed with {type(error).__name__}; its message is not shown, "
            "as it can carry the values it was given"
        ) from None


def _connected_lines(args: argparse.Namespace, phone_number_id: str, connected: service.Connected) -> list[str]:
    channel = f"channel {phone_number_id!r} of tenant {args.slug!r} (id {connected.id})"
    if connected.created:
        lines = [f"created {channel}, with coexistence on; recorded in config_change"]
    else:
        lines = [f"replaced the business token of {channel}, and nothing else; recorded in config_change"]
    lines.append(f"the channel is {connected.status}, with reply scope {connected.reply_scope}")
    subscribe = f"{PROG} channel subscribe --actor ACTOR --phone-number-id {phone_number_id}"
    if connected.status == service.ACTIVE:
        lines.append(f"next: {subscribe}")
    else:
        lines.append(
            f"next: enable it with {PROG} channel set-status --actor ACTOR --phone-number-id {phone_number_id} "
            f"--status {service.ACTIVE}, then {subscribe}"
        )
    lines.append(
        f"then, for a coexistence number, its two syncs, each once and within {SYNC_HOURS} hours of onboarding:"
    )
    for sync_type in whatsapp_onboard.SYNC_TYPES:
        lines.append(f"  {PROG} channel sync --actor ACTOR --phone-number-id {phone_number_id} --sync-type {sync_type}")
    return lines


def _channel_exchange(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    # Everything that can be judged before the code is spent, the code being good once.
    service.check_actor(args.actor)
    service.check_handover(args.handover)
    with engine.begin() as connection:
        onboarding = service.check_onboarding(connection, args.slug, args.app_id, args.bot_selection, args.bot_key)
    code = read_credentials((CODE,))[CODE]
    try:
        token = whatsapp_onboard.exchange_code(app_id=args.app_id, app_secret=onboarding.app_secret, code=code)
    except whatsapp_onboard.GraphFailed as error:
        raise Failure(f"{error}; {CODE_SPENT}") from None
    except KeyboardInterrupt:
        raise Failure(f"interrupted while the code was being exchanged; nothing was saved; {CODE_SPENT}") from None
    interactive = sys.stdin.isatty()
    try:
        while True:
            try:
                waba_id = _read_line(WABA_ID, interactive)
                phone_number_id = _read_line(PHONE_NUMBER_ID, interactive)
            except EOFError:
                raise Failure(f"the input ended before the {WABA_ID} and the {PHONE_NUMBER_ID}; {NOT_SAVED}") from None
            try:
                connected = _connect(engine, args, token, waba_id, phone_number_id)
            except _Retry as error:
                if not interactive:
                    raise Failure(f"{error}; {NOT_SAVED}") from None
                print(
                    f"{error}. Give the {WABA_ID} and the {PHONE_NUMBER_ID} again, or press Ctrl-C to stop.",
                    file=sys.stderr,
                )
                continue
            return Result(_connected_lines(args, phone_number_id, connected))
    except KeyboardInterrupt:
        raise Failure(f"interrupted; {NOT_SAVED}") from None


def _channel_subscribe(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    # Recorded and committed first: the request may fail, or leave its result unknown.
    with engine.begin() as connection:
        outcome = service.request_channel_subscription(
            connection, actor=args.actor, phone_number_id=args.phone_number_id
        )
        access = service.channel_access(connection, args.phone_number_id)
    what = f"the Meta App to the WABA {access.waba_id!r} of channel {args.phone_number_id!r}"
    again = "the request is recorded in config_change; this command can be run again"
    try:
        whatsapp_onboard.subscribe(token=access.business_token, waba_id=access.waba_id)
    except whatsapp_onboard.GraphFailed as error:
        if error.unknown:
            raise Failure(f"{error}; whether Meta subscribed {what} is not known; {again}") from None
        raise Failure(f"{error}; {what} is not subscribed; {again}") from None
    except KeyboardInterrupt:
        raise Failure(f"interrupted; whether Meta subscribed {what} is not known; {again}") from None
    return Result([f"subscribed {what} (id {outcome.id}); recorded in config_change"])


def _channel_sync_arguments(parser: argparse.ArgumentParser) -> None:
    _phone_number_id(parser)
    parser.add_argument(
        "--sync-type", required=True, choices=whatsapp_onboard.SYNC_TYPES,
        help="history (the chats) or smb_app_state_sync (the contacts); one at a time",
    )


def _sync_files(channel_id: int, sync_type: str) -> str:
    """Where the callback writes the channel's sync (app.channels.coexistence), without a date."""
    return f"{{COEXISTENCE_DIR}}/{{CHATBOT_ENV}}/{channel_id}/{sync_type}-YYYYMMDD.jsonl"


def _channel_sync(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    # Recorded and committed first, as with subscribe: the request may fail, or leave its result unknown.
    with engine.begin() as connection:
        outcome = service.request_channel_sync(
            connection, actor=args.actor, phone_number_id=args.phone_number_id, sync_type=args.sync_type
        )
        access = service.channel_access(connection, args.phone_number_id)
    what = f"the {args.sync_type} sync of channel {args.phone_number_id!r}"
    files = _sync_files(outcome.id, args.sync_type)
    recorded = "the request is recorded in config_change"
    unknown = (
        f"whether Meta started {what} is not known, and Meta gives each sync only once: do not run this "
        f"command again at once, but first look in the channel's sync files ({files}) or the logs for its data; "
        f"{recorded}"
    )
    try:
        request_id = whatsapp_onboard.request_sync(
            token=access.business_token, phone_number_id=args.phone_number_id, sync_type=args.sync_type
        )
    except whatsapp_onboard.GraphFailed as error:
        if error.unknown:
            raise Failure(f"{error}; {unknown}") from None
        raise Failure(f"{error}; {what} was not started; {recorded}; this command can be run again") from None
    except KeyboardInterrupt:
        raise Failure(f"interrupted; {unknown}") from None
    return Result([
        f"requested {what} (id {outcome.id}), Meta's request_id {request_id or 'unknown'}; recorded in config_change",
        f"Meta pushes the data through the callbacks; it is written to the channel's sync files, {files}",
    ])


def _status_value(value: Any) -> str:
    if value is None or value == "":
        return "unknown"
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def _channel_check(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    with engine.begin() as connection:
        access = service.channel_access(connection, args.phone_number_id)
    try:
        status = whatsapp_onboard.number_status(token=access.business_token, phone_number_id=args.phone_number_id)
    except whatsapp_onboard.GraphFailed as error:
        raise Failure(str(error)) from None
    return Result([f"{name}: {_status_value(status.get(name))}" for name in whatsapp_onboard.STATUS_FIELDS])


# --- workbench accounts (CHAT-TASK-044)

PASSWORD = "temporary password"
NOTHING_WRITTEN = "nothing was written"
PASSWORD_DESCRIPTION = (
    f"The {PASSWORD} is typed twice at a terminal, without echo, and taken exactly as typed, surrounding "
    "spaces included; it is never an argument or an environment variable, and standard input that is not a "
    "terminal is refused. Everything that can be checked is checked before it is asked for."
)
RESET_PASSWORD_DESCRIPTION = (
    f"{PASSWORD_DESCRIPTION} An account bound to a CRM user has no password and is refused before it is asked for."
)
CRM_ACCOUNT_DESCRIPTION = (
    "The account is bound to the CRM user for good and has no password, nor a temporary one: its user signs in "
    "from the CRM only (DESIGN_CRM_LINK.md L-8). So nothing is asked for and standard input is not read. It is "
    "never Acuven staff's and does not expire. --crm-user-ref is the user's id exactly as the CRM has it, "
    f"1 to {accounts.MAX_CRM_USER_REF} visible ASCII characters without spaces; this command does not ask the "
    "CRM whether it has that user, so copy the id from the CRM. A CRM user is bound to one account of a tenant, "
    "enabled or disabled: when that person comes back, enable their old account again. The role is set here "
    "and is not kept in step with the user's role in the CRM; disabling the user in the CRM does not disable "
    "this account, so disable it here too (L-9)."
)
CRM_BOUND_HINT = (
    f"there is no password to reset; to stop it signing in, disable it with {PROG} {WORKBENCH_ACCOUNT} disable; "
    f"{NOTHING_WRITTEN}"
)
# What to do about the refusals of app.workbench.accounts that need more than they say, by their kind.
ACCOUNT_HINTS = {
    accounts.CRM_BOUND: CRM_BOUND_HINT,
    accounts.INVALID_CRM_USER_REF: f"give the CRM user's id exactly as the CRM shows it; {NOTHING_WRITTEN}",
    accounts.CRM_USER_TAKEN: (
        f"if it is that person coming back, enable that account again with {PROG} {WORKBENCH_ACCOUNT} enable; "
        f"if not, check the CRM user's id; {NOTHING_WRITTEN}"
    ),
}


def read_new_password() -> str:
    """A temporary password typed twice without echo, exactly as typed; only ever at a terminal."""
    if not sys.stdin.isatty():
        raise Failure(
            f"standard input is not a terminal: the {PASSWORD} is only typed at one, twice without echo; "
            f"{NOTHING_WRITTEN}"
        )
    try:
        first = getpass.getpass(f"{PASSWORD}: ")
        second = getpass.getpass(f"{PASSWORD}, again: ")
    except EOFError:
        raise Failure(f"the input ended before the {PASSWORD} was typed twice; {NOTHING_WRITTEN}") from None
    except KeyboardInterrupt:
        raise Failure(f"interrupted while the {PASSWORD} was typed; {NOTHING_WRITTEN}") from None
    if first != second:
        raise Failure(f"the two {PASSWORD}s typed differ; {NOTHING_WRITTEN}")
    return first


def _now() -> datetime:
    """The moment, in the container's local time, as app.workbench.accounts takes it."""
    return datetime.now()


def _account_arguments(parser: argparse.ArgumentParser) -> None:
    # --actor is build_parser's, as for every command that changes something.
    parser.add_argument("--tenant", required=True, help="the tenant's slug")
    parser.add_argument("--reason", required=True, help="why this change is made, as config_change records it")
    parser.add_argument("--username", required=True, help="the account's username")


def _account_create_arguments(parser: argparse.ArgumentParser) -> None:
    _account_arguments(parser)
    parser.add_argument("--role", required=True, help="agent or supervisor")
    parser.add_argument(
        "--platform-staff", action="store_true", help="an Acuven staff account; needs --expires-in-days"
    )
    parser.add_argument(
        "--expires-in-days", type=int, default=None,
        help=f"an Acuven staff account's expiry, {accounts.MIN_EXPIRY_DAYS} to {accounts.MAX_EXPIRY_DAYS} days from now",
    )


def _account_reported(change: accounts.AccountChange, args: argparse.Namespace, says: str) -> Result:
    """The username as stored, the account's id and what became of it; never a password, digest or number."""
    account = f"workbench account {accounts.check_username(args.username)!r} (id {change.account_id})"
    if not change.changed:
        return Result([f"nothing changed: {account}: {says} already; nothing recorded"])
    return Result([
        f"{says}: {account}; {change.sessions_revoked} sessions revoked, {change.notices} supervisor notices; "
        "recorded in config_change"
    ])


def _account_common(args: argparse.Namespace) -> dict[str, Any]:
    return {"actor": args.actor, "reason": args.reason, "slug": args.tenant, "username": args.username}


def _before_the_password(engine: Engine, args: argparse.Namespace, *, creating: bool) -> None:
    """Everything the password is not needed for, checked before it is asked for: so no one types it in vain."""
    service.check_actor(args.actor)
    accounts.check_reason(args.reason)
    username = accounts.check_username(args.username)
    if creating:
        accounts.check_role(args.role)
        if args.expires_in_days is not None:
            accounts.check_expiry_days(args.expires_in_days)
    with engine.begin() as connection:
        found = accounts.find_account(connection, slug=args.tenant, username=args.username)
    if not found.tenant_found:
        raise Failure(f"no tenant has the slug {args.tenant!r}; {NOTHING_WRITTEN}")
    if creating and found.tenant_closed:
        raise Failure(f"the tenant {args.tenant!r} is {accounts.CLOSED}: no account is opened in it; {NOTHING_WRITTEN}")
    if creating and found.account_found:
        raise Failure(f"the tenant {args.tenant!r} already has an account {username!r}; {NOTHING_WRITTEN}")
    if not creating and not found.account_found:
        raise Failure(f"the tenant {args.tenant!r} has no account {username!r}; {NOTHING_WRITTEN}")
    if not creating and found.passwordless:
        raise Failure(
            f"the account {username!r} of the tenant {args.tenant!r} is bound to a CRM user and has no password: "
            f"it signs in from the CRM only; {CRM_BOUND_HINT}"
        )


def _account_create(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    # The lookup's transaction is over before the prompt: none is held open while the operator types.
    _before_the_password(engine, args, creating=True)
    password = read_new_password()
    change = accounts.create_account(
        engine,
        **_account_common(args),
        role=args.role,
        password=password,
        now=_now(),
        platform_staff=args.platform_staff,
        expires_in_days=args.expires_in_days,
    )
    return _account_reported(change, args, "created")


def _account_create_crm_arguments(parser: argparse.ArgumentParser) -> None:
    _account_arguments(parser)
    parser.add_argument("--role", required=True, help="agent or supervisor; set here, not taken from the CRM")
    parser.add_argument(
        "--crm-user-ref", required=True, help="the CRM user's id, exactly as the CRM has it; bound for good"
    )


_CORRECT_AND_AGAIN = f"correct it and run the command again; {NOTHING_WRITTEN}"
# What to do about the other refusals create-crm meets, by their kind; ACCOUNT_HINTS has the CRM user's own.
CREATE_CRM_HINTS = {
    accounts.INVALID_ACTOR: _CORRECT_AND_AGAIN,
    accounts.INVALID_REASON: f"say why in --reason and run the command again; {NOTHING_WRITTEN}",
    accounts.INVALID_SLUG: f"{PROG} tenant list lists the tenants' slugs; {NOTHING_WRITTEN}",
    accounts.INVALID_USERNAME: _CORRECT_AND_AGAIN,
    accounts.INVALID_ROLE: _CORRECT_AND_AGAIN,
    accounts.TENANT_NOT_FOUND: f"{PROG} tenant list lists the tenants' slugs; {NOTHING_WRITTEN}",
    accounts.TENANT_CLOSED: f"open accounts only in a tenant that is not {accounts.CLOSED}; {NOTHING_WRITTEN}",
    accounts.USERNAME_TAKEN: f"choose another username; {NOTHING_WRITTEN}",
}


def _account_create_crm(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    # No password, so nothing to check before one: every check is the operation's, in its one transaction.
    try:
        change = accounts.create_crm_account(
            engine, **_account_common(args), role=args.role, crm_user_ref=args.crm_user_ref, now=_now()
        )
    except accounts.AccountRefused as error:
        if error.kind not in CREATE_CRM_HINTS:
            raise
        refused = f"{error}; {CREATE_CRM_HINTS[error.kind]}"
    else:
        return _account_reported(
            change, args, f"created, bound to the CRM user {args.crm_user_ref!r}, without a password"
        )
    raise Failure(refused)


def _account_reset_password(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    _before_the_password(engine, args, creating=False)
    password = read_new_password()
    change = accounts.reset_password(engine, **_account_common(args), password=password, now=_now())
    return _account_reported(change, args, f"{PASSWORD} set")


def _account_write(
    name: str,
    help: str,
    operation: Callable[..., accounts.AccountChange],
    arguments: Callable[[argparse.ArgumentParser], None],
    values: Callable[[argparse.Namespace], dict[str, Any]],
    says: Callable[[argparse.Namespace], str],
) -> Command:
    """A workbench-account command that is one operation, in the one transaction it opens, with no password."""

    def run(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
        change = operation(engine, **_account_common(args), now=_now(), **values(args))
        return _account_reported(change, args, says(args))

    return Command(WORKBENCH_ACCOUNT, name, help, arguments, run, operation=operation, own_transactions=True)


def _account_with(*more: Callable[[argparse.ArgumentParser], Any]) -> Callable[[argparse.ArgumentParser], None]:
    def arguments(parser: argparse.ArgumentParser) -> None:
        _account_arguments(parser)
        for add in more:
            add(parser)

    return arguments


def _notify_number_arguments(parser: argparse.ArgumentParser) -> None:
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--number", help="the supervisor's notify number, country code first")
    which.add_argument("--clear", action="store_true", help="clear the notify number")


def _tell_supervisors(engine: Engine, slug: str, conversation_ids: tuple[int, ...]) -> None:
    """After the commit: the supervisors told of the queues the conversations went into; a failure only logged."""
    if not conversation_ids:
        return
    try:
        with engine.connect() as connection:
            tenant_id = service.get_tenant(connection, slug).id
        claims = followup.notify(engine, tenant_id=tenant_id, now=_now(), queued_ids=conversation_ids)
        followup.remind(engine, claims)
    except Exception as error:  # the account is disabled and committed; telling of it is never worth failing that
        logger.error(
            "the supervisors of tenant %r were not told of the queues after an account was disabled (%s)",
            slug,
            type(error).__name__,
        )


def _account_disable(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    change = accounts.disable_account(engine, **_account_common(args), now=_now())
    _tell_supervisors(engine, args.tenant, change.reclaimed)
    return _account_reported(change, args, "disabled")


# --- a channel's assignment (CHAT-TASK-072)

NOT_BEFORE_THE_WORKBENCH = (
    "Do not switch assignment on before the workbench's endpoints for going online, claiming and replying "
    "(W-12, W-13) are live: until then no colleague can go online, and every conversation that wants a person "
    "only waits in a queue."
)
COEXISTENCE_HINT = (
    "This channel's number is a coexistence number, also used in the WhatsApp Business app: agree with the "
    "colleagues that they reply only in the workbench. When someone replies on the phone, the bot stops for "
    "that round, the conversation is no longer assigned by itself, and it is no longer taken back when its "
    "reply is overdue."
)
ENABLE_DESCRIPTION = (
    f"{NOT_BEFORE_THE_WORKBENCH} The channel's handover, its tenant's default included, must be the "
    f"{service.WORKBENCH}, and its tenant must have an enabled supervisor who is not Acuven staff's; a tenant "
    f"with no default group gets one named {switch.DEFAULT_GROUP_NAME!r}. Supervisors get WhatsApp reminders "
    "only once the channel's reminder template is registered (channel-template add); without it assignment "
    "can be switched on all the same, and they are told on the workbench's page alone."
)
DISABLE_DESCRIPTION = (
    "Each conversation on the channel that is with the colleagues is left with them, no longer assigned, and "
    "each round on it that waits for one is ended."
)
_NOT_FOUND_HINT = f"{PROG} tenant show --slug SLUG lists a tenant's channels with their phone_number_id"
# What to do about each refusal of app.workbench.switch, by its kind.
SWITCH_HINTS = {
    switch.INVALID_ACTOR: NOTHING_WRITTEN,
    switch.INVALID_REASON: NOTHING_WRITTEN,
    switch.INVALID_CHANNEL: f"{_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    switch.CHANNEL_NOT_FOUND: f"{_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    switch.CRM_LINKED: (
        "a channel linked to the CRM has its conversations assigned in the CRM: switch its CRM link off first "
        f"if it is to assign on the workbench; {NOTHING_WRITTEN}"
    ),
    switch.NOT_WORKBENCH: (
        f"hand the channel over to the {service.WORKBENCH} first, with {PROG} channel set-handover "
        f"--handover {service.WORKBENCH}, or set its tenant's default with tenant set-default-handover; "
        f"{NOTHING_WRITTEN}"
    ),
    switch.NO_SUPERVISOR: (
        f"open one with {PROG} {WORKBENCH_ACCOUNT} create --role supervisor, or make an account one with "
        f"{WORKBENCH_ACCOUNT} set-role, or enable one again; {NOTHING_WRITTEN}"
    ),
}


def _assignment_arguments(parser: argparse.ArgumentParser) -> None:
    # --actor is build_parser's, as for every command that changes something.
    _phone_number_id(parser)
    parser.add_argument("--reason", required=True, help="why this change is made, as config_change records it")


def _switch_common(args: argparse.Namespace) -> dict[str, Any]:
    return {"actor": args.actor, "reason": args.reason, "phone_number_id": args.phone_number_id, "now": _now()}


def _assignment_enable(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    enabled = switch.enable(engine, **_switch_common(args))
    channel = f"channel {args.phone_number_id!r} (id {enabled.channel_id})"
    if not enabled.changed:
        lines = [f"nothing changed: {channel} assigns its conversations already; nothing recorded"]
    else:
        lines = [f"switched assignment on: {channel}; recorded in config_change"]
        if enabled.default_group_created:
            lines.append(
                f"created the tenant's default group {switch.DEFAULT_GROUP_NAME!r} (id {enabled.default_group_id}), "
                "with no one in it: add colleagues to it, or the conversations that go to it only wait in its queue"
            )
    if enabled.coexistence:
        lines.append(COEXISTENCE_HINT)
    lines.append(f"{NOT_BEFORE_THE_WORKBENCH} If they are not, switch it off with {PROG} {ASSIGNMENT} disable.")
    return Result(lines)


def _assignment_disable(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    disabled = switch.disable(engine, **_switch_common(args))
    channel = f"channel {args.phone_number_id!r} (id {disabled.channel_id})"
    if not disabled.changed:
        return Result([f"nothing changed: {channel} does not assign its conversations already; nothing recorded"])
    return Result([
        f"switched assignment off: {channel}; {disabled.handled} conversations handled: "
        f"{len(disabled.unassigned)} left with the colleagues, no longer assigned, and "
        f"{len(disabled.ended)} whose round was ended; recorded in config_change"
    ])


# --- a channel's CRM link (CHAT-TASK-102)

CRM_LINK_ENABLE_DESCRIPTION = (
    f"In one transaction the channel's own handover becomes the {service.WORKBENCH} and it is linked "
    "(DESIGN_CRM_LINK.md section 5, L-14). Only in the demo instance's database; the channel must be a WhatsApp "
    "one that does not assign its conversations, no channel of another tenant may be linked, and its tenant "
    "must have an enabled supervisor who is not Acuven staff's. The CRM owners the conversations on it had are "
    "cleared, so until the CRM gives each one again only the supervisors see it (section 15 rule 8)."
)
CRM_LINK_DISABLE_DESCRIPTION = (
    "In one transaction the channel is unlinked and its own handover set to --handover, which has no default. "
    "A channel not linked is left as it is, its handover included."
)
_CRM_LINKED_HINT = f"{PROG} tenant show --slug SLUG says which of a tenant's channels are linked (crm_linked)"
# What to do about each refusal of app.workbench.crm_link, by its kind.
CRM_LINK_HINTS = {
    crm_link.INVALID_ACTOR: f"correct --actor and run the command again; {NOTHING_WRITTEN}",
    crm_link.INVALID_REASON: f"say why in --reason and run the command again; {NOTHING_WRITTEN}",
    crm_link.INVALID_CHANNEL: f"{_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    crm_link.CHANNEL_NOT_FOUND: f"{_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    crm_link.INVALID_HANDOVER: f"give --handover as one of {', '.join(service.HANDOVERS)}; {NOTHING_WRITTEN}",
    crm_link.NOT_DEMO: (
        f"until phase 3 a channel is linked only in the {service.DEMO} instance: run this there, with "
        f"CHATBOT_ENV and MYSQL_URL naming it, or leave this channel unlinked; {NOTHING_WRITTEN}"
    ),
    crm_link.NOT_WHATSAPP: f"link the tenant's WhatsApp channel instead; {_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    crm_link.ASSIGNING: (
        f"switch its assignment off with {PROG} {ASSIGNMENT} disable --phone-number-id ID, then run this "
        f"command again; {NOTHING_WRITTEN}"
    ),
    crm_link.OTHER_TENANT_LINKED: (
        f"unlink the other tenant's channels first with {PROG} {CRM_LINK} disable, or leave this one unlinked; "
        f"{_CRM_LINKED_HINT}; {NOTHING_WRITTEN}"
    ),
    crm_link.NO_SUPERVISOR: (
        f"open one with {PROG} {WORKBENCH_ACCOUNT} create-crm --role supervisor, or make an account one with "
        f"{WORKBENCH_ACCOUNT} set-role, or enable one again; {NOTHING_WRITTEN}"
    ),
}


def _crm_link_arguments(parser: argparse.ArgumentParser) -> None:
    # --actor is build_parser's, as for every command that changes something.
    _phone_number_id(parser)
    parser.add_argument("--reason", required=True, help="why this change is made, as config_change records it")


def _crm_unlink_arguments(parser: argparse.ArgumentParser) -> None:
    _crm_link_arguments(parser)
    parser.add_argument(
        "--handover", required=True, choices=service.HANDOVERS,
        help="the channel's own handover once unlinked; no default",
    )


def _crm_link_common(args: argparse.Namespace) -> dict[str, Any]:
    return {"actor": args.actor, "reason": args.reason, "phone_number_id": args.phone_number_id, "now": _now()}


def _handover_named(handover: str | None) -> str:
    """A channel's own handover, as the operation gives it: None when it follows its tenant's default."""
    return handover or "the tenant's default"


def _crm_link_enable(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    linked = crm_link.link(engine, **_crm_link_common(args))
    channel = f"channel {args.phone_number_id!r} (id {linked.channel_id})"
    if not linked.changed:
        return Result([f"nothing changed: {channel} is linked to the CRM already; nothing recorded"])
    return Result([
        f"linked to the CRM: {channel}; its handover {_handover_named(linked.handover_before)} -> "
        f"{_handover_named(linked.handover_after)}; recorded in config_change",
        "next: in the CRM, fill in the workbench's address (WORKBENCH_URL), so its users can go to the workbench",
        "the conversations already on the channel have no CRM owner until the CRM's next event about each brings "
        "it back: until then only the tenant's supervisors see them, as with every channel linked again",
    ])


def _crm_link_disable(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    unlinked = crm_link.unlink(engine, **_crm_link_common(args), handover=args.handover)
    channel = f"channel {args.phone_number_id!r} (id {unlinked.channel_id})"
    if not unlinked.changed:
        return Result([
            f"nothing changed: {channel} is not linked to the CRM; its handover, "
            f"{_handover_named(unlinked.handover_before)}, is left as it is; nothing recorded"
        ])
    lines = [
        f"unlinked from the CRM: {channel}; its handover {_handover_named(unlinked.handover_before)} -> "
        f"{_handover_named(unlinked.handover_after)}; recorded in config_change"
    ]
    if unlinked.linked_channels:
        lines.append(
            f"{unlinked.linked_channels} other channels of this instance are still linked to the CRM: leave the "
            "CRM as it is for now"
        )
        return Result(lines)
    lines.append(
        "no channel of this instance is linked to the CRM any more: next, in the CRM, empty WORKBENCH_URL and "
        "restart it"
    )
    return Result(lines)


# --- a channel's templates (CHAT-TASK-073)

TEMPLATE_ADD_DESCRIPTION = (
    "Registers a template Acuven staff submitted in the tenant's WABA and Meta approved; this command does not "
    "ask Meta whether it is approved, so check it there first. The body, as Meta approved it, is read from "
    "--body-file, UTF-8: a leading byte order mark is dropped, line ends made one, and surrounding whitespace "
    f"taken off; it must then be 1 to {templates.MAX_BODY_CHARS} characters. Its placeholders are {{{{1}}}}, "
    "{{2}} ..., numbered from 1 with none skipped, each as often as wanted; anything else in double braces is "
    "refused. queue_reminder and timeout_reminder have exactly one, the group's name; person_waiting exactly two, "
    f"the last four digits of the customer's number and how many are waiting; {templates.AGENT_REPLY} up to "
    f"{templates.MAX_AGENT_SLOTS}. The same name and language registered again with the same purpose and body "
    "enables it again when it is disabled, and changes nothing when it is active. The channel need not assign "
    "its conversations, nor be handed over to the workbench, yet."
)
TEMPLATE_DISABLE_DESCRIPTION = "The template's row is kept; registering it again with the same body enables it again."
_NO_TEMPLATE_HINT = f"{PROG} tenant changes --slug SLUG lists the templates registered and disabled"
_FIX_AND_AGAIN = f"correct it and run the command again; {NOTHING_WRITTEN}"
# What to do about each refusal of app.workbench.templates, by its kind.
TEMPLATE_HINTS = {
    templates.INVALID_ACTOR: NOTHING_WRITTEN,
    templates.INVALID_REASON: NOTHING_WRITTEN,
    templates.INVALID_CHANNEL: f"{_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    templates.CHANNEL_NOT_FOUND: f"{_NOT_FOUND_HINT}; {NOTHING_WRITTEN}",
    templates.INVALID_PURPOSE: NOTHING_WRITTEN,
    templates.INVALID_NAME: f"give the name exactly as Meta shows it; {NOTHING_WRITTEN}",
    templates.INVALID_LANGUAGE: f"give the language exactly as Meta shows it; {NOTHING_WRITTEN}",
    templates.INVALID_BODY: f"the body file must hold the body exactly as Meta approved it; {_FIX_AND_AGAIN}",
    templates.INVALID_SLOTS: f"a template with other parameters has to be submitted to Meta anew; {NOTHING_WRITTEN}",
    templates.REGISTERED_OTHERWISE: (
        f"Meta keeps one body for a name and language: submit the new one to Meta under a new name, and once "
        f"approved register that, then disable the old one with {PROG} {CHANNEL_TEMPLATE} disable; {NOTHING_WRITTEN}"
    ),
    templates.REMINDER_TAKEN: (
        f"disable it first with {PROG} {CHANNEL_TEMPLATE} disable, then run this command again; {NOTHING_WRITTEN}"
    ),
    templates.TEMPLATE_NOT_FOUND: f"{_NO_TEMPLATE_HINT}; {NOTHING_WRITTEN}",
}


def _template_arguments(parser: argparse.ArgumentParser) -> None:
    # --actor is build_parser's, as for every command that changes something.
    _phone_number_id(parser)
    parser.add_argument("--reason", required=True, help="why this change is made, as config_change records it")
    parser.add_argument("--name", required=True, help="the template's name, as Meta has it")
    parser.add_argument("--language", required=True, help="the template's language, as Meta has it: en, ms, zh_CN")


def _template_add_arguments(parser: argparse.ArgumentParser) -> None:
    _template_arguments(parser)
    parser.add_argument("--purpose", required=True, help=", ".join(templates.TEMPLATE_PURPOSES))
    parser.add_argument("--body-file", required=True, help="a UTF-8 text file with the body Meta approved")


def _template_named(args: argparse.Namespace, template_id: int) -> str:
    return (
        f"template {args.name!r} in {args.language} of channel {args.phone_number_id!r} (id {template_id})"
    )


def _template_add(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    body = read_template_body(args.body_file)
    added = templates.add(
        connection,
        actor=args.actor,
        reason=args.reason,
        phone_number_id=args.phone_number_id,
        purpose=args.purpose,
        name=args.name,
        language=args.language,
        body=body,
    )
    template = f"{_template_named(args, added.template_id)}, {args.purpose}, {added.slot_count} parameters"
    if added.outcome == templates.CREATED:
        return Result([f"registered {template}; recorded in config_change"])
    if added.outcome == templates.ENABLED:
        return Result([f"enabled again {template}; recorded in config_change"])
    return Result([
        f"nothing changed: {template} is registered and active already, with the same body; nothing recorded"
    ])


def _template_disable(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    disabled = templates.disable(
        connection,
        actor=args.actor,
        reason=args.reason,
        phone_number_id=args.phone_number_id,
        name=args.name,
        language=args.language,
    )
    template = f"{_template_named(args, disabled.template_id)}, {disabled.purpose}"
    if not disabled.changed:
        return Result([f"nothing changed: {template} is disabled already; nothing recorded"])
    return Result([f"disabled {template}; recorded in config_change"])


# --- what the business system wrote (DESIGN_INTEGRATION.md 15.10)

# Shown as \uXXXX: the controls, the format characters (zero-width, bidirectional and the like), surrogates,
# private and unassigned code points, line and paragraph separators, and every space but U+0020.
_TRANSCRIBED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# Letters that print as nothing: the Hangul fillers, by code point so that none is in this file itself.
_BLANK_LETTERS = frozenset(map(chr, (0x115F, 0x1160, 0x3164, 0xFFA0)))


def _escaped(char: str) -> str:
    point = ord(char)
    if point <= 0xFFFF:
        return f"\\u{point:04x}"
    # Beyond the first plane as JSON writes it, two \uXXXX: a surrogate pair.
    point -= 0x10000
    return f"\\u{0xD800 + (point >> 10):04x}\\u{0xDC00 + (point & 0x3FF):04x}"


def transcribed(text: str) -> str:
    """Text the business system wrote, made safe to print: nothing in it can move or restyle the terminal.

    Each control character, line end included, and each one that is not seen
    is written as \\uXXXX; everything else, and the plain space, is kept as it
    is. For every command that prints what the other side wrote: names, titles,
    descriptions, input schemas (CHAT-TASK-189, 190).
    """
    return "".join(
        _escaped(char)
        if char != " " and (unicodedata.category(char) in _TRANSCRIBED_CATEGORIES or char in _BLANK_LETTERS)
        else char
        for char in text
    )


# --- integrations with business systems (CHAT-TASK-189)

KEY_SHOWN = "key"
NOTHING_GENERATED = "nothing was generated"
DIRECTIONS_HELP = (
    f"{integrations.OUTBOUND} (we sign our requests with it, the business system checks them) or "
    f"{integrations.INBOUND} (the business system signs its callbacks with it, we check them)"
)
SAME_SYSTEM_HELP = (
    "say that the system at the new address or tenant_ref is still the same one, with the same member numbers; "
    "needed once a member has written through the integration. Never for another system, nor for the same one "
    "whose member numbers start again: connect that under a new tenant"
)
SAME_SYSTEM_HINT = (
    "if it is still the same system with the same member numbers, run the command again with --same-system; "
    "never add it for another system, nor for one whose member numbers start again, or a new member could see "
    f"an old member's requests: connect that one under a new tenant; {NOTHING_WRITTEN}"
)
GENERATE_KEY_DESCRIPTION = (
    "The key is shown once, at a terminal, after it is committed, beside the public id and the key version the "
    "business system's configuration needs with it; standard output that is not a terminal is refused before "
    "the database is reached, so no file or pipe keeps it. It is never shown again, nor recorded in config_change "
    "or the logs: a key forgotten is replaced by generating another. "
    f"An {integrations.OUTBOUND} key made beside a current one is the next one, used once switch-key is run; an "
    f"{integrations.INBOUND} one is current at once, the one before it still taken until revoked."
)
UPDATE_DESCRIPTION = (
    "Each of --name, --base-url and --tenant-ref is kept when not given; the kind never changes. The address and "
    "the tenant_ref change only while the integration is disabled and no write through it is unsettled; a new "
    "one clears its last check, so the manifest is fetched again with check before it is enabled."
)
CHECK_DESCRIPTION = (
    "Fetches the manifest now, signed with the current outbound key, and stores it when it keeps to the contract; "
    "otherwise only the check's time and error code, the last good manifest kept. Not recorded in config_change: "
    "what changed is the business system's. A disabled integration is checked too, to see the manifest before "
    "it is enabled."
)
# What to look at after a check that failed, by its error code (15.7).
CHECK_HINTS = {
    integrations.NOT_SENT: "the request did not reach the business system: is the address right, and is it up?",
    integrations.SIGNATURE_REFUSED: (
        "the business system refused our signature: does its configuration have the current outbound key, "
        "under this public id and version?"
    ),
    integrations.NO_MANIFEST: "the address answers that it has no manifest: is it the business system's address?",
    integrations.UNSURE: "the business system's answer was not one the contract allows, or did not come in time",
}
MANIFEST_HINT = "the business system's manifest does not keep to the contract; it was not stored"


def _integration_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    parser.add_argument("--kind", required=True, help="the integration's kind, its system's system.kind, as shop")


def _direction(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--direction", required=True, help=DIRECTIONS_HELP)


def _integration_create_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    parser.add_argument("--name", required=True, help="what the operators call the system")
    parser.add_argument(
        "--base-url", required=True,
        help="the business system's address, https://host or https://host:port, without a path",
    )
    parser.add_argument("--tenant-ref", required=True, help="what the business system calls this tenant")


def _integration_update_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    parser.add_argument("--name", default=None, help="a new name")
    parser.add_argument("--base-url", default=None, help="a new address, as with create; only while disabled")
    parser.add_argument("--tenant-ref", default=None, help="a new tenant_ref; only while disabled")
    parser.add_argument("--same-system", action="store_true", help=SAME_SYSTEM_HELP)


def _integration_status_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    parser.add_argument("--status", required=True, help=" or ".join(integrations.INTEGRATION_STATUSES))


def _integration_revoke_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    _direction(parser)
    parser.add_argument("--key-version", type=int, required=True, help="the key's version, as integration list shows it")


def _integration_named(args: argparse.Namespace) -> str:
    return f"the {args.kind} integration of tenant {args.slug!r}"


def _integration_create(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    created = integrations.create_integration(
        connection,
        actor=args.actor,
        slug=args.slug,
        kind=args.kind,
        name=args.name,
        base_url=args.base_url,
        tenant_ref=args.tenant_ref,
    )
    named = f"--slug {args.slug} --kind {args.kind}"
    return Result([
        f"created {_integration_named(args)} (id {created.id}); recorded in config_change",
        f"public id: {created.public_id}",
        f"it is {integrations.DISABLED}: generate a key in each direction with {PROG} {INTEGRATION} generate-key "
        f"--actor ACTOR {named} --direction DIRECTION, fetch its manifest with {PROG} {INTEGRATION} check {named}, "
        f"then enable it with {PROG} {INTEGRATION} set-status --actor ACTOR {named} --status {integrations.ACTIVE}",
    ])


def _integration_update(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    outcome = integrations.update_integration(
        connection,
        actor=args.actor,
        slug=args.slug,
        kind=args.kind,
        name=args.name,
        base_url=args.base_url,
        tenant_ref=args.tenant_ref,
        same_system=args.same_system,
    )
    named = _integration_named(args)
    if not outcome.changed:
        return Result([f"nothing changed: {named} already has what was given (id {outcome.id}); nothing recorded"])
    lines = [f"changed {named} (id {outcome.id}); recorded in config_change"]
    if args.base_url is not None or args.tenant_ref is not None:
        lines.append(
            "a new address or tenant_ref clears its last check: fetch the manifest again with "
            f"{PROG} {INTEGRATION} check --slug {args.slug} --kind {args.kind} before it is enabled"
        )
    return Result(lines)


def _integration_generate_key(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    generated = integrations.generate_key(
        connection, actor=args.actor, slug=args.slug, kind=args.kind, direction=args.direction
    )
    named = f"--slug {args.slug} --kind {args.kind}"
    if generated.status == integrations.NEXT:
        then = (
            f"it is the next {integrations.OUTBOUND} key: once the business system has it, switch to it with "
            f"{PROG} {INTEGRATION} switch-key --actor ACTOR {named} --direction {integrations.OUTBOUND}"
        )
    elif generated.direction == integrations.INBOUND:
        then = (
            f"it is the current {integrations.INBOUND} key: the one before it, if any, is still taken until it is "
            f"revoked with {PROG} {INTEGRATION} revoke-key once the business system signs with this one"
        )
    else:
        then = f"it is the current {integrations.OUTBOUND} key: our requests are signed with it from now"
    return Result([
        f"generated the {generated.direction} key {generated.key_version} of {_integration_named(args)}; "
        "recorded in config_change, without the key",
        f"public id: {generated.public_id}",
        f"key version: {generated.key_version}",
        f"{KEY_SHOWN}: {generated.secret}",
        "the key is shown this once only: put it in the business system's configuration now, with the public id "
        "and the key version; a key forgotten is replaced by generating another",
        then,
    ])


def _integration_id(connection: Connection, slug: str, kind: str) -> int:
    kind = integrations.check_kind(kind)
    for view in integrations.list_integrations(connection, slug):
        if view.kind == kind:
            return view.id
    raise service.NotFound(f"the tenant {slug!r} has no {kind} integration")


def _names(names: tuple[str, ...]) -> str:
    return ", ".join(transcribed(name) for name in names) or "none"


def _integration_check(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    with engine.begin() as connection:
        integration_id = _integration_id(connection, args.slug, args.kind)
    checked = integrations.fetch_manifest(engine, integration_id)
    named = f"{_integration_named(args)} (public id {checked.public_id})"
    if checked.discarded:
        return Result([
            f"the address or the tenant_ref of {named} changed while its manifest was fetched: the result was "
            f"dropped and {NOTHING_WRITTEN}; run the command again",
        ], FAILED)
    if not checked.ok:
        code = checked.error_code or ""
        if code.startswith(integrations.MANIFEST_ERROR_PREFIX):
            where = transcribed(checked.where) if checked.where else "the whole of it"
            hint = MANIFEST_HINT
        else:
            where = "-"
            hint = CHECK_HINTS[code]
        return Result([
            f"the manifest check of {named} failed; its time and error are stored, the last good manifest kept",
            f"error {code}",
            f"where {where}",
            hint,
        ], FAILED)
    return Result([
        f"fetched and stored the manifest of {named}",
        f"capabilities {checked.capabilities}",
        f"added {_names(checked.added or ())}",
        f"removed {_names(checked.removed or ())}",
        f"suspended for being looser than when opened, until opened again: {_names(checked.suspended)}",
    ])


def _moment(moment: datetime | None) -> str:
    return "never" if moment is None else str(moment)


def _list_integrations(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    views = integrations.list_integrations(connection, args.slug)
    lines = []
    for view in views:
        keys = ", ".join(f"{key.direction} {key.key_version} {key.status}" for key in view.keys) or "(none)"
        lines += [
            f"{view.kind}  id={view.id}  public_id={view.public_id}  name={view.name!r}  status={view.status}",
            f"    base_url={view.base_url}  tenant_ref={view.tenant_ref}",
            f"    manifest {_moment(view.manifest_at)}  checked {_moment(view.checked_at)}  "
            f"check_error={view.check_error or '(none)'}",
            f"    keys: {keys}",
        ]
    return Result(lines or [f"the tenant {args.slug!r} has no integrations"])


# --- the packs an integration should have, and their status (CHAT-TASK-203)

SET_PACKS_DESCRIPTION = (
    f"Give --pack once for each of {', '.join(pack_service.PACKS)}, or --none for none; a pack the "
    "manifest does not have is shown as missing by integration packs for as long as it does not. Repeats and "
    "order do not matter; the same list again writes nothing."
)
SET_RESTRICTED_DESCRIPTION = (
    f"Give --category once for each of {', '.join(pack_service.OPENABLE_RESTRICTED)}, or --none for none. "
    f"{' and '.join(pack_service.FORBIDDEN)} are never opened. Repeats and order do not matter; the same list "
    "again writes nothing."
)
SET_LINK_HOSTS_DESCRIPTION = (
    f"Give --host once for each, 1 to {pack_service.MAX_LINK_HOSTS} without repeats, or --clear for none. A host "
    "is a whole lowercase domain name, as shop.example.com: no web address, port, IP address or wildcard; a name in "
    "other letters in its xn-- form. Repeats and order do not matter; the same list again writes nothing. A change "
    "voids the ordering pack's acceptance, which is to be run again; the other packs' are kept. Shown by "
    "integration packs."
)
PACKS_DESCRIPTION = (
    "For each pack the integration should have or its manifest has: whether it should, whether the manifest has "
    "it, its problems, its last acceptance run and whether that still counts, and its open capabilities. Each "
    "problem is its code and parameters, with what it means in Chinese and English. A manifest that cannot be "
    "read is said, and the command still exits 0."
)


def _listed_arguments(parser: argparse.ArgumentParser, name: str, help: str, none: str) -> None:
    _integration_arguments(parser)
    given = parser.add_mutually_exclusive_group(required=True)
    given.add_argument(name, action="append", default=None, help=help)
    given.add_argument("--none", action="store_true", help=none)


def _listed(values: list[str] | None) -> list[str]:
    return [] if values is None else values


def _link_hosts_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    given = parser.add_mutually_exclusive_group(required=True)
    given.add_argument(
        "--host", action="append", default=None,
        help="a host the integration's order links may use, as shop.example.com; give it once for each",
    )
    given.add_argument("--clear", action="store_true", help="register no host")


def _said_hosts(args: argparse.Namespace) -> str:
    return "cleared" if args.clear else f"registered {', '.join(sorted(set(args.host)))}"


def _said_list(values: tuple[str, ...] | list[str] | None) -> str:
    if values is None:
        return "not written yet"
    return ", ".join(values) or "none"


def _yes(value: bool | None, unknown: str) -> str:
    return unknown if value is None else ("yes" if value else "no")


def _issue_lines(issue: pack_service.Issue, indent: str) -> list[str]:
    explained = pack_service.explain(issue)
    params = "  ".join(f"{transcribed(str(key))}={transcribed(str(value))}" for key, value in issue.params.items())
    return [
        f"{indent}! {issue.code}" + (f"  {params}" if params else ""),
        f"{indent}    zh: {explained.zh}",
        f"{indent}    en: {explained.en}",
    ]


def _pack_lines(pack: pack_service.PackStatus) -> list[str]:
    if pack.result is None:
        run = "never run"
    else:
        run = f"{pack.result}, ran {pack.ran_at}"
    if pack.counts is None:
        counts = "not known now"
    else:
        counts = "yes" if pack.counts else f"no ({pack.void})"
    lines = [
        f"{pack.pack}  should have: {_yes(pack.expected, 'not written')}  "
        f"in the manifest: {_yes(pack.in_manifest, 'not known')}  ready: {_yes(pack.ready, 'not known')}",
        f"    last acceptance: {run}  counts: {counts}",
        f"    open: {_names(pack.open)}",
    ]
    for issue in pack.issues:
        lines += _issue_lines(issue, "    ")
    return lines


def _integration_packs(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    status = pack_service.pack_status(connection, args.slug, args.kind)
    lines = [
        f"the packs of {_integration_named(args)} (public id {status.public_id})",
        f"packs it should have: {_said_list(status.expected_packs)}",
        f"restricted categories opened: {_said_list(status.allowed_restricted)}",
        f"link hosts: {', '.join(status.link_hosts) if status.link_hosts else 'none registered'}",
        f"manifest: {'read' if status.manifest_read else 'cannot be read now'}",
    ]
    for issue in status.issues:
        lines += _issue_lines(issue, "")
    for pack in status.packs:
        lines += _pack_lines(pack)
    if not status.packs:
        lines.append("no pack to show")
    return Result(lines)


# --- running an acceptance (CHAT-TASK-206)

ACCEPT_DESCRIPTION = (
    "Runs the program's acceptance checks against the business system, for every pack the manifest has ready, or "
    "those given with --pack, once for each; costs no AI. Refused, with nothing sent, without a current outbound "
    "key, a manifest that can be read, or a ready pack to run. The enquiry, quotes and service packs are only "
    "previewed, by no one and with no contact details, saying only whether they were filled in; whether their "
    "business system has its own test that a preview keeps nothing is said with --preview-tested, once for each, "
    "and a pack not said is unverified. --preview-tested for a pack this run does not check sends nothing and "
    "exits 1. A disabled integration is run too: a pack passes "
    "before its capabilities are opened. Writes are only previewed, never sent. For the orders and refunds packs "
    "test members a and b, and for the delivery pack a place delivered to and one not, are read from standard "
    f"input as one line of JSON, {acceptance_run.INPUT_FORM}; each left out when not given, unserved null for a "
    "shop delivering everywhere, or an empty line for none, which leaves those checks unverified. They are never "
    "an argument, and never printed, logged or stored. The ordering pack's links are opened on the hosts "
    "registered, with nothing of the contract sent. Each pack's result is stored unless the address, the "
    "tenant_ref or the pack's roles changed while it ran, or for the ordering pack the link hosts. Exits 1 when a "
    "pack is not stored, or did not pass."
)
# Why a pack's run was not stored.
NOT_STORED = {
    pack_rules.ADDRESS_CHANGED: "the integration's address changed while it ran: run it again",
    pack_rules.TENANT_REF_CHANGED: "the integration's tenant_ref changed while it ran: run it again",
    pack_rules.DEFINITION_CHANGED: (
        "the pack's roles in the manifest changed while it ran, or it is no longer ready: run it again"
    ),
    pack_service.LINK_HOSTS_CHANGED: "the integration's link hosts changed while it ran: run it again",
    pack_service.NEWER_RUN: "a run of this pack that started later is stored already",
}


def _accept_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    parser.add_argument(
        "--pack", action="append", default=None,
        help=f"a pack to run: {', '.join(pack_service.PACKS)}; give it once for each; every ready one without it",
    )
    parser.add_argument(
        "--preview-tested", action="append", default=None, metavar="PACK",
        help=f"one of {', '.join(acceptance_run.CONTACT_PACKS)} whose business system has its own test that a "
             "preview keeps nothing, as its builder confirmed; give it once for each; a pack not given is unverified",
    )


def _members_line() -> str:
    """The test members' and places' one line, a prompt first at a terminal; the end of standard input is an empty
    line."""
    if sys.stdin.isatty():
        print(f"test members and places, one line: {acceptance_run.INPUT_FORM}, or an empty line for none",
              file=sys.stderr)
    return sys.stdin.readline()


def _check_lines(check: acceptance.Check) -> list[str]:
    if check.code is None:
        params = "  ".join(f"{key}={transcribed(str(value))}" for key, value in check.params.items())
        return [f"    check {check.check}: {check.result}" + (f"  {params}" if params else "")]
    issue = pack_service.Issue(check.code, dict(check.params))
    return [f"    check {check.check}: {check.result}", *_issue_lines(issue, "        ")]


def _integration_accept(engine: Engine, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    plan = acceptance_run.prepare(engine, actor=args.actor, slug=args.slug, kind=args.kind, packs=args.pack,
                                  preview_tested=args.preview_tested)
    # Read once the database is let go, and before anything is asked.
    given = acceptance_run.read_input(_members_line()) if plan.needs_input else acceptance_run.Given()
    places = acceptance_run.places_for(plan, given)
    runs = acceptance_run.ask(plan, given.members if plan.needs_members else None, places=places)
    stored = {done.pack: done for done in acceptance_run.store(engine, plan, runs)}
    lines = [f"the acceptance of {_integration_named(args)} (public id {plan.public_id}): {', '.join(plan.packs)}"]
    code = OK
    for run in runs:
        done = stored[run.pack]
        if done.stored:
            said = "stored; recorded in config_change"
        else:
            said = f"not stored ({done.why}): {NOT_STORED[done.why]}"
        lines.append(f"{run.pack}: {run.result}; {said}")
        for check in run.checks:
            lines += _check_lines(check)
        if run.result != pack_rules.PASSED or not done.stored:
            code = FAILED
    lines.append(f"see the packs with {PROG} {INTEGRATION} packs --slug {args.slug} --kind {args.kind}")
    return Result(lines, code)


# --- a business system's capabilities (CHAT-TASK-190)

REVIEW_CODE_HELP = (
    "the review code open prints without it, beside the title, description and input schema; refused unless it "
    "is that of the manifest stored now"
)
TIGHTENED_HELP = (
    f"tightened: a {manifests.WRITE_LOW} capability the business system can confirm is used as "
    f"{manifests.WRITE_CONFIRM}, staff approving each request; without it, not tightened, whatever it was before"
)
SAME_MEMBERS_HELP = (
    "say that this system's member numbers are the same set as those members have written in this tenant with; "
    "needed to open a capability needing a member once a member has written in the tenant and this integration "
    "does not know its members now, the same system closed and opened again included. Never for a system whose "
    "member numbers are another set, nor for one that numbers them afresh: connect that under a new tenant"
)
SAME_MEMBERS_HINT = (
    "if this system's member numbers are the same set as before, run the command again with --same-members; "
    "never add it for a system whose member numbers are another set or start again, or a new member could see "
    f"an old member's requests: connect that one under a new tenant; {NOTHING_WRITTEN}"
)
OUTSIDE_PACKS_HELP = (
    "say that this capability is a function of the business system's own, outside the packs (catalog, orders, "
    "refunds, delivery, ordering): needed to open one that takes no role in a pack, and refused for one that does; config_change "
    "records who said so and when. Never for one that should fill a pack's role: the business system puts that "
    "right in its manifest"
)
OUTSIDE_PACKS_HINT = (
    "if it is a function of this system's own that no pack covers, run the command again with --outside-packs, "
    "which records who said so and when; if it should fill a pack's role, the business system must say so; "
    f"{NOTHING_WRITTEN}"
)
OPEN_DESCRIPTION = (
    "Without --review-code it opens nothing: it prints the capability's title, description, level, whether it "
    "needs a member, its role and pack and its input schema as the manifest wrote them, all of which the model "
    "reads, with the review code, why it cannot be opened now and what must be known before opening it, and "
    "exits 1. Read them, then run it again with that code: a code that is not the one of the manifest stored now "
    "is refused. One with a role is opened only while its pack is ready and passed an acceptance that still "
    "counts; one with none only with --outside-packs. Opening records the level in effect and the role; a "
    "manifest that later makes it looser, or takes its role away or changes it, suspends it until it is opened "
    "again."
)
SET_TIGHTENED_DESCRIPTION = (
    f"Only on an open capability; tightening only a {manifests.WRITE_LOW} one the business system can confirm. "
    "The level recorded moves to the one now in effect."
)
# What each reason a capability cannot be used now means (15.8), as capability list says it.
UNUSABLE = {
    capabilities.TENANT_INACTIVE: "the tenant is not active",
    capabilities.INTEGRATION_DISABLED: "the integration is disabled",
    capabilities.NO_MANIFEST: "the integration has no manifest that can be read",
    capabilities.NOT_IN_MANIFEST: "the manifest stored now does not list it",
    capabilities.NOT_OPEN: "it is not open",
    capabilities.SUSPENDED: "it was suspended for growing looser than when it was opened: review it and open it again",
    capabilities.VERIFIES: "it verifies who a customer is (identity.verify): the first version opens none of those",
    capabilities.LOCAL_TOOL: "a local tool has its name",
    capabilities.NOT_MEMBER_SYSTEM: (
        "it needs a member, and this integration is not the one that knows the tenant's members"
    ),
    capabilities.NO_WEBCHAT_TOKEN: (
        "it needs a member, and the manifest does not say it issues web chat tokens (identity.webchat_token)"
    ),
    capabilities.CONTACT_UNREADY: (
        "its contact is missing or wrong in the manifest, or its inputs take a name the contact form keeps for "
        "itself: it is used again once the business system puts that right, without opening it again"
    ),
}
# What each reason a capability cannot be opened now means (DESIGN_CAPABILITY_PACKS.md 13.4).
UNOPENABLE = {
    capabilities.PACK_NOT_READY: "its pack is not ready in the manifest",
    capabilities.NEEDS_CATALOG: (
        "the same integration's catalog pack is not ready, or its acceptance does not count or did not pass"
    ),
    capabilities.NEEDS_LINK_HOSTS: "no host its links may use is registered: integration set-link-hosts",
    capabilities.NOT_RUN: "its pack has not been through acceptance",
    capabilities.ADDRESS_CHANGED: "its pack's acceptance ran against another address",
    capabilities.TENANT_REF_CHANGED: "its pack's acceptance ran against another tenant_ref",
    capabilities.DEFINITION_CHANGED: "its pack's roles have changed since its acceptance ran",
    capabilities.ACCEPTANCE_FAILED: "its pack failed its acceptance",
    capabilities.ACCEPTANCE_UNVERIFIED: "part of its pack's acceptance could not be verified",
    capabilities.NEEDS_OUTSIDE_PACKS: "it takes no role in a pack: it is opened only with --outside-packs",
}


def _capability_arguments(parser: argparse.ArgumentParser) -> None:
    _integration_arguments(parser)
    parser.add_argument("--name", required=True, help="the capability's name, as the manifest has it")


def _capability_open_arguments(parser: argparse.ArgumentParser) -> None:
    _capability_arguments(parser)
    parser.add_argument("--review-code", default=None, help=REVIEW_CODE_HELP)
    parser.add_argument("--tightened", action="store_true", help=TIGHTENED_HELP)
    parser.add_argument("--same-members", action="store_true", help=SAME_MEMBERS_HELP)
    parser.add_argument("--outside-packs", action="store_true", help=OUTSIDE_PACKS_HELP)


def _capability_named(args: argparse.Namespace) -> str:
    return f"capability {args.name} of {_integration_named(args)}"


def _said(value: bool | None) -> str:
    return "-" if value is None else str(value).lower()


def _title(title: manifests.Title | None) -> str:
    if title is None:
        return "-"
    written = [
        f"{language}={transcribed(getattr(title, language))}"
        for language in manifests.TITLE_LANGUAGES
        if getattr(title, language) is not None
    ]
    return "  ".join(written) or "(none)"


def _unusable_line(view: capabilities.CapabilityView) -> str:
    if not view.unusable:
        return "nothing stops it now: a bot uses it once the bot's configuration lists it"
    return "cannot be used now: " + "; ".join(f"{reason} ({UNUSABLE[reason]})" for reason in view.unusable)


def _role_line(view: capabilities.CapabilityView) -> str:
    def said(value: str | None) -> str:
        return "-" if value is None else transcribed(value)

    line = f"role={said(view.role)}  pack={said(view.pack)}  opened_role={said(view.opened_role)}"
    if _asks_contact(view):
        line += f"  address={said(view.address_rule)}  opened_address={said(view.opened_address)}"
    return line


def _asks_contact(view: capabilities.CapabilityView) -> bool:
    """Whether the address rule is shown: a contact role's, or one opened with one (DESIGN_CONTACT_FORM.md 12.7)."""
    return view.role in pack_rules.CONTACT_ROLES or view.opened_address is not None


def _unopenable_line(view: capabilities.CapabilityView) -> str:
    if not view.unopenable:
        return "nothing stops opening it now"
    return "cannot be opened now: " + "; ".join(
        f"{reason} ({UNOPENABLE[reason]})" for reason in view.unopenable
    )


def _capability_lines(view: capabilities.CapabilityView) -> list[str]:
    if view.enabled:
        state = "open"
    elif view.suspended_at is not None:
        state = f"suspended {view.suspended_at}"
    else:
        state = "not open"
    lines = [
        f"{transcribed(view.name)}  {state}  tightened={_said(view.tightened)}",
        f"    risk={view.risk or '-'}  effective_risk={view.effective_risk or '-'}  "
        f"requires_customer={_said(view.requires_customer)}  opened_risk={view.opened_risk or '-'}  "
        f"opened_requires_customer={_said(view.opened_requires_customer)}",
        f"    title: {_title(view.title)}",
        f"    description: {'-' if view.description is None else transcribed(view.description)}",
        f"    input_schema: {'-' if view.input_schema is None else transcribed(view.input_schema)}",
        f"    review_code: {view.review_code or '-'}",
        f"    {_unusable_line(view)}",
        f"    {_role_line(view)}",
    ]
    if view.risk is not None:
        # Apart from why it cannot be used: an open one is used whatever this says.
        lines.append(f"    {_unopenable_line(view)}")
    return lines


def _list_capabilities(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    views = capabilities.list_capabilities(connection, args.slug, args.kind)
    lines = [line for view in views for line in _capability_lines(view)]
    return Result(lines or [f"{_integration_named(args)} lists no capabilities, and none has been opened"])


def _review_lines(args: argparse.Namespace, reviewed: capabilities.Review) -> list[str]:
    view = reviewed.capability
    lines = [f"nothing was opened: the review of {_capability_named(args)}"]
    if view.risk is None:
        return [*lines, "the manifest stored now does not list it, so it cannot be opened", _unusable_line(view)]
    lines += [
        f"title: {_title(view.title)}",
        f"description: {transcribed(view.description)}",
        f"risk: {view.risk}",
        f"requires_customer: {_said(view.requires_customer)}",
        f"role: {'-' if view.role is None else transcribed(view.role)}",
        f"pack: {'-' if view.pack is None else transcribed(view.pack)}",
        *(
            [f"address: {'-' if view.address_rule is None else transcribed(view.address_rule)} (asking for more of "
             "an address later suspends it)"]
            if _asks_contact(view) else []
        ),
        f"input_schema: {transcribed(view.input_schema)}",
        f"review_code: {view.review_code}",
        _unusable_line(view),
        _unopenable_line(view),
        *reviewed.notes,
    ]
    if reviewed.asks_same_members:
        lines.append(f"--same-members: {SAME_MEMBERS_HELP}")
    if capabilities.NEEDS_OUTSIDE_PACKS in view.unopenable:
        lines.append(f"--outside-packs: {OUTSIDE_PACKS_HELP}")
    lines.append(
        f"read the above as the model will read it; to open it as it is now: {PROG} {CAPABILITY} open "
        f"--actor ACTOR --slug {args.slug} --kind {args.kind} --name {args.name} --review-code {view.review_code}"
    )
    return lines


def _capability_open(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    if args.review_code is None:
        reviewed = capabilities.review(connection, args.slug, args.kind, args.name)
        return Result(_review_lines(args, reviewed), FAILED)
    outcome = capabilities.open_capability(
        connection,
        actor=args.actor,
        slug=args.slug,
        kind=args.kind,
        name=args.name,
        review_code=args.review_code,
        tightened=args.tightened,
        same_members=args.same_members,
        outside_packs=args.outside_packs,
    )
    view = next(
        view for view in capabilities.list_capabilities(connection, args.slug, args.kind) if view.name == args.name
    )
    tightened = "tightened" if view.tightened else "not tightened"
    says = f"{_capability_named(args)}: open, {tightened}, level {view.effective_risk}"
    lines = _reported(outcome, says, creates=False).lines
    if view.role is not None:
        lines.append(f"{args.name} takes the role {transcribed(view.role)} of the {transcribed(view.pack)} pack")
    elif outcome.changed:
        lines.append(
            f"{args.name} is opened as a function outside the packs: config_change records that {transcribed(args.actor)} said so"
        )
    if view.requires_customer:
        lines.append(f"{args.name} needs a member: {capabilities.TOKEN_REMINDER}")
    lines.append(_unusable_line(view))
    return Result(lines)


# --- a web chat channel's identity token keys (CHAT-TASK-190)

GENERATE_IDENTITY_KEY_DESCRIPTION = (
    "The key is shown once, at a terminal, after it is committed, beside the channel's site_key, which the "
    "website's member tokens carry as their iss; standard output that is not a terminal is refused before the "
    "database is reached, so no file or pipe keeps it. It is never shown again, nor recorded in config_change or "
    "the logs: a key forgotten is replaced by generating another. It is current at once; the one before it, if "
    f"any, is still taken as the previous one until revoke-identity-key --which {channel_identity.PREVIOUS}. "
    "Refused while there is a previous one still."
)
REVOKE_IDENTITY_KEY_DESCRIPTION = (
    f"{channel_identity.PREVIOUS}: at any time, once the website signs with the current one. "
    f"{channel_identity.CURRENT}: the previous one, if there is one, is current again; without one the channel "
    "knows no members from then on, and every member token is refused."
)


def _web_channel_generate_identity_key(
    connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]
) -> Result:
    generated = channel_identity.generate_identity_key(connection, actor=args.actor, site_key=args.site_key)
    if generated.previous:
        then = (
            "the key current until now is still taken, as the previous one: once the website signs its members' "
            f"tokens with this one, revoke it with {PROG} {WEB_CHANNEL} revoke-identity-key --actor ACTOR "
            f"--site-key {generated.site_key} --which {channel_identity.PREVIOUS}"
        )
    else:
        then = "the channel knew no members until now: from now it takes the member tokens signed with this key"
    return Result([
        f"generated a new identity key of {_web_channel_named(generated.site_key)} (id {generated.channel_id}), "
        "current now; recorded in config_change, without the key",
        f"site_key: {generated.site_key}",
        f"{KEY_SHOWN}: {generated.secret}",
        "the key is shown this once only: put it in the website's configuration now, where it signs its members' "
        "tokens for this channel, the site_key their iss; a key forgotten is replaced by generating another",
        then,
    ])


# --- the contact details customers handed over (CHAT-TASK-239)

QUERY = "query"
MERCHANTS_COPY = (
    "only ours: the copy the business system keeps is the merchant's to delete, so ask the merchant to delete it "
    "there too"
)
CONTACT_FIND_DESCRIPTION = (
    f"Reads what to find from standard input, one line of JSON with exactly one key: {contact_admin.QUERY_FORM}. "
    "A phone is taken however the form takes it, 012-345 6789 or +60 12 345 6789 alike, and an email whatever its "
    "case; subject is the member's, ref the business system's number, invocation_id the card's. Only the "
    "tenant's details handed over are found, at most "
    f"{contact_admin.MAX_LISTED}, newest first, the rest counted; each partly hidden, phone included, and its ref "
    "left out when it holds the phone or the email. By phone or email those that cannot be read are skipped and "
    "counted; otherwise listed as such. Nothing is recorded; see one in full with contact show."
)
CONTACT_SHOW_DESCRIPTION = (
    f"--reason is {contact_admin.MIN_REASON} to {contact_admin.MAX_REASON} characters on one line, with no @ and "
    "no seven digits or more in a row, unless a date as 2026-12-31: it is recorded in config_change with who and "
    "which, never the details. It is recorded and committed before anything is shown. Details not handed over, "
    "another tenant's, or unreadable are not shown; unreadable ones are not recorded."
)
CONTACT_DELETE_DESCRIPTION = (
    f"Give --invocation-id once for each, up to {contact_admin.MAX_DELETE}. Without --delete it only lists them, "
    "with whether each can be deleted now, and needs no reason. With --delete and --reason, as contact show takes "
    "one, each is deleted with the summary and the result text of its card, one config_change row each; all or "
    f"none: a card sending or unknown, first sent less than {contact_admin.RECHECK_HOURS} hours ago, stops them "
    "all, and the refusal says from when. Details that cannot be read are deleted all the same, and a card no "
    f"longer there stops nothing. Deletes {MERCHANTS_COPY}."
)


def _contact_query_line() -> str:
    """What to find, one line, a prompt first at a terminal; the end of standard input is an empty line."""
    if sys.stdin.isatty():
        print(f"what to find, one line of JSON: {contact_admin.QUERY_FORM}", file=sys.stderr)
    return sys.stdin.readline()


def _contact_find_before(args: argparse.Namespace) -> dict[str, Any]:
    return {QUERY: contact_admin.read_query(_contact_query_line())}


def _contact_show_before(args: argparse.Namespace) -> dict[str, Any]:
    service.check_actor(args.actor)
    contact_admin.check_invocation_id(args.invocation_id)
    contact_admin.check_reason(args.reason)
    return {}


def _contact_delete_before(args: argparse.Namespace) -> dict[str, Any]:
    service.check_actor(args.actor)
    contact_admin.check_invocation_ids(args.invocation_ids)
    if args.delete:
        contact_admin.check_reason(args.reason)
    return {}


def _contact_find_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)


def _reason(parser: argparse.ArgumentParser, required: bool) -> None:
    parser.add_argument(
        "--reason", required=required, default=None,
        help="why, as config_change records it; one line, no phone or email",
    )


def _contact_show_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    parser.add_argument("--invocation-id", required=True, help="the card's invocation id, as contact find lists it")
    _reason(parser, required=True)


def _contact_delete_arguments(parser: argparse.ArgumentParser) -> None:
    _slug(parser)
    parser.add_argument(
        "--invocation-id", dest="invocation_ids", action="append", required=True, metavar="INVOCATION_ID",
        help=f"a card's invocation id, as contact find lists it; once for each, up to {contact_admin.MAX_DELETE}",
    )
    parser.add_argument("--delete", action="store_true", help="delete them; without it they are only listed")
    _reason(parser, required=False)


def _said_or_none(value: str | None) -> str:
    return "-" if value is None else transcribed(value)


def _masked_details(masked: dict[str, Any]) -> str:
    address = masked["address"]
    where = "-" if address is None else " ".join(
        transcribed(address[key]) for key in ("postcode", "city", "state") if address[key] is not None
    )
    return (
        f"name {transcribed(masked['name'])}  phone {_said_or_none(masked['phone'])}  "
        f"email {_said_or_none(masked['email'])}  address {where}"
    )


def _listed_line(entry: contact_admin.Listed) -> str:
    if entry.ref_hidden:
        ref = "not listed, as it may hold the phone or email: see it with contact show"
    else:
        ref = _said_or_none(entry.ref)
    details = _masked_details(entry.masked) if entry.readable else "cannot be read with the keys configured"
    return (
        f"  {entry.invocation_id}  sent {entry.sent_at}  {transcribed(entry.capability)}  ref {ref}  {details}"
    )


def _contact_find(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    query: contact_admin.Query = inputs[QUERY]
    found = contact_admin.find(connection, slug=args.slug, query=query)
    by = query.field
    if not found.listed and not found.more:
        lines = [f"no contact handed over of tenant {args.slug!r} is found by {by}"]
    else:
        lines = [f"contacts handed over of tenant {args.slug!r} found by {by}: {len(found.listed) + found.more}"]
        lines += [_listed_line(entry) for entry in found.listed]
        if found.more:
            lines.append(f"and {found.more} more, older, not listed: at most {contact_admin.MAX_LISTED} are")
    if found.unreadable is not None:
        lines.append(f"{found.unreadable} of the tenant's handed over cannot be read, so were not compared")
    lines.append(
        f"to see one in full, its reason recorded: {PROG} {CONTACT} show --actor ACTOR --slug {args.slug} "
        "--invocation-id ID --reason REASON"
    )
    return Result(lines)


def _address_lines(address: contacts.Address | None) -> list[str]:
    if address is None:
        return ["  address -"]
    return [
        f"  address line1 {transcribed(address.line1)}",
        f"          line2 {_said_or_none(address.line2)}",
        f"          postcode {_said_or_none(address.postcode)}  city {transcribed(address.city)}  "
        f"state {address.state}  country {address.country}",
    ]


def _contact_show(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    shown = contact_admin.show(
        connection, actor=args.actor, slug=args.slug, invocation_id=args.invocation_id, reason=args.reason,
        now=_now(),
    )
    contact = shown.contact
    return Result([
        f"the contact of the invocation {shown.invocation_id} of tenant {args.slug!r} (id {shown.id}); "
        "the showing is recorded in config_change",
        f"  capability {transcribed(shown.capability)}  conversation {shown.conversation_id}  "
        f"subject {_said_or_none(shown.subject)}",
        f"  created {shown.created_at}  sent {shown.sent_at}  ref {_said_or_none(shown.ref)}",
        f"  name {transcribed(contact.name)}",
        f"  phone {_said_or_none(contact.phone)}",
        f"  email {_said_or_none(contact.email)}",
        *_address_lines(contact.address),
    ])


def _planned_line(plan: contact_admin.Planned) -> str:
    card = "card gone" if plan.card_status is None else f"card {plan.card_status}"
    if plan.deletable:
        can = "can be deleted now"
    else:
        can = f"cannot be deleted before {plan.not_before}: its card may still be sent again until then"
    return f"{_listed_line(plan.listed)}  {card}; {can}"


def _contact_delete(connection: Connection, args: argparse.Namespace, inputs: dict[str, Any]) -> Result:
    if not args.delete:
        planned = contact_admin.plan_delete(connection, slug=args.slug, invocation_ids=args.invocation_ids, now=_now())
        return Result([
            f"would delete {len(planned)} contacts handed over of tenant {args.slug!r}, with the summary and result "
            "text of their cards; nothing was deleted",
            *[_planned_line(plan) for plan in planned],
            "to delete them, run this again with --delete and --reason REASON",
            f"it deletes {MERCHANTS_COPY}",
        ])
    deleted = contact_admin.delete(
        connection, actor=args.actor, slug=args.slug, invocation_ids=args.invocation_ids, reason=args.reason,
        now=_now(),
    )
    return Result([
        f"deleted {len(deleted.invocation_ids)} contacts handed over of tenant {args.slug!r}, and emptied the "
        f"summary and result text of {deleted.cards_cleared} of their cards; each recorded in config_change",
        *[f"  {invocation_id}" for invocation_id in deleted.invocation_ids],
        f"deleted {MERCHANTS_COPY}",
    ])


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
            parser.add_argument("--default-handover", required=True, help=HANDOVER_CHOICES),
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
        description=RETENTION_DESCRIPTION,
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
    Command(
        "channel", "exchange",
        "onboard a WhatsApp number after Embedded Signup: exchange its one-time code for the business token, "
        "then create its channel or replace the business token of the one there",
        _channel_exchange_arguments, _channel_exchange,
        operation=service.connect_channel, own_transactions=True, description=EXCHANGE_DESCRIPTION,
    ),
    Command(
        "channel", "subscribe",
        "subscribe a channel's Meta App to its WABA's callbacks; exits 1 when that failed, and can be run again",
        _phone_number_id, _channel_subscribe,
        operation=service.request_channel_subscription, own_transactions=True,
    ),
    Command(
        "channel", "sync",
        "ask Meta to push a coexistence channel's chat history or contacts through the callbacks; exits 1 when "
        "that failed or its result is not known",
        _channel_sync_arguments, _channel_sync,
        operation=service.request_channel_sync, own_transactions=True,
        description=(
            f"Meta gives each sync once, and only within {SYNC_HOURS} hours of onboarding: run it after channel "
            "subscribe, and when its result is not known, look for the data before running it again."
        ),
    ),
    Command(
        "channel", "check",
        f"show a channel's number as Meta has it: {', '.join(whatsapp_onboard.STATUS_FIELDS)}; changes nothing",
        _phone_number_id, _channel_check, own_transactions=True,
    ),
    # web-channel
    Command(
        WEB_CHANNEL, "create",
        "add a web chat channel to a tenant, disabled, with a new site_key; it answers with one bot and hands "
        "over to no one, only giving the WhatsApp link",
        _web_channel_create_arguments, _web_channel_create,
        operation=service.create_web_channel,
    ),
    _write(
        WEB_CHANNEL, "set-origins", "replace the sites that may embed a web chat channel",
        service.set_web_channel_origins,
        lambda parser: (_site_key(parser), _allowed_origins(parser)),
        lambda args, inputs: {"site_key": args.site_key, "allowed_origins": args.allowed_origins},
        lambda args: f"{_web_channel_named(args.site_key)}: allowed origins {', '.join(args.allowed_origins)}",
    ),
    _write(
        WEB_CHANNEL, "set-contact-number", "set the number a web chat channel's \"continue on WhatsApp\" goes to",
        service.set_web_channel_contact_number,
        lambda parser: (_site_key(parser), _contact_number(parser)),
        lambda args, inputs: {"site_key": args.site_key, "contact_number": args.contact_number},
        lambda args: f"{_web_channel_named(args.site_key)}: contact number set",
    ),
    _write(
        WEB_CHANNEL, "set-privacy-url", "set a web chat channel's privacy policy address",
        service.set_web_channel_privacy_url,
        lambda parser: (_site_key(parser), _privacy_url(parser)),
        lambda args, inputs: {"site_key": args.site_key, "privacy_url": args.privacy_url},
        lambda args: f"{_web_channel_named(args.site_key)}: privacy URL {args.privacy_url}",
    ),
    _write(
        WEB_CHANNEL, "set-site-daily-limit", "set how many messages a web chat channel's whole site is answered a day",
        service.set_web_channel_site_daily_limit,
        lambda parser: (_site_key(parser), parser.add_argument("--site-daily-limit", type=int, required=True)),
        lambda args, inputs: {"site_key": args.site_key, "site_daily_limit": args.site_daily_limit},
        lambda args: f"{_web_channel_named(args.site_key)}: site daily limit {args.site_daily_limit}",
    ),
    _write(
        WEB_CHANNEL, "set-bot", "set which bot a web chat channel answers with",
        service.set_web_channel_bot,
        lambda parser: (_site_key(parser), _bot_key(parser, required=True)),
        lambda args, inputs: {"site_key": args.site_key, "bot_key": args.bot_key},
        lambda args: f"{_web_channel_named(args.site_key)}: bot {args.bot_key!r}",
    ),
    _write(
        WEB_CHANNEL, "set-status", "enable or disable a web chat channel",
        service.set_web_channel_status,
        lambda parser: (_site_key(parser), parser.add_argument("--status", required=True, help="active or disabled")),
        lambda args, inputs: {"site_key": args.site_key, "status": args.status},
        lambda args: f"{_web_channel_named(args.site_key)}: status {args.status}",
    ),
    Command(
        WEB_CHANNEL, "generate-identity-key",
        "generate a new identity token key for a web chat channel, current at once, and show it once; only at a "
        "terminal",
        _site_key, _web_channel_generate_identity_key,
        operation=channel_identity.generate_identity_key, shows_secret=True,
        description=GENERATE_IDENTITY_KEY_DESCRIPTION,
    ),
    _write(
        WEB_CHANNEL, "revoke-identity-key", "revoke a web chat channel's current or previous identity token key",
        channel_identity.revoke_identity_key,
        lambda parser: (
            _site_key(parser),
            parser.add_argument("--which", required=True, help=" or ".join(channel_identity.WHICH)),
        ),
        lambda args, inputs: {"site_key": args.site_key, "which": args.which},
        lambda args: f"{_web_channel_named(args.site_key)}: the {args.which} identity key revoked",
        description=REVOKE_IDENTITY_KEY_DESCRIPTION,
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
    Command(
        "demo", "seed-acceptance",
        f"create the {seed_acceptance.SLUG!r} tenant the workbench's browser acceptance logs in to, with a fake "
        "channel and two fake conversations, or refresh the conversations of the one already there",
        _seed_acceptance_arguments, _seed_acceptance,
        description=ACCEPTANCE_DESCRIPTION,
    ),
    # workbench-account
    Command(
        WORKBENCH_ACCOUNT, "create", "open a workbench account, away, with a temporary password good for 72 hours",
        _account_create_arguments, _account_create,
        operation=accounts.create_account, own_transactions=True, description=PASSWORD_DESCRIPTION,
    ),
    Command(
        WORKBENCH_ACCOUNT, "create-crm",
        "open a workbench account bound to a CRM user, away, without a password: it signs in from the CRM only",
        _account_create_crm_arguments, _account_create_crm,
        operation=accounts.create_crm_account, own_transactions=True, description=CRM_ACCOUNT_DESCRIPTION,
    ),
    Command(
        WORKBENCH_ACCOUNT, "reset-password",
        "give a workbench account a new temporary password, and revoke all its sessions",
        _account_arguments, _account_reset_password,
        operation=accounts.reset_password, own_transactions=True, description=RESET_PASSWORD_DESCRIPTION,
    ),
    Command(
        WORKBENCH_ACCOUNT, "disable", "disable a workbench account, and revoke all its sessions",
        _account_arguments, _account_disable,
        operation=accounts.disable_account, own_transactions=True,
        description=(
            "The conversations in its hands are taken back; the supervisors are told of those that went into "
            "an empty queue."
        ),
    ),
    _account_write(
        "enable", "enable a workbench account again; one past its expiry needs set-expiry first",
        accounts.enable_account, _account_arguments,
        lambda args: {},
        lambda args: "enabled",
    ),
    _account_write(
        "set-expiry", "set an Acuven staff account's expiry, in days from now",
        accounts.set_expiry,
        _account_with(lambda parser: parser.add_argument(
            "--expires-in-days", type=int, required=True,
            help=f"{accounts.MIN_EXPIRY_DAYS} to {accounts.MAX_EXPIRY_DAYS} days from now",
        )),
        lambda args: {"expires_in_days": args.expires_in_days},
        lambda args: f"expiry {args.expires_in_days} days from now",
    ),
    _account_write(
        "set-role", "make a workbench account an agent or a supervisor",
        accounts.set_role,
        _account_with(lambda parser: parser.add_argument("--role", required=True, help="agent or supervisor")),
        lambda args: {"role": args.role},
        lambda args: f"role {args.role}",
    ),
    _account_write(
        "set-notify-number", "set or clear a supervisor's notify number",
        accounts.set_notify_number, _account_with(_notify_number_arguments),
        lambda args: {"number": None if args.clear else args.number},
        lambda args: "notify number cleared" if args.clear else "notify number set",
    ),
    # assignment
    Command(
        ASSIGNMENT, "enable", "switch a channel's assignment on: its conversations assigned to the workbench's colleagues",
        _assignment_arguments, _assignment_enable,
        operation=switch.enable, own_transactions=True, description=ENABLE_DESCRIPTION,
    ),
    Command(
        ASSIGNMENT, "disable", "switch a channel's assignment off",
        _assignment_arguments, _assignment_disable,
        operation=switch.disable, own_transactions=True, description=DISABLE_DESCRIPTION,
    ),
    # crm-link
    Command(
        CRM_LINK, "enable", "link a channel to the CRM, its handover the workbench",
        _crm_link_arguments, _crm_link_enable,
        operation=crm_link.link, own_transactions=True, description=CRM_LINK_ENABLE_DESCRIPTION,
    ),
    Command(
        CRM_LINK, "disable", "unlink a channel from the CRM, its handover set to --handover",
        _crm_unlink_arguments, _crm_link_disable,
        operation=crm_link.unlink, own_transactions=True, description=CRM_LINK_DISABLE_DESCRIPTION,
    ),
    # channel-template
    Command(
        CHANNEL_TEMPLATE, "add",
        "register a template Meta approved for a channel: an agent reply, or a reminder to colleagues",
        _template_add_arguments, _template_add,
        operation=templates.add, description=TEMPLATE_ADD_DESCRIPTION,
    ),
    Command(
        CHANNEL_TEMPLATE, "disable", "disable a channel's template",
        _template_arguments, _template_disable,
        operation=templates.disable, description=TEMPLATE_DISABLE_DESCRIPTION,
    ),
    # integration
    Command(
        INTEGRATION, "create",
        "connect a tenant to a business system of a kind, disabled, with a new public id; one of each kind",
        _integration_create_arguments, _integration_create,
        operation=integrations.create_integration,
    ),
    Command(
        INTEGRATION, "update", "change an integration's name, address or tenant_ref",
        _integration_update_arguments, _integration_update,
        operation=integrations.update_integration, description=UPDATE_DESCRIPTION,
    ),
    _write(
        INTEGRATION, "set-status",
        "enable an integration, once its manifest is checked within the hour and it has a current key in each "
        "direction, or disable it",
        integrations.set_integration_status, _integration_status_arguments,
        lambda args, inputs: {"slug": args.slug, "kind": args.kind, "status": args.status},
        lambda args: f"{_integration_named(args)}: status {args.status}",
    ),
    Command(
        INTEGRATION, "generate-key",
        "generate a new key for one direction of an integration and show it once; only at a terminal",
        lambda parser: (_integration_arguments(parser), _direction(parser)), _integration_generate_key,
        operation=integrations.generate_key, shows_secret=True, description=GENERATE_KEY_DESCRIPTION,
    ),
    _write(
        INTEGRATION, "switch-key",
        f"make the next {integrations.OUTBOUND} key current, revoking the current one at once; only once the "
        "business system has it",
        integrations.switch_key, lambda parser: (_integration_arguments(parser), _direction(parser)),
        lambda args, inputs: {"slug": args.slug, "kind": args.kind, "direction": args.direction},
        lambda args: f"{_integration_named(args)}: the next {args.direction} key made current",
    ),
    _write(
        INTEGRATION, "revoke-key",
        f"revoke a key: the next {integrations.OUTBOUND} one, or an {integrations.INBOUND} one while another is "
        "taken; its ciphertext is cleared",
        integrations.revoke_key, _integration_revoke_arguments,
        lambda args, inputs: {
            "slug": args.slug,
            "kind": args.kind,
            "direction": args.direction,
            "key_version": args.key_version,
        },
        lambda args: f"{_integration_named(args)}: the {args.direction} key {args.key_version} revoked",
    ),
    Command(
        INTEGRATION, "check",
        "fetch an integration's manifest now and say what it has; exits 1 when the check failed",
        _integration_arguments, _integration_check,
        own_transactions=True, description=CHECK_DESCRIPTION,
    ),
    Command(
        INTEGRATION, "list", "list a tenant's integrations and their keys by direction, version and status; no key",
        _slug, _list_integrations,
    ),
    _write(
        INTEGRATION, "set-packs", "write which packs an integration should have; one it lacks is shown as missing",
        pack_service.set_expected_packs,
        lambda parser: _listed_arguments(
            parser, "--pack", f"a pack it should have: {', '.join(pack_service.PACKS)}; give it once for each",
            "it should have no pack",
        ),
        lambda args, inputs: {"slug": args.slug, "kind": args.kind, "packs": _listed(args.pack)},
        lambda args: f"{_integration_named(args)}: packs it should have {_said_list(_listed(args.pack))}",
        description=SET_PACKS_DESCRIPTION,
    ),
    _write(
        INTEGRATION, "set-restricted",
        "write which restricted categories an integration's tenant opens; never tobacco or prescription medicine",
        pack_service.set_allowed_restricted,
        lambda parser: _listed_arguments(
            parser, "--category",
            f"a restricted category opened: {' or '.join(pack_service.OPENABLE_RESTRICTED)}; give it once for each",
            "open no restricted category",
        ),
        lambda args, inputs: {"slug": args.slug, "kind": args.kind, "categories": _listed(args.category)},
        lambda args: (
            f"{_integration_named(args)}: restricted categories opened {_said_list(_listed(args.category))}"
        ),
        description=SET_RESTRICTED_DESCRIPTION,
    ),
    _write(
        INTEGRATION, "set-link-hosts",
        "register the hosts an integration's order links may use, or clear them; a change voids the ordering "
        "pack's acceptance",
        pack_service.set_link_hosts, _link_hosts_arguments,
        lambda args, inputs: {
            "slug": args.slug, "kind": args.kind, "hosts": _listed(args.host), "clear": args.clear,
        },
        lambda args: f"{_integration_named(args)}: link hosts {_said_hosts(args)}",
        description=SET_LINK_HOSTS_DESCRIPTION,
    ),
    Command(
        INTEGRATION, "packs",
        "show an integration's packs: what it should have, what is missing or wrong, and its acceptance",
        _integration_arguments, _integration_packs, description=PACKS_DESCRIPTION,
    ),
    Command(
        INTEGRATION, "accept",
        "run the acceptance of an integration's packs against its business system and store each result; exits 1 "
        "when one is not stored or did not pass",
        _accept_arguments, _integration_accept,
        operation=pack_service.store_acceptance, own_transactions=True, description=ACCEPT_DESCRIPTION,
    ),
    # capability
    Command(
        CAPABILITY, "list",
        "list an integration's capabilities, its manifest's and those only in the database, with why each cannot "
        "be used now",
        _integration_arguments, _list_capabilities,
    ),
    Command(
        CAPABILITY, "open",
        "print a capability for review, or, with its review code, open it as the manifest stored now has it",
        _capability_open_arguments, _capability_open,
        operation=capabilities.open_capability, description=OPEN_DESCRIPTION,
    ),
    _write(
        CAPABILITY, "close", "close a capability; it is kept, and opened again only after a review",
        capabilities.close_capability, _capability_arguments,
        lambda args, inputs: {"slug": args.slug, "kind": args.kind, "name": args.name},
        lambda args: f"{_capability_named(args)}: closed",
    ),
    _write(
        CAPABILITY, "set-tightened", "tighten an open capability, or let it go",
        capabilities.set_tightened,
        lambda parser: (_capability_arguments(parser), _flag(parser, "--tightened", "true or false")),
        lambda args, inputs: {
            "slug": args.slug, "kind": args.kind, "name": args.name, "tightened": FLAGS[args.tightened],
        },
        lambda args: f"{_capability_named(args)}: {'tightened' if FLAGS[args.tightened] else 'not tightened'}",
        description=SET_TIGHTENED_DESCRIPTION,
    ),
    # contact
    Command(
        CONTACT, "find",
        "find a tenant's contacts handed over by phone, email, member, ref or invocation id, read from standard "
        "input; lists them partly hidden and records nothing",
        _contact_find_arguments, _contact_find,
        before=_contact_find_before, description=CONTACT_FIND_DESCRIPTION,
    ),
    Command(
        CONTACT, "show", "show one contact handed over in full, its showing recorded with the reason first",
        _contact_show_arguments, _contact_show,
        operation=contact_admin.show, before=_contact_show_before, description=CONTACT_SHOW_DESCRIPTION,
    ),
    Command(
        CONTACT, "delete",
        "list contacts handed over, or with --delete delete them with their cards' summary and result text",
        _contact_delete_arguments, _contact_delete,
        operation=contact_admin.delete, before=_contact_delete_before, description=CONTACT_DELETE_DESCRIPTION,
    ),
]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Configure this instance's tenants, Meta Apps, bots and channels (DESIGN.md section 5.4), "
            "its web chat channels (DESIGN_WEB_CHAT.md section 4.1), "
            "its workbench accounts (DESIGN_WORKBENCH.md section 4.3), whether a channel assigns its "
            "conversations (section 9) and a channel's templates (section 5.12), "
            "and its tenants' business systems (DESIGN_INTEGRATION.md section 3.1) and the contact details "
            "customers handed over to them (DESIGN_CONTACT_FORM.md section 7)."
        ),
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
    if command.shows_secret and not sys.stdout.isatty():
        # Before the database is reached, so nothing is made that could not be shown (I-6).
        raise Failure(
            f"standard output is not a terminal: {command.group} {command.name} shows the {KEY_SHOWN} it makes "
            f"once, and only at a terminal, so that no file or pipe keeps it; {NOTHING_GENERATED}"
        )
    # Read and checked before the database is reached, so that what is wrong touches nothing.
    inputs: dict[str, Any] = command.before(args) if command.before is not None else {}
    env = db.require_env(os.environ.get(db.ENV_VAR))
    engine = db.engine_from_url(os.environ.get(db.URL_VAR), feature=FEATURE)
    try:
        _check_instance(engine, env)
        if command.credentials:
            inputs.update(read_credentials(command.credentials))
        if command.reads_bot_file:
            inputs[CONFIG] = read_bot_file(args.file)
        if command.own_transactions:
            result = command.run(engine, args, inputs)
        else:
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


# Why a workbench account's last supervisor is kept (R-9.5, DESIGN_WORKBENCH.md section 4.3,
# DESIGN_CRM_LINK.md section 5).
LAST_SUPERVISOR_HINT = (
    "a tenant with a channel that assigns conversations, or one linked to the CRM, keeps at least one enabled "
    "supervisor who is not Acuven staff's, to answer its queues and reclaims and to see the conversations with "
    "no CRM owner; make another account a supervisor first, or switch assignment off on the channels that "
    f"assign and the CRM link off on those linked; {NOTHING_WRITTEN}"
)


def _refusal(error: Exception) -> str:
    """What a refusal says; for a workbench account's last supervisor why, and for the switch what to do."""
    if isinstance(error, accounts.AccountRefused) and error.kind == accounts.LAST_SUPERVISOR:
        return f"{error}: {LAST_SUPERVISOR_HINT}"
    if isinstance(error, accounts.AccountRefused) and error.kind in ACCOUNT_HINTS:
        return f"{error}; {ACCOUNT_HINTS[error.kind]}"
    if isinstance(error, switch.SwitchRefused):
        return f"{error}; {SWITCH_HINTS[error.kind]}"
    if isinstance(error, crm_link.CrmLinkRefused):
        return f"{error}; {CRM_LINK_HINTS[error.kind]}"
    if isinstance(error, templates.TemplateRefused):
        return f"{error}; {TEMPLATE_HINTS[error.kind]}"
    if isinstance(error, integrations.SameSystemUnsaid):
        return f"{error}; {SAME_SYSTEM_HINT}"
    if isinstance(error, capabilities.SameMembersUnsaid):
        return f"{error}; {SAME_MEMBERS_HINT}"
    if isinstance(error, capabilities.OutsidePacksUnsaid):
        return f"{error}; {OUTSIDE_PACKS_HINT}"
    return str(error)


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
    except (
        service.Refused, db.InstanceError, vault.VaultError, integrations.KeyUnreadable,
        channel_identity.KeyUnreadable, Failure,
    ) as error:
        # Either KeyUnreadable names the integration or channel and the key, never a value.
        return _fail(_refusal(error))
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
