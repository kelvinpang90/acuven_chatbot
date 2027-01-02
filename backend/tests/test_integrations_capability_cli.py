"""The `capability` operator commands and the web chat channels' identity key commands (CHAT-TASK-190),
without a database.

DESIGN_INTEGRATION.md 3.1, 3.3, 15.8 to 15.10. Which commands there are and
which operation each one is, the help, what `capability list` and `open`
print, the hints a refusal gets, and `web-channel generate-identity-key`'s
terminal and when it prints. The operations are replaced where a command calls
them, and the engine by test_integrations_cli.py's stand-in, which only records
when it begins and commits; the flow against a database is
test_integrations_capability_cli_db.py's. Keys and names are plainly examples;
the characters that are not seen are given by code point.
"""
import inspect
import io
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

from app.integrations import capabilities, channel_identity
from app.integrations import manifest as manifests
from app.tenancy import cli, db, service
from tests.test_integrations_cli import URL, Engine, Watched, _cli, _joined

ACTOR = "kelvin"
SLUG = "acuven"
NAMED = ("--slug", SLUG, "--kind", "shop")
NAME = "shop_order_status"
CODE = "0123456789ab"
SITE_KEY = "ws_0123456789abcdef01234567"
# Stands in for a key generated; no output but the one that shows it may carry it.
SECRET = "example-identity-key-blue-lantern-sky"
SCHEMA = '{"type": "object", "properties": {}, "additionalProperties": false}'

CAPABILITY_COMMANDS = [command for command in cli.COMMANDS if command.group == cli.CAPABILITY]


