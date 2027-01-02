"""The workbench-account operator commands (CHAT-TASK-044): parsing, the temporary password, and the flow.

DESIGN_WORKBENCH.md section 4.3. What needs no database -- the usage, the
required --tenant, --actor and --reason, reading the password -- are unit
tests. The flow, and every refusal that has to leave the database as it was,
are marked integration and run against the migrated database, calling `main`
in-process with a terminal for standard input and getpass replaced, so what
the operator "types" is the test's. Passwords, usernames and numbers are
plainly examples.
"""
import inspect
import io
import json
import sys
from dataclasses import dataclass
from unittest.mock import patch

import pymysql
import pytest

from app.integrations import capabilities, channel_identity, contact_admin, pack_service
from app.integrations import service as integrations
from app.tenancy import cli, db, service
from app.workbench import accounts, auth, crm_link, switch, templates
from tests.test_migrations import (
    _snapshot,
    account_row,
    at_head,
    channel_row,
    insert,
    meta_app_row,
    raw,
    tenant_row,
)

SLUG = "first-example"
CLOSED_SLUG = "closed-example"
ACTOR = "kelvin"
# Surrounding whitespace and all: config_change keeps the operator's words as given.
REASON = "  Ticket 42: the customer's manager asked for it\n"
# Surrounding spaces and all: the password is taken exactly as typed.
PASSWORD = "  correct horse battery  "
NEW_PASSWORD = "a brand new passphrase"
SHORT_PASSWORD = "short-pass"
SECRETS = (PASSWORD, PASSWORD.strip(), NEW_PASSWORD, SHORT_PASSWORD)
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"
# What every digest auth writes starts with.
DIGEST_MARK = "scrypt$"

ACCOUNT_COMMANDS = [command for command in cli.COMMANDS if command.group == cli.WORKBENCH_ACCOUNT]
# What each command needs beside --tenant, --actor, --reason and --username.
SPECIFIC = {
    "create": ("--role", "agent"),
    "create-crm": ("--role", "agent", "--crm-user-ref", "crm-user-1"),
    "reset-password": (),
    "disable": (),
    "enable": (),
    "set-expiry": ("--expires-in-days", "7"),
    "set-role": ("--role", "supervisor"),
    "set-notify-number": ("--number", NUMBER),
}
REQUIRED = {"--tenant": SLUG, "--actor": ACTOR, "--reason": REASON}


def _argv(name, username="alice", *more, leave_out=None) -> list[str]:
    argv = [cli.WORKBENCH_ACCOUNT, name]
    for flag, value in REQUIRED.items():
        if flag != leave_out:
            argv += [flag, value]
    return [*argv, "--username", username, *SPECIFIC[name], *more]


class Terminal(io.StringIO):
    def isatty(self):
        return True


def _cli(capsys, monkeypatch, *argv, stdin=None):
    """`main` run in-process: its exit code, standard output and standard error."""
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", Terminal() if stdin is None else stdin)
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- the usage


# Public functions of the account services that are no command: the background loop's (CHAT-TASK-052, W-09).
NOT_COMMANDS = {accounts.expire_account}


def test_every_operation_of_the_account_services_is_exactly_one_command():
    # Each opens its own transaction on the engine it is given (CHAT-TASK-052).
    operations = {
        function
        for name, function in inspect.getmembers(accounts, inspect.isfunction)
        if function.__module__ == accounts.__name__
        and not name.startswith("_")
        and function not in NOT_COMMANDS
        and {"engine", "actor"} <= set(inspect.signature(function).parameters)
    }
    commands = [command.operation for command in ACCOUNT_COMMANDS]

    assert len(commands) == len(set(commands)) == 8
    assert set(commands) == operations
    assert not NOT_COMMANDS & set(commands)
    assert {command.name for command in ACCOUNT_COMMANDS} == set(SPECIFIC)
    # Every command that changes something is an operation of the tenant services, of these, of the switch,
    # of the channel templates, of the CRM link, of the integrations with business systems, of their
    # capabilities, of their packs, of the web chat channels' identity keys, or of the contacts handed over.
    modules = (
        service.__name__, accounts.__name__, switch.__name__, templates.__name__, crm_link.__name__,
        integrations.__name__, capabilities.__name__, pack_service.__name__, channel_identity.__name__,
        contact_admin.__name__,
    )
    assert all(command.operation.__module__ in modules for command in cli.COMMANDS if command.operation is not None)


