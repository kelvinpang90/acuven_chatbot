"""The `integration` operator commands against a database (CHAT-TASK-189).

DESIGN_INTEGRATION.md 3.1 and 15.10: an integration made, given its keys,
checked, enabled and disabled from the command line, calling `main` in-process
on the database migrated to head as the demo instance. The business system is
the client tests' stand-in transport, patched in as the client's default, so
no request leaves the process. Standard output is taken for a terminal where a
key is generated. Every output is kept, so that each key printed can be shown
to appear in no other output, and not in config_change.

Marked integration: CI's integration job runs these (see conftest's `mysql_url`).
"""
import base64
import io
import json
import sys
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.integrations import client
from app.tenancy import cli, vault
from tests.test_business_systems_migration import action_row
from tests.test_integrations_client import MANIFEST_OK, Recorder, reply
from tests.test_migrations import MOMENT, at_head, bot_row, insert, raw
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([5]) * 32).decode()
ACTOR = "kelvin"
SLUG = "acuven"
WHERE = ("--slug", SLUG, "--kind", "shop")


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous=""):
        yield mysql_url


@pytest.fixture
def outputs():
    return []


@pytest.fixture
def run(capsys, monkeypatch, outputs):
    def run(*argv, terminal=False):
        capsys.readouterr()
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        with patch.object(cli, "_stdout_is_terminal", return_value=terminal):
            code = cli.main(list(argv))
        out, err = capsys.readouterr()
        outputs.append((argv, out, err))
        assert "Traceback" not in out + err
        return code, out, err

    return run


@pytest.fixture
def business_system():
    """The stand-in business system: answers the manifest from `answers`, set by the test."""
    recorder = Recorder(reply(500))
    with patch.object(client, "_default_transport", recorder):
        yield recorder


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _ok(result):
    code, out, err = result
    assert (code, err) == (cli.OK, ""), err
    return out


def _secret_of(out: str) -> str:
    lines = out.splitlines()
    [at] = [index for index, line in enumerate(lines) if line.startswith("key, ")]
    return lines[at + 1]


def _generate(run, direction) -> tuple[str, str]:
    out = _ok(run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", direction, terminal=True))
    return _secret_of(out), out


def _opened(sealed) -> str:
    return vault.decrypt(bytes(sealed), table="integration_key", column="secret_enc").plaintext


def _integration(url) -> dict:
    [row] = _rows(url, "SELECT * FROM integration")
    return row


def _keys(url) -> list[dict]:
    return _rows(url, "SELECT * FROM integration_key ORDER BY direction, key_version")


def _set_status(run, status):
    return run(cli.INTEGRATION, "set-status", "--actor", ACTOR, *WHERE, "--status", status)


def _create(run):
    _ok(run(
        "tenant", "create", "--actor", ACTOR, "--slug", SLUG, "--name", "Acuven Retail",
        "--kind", "customer", "--default-handover", "workbench",
    ))
    return _ok(run(
        cli.INTEGRATION, "create", "--actor", ACTOR, *WHERE, "--name", "Example shop",
        "--base-url", "https://shop.example.com", "--tenant-ref", "tenant-apple",
    ))


def test_an_integration_made_keyed_checked_enabled_and_disabled_from_the_command_line(
    migrated, run, outputs, business_system
):
    out = _create(run)
    made = _integration(migrated)
    assert f"public id {made['public_id']}" in out and made["status"] == "disabled"

    # Not a terminal: refused, nothing generated.
    code, out, err = run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *WHERE, "--direction", "outbound")
    assert code == cli.FAILED and out == "" and "not a terminal" in err
    assert _keys(migrated) == []

    outbound, out = _generate(run, "outbound")
    assert f"public id {made['public_id']}" in out and "key version 1" in out and cli.KEY_SHOWN_ONCE in out
    inbound, out = _generate(run, "inbound")
    assert "key version 1" in out
    keys = _keys(migrated)
    assert [(key["direction"], key["key_version"], key["status"]) for key in keys] == [
        ("inbound", 1, "current"), ("outbound", 1, "current"),
    ]
    assert _opened(keys[0]["secret_enc"]) == inbound and _opened(keys[1]["secret_enc"]) == outbound

    # Not checked yet: enabling is refused, saying what is missing.
    code, out, err = _set_status(run, "active")
    assert code == cli.FAILED and "cannot be enabled" in err and "fetch" in err
    assert _integration(migrated)["status"] == "disabled"

    business_system.answers = [MANIFEST_OK]
    out = _ok(run(cli.INTEGRATION, "check", *WHERE))
    assert "1 capabilities" in out and "added since the last good manifest: shop_order_status" in out
    [request] = business_system.requests
    assert request.url.path == "/acuven-support/v1/manifest"
    assert request.headers["X-Acuven-Api-Key"] == made["public_id"]
    assert request.headers["X-Acuven-Key-Version"] == "1"
    checked = _integration(migrated)
    assert checked["checked_at"] is not None and checked["check_error"] is None and checked["manifest"] is not None

    assert "changed" in _ok(_set_status(run, "active"))
    assert _integration(migrated)["status"] == "active"
    out = _ok(run(cli.INTEGRATION, "list", "--slug", SLUG))
    assert "status=active" in out and "keys: outbound 1 current; inbound 1 current" in out

    # A second check the business system refuses: said, exit 1, the manifest kept.
    business_system.answers = [reply(404)]
    code, out, err = run(cli.INTEGRATION, "check", *WHERE)
    assert code == cli.FAILED and "failed: no_manifest" in out
    after = _integration(migrated)
    assert after["check_error"] == "no_manifest" and after["manifest"] == checked["manifest"]

    assert "changed" in _ok(_set_status(run, "disabled"))
    assert _integration(migrated)["status"] == "disabled"
    assert _ok(_set_status(run, "disabled")).startswith("nothing changed")

    # Each key is in its own generate-key's output, once, and in no other output nor in config_change.
    for secret in (outbound, inbound):
        shown = [argv for argv, out, err in outputs if secret in out + err]
        assert len(shown) == 1 and "generate-key" in shown[0]
        assert sum((out + err).count(secret) for argv, out, err in outputs) == 1
    changes = json.dumps([row["changes"] for row in _rows(migrated, "SELECT changes FROM config_change")])
    assert outbound not in changes and inbound not in changes
    actions = [row["action"] for row in _rows(migrated, "SELECT action FROM config_change ORDER BY id")]
    assert actions == [
        "tenant.create", "integration.create", "integration.generate_key", "integration.generate_key",
        "integration.set_status", "integration.set_status",
    ]


