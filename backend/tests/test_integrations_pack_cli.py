"""The `integration set-packs`, `set-restricted` and `packs` commands (CHAT-TASK-203), and `set-link-hosts`
(CHAT-TASK-211, DESIGN_MORE_PACKS.md 12.4).

DESIGN_CAPABILITY_PACKS.md 13.5. Without a database: the arguments, what
`packs` prints -- the status replaced where the command reads it -- and that
what the business system wrote is printed only transcribed. Marked
`integration`: the three commands run against the migrated database, writing,
reading and changing, with an integration made, keyed and checked through the
commands themselves and the client tests' stand-in transport for the
business system. Names are plainly examples; the characters that are not seen
are given by code point.
"""
from datetime import datetime
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import capabilities, client, pack_service
from app.integrations.pack_service import Issue, PackStatus, Status
from app.tenancy import cli, db
from tests.test_integrations_capabilities_db import CATALOG
from tests.test_integrations_capability_cli_db import KEY, _connect, _insert, _ok, _rows
from tests.test_integrations_cli import ACTOR, NAMED, SLUG, URL, Engine, _cli, _joined
from tests.test_integrations_client import Recorder, reply
from tests.test_migrations import at_head, bot_row, tenant_row
from tests.test_webchat_channel_migration import webchat_row

ESCAPE = _joined(0x1B, "[31m")
SHOWN_ESCAPE = "\\u001b[31m"