def test_no_arguments_lists_the_group(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch)

    assert code == cli.USAGE_ERROR
    assert "usage:" in err and cli.WORKBENCH_ACCOUNT in err


def test_the_group_without_a_command_is_a_usage_error(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.WORKBENCH_ACCOUNT)

    assert code == cli.USAGE_ERROR
    assert "usage:" in err


def test_an_unknown_command_in_the_group_is_a_usage_error(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.WORKBENCH_ACCOUNT, "delete")

    assert code == cli.USAGE_ERROR
    assert "usage:" in err


@pytest.mark.parametrize(
    "argv", [[cli.WORKBENCH_ACCOUNT, "--help"], *[[cli.WORKBENCH_ACCOUNT, name, "--help"] for name in SPECIFIC]]
)
def test_help_prints_the_usage(capsys, monkeypatch, argv):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "usage:" in out
    if len(argv) == 3:
        for flag in (*REQUIRED, "--username"):
            assert flag in out


@pytest.mark.parametrize("name", SPECIFIC)
@pytest.mark.parametrize("flag", REQUIRED)
def test_tenant_actor_and_reason_are_required_before_the_database(capsys, monkeypatch, name, flag):
    with patch.object(db, "engine_from_url") as engine, patch.object(cli.getpass, "getpass") as prompt:
        code, out, err = _cli(capsys, monkeypatch, *_argv(name, leave_out=flag))

    assert code == cli.USAGE_ERROR
    assert flag in err and out == ""
    engine.assert_not_called()
    prompt.assert_not_called()


@pytest.mark.parametrize("name", ["create", "reset-password"])
@pytest.mark.parametrize("flag", ["--password", "--temporary-password"])
def test_the_password_is_not_an_argument(capsys, monkeypatch, name, flag):
    with patch.object(db, "engine_from_url") as engine, patch.object(cli.getpass, "getpass") as prompt:
        code, out, err = _cli(capsys, monkeypatch, *_argv(name, "alice", flag, NEW_PASSWORD))

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()
    prompt.assert_not_called()


def test_a_notify_number_is_given_or_cleared_not_both(capsys, monkeypatch):
    with patch.object(db, "engine_from_url") as engine:
        both = _cli(capsys, monkeypatch, *_argv("set-notify-number", "alice", "--clear"))
        argv = [part for part in _argv("set-notify-number") if part not in ("--number", NUMBER)]
        neither = _cli(capsys, monkeypatch, *argv)

    assert both[0] == neither[0] == cli.USAGE_ERROR
    engine.assert_not_called()


# --- reading the temporary password


def test_the_password_is_typed_twice_without_echo_and_kept_as_typed(monkeypatch):
    monkeypatch.setattr(sys, "stdin", Terminal())

    with patch.object(cli.getpass, "getpass", side_effect=[PASSWORD, PASSWORD]) as prompt:
        assert cli.read_new_password() == PASSWORD

    assert [call.args for call in prompt.call_args_list] == [
        ("temporary password: ",),
        ("temporary password, again: ",),
    ]