def test_keys_switched_and_revoked_from_the_command_line(migrated, run, outputs):
    _create(run)
    first, _ = _generate(run, "outbound")
    second, out = _generate(run, "outbound")
    assert "now the next one" in out and "switch-key" in out

    assert "changed" in _ok(run(cli.INTEGRATION, "switch-key", "--actor", ACTOR, *WHERE, "--direction", "outbound"))
    _generate(run, "inbound")
    _, out = _generate(run, "inbound")
    assert "--key-version 1" in out

    assert "changed" in _ok(run(
        cli.INTEGRATION, "revoke-key", "--actor", ACTOR, *WHERE, "--direction", "inbound", "--key-version", "1",
    ))
    code, out, err = run(
        cli.INTEGRATION, "revoke-key", "--actor", ACTOR, *WHERE, "--direction", "outbound", "--key-version", "2",
    )
    assert code == cli.FAILED and "only the next one can be revoked" in err

    assert [(key["direction"], key["key_version"], key["status"]) for key in _keys(migrated)] == [
        ("inbound", 1, "revoked"), ("inbound", 2, "current"), ("outbound", 1, "revoked"), ("outbound", 2, "current"),
    ]
    out = _ok(run(cli.INTEGRATION, "list", "--slug", SLUG))
    assert "keys: outbound 1 revoked, 2 current; inbound 1 revoked, 2 current" in out
    for secret in (first, second):
        assert sum((out + err).count(secret) for argv, out, err in outputs) == 1


def test_a_moved_address_after_members_wrote_needs_same_system_said(migrated, run):
    _create(run)
    tenant = _rows(migrated, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))[0]["id"]
    bot = _insert(migrated, "bot", bot_row(tenant, "web-bot"))
    channel = _insert(migrated, "channel", webchat_row(tenant, bot))
    made = _integration(migrated)
    _insert(
        migrated, "business_action",
        action_row(tenant, made["id"], channel, "invocation-member", status="done", sent_at=MOMENT, input=None),
    )

    moving = (cli.INTEGRATION, "update", "--actor", ACTOR, *WHERE, "--base-url", "https://new.example.com")
    code, out, err = run(*moving)
    assert code == cli.FAILED and out == ""
    said = " ".join(err.split())
    assert "add --same-system and run the command again" in said
    assert "do not add it when it is another system or its member numbers were made anew" in said
    assert _integration(migrated)["base_url"] == "https://shop.example.com"

    out = _ok(run(*moving, "--same-system"))
    assert out.startswith("changed") and "the last check is cleared" in out
    assert _integration(migrated)["base_url"] == "https://new.example.com"


def test_a_check_without_an_outbound_key_is_refused_and_sends_nothing(migrated, run, business_system):
    _create(run)

    code, out, err = run(cli.INTEGRATION, "check", *WHERE)

    assert code == cli.FAILED and "no current outbound key" in err
    assert business_system.made == 0
    assert _integration(migrated)["checked_at"] is None
