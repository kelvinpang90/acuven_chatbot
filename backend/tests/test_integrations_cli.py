"""The `integration` operator commands (CHAT-TASK-189), without a database.

DESIGN_INTEGRATION.md 3.1 and 15.10. Which commands there are and which
service operation each one is, the help, `generate-key`'s terminal and when it
prints, what `check` prints, the hint `update` gives, what `accept` reads and
prints (CHAT-TASK-206; the places, CHAT-TASK-213), its three steps replaced,
and `transcribed`. The
service is replaced where a command calls it, and the engine by one that only
records when it begins and commits; the flow against a database is
test_integrations_cli_db.py's. Keys and names are plainly examples. The
characters that are not seen are given by code point, so that none of them is
in this file itself.
"""
import inspect
import io
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

import pytest

from app.integrations import acceptance, acceptance_run, client, pack_service
from app.integrations import service as integrations
from app.tenancy import cli, db, service
from tests import fake_business_system as fake

ACTOR = "kelvin"
SLUG = "acuven"
PUBLIC_ID = "ig_" + "a" * 24
# Stands in for a key generated; no output but the one that shows it may carry it.
SECRET = "example-key-orange-river-paper-window"
URL = "mysql://ops:demo-password@db:3306/acuven_chatbot"
NAMED = ("--slug", SLUG, "--kind", "shop")

INTEGRATION_COMMANDS = [command for command in cli.COMMANDS if command.group == cli.INTEGRATION]


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Engine:
    """Stands in for the Engine: records each transaction begun and committed, and can fail the commit."""

    def __init__(self, fail_commit: Exception | None = None):
        self.events: list[str] = []
        self.fail_commit = fail_commit

    @contextmanager
    def begin(self):
        self.events.append("begin")
        yield object()
        if self.fail_commit is not None:
            raise self.fail_commit
        self.events.append("commit")

    def dispose(self):
        pass


class Watched(Terminal):
    """A terminal that notes, for each write, whether the engine had committed by then."""

    def __init__(self, engine: Engine):
        super().__init__()
        self.engine = engine
        self.before_commit = False

    def write(self, text):
        if "commit" not in self.engine.events:
            self.before_commit = True
        return super().write(text)


def _cli(monkeypatch, *argv, stdout=None):
    """`main` run in-process: its exit code, standard output and standard error."""
    out = Terminal() if stdout is None else stdout
    err = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _joined(*parts) -> str:
    """Text with each int given as the character of that code point."""
    return "".join(chr(part) if isinstance(part, int) else part for part in parts)