def test_standard_input_that_is_not_a_terminal_is_refused_without_a_prompt(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{PASSWORD}\n{PASSWORD}\n"))

    with patch.object(cli.getpass, "getpass") as prompt, pytest.raises(cli.Failure, match="not a terminal"):
        cli.read_new_password()

    prompt.assert_not_called()


@pytest.mark.parametrize(
    ("typed", "says"),
    [
        ([PASSWORD, PASSWORD.strip()], "differ"),
        ([PASSWORD, NEW_PASSWORD], "differ"),
        (EOFError, "ended"),
        ([PASSWORD, EOFError()], "ended"),
        (KeyboardInterrupt, "interrupted"),
        ([PASSWORD, KeyboardInterrupt()], "interrupted"),
    ],
)
def test_two_passwords_that_differ_or_input_that_stops_are_refused(monkeypatch, typed, says):
    monkeypatch.setattr(sys, "stdin", Terminal())

    with patch.object(cli.getpass, "getpass", side_effect=typed), pytest.raises(cli.Failure, match=says) as refused:
        cli.read_new_password()

    assert "nothing was written" in str(refused.value)
    for secret in SECRETS:
        assert secret not in str(refused.value)


# --- against the migrated database


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated, with an active tenant and a closed one."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    _insert(mysql_url, "tenant", tenant_row(SLUG))
    _insert(mysql_url, "tenant", tenant_row(CLOSED_SLUG, status="closed"))
    yield mysql_url


@dataclass
class Ran:
    code: int
    out: str
    err: str
    prompts: int


@pytest.fixture
def run(capsys, monkeypatch):
    """A command run with `typed` as what getpass returns; every output is kept, to show none carries a secret."""
    outputs: list[str] = []

    def run(*argv, typed=(), stdin=None):
        with patch.object(cli.getpass, "getpass", side_effect=list(typed)) as prompt:
            code, out, err = _cli(capsys, monkeypatch, *argv, stdin=stdin)
        outputs.extend([out, err])
        return Ran(code, out, err, prompt.call_count)

    yield run
    for text in outputs:
        for secret in (*SECRETS, DIGEST_MARK):
            assert secret not in text
        assert "Traceback" not in text


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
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


def _alice(url) -> int:
    """An account written straight in, in the active tenant."""
    [tenant] = _rows(url, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))
    return _insert(url, "workbench_account", account_row(tenant["id"], "alice"))


def _account(url, username) -> dict:
    [row] = _rows(url, "SELECT * FROM workbench_account WHERE username = %s", (username,))
    return row


def _done(ran: Ran, says: str, username: str) -> None:
    assert (ran.code, ran.err) == (cli.OK, ""), ran.err
    assert ran.out.startswith(says), ran.out
    assert f"workbench account {username!r} (id " in ran.out


@pytest.mark.integration
def test_the_seven_commands_change_what_they_say(migrated, run):
    # Given in capitals, stored and reported lowercased.
    ran = run(*_argv("create", "Alice"), typed=[PASSWORD, PASSWORD])
    _done(ran, "created", "alice")
    assert ran.prompts == 2
    alice = _account(migrated, "alice")
    assert f"(id {alice['id']})" in ran.out
    assert (alice["role"], alice["presence"], alice["platform_staff"], alice["expires_at"]) == ("agent", "away", 0, None)
    # Exactly as typed: the surrounding spaces are part of it.
    assert auth.verify_password(PASSWORD, alice["password_hash"])
    assert not auth.verify_password(PASSWORD.strip(), alice["password_hash"])

    # The last --role given is the one argparse keeps.
    _done(run(*_argv("create", "boss", "--role", "supervisor"), typed=[PASSWORD, PASSWORD]), "created", "boss")
    assert _account(migrated, "boss")["role"] == "supervisor"
    _done(
        run(*_argv("create", "acuven.ops", "--platform-staff", "--expires-in-days", "7"), typed=[PASSWORD, PASSWORD]),
        "created", "acuven.ops",
    )

    ran = run(*_argv("reset-password"), typed=[NEW_PASSWORD, NEW_PASSWORD])
    _done(ran, "temporary password set", "alice")
    assert auth.verify_password(NEW_PASSWORD, _account(migrated, "alice")["password_hash"])

    _done(run(*_argv("disable")), "disabled", "alice")
    assert _account(migrated, "alice")["disabled_at"] is not None
    # The same again changes nothing, says so and exits 0.
    _done(run(*_argv("disable")), "nothing changed", "alice")
    _done(run(*_argv("enable")), "enabled", "alice")
    _done(run(*_argv("enable")), "nothing changed", "alice")
    assert _account(migrated, "alice")["disabled_at"] is None

    _done(run(*_argv("set-role")), "role supervisor", "alice")
    _done(run(*_argv("set-role")), "nothing changed", "alice")
    ran = run(*_argv("set-notify-number"))
    _done(ran, "notify number set", "alice")
    assert DIGITS not in ran.out and NUMBER not in ran.out
    assert _account(migrated, "alice")["notify_number"] == DIGITS
    _done(run(*_argv("set-notify-number")), "nothing changed", "alice")
    argv = [part for part in _argv("set-notify-number") if part not in ("--number", NUMBER)]
    _done(run(*argv, "--clear"), "notify number cleared", "alice")
    assert _account(migrated, "alice")["notify_number"] is None

    expires_at = _account(migrated, "acuven.ops")["expires_at"]
    _done(run(*_argv("set-expiry", "acuven.ops", "--expires-in-days", "14")), "expiry 14 days from now", "acuven.ops")
    assert _account(migrated, "acuven.ops")["expires_at"] > expires_at

    records = _rows(migrated, "SELECT * FROM config_change ORDER BY id")
    assert [row["action"] for row in records] == [
        "workbench_account.create",
        "workbench_account.create",
        "workbench_account.create",
        "workbench_account.reset_password",
        "workbench_account.disable",
        "workbench_account.enable",
        "workbench_account.set_role",
        "workbench_account.set_notify_number",
        "workbench_account.set_notify_number",
        "workbench_account.set_expiry",
    ]
    for row in records:
        assert row["actor"] == ACTOR
        changes = json.loads(row["changes"])
        # The reason as given, surrounding whitespace and all.
        assert changes["reason"] == REASON
        assert DIGITS not in row["changes"] and DIGEST_MARK not in row["changes"]


