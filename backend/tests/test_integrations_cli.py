"""The `integration` operator commands (CHAT-TASK-189), without a database.

DESIGN_INTEGRATION.md 3.1 and 15.10. Each command is one operation of
app.integrations.service, so the operations are stood in for here and only what
the command does around them is looked at: its arguments and help, that a key
is shown only at a terminal and only once committed, what a check prints, and
that what a business system wrote is transcribed. The engine is a stand-in that
says when it commits. The flow against a database is test_integrations_cli_db.py's.
"""
import inspect
import io
import sys
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app.integrations import service as integrations
from app.tenancy import cli, db, service

ACTOR = "kelvin"
SLUG = "acuven"
PUBLIC_ID = "ig_" + "0123456789abcdef01234567"
# Stands in for a key generate_key made; no output but the one that shows it may carry it.
SECRET = "example-generated-key-not-a-real-one-0123456789"
URL = "mysql://ops:demo-password@db:3306/acuven_chatbot"
COMMITTED = "<committed>"
CONNECTION = object()
MOMENT = datetime(2026, 12, 6, 12, 0, 0)

COMMANDS = {command.name: command for command in cli.COMMANDS if command.group == cli.INTEGRATION}
KEY_ARGS = ("--actor", ACTOR, "--slug", SLUG, "--kind", "shop", "--direction", "outbound")


class Terminal(io.StringIO):
    def isatty(self):
        return True


def _cli(capsys, monkeypatch, *argv, terminal=False):
    """`main` run in-process: its exit code, standard output and standard error; output to a terminal or not."""
    capsys.readouterr()
    with monkeypatch.context() as patched:
        patched.setattr(sys, "stdin", io.StringIO(""))
        out = Terminal()
        if terminal:
            patched.setattr(sys, "stdout", out)
        code = cli.main(list(argv))
    captured = capsys.readouterr()
    return code, out.getvalue() if terminal else captured.out, captured.err


class FakeEngine:
    """Stands in for the Engine: a transaction prints COMMITTED when it commits, or fails to."""

    def __init__(self, fail_commit=False):
        self.fail_commit = fail_commit
        self.began = 0

    @contextmanager
    def begin(self):
        self.began += 1
        yield CONNECTION
        if self.fail_commit:
            # As the driver's would, it quotes what it was given.
            raise sa.exc.OperationalError("COMMIT", None, Exception(f"lost connection with {SECRET}"))
        print(COMMITTED)

    def dispose(self):
        pass