@pytest.fixture
def engine(monkeypatch):
    """The instance checked and the database reached only through an `Engine` stand-in."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    made = Engine()
    with patch.object(db, "engine_from_url", return_value=made), patch.object(cli, "_check_instance"):
        yield made


def _generated(direction="outbound", status="current", version=1):
    return integrations.GeneratedKey(7, PUBLIC_ID, direction, version, status, SECRET)


def _checked(**overrides):
    values = dict(
        integration_id=7, public_id=PUBLIC_ID, ok=True, error_code=None, where=None, capabilities=3,
        added=("shop_order_status",), removed=("shop_old",), suspended=("shop_request_refund",), discarded=False,
    )
    return integrations.Checked(**{**values, **overrides})


def _view(kind="shop", id=7):
    moment = datetime(2026, 12, 6, 12, 0, 0)
    return integrations.IntegrationView(
        id=id, public_id=PUBLIC_ID, kind=kind, name="Example shop", base_url="https://shop.example.com",
        tenant_ref="tenant-apple", status="disabled", manifest_at=None, checked_at=None, check_error=None,
        created_at=moment, updated_at=moment, keys=(),
    )


# --- the commands


def test_the_integration_commands_are_those_of_section_15_10():
    assert [command.name for command in INTEGRATION_COMMANDS] == [
        "create", "update", "set-status", "generate-key", "switch-key", "revoke-key", "check", "list",
        "set-packs", "set-restricted", "set-link-hosts", "packs", "accept",
    ]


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

    assert len(commands) == len(set(commands)) == 6
    assert set(commands) == operations
    assert all(command.group == cli.INTEGRATION for command in cli.COMMANDS if command.operation in operations)
    # Fetching the manifest writes no config_change of the operator's (15.7): it takes no --actor.
    check = next(command for command in INTEGRATION_COMMANDS if command.name == "check")
    assert check.operation is None and check.own_transactions


def test_every_write_of_the_pack_service_is_exactly_one_command():
    """CHAT-TASK-203's two writes, storing an acceptance run (CHAT-TASK-206), which `accept` is, and the link hosts
    (CHAT-TASK-211)."""
    operations = {
        function
        for name, function in inspect.getmembers(pack_service, inspect.isfunction)
        if function.__module__ == pack_service.__name__
        and not name.startswith("_")
        and {"connection", "actor"} <= set(inspect.signature(function).parameters)
    }
    commands = [
        command.operation for command in cli.COMMANDS
        if command.operation is not None and command.operation.__module__ == pack_service.__name__
    ]

    assert len(commands) == len(set(commands)) == 4
    assert set(commands) == operations
    assert all(command.group == cli.INTEGRATION for command in cli.COMMANDS if command.operation in operations)
    # The status is a read: it takes no --actor.
    packs = next(command for command in INTEGRATION_COMMANDS if command.name == "packs")
    assert packs.operation is None and not packs.own_transactions
    # No transaction is held while the business system is asked (13.6).
    accept = next(command for command in INTEGRATION_COMMANDS if command.name == "accept")
    assert accept.operation is pack_service.store_acceptance and accept.own_transactions


def test_only_the_two_generating_commands_show_a_secret():
    # web-channel generate-identity-key is CHAT-TASK-190's.
    assert [(command.group, command.name) for command in cli.COMMANDS if command.shows_secret] == [
        (cli.WEB_CHANNEL, "generate-identity-key"), (cli.INTEGRATION, "generate-key"),
    ]


@pytest.mark.parametrize("name", [command.name for command in INTEGRATION_COMMANDS])
def test_each_command_has_its_help(monkeypatch, name):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(monkeypatch, cli.INTEGRATION, name, "--help")

    assert code == cli.OK
    assert "usage:" in out and "--slug" in out
    engine.assert_not_called()


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("create", ["--kind", "--name", "--base-url", "--tenant-ref", "--actor"]),
        ("update", ["--same-system", "new tenant", "only while disabled"]),
        ("set-status", ["active or disabled"]),
        ("generate-key", ["outbound", "inbound", "terminal", "once"]),
        ("revoke-key", ["--key-version", "--direction"]),
        ("check", ["exits 1", "config_change"]),
        ("accept", ["--pack", "--actor", "standard input", "never an argument", "only previewed", "Exits 1"]),
    ],
)
def test_the_help_says_what_each_argument_is(monkeypatch, name, says):
    code, out, err = _cli(monkeypatch, cli.INTEGRATION, name, "--help")

    said = " ".join(out.split())
    for words in says:
        assert words in said


def test_the_group_lists_its_commands(monkeypatch):
    code, out, err = _cli(monkeypatch, cli.INTEGRATION, "--help")

    assert code == cli.OK
    for command in INTEGRATION_COMMANDS:
        assert command.name in out


def test_same_system_is_said_only_by_its_argument():
    parser = cli.build_parser()
    common = [cli.INTEGRATION, "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new.example.com"]

    assert parser.parse_args(common).same_system is False
    assert parser.parse_args([*common, "--same-system"]).same_system is True


# --- generate-key


def test_generating_a_key_without_a_terminal_is_refused_before_the_database(monkeypatch):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)

    with patch.object(db, "engine_from_url") as engine, \
            patch.object(integrations, "generate_key") as generate, \
            patch.object(integrations.secrets, "token_urlsafe") as token:
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound",
            stdout=io.StringIO(),
        )

    assert code == cli.FAILED
    assert "standard output is not a terminal" in err and "nothing was generated" in err
    assert out == ""
    engine.assert_not_called()
    generate.assert_not_called()
    token.assert_not_called()


def test_the_key_is_shown_once_after_the_commit_with_its_public_id_and_version(monkeypatch, engine):
    stdout = Watched(engine)

    with patch.object(integrations, "generate_key", return_value=_generated()) as generate:
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound",
            stdout=stdout,
        )

    assert (code, err) == (cli.OK, "")
    assert engine.events == ["begin", "commit"]
    assert not stdout.before_commit
    assert out.count(SECRET) == 1
    lines = out.splitlines()
    assert f"key: {SECRET}" in lines
    assert f"public id: {PUBLIC_ID}" in lines and "key version: 1" in lines
    assert "shown this once only" in out
    generate.assert_called_once()
    assert generate.call_args.kwargs == {"actor": ACTOR, "slug": SLUG, "kind": "shop", "direction": "outbound"}


@pytest.mark.parametrize(
    ("generated", "says"),
    [
        (_generated("outbound", "next", 2), "switch-key"),
        (_generated("inbound", "current", 2), "revoke-key"),
        (_generated("outbound", "current", 1), "signed with it from now"),
    ],
)
def test_the_key_shown_says_what_to_do_next(monkeypatch, engine, generated, says):
    with patch.object(integrations, "generate_key", return_value=generated):
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED,
            "--direction", generated.direction,
        )

    assert code == cli.OK
    assert says in out and f"key version: {generated.key_version}" in out


def test_a_commit_that_fails_shows_no_key(monkeypatch, engine):
    engine.fail_commit = RuntimeError(f"(2013, 'Lost connection') while sending {SECRET}")

    with patch.object(integrations, "generate_key", return_value=_generated()):
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound",
        )

    assert code == cli.FAILED
    assert SECRET not in out and SECRET not in err
    assert out == ""
    assert "RuntimeError" in err and "Lost connection" not in err and "Traceback" not in err


def test_an_unexpected_error_is_named_by_its_type_alone(monkeypatch, engine):
    with patch.object(integrations, "generate_key", side_effect=ValueError(f"the key {SECRET} at {URL}")):
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "inbound",
        )

    assert code == cli.FAILED
    assert "ValueError" in err
    assert SECRET not in err and "demo-password" not in err and out == ""


def test_a_refusal_shows_its_reason_and_no_key(monkeypatch, engine):
    refused = service.Refused("the shop integration of the tenant 'acuven' has a next outbound key already")

    with patch.object(integrations, "generate_key", side_effect=refused):
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound",
        )

    assert code == cli.FAILED
    assert "has a next outbound key already" in err and out == ""
    assert engine.events == ["begin"]


# --- update


def test_a_new_address_after_a_members_write_says_which_argument_and_when_not_to_give_it(monkeypatch, engine):
    refused = integrations.SameSystemUnsaid(
        "members have written through the shop integration of the tenant 'acuven': say that it is still the "
        "same system with the same member numbers (same_system)"
    )

    with patch.object(integrations, "update_integration", side_effect=refused) as update:
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new.example.com",
        )

    assert code == cli.FAILED
    said = " ".join(err.split())
    assert "run the command again with --same-system" in said
    assert "never add it for another system" in said and "new tenant" in said
    assert "nothing was written" in said
    assert update.call_args.kwargs["same_system"] is False


def test_any_other_refusal_of_update_gives_no_such_hint(monkeypatch, engine):
    refused = service.Refused("the shop integration of the tenant 'acuven' is active: disable it first")

    with patch.object(integrations, "update_integration", side_effect=refused):
        code, out, err = _cli(
            monkeypatch, cli.INTEGRATION, "update", "--actor", ACTOR, *NAMED, "--tenant-ref", "tenant-pear",
        )

    assert code == cli.FAILED
    assert "disable it first" in err and "--same-system" not in err


# --- check


def _check(monkeypatch, checked=None, views=None, **fetch):
    with patch.object(integrations, "list_integrations", return_value=[_view()] if views is None else views), \
            patch.object(integrations, "fetch_manifest", return_value=checked, **fetch) as fetched:
        code, out, err = _cli(monkeypatch, cli.INTEGRATION, "check", *NAMED)
    return code, out, err, fetched


def test_a_check_that_succeeds_says_the_count_what_came_and_went_and_what_stopped(monkeypatch, engine):
    code, out, err, fetched = _check(monkeypatch, _checked())

    assert (code, err) == (cli.OK, "")
    fetched.assert_called_once_with(engine, 7)
    lines = out.splitlines()
    assert "capabilities 3" in lines
    assert "added shop_order_status" in lines
    assert "removed shop_old" in lines
    assert any(line.endswith(": shop_request_refund") and "suspended" in line for line in lines)
    assert PUBLIC_ID in out


def test_a_check_with_nothing_added_removed_or_stopped_says_none(monkeypatch, engine):
    code, out, err, _ = _check(monkeypatch, _checked(capabilities=0, added=(), removed=(), suspended=()))

    assert code == cli.OK
    lines = out.splitlines()
    assert "capabilities 0" in lines and "added none" in lines and "removed none" in lines


@pytest.mark.parametrize(
    ("code", "where", "says"),
    [
        ("manifest_kind", "system.kind", "where system.kind"),
        ("manifest_input_schema", "capabilities[3].input_schema", "where capabilities[3].input_schema"),
        ("manifest_too_large", "", "where the whole of it"),
        ("not_sent", None, "where -"),
        ("signature_refused", None, "where -"),
        ("no_manifest", None, "where -"),
        ("unsure", None, "where -"),
    ],
)
def test_a_check_that_fails_says_its_code_and_where_and_exits_1(monkeypatch, engine, code, where, says):
    checked = _checked(ok=False, error_code=code, where=where, capabilities=None, added=None, removed=None,
                       suspended=())

    exit_code, out, err, _ = _check(monkeypatch, checked)

    assert exit_code == cli.FAILED
    lines = out.splitlines()
    assert f"error {code}" in lines and says in lines
    # Never the old manifest's count or names.
    assert not any(line.startswith(("capabilities ", "added ", "removed ")) for line in lines)


def test_a_check_dropped_for_a_changed_address_says_so_and_exits_1(monkeypatch, engine):
    checked = _checked(ok=False, capabilities=None, added=None, removed=None, suspended=(), discarded=True)

    code, out, err, _ = _check(monkeypatch, checked)

    assert code == cli.FAILED
    assert "dropped" in out and "run the command again" in out


def test_a_kind_the_tenant_has_not_is_not_found_and_nothing_is_fetched(monkeypatch, engine):
    code, out, err, fetched = _check(monkeypatch, _checked(), views=[_view(kind="crm")])

    assert code == cli.FAILED
    assert "has no shop integration" in err
    fetched.assert_not_called()


def test_a_key_that_cannot_be_opened_is_said_by_its_message(monkeypatch, engine):
    unreadable = integrations.KeyUnreadable(
        f"the outbound key 1 of the integration {PUBLIC_ID} cannot be opened (InvalidTag): check the configured keys"
    )

    code, out, err, _ = _check(monkeypatch, side_effect=unreadable)

    assert code == cli.FAILED
    assert "cannot be opened" in err and "Traceback" not in err


def test_the_names_the_business_system_wrote_are_printed_transcribed(monkeypatch, engine):
    checked = _checked(
        added=("shop_\x1b[2Jcleared\nline",), removed=(_joined("shop_", 0x202E, "evil"),), suspended=(),
    )

    code, out, err, _ = _check(monkeypatch, checked)

    assert "\x1b" not in out and chr(0x202E) not in out
    assert "added shop_\\u001b[2Jcleared\\u000aline" in out.splitlines()
    assert "removed shop_\\u202eevil" in out.splitlines()


# --- accept

MEMBER_A, ORDER_A, MEMBER_B, ORDER_B = "MEM-7001", "SO-7001", "MEM-7002", "SO-7002"
MEMBERS_LINE = (
    f'{{"a": {{"customer": "{MEMBER_A}", "order": "{ORDER_A}"}}, '
    f'"b": {{"customer": "{MEMBER_B}", "order": "{ORDER_B}"}}}}\n'
)


def _plan(packs=("catalog",)) -> acceptance_run.Plan:
    return acceptance_run.Plan(
        actor=ACTOR, slug=SLUG, kind="shop", integration_id=7, public_id=PUBLIC_ID, tenant_ref="tenant-apple",
        endpoint=client.Endpoint("https://shop.example.com", PUBLIC_ID, 1, SECRET), manifest=None,
        packs=tuple(packs), definitions={}, ran_at=datetime(2026, 12, 6, 12, 0, 0),
    )


PASSED_CATALOG = acceptance.PackRun("catalog", "passed", (
    acceptance.Check("2", "passed", params={"categories": 3}), acceptance.Check("9", "passed", params={"seconds": 0.2}),
))
UNVERIFIED_ORDERS = acceptance.PackRun("orders", "unverified", (
    acceptance.Check("6", "unverified", "no_test_members"), acceptance.Check("7", "failed", "bad_answer",
                                                                             {"where": "items[0].total"}),
))


def _accept(monkeypatch, *more, stdin="", plan=None, runs=(PASSED_CATALOG,), stored=None, **prepared):
    """`accept` with the three steps replaced: its exit code, output, error and the steps."""
    plan = _plan() if plan is None else plan
    stored = tuple(pack_service.Stored(7, run.pack) for run in runs) if stored is None else stored
    with patch.object(acceptance_run, "prepare", return_value=plan, **prepared) as prepare, \
            patch.object(acceptance_run, "ask", return_value=runs) as ask, \
            patch.object(acceptance_run, "store", return_value=stored) as store:
        out, err = Terminal(), io.StringIO()
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)
        code = cli.main([cli.INTEGRATION, "accept", "--actor", ACTOR, *NAMED, *more])
    return code, out.getvalue(), err.getvalue(), (prepare, ask, store)


def test_a_run_that_passed_and_was_stored_says_each_check_and_exits_0(monkeypatch, engine):
    code, out, err, (prepare, ask, store) = _accept(monkeypatch, "--pack", "catalog")

    assert (code, err) == (cli.OK, "")
    assert prepare.call_args.args == (engine,)
    assert prepare.call_args.kwargs == {"actor": ACTOR, "slug": SLUG, "kind": "shop", "packs": ["catalog"],
                                        "preview_tested": None}
    lines = out.splitlines()
    assert "catalog: passed; stored; recorded in config_change" in lines
    assert "    check 2: passed  categories=3" in lines and "    check 9: passed  seconds=0.2" in lines
    assert lines[-1].endswith("integration packs --slug acuven --kind shop")
    # The catalog asks as no member, so standard input is not read.
    assert ask.call_args.args[1] is None
    assert store.call_args.args == (engine, _plan(), (PASSED_CATALOG,))


def test_a_pack_not_passed_is_explained_and_exits_1(monkeypatch, engine):
    code, out, err, _ = _accept(monkeypatch, plan=_plan(("catalog", "orders")),
                                runs=(PASSED_CATALOG, UNVERIFIED_ORDERS), stdin="\n")

    assert code == cli.FAILED
    lines = out.splitlines()
    assert "orders: unverified; stored; recorded in config_change" in lines
    assert lines.index("    check 7: failed") + 1 == lines.index("        ! bad_answer  where=items[0].total")
    assert any(line.startswith("            zh: ") for line in lines)
    assert any(line.startswith("            en: ") for line in lines)


def test_a_pack_not_stored_says_why_and_exits_1(monkeypatch, engine):
    code, out, err, _ = _accept(monkeypatch, stored=(pack_service.Stored(7, "catalog", "address_changed"),))

    assert code == cli.FAILED
    assert "catalog: passed; not stored (address_changed): the integration's address changed while it ran: run it " \
           "again" in out.splitlines()


def test_the_test_members_are_read_from_standard_input_and_never_printed(monkeypatch, engine):
    code, out, err, (_, ask, _) = _accept(monkeypatch, plan=_plan(("catalog", "orders")),
                                          runs=(PASSED_CATALOG,), stdin=MEMBERS_LINE)

    assert code == cli.OK
    members = ask.call_args.args[1]
    assert (members.a_customer, members.a_order, members.b_customer, members.b_order) == (
        MEMBER_A, ORDER_A, MEMBER_B, ORDER_B)
    for private in (MEMBER_A, ORDER_A, MEMBER_B, ORDER_B, SECRET):
        assert private not in out + err


def test_test_members_not_in_their_form_are_refused_before_anything_is_asked(monkeypatch, engine):
    code, out, err, (_, ask, store) = _accept(monkeypatch, plan=_plan(("orders",)),
                                              stdin=f"{MEMBER_A},{ORDER_A}\n")

    assert code == cli.FAILED and "one line of JSON" in err
    assert MEMBER_A not in err + out and ORDER_A not in err + out
    ask.assert_not_called()
    store.assert_not_called()


def test_only_the_catalog_never_reads_standard_input(monkeypatch, engine):
    code, out, err, (_, ask, _) = _accept(monkeypatch, stdin="this is not JSON\n")

    assert code == cli.OK
    assert sys.stdin.read() == "this is not JSON\n"


PLACES_LINE = '{"delivery": {"served": {"state": "MY-07"}, "unserved": {"postcode": "98765"}}}\n'
PASSED_DELIVERY = acceptance.PackRun("delivery", "passed", (acceptance.Check("10", "passed"),))


def _links_plan(packs, country=True) -> acceptance_run.Plan:
    return replace(_plan(packs), manifest=fake.links_manifest(country=country))


def test_only_the_delivery_pack_reads_the_places_and_no_test_members(monkeypatch, engine):
    code, out, err, (_, ask, _) = _accept(monkeypatch, plan=_links_plan(("delivery",)), runs=(PASSED_DELIVERY,),
                                          stdin=PLACES_LINE)

    assert code == cli.OK, err
    assert ask.call_args.args[1] is None
    places = ask.call_args.kwargs["places"]
    assert (places.served, places.unserved, places.everywhere) == ({"state": "MY-07"}, {"postcode": "98765"}, False)
    assert "98765" not in out + err and "MY-07" not in out


def test_the_test_members_and_the_places_are_read_from_one_line(monkeypatch, engine):
    line = MEMBERS_LINE.rstrip("\n")[:-1] + ', "delivery": {"served": {"state": "MY-07"}, "unserved": null}}\n'

    code, out, err, (_, ask, _) = _accept(monkeypatch, plan=_links_plan(("orders", "delivery")),
                                          runs=(PASSED_DELIVERY,), stdin=line)

    assert code == cli.OK, err
    assert ask.call_args.args[1].a_customer == MEMBER_A
    assert ask.call_args.kwargs["places"].everywhere is True


def test_the_places_given_for_a_run_without_the_delivery_pack_are_not_looked_at(monkeypatch, engine):
    line = '{"delivery": {"served": {"country": "SG"}}}\n'

    code, out, err, (_, ask, _) = _accept(monkeypatch, plan=_links_plan(("orders",), country=False),
                                          runs=(PASSED_CATALOG,), stdin=line)

    assert code == cli.OK, err
    assert ask.call_args.kwargs["places"] is None and ask.call_args.args[1] is None


@pytest.mark.parametrize(
    "stdin",
    [
        '{"delivery": {"served": {"state": "MY-07"}}, "note": "98765"}\n',
        '{"delivery": {"served": null}}\n',
        '{"delivery": {"served": {"state": "MY-07", "city": "98765"}}}\n',
        '{"delivery": {"served": {"postcode": 98765}}}\n',
        '{"delivery": {"served": {"state": "98765"}}}\n',
        "98765\n",
    ],
)
def test_places_not_in_their_form_run_nothing(monkeypatch, engine, stdin):
    code, out, err, (_, ask, store) = _accept(monkeypatch, plan=_links_plan(("delivery",)), stdin=stdin)

    assert code == cli.FAILED and "one line of JSON" in err and "98765" not in out + err
    ask.assert_not_called()
    store.assert_not_called()


def test_a_country_the_manifest_does_not_take_runs_nothing(monkeypatch, engine):
    line = '{"delivery": {"served": {"state": "MY-07"}, "unserved": {"country": "SG"}}}\n'

    code, out, err, (_, ask, store) = _accept(monkeypatch, plan=_links_plan(("delivery",), country=False),
                                              stdin=line)

    assert code == cli.FAILED and "takes no country" in err and "nothing was sent" in err
    ask.assert_not_called()
    store.assert_not_called()


def test_an_ordering_run_not_stored_for_new_link_hosts_says_to_run_it_again(monkeypatch, engine):
    run = acceptance.PackRun("ordering", "passed", (acceptance.Check("13", "passed", params={"of": 3}),))

    code, out, err, _ = _accept(monkeypatch, plan=_links_plan(("ordering",)), runs=(run,),
                                stored=(pack_service.Stored(7, "ordering", pack_service.LINK_HOSTS_CHANGED),))

    assert code == cli.FAILED
    assert "ordering: passed; not stored (link_hosts_changed): the integration's link hosts changed while it ran: " \
           "run it again" in out.splitlines()
    # Nothing is said skipped any more: every ready pack is run.
    assert "skipped" not in out


UNTESTED_SERVICE = acceptance.PackRun("service", "unverified", (
    acceptance.Check("16", "passed"), acceptance.Check("17", "passed"),
    acceptance.Check("18", "unverified", "preview_untested"), acceptance.Check("9", "passed", params={"seconds": 0.2}),
))


def test_the_contact_packs_previews_tested_are_given_to_the_plan_and_no_input_is_read(monkeypatch, engine):
    """DESIGN_CONTACT_FORM.md 12.11 (CHAT-TASK-240)."""
    code, out, err, (prepare, ask, _) = _accept(
        monkeypatch, "--pack", "enquiry", "--pack", "service", "--preview-tested", "service",
        "--preview-tested", "enquiry", plan=_plan(("enquiry", "service")), runs=(), stdin=MEMBERS_LINE)

    assert code == cli.OK, err
    assert prepare.call_args.kwargs["preview_tested"] == ["service", "enquiry"]
    assert prepare.call_args.kwargs["packs"] == ["enquiry", "service"]
    # They need no test members: standard input is not read.
    assert ask.call_args.args[1] is None and sys.stdin.read() == MEMBERS_LINE


def test_a_contact_pack_whose_previews_are_not_said_tested_is_explained_and_exits_1(monkeypatch, engine):
    code, out, err, _ = _accept(monkeypatch, plan=_plan(("service",)), runs=(UNTESTED_SERVICE,))

    assert code == cli.FAILED
    lines = out.splitlines()
    assert "service: unverified; stored; recorded in config_change" in lines
    assert "    check 18: unverified" in lines
    assert lines.index("    check 18: unverified") + 1 == lines.index("        ! preview_untested")
    assert "skipped" not in out


def test_a_preview_tested_for_a_pack_not_checked_asks_and_stores_nothing(monkeypatch, engine):
    refused = service.Refused("said to test its previews, but not a pack of enquiry, quotes, service this run "
                              "checks: quotes; nothing was sent")

    code, out, err, (_, ask, store) = _accept(monkeypatch, "--pack", "enquiry", "--preview-tested", "quotes",
                                              side_effect=refused)

    assert code == cli.FAILED and "nothing was sent" in err
    ask.assert_not_called()
    store.assert_not_called()


def test_the_accept_help_names_preview_tested(monkeypatch):
    code, out, err = _cli(monkeypatch, cli.INTEGRATION, "accept", "--help")

    said = " ".join(out.split())
    assert code == cli.OK and "--preview-tested" in said and "enquiry, quotes, service" in said
    assert "cannot be checked yet" not in said


def test_every_reason_a_run_is_not_stored_is_said():
    assert set(cli.NOT_STORED) == set(pack_service.NOT_STORED)


def test_a_refused_plan_asks_and_stores_nothing(monkeypatch, engine):
    refused = service.Refused("the shop integration of the tenant 'acuven' has no current outbound key")

    code, out, err, (_, ask, store) = _accept(monkeypatch, side_effect=refused)

    assert code == cli.FAILED and "no current outbound key" in err and out == ""
    ask.assert_not_called()
    store.assert_not_called()


# --- what the business system wrote


@pytest.mark.parametrize(
    ("text", "printed"),
    [
        ("Order status", "Order status"),
        ("订单状态：查一张单", "订单状态：查一张单"),
        ("a\nb\r\nc\td", "a\\u000ab\\u000d\\u000ac\\u0009d"),
        ("\x1b[31mred\x1b[0m", "\\u001b[31mred\\u001b[0m"),
        ("\x07\x00\x7f\x9b", "\\u0007\\u0000\\u007f\\u009b"),
        # Zero-width, bidirectional and byte order marks.
        (_joined("a", 0x200B, "b", 0x200D, "c", 0x202E, "d", 0x2066, "e", 0xFEFF, "f"),
         "a\\u200bb\\u200dc\\u202ed\\u2066e\\ufefff"),
        # Line and paragraph separators, and spaces other than U+0020.
        (_joined("a", 0x2028, "b", 0x2029, "c", 0x00A0, "d", 0x3000, "e"), "a\\u2028b\\u2029c\\u00a0d\\u3000e"),
        # Letters that print as nothing, and a soft hyphen.
        (_joined("a", 0x3164, "b", 0x115F, "c", 0x00AD, "d"), "a\\u3164b\\u115fc\\u00add"),
        # A tag character, beyond the first plane, as a surrogate pair; a lone surrogate as itself.
        (_joined("a", 0xE0041, "b"), "a\\udb40\\udc41b"),
        (_joined("a", 0xD800, "b"), "a\\ud800b"),
        # Private use and unassigned.
        (_joined("a", 0xE000, "b", 0x0378, "c"), "a\\ue000b\\u0378c"),
        # Characters that are seen, beyond the first plane too, are kept.
        (_joined("ok ", 0x1F600), _joined("ok ", 0x1F600)),
    ],
)
def test_what_the_business_system_wrote_is_transcribed(text, printed):
    assert cli.transcribed(text) == printed


def test_nothing_transcribed_is_left_that_a_terminal_acts_on():
    every = "".join(chr(point) for point in range(0x20)) + "\x7f" + "".join(chr(point) for point in range(0x80, 0xA0))

    printed = cli.transcribed(every)

    assert printed.isascii() and printed.isprintable()
    assert printed.count("\\u") == len(every)