@pytest.mark.integration
def test_a_missing_tenant_actor_or_reason_changes_nothing(migrated, run):
    _alice(migrated)
    before = _snapshot(migrated)

    for name in SPECIFIC:
        for flag in REQUIRED:
            ran = run(*_argv(name, leave_out=flag), typed=[PASSWORD, PASSWORD])
            assert ran.code == cli.USAGE_ERROR, (name, flag)
            assert flag in ran.err and ran.prompts == 0

    assert _snapshot(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (_argv("create", "a b"), "username"),
        (_argv("create", "ab"), "username"),
        (_argv("create", "alice"), "already has an account 'alice'"),
        (_argv("create", "ALICE"), "already has an account 'alice'"),
        ([*_argv("create", "carol")[:4], "--tenant", "nobody", *_argv("create", "carol")[4:]], "no tenant"),
        ([*_argv("create", "carol")[:4], "--tenant", CLOSED_SLUG, *_argv("create", "carol")[4:]], "closed"),
        (_argv("create", "carol")[:-1] + ["admin"], "role"),
        (_argv("create", "carol", "--platform-staff", "--expires-in-days", "31"), "expiry"),
        (_argv("reset-password", "carol"), "has no account 'carol'"),
        ([*_argv("reset-password")[:4], "--tenant", "nobody", *_argv("reset-password")[4:]], "no tenant"),
        ([*_argv("reset-password")[:2], "--tenant", SLUG, "--actor", " ", *_argv("reset-password")[6:]], "actor"),
        ([*_argv("reset-password")[:6], "--reason", " ", *_argv("reset-password")[8:]], "reason"),
    ],
)
def test_what_is_wrong_without_the_password_is_refused_before_it_is_asked_for(migrated, run, argv, says):
    _alice(migrated)
    before = _snapshot(migrated)

    ran = run(*argv, typed=[PASSWORD, PASSWORD])

    assert ran.code == cli.FAILED
    assert says in ran.err and ran.out == ""
    assert ran.prompts == 0
    assert _snapshot(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize("name", ["create", "reset-password"])
@pytest.mark.parametrize(
    ("typed", "piped", "says"),
    [
        ([PASSWORD, NEW_PASSWORD], None, "differ"),
        ([PASSWORD, PASSWORD.strip()], None, "differ"),
        ([EOFError()], None, "ended"),
        ([PASSWORD, EOFError()], None, "ended"),
        ([KeyboardInterrupt()], None, "interrupted"),
        ([PASSWORD, KeyboardInterrupt()], None, "interrupted"),
        ([PASSWORD, PASSWORD], f"{PASSWORD}\n{PASSWORD}\n", "not a terminal"),
        ([SHORT_PASSWORD, SHORT_PASSWORD], None, "at least"),
    ],
)
def test_a_password_not_typed_twice_alike_at_a_terminal_writes_nothing(migrated, run, name, typed, piped, says):
    _alice(migrated)
    username = "carol" if name == "create" else "alice"
    before = _snapshot(migrated)

    ran = run(*_argv(name, username), typed=typed, stdin=None if piped is None else io.StringIO(piped))

    assert ran.code == cli.FAILED
    assert says in ran.err and ran.out == ""
    if piped is not None:
        assert ran.prompts == 0
    assert _snapshot(migrated) == before


def test_the_last_supervisors_refusal_says_why_and_no_other_does():
    last = accounts.AccountRefused(accounts.LAST_SUPERVISOR, "the account 'boss' is the last enabled supervisor")
    other = accounts.AccountRefused(accounts.NOT_SUPERVISOR, "the account 'alice' is not a supervisor's")

    assert cli._refusal(last) == f"{last}: {cli.LAST_SUPERVISOR_HINT}"
    assert "Acuven staff" in cli.LAST_SUPERVISOR_HINT and cli.NOTHING_WRITTEN in cli.LAST_SUPERVISOR_HINT
    # Both ways out: assignment switched off where it assigns, the CRM link off where it is linked.
    assert "switch assignment off" in cli.LAST_SUPERVISOR_HINT and "the CRM link off" in cli.LAST_SUPERVISOR_HINT
    assert cli._refusal(other) == str(other)
    assert cli._refusal(cli.Failure("no")) == "no"


def _assigning_channel(url) -> None:
    """A channel of the active tenant that assigns conversations."""
    [tenant] = _rows(url, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))
    app = _insert(url, "meta_app", meta_app_row())
    _insert(url, "channel", channel_row(tenant["id"], app, "111", assignment_enabled=1))