@pytest.fixture
def engine(monkeypatch):
    """The instance checked and the database reached only through test_integrations_cli.py's `Engine` stand-in."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    made = Engine()
    with patch.object(db, "engine_from_url", return_value=made), patch.object(cli, "_check_instance"):
        yield made


def _pack(**overrides) -> PackStatus:
    values = dict(
        pack="catalog", expected=True, in_manifest=True, ready=False, result="failed",
        ran_at=datetime(2026, 12, 30, 9, 0, 0), void=None, open=(), issues=(),
    )
    return PackStatus(**{**values, **overrides})


def _status(*pack_statuses, **overrides) -> Status:
    values = dict(
        integration_id=7, public_id="ig_" + "a" * 24, kind="shop", expected_packs=("catalog",),
        allowed_restricted=None, manifest_read=True, issues=(), packs=pack_statuses,
    )
    return Status(**{**values, **overrides})


def _packs_printed(monkeypatch, status) -> tuple[int, str, str]:
    with patch.object(pack_service, "pack_status", return_value=status):
        return _cli(monkeypatch, cli.INTEGRATION, "packs", *NAMED)


# --- the arguments


@pytest.mark.parametrize(
    ("name", "listed"), [("set-packs", ["--pack", "catalog"]), ("set-restricted", ["--category", "alcohol"])]
)
def test_a_list_or_none_is_given_never_both_nor_neither(monkeypatch, name, listed):
    parser = cli.build_parser()
    common = [cli.INTEGRATION, name, "--actor", ACTOR, *NAMED]

    assert parser.parse_args([*common, "--none"]).none is True
    for wrong in ([], [*listed, "--none"]):
        code, out, err = _cli(monkeypatch, *common, *wrong)
        assert code == cli.USAGE_ERROR


@pytest.mark.parametrize(
    ("name", "operation"),
    [("set-packs", pack_service.set_expected_packs), ("set-restricted", pack_service.set_allowed_restricted)],
)
def test_each_write_is_its_operation_and_none_is_an_empty_list(name, operation):
    parser = cli.build_parser()

    args = parser.parse_args([cli.INTEGRATION, name, "--actor", ACTOR, *NAMED, "--none"])

    assert args.command.operation is operation
    assert cli._listed(args.pack if name == "set-packs" else args.category) == []


def test_link_hosts_are_given_or_cleared_never_both_nor_neither(monkeypatch):
    parser = cli.build_parser()
    common = [cli.INTEGRATION, "set-link-hosts", "--actor", ACTOR, *NAMED]

    args = parser.parse_args([*common, "--host", "shop.example.com", "--host", "pay.example.com"])
    assert args.command.operation is pack_service.set_link_hosts
    assert (args.host, args.clear) == (["shop.example.com", "pay.example.com"], False)
    args = parser.parse_args([*common, "--clear"])
    assert (cli._listed(args.host), args.clear) == ([], True)
    for wrong in ([], ["--host", "shop.example.com", "--clear"]):
        code, out, err = _cli(monkeypatch, *common, *wrong)
        assert code == cli.USAGE_ERROR


def test_packs_prints_the_link_hosts(monkeypatch, engine):
    code, out, err = _packs_printed(monkeypatch, _status(_pack(), link_hosts=("pay.example.com", "shop.example.com")))
    assert "link hosts: pay.example.com, shop.example.com" in out

    code, out, err = _packs_printed(monkeypatch, _status(_pack()))
    assert "link hosts: none registered" in out


def test_the_ordering_packs_two_reasons_are_printed_with_both_explanations(monkeypatch, engine):
    issues = tuple(Issue(code, {"pack": "ordering"}) for code in capabilities.ORDERING_NEEDS)
    status = _status(_pack(pack="ordering", issues=issues), expected_packs=("catalog", "ordering"))

    code, out, err = _packs_printed(monkeypatch, status)

    assert (code, err) == (cli.OK, "")
    lines = [line.strip() for line in out.splitlines()]
    for issue in issues:
        explained = pack_service.explain(issue)
        assert f"! {issue.code}  pack=ordering" in lines
        assert f"zh: {explained.zh}" in lines and f"en: {explained.en}" in lines


@pytest.mark.parametrize("name", ["set-packs", "set-restricted", "set-link-hosts", "packs"])
def test_the_help_says_what_to_give(monkeypatch, name):
    code, out, err = _cli(monkeypatch, cli.INTEGRATION, name, "--help")

    said = " ".join(out.split())
    assert code == cli.OK
    if name == "set-restricted":
        assert "--category" in said and "--none" in said and "never opened" in said
    elif name == "set-packs":
        assert "--pack" in said and "--none" in said and "catalog, orders, refunds" in said
    elif name == "set-link-hosts":
        assert "--host" in said and "--clear" in said and "1 to 5" in said and "voids the ordering pack" in said
    else:
        assert "Chinese and English" in said and "exits 0" in said


# --- what `packs` prints


def test_each_issue_is_printed_with_its_code_its_parameters_and_both_explanations(monkeypatch, engine):
    issue = Issue("role_missing", {"role": "catalog.item"})
    status = _status(_pack(issues=(issue,), open=("shop_browse",)), issues=(Issue(pack_service.EXPECTED_UNSET),))

    code, out, err = _packs_printed(monkeypatch, status)

    assert (code, err) == (cli.OK, "")
    explained = pack_service.explain(issue)
    lines = out.splitlines()
    assert "! role_missing  role=catalog.item" in [line.strip() for line in lines]
    assert f"zh: {explained.zh}" in [line.strip() for line in lines]
    assert f"en: {explained.en}" in [line.strip() for line in lines]
    assert "! expected_unset" in out
    assert "packs it should have: catalog" in out
    assert "restricted categories opened: not written yet" in out
    assert "open: shop_browse" in out
    assert "last acceptance: failed, ran 2026-12-30 09:00:00" in out


def test_what_the_business_system_wrote_is_printed_transcribed(monkeypatch, engine):
    name = _joined("shop_", 0x202E, "browse")
    issues = (
        Issue("role_twice", {"role": "catalog.browse", "capability": "shop" + ESCAPE}),
        Issue(pack_service.IGNORED, {"where": "capabilities[2]" + ESCAPE}),
    )
    status = _status(_pack(open=(name,), issues=issues))

    code, out, err = _packs_printed(monkeypatch, status)

    assert code == cli.OK
    assert ESCAPE not in out and _joined(0x202E) not in out
    assert SHOWN_ESCAPE in out and "shop_\\u202ebrowse" in out


def test_a_manifest_that_cannot_be_read_is_said_and_exits_0(monkeypatch, engine):
    status = _status(
        _pack(in_manifest=None, ready=None, void=pack_service.UNKNOWN,
              issues=(Issue(pack_service.VALIDITY_UNKNOWN, {"pack": "catalog"}),)),
        manifest_read=False, issues=(Issue(pack_service.NO_MANIFEST),),
    )

    code, out, err = _packs_printed(monkeypatch, status)

    assert (code, err) == (cli.OK, "")
    assert "manifest: cannot be read now" in out
    assert "in the manifest: not known" in out and "counts: not known now" in out
    assert "! no_manifest" in out and "! validity_unknown" in out


def test_a_run_that_no_longer_counts_says_why(monkeypatch, engine):
    code, out, err = _packs_printed(monkeypatch, _status(_pack(void="address_changed", result="passed")))

    assert "counts: no (address_changed)" in out


# --- write, read and change, against a database


@pytest.fixture
def world(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    tenant = _insert(mysql_url, "tenant", tenant_row(SLUG))
    bot = _insert(mysql_url, "bot", bot_row(tenant, "web-bot"))
    _insert(mysql_url, "channel", webchat_row(tenant, bot))
    client.reset()
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous="", chatbot_env="demo"):
        yield mysql_url
    client.reset()


def _run(monkeypatch):
    def run(*argv):
        code, out, err = _cli(monkeypatch, *argv)
        assert "Traceback" not in out + err
        return code, out, err
    return run


@pytest.mark.integration
def test_the_packs_are_written_read_and_changed(world, monkeypatch):
    run = _run(monkeypatch)

    def business(raw_manifest):
        monkeypatch.setattr(client, "_default_transport", Recorder(reply(raw=raw_manifest)))

    _connect(run, business, "shop", *CATALOG)
    write = (cli.INTEGRATION, "set-packs", "--actor", ACTOR, *NAMED)

    out = _ok(run(cli.INTEGRATION, "packs", *NAMED))
    assert "packs it should have: not written yet" in out and "! expected_unset" in out

    assert _ok(run(*write, "--pack", "orders", "--pack", "catalog")).startswith("changed ")
    out = _ok(run(cli.INTEGRATION, "packs", *NAMED))
    assert "packs it should have: catalog, orders" in out
    assert "! pack_missing  pack=orders" in out
    assert "! not_run  pack=catalog" in out
    assert pack_service.explain(Issue(pack_service.PACK_MISSING, {"pack": "orders"})).zh in out

    assert _ok(run(*write, "--pack", "catalog", "--pack", "orders")).startswith("nothing changed")
    assert _ok(run(*write, "--pack", "catalog")).startswith("changed ")
    assert "! pack_missing" not in _ok(run(cli.INTEGRATION, "packs", *NAMED))

    restrict = (cli.INTEGRATION, "set-restricted", "--actor", ACTOR, *NAMED)
    code, out, err = run(*restrict, "--category", "tobacco")
    assert (code, out) == (cli.FAILED, "") and "never sold in the chat" in err
    _ok(run(*restrict, "--category", "otc_medicine", "--category", "alcohol"))
    assert "restricted categories opened: alcohol, otc_medicine" in _ok(run(cli.INTEGRATION, "packs", *NAMED))

    assert _ok(run(*write, "--none")).startswith("changed ")
    out = _ok(run(cli.INTEGRATION, "packs", *NAMED))
    assert "packs it should have: none" in out and "! pack_unexpected  pack=catalog" in out

    actions = [row["action"] for row in _rows(world, "SELECT action FROM config_change ORDER BY id")]
    assert actions[-4:] == [
        "integration.set_expected_packs", "integration.set_expected_packs", "integration.set_allowed_restricted",
        "integration.set_expected_packs",
    ]


@pytest.mark.integration
def test_the_link_hosts_are_written_read_changed_and_cleared(world, monkeypatch):
    run = _run(monkeypatch)

    def business(raw_manifest):
        monkeypatch.setattr(client, "_default_transport", Recorder(reply(raw=raw_manifest)))

    _connect(run, business, "shop", *CATALOG)
    write = (cli.INTEGRATION, "set-link-hosts", "--actor", ACTOR, *NAMED)
    assert "link hosts: none registered" in _ok(run(cli.INTEGRATION, "packs", *NAMED))

    out = _ok(run(*write, "--host", "shop.example.com", "--host", "pay.example.com", "--host", "shop.example.com"))
    assert out.startswith("changed ") and "link hosts registered pay.example.com, shop.example.com" in out
    assert "link hosts: pay.example.com, shop.example.com" in _ok(run(cli.INTEGRATION, "packs", *NAMED))

    assert _ok(run(*write, "--host", "pay.example.com", "--host", "shop.example.com")).startswith("nothing changed")
    code, out, err = run(*write, "--host", "https://shop.example.com/cart")
    assert (code, out) == (cli.FAILED, "") and "a web address" in err
    code, out, err = run(*write, "--host", "Shop.example.com")
    assert (code, out) == (cli.FAILED, "") and "not lowercase" in err

    assert _ok(run(*write, "--host", "shop.example.com")).startswith("changed ")
    assert "link hosts: shop.example.com" in _ok(run(cli.INTEGRATION, "packs", *NAMED))

    out = _ok(run(*write, "--clear"))
    assert out.startswith("changed ") and "link hosts cleared" in out
    assert "link hosts: none registered" in _ok(run(cli.INTEGRATION, "packs", *NAMED))
    assert _ok(run(*write, "--clear")).startswith("nothing changed")

    actions = [row["action"] for row in _rows(world, "SELECT action FROM config_change ORDER BY id")]
    assert actions[-3:] == ["integration.set_link_hosts"] * 3
