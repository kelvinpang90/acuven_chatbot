"""Opening an account bound to a CRM user, and linking a channel to the CRM, from the operator commands (CHAT-TASK-102).

DESIGN_CRM_LINK.md L-8, L-9, section 5 and section 11's L-T6. What needs no
database -- the usage, the required arguments, the hints -- are unit tests.
The flow, and every refusal that has to leave the database as it was, are
marked integration and run against the migrated database as the demo
instance, calling `main` in-process. Standard input is a terminal no command
may read from, and getpass fails the command if asked: nothing here asks for
a password. Tokens are signed as test_workbench_crm_login.py signs them, the
keys plainly fake; numbers and ids are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import io
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.tenancy import cli, db, service
from app.workbench import accounts, crm_link, crm_login, sessions
from tests.test_migrations import (
    _snapshot,
    account_row,
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    raw,
    settings_row,
    tenant_row,
)
from tests.test_workbench_crm_login import KEYS, SUB, UNIX, FakeRedis, sign

SLUG = "first-example"
OTHER_SLUG = "other-example"
CLOSED_SLUG = "closed-example"
ACTOR = "kelvin"
# Surrounding whitespace and all: config_change keeps the operator's words as given.
REASON = "  Ticket 42: the demo number goes to the workbench\n"
NUMBER_ID = "111"
SECOND_ID = "112"
OTHER_ID = "222"
CUSTOMER = "60100000001"
OWNER = "crm-user-owner-1"
PASSWORD = "correct horse battery"
SOURCE = "203.0.113.7"
NOW = datetime(2026, 12, 19, 10, 0, 0)
# What every digest auth writes starts with.
DIGEST_MARK = "scrypt$"


class Untouchable(io.StringIO):
    """A terminal that no command here may read from."""

    def isatty(self):
        return True

    def read(self, *args):
        raise AssertionError("standard input was read")

    def readline(self, *args):
        raise AssertionError("standard input was read")


def _cli(capsys, monkeypatch, *argv):
    """`main` run in-process: its exit code, standard output and standard error."""
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", Untouchable())
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def _create_crm(username="carl", ref=SUB, *, role="supervisor", tenant=SLUG, leave_out=None) -> list[str]:
    values = {
        "--tenant": tenant,
        "--actor": ACTOR,
        "--reason": REASON,
        "--username": username,
        "--role": role,
        "--crm-user-ref": ref,
    }
    argv = [cli.WORKBENCH_ACCOUNT, "create-crm"]
    for flag, value in values.items():
        if flag != leave_out:
            argv += [flag, value]
    return argv


def _account_command(name, username="carl", *more) -> list[str]:
    return [
        cli.WORKBENCH_ACCOUNT, name, "--tenant", SLUG, "--actor", ACTOR, "--reason", REASON,
        "--username", username, *more,
    ]


def _enable(phone_number_id=NUMBER_ID, *, actor=ACTOR, reason=REASON) -> list[str]:
    return [cli.CRM_LINK, "enable", "--actor", actor, "--reason", reason, "--phone-number-id", phone_number_id]


def _disable(phone_number_id=NUMBER_ID, handover="phone_app", *, actor=ACTOR, reason=REASON) -> list[str]:
    argv = [cli.CRM_LINK, "disable", "--actor", actor, "--reason", reason, "--phone-number-id", phone_number_id]
    return argv if handover is None else [*argv, "--handover", handover]


# --- the usage


def test_the_commands_are_the_operations_they_say():
    commands = {(command.group, command.name): command for command in cli.COMMANDS}

    create = commands[(cli.WORKBENCH_ACCOUNT, "create-crm")]
    assert (create.operation, create.own_transactions, create.credentials) == (
        accounts.create_crm_account, True, ()
    )
    assert commands[(cli.CRM_LINK, "enable")].operation is crm_link.link
    assert commands[(cli.CRM_LINK, "disable")].operation is crm_link.unlink
    assert all(commands[(cli.CRM_LINK, name)].own_transactions for name in ("enable", "disable"))
    assert cli.CRM_LINK in cli.GROUPS


@pytest.mark.parametrize(
    "argv",
    [
        [cli.CRM_LINK, "--help"],
        [cli.CRM_LINK, "enable", "--help"],
        [cli.CRM_LINK, "disable", "--help"],
        [cli.WORKBENCH_ACCOUNT, "create-crm", "--help"],
    ],
)
def test_help_prints_the_usage(capsys, monkeypatch, argv):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "usage:" in out


def test_create_crms_help_says_what_it_does_not_do(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.WORKBENCH_ACCOUNT, "create-crm", "--help")
    said = " ".join(out.split())

    assert code == cli.OK
    for words in (
        "does not ask the CRM whether it has that user",
        "not kept in step with the user's role in the CRM",
        "disabling the user in the CRM does not disable this account",
        "standard input is not read",
    ):
        assert words in said


def test_disable_without_a_handover_is_a_usage_error_before_the_database(capsys, monkeypatch):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *_disable(handover=None))

    assert code == cli.USAGE_ERROR
    assert "--handover" in err and out == ""
    engine.assert_not_called()


@pytest.mark.parametrize("handover", ["", "CRM_INBOX", "tenant-default", "none", "crm_inbox"])
def test_disable_takes_only_one_of_the_two_handovers_that_can_be_given(capsys, monkeypatch, handover):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *_disable(handover=handover))

    assert code == cli.USAGE_ERROR == 2
    assert "--handover: invalid choice" in err and out == ""
    engine.assert_not_called()


def test_disables_help_and_hint_offer_no_crm_inbox(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.CRM_LINK, "disable", "--help")
    said = " ".join(out.split())

    assert code == cli.OK
    assert "{phone_app,workbench}" in said
    assert cli.CRM_LINK_DISABLE_DESCRIPTION == (
        "In one transaction the channel is unlinked and its own handover set to --handover, which has no default. "
        "A channel not linked is left as it is, its handover included."
    )
    for words in ("crm_inbox", "CRM inbox", "old reply"):
        assert words not in said
        assert words not in cli.CRM_LINK_DISABLE_DESCRIPTION
        assert words not in cli.CRM_LINK_HINTS[crm_link.INVALID_HANDOVER]
    assert not hasattr(cli, "CRM_INBOX")


@pytest.mark.parametrize("name", ["enable", "disable"])
@pytest.mark.parametrize("flag", ["--actor", "--reason", "--phone-number-id"])
def test_actor_reason_and_channel_are_required_before_the_database(capsys, monkeypatch, name, flag):
    argv = _enable() if name == "enable" else _disable()
    at = argv.index(flag)
    argv = argv[:at] + argv[at + 2:]

    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.USAGE_ERROR
    assert flag in err and out == ""
    engine.assert_not_called()


@pytest.mark.parametrize("flag", ["--tenant", "--actor", "--reason", "--username", "--role", "--crm-user-ref"])
def test_create_crm_needs_every_argument_before_the_database(capsys, monkeypatch, flag):
    with patch.object(db, "engine_from_url") as engine, patch.object(cli.getpass, "getpass") as prompt:
        code, out, err = _cli(capsys, monkeypatch, *_create_crm(leave_out=flag))

    assert code == cli.USAGE_ERROR
    assert flag in err and out == ""
    engine.assert_not_called()
    prompt.assert_not_called()


@pytest.mark.parametrize("more", [["--password", PASSWORD], ["--platform-staff"], ["--expires-in-days", "7"]])
def test_create_crm_takes_no_password_staff_or_expiry(capsys, monkeypatch, more):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *_create_crm(), *more)

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()


def test_every_refusal_of_the_link_has_a_hint_to_act_on():
    assert set(cli.CRM_LINK_HINTS) == set(crm_link.KINDS)
    for kind, hint in cli.CRM_LINK_HINTS.items():
        assert hint.endswith(cli.NOTHING_WRITTEN), kind
        assert hint != cli.NOTHING_WRITTEN, kind
        refused = crm_link.CrmLinkRefused(kind, "what is wrong")
        assert cli._refusal(refused) == f"what is wrong; {hint}"
    assert cli.CRM_LINK_HINTS[crm_link.INVALID_HANDOVER] == (
        f"give --handover as one of {', '.join(service.SELECTABLE_HANDOVERS)}; {cli.NOTHING_WRITTEN}"
    )
    assert "crm_inbox" not in cli.CRM_LINK_HINTS[crm_link.INVALID_HANDOVER]


def test_the_bound_accounts_refusals_have_a_hint_and_the_rest_are_as_they_were():
    for kind in (accounts.CRM_BOUND, accounts.INVALID_CRM_USER_REF, accounts.CRM_USER_TAKEN):
        refused = accounts.AccountRefused(kind, "what is wrong")
        assert cli._refusal(refused) == f"what is wrong; {cli.ACCOUNT_HINTS[kind]}"
    assert f"{cli.WORKBENCH_ACCOUNT} enable" in cli.ACCOUNT_HINTS[accounts.CRM_USER_TAKEN]
    assert f"{cli.WORKBENCH_ACCOUNT} disable" in cli.CRM_BOUND_HINT
    other = accounts.AccountRefused(accounts.USERNAME_TAKEN, "the tenant 'x' already has an account 'carl'")
    assert cli._refusal(other) == str(other)


# --- against the migrated database


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    crm_login.reset()
    monkeypatch.setattr(crm_login, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield fake
    crm_login.reset()


@pytest.fixture
def migrated(mysql_url, monkeypatch, redis):
    """The demo instance's database, migrated: an active tenant with two channels, another tenant, a closed one."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    second: int
    other_tenant: int
    other_channel: int
    conversation: int


