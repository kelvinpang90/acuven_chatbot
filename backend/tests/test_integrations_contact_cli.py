"""The `contact` operator commands (CHAT-TASK-239): parsing, what is refused before the database, and the flow.

DESIGN_CONTACT_FORM.md 7 and 12.11. What needs no database -- the usage, what
`find` reads from standard input, the reason and the invocation ids -- are unit
tests, the engine replaced so that reaching it fails the test. The flow is
marked integration and runs `main` in-process against the migrated database,
with test_integrations_contact_admin_db.py's two tenants.
"""
import io
import logging
import sys
from unittest.mock import patch

import pytest

from app.integrations import contact_admin
from app.tenancy import cli, db
from tests.test_integrations_contact_admin_db import (
    ACTOR,
    CHEN,
    NOW,
    OTHER_SLUG,
    REASON,
    SENT,
    SLUG,
    SUMMARY,
    TAN,
    _cards,
    _contacts,
    _records,
    hand_over,
    invocation,
    world,  # noqa: F401 -- the fixture
)
from tests.test_tenancy_vault import NEW, keys

CONTACT_COMMANDS = [command for command in cli.COMMANDS if command.group == cli.CONTACT]
# Whatever the operator looks for: never in an argument, an output, an error or a log line.
LOOKED_FOR = ("012-345 6789", "0123456789", "123456789", "tan.demo@example.com")


def _cli(capsys, monkeypatch, *argv, stdin=""):
    """`main` run in-process: its exit code, standard output and standard error."""
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def _carries_nothing_looked_for(*texts: str) -> None:
    for text in texts:
        for looked_for in LOOKED_FOR:
            assert looked_for not in text


# --- the usage


def test_the_contact_group_has_find_show_and_delete_and_only_the_two_that_record_take_an_actor():
    assert cli.CONTACT in cli.GROUPS
    assert [command.name for command in CONTACT_COMMANDS] == ["find", "show", "delete"]
    assert {command.name: command.operation for command in CONTACT_COMMANDS} == {
        "find": None,
        "show": contact_admin.show,
        "delete": contact_admin.delete,
    }
    assert all(command.before is not None for command in CONTACT_COMMANDS)
    assert not any(command.own_transactions or command.shows_secret for command in CONTACT_COMMANDS)


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (["contact", "find", "--help"], ["standard input", "exactly one key", "at most 50"]),
        (["contact", "show", "--help"], ["--reason", "recorded and committed before"]),
        (["contact", "delete", "--help"], ["--delete", "merchant's to delete", "23 hours"]),
    ],
)
def test_each_commands_help_says_what_it_needs(capsys, monkeypatch, argv, says):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    said = " ".join(out.split())
    for words in says:
        assert words in said


@pytest.mark.parametrize(
    "argv",
    [
        ["contact", "find", "--slug", SLUG, "--phone", "0123456789"],
        ["contact", "find", "--slug", SLUG, "--email", "tan.demo@example.com"],
        ["contact", "find", "--actor", ACTOR, "--slug", SLUG],
        ["contact", "show", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", invocation(1)],
        ["contact", "delete", "--actor", ACTOR, "--slug", SLUG],
        ["contact", "delete", "--slug", SLUG, "--invocation-id", invocation(1)],
    ],
)
def test_what_to_find_is_no_argument_and_the_required_ones_are(capsys, monkeypatch, argv):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()


# --- refused before the database


@pytest.mark.parametrize(
    "stdin",
    [
        "",
        "\n",
        "012-345 6789\n",
        '{"phone": "012-345 6789", "email": "tan.demo@example.com"}\n',
        "{}\n",
        '{"phone": "012-345 6789"\n',
        '{"telephone": "012-345 6789"}\n',
        '{"phone": "6591234567"}\n',
        '{"email": "tan.demo at example.com"}\n',
    ],
)
def test_find_refuses_a_line_that_is_not_one_key_before_the_database_and_never_quotes_it(
    capsys, monkeypatch, stdin
):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, "contact", "find", "--slug", SLUG, stdin=stdin)

    assert code == cli.FAILED
    assert "error:" in err and "Traceback" not in err and out == ""
    engine.assert_not_called()
    _carries_nothing_looked_for(out, err)
    assert "6591234567" not in err and "tan.demo at" not in err