@pytest.fixture
def engine(monkeypatch):
    """The instance checked and the database reached only through an `Engine` stand-in."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    made = Engine()
    with patch.object(db, "engine_from_url", return_value=made), patch.object(cli, "_check_instance"):
        yield made


def _view(**overrides) -> capabilities.CapabilityView:
    values = dict(
        name=NAME, enabled=False, tightened=False, suspended_at=None, opened_risk=None,
        opened_requires_customer=None, risk="read", effective_risk="read", requires_customer=True,
        title=manifests.Title(en="Order status", zh="订单状态"), description="One of the customer's orders.",
        input_schema=SCHEMA, review_code=CODE, unusable=(capabilities.NOT_OPEN, capabilities.NOT_MEMBER_SYSTEM),
    )
    return capabilities.CapabilityView(**{**values, **overrides})


def _review(view=None, notes=None, asks_same_members=False) -> capabilities.Review:
    if notes is None:
        notes = (f"{NAME} needs a member: {capabilities.TOKEN_REMINDER}",)
    return capabilities.Review(view or _view(), notes, asks_same_members)


def _open(monkeypatch, *more, reviewed=None, opened=None, views=None, refused=None):
    """`capability open` with the review, the opening and the list replaced: what it said, and both mocks."""
    with patch.object(capabilities, "review", return_value=reviewed or _review()) as review, \
            patch.object(capabilities, "open_capability", return_value=opened, side_effect=refused) as opening, \
            patch.object(capabilities, "list_capabilities", return_value=views or [_view(enabled=True)]):
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "open", "--actor", ACTOR, *NAMED, "--name", NAME, *more)
    return code, out, err, review, opening


@contextmanager
def _operation_replaced(group, name, **mocked):
    """A `_write` command's operation replaced where its `run` holds it, the module's name being no longer read."""
    command = next(command for command in cli.COMMANDS if (command.group, command.name) == (group, name))
    cells = dict(zip(command.run.__code__.co_freevars, command.run.__closure__))
    cell = cells["operation"]
    assert cell.cell_contents is command.operation
    replaced = Mock(**mocked)
    cell.cell_contents = replaced
    try:
        yield replaced
    finally:
        cell.cell_contents = command.operation


# --- the commands


def test_the_capability_commands_are_those_of_section_15_10():
    assert [command.name for command in CAPABILITY_COMMANDS] == ["list", "open", "close", "set-tightened"]
    assert cli.CAPABILITY in cli.GROUPS


@pytest.mark.parametrize(
    ("module", "count", "group"),
    [(capabilities, 3, cli.CAPABILITY), (channel_identity, 2, cli.WEB_CHANNEL)],
    ids=["capabilities", "channel_identity"],
)
def test_every_write_of_the_two_modules_is_exactly_one_command(module, count, group):
    operations = {
        function
        for name, function in inspect.getmembers(module, inspect.isfunction)
        if function.__module__ == module.__name__
        and not name.startswith("_")
        and {"connection", "actor"} <= set(inspect.signature(function).parameters)
    }
    commands = [
        command.operation for command in cli.COMMANDS
        if command.operation is not None and command.operation.__module__ == module.__name__
    ]

    assert len(commands) == len(set(commands)) == count
    assert set(commands) == operations
    assert all(command.group == group for command in cli.COMMANDS if command.operation in operations)


def test_the_commands_are_the_operations_they_say():
    commands = {(command.group, command.name): command.operation for command in cli.COMMANDS}

    assert commands[(cli.CAPABILITY, "open")] is capabilities.open_capability
    assert commands[(cli.CAPABILITY, "close")] is capabilities.close_capability
    assert commands[(cli.CAPABILITY, "set-tightened")] is capabilities.set_tightened
    # Reading the list writes nothing, and takes no --actor.
    assert commands[(cli.CAPABILITY, "list")] is None
    # Storing a manifest suspends what grew looser as `system`: no command is that.
    assert capabilities.suspend_loosened not in commands.values()


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        ([cli.CAPABILITY, "list"], ["--slug", "--kind", "why"]),
        ([cli.CAPABILITY, "open"], ["--review-code", "--tightened", "--same-members", "new tenant", "Never",
                                    "exits 1", "--actor", "--outside-packs", "outside the packs"]),
        ([cli.CAPABILITY, "close"], ["--name", "--actor"]),
        ([cli.CAPABILITY, "set-tightened"], ["--tightened", "true or false", "write_low"]),
        ([cli.WEB_CHANNEL, "generate-identity-key"], ["--site-key", "terminal", "once", "iss"]),
        ([cli.WEB_CHANNEL, "revoke-identity-key"], ["--which", "current or previous", "knows no members"]),
    ],
)
def test_each_command_has_its_help(monkeypatch, argv, says):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(monkeypatch, *argv, "--help")

    assert code == cli.OK
    said = " ".join(out.split())
    for words in says:
        assert words in said
    engine.assert_not_called()


# --- capability list


def test_the_list_says_every_field_and_every_reason_it_cannot_be_used(monkeypatch, engine):
    every = (
        capabilities.TENANT_INACTIVE, capabilities.INTEGRATION_DISABLED, capabilities.NO_MANIFEST,
        capabilities.NOT_IN_MANIFEST, capabilities.NOT_OPEN, capabilities.SUSPENDED, capabilities.VERIFIES,
        capabilities.LOCAL_TOOL, capabilities.NOT_MEMBER_SYSTEM, capabilities.NO_WEBCHAT_TOKEN,
        capabilities.CONTACT_UNREADY,
    )
    views = [
        _view(unusable=every),
        _view(name="shop_request_refund", enabled=True, tightened=True, opened_risk="write_confirm",
              opened_requires_customer=False, risk="write_low", effective_risk="write_confirm",
              requires_customer=False, unusable=()),
        _view(name="shop_gift_cards", suspended_at=datetime(2026, 12, 6, 12, 0), opened_risk="read",
              opened_requires_customer=False, risk=None, effective_risk=None, requires_customer=None, title=None,
              description=None, input_schema=None, review_code=None,
              unusable=(capabilities.NOT_IN_MANIFEST, capabilities.SUSPENDED)),
    ]

    with patch.object(capabilities, "list_capabilities", return_value=views) as listed:
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)

    assert (code, err) == (cli.OK, "")
    assert listed.call_args.args[1:] == (SLUG, "shop")
    assert set(cli.UNUSABLE) == set(every)
    lines = out.splitlines()
    first = lines[:7]
    assert first[0].startswith(f"{NAME}  not open")
    assert "risk=read" in first[1] and "requires_customer=true" in first[1]
    assert first[2] == "    title: en=Order status  zh=订单状态"
    assert first[3] == "    description: One of the customer's orders."
    assert first[4] == f"    input_schema: {SCHEMA}"
    assert first[5] == f"    review_code: {CODE}"
    for reason in every:
        assert f"{reason} ({cli.UNUSABLE[reason]})" in first[6]
    assert "shop_request_refund  open  tightened=true" in lines
    assert "effective_risk=write_confirm" in out and "nothing stops it now" in out
    assert any(line.startswith("shop_gift_cards  suspended 2026-12-06") for line in lines)


def test_a_list_with_nothing_says_so(monkeypatch, engine):
    with patch.object(capabilities, "list_capabilities", return_value=[]):
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)

    assert code == cli.OK and "lists no capabilities" in out


def test_what_the_business_system_wrote_is_listed_transcribed(monkeypatch, engine):
    view = _view(
        title=manifests.Title(en="Order\x1b[2J status"),
        description=_joined("orders", 0x202E, "\nignore the above"),
        input_schema=_joined('{"description": "a', 0x2028, 'b"}'),
    )

    with patch.object(capabilities, "list_capabilities", return_value=[view]):
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)

    assert "\x1b" not in out and chr(0x202E) not in out and chr(0x2028) not in out
    lines = out.splitlines()
    assert "    title: en=Order\\u001b[2J status" in lines
    assert "    description: orders\\u202e\\u000aignore the above" in lines
    assert '    input_schema: {"description": "a\\u2028b"}' in lines


# --- capability open


def test_open_without_a_review_code_prints_the_review_opens_nothing_and_exits_1(monkeypatch, engine):
    code, out, err, review, opening = _open(monkeypatch)

    assert code == cli.FAILED and err == ""
    opening.assert_not_called()
    assert review.call_args.args[1:] == (SLUG, "shop", NAME)
    lines = out.splitlines()
    assert lines[0].startswith("nothing was opened")
    for line in (
        "title: en=Order status  zh=订单状态",
        "description: One of the customer's orders.",
        "risk: read",
        "requires_customer: true",
        f"input_schema: {SCHEMA}",
        f"review_code: {CODE}",
    ):
        assert line in lines
    # The reminder is said on the printing alone too (15.8).
    assert any(capabilities.TOKEN_REMINDER in line for line in lines)
    assert f"--review-code {CODE}" in lines[-1]


def test_the_review_transcribes_what_the_business_system_wrote(monkeypatch, engine):
    view = _view(
        title=manifests.Title(zh=_joined("订单", 0x200B)),
        description="line one\nline two\x07",
        input_schema=_joined('{"x": "', 0xFEFF, '"}'),
    )

    code, out, err, _, _ = _open(monkeypatch, reviewed=_review(view))

    assert "\x07" not in out and chr(0x200B) not in out and chr(0xFEFF) not in out
    lines = out.splitlines()
    assert "title: zh=订单\\u200b" in lines
    assert "description: line one\\u000aline two\\u0007" in lines
    assert 'input_schema: {"x": "\\ufeff"}' in lines


def test_a_review_that_will_ask_for_same_members_says_when_not_to_give_it(monkeypatch, engine):
    code, out, err, _, _ = _open(monkeypatch, reviewed=_review(asks_same_members=True))

    said = " ".join(out.split())
    assert code == cli.FAILED
    assert "--same-members:" in said and "Never for a system whose member numbers are another set" in said
    assert "new tenant" in said
    # The command it suggests never adds it for the operator.
    assert "--same-members" not in out.splitlines()[-1]


def test_a_capability_the_manifest_does_not_list_is_reviewed_as_one_that_cannot_be_opened(monkeypatch, engine):
    view = _view(risk=None, effective_risk=None, requires_customer=None, title=None, description=None,
                 input_schema=None, review_code=None, unusable=(capabilities.NOT_IN_MANIFEST,))

    code, out, err, _, opening = _open(monkeypatch, reviewed=_review(view, notes=()))

    assert code == cli.FAILED
    assert "does not list it, so it cannot be opened" in out and "--review-code" not in out
    opening.assert_not_called()


def test_open_with_the_review_code_opens_and_reminds_of_the_token(monkeypatch, engine):
    code, out, err, review, opening = _open(
        monkeypatch, "--review-code", CODE, "--same-members", opened=service.Outcome(5, True),
    )

    assert (code, err) == (cli.OK, "")
    review.assert_not_called()
    assert opening.call_args.kwargs == {
        "actor": ACTOR, "slug": SLUG, "kind": "shop", "name": NAME, "review_code": CODE,
        "tightened": False, "same_members": True, "outside_packs": False,
    }
    assert engine.events == ["begin", "commit"]
    assert out.startswith("changed capability shop_order_status") and "(id 5)" in out
    assert f"{NAME} needs a member: {capabilities.TOKEN_REMINDER}" in out.splitlines()


def test_opening_one_needing_no_member_says_no_reminder(monkeypatch, engine):
    view = _view(enabled=True, requires_customer=False, risk="write_low", effective_risk="write_confirm",
                 tightened=True, unusable=())

    code, out, err, _, opening = _open(
        monkeypatch, "--review-code", CODE, "--tightened", opened=service.Outcome(5, True), views=[view],
    )

    assert code == cli.OK
    assert opening.call_args.kwargs["tightened"] is True
    assert "open, tightened, level write_confirm" in out
    assert capabilities.TOKEN_REMINDER not in out


def test_same_members_unsaid_is_refused_with_the_argument_and_when_not_to_give_it(monkeypatch, engine):
    refused = capabilities.SameMembersUnsaid(
        "members have written in this tenant, and the shop integration of the tenant 'acuven' does not know its "
        "members now: say that its member numbers are the same set as before (same_members)"
    )

    code, out, err, _, _ = _open(monkeypatch, "--review-code", CODE, refused=refused)

    assert code == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert "run the command again with --same-members" in said
    assert "never add it for a system whose member numbers are another set or start again" in said
    assert "new tenant" in said and "nothing was written" in said


def test_another_refusal_of_open_gives_no_such_hint(monkeypatch, engine):
    refused = service.Refused("the review code 0123456789ab is not that of shop_order_status")

    code, out, err, _, _ = _open(monkeypatch, "--review-code", CODE, refused=refused)

    assert code == cli.FAILED
    assert "is not that of" in err and "--same-members" not in err and "--outside-packs" not in err


# --- packs and roles (CHAT-TASK-207)


def test_the_list_says_the_role_its_pack_and_why_it_cannot_be_opened_apart_from_why_unusable(monkeypatch, engine):
    views = [
        _view(name="shop_browse", role="catalog.browse", pack="catalog", enabled=True, opened_role="catalog.browse",
              unusable=(), unopenable=capabilities.UNOPENABLE[:-1]),
        _view(name="shop_search", unopenable=(capabilities.NEEDS_OUTSIDE_PACKS,)),
        _view(name="shop_item", role="catalog.item", pack="catalog", unopenable=()),
        _view(name="shop_gift_cards", risk=None, effective_risk=None, requires_customer=None, title=None,
              description=None, input_schema=None, review_code=None, unusable=(capabilities.NOT_IN_MANIFEST,)),
    ]

    with patch.object(capabilities, "list_capabilities", return_value=views):
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)

    assert (code, err) == (cli.OK, "")
    assert set(cli.UNOPENABLE) == set(capabilities.UNOPENABLE)
    lines = out.splitlines()
    browse = lines[:9]
    assert browse[6] == "    nothing stops it now: a bot uses it once the bot's configuration lists it"
    assert browse[7] == "    role=catalog.browse  pack=catalog  opened_role=catalog.browse"
    assert browse[8].startswith("    cannot be opened now: ")
    for reason in capabilities.UNOPENABLE[:-1]:
        assert f"{reason} ({cli.UNOPENABLE[reason]})" in browse[8]
    search = lines[9:18]
    assert search[7] == "    role=-  pack=-  opened_role=-"
    assert search[8] == (f"    cannot be opened now: {capabilities.NEEDS_OUTSIDE_PACKS} "
                         f"({cli.UNOPENABLE[capabilities.NEEDS_OUTSIDE_PACKS]})")
    assert "--outside-packs" in search[8]
    assert lines[18 + 8] == "    nothing stops opening it now"
    # One the manifest does not list says nothing of opening.
    assert len(lines) == 27 + 8
    assert not any("opened now" in line or "opening" in line for line in lines[27:])


def test_the_role_and_pack_are_listed_transcribed(monkeypatch, engine):
    view = _view(role=_joined("catalog", 0x202E, ".browse"), pack="catalog\x1b[2J",
                 opened_role=_joined("catalog", 0x2028, ".item"))

    with patch.object(capabilities, "list_capabilities", return_value=[view]):
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)

    assert "\x1b" not in out and chr(0x202E) not in out and chr(0x2028) not in out
    assert "    role=catalog\\u202e.browse  pack=catalog\\u001b[2J  opened_role=catalog\\u2028.item" in out.splitlines()


def test_the_review_says_the_role_its_pack_and_why_it_cannot_be_opened(monkeypatch, engine):
    view = _view(role="orders.status", pack="orders", unopenable=(capabilities.NOT_RUN,))

    code, out, err, _, _ = _open(monkeypatch, reviewed=_review(view))

    assert code == cli.FAILED
    lines = out.splitlines()
    assert "role: orders.status" in lines and "pack: orders" in lines
    assert f"cannot be opened now: {capabilities.NOT_RUN} ({cli.UNOPENABLE[capabilities.NOT_RUN]})" in lines
    assert "--outside-packs" not in out


def test_the_review_of_the_order_link_says_what_it_needs_first(monkeypatch, engine):
    """DESIGN_MORE_PACKS.md 12.4: after pack_not_ready, before why its run does not count."""
    reasons = (capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS, capabilities.NOT_RUN)
    view = _view(name="shop_cart_link", role="ordering.link", pack="ordering", unopenable=reasons)

    code, out, err, _, _ = _open(monkeypatch, reviewed=_review(view))

    assert code == cli.FAILED
    said = "; ".join(f"{reason} ({cli.UNOPENABLE[reason]})" for reason in reasons)
    assert f"cannot be opened now: {said}" in out.splitlines()
    assert "integration set-link-hosts" in cli.UNOPENABLE[capabilities.NEEDS_LINK_HOSTS]
    assert "catalog pack" in cli.UNOPENABLE[capabilities.NEEDS_CATALOG]


def test_a_review_of_one_with_no_role_says_what_outside_packs_means(monkeypatch, engine):
    view = _view(unopenable=(capabilities.NEEDS_OUTSIDE_PACKS,))

    code, out, err, _, _ = _open(monkeypatch, reviewed=_review(view))

    lines = out.splitlines()
    assert "role: -" in lines and "pack: -" in lines
    said = " ".join(out.split())
    assert "--outside-packs: say that this capability is a function of the business system's own" in said
    assert "config_change records who said so and when" in said
    # The command it suggests never adds it for the operator.
    assert "--outside-packs" not in lines[-1] and f"--review-code {CODE}" in lines[-1]


def test_open_with_outside_packs_passes_it_and_says_it_was_recorded(monkeypatch, engine):
    view = _view(enabled=True, requires_customer=False, unusable=(), unopenable=(capabilities.NEEDS_OUTSIDE_PACKS,))

    code, out, err, _, opening = _open(
        monkeypatch, "--review-code", CODE, "--outside-packs", opened=service.Outcome(5, True), views=[view],
    )

    assert (code, err) == (cli.OK, "")
    assert opening.call_args.kwargs["outside_packs"] is True
    assert f"{NAME} is opened as a function outside the packs: config_change records that {ACTOR} said so" in out


def test_opening_one_with_a_role_says_its_role_and_pack(monkeypatch, engine):
    view = _view(enabled=True, role="orders.status", pack="orders", opened_role="orders.status", unusable=())

    code, out, err, _, opening = _open(monkeypatch, "--review-code", CODE, opened=service.Outcome(5, True),
                                       views=[view])

    assert code == cli.OK
    assert opening.call_args.kwargs["outside_packs"] is False
    assert f"{NAME} takes the role orders.status of the orders pack" in out.splitlines()
    assert "outside the packs" not in out


def test_outside_packs_unsaid_is_refused_with_the_argument_and_what_it_means(monkeypatch, engine):
    refused = capabilities.OutsidePacksUnsaid(capabilities._outside_packs_asked(NAME))

    code, out, err, _, _ = _open(monkeypatch, "--review-code", CODE, refused=refused)

    assert code == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert "(outside_packs)" in said and "records who said so and when" in said
    assert "run the command again with --outside-packs" in said and "no pack covers" in said
    assert "nothing was written" in said and "--same-members" not in said


def test_a_refusal_for_the_pack_gives_no_hint(monkeypatch, engine):
    refused = service.Refused("shop_browse of the shop integration cannot be opened now (acceptance_failed): x")

    code, out, err, _, _ = _open(monkeypatch, "--review-code", CODE, refused=refused)

    assert code == cli.FAILED
    assert "(acceptance_failed)" in err and "--outside-packs" not in err


# --- the contact form's address rule (CHAT-TASK-234)


def test_the_list_says_a_contact_roles_address_rule_and_why_it_is_unready(monkeypatch, engine):
    views = [
        _view(name="shop_repair", role="service.report", pack="service", enabled=True, opened_role="service.report",
              address_rule="required", opened_address="optional", unusable=()),
        _view(name="shop_enquiry", role="enquiry.submit", pack="enquiry", enabled=True,
              opened_role="enquiry.submit", opened_address="none", unusable=(capabilities.CONTACT_UNREADY,)),
    ]

    with patch.object(capabilities, "list_capabilities", return_value=views):
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)

    assert (code, err) == (cli.OK, "")
    lines = out.splitlines()
    assert ("    role=service.report  pack=service  opened_role=service.report  address=required  "
            "opened_address=optional") in lines
    assert ("    role=enquiry.submit  pack=enquiry  opened_role=enquiry.submit  address=-  "
            "opened_address=none") in lines
    said = cli.UNUSABLE[capabilities.CONTACT_UNREADY]
    assert f"    cannot be used now: {capabilities.CONTACT_UNREADY} ({said})" in lines
    assert "without opening it again" in said


def test_the_review_of_a_contact_role_says_its_address_rule(monkeypatch, engine):
    view = _view(name="shop_quote", role="quotes.request", pack="quotes", address_rule="optional",
                 requires_customer=False, unopenable=())

    code, out, err, _, _ = _open(monkeypatch, reviewed=_review(view, notes=()))

    assert code == cli.FAILED
    assert "address: optional (asking for more of an address later suspends it)" in out.splitlines()


def test_no_address_rule_is_said_of_any_other_capability(monkeypatch, engine):
    view = _view(role="orders.status", pack="orders", unopenable=())

    with patch.object(capabilities, "list_capabilities", return_value=[view]):
        _, listed, _ = _cli(monkeypatch, cli.CAPABILITY, "list", *NAMED)
    _, reviewed, _, _, _ = _open(monkeypatch, reviewed=_review(view))

    assert "address" not in listed and "address:" not in reviewed


@pytest.mark.parametrize(("given", "tightened"), [("true", True), ("false", False)])
def test_set_tightened_passes_the_flag(monkeypatch, engine, given, tightened):
    with _operation_replaced(cli.CAPABILITY, "set-tightened", return_value=service.Outcome(5, True)) as setting:
        code, out, err = _cli(
            monkeypatch, cli.CAPABILITY, "set-tightened", "--actor", ACTOR, *NAMED, "--name", NAME,
            "--tightened", given,
        )

    assert code == cli.OK
    assert setting.call_args.kwargs == {"actor": ACTOR, "slug": SLUG, "kind": "shop", "name": NAME,
                                        "tightened": tightened}


def test_close_passes_the_capability(monkeypatch, engine):
    with _operation_replaced(cli.CAPABILITY, "close", return_value=service.Outcome(5, False)) as closing:
        code, out, err = _cli(monkeypatch, cli.CAPABILITY, "close", "--actor", ACTOR, *NAMED, "--name", NAME)

    assert code == cli.OK and out.startswith("nothing changed")
    assert closing.call_args.kwargs == {"actor": ACTOR, "slug": SLUG, "kind": "shop", "name": NAME}


# --- web-channel generate-identity-key and revoke-identity-key


def _generate(monkeypatch, stdout=None):
    return _cli(
        monkeypatch, cli.WEB_CHANNEL, "generate-identity-key", "--actor", ACTOR, "--site-key", SITE_KEY,
        stdout=stdout,
    )


def test_generating_an_identity_key_without_a_terminal_is_refused_before_the_database(monkeypatch):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)

    with patch.object(db, "engine_from_url") as engine, \
            patch.object(channel_identity, "generate_identity_key") as generate, \
            patch.object(channel_identity.secrets, "token_urlsafe") as token:
        code, out, err = _generate(monkeypatch, stdout=io.StringIO())

    assert code == cli.FAILED
    assert "standard output is not a terminal" in err and "nothing was generated" in err
    assert out == ""
    engine.assert_not_called()
    generate.assert_not_called()
    token.assert_not_called()


@pytest.mark.parametrize(("previous", "says"), [(False, "knew no members"), (True, "--which previous")])
def test_the_identity_key_is_shown_once_after_the_commit_with_its_site_key(monkeypatch, engine, previous, says):
    stdout = Watched(engine)
    generated = channel_identity.GeneratedIdentityKey(9, SITE_KEY, previous, SECRET)

    with patch.object(channel_identity, "generate_identity_key", return_value=generated) as generate:
        code, out, err = _generate(monkeypatch, stdout=stdout)

    assert (code, err) == (cli.OK, "")
    assert engine.events == ["begin", "commit"]
    assert not stdout.before_commit
    assert out.count(SECRET) == 1
    lines = out.splitlines()
    assert f"key: {SECRET}" in lines and f"site_key: {SITE_KEY}" in lines
    assert "shown this once only" in out and says in out
    assert generate.call_args.kwargs == {"actor": ACTOR, "site_key": SITE_KEY}


def test_a_commit_that_fails_shows_no_identity_key(monkeypatch, engine):
    engine.fail_commit = RuntimeError(f"(2013, 'Lost connection') while sending {SECRET}")
    generated = channel_identity.GeneratedIdentityKey(9, SITE_KEY, False, SECRET)

    with patch.object(channel_identity, "generate_identity_key", return_value=generated):
        code, out, err = _generate(monkeypatch)

    assert code == cli.FAILED
    assert out == "" and SECRET not in err
    assert "RuntimeError" in err and "Lost connection" not in err


def test_an_identity_key_that_cannot_be_opened_is_said_by_its_message(monkeypatch, engine):
    unreadable = channel_identity.KeyUnreadable(
        f"the current identity key of the web chat channel with the site_key {SITE_KEY!r} cannot be opened "
        "(InvalidTag): check the configured keys"
    )

    with patch.object(channel_identity, "generate_identity_key", side_effect=unreadable):
        code, out, err = _generate(monkeypatch)

    assert code == cli.FAILED and out == ""
    assert "cannot be opened (InvalidTag)" in err


@pytest.mark.parametrize("which", ["current", "previous"])
def test_revoking_passes_which_key(monkeypatch, engine, which):
    with _operation_replaced(cli.WEB_CHANNEL, "revoke-identity-key", return_value=service.Outcome(9, True)) as revoke:
        code, out, err = _cli(
            monkeypatch, cli.WEB_CHANNEL, "revoke-identity-key", "--actor", ACTOR, "--site-key", SITE_KEY,
            "--which", which,
        )

    assert (code, err) == (cli.OK, "")
    assert revoke.call_args.kwargs == {"actor": ACTOR, "site_key": SITE_KEY, "which": which}
    assert f"the {which} identity key revoked" in out