@pytest.fixture
def world(migrated) -> World:
    url = migrated
    tenant = _insert(url, "tenant", tenant_row(SLUG))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, NUMBER_ID))
    second = _insert(url, "channel", channel_row(tenant, app, SECOND_ID))
    other_tenant = _insert(url, "tenant", tenant_row(OTHER_SLUG))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, OTHER_ID))
    _insert(url, "assignment_settings", settings_row(other_tenant))
    _insert(url, "workbench_account", account_row(other_tenant, "wang", role="supervisor"))
    _insert(url, "tenant", tenant_row(CLOSED_SLUG, status="closed"))
    conversation = _insert(url, "customer_conversation", conversation_row(tenant, channel, CUSTOMER, crm_owner_ref=OWNER))
    return World(url, tenant, channel, second, other_tenant, other_channel, conversation)


@dataclass
class Ran:
    code: int
    out: str
    err: str
    prompts: int


@pytest.fixture
def run(capsys, monkeypatch):
    """A command run with getpass failing it if asked; every output is kept, to show none carries a secret."""
    outputs: list[str] = []

    def run(*argv):
        with patch.object(cli.getpass, "getpass", side_effect=AssertionError("asked for a password")) as prompt:
            code, out, err = _cli(capsys, monkeypatch, *argv)
        outputs.extend([out, err])
        return Ran(code, out, err, prompt.call_count)

    yield run
    for text in outputs:
        for secret in (PASSWORD, DIGEST_MARK, *KEYS, CUSTOMER, OWNER, "Duplicate", "IntegrityError"):
            assert secret not in text
        assert "Traceback" not in text and "AssertionError" not in text


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _account(url, username, slug=SLUG) -> dict:
    [row] = _rows(
        url,
        "SELECT a.* FROM workbench_account a JOIN tenant t ON t.id = a.tenant_id WHERE t.slug = %s AND a.username = %s",
        (slug, username),
    )
    return row


