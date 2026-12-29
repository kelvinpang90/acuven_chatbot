"""The integration commands (CHAT-TASK-189), without a database.

DESIGN_INTEGRATION.md 3.1 and 15.10. The commands are parsed and run
in-process through `main`; where a command would reach the database, the
engine is a stand-in whose transaction only notes that it committed, and the
operation of app.integrations.service is replaced, so each test says what the
command makes of what the operation gave back. The key is a plain example
value. The whole flow against a database is test_integrations_cli_db.py's.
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
SECRET = "example-key-orange-river-paper-window"
PUBLIC_ID = "ig_0123456789abcdef01234567"
NAMED = ("--slug", SLUG, "--kind", "shop")
GENERATE = ("integration", "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound")
CHECK = ("integration", "check", *NAMED)
# DESIGN_INTEGRATION.md 15.10, the integration row.
TABLE = {"create", "update", "set-status", "generate-key", "switch-key", "revoke-key", "check", "list"}
INTEGRATION_COMMANDS = [command for command in cli.COMMANDS if command.group == cli.INTEGRATION]


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Engine:
    """Stands in for the engine: each transaction notes, on leaving, whether it committed."""

    def __init__(self, commit_fails=False):
        self.commit_fails = commit_fails
        self.commits = 0
        # What standard output held when each transaction was committed.
        self.printed_at_commit: list[str] = []

    @contextmanager
    def begin(self):
        yield object()
        self.printed_at_commit.append(sys.stdout.getvalue())
        if self.commit_fails:
            raise sa.exc.OperationalError("COMMIT", {}, Exception(f"the server went away holding {SECRET}"))
        self.commits += 1

    def dispose(self):
        pass


def _run(monkeypatch, *argv, terminal=True, engine=None):
    """`main` in-process, standard output a terminal or not: its exit code, standard output and standard error."""
    out = Terminal() if terminal else io.StringIO()
    err = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", "mysql://ops:demo-password@db:3306/acuven_chatbot")
    with patch.object(db, "engine_from_url", return_value=engine or Engine()), patch.object(cli, "_check_instance"):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _generated(status="current", direction="outbound", version=1):
    return integrations.GeneratedKey(7, PUBLIC_ID, direction, version, status, SECRET)


def _checked(**overrides):
    values = {
        "integration_id": 7,
        "public_id": PUBLIC_ID,
        "ok": True,
        "error_code": None,
        "where": None,
        "capabilities": 3,
        "added": ("shop_order_status",),
        "removed": ("shop_old_thing",),
        "suspended": (),
        "discarded": False,
    }
    return integrations.Checked(**{**values, **overrides})


def _view(**overrides):
    values = {
        "id": 7,
        "public_id": PUBLIC_ID,
        "kind": "shop",
        "name": "Example shop",
        "base_url": "https://shop.example.com",
        "tenant_ref": "tenant-apple",
        "status": "disabled",
        "manifest_at": None,
        "checked_at": None,
        "check_error": None,
        "created_at": datetime(2026, 12, 6, 12, 0),
        "updated_at": datetime(2026, 12, 6, 12, 0),
        "keys": (integrations.KeyView("outbound", 1, "current"), integrations.KeyView("inbound", 1, "current")),
    }
    return integrations.IntegrationView(**{**values, **overrides})


# --- the commands


def test_every_operator_write_of_the_integration_service_is_exactly_one_command():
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

    assert len(commands) == len(set(commands))
    assert set(commands) == operations
    assert len(operations) == 6


def test_the_integration_commands_are_the_designs_row():
    assert {command.name for command in INTEGRATION_COMMANDS} == TABLE
    assert cli.INTEGRATION in cli.GROUPS
    writes = {command.name for command in INTEGRATION_COMMANDS if command.operation is not None}
    assert writes == TABLE - {"check", "list"}
    # Only the one that shows a key is held to a terminal.
    assert [command.name for command in cli.COMMANDS if command.shows_secret] == ["generate-key"]
    assert [command.name for command in INTEGRATION_COMMANDS if command.own_transactions] == ["check"]


@pytest.mark.parametrize("name", sorted(TABLE))
def test_each_integration_command_has_its_help(monkeypatch, name):
    code, out, err = _run(monkeypatch, "integration", name, "--help", terminal=False)

    assert code == cli.OK
    assert "usage:" in out and "--slug" in out
    said = " ".join(out.split())
    if name != "list":
        assert "--kind" in said


def test_the_helps_say_what_matters(monkeypatch):
    def said(*argv):
        return " ".join(_run(monkeypatch, *argv, "--help", terminal=False)[1].split())

    assert "shown once" in said("integration", "generate-key") and "terminal" in said("integration", "generate-key")
    assert "public id" in said("integration", "generate-key")
    update = said("integration", "update")
    assert "--same-system" in update and "new tenant" in update
    assert "exits 1" in said("integration", "check")
    assert "never a key" in said("integration", "list")
    assert "integration" in said("integration")


def test_a_command_without_its_arguments_is_a_usage_error(monkeypatch):
    for argv in (
        ("integration", "create", "--actor", ACTOR, *NAMED),
        ("integration", "revoke-key", "--actor", ACTOR, *NAMED, "--direction", "inbound"),
        ("integration", "generate-key", "--actor", ACTOR, *NAMED),
        ("integration", "check", "--slug", SLUG),
    ):
        with patch.object(integrations, "generate_key") as generate:
            code, out, err = _run(monkeypatch, *argv)

        assert code == cli.USAGE_ERROR
        generate.assert_not_called()


def test_switch_key_is_for_outbound_unless_told_otherwise():
    args = cli.build_parser().parse_args(["integration", "switch-key", "--actor", ACTOR, *NAMED])

    assert args.direction == integrations.OUTBOUND
    assert args.command.operation is integrations.switch_key


# --- generating a key


def test_a_key_is_not_generated_when_standard_output_is_not_a_terminal(monkeypatch):
    with patch.object(integrations, "generate_key") as generate, patch.object(db, "require_env") as env:
        code, out, err = _run(monkeypatch, *GENERATE, terminal=False)

    assert code == cli.FAILED
    assert "standard output is not a terminal" in err and "no key was generated" in err
    assert out == ""
    generate.assert_not_called()
    # Before the database: not even the instance is asked for.
    env.assert_not_called()


def test_the_terminal_is_asked_of_standard_output(monkeypatch):
    monkeypatch.setattr(sys, "stdout", Terminal())
    assert cli._stdout_is_a_terminal()

    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert not cli._stdout_is_a_terminal()


def test_a_key_is_shown_once_after_the_commit_with_its_public_id_and_version(monkeypatch):
    engine = Engine()
    with patch.object(integrations, "generate_key", return_value=_generated()) as generate:
        code, out, err = _run(monkeypatch, *GENERATE, engine=engine)

    assert (code, err) == (cli.OK, "")
    assert out.count(SECRET) == 1
    assert engine.commits == 1 and SECRET not in engine.printed_at_commit[0]
    assert f"public id {PUBLIC_ID}" in out and "key version 1" in out
    assert "shown this once only" in out and "recorded in config_change, without the key" in out
    generate.assert_called_once()
    assert generate.call_args.kwargs == {"actor": ACTOR, "slug": SLUG, "kind": "shop", "direction": "outbound"}


@pytest.mark.parametrize(
    ("key", "next_step"),
    [
        (_generated("next", version=2), "switch-key"),
        (_generated("current", direction="inbound", version=3), "revoke-key"),
        (_generated("current"), "we sign our requests with it"),
    ],
)
def test_after_a_key_the_next_step_is_said(monkeypatch, key, next_step):
    with patch.object(integrations, "generate_key", return_value=key):
        code, out, err = _run(monkeypatch, *GENERATE)

    assert code == cli.OK
    assert next_step in out
    assert f"{key.direction} key version {key.key_version}" in out


def test_a_commit_that_fails_shows_no_key(monkeypatch):
    with patch.object(integrations, "generate_key", return_value=_generated()):
        code, out, err = _run(monkeypatch, *GENERATE, engine=Engine(commit_fails=True))

    assert code == cli.FAILED
    assert SECRET not in out and SECRET not in err
    assert out == ""
    assert "OperationalError" in err and "Traceback" not in err


def test_an_unexpected_error_is_named_by_its_type_alone(monkeypatch):
    leaky = RuntimeError(f"the key {SECRET} of {PUBLIC_ID} could not be written")
    with patch.object(integrations, "generate_key", side_effect=leaky):
        code, out, err = _run(monkeypatch, *GENERATE)

    assert code == cli.FAILED
    assert "RuntimeError" in err
    assert SECRET not in err and SECRET not in out and "could not be written" not in err


def test_a_key_that_cannot_be_opened_is_said_by_this_modules_message(monkeypatch):
    unreadable = integrations.KeyUnreadable(f"the outbound key 1 of the integration {PUBLIC_ID} cannot be opened")
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", side_effect=unreadable):
        code, out, err = _run(monkeypatch, *CHECK)

    assert code == cli.FAILED
    assert "cannot be opened" in err and PUBLIC_ID in err


# --- checking the manifest


def test_a_check_that_came_says_the_count_and_what_changed(monkeypatch):
    checked = _checked(suspended=("shop_request_refund",))
    with patch.object(integrations, "list_integrations", return_value=[_view(kind="crm", id=6), _view()]), \
            patch.object(integrations, "fetch_manifest", return_value=checked) as fetch:
        code, out, err = _run(monkeypatch, *CHECK)

    assert (code, err) == (cli.OK, "")
    # The integration of the kind named, found in a short transaction of its own, then fetched with the engine.
    assert fetch.call_args.args[1] == 7
    assert isinstance(fetch.call_args.args[0], Engine)
    assert "3 capabilities" in out
    assert "added since the last good manifest: shop_order_status" in out
    assert "removed since the last good manifest: shop_old_thing" in out
    assert "suspended, looser than when they were opened: shop_request_refund" in out
    assert "stays off until it is opened again" in out


def test_a_check_with_nothing_changed_says_none(monkeypatch):
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", return_value=_checked(added=(), removed=())):
        code, out, err = _run(monkeypatch, *CHECK)

    assert code == cli.OK
    assert "added since the last good manifest: none" in out and "removed since the last good manifest: none" in out
    assert "suspended, looser than when they were opened: none" in out


@pytest.mark.parametrize(
    ("checked", "says"),
    [
        (_checked(ok=False, error_code="manifest_name", where="capabilities[2].name", capabilities=None,
                  added=None, removed=None), ["error manifest_name at capabilities[2].name", "15.3"]),
        (_checked(ok=False, error_code="manifest_json", where="", capabilities=None, added=None, removed=None),
         ["error manifest_json (the whole manifest)"]),
        (_checked(ok=False, error_code="signature_refused", capabilities=None, added=None, removed=None),
         ["error signature_refused", "refused our signature"]),
        (_checked(ok=False, error_code="no_manifest", capabilities=None, added=None, removed=None),
         ["error no_manifest", "404"]),
        (_checked(ok=False, error_code="not_sent", capabilities=None, added=None, removed=None),
         ["error not_sent", "not sent"]),
        (_checked(ok=False, error_code="unsure", capabilities=None, added=None, removed=None), ["error unsure"]),
        (_checked(ok=False, discarded=True, capabilities=None, added=None, removed=None),
         ["changed meanwhile", "nothing written"]),
    ],
    ids=["manifest-where", "manifest-whole", "signature", "404", "not-sent", "unsure", "discarded"],
)
def test_a_check_that_failed_says_its_code_and_place_and_exits_1(monkeypatch, checked, says):
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", return_value=checked):
        code, out, err = _run(monkeypatch, *CHECK)

    assert code == cli.FAILED
    for said in says:
        assert said in out
    assert "capabilities:" not in out and "added since" not in out


def test_a_check_of_a_kind_the_tenant_has_not_is_refused_without_fetching(monkeypatch):
    with patch.object(integrations, "list_integrations", return_value=[_view(kind="crm")]), \
            patch.object(integrations, "fetch_manifest") as fetch:
        code, out, err = _run(monkeypatch, *CHECK)

    assert code == cli.FAILED
    assert "has no shop integration" in err
    fetch.assert_not_called()


def test_what_the_business_system_wrote_is_printed_transcribed(monkeypatch):
    checked = _checked(
        ok=False, error_code="manifest_input_schema", where="capabilities[0].input_schema.properties.a\x1b[2Jb\nc",
        capabilities=None, added=None, removed=None,
    )
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", return_value=checked):
        code, out, err = _run(monkeypatch, *CHECK)

    assert "\x1b" not in out
    assert "properties.a\\u001b[2Jb\\u000ac" in out

    names = ("shop_a‮b", "shop_c​d")
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", return_value=_checked(added=names)):
        code, out, err = _run(monkeypatch, *CHECK)

    assert "shop_a\\u202eb, shop_c\\u200bd" in out
    assert "‮" not in out and "​" not in out


# --- listing and the other writes


def test_the_list_shows_each_key_without_a_secret_and_the_text_transcribed(monkeypatch):
    view = _view(name="Shop\x1b]0;owned\x07", check_error="no_manifest", checked_at=datetime(2026, 12, 6, 13, 0))
    with patch.object(integrations, "list_integrations", return_value=[view]) as listed:
        code, out, err = _run(monkeypatch, "integration", "list", "--slug", SLUG)

    assert (code, err) == (cli.OK, "")
    assert listed.call_args.args[1] == SLUG
    assert "keys: outbound 1 current, inbound 1 current" in out
    assert f"public_id={PUBLIC_ID}" in out and "check_error=no_manifest" in out and "manifest_at=never" in out
    assert 'name="Shop\\u001b]0;owned\\u0007"' in out and "\x1b" not in out and "\x07" not in out


def test_a_tenant_without_integrations_says_so(monkeypatch):
    with patch.object(integrations, "list_integrations", return_value=[]):
        code, out, err = _run(monkeypatch, "integration", "list", "--slug", SLUG)

    assert code == cli.OK and "has no integration" in out


def test_create_says_the_public_id_and_the_next_steps(monkeypatch):
    created = integrations.Created(7, PUBLIC_ID)
    argv = ("integration", "create", "--actor", ACTOR, *NAMED, "--name", "Example shop",
            "--base-url", "https://shop.example.com", "--tenant-ref", "tenant-apple")
    with patch.object(integrations, "create_integration", return_value=created) as create:
        code, out, err = _run(monkeypatch, *argv)

    assert (code, err) == (cli.OK, "")
    assert create.call_args.kwargs == {
        "actor": ACTOR, "slug": SLUG, "kind": "shop", "name": "Example shop",
        "base_url": "https://shop.example.com", "tenant_ref": "tenant-apple",
    }
    assert f"public id {PUBLIC_ID}" in out and "disabled" in out and "generate-key" in out


def test_an_update_refused_for_members_says_which_argument_and_when_not(monkeypatch):
    refused = integrations.NotSameSystem("members have written through the shop integration")
    argv = ("integration", "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new-shop.example.com")
    with patch.object(integrations, "update_integration", side_effect=refused) as update:
        code, out, err = _run(monkeypatch, *argv)

    assert code == cli.FAILED
    assert "--same-system" in err
    assert "never give --same-system for another system" in err and "new tenant" in err
    assert update.call_args.kwargs["same_system"] is False


def test_another_refusal_of_an_update_gets_no_same_system_hint(monkeypatch):
    refused = service.Refused("the shop integration of the tenant 'acuven' is active")
    argv = ("integration", "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new-shop.example.com")
    with patch.object(integrations, "update_integration", side_effect=refused):
        code, out, err = _run(monkeypatch, *argv)

    assert code == cli.FAILED
    assert "is active" in err and "--same-system" not in err


def test_an_update_hands_on_what_is_given_and_says_to_check_again(monkeypatch):
    argv = ("integration", "update", "--actor", ACTOR, *NAMED, "--tenant-ref", "tenant-pear", "--same-system")
    with patch.object(integrations, "update_integration", return_value=service.Outcome(7, True)) as update:
        code, out, err = _run(monkeypatch, *argv)

    assert code == cli.OK
    assert update.call_args.kwargs == {
        "actor": ACTOR, "slug": SLUG, "kind": "shop", "name": None, "base_url": None,
        "tenant_ref": "tenant-pear", "same_system": True,
    }
    assert "changed the shop integration" in out and "integration check" in out


def test_revoke_key_hands_on_the_version(monkeypatch):
    argv = ("integration", "revoke-key", "--actor", ACTOR, *NAMED, "--direction", "inbound", "--key-version", "2")
    with patch.object(integrations, "revoke_key", return_value=service.Outcome(7, False)) as revoke:
        code, out, err = _run(monkeypatch, *argv)

    assert code == cli.OK
    assert revoke.call_args.kwargs["key_version"] == 2
    assert "nothing changed" in out and "inbound key 2 revoked" in out


# --- transcribing what the other side wrote (15.10)


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("a\nb\rc\td", "a\\u000ab\\u000dc\\u0009d"),
        ("\x1b[31mred\x1b[0m", "\\u001b[31mred\\u001b[0m"),
        ("\x00\x07\x7f\x9b", "\\u0000\\u0007\\u007f\\u009b"),
        ("a​b‍c⁠d﻿", "a\\u200bb\\u200dc\\u2060d\\ufeff"),
        ("abc‮def⁦", "abc\\u202edef\\u2066"),
        ("a b　c d ", "a\\u00a0b\\u3000c\\u2028d\\u2029"),
        ("ㅤᅟ⠀️", "\\u3164\\u115f\\u2800\\ufe0f"),
        ("tag\U000e0041", "tag\\udb40\\udc41"),
        ("private", "private\\ue000"),
        ("lone\ud800", "lone\\ud800"),
        ("a\\u000ab", "a\\u005cu000ab"),
    ],
    ids=["newlines-tab", "escape", "c0-del-c1", "zero-width", "bidi", "spaces", "blank", "astral", "private",
         "surrogate", "backslash"],
)
def test_controls_and_invisible_characters_are_written_as_escapes(text, shown):
    assert cli.transcribed(text) == shown


def test_what_can_be_seen_is_left_as_it_is():
    text = "Order status 订单状态 Pesanan — “quoted” 👍 é (a, b) [c] {d} 100% $5"

    assert cli.transcribed(text) == text
    assert cli.transcribed("") == ""
