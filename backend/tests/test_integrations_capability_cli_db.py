"""The `capability` operator commands and the web chat channels' identity key commands (CHAT-TASK-190)
against a database.

DESIGN_INTEGRATION.md 3.1, 15.8 to 15.10. Every test here is marked
`integration` and starts, as test_integrations_cli_db.py's do, from a database
migrated to head as the demo instance, with a tenant, its bot and its web chat
channel written straight in. An integration is made, keyed and checked with
the commands themselves; the business system is the client tests' stand-in
transport, which answers from a list and touches no network. `main` is called
in-process, its standard output a terminal unless the test says otherwise.
Names, addresses and keys are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import base64
import io
import json
import logging
from dataclasses import dataclass
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.integrations import capabilities, client
from app.tenancy import cli, vault
from tests.test_business_systems_migration import action_row
from tests.test_integrations_capabilities_db import (
    BROWSE_NAME,
    CATALOG,
    ORDERS,
    ORDERS_NAME,
    REFUND,
    REFUND_NAME,
    SEARCH,
    SEARCH_NAME,
)
from tests.test_integrations_capabilities_db import manifest as manifest_of
from tests.test_integrations_cli import _cli
from tests.test_integrations_client import Recorder, reply
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_webchat_channel_migration import SITE_KEY, webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([6]) * 32).decode()
ACTOR = "kelvin"
SLUG = "acuven"
WRONG_CODE = "0123456789ab"


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int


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


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in ("integration", "integration_capability", "channel", "config_change")
    }


@pytest.fixture
def world(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    tenant = _insert(mysql_url, "tenant", tenant_row(SLUG))
    bot = _insert(mysql_url, "bot", bot_row(tenant, "web-bot"))
    channel = _insert(mysql_url, "channel", webchat_row(tenant, bot))
    client.reset()
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous="", chatbot_env="demo"):
        yield World(mysql_url, tenant, channel)
    client.reset()


@pytest.fixture
def business(monkeypatch):
    """The business system: each call sets the manifest it answers with."""

    def answering(raw_manifest: bytes) -> None:
        monkeypatch.setattr(client, "_default_transport", Recorder(reply(raw=raw_manifest)))

    return answering


@pytest.fixture
def run(monkeypatch):
    """`_cli` for these tests, keeping every output so the keys can be counted in all of them."""
    outputs: list[str] = []

    def run(*argv, terminal=True):
        code, out, err = _cli(monkeypatch, *argv, stdout=None if terminal else io.StringIO())
        outputs.extend([out, err])
        return code, out, err

    run.outputs = outputs
    yield run
    for text in outputs:
        assert "Traceback" not in text


def _line(out, label) -> str:
    return next(line[len(label) + 2:] for line in out.splitlines() if line.startswith(f"{label}: "))


def _named(kind) -> tuple[str, ...]:
    return ("--slug", SLUG, "--kind", kind)


def _ok(ran) -> str:
    code, out, err = ran
    assert (code, err) == (cli.OK, ""), err
    return out


def _connect(run, business, kind, *listed) -> str:
    """An integration of `kind` made, given an outbound key and checked against a manifest listing `listed`."""
    out = _ok(run(
        cli.INTEGRATION, "create", "--actor", ACTOR, *_named(kind), "--name", f"Example {kind}",
        "--base-url", f"https://{kind}.example.com", "--tenant-ref", "tenant-apple",
    ))
    _ok(run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *_named(kind), "--direction", "outbound"))
    business(manifest_of(*listed, kind=kind))
    _ok(run(cli.INTEGRATION, "check", *_named(kind)))
    return _line(out, "public id")


def _open(run, kind, name, *more, outside_packs=True):
    """`capability open`; with a review code, --outside-packs said unless told not to, as these take no role."""
    said = ("--outside-packs",) if outside_packs and "--review-code" in more else ()
    return run(cli.CAPABILITY, "open", "--actor", ACTOR, *_named(kind), "--name", name, *more, *said)


def _review(run, kind, name) -> tuple[str, str]:
    """What `open` prints without a review code, and that code; it exits 1."""
    code, out, err = _open(run, kind, name)
    assert (code, err) == (cli.FAILED, ""), err
    return out, _line(out, "review_code")


def _capabilities(url) -> dict[str, dict]:
    return {row["name"]: row for row in _rows(url, "SELECT * FROM integration_capability ORDER BY id")}


def _records(url, target_type) -> list[dict]:
    return _rows(url, "SELECT * FROM config_change WHERE target_type = %s ORDER BY id", (target_type,))


def test_a_capability_listed_opened_tightened_and_closed_from_the_command_line(world, run, business):
    _connect(run, business, "shop", REFUND, ORDERS, SEARCH)

    out = _ok(run(cli.CAPABILITY, "list", *_named("shop")))
    lines = out.splitlines()
    for name in (REFUND_NAME, ORDERS_NAME, SEARCH_NAME):
        assert any(line.startswith(f"{name}  not open") for line in lines), name
    assert capabilities.NOT_OPEN in out and capabilities.INTEGRATION_DISABLED in out
    assert capabilities.NOT_MEMBER_SYSTEM in out

    # Printed for review, nothing written.
    before = _everything(world.url)
    shown, code = _review(run, "shop", REFUND_NAME)
    lines = shown.splitlines()
    assert "title: en=Request a refund  zh=申请退款" in lines
    assert "description: Ask for a refund of one order." in lines
    assert "risk: write_low" in lines and "requires_customer: false" in lines
    # The schema as written: its properties' descriptions, which the model reads too.
    assert "The order's number" in _line(shown, "input_schema")
    assert _everything(world.url) == before

    code_, out, err = _open(run, "shop", REFUND_NAME, "--review-code", WRONG_CODE)
    assert code_ == cli.FAILED and "is not that of" in err and out == ""
    assert _everything(world.url) == before

    out = _ok(_open(run, "shop", REFUND_NAME, "--review-code", code, "--tightened"))
    assert "open, tightened, level write_confirm" in out
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["tightened"], row["opened_risk"]) == (1, 1, "write_confirm")

    tighten = (cli.CAPABILITY, "set-tightened", "--actor", ACTOR, *_named("shop"), "--name", REFUND_NAME)
    assert _ok(run(*tighten, "--tightened", "false")).startswith("changed")
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["tightened"], row["opened_risk"]) == (1, 0, "write_low")
    assert _ok(run(*tighten, "--tightened", "false")).startswith("nothing changed")

    close = (cli.CAPABILITY, "close", "--actor", ACTOR, *_named("shop"), "--name", REFUND_NAME)
    assert _ok(run(*close)).startswith("changed")
    assert _capabilities(world.url)[REFUND_NAME]["enabled"] == 0
    assert _ok(run(*close)).startswith("nothing changed")
    lines = _ok(run(cli.CAPABILITY, "list", *_named("shop"))).splitlines()
    assert any(line.startswith(f"{REFUND_NAME}  not open") for line in lines)

    records = _records(world.url, "integration_capability")
    assert [record["action"] for record in records] == [
        "integration_capability.open", "integration_capability.set_tightened", "integration_capability.close",
    ]
    assert {record["actor"] for record in records} == {ACTOR}
    assert json.loads(records[0]["changes"])["review_code"] == code


def test_a_member_capability_reminds_of_the_token_when_printed_and_when_opened(world, run, business):
    _connect(run, business, "shop", ORDERS)

    shown, code = _review(run, "shop", ORDERS_NAME)
    assert capabilities.TOKEN_REMINDER in shown
    out = _ok(_open(run, "shop", ORDERS_NAME, "--review-code", code))
    assert capabilities.TOKEN_REMINDER in out
    row = _capabilities(world.url)[ORDERS_NAME]
    assert (row["enabled"], row["opened_requires_customer"]) == (1, 1)


def test_another_integration_knowing_the_members_is_named_with_what_to_close_first(world, run, business):
    shop = _connect(run, business, "shop", ORDERS)
    _connect(run, business, "crm", ORDERS)
    _, code = _review(run, "shop", ORDERS_NAME)
    _ok(_open(run, "shop", ORDERS_NAME, "--review-code", code))
    before = _everything(world.url)

    shown, crm_code = _review(run, "crm", "crm_order_status")
    said = " ".join(shown.split())
    assert f"the shop integration {shop} ({ORDERS_NAME}) knows the tenant's members already" in said
    assert "close those capabilities first" in said and capabilities.TOKEN_REMINDER in said

    code_, out, err = _open(run, "crm", "crm_order_status", "--review-code", crm_code)

    assert code_ == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert f"the shop integration {shop} ({ORDERS_NAME})" in said and "close those capabilities first" in said
    assert capabilities.TOKEN_REMINDER in said
    assert _everything(world.url) == before


def test_a_new_member_system_after_members_wrote_needs_same_members(world, run, business):
    _connect(run, business, "shop", ORDERS)
    [integration] = _rows(world.url, "SELECT id FROM integration")
    _insert(world.url, "business_action", action_row(
        world.tenant, integration["id"], world.channel, "invocation-1", status="done",
        sent_at="2026-12-05 12:00:00.000", subject="member-green-tree",
    ))

    shown, code = _review(run, "shop", ORDERS_NAME)
    said = " ".join(shown.split())
    assert "--same-members:" in said and "Never for a system whose member numbers are another set" in said
    assert capabilities.TOKEN_REMINDER in said
    before = _everything(world.url)

    code_, out, err = _open(run, "shop", ORDERS_NAME, "--review-code", code)

    assert code_ == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert "run the command again with --same-members" in said and "new tenant" in said
    assert _everything(world.url) == before

    out = _ok(_open(run, "shop", ORDERS_NAME, "--review-code", code, "--same-members"))
    assert capabilities.TOKEN_REMINDER in out
    assert json.loads(_records(world.url, "integration_capability")[-1]["changes"])["same_members"] is True


def test_one_with_no_role_is_opened_from_the_command_line_only_with_outside_packs(world, run, business):
    _connect(run, business, "shop", SEARCH)

    shown, code = _review(run, "shop", SEARCH_NAME)
    assert "role: -" in shown.splitlines() and "pack: -" in shown.splitlines()
    assert "--outside-packs: say that this capability is a function" in " ".join(shown.split())
    before = _everything(world.url)

    code_, out, err = _open(run, "shop", SEARCH_NAME, "--review-code", code, outside_packs=False)

    assert code_ == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert "(outside_packs)" in said and "run the command again with --outside-packs" in said
    assert _everything(world.url) == before

    out = _ok(_open(run, "shop", SEARCH_NAME, "--review-code", code))
    assert f"config_change records that {ACTOR} said so" in out
    [record] = _records(world.url, "integration_capability")
    assert record["actor"] == ACTOR and json.loads(record["changes"])["outside_packs"] is True
    assert _capabilities(world.url)[SEARCH_NAME]["opened_role"] is None


def test_one_with_a_role_whose_pack_never_ran_is_listed_and_refused_from_the_command_line(world, run, business):
    _connect(run, business, "shop", *CATALOG)

    lines = _ok(run(cli.CAPABILITY, "list", *_named("shop"))).splitlines()
    assert "    role=catalog.browse  pack=catalog  opened_role=-" in lines
    assert any(line.startswith(f"    cannot be opened now: {capabilities.NOT_RUN} (") for line in lines)
    _, code = _review(run, "shop", BROWSE_NAME)
    before = _everything(world.url)

    code_, out, err = _open(run, "shop", BROWSE_NAME, "--review-code", code, outside_packs=False)
    assert code_ == cli.FAILED and out == "" and f"cannot be opened now ({capabilities.NOT_RUN})" in err
    code_, out, err = _open(run, "shop", BROWSE_NAME, "--review-code", code)
    assert code_ == cli.FAILED and "outside_packs is said only of a capability that takes no role" in err
    assert _everything(world.url) == before


def _opened(sealed, column) -> str:
    return vault.decrypt(bytes(sealed), table="channel", column=column).plaintext


def _keys(url) -> tuple:
    [row] = _rows(url, "SELECT identity_key_enc, identity_key_previous_enc FROM channel")
    return row["identity_key_enc"], row["identity_key_previous_enc"]


def test_an_identity_key_generated_shown_once_and_revoked_from_the_command_line(world, run, caplog):
    caplog.set_level(logging.DEBUG)
    generate = (cli.WEB_CHANNEL, "generate-identity-key", "--actor", ACTOR, "--site-key", SITE_KEY)
    revoke = (cli.WEB_CHANNEL, "revoke-identity-key", "--actor", ACTOR, "--site-key", SITE_KEY, "--which")

    before = _everything(world.url)
    code, out, err = run(*generate, terminal=False)
    assert code == cli.FAILED and "not a terminal" in err and out == ""
    assert _everything(world.url) == before

    shown_first = _ok(run(*generate))
    first = _line(shown_first, "key")
    assert f"site_key: {SITE_KEY}" in shown_first.splitlines() and "shown this once only" in shown_first
    current, previous = _keys(world.url)
    assert _opened(current, "identity_key_enc") == first and previous is None

    shown_second = _ok(run(*generate))
    second = _line(shown_second, "key")
    assert "--which previous" in shown_second
    current, previous = _keys(world.url)
    assert _opened(current, "identity_key_enc") == second
    assert _opened(previous, "identity_key_previous_enc") == first

    before = _everything(world.url)
    code, out, err = run(*generate)
    assert code == cli.FAILED and "has a previous identity key still" in err and out == ""
    assert _everything(world.url) == before

    _ok(run(*revoke, "previous"))
    current, previous = _keys(world.url)
    assert _opened(current, "identity_key_enc") == second and previous is None
    _ok(run(*revoke, "current"))
    assert _keys(world.url) == (None, None)
    before = _everything(world.url)
    code, out, err = run(*revoke, "current")
    assert code == cli.FAILED and "it knows no members" in err
    assert _everything(world.url) == before

    assert [record["action"] for record in _records(world.url, "channel")] == [
        "channel.generate_identity_key", "channel.generate_identity_key",
        "channel.revoke_identity_key", "channel.revoke_identity_key",
    ]
    # Each key is in the one output that showed it, and nowhere else: no other output, error, log line or record.
    for secret, shown in ((first, shown_first), (second, shown_second)):
        assert shown.count(secret) == 1
        assert sum(text.count(secret) for text in run.outputs) == 1
        assert secret not in caplog.text
        assert all(secret not in str(row) for row in _rows(world.url, "SELECT * FROM config_change"))