def _channel(url, channel) -> dict:
    [row] = _rows(url, "SELECT * FROM channel WHERE id = %s", (channel,))
    return row


def _done(ran: Ran) -> list[str]:
    assert (ran.code, ran.err, ran.prompts) == (cli.OK, "", 0), ran.err
    return ran.out.splitlines()


def _refused(ran: Ran, *says: str) -> None:
    assert ran.code == cli.FAILED, ran.out
    assert ran.out == "" and ran.prompts == 0
    for words in says:
        assert words in ran.err, ran.err


# --- opening an account bound to a CRM user


@pytest.mark.integration
def test_a_bound_account_is_opened_without_a_password_and_signs_in_from_the_crm_only(world, run):
    _execute(world.url, "UPDATE channel SET handover = 'workbench', crm_linked = 1 WHERE id = %s", (world.channel,))

    ran = run(*_create_crm("Carl", role="agent"))

    [line] = _done(ran)
    row = _account(world.url, "carl")
    assert line == (
        f"created, bound to the CRM user {SUB!r}, without a password: workbench account 'carl' (id {row['id']}); "
        "0 sessions revoked, 0 supervisor notices; recorded in config_change"
    )
    assert row["password_hash"] is None and row["temp_password_expires_at"] is None
    assert (row["platform_staff"], row["expires_at"], row["presence"], row["disabled_at"]) == (0, None, "away", None)
    assert (row["role"], row["crm_user_ref"], row["tenant_id"]) == ("agent", SUB, world.tenant)

    # CHAT-TASK-096's token logs in to it; no password does.
    token = crm_login.login(token=sign(), keys=KEYS, source=SOURCE, now=NOW, unix_now=UNIX)
    assert token.outcome == sessions.LOGGED_IN and token.session.account_id == row["id"]
    for password in (PASSWORD, SUB):
        assert sessions.login(slug=SLUG, username="carl", password=password, source=SOURCE, now=NOW).outcome != (
            sessions.LOGGED_IN
        )

    [record] = _rows(world.url, "SELECT * FROM config_change WHERE action LIKE 'workbench_account.%%'")
    changes = json.loads(record["changes"])
    assert changes["crm_user_ref"] == {"from": None, "to": SUB}
    assert changes["password_hash"] == {"from": None, "to": None}
    assert changes["reason"] == REASON and record["actor"] == ACTOR