@pytest.fixture
def engine(monkeypatch):
    """The environment set, the instance check passed, and db.engine_from_url giving a FakeEngine."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    made = FakeEngine()
    with patch.object(db, "engine_from_url", return_value=made), patch.object(cli, "_check_instance"):
        yield made


def _generated(direction="outbound", status="current", version=1):
    return integrations.GeneratedKey(7, PUBLIC_ID, direction, version, status, SECRET)


# --- the commands and their help


def test_the_integration_commands_are_15_10s():
    assert set(COMMANDS) == {
        "create", "update", "set-status", "generate-key", "switch-key", "revoke-key", "check", "list"
    }


def test_every_write_of_the_integration_service_is_exactly_one_command():
    operations = {
        function
        for name, function in inspect.getmembers(integrations, inspect.isfunction)
        if function.__module__ == integrations.__name__
        and not name.startswith("_")
        and {"connection", "actor"} <= set(inspect.signature(function).parameters)
    }
    commands = [
        command.operation
        for command in cli.COMMANDS
        if command.operation is not None and command.operation.__module__ == integrations.__name__
    ]

    assert operations == {
        integrations.create_integration, integrations.update_integration, integrations.set_integration_status,
        integrations.generate_key, integrations.switch_key, integrations.revoke_key,
    }
    assert len(commands) == len(set(commands))
    assert set(commands) == operations
    assert {COMMANDS[name].operation for name in ("check", "list")} == {None}


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("create", ["--actor", "--slug", "--kind", "--name", "--base-url", "--tenant-ref"]),
        ("update", ["--actor", "--slug", "--kind", "--name", "--base-url", "--tenant-ref", "--same-system"]),
        ("set-status", ["--actor", "--slug", "--kind", "--status"]),
        ("generate-key", ["--actor", "--slug", "--kind", "--direction"]),
        ("switch-key", ["--actor", "--slug", "--kind", "--direction"]),
        ("revoke-key", ["--actor", "--slug", "--kind", "--direction", "--key-version"]),
        ("check", ["--slug", "--kind"]),
        ("list", ["--slug"]),
    ],
)
def test_each_commands_help_names_its_arguments(capsys, monkeypatch, name, arguments):
    code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, name, "--help")

    assert code == cli.OK
    assert "usage:" in out
    for argument in arguments:
        assert argument in out
    if name in ("check", "list"):
        assert "--actor" not in out


def test_the_group_help_lists_its_commands(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "--help")

    assert code == cli.OK
    for name in COMMANDS:
        assert name in out


def test_the_help_says_what_same_system_is_for_and_when_not_to_give_it(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "update", "--help")
    said = " ".join(out.split())

    assert "same business system" in said and "member numbers" in said
    assert "Never for another system" in said and "new tenant" in said


def test_the_generate_key_help_says_it_is_shown_once_at_a_terminal(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--help")
    said = " ".join(out.split())

    assert "shown once, at a terminal" in said and "not a terminal is refused" in said


# --- showing a key


def test_a_key_is_not_generated_when_standard_output_is_not_a_terminal(capsys, monkeypatch):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)

    with patch.object(db, "engine_from_url") as engine, patch.object(cli, "_check_instance") as instance, \
            patch.object(integrations, "generate_key") as generate, \
            patch.object(integrations.secrets, "token_urlsafe") as token:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "generate-key", *KEY_ARGS)

    assert code == cli.FAILED
    assert "not a terminal" in err and "nothing was generated" in err
    assert out == "" and "Traceback" not in err
    engine.assert_not_called()
    instance.assert_not_called()
    generate.assert_not_called()
    token.assert_not_called()


def test_the_terminal_is_asked_before_chatbot_env(capsys, monkeypatch):
    monkeypatch.delenv("CHATBOT_ENV", raising=False)

    code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "generate-key", *KEY_ARGS)

    assert code == cli.FAILED
    assert "not a terminal" in err and "CHATBOT_ENV" not in err


@pytest.mark.parametrize(
    ("direction", "status", "says"),
    [
        ("outbound", "current", "the key Chatbot signs its requests with"),
        ("outbound", "next", "switch-key"),
        ("inbound", "current", "revoke-key --direction inbound"),
    ],
)
def test_at_a_terminal_a_key_is_shown_once_after_the_commit(capsys, monkeypatch, engine, direction, status, says):
    args = ("--actor", ACTOR, "--slug", SLUG, "--kind", "shop", "--direction", direction)
    with patch.object(integrations, "generate_key", return_value=_generated(direction, status, 2)) as generate:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "generate-key", *args, terminal=True)

    assert (code, err) == (cli.OK, "")
    generate.assert_called_once_with(CONNECTION, actor=ACTOR, slug=SLUG, kind="shop", direction=direction)
    lines = out.splitlines()
    assert lines[0] == COMMITTED
    assert out.count(SECRET) == 1 and lines.index(SECRET) > 0
    assert f"public id {PUBLIC_ID}, {direction} key version 2:" in lines
    assert any("shown this once only" in line for line in lines)
    assert says in out


def test_a_commit_that_fails_shows_no_key(capsys, monkeypatch, engine):
    engine.fail_commit = True

    with patch.object(integrations, "generate_key", return_value=_generated()):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "generate-key", *KEY_ARGS, terminal=True)

    assert code == cli.FAILED
    assert out == ""
    assert "OperationalError" in err and "its message is not shown" in err
    assert SECRET not in err and "lost connection" not in err and "Traceback" not in err


def test_an_unexpected_error_is_named_by_its_type_alone(capsys, monkeypatch, engine):
    leaky = RuntimeError(f"failed while holding {SECRET} for {URL}")

    with patch.object(integrations, "generate_key", side_effect=leaky):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "generate-key", *KEY_ARGS, terminal=True)

    assert code == cli.FAILED
    assert "RuntimeError" in err
    assert SECRET not in err and SECRET not in out and "demo-password" not in err and "Traceback" not in err


def test_a_key_that_cannot_be_opened_is_said_without_a_traceback(capsys, monkeypatch, engine):
    unreadable = integrations.KeyUnreadable(f"the outbound key 1 of the integration {PUBLIC_ID} cannot be opened")
    view = _view()

    with patch.object(integrations, "list_integrations", return_value=[view]), \
            patch.object(integrations, "fetch_manifest", side_effect=unreadable):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "check", "--slug", SLUG, "--kind", "shop")

    assert code == cli.FAILED
    assert "cannot be opened" in err and "Traceback" not in err


# --- refusals


def test_a_new_address_refused_for_want_of_same_system_says_which_argument_and_when_not(capsys, monkeypatch, engine):
    refused = integrations.SameSystemUnsaid(
        "members have written through the shop integration of the tenant 'acuven': say that it is still the "
        "same system with the same member numbers (same_system)"
    )

    with patch.object(integrations, "update_integration", side_effect=refused):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, "--slug", SLUG, "--kind", "shop",
            "--base-url", "https://new-shop.example.com",
        )

    assert code == cli.FAILED
    assert "run the command again with --same-system" in err
    assert "never give --same-system for another system" in err and "new tenant" in err
    assert "nothing was written" in err


def test_another_refusal_of_update_gets_no_same_system_hint(capsys, monkeypatch, engine):
    with patch.object(integrations, "update_integration", side_effect=service.Refused("disable it first")):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, "--slug", SLUG, "--kind", "shop",
            "--base-url", "https://new-shop.example.com",
        )

    assert code == cli.FAILED
    assert "disable it first" in err and "--same-system" not in err


def test_update_hands_its_arguments_on(capsys, monkeypatch, engine):
    with patch.object(integrations, "update_integration", return_value=service.Outcome(7, True)) as update:
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, "--slug", SLUG, "--kind", "shop",
            "--tenant-ref", "tenant-pear", "--same-system",
        )

    assert (code, err) == (cli.OK, "")
    update.assert_called_once_with(
        CONNECTION, actor=ACTOR, slug=SLUG, kind="shop", name=None, base_url=None, tenant_ref="tenant-pear",
        same_system=True,
    )
    assert "changed the shop integration of tenant 'acuven' (id 7)" in out
    assert "fetch the manifest again" in out


# --- checking


def _view(kind="shop", keys=()):
    return integrations.IntegrationView(
        id=7, public_id=PUBLIC_ID, kind=kind, name="Example shop", base_url="https://shop.example.com",
        tenant_ref="tenant-apple", status="disabled", manifest_at=None, checked_at=None, check_error=None,
        created_at=MOMENT, updated_at=MOMENT, keys=tuple(keys),
    )


def _checked(**overrides):
    values = {
        "integration_id": 7, "public_id": PUBLIC_ID, "ok": True, "error_code": None, "where": None,
        "capabilities": 3, "added": ("shop_order_status", "shop_track"), "removed": ("shop_old",),
        "suspended": ("shop_refund",), "discarded": False,
    }
    return integrations.Checked(**{**values, **overrides})


def _check(capsys, monkeypatch, checked, views=None):
    with patch.object(integrations, "list_integrations", return_value=[_view()] if views is None else views) as found, \
            patch.object(integrations, "fetch_manifest", return_value=checked) as fetch:
        result = _cli(capsys, monkeypatch, cli.INTEGRATION, "check", "--slug", SLUG, "--kind", "shop")
    return result, found, fetch


def test_a_check_finds_the_integration_in_a_short_transaction_and_fetches_it(capsys, monkeypatch, engine):
    (code, out, err), found, fetch = _check(capsys, monkeypatch, _checked())

    assert (code, err) == (cli.OK, "")
    found.assert_called_once_with(CONNECTION, SLUG)
    fetch.assert_called_once_with(engine, 7)
    lines = out.splitlines()
    # The lookup's transaction is committed before the fetch, which opens its own.
    assert lines[0] == COMMITTED
    assert lines[1:] == [
        f"checked the shop integration of tenant 'acuven' (id 7, public id {PUBLIC_ID}): the manifest was fetched "
        "and stored",
        "capabilities: 3",
        "added since the last good manifest: shop_order_status, shop_track",
        "removed since the last good manifest: shop_old",
        "suspended, looser than when they were opened, until opened again: shop_refund",
    ]


def test_a_check_with_nothing_added_removed_or_suspended_says_none(capsys, monkeypatch, engine):
    (code, out, err), _, _ = _check(capsys, monkeypatch, _checked(added=(), removed=(), suspended=()))

    assert code == cli.OK
    assert "added since the last good manifest: (none)" in out
    assert "removed since the last good manifest: (none)" in out
    assert "suspended, looser than when they were opened, until opened again: (none)" in out


@pytest.mark.parametrize(
    ("error_code", "where", "says"),
    [
        ("manifest_kind", "system.kind", "where: system.kind"),
        ("manifest_too_large", "", "where: the manifest as a whole"),
        ("unsure", None, None),
    ],
)
def test_a_failed_check_says_its_error_code_and_where_and_exits_1(capsys, monkeypatch, engine, error_code, where, says):
    failed = _checked(ok=False, error_code=error_code, where=where, capabilities=None, added=None, removed=None,
                      suspended=())
    (code, out, err), _, _ = _check(capsys, monkeypatch, failed)

    assert code == cli.FAILED
    assert f"the manifest check of the shop integration of tenant 'acuven' (id 7, public id {PUBLIC_ID}) failed: " \
           f"{error_code}" in out
    if says is None:
        assert "where:" not in out
    else:
        assert says in out
    assert "the last good manifest is kept" in out
    assert "capabilities:" not in out


def test_a_check_dropped_for_a_new_address_exits_1(capsys, monkeypatch, engine):
    dropped = _checked(ok=False, capabilities=None, added=None, removed=None, suspended=(), discarded=True)
    (code, out, err), _, _ = _check(capsys, monkeypatch, dropped)

    assert code == cli.FAILED
    assert "the result was dropped and nothing written" in out


def test_a_check_of_a_kind_the_tenant_has_not_is_refused_before_fetching(capsys, monkeypatch, engine):
    (code, out, err), _, fetch = _check(capsys, monkeypatch, _checked(), views=[_view(kind="crm")])

    assert code == cli.FAILED
    assert "the tenant 'acuven' has no shop integration" in err
    fetch.assert_not_called()


def test_a_check_of_a_kind_out_of_form_is_the_services_refusal(capsys, monkeypatch, engine):
    with patch.object(integrations, "list_integrations") as found:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "check", "--slug", SLUG, "--kind", "my_shop")

    assert code == cli.FAILED
    assert "kind" in err
    found.assert_not_called()


# --- what a business system wrote


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("shop_order_status", "shop_order_status"),
        ("订单 状态", "订单 状态"),
        ("\x1b[31mred\x1b[0m", "\\u001b[31mred\\u001b[0m"),
        ("one\ntwo\r\nthree\tfour", "one\\u000atwo\\u000d\\u000athree\\u0009four"),
        ("\x00\x7f\x9b", "\\u0000\\u007f\\u009b"),
        ("a​b‮c﻿d e", "a\\u200bb\\u202ec\\ufeffd\\u2028e"),
        ("no break", "no\\u00a0break"),
        ("ㅤᅟ⠀", "\\u3164\\u115f\\u2800"),
        ("tag\U000e0041", "tag\\udb40\\udc41"),
        ("lone\ud800", "lone\\ud800"),
        ("\\u001b as written", "\\u001b as written"),
    ],
)
def test_what_a_business_system_wrote_is_transcribed(text, shown):
    assert cli.transcribed(text) == shown


def test_a_checks_names_and_place_are_printed_transcribed(capsys, monkeypatch, engine):
    (code, out, err), _, _ = _check(
        capsys, monkeypatch, _checked(added=("shop_\x1b]0;owned\x07",), removed=("shop_a\nforged line",),
                                      suspended=("shop_‮b",)),
    )

    assert "\x1b" not in out and "\x07" not in out and "‮" not in out
    assert "added since the last good manifest: shop_\\u001b]0;owned\\u0007" in out
    assert "removed since the last good manifest: shop_a\\u000aforged line" in out
    assert not any(line.startswith("forged line") for line in out.splitlines())
    assert "suspended, looser than when they were opened, until opened again: shop_\\u202eb" in out

    failed = _checked(ok=False, error_code="manifest_input_schema", where="capabilities[0].input_schema.\x1b[2J",
                      capabilities=None, added=None, removed=None, suspended=())
    (code, out, err), _, _ = _check(capsys, monkeypatch, failed)
    assert "where: capabilities[0].input_schema.\\u001b[2J" in out and "\x1b" not in out


# --- listing


def test_the_list_shows_each_keys_direction_version_and_status_only(capsys, monkeypatch, engine):
    keys = [integrations.KeyView("inbound", 1, "previous"), integrations.KeyView("inbound", 2, "current"),
            integrations.KeyView("outbound", 1, "current")]
    with patch.object(integrations, "list_integrations", return_value=[_view(keys=keys)]) as found:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "list", "--slug", SLUG)

    assert (code, err) == (cli.OK, "")
    found.assert_called_once_with(CONNECTION, SLUG)
    assert f"shop  id=7  public_id={PUBLIC_ID}  name='Example shop'  status=disabled" in out
    assert "base_url=https://shop.example.com  tenant_ref=tenant-apple" in out
    assert "manifest_at=(none)  checked_at=(never)  check_error=(none)" in out
    assert "keys: inbound 1 previous, inbound 2 current, outbound 1 current" in out


def test_a_tenant_without_integrations_says_so(capsys, monkeypatch, engine):
    with patch.object(integrations, "list_integrations", return_value=[]):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "list", "--slug", SLUG)

    assert code == cli.OK
    assert "the tenant 'acuven' has no integration" in out
