"""The integration commands against a database (CHAT-TASK-189).

DESIGN_INTEGRATION.md 3.1 and 15.10: an integration made, given its keys,
checked, enabled and disabled from the command line, calling `main` in-process
on a database migrated to head as the demo instance. The business system is the
client tests' stand-in transport, put in place of the real one, so nothing
leaves this machine. Standard output is taken for a terminal where a key is
generated, and the keys are plain example values, so each output can be
searched for them. Every test here is marked `integration`.
"""
import base64
import io
import json
import secrets
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.integrations import client, signing
from app.integrations import service as integrations
from app.tenancy import cli, vault
from tests.test_business_systems_migration import action_row
from tests.test_integrations_client import MANIFEST, Recorder, reply
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([5]) * 32).decode()
ACTOR = "kelvin"
SLUG = "acuven"
NAMED = ("--slug", SLUG, "--kind", "shop")
# What generate_key makes, in turn, in place of secrets.token_urlsafe.
GENERATED = ["example-outbound-key-one-maple", "example-inbound-key-one-cedar", "example-outbound-key-two-birch"]


@pytest.fixture
def world(mysql_url, monkeypatch):
    """The demo instance's database at head with a tenant, its bot and web chat channel; the ids."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    conn = raw(mysql_url)
    try:
        tenant = insert(conn, "tenant", tenant_row(SLUG))
        bot = insert(conn, "bot", bot_row(tenant, "web-bot"))
        channel = insert(conn, "channel", webchat_row(tenant, bot))
    finally:
        conn.close()
    made = iter(GENERATED)
    keys = SimpleNamespace(token_urlsafe=lambda size: next(made), token_hex=secrets.token_hex)
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous=""), \
            patch.object(integrations, "secrets", keys):
        yield SimpleNamespace(url=mysql_url, tenant=tenant, channel=channel)


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def run(monkeypatch):
    """`main` in-process; every output kept, so the keys can be looked for in each."""
    outputs: list[tuple[tuple[str, ...], str, str]] = []

    def run(*argv, terminal=False):
        out, err = (Terminal() if terminal else io.StringIO()), io.StringIO()
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(sys, "stderr", err)
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        code = cli.main(list(argv))
        outputs.append((argv, out.getvalue(), err.getvalue()))
        return code, out.getvalue(), err.getvalue()

    run.outputs = outputs
    yield run
    for argv, out, err in outputs:
        assert "Traceback" not in out + err


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _integration(url) -> dict:
    (row,) = _rows(url, "SELECT * FROM integration")
    return row


def _keys(url) -> dict[tuple[str, int], str]:
    return {(row["direction"], row["key_version"]): row["status"] for row in _rows(url, "SELECT * FROM integration_key")}


def _everything(url) -> dict:
    return {table: _rows(url, f"SELECT * FROM {table} ORDER BY id") for table in ("integration", "integration_key", "config_change")}


def _ok(run, *argv, terminal=False) -> str:
    code, out, err = run(*argv, terminal=terminal)
    assert (code, err) == (cli.OK, ""), err
    return out


def _create(run) -> str:
    return _ok(
        run, "integration", "create", "--actor", ACTOR, *NAMED, "--name", "Example shop",
        "--base-url", "https://shop.example.com", "--tenant-ref", "tenant-apple",
    )


def _generate(run, direction, terminal=True):
    return run("integration", "generate-key", "--actor", ACTOR, *NAMED, "--direction", direction, terminal=terminal)


def _check(run, *answers):
    business_system = Recorder(*answers)
    with patch.object(client, "_default_transport", business_system):
        code, out, err = run("integration", "check", *NAMED)
    return code, out, err, business_system


def _set_status(run, status):
    return run("integration", "set-status", "--actor", ACTOR, *NAMED, "--status", status)


def test_an_integration_made_keyed_checked_enabled_and_disabled_from_the_command_line(world, run):
    out = _create(run)
    made = _integration(world.url)
    assert f"public id {made['public_id']}" in out
    assert made["status"] == "disabled" and made["kind"] == "shop" and made["tenant_ref"] == "tenant-apple"

    # Not yet: no key, no manifest, never checked; every one named.
    code, out, err = _set_status(run, "active")
    assert code == cli.FAILED
    assert "no manifest" in err and "not been checked" in err
    assert "no current outbound key" in err and "no current inbound key" in err

    # A key goes to a terminal only, refused before the database.
    before = _everything(world.url)
    code, out, err = _generate(run, "outbound", terminal=False)
    assert code == cli.FAILED and "not a terminal" in err and out == ""
    assert _everything(world.url) == before

    out = _ok(run, "integration", "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound", terminal=True)
    assert out.count(GENERATED[0]) == 1
    assert f"public id {made['public_id']}, outbound key version 1" in out
    (stored,) = _rows(world.url, "SELECT * FROM integration_key WHERE direction = 'outbound'")
    assert vault.decrypt(stored["secret_enc"], table="integration_key", column="secret_enc").plaintext == GENERATED[0]
    out = _ok(run, "integration", "generate-key", "--actor", ACTOR, *NAMED, "--direction", "inbound", terminal=True)
    assert out.count(GENERATED[1]) == 1 and "inbound key version 1" in out
    assert _keys(world.url) == {("outbound", 1): "current", ("inbound", 1): "current"}

    # The business system's manifest, fetched now and signed with the outbound key.
    code, out, err, business_system = _check(run, reply(body=MANIFEST))
    assert (code, err) == (cli.OK, ""), err
    assert "1 capabilities" in out and "added since the last good manifest: shop_order_status" in out
    assert "removed since the last good manifest: none" in out
    (request,) = business_system.requests
    assert request.method == "GET" and request.url.path.endswith("/manifest")
    assert request.headers[signing.API_KEY_HEADER] == made["public_id"]
    assert request.headers[signing.KEY_VERSION_HEADER] == "1"
    checked = _integration(world.url)
    assert checked["checked_at"] is not None and checked["check_error"] is None and checked["manifest"] is not None

    out = _ok(run, "integration", "list", "--slug", SLUG)
    assert "outbound 1 current" in out and "inbound 1 current" in out and "status=disabled" in out

    out = _ok(run, *("integration", "set-status", "--actor", ACTOR, *NAMED, "--status", "active"))
    assert "changed the shop integration" in out
    assert _integration(world.url)["status"] == "active"

    # The address only moves while disabled.
    code, out, err = run("integration", "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new-shop.example.com")
    assert code == cli.FAILED and "disable it first" in err

    out = _ok(run, "integration", "set-status", "--actor", ACTOR, *NAMED, "--status", "disabled")
    assert "changed the shop integration" in out
    assert _integration(world.url)["status"] == "disabled"

    actions = [row["action"] for row in _rows(world.url, "SELECT action FROM config_change ORDER BY id")]
    assert actions == [
        "integration.create",
        "integration.generate_key",
        "integration.generate_key",
        "integration.set_status",
        "integration.set_status",
    ]
    # Each key in its own output once, and in nothing else: no other output, no error, no help, no record.
    for argv in (
        ("--help",), ("integration", "--help"),
        *(("integration", name, "--help") for name in ("generate-key", "list", "check", "revoke-key")),
    ):
        run(*argv)
    records = json.dumps(_rows(world.url, "SELECT * FROM config_change"), default=str)
    for key in GENERATED[:2]:
        assert key not in records
        assert sum((out + err).count(key) for _argv, out, err in run.outputs) == 1


def _enabled_once(world, run) -> None:
    """Made, keyed and checked, then enabled and disabled again; the outputs kept by `run`."""
    _create(run)
    _generate(run, "outbound")
    _generate(run, "inbound")
    assert _check(run, reply(body=MANIFEST))[0] == cli.OK
    assert _set_status(run, "active")[0] == cli.OK
    assert _set_status(run, "disabled")[0] == cli.OK


def test_a_new_address_after_a_members_write_needs_same_system(world, run):
    _enabled_once(world, run)
    made = _integration(world.url)
    conn = raw(world.url)
    try:
        # A member's card, long expired: nothing waits, but a member has written through it.
        insert(conn, "business_action", action_row(world.tenant, made["id"], world.channel, "invocation-cli-1"))
    finally:
        conn.close()
    before = _everything(world.url)

    move = ("integration", "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new-shop.example.com")
    code, out, err = run(*move)
    assert code == cli.FAILED
    assert "run the command again with --same-system" in err
    assert "never give --same-system for another system" in err and "connect that one under a new tenant" in err
    assert _everything(world.url) == before

    out = _ok(run, *move, "--same-system")
    assert "check is cleared" in out and "integration check" in out
    moved = _integration(world.url)
    assert moved["base_url"] == "https://new-shop.example.com"
    assert moved["checked_at"] is None and moved["manifest"] is not None


def test_a_check_that_failed_says_why_exits_1_and_keeps_the_manifest(world, run):
    _enabled_once(world, run)
    kept = _integration(world.url)["manifest"]

    code, out, err, _business_system = _check(run, reply(404))
    assert code == cli.FAILED
    assert "error no_manifest" in out and "404" in out
    row = _integration(world.url)
    assert row["check_error"] == "no_manifest" and row["manifest"] == kept

    broken = {**MANIFEST, "capabilities": [{**MANIFEST["capabilities"][0], "name": "Shop_Order"}]}
    code, out, err, _business_system = _check(run, reply(body=broken))
    assert code == cli.FAILED
    assert "error manifest_" in out and "at capabilities[0]" in out and "15.3" in out
    assert _integration(world.url)["check_error"].startswith("manifest_")
    assert _integration(world.url)["manifest"] == kept

    # Recovered: the error cleared.
    code, out, err, _business_system = _check(run, reply(body=MANIFEST))
    assert code == cli.OK and "added since the last good manifest: none" in out
    assert _integration(world.url)["check_error"] is None


def test_keys_switched_and_revoked_from_the_command_line(world, run):
    _create(run)
    _generate(run, "outbound")
    _generate(run, "inbound")

    # The only inbound key is not revoked.
    before = _everything(world.url)
    code, out, err = run("integration", "revoke-key", "--actor", ACTOR, *NAMED, "--direction", "inbound", "--key-version", "1")
    assert code == cli.FAILED and "is the only one" in err
    assert _everything(world.url) == before

    code, out, err = _generate(run, "outbound")
    assert code == cli.OK and out.count(GENERATED[2]) == 1 and "switch-key" in out
    assert _keys(world.url)[("outbound", 2)] == "next"

    out = _ok(run, "integration", "switch-key", "--actor", ACTOR, *NAMED)
    assert "changed the shop integration" in out
    assert _keys(world.url) == {("outbound", 1): "revoked", ("outbound", 2): "current", ("inbound", 1): "current"}
    (revoked,) = _rows(world.url, "SELECT secret_enc FROM integration_key WHERE direction = 'outbound' AND key_version = 1")
    assert revoked["secret_enc"] is None

    out = _ok(run, "integration", "list", "--slug", SLUG)
    assert "outbound 1 revoked" in out and "outbound 2 current" in out
    for key in GENERATED:
        assert key not in out
    for key in GENERATED:
        assert sum((out + err).count(key) for _argv, out, err in run.outputs) == 1