@pytest.mark.integration
@pytest.mark.parametrize(
    "argv, says",
    [
        (_create_crm(ref="has space"), "visible ASCII"),
        (_create_crm(ref=""), "visible ASCII"),
        (_create_crm(ref="x" * 65), "1 to 64"),
        (_create_crm(ref="crm-用户"), "visible ASCII"),
        (_create_crm(ref="tab\there"), "visible ASCII"),
        (_create_crm("ann", ref="crm-taken-enabled"), f"bound already to the account 'bea' of the tenant {SLUG!r}, enabled"),
        (_create_crm("ann", ref="crm-taken-disabled"), f"bound already to the account 'dee' of the tenant {SLUG!r}, disabled"),
        (_create_crm("bea", ref="crm-new"), "already has an account 'bea'"),
        (_create_crm("BEA", ref="crm-new"), "already has an account 'bea'"),
        (_create_crm(tenant="nobody"), "no tenant has the slug 'nobody'"),
        (_create_crm(tenant=CLOSED_SLUG), "closed"),
        (_create_crm(role="admin"), "role"),
        (_create_crm(role="Supervisor"), "role"),
        (_create_crm("a b"), "username"),
    ],
)
def test_what_cannot_be_opened_is_refused_and_writes_nothing(world, run, argv, says):
    _insert(world.url, "workbench_account", account_row(world.tenant, "bea", password_hash=None, crm_user_ref="crm-taken-enabled"))
    _insert(
        world.url, "workbench_account",
        account_row(world.tenant, "dee", password_hash=None, crm_user_ref="crm-taken-disabled", disabled_at="2026-12-01 00:00:00"),
    )
    before = _snapshot(world.url)

    _refused(run(*argv), says, cli.NOTHING_WRITTEN)

    assert _snapshot(world.url) == before


@pytest.mark.integration
def test_the_same_crm_user_in_another_tenant_is_opened(world, run):
    _insert(world.url, "workbench_account", account_row(world.other_tenant, "carl", password_hash=None, crm_user_ref=SUB))

    _done(run(*_create_crm()))

    assert _account(world.url, "carl")["crm_user_ref"] == _account(world.url, "carl", OTHER_SLUG)["crm_user_ref"] == SUB