@pytest.mark.parametrize(
    ("reason", "says"),
    [
        ("ab", "3 to"),
        ("asked by tan.demo@example.com", "@"),
        ("call 012-345 6789", "digits"),
        ("first\nsecond", "one line"),
    ],
)
def test_show_and_delete_refuse_a_reason_that_could_carry_a_phone_or_email_before_the_database(
    capsys, monkeypatch, reason, says
):
    for argv in (
        ["contact", "show", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", invocation(1), "--reason", reason],
        ["contact", "delete", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", invocation(1), "--delete",
         "--reason", reason],
    ):
        with patch.object(db, "engine_from_url") as engine:
            code, out, err = _cli(capsys, monkeypatch, *argv)

        assert code == cli.FAILED and says in err and out == ""
        engine.assert_not_called()
        _carries_nothing_looked_for(err)


@pytest.mark.parametrize(
    ("more", "says"),
    [
        (["--delete"], "reason is required"),
        (["--delete", "--reason", " "], "reason is required"),
        ([arg for number in range(50) for arg in ("--invocation-id", invocation(number + 2))], "at most 50"),
    ],
)
def test_delete_without_a_reason_or_with_too_many_is_refused_before_the_database(capsys, monkeypatch, more, says):
    argv = ["contact", "delete", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", invocation(1), *more]

    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.FAILED and says in err
    engine.assert_not_called()


# --- against the migrated database


@pytest.mark.integration
def test_find_by_phone_prints_them_partly_hidden_and_never_what_was_looked_for(world, capsys, monkeypatch, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG, logger="app")
    found = hand_over(world, CHEN, 1, ref="CALL-0123456789")
    hand_over(world, CHEN, 2, where=world.other)
    hand_over(world, TAN, 3)

    with keys(NEW):
        code, out, err = _cli(capsys, monkeypatch, "contact", "find", "--slug", SLUG, stdin='{"phone": "012-345 6789"}\n')

    assert (code, err) == (cli.OK, "")
    lines = out.splitlines()
    assert lines[0] == f"contacts handed over of tenant {SLUG!r} found by phone: 1"
    assert lines[1].startswith(f"  {found}  sent {SENT}  crm_enquiry  ref not listed")
    assert "phone +60 12 *** 6789" in lines[1] and "name 陈小明" in lines[1] and "50450 Kuala Lumpur MY-14" in lines[1]
    assert "0 of the tenant's handed over cannot be read, so were not compared" in out
    assert invocation(2) not in out and invocation(3) not in out
    _carries_nothing_looked_for(out, err, caplog.text)
    assert "+60123456789" not in out and "12 Jalan Demo" not in out and "CALL-0123456789" not in out
    assert _records(world) == []


@pytest.mark.integration
def test_find_of_another_tenants_invocation_id_finds_nothing_and_says_no_more(world, capsys, monkeypatch):  # noqa: F811
    hand_over(world, CHEN, 1, where=world.other)

    with keys(NEW):
        code, out, err = _cli(
            capsys, monkeypatch, "contact", "find", "--slug", SLUG, stdin=f'{{"invocation_id": "{invocation(1)}"}}'
        )

    assert code == cli.OK
    assert out.splitlines()[0] == f"no contact handed over of tenant {SLUG!r} is found by invocation_id"
    assert OTHER_SLUG not in out and "crm_enquiry" not in out


@pytest.mark.integration
def test_show_records_first_then_prints_everything(world, capsys, monkeypatch):  # noqa: F811
    shown = hand_over(world, CHEN, 1, ref="ENQ-2027-0001")

    with keys(NEW), patch.object(cli, "_now", return_value=NOW):
        code, out, err = _cli(
            capsys, monkeypatch, "contact", "show", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", shown,
            "--reason", REASON,
        )

    assert (code, err) == (cli.OK, "")
    for full in ("phone +60123456789", "name 陈小明", "line1 12 Jalan Demo", "line2 Taman Contoh", "ref ENQ-2027-0001"):
        assert full in out
    [record] = _records(world)
    assert (record["actor"], record["action"], record["changes"]) == (
        ACTOR, "action_contact.show", {"invocation_id": shown, "reason": REASON},
    )


@pytest.mark.integration
def test_show_that_cannot_be_recorded_prints_nothing(world, capsys, monkeypatch):  # noqa: F811
    shown = hand_over(world, CHEN, 1)
    original = contact_admin._record

    def unrecordable(connection, **values):
        # A target the column cannot hold: the database refuses the row.
        original(connection, **{**values, "row_id": -1})

    with keys(NEW), patch.object(contact_admin, "_record", side_effect=unrecordable):
        code, out, err = _cli(
            capsys, monkeypatch, "contact", "show", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", shown,
            "--reason", REASON,
        )

    assert code == cli.FAILED and out == ""
    assert "+60123456789" not in err and "陈小明" not in err
    assert _records(world) == []


@pytest.mark.integration
def test_show_of_another_tenants_says_what_it_says_of_none(world, capsys, monkeypatch):  # noqa: F811
    hand_over(world, CHEN, 1, where=world.other)
    argv = ["contact", "show", "--actor", ACTOR, "--slug", SLUG, "--reason", REASON, "--invocation-id"]

    with keys(NEW):
        theirs = _cli(capsys, monkeypatch, *argv, invocation(1))
        none = _cli(capsys, monkeypatch, *argv, invocation(9))

    assert theirs[0] == none[0] == cli.FAILED
    assert theirs[2].replace(invocation(1), "ID") == none[2].replace(invocation(9), "ID")
    assert theirs[1] == "" and _records(world) == []


@pytest.mark.integration
def test_delete_lists_first_then_with_delete_deletes_and_says_the_merchant_deletes_theirs(world, capsys, monkeypatch):  # noqa: F811
    first = hand_over(world, CHEN, 1)
    second = hand_over(world, TAN, 2, card=None)
    argv = ["contact", "delete", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", first, "--invocation-id", second]

    with keys(NEW), patch.object(cli, "_now", return_value=NOW):
        listed = _cli(capsys, monkeypatch, *argv)
        assert _contacts(world) == [first, second] and _records(world) == []
        deleted = _cli(capsys, monkeypatch, *argv, "--delete", "--reason", REASON)

    code, out, err = listed
    assert (code, err) == (cli.OK, "")
    assert "nothing was deleted" in out and "card done; can be deleted now" in out and "card gone" in out
    assert "merchant's to delete" in out
    assert "+60123456789" not in out and "Tan.Demo@Example.com" not in out
    code, out, err = deleted
    assert (code, err) == (cli.OK, "")
    assert out.splitlines()[0] == (
        f"deleted 2 contacts handed over of tenant {SLUG!r}, and emptied the summary and result text of 1 of their "
        "cards; each recorded in config_change"
    )
    assert "merchant's to delete" in out
    assert _contacts(world) == []
    assert _cards(world)[first]["summary"] == ""
    assert [record["changes"] for record in _records(world)] == [
        {"invocation_id": first, "reason": REASON}, {"invocation_id": second, "reason": REASON},
    ]


@pytest.mark.integration
def test_delete_of_one_that_may_still_be_sent_exits_1_saying_when_and_deletes_none(world, capsys, monkeypatch):  # noqa: F811
    held = hand_over(world, CHEN, 1, card="unknown", sent=NOW)
    free = hand_over(world, TAN, 2)

    with keys(NEW), patch.object(cli, "_now", return_value=NOW):
        code, out, err = _cli(
            capsys, monkeypatch, "contact", "delete", "--actor", ACTOR, "--slug", SLUG, "--invocation-id", held,
            "--invocation-id", free, "--delete", "--reason", REASON,
        )

    assert code == cli.FAILED and out == ""
    assert "nothing was deleted" in err and f"cannot be deleted before {NOW.replace(hour=11, day=3)}" in err
    assert _contacts(world) == [held, free] and _records(world) == []
    assert _cards(world)[free]["summary"] == SUMMARY
