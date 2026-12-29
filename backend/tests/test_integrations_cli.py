"""The `integration` operator commands (CHAT-TASK-189), without a database.

DESIGN_INTEGRATION.md 3.1 and 15.10. What the commands are and which service
operation each one is, their help, the refusal of generate-key when standard
output is not a terminal, that its key is printed once and only after the
commit, what check prints, the hint for --same-system, and `transcribed`. The
engine is a stand-in and the service's operations are patched, so nothing here
touches a database; the whole flow against one is test_integrations_cli_db.py's.
The key is plainly an example.
"""
import inspect
import io
import sys
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

from app.integrations import service as integrations
from app.tenancy import cli, db, service

ACTOR = "kelvin"
SLUG = "acuven"
PUBLIC_ID = "ig_" + "0a" * 12
SECRET = "example-key-not-a-real-one-0123456789abcdef"
URL = "mysql://ops:demo-password@db:3306/acuven_chatbot"
WHERE = ("--slug", SLUG, "--kind", "shop")
MOMENT = datetime(2026, 12, 6, 12, 0, 0)

INTEGRATION_COMMANDS = [command for command in cli.COMMANDS if command.group == cli.INTEGRATION]


def _cli(capsys, monkeypatch, *argv):
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture
def engine(monkeypatch):
    """A stand-in engine, the instance check passed: what a command runs on, without a database."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    made = MagicMock(name="engine")
    with patch.object(db, "engine_from_url", return_value=made), patch.object(cli, "_check_instance"):
        yield made


@pytest.fixture
def terminal():
    with patch.object(cli, "_stdout_is_terminal", return_value=True):
        yield


def _generated(**overrides) -> integrations.GeneratedKey:
    values = dict(
        integration_id=7, public_id=PUBLIC_ID, direction="outbound", key_version=2, status="next",
        secret=SECRET, alongside=1,
    )
    return integrations.GeneratedKey(**{**values, **overrides})


def _checked(**overrides) -> integrations.Checked:
    values = dict(
        integration_id=7, public_id=PUBLIC_ID, ok=True, error_code=None, where=None, capabilities=3,
        added=("shop_order_status",), removed=("shop_old_thing",), suspended=(), discarded=False,
    )
    return integrations.Checked(**{**values, **overrides})


def _view(**overrides) -> integrations.IntegrationView:
    values = dict(
        id=7, public_id=PUBLIC_ID, kind="shop", name="Example shop", base_url="https://shop.example.com",
        tenant_ref="tenant-apple", status="disabled", manifest_at=None, checked_at=None, check_error=None,
        created_at=MOMENT, updated_at=MOMENT,
        keys=(
            integrations.KeyView("outbound", 1, "revoked"),
            integrations.KeyView("outbound", 2, "current"),
            integrations.KeyView("inbound", 1, "current"),
        ),
    )
    return integrations.IntegrationView(**{**values, **overrides})


# --- what the commands are


def test_the_integration_commands_are_15_10s():
    assert {command.name for command in INTEGRATION_COMMANDS} == {
        "create", "update", "set-status", "generate-key", "switch-key", "revoke-key", "check", "list",
    }
    assert cli.INTEGRATION in cli.GROUPS


def test_every_write_of_the_integration_service_is_exactly_one_command():
    operations = {
        function
        for name, function in inspect.getmembers(integrations, inspect.isfunction)
        if function.__module__ == integrations.__name__
        and not name.startswith("_")
        and {"connection", "actor"} <= set(inspect.signature(function).parameters)
    }
    commands = [
        command.operation for command in cli.COMMANDS
        if command.operation is not None and command.operation.__module__ == integrations.__name__
    ]

    assert len(operations) == 6
    assert len(commands) == len(set(commands))
    assert set(commands) == operations
    assert all(command.group == cli.INTEGRATION for command in cli.COMMANDS if command.operation in operations)


def test_check_and_list_change_nothing_of_the_operators_and_take_no_actor(capsys, monkeypatch):
    for name in ("check", "list"):
        [command] = [command for command in INTEGRATION_COMMANDS if command.name == name]
        assert command.operation is None
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, name, "--actor", ACTOR, *WHERE)
        assert code == cli.USAGE_ERROR


def test_only_generate_key_shows_a_secret():
    assert [(command.group, command.name) for command in cli.COMMANDS if command.shows_secret] == [
        (cli.INTEGRATION, "generate-key")
    ]


@pytest.mark.parametrize("name", [command.name for command in INTEGRATION_COMMANDS] + [None])
def test_the_integration_help_prints_the_usage(capsys, monkeypatch, name):
    argv = [cli.INTEGRATION] + ([name] if name else []) + ["--help"]
    with patch.object(db, "engine_from_url") as made:
        code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "usage:" in out
    made.assert_not_called()


def _help(capsys, monkeypatch, name) -> str:
    code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, name, "--help")
    assert code == cli.OK
    return " ".join(out.split())


def test_the_generate_key_help_says_only_at_a_terminal_and_shown_once(capsys, monkeypatch):
    said = _help(capsys, monkeypatch, "generate-key")

    assert "only at a terminal" in said
    assert "Refused unless standard output is a terminal, before the database is connected to" in said
    assert "public id" in said and "version" in said and cli.KEY_SHOWN_ONCE in said
    assert "--direction" in said and "--slug" in said and "--kind" in said


def test_the_update_help_says_when_same_system_is_given_and_when_never(capsys, monkeypatch):
    said = _help(capsys, monkeypatch, "update")

    assert "--same-system" in said
    assert "once members have written through it" in said
    assert "Never give it for another system" in said and "connect that one under a new tenant" in said


def test_the_check_help_says_it_exits_1_on_a_failure(capsys, monkeypatch):
    said = _help(capsys, monkeypatch, "check")

    assert "exits 1 when it failed" in said and "error code" in said


@pytest.mark.parametrize(
    "argv",
    [
        ["create", "--actor", ACTOR, *WHERE, "--name", "Example shop", "--base-url", "https://shop.example.com"],
        ["update", "--actor", ACTOR, "--slug", SLUG],
        ["set-status", "--actor", ACTOR, *WHERE],
        ["generate-key", "--actor", ACTOR, *WHERE],
        ["switch-key", "--actor", ACTOR, *WHERE],
        ["revoke-key", "--actor", ACTOR, *WHERE, "--direction", "inbound"],
        ["revoke-key", "--actor", ACTOR, *WHERE, "--direction", "inbound", "--key-version", "one"],
        ["check", "--slug", SLUG],
        ["list"],
    ],
)
def test_an_integration_command_without_its_arguments_is_a_usage_error(capsys, monkeypatch, argv):
    with patch.object(db, "engine_from_url") as made:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, *argv)

    assert code == cli.USAGE_ERROR
    made.assert_not_called()


def test_a_key_is_never_an_argument(capsys, monkeypatch):
    code, out, err = _cli(
        capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE,
        "--direction", "outbound", "--secret", SECRET,
    )

    assert code == cli.USAGE_ERROR


# --- the arguments handed on


@pytest.mark.parametrize(
    ("argv", "operation", "expected"),
    [
        (
            ["create", *WHERE, "--name", "Example shop", "--base-url", "https://shop.example.com",
             "--tenant-ref", "tenant-apple"],
            "create_integration",
            {"slug": SLUG, "kind": "shop", "name": "Example shop", "base_url": "https://shop.example.com",
             "tenant_ref": "tenant-apple"},
        ),
        (
            ["update", *WHERE, "--name", "New name"],
            "update_integration",
            {"slug": SLUG, "kind": "shop", "name": "New name", "base_url": None, "tenant_ref": None,
             "same_system": False},
        ),
        (
            ["update", *WHERE, "--base-url", "https://new.example.com", "--same-system"],
            "update_integration",
            {"slug": SLUG, "kind": "shop", "name": None, "base_url": "https://new.example.com", "tenant_ref": None,
             "same_system": True},
        ),
        (["set-status", *WHERE, "--status", "active"], "set_integration_status",
         {"slug": SLUG, "kind": "shop", "status": "active"}),
        (["switch-key", *WHERE, "--direction", "outbound"], "switch_key",
         {"slug": SLUG, "kind": "shop", "direction": "outbound"}),
        (["revoke-key", *WHERE, "--direction", "inbound", "--key-version", "3"], "revoke_key",
         {"slug": SLUG, "kind": "shop", "direction": "inbound", "key_version": 3}),
    ],
)
def test_each_write_hands_its_arguments_on_as_given(capsys, monkeypatch, engine, argv, operation, expected):
    returned = integrations.Created(7, PUBLIC_ID) if operation == "create_integration" else service.Outcome(7, True)
    with patch.object(integrations, operation, return_value=returned) as called:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, argv[0], "--actor", ACTOR, *argv[1:])

    assert (code, err) == (cli.OK, ""), err
    connection = engine.begin.return_value.__enter__.return_value
    called.assert_called_once_with(connection, actor=ACTOR, **expected)
    assert "recorded in config_change" in out


def test_create_says_the_public_id_and_what_comes_next(capsys, monkeypatch, engine):
    with patch.object(integrations, "create_integration", return_value=integrations.Created(7, PUBLIC_ID)):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "create", "--actor", ACTOR, *WHERE, "--name", "Example shop",
            "--base-url", "https://shop.example.com", "--tenant-ref", "tenant-apple",
        )

    assert code == cli.OK
    assert f"public id {PUBLIC_ID}" in out and "(id 7)" in out
    assert "is disabled" in out and "generate-key" in out and "integration check" in out and "--status active" in out


def test_a_moved_address_says_to_check_again(capsys, monkeypatch, engine):
    with patch.object(integrations, "update_integration", return_value=service.Outcome(7, True)):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *WHERE,
            "--base-url", "https://new.example.com",
        )
        assert code == cli.OK
        assert "the last check is cleared" in out and "integration check" in out

        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *WHERE, "--name", "N")
        assert code == cli.OK
        assert "last check" not in out

    with patch.object(integrations, "update_integration", return_value=service.Outcome(7, False)):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *WHERE,
            "--base-url", "https://shop.example.com",
        )
    assert code == cli.OK
    assert out.startswith("nothing changed") and "last check" not in out


# --- the same system (15.7)


def test_an_address_refused_for_not_saying_the_same_system_says_which_argument_and_when_not(
    capsys, monkeypatch, engine
):
    refused = integrations.SameSystemUnsaid("members have written through the shop integration (same_system)")
    with patch.object(integrations, "update_integration", side_effect=refused):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *WHERE,
            "--base-url", "https://new.example.com",
        )

    assert code == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert "add --same-system and run the command again" in said
    assert "do not add it when it is another system or its member numbers were made anew" in said
    assert "connect that one under a new tenant instead" in said


def test_another_refusal_of_update_gets_no_same_system_hint(capsys, monkeypatch, engine):
    refused = service.Refused("the shop integration of the tenant 'acuven' is active: disable it first")
    with patch.object(integrations, "update_integration", side_effect=refused):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *WHERE,
            "--base-url", "https://new.example.com",
        )

    assert code == cli.FAILED
    assert "disable it first" in err and "--same-system" not in err


# --- generate-key: only at a terminal, shown once, after the commit


def test_generate_key_is_refused_before_the_database_when_standard_output_is_not_a_terminal(capsys, monkeypatch):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    with patch.object(db, "engine_from_url") as made, patch.object(integrations, "generate_key") as generate, \
            patch.object(cli, "_check_instance") as checked:
        # capsys's standard output is not a terminal, as a pipe or a file is not.
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", "outbound",
        )

    assert code == cli.FAILED and out == ""
    assert "standard output is not a terminal" in err and "nothing was done" in err
    made.assert_not_called()
    checked.assert_not_called()
    generate.assert_not_called()


def test_generate_key_is_refused_for_not_a_terminal_even_before_the_environment_is_checked(capsys, monkeypatch):
    monkeypatch.delenv("CHATBOT_ENV", raising=False)
    monkeypatch.delenv("MYSQL_URL", raising=False)

    code, out, err = _cli(
        capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", "inbound",
    )

    assert code == cli.FAILED
    assert "not a terminal" in err and "CHATBOT_ENV" not in err


def test_the_other_commands_do_not_ask_for_a_terminal(capsys, monkeypatch, engine):
    with patch.object(integrations, "list_integrations", return_value=[]):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "list", "--slug", SLUG)

    assert (code, err) == (cli.OK, "")
    assert "has no integrations" in out


def _recording(monkeypatch, engine) -> list:
    """What happened in order: the commit, and each line printed."""
    events: list = []
    engine.begin.return_value.__exit__.side_effect = lambda *exc: events.append("committed") and False
    real = print

    def printed(*values, **options):
        events.append(("printed", " ".join(str(value) for value in values)))
        real(*values, **options)

    monkeypatch.setattr(cli, "print", printed, raising=False)
    return events


def test_at_a_terminal_the_key_is_printed_once_after_the_commit_with_its_public_id_and_version(
    capsys, monkeypatch, engine, terminal
):
    events = _recording(monkeypatch, engine)
    with patch.object(integrations, "generate_key", return_value=_generated()) as generate:
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", "outbound",
        )

    assert (code, err) == (cli.OK, ""), err
    generate.assert_called_once_with(
        engine.begin.return_value.__enter__.return_value, actor=ACTOR, slug=SLUG, kind="shop", direction="outbound"
    )
    assert out.count(SECRET) == 1
    assert f"public id {PUBLIC_ID}" in out and "key version 2" in out and cli.KEY_SHOWN_ONCE in out
    assert "next one" in out and "switch-key" in out and "current key 1" in out
    assert events[0] == "committed"
    assert ("printed", SECRET) in events


@pytest.mark.parametrize(
    ("generated", "says"),
    [
        ({"direction": "inbound", "status": "current", "alongside": 4, "key_version": 5},
         "revoke-key --actor ACTOR --slug acuven --kind shop --direction inbound --key-version 4"),
        ({"direction": "inbound", "status": "current", "alongside": None, "key_version": 1},
         "put it in the business system's configuration"),
        ({"direction": "outbound", "status": "current", "alongside": None, "key_version": 1},
         "put it in the business system's configuration"),
    ],
)
def test_the_next_step_follows_how_the_key_fits_in(capsys, monkeypatch, engine, terminal, generated, says):
    with patch.object(integrations, "generate_key", return_value=_generated(**generated)):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE,
            "--direction", generated["direction"],
        )

    assert code == cli.OK
    assert says in out and out.count(SECRET) == 1
    assert "switch-key" not in out


def test_a_commit_that_fails_prints_no_key_and_only_the_errors_type(capsys, monkeypatch, engine, terminal):
    engine.begin.return_value.__exit__.side_effect = RuntimeError(f"commit failed while holding {SECRET}")
    with patch.object(integrations, "generate_key", return_value=_generated()):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", "outbound",
        )

    assert code == cli.FAILED and out == ""
    assert "RuntimeError" in err
    assert SECRET not in err and "commit failed" not in err and "Traceback" not in err


def test_an_unexpected_error_of_an_integration_command_is_named_by_its_type_alone(capsys, monkeypatch, engine):
    leaky = ValueError(f"(1062, \"Duplicate entry 'tenant-apple'\") with {URL}")
    with patch.object(integrations, "create_integration", side_effect=leaky):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "create", "--actor", ACTOR, *WHERE, "--name", "Example shop",
            "--base-url", "https://shop.example.com", "--tenant-ref", "tenant-apple",
        )

    assert code == cli.FAILED and out == ""
    assert "ValueError" in err
    assert "tenant-apple" not in err and "demo-password" not in err and "Duplicate" not in err


def test_a_refused_key_says_why_and_shows_no_key(capsys, monkeypatch, engine, terminal):
    refused = service.Refused("the shop integration of the tenant 'acuven' has a next outbound key already")
    with patch.object(integrations, "generate_key", side_effect=refused):
        code, out, err = _cli(
            capsys, monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", "outbound",
        )

    assert code == cli.FAILED and out == ""
    assert "has a next outbound key already" in err


def test_a_key_that_cannot_be_opened_is_said_by_the_services_message(capsys, monkeypatch, engine):
    unreadable = integrations.KeyUnreadable(
        f"the outbound key 1 of the integration {PUBLIC_ID} cannot be opened (InvalidTag): check the configured keys"
    )
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", side_effect=unreadable):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "check", *WHERE)

    assert code == cli.FAILED
    assert "cannot be opened" in err and "check the configured keys" in err


def test_the_repr_of_a_generated_key_and_of_its_command_show_no_key():
    assert SECRET not in repr(_generated())
    assert SECRET not in repr(cli.build_parser().format_help())


# --- check


def _check(capsys, monkeypatch, checked, views=None):
    with patch.object(integrations, "list_integrations", return_value=[_view()] if views is None else views), \
            patch.object(integrations, "fetch_manifest", return_value=checked) as fetch:
        result = _cli(capsys, monkeypatch, cli.INTEGRATION, "check", *WHERE)
    return result, fetch


def test_a_check_that_stored_the_manifest_says_how_many_what_came_and_went_and_what_stopped(
    capsys, monkeypatch, engine
):
    (code, out, err), fetch = _check(
        capsys, monkeypatch, _checked(suspended=("shop_request_refund", "shop_cancel_order"))
    )

    assert (code, err) == (cli.OK, ""), err
    fetch.assert_called_once_with(engine, 7)
    assert "3 capabilities" in out and PUBLIC_ID in out
    assert "added since the last good manifest: shop_order_status" in out
    assert "removed since the last good manifest: shop_old_thing" in out
    assert "suspended for being looser than when they were opened: shop_request_refund, shop_cancel_order" in out
    assert "stays off until it is looked at and opened again" in out


def test_a_check_with_nothing_added_removed_or_stopped_says_none(capsys, monkeypatch, engine):
    (code, out, err), _ = _check(capsys, monkeypatch, _checked(added=(), removed=(), suspended=()))

    assert code == cli.OK
    assert out.count("(none)") == 3 and "stays off" not in out


@pytest.mark.parametrize(
    ("error_code", "where", "says"),
    [
        ("manifest_input_schema", "capabilities[3].input_schema",
         "failed: manifest_input_schema at capabilities[3].input_schema"),
        ("manifest_not_json", "", "failed: manifest_not_json"),
        ("not_sent", None, "did not reach the business system"),
        ("signature_refused", None, "refused our signature"),
        ("no_manifest", None, "answered 404"),
        ("unsure", None, "not one the contract allows"),
    ],
)
def test_a_failed_check_says_its_error_code_and_where_and_exits_1(capsys, monkeypatch, engine, error_code, where, says):
    (code, out, err), _ = _check(
        capsys, monkeypatch,
        _checked(ok=False, error_code=error_code, where=where, capabilities=None, added=None, removed=None),
    )

    assert code == cli.FAILED
    assert f"failed: {error_code}" in out and says in out
    assert "the last good manifest is kept" in out
    assert "capabilities" not in out.replace("capabilities[3]", "")


def test_a_check_dropped_for_a_moved_address_exits_1(capsys, monkeypatch, engine):
    (code, out, err), _ = _check(
        capsys, monkeypatch,
        _checked(ok=False, capabilities=None, added=None, removed=None, discarded=True),
    )

    assert code == cli.FAILED
    assert "the result is dropped and nothing was written" in out


def test_a_check_of_a_kind_the_tenant_has_not_is_not_found(capsys, monkeypatch, engine):
    (code, out, err), fetch = _check(capsys, monkeypatch, _checked(), views=[_view(kind="crm")])

    assert code == cli.FAILED
    assert "has no shop integration" in err
    fetch.assert_not_called()


def test_a_check_with_no_outbound_key_is_refused(capsys, monkeypatch, engine):
    refused = service.Refused("the integration with the id 7 has no current outbound key to sign the request with")
    with patch.object(integrations, "list_integrations", return_value=[_view()]), \
            patch.object(integrations, "fetch_manifest", side_effect=refused):
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "check", *WHERE)

    assert code == cli.FAILED
    assert "no current outbound key" in err


def test_what_the_business_system_wrote_is_printed_transcribed(capsys, monkeypatch, engine):
    hostile = "shop_x\x1b[2J\x1b]0;owned\x07\nfake line‮"
    (code, out, err), _ = _check(capsys, monkeypatch, _checked(added=(hostile,), removed=(), suspended=()))

    assert code == cli.OK
    assert "\x1b" not in out and "\x07" not in out and "‮" not in out
    assert "shop_x\\u001b[2J\\u001b]0;owned\\u0007\\u000afake line\\u202e" in out
    assert "\nfake line" not in out


# --- list


def test_list_shows_each_keys_version_and_status_and_never_a_key(capsys, monkeypatch, engine):
    views = [_view(), _view(id=8, kind="crm", keys=(), check_error="no_manifest", checked_at=MOMENT)]
    with patch.object(integrations, "list_integrations", return_value=views) as listed:
        code, out, err = _cli(capsys, monkeypatch, cli.INTEGRATION, "list", "--slug", SLUG)

    assert (code, err) == (cli.OK, "")
    listed.assert_called_once_with(engine.begin.return_value.__enter__.return_value, SLUG)
    assert "keys: outbound 1 revoked, 2 current; inbound 1 current" in out
    assert "keys: outbound (none); inbound (none)" in out
    assert f"public_id={PUBLIC_ID}" in out and "check_error=no_manifest" in out
    assert "base_url=https://shop.example.com  tenant_ref=tenant-apple" in out


# --- transcribed (15.10)


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("订单状态 Order status", "订单状态 Order status"),
        ("line one\nline two\r\n", "line one\\u000aline two\\u000d\\u000a"),
        ("tab\there", "tab\\u0009here"),
        ("\x1b[31mred\x1b[0m", "\\u001b[31mred\\u001b[0m"),
        ("bell\x07 and del\x7f and c1\x9b", "bell\\u0007 and del\\u007f and c1\\u009b"),
        ("a​b‍c﻿d", "a\\u200bb\\u200dc\\ufeffd"),
        ("right‮to left⁦", "right\\u202eto left\\u2066"),
        ("line para ", "line\\u2028para\\u2029"),
        ("no break　wide", "no\\u00a0break\\u3000wide"),
        ("fillerㅤᅟ and cgj͏", "filler\\u3164\\u115f and cgj\\u034f"),
        ("tag\U000e0041 private", "tag\\U000e0041 private\\ue000"),
        ("lone \ud800 surrogate", "lone \\ud800 surrogate"),
        ("typed \\u001b not one", "typed \\\\u001b not one"),
        ("", ""),
    ],
)
def test_control_line_end_and_invisible_characters_are_written_out(text, written):
    assert cli.transcribed(text) == written


def test_what_is_transcribed_has_nothing_left_that_a_terminal_acts_on():
    every = "".join(chr(point) for point in range(0, 0x3000) if not 0xD800 <= point <= 0xDFFF)

    written = cli.transcribed(every)

    assert all(char == " " or char.isprintable() for char in written)
    assert "\n" not in written and "\r" not in written and "\x1b" not in written