@pytest.mark.integration
def test_a_bound_account_takes_the_other_commands_but_not_reset_password(world, run):
    _done(run(*_create_crm()))
    _done(run(*_create_crm("sue", "crm-user-sue")))
    before = _snapshot(world.url)

    ran = run(*_account_command("reset-password"))

    # Refused before the password is asked for, so no one types it in vain.
    _refused(ran, "'carl'", "bound to a CRM user", cli.CRM_BOUND_HINT)
    assert _snapshot(world.url) == before

    assert _done(run(*_account_command("set-notify-number", "carl", "--number", "+60 12-345 6789")))[0].startswith(
        "notify number set"
    )
    assert _done(run(*_account_command("set-role", "carl", "--role", "agent")))[0].startswith("role agent")
    assert _done(run(*_account_command("disable")))[0].startswith("disabled")
    assert _done(run(*_account_command("enable")))[0].startswith("enabled")
    row = _account(world.url, "carl")
    assert (row["role"], row["disabled_at"], row["crm_user_ref"], row["password_hash"]) == ("agent", None, SUB, None)


# --- linking a channel to the CRM


def _supervisor(run) -> None:
    _done(run(*_create_crm()))


@pytest.mark.integration
def test_enable_links_and_says_what_follows_once(world, run):
    _supervisor(run)

    ran = run(*_enable())

    lines = _done(ran)
    assert lines[0] == (
        f"linked to the CRM: channel {NUMBER_ID!r} (id {world.channel}); its handover the tenant's default -> "
        "workbench; recorded in config_change"
    )
    assert "WORKBENCH_URL" in lines[1]
    assert "only the tenant's supervisors see them" in lines[2] and "linked again" in lines[2]
    assert len(lines) == 3
    channel = _channel(world.url, world.channel)
    assert (channel["crm_linked"], channel["handover"]) == (1, "workbench")

    again = _done(run(*_enable()))
    assert again == [
        f"nothing changed: channel {NUMBER_ID!r} (id {world.channel}) is linked to the CRM already; nothing recorded"
    ]

    shown = run("tenant", "show", "--slug", SLUG)
    assert shown.code == cli.OK
    assert shown.out.count("crm_linked=true") == 1 and shown.out.count("crm_linked=false") == 1


@pytest.mark.integration
@pytest.mark.parametrize("handover", ["phone_app", "workbench"])
def test_disable_with_no_channel_left_linked_says_to_empty_workbench_url_and_nothing_of_the_old_endpoints(
    world, run, handover
):
    _supervisor(run)
    _done(run(*_enable()))

    lines = _done(run(*_disable(handover=handover)))

    assert lines == [
        f"unlinked from the CRM: channel {NUMBER_ID!r} (id {world.channel}); its handover workbench -> {handover}; "
        "recorded in config_change",
        "no channel of this instance is linked to the CRM any more: next, in the CRM, empty WORKBENCH_URL and "
        "restart it",
    ]
    channel = _channel(world.url, world.channel)
    assert (channel["crm_linked"], channel["handover"]) == (0, handover)
    actions = [row["action"] for row in _rows(world.url, "SELECT action FROM config_change WHERE target_type = 'channel'")]
    assert actions == ["channel.crm_link_enable", "channel.crm_link_disable"]


@pytest.mark.integration
def test_disable_of_a_channel_not_linked_shows_the_handover_stored_and_leaves_it(world, run):
    # A crm_inbox stored before CHAT-TASK-152 is shown as it is: the database's value, not the command's words.
    _execute(world.url, "UPDATE channel SET handover = 'crm_inbox' WHERE id = %s", (world.channel,))
    before = _snapshot(world.url)

    again = _done(run(*_disable(handover="phone_app")))

    assert again == [
        f"nothing changed: channel {NUMBER_ID!r} (id {world.channel}) is not linked to the CRM; its handover, "
        "crm_inbox, is left as it is; nothing recorded"
    ]
    assert _snapshot(world.url) == before


@pytest.mark.integration
def test_disable_with_channels_left_linked_says_how_many_and_to_leave_the_crm(world, run):
    _supervisor(run)
    _done(run(*_enable()))
    _done(run(*_enable(SECOND_ID)))

    lines = _done(run(*_disable(handover="phone_app")))

    assert lines == [
        f"unlinked from the CRM: channel {NUMBER_ID!r} (id {world.channel}); its handover workbench -> phone_app; "
        "recorded in config_change",
        "1 other channels of this instance are still linked to the CRM: leave the CRM as it is for now",
    ]