@pytest.mark.integration
@pytest.mark.parametrize(
    "argv",
    [_argv("disable", "boss"), [*_argv("set-role", "boss")[:-1], "agent"]],
    ids=["disable", "set-role-agent"],
)
def test_the_last_supervisor_is_refused_on_standard_error_with_why(migrated, run, argv):
    [tenant] = _rows(migrated, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))
    _insert(migrated, "workbench_account", account_row(tenant["id"], "boss", role="supervisor"))
    _assigning_channel(migrated)
    before = _snapshot(migrated)

    ran = run(*argv)

    assert ran.code == cli.FAILED
    assert ran.out == ""
    assert "'boss' is the last enabled supervisor" in ran.err
    assert cli.LAST_SUPERVISOR_HINT in ran.err
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_supervisor_with_another_beside_them_is_disabled(migrated, run):
    [tenant] = _rows(migrated, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))
    _insert(migrated, "workbench_account", account_row(tenant["id"], "boss", role="supervisor"))
    _insert(migrated, "workbench_account", account_row(tenant["id"], "deputy", role="supervisor"))
    _assigning_channel(migrated)

    _done(run(*_argv("disable", "boss")), "disabled", "boss")
    assert _account(migrated, "boss")["disabled_at"] is not None


@pytest.mark.integration
@pytest.mark.parametrize("name", ["create", "reset-password"])
def test_a_password_in_the_environment_is_not_taken(migrated, run, monkeypatch, name):
    _alice(migrated)
    for variable in ("PASSWORD", "TEMP_PASSWORD", "TEMPORARY_PASSWORD", "WORKBENCH_PASSWORD"):
        monkeypatch.setenv(variable, NEW_PASSWORD)
    before = _snapshot(migrated)

    piped = run(*_argv(name, "carol" if name == "create" else "alice"), stdin=io.StringIO(""))
    ended = run(*_argv(name, "carol" if name == "create" else "alice"), typed=[EOFError()])

    assert piped.code == ended.code == cli.FAILED
    assert _snapshot(migrated) == before