@pytest.mark.integration
def test_disable_to_the_crm_inbox_is_a_usage_error_and_the_channel_stays_linked(world, run):
    _supervisor(run)
    _done(run(*_enable()))
    before = _snapshot(world.url)

    ran = run(*_disable(handover="crm_inbox"))

    assert (ran.code, ran.out) == (cli.USAGE_ERROR, "")
    assert "--handover: invalid choice" in ran.err
    assert _snapshot(world.url) == before
    channel = _channel(world.url, world.channel)
    assert (channel["crm_linked"], channel["handover"]) == (1, "workbench")


@pytest.mark.integration
@pytest.mark.parametrize(
    "case",
    [
        "channel_not_found",
        "invalid_channel",
        "invalid_actor",
        "invalid_reason",
        "not_demo",
        "not_whatsapp",
        "assigning",
        "other_tenant_linked",
        "no_supervisor",
    ],
)
def test_every_refusal_of_enable_says_what_to_do_and_writes_nothing(world, run, monkeypatch, case):
    if case != "no_supervisor":
        _supervisor(run)
    argv = _enable()
    kind = case
    if case == "channel_not_found":
        argv = _enable("999")
    elif case == "invalid_channel":
        argv = _enable("not-digits")
    elif case == "invalid_actor":
        argv = _enable(actor=" ")
    elif case == "invalid_reason":
        argv = _enable(reason=" ")
    elif case == "not_demo":
        _execute(world.url, "UPDATE chatbot_instance SET env = 'production'")
        monkeypatch.setenv("CHATBOT_ENV", "production")
    elif case == "not_whatsapp":
        # Every channel is WhatsApp's (its CHECK) until another kind comes (D-24): the rule saying no stands for one.
        monkeypatch.setattr(service, "workbench_allowed", lambda kind: False)
    elif case == "assigning":
        _execute(world.url, "UPDATE channel SET assignment_enabled = 1, handover = 'workbench' WHERE id = %s", (world.channel,))
    elif case == "other_tenant_linked":
        _execute(world.url, "UPDATE channel SET crm_linked = 1, handover = 'workbench' WHERE id = %s", (world.other_channel,))
    before = _snapshot(world.url)

    ran = run(*argv)

    _refused(ran, cli.CRM_LINK_HINTS[kind])
    assert _snapshot(world.url) == before


# Every kind unlink raises; INVALID_HANDOVER is kept out by the command's choices.
@pytest.mark.integration
@pytest.mark.parametrize(
    "kind, argv",
    [
        (crm_link.CHANNEL_NOT_FOUND, _disable("999")),
        (crm_link.INVALID_CHANNEL, _disable("not-digits")),
        (crm_link.INVALID_ACTOR, _disable(actor=" ")),
        (crm_link.INVALID_REASON, _disable(reason=" ")),
    ],
)
def test_every_refusal_of_disable_says_what_to_do_and_writes_nothing(world, run, kind, argv):
    _supervisor(run)
    _done(run(*_enable()))
    before = _snapshot(world.url)

    ran = run(*argv)

    _refused(ran, cli.CRM_LINK_HINTS[kind])
    assert _snapshot(world.url) == before
    assert _channel(world.url, world.channel)["crm_linked"] == 1


@pytest.mark.integration
def test_disable_without_a_handover_changes_nothing(world, run):
    _supervisor(run)
    _done(run(*_enable()))
    before = _snapshot(world.url)

    ran = run(*_disable(handover=None))

    assert ran.code == cli.USAGE_ERROR and "--handover" in ran.err
    assert _snapshot(world.url) == before


@pytest.mark.integration
def test_tenant_show_says_whether_each_channel_is_linked(world, run):
    _execute(world.url, "UPDATE channel SET crm_linked = 1, handover = 'workbench' WHERE id = %s", (world.second,))

    lines = _done(run("tenant", "show", "--slug", SLUG))

    linked = [line for line in lines if "crm_linked=" in line]
    assert len(linked) == 2
    assert linked[0].endswith("crm_linked=false") and linked[1].endswith("crm_linked=true")
    assert all(line.startswith("    bot_selection=") for line in linked)
