"""The `integration` operator commands against a database (CHAT-TASK-189).

DESIGN_INTEGRATION.md 3.1 and 15.10. Every test here is marked `integration`
and starts from a database migrated to head as the demo instance, calling
`main` in-process as test_tenancy_cli.py does. The business system is the
client tests' stand-in transport, which answers from a list and touches no
network: `fetch_manifest` is handed it. Every output is kept, so none but the
one that generated a key can be shown to carry it.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import base64
import functools
import io
import json
import sys
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.integrations import service as integrations
from app.integrations import signing
from app.tenancy import cli, vault
from tests.test_business_systems_migration import action_row
from tests.test_integrations_client import MANIFEST, MANIFEST_OK, Recorder, reply
from tests.test_migrations import at_head, bot_row, insert, raw
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([5]) * 32).decode()
ACTOR = "kelvin"
SLUG = "acuven"
SHOP = ("--slug", SLUG, "--kind", "shop")
CREATE = (
    "integration", "create", "--actor", ACTOR, *SHOP, "--name", "Example shop",
    "--base-url", "https://shop.example.com", "--tenant-ref", "tenant-apple",
)
A_DAY_AGO = "2026-12-05 12:00:00.000"


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated; MYSQL_URL and CHATBOT_ENV point at it."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous=""):
        yield mysql_url


class Runs:
    """`main` run in-process, every output kept with the command that wrote it."""

    def __init__(self, capsys, monkeypatch):
        self.capsys = capsys
        self.monkeypatch = monkeypatch
        self.outputs: list[tuple[tuple[str, ...], str, str]] = []

    def __call__(self, *argv, terminal=False, answers=None):
        self.capsys.readouterr()
        with self.monkeypatch.context() as patched:
            patched.setattr(sys, "stdin", io.StringIO(""))
            out = Terminal()
            if terminal:
                patched.setattr(sys, "stdout", out)
            if answers is not None:
                fetch = functools.partial(integrations.fetch_manifest, transport_factory=answers)
                patched.setattr(integrations, "fetch_manifest", fetch)
            code = cli.main(list(argv))
        captured = self.capsys.readouterr()
        result = (code, out.getvalue() if terminal else captured.out, captured.err)
        self.outputs.append((argv, result[1], result[2]))
        return result


@pytest.fixture
def run(capsys, monkeypatch):
    runs = Runs(capsys, monkeypatch)
    yield runs
    for argv, out, err in runs.outputs:
        assert "Traceback" not in out and "Traceback" not in err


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


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in ("integration", "integration_key", "config_change")
    }


def _tenant(run) -> None:
    code, out, err = run(
        "tenant", "create", "--actor", ACTOR, "--slug", SLUG, "--name", "Acuven Retail",
        "--kind", "customer", "--default-handover", "workbench",
    )
    assert (code, err) == (cli.OK, ""), err


def _created(run, url) -> dict:
    _tenant(run)
    code, out, err = run(*CREATE)
    assert (code, err) == (cli.OK, ""), err
    [row] = _rows(url, "SELECT * FROM integration")
    return row


def _generate(run, direction) -> str:
    code, out, err = run("integration", "generate-key", "--actor", ACTOR, *SHOP, "--direction", direction,
                         terminal=True)
    assert (code, err) == (cli.OK, ""), err
    lines = out.splitlines()
    # The key is the line after the one naming its public id and version.
    return lines[next(index for index, line in enumerate(lines) if line.startswith("public id")) + 1]


def _opened(row) -> str:
    return vault.decrypt(row["secret_enc"], table="integration_key", column="secret_enc").plaintext


def test_an_integration_made_keyed_checked_enabled_and_disabled_from_the_command_line(migrated, run):
    row = _created(run, migrated)
    assert row["status"] == "disabled"
    assert run.outputs[-1][1].startswith(
        f"created the shop integration of tenant 'acuven' (id {row['id']}), public id {row['public_id']}"
    )

    # Not yet: no manifest, no check, no key.
    code, out, err = run("integration", "set-status", "--actor", ACTOR, *SHOP, "--status", "active")
    assert code == cli.FAILED
    assert "cannot be enabled" in err and "no current outbound key" in err and "no current inbound key" in err

    # Refused at a pipe, before anything is written.
    before = _everything(migrated)
    code, out, err = run("integration", "generate-key", "--actor", ACTOR, *SHOP, "--direction", "outbound")
    assert code == cli.FAILED and "not a terminal" in err and out == ""
    assert _everything(migrated) == before

    outbound = _generate(run, "outbound")
    inbound = _generate(run, "inbound")
    keys = {key["direction"]: key for key in _rows(migrated, "SELECT * FROM integration_key")}
    assert (keys["outbound"]["key_version"], keys["outbound"]["status"]) == (1, "current")
    assert (keys["inbound"]["key_version"], keys["inbound"]["status"]) == (1, "current")
    assert _opened(keys["outbound"]) == outbound and _opened(keys["inbound"]) == inbound
    assert outbound != inbound
    shown = run.outputs[-1][1]
    assert f"public id {row['public_id']}, inbound key version 1:" in shown and "shown this once only" in shown

    # Still not: there is no manifest yet.
    code, out, err = run("integration", "set-status", "--actor", ACTOR, *SHOP, "--status", "active")
    assert code == cli.FAILED and "no manifest that can be read" in err

    answers = Recorder(MANIFEST_OK)
    code, out, err = run("integration", "check", *SHOP, answers=answers)
    assert (code, err) == (cli.OK, ""), err
    assert "the manifest was fetched and stored" in out
    assert "capabilities: 1" in out
    assert "added since the last good manifest: shop_order_status" in out
    assert "removed since the last good manifest: (none)" in out
    [request] = answers.requests
    assert request.headers[signing.API_KEY_HEADER] == row["public_id"]
    assert request.headers[signing.KEY_VERSION_HEADER] == "1"
    [checked] = _rows(migrated, "SELECT * FROM integration")
    assert checked["manifest"] is not None and checked["check_error"] is None and checked["checked_at"] is not None

    code, out, err = run("integration", "set-status", "--actor", ACTOR, *SHOP, "--status", "active")
    assert (code, err) == (cli.OK, ""), err
    assert f"changed the shop integration of tenant 'acuven': status active (id {row['id']})" in out
    assert _rows(migrated, "SELECT status FROM integration") == [{"status": "active"}]

    code, out, err = run("integration", "list", "--slug", SLUG)
    assert (code, err) == (cli.OK, ""), err
    assert f"shop  id={row['id']}  public_id={row['public_id']}  name='Example shop'  status=active" in out
    assert "keys: inbound 1 current, outbound 1 current" in out

    code, out, err = run("integration", "set-status", "--actor", ACTOR, *SHOP, "--status", "disabled")
    assert (code, err) == (cli.OK, ""), err
    assert _rows(migrated, "SELECT status FROM integration") == [{"status": "disabled"}]
    code, out, err = run("integration", "set-status", "--actor", ACTOR, *SHOP, "--status", "disabled")
    assert code == cli.OK and out.startswith("nothing changed")

    actions = [change["action"] for change in _rows(migrated, "SELECT action FROM config_change ORDER BY id")]
    assert actions == [
        "tenant.create", "integration.create", "integration.generate_key", "integration.generate_key",
        "integration.set_status", "integration.set_status",
    ]
    for change in _rows(migrated, "SELECT changes FROM config_change"):
        assert outbound not in change["changes"] and inbound not in change["changes"]

    # A check that fails says where, keeps the manifest, and exits 1.
    refused = Recorder(reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}))
    code, out, err = run("integration", "check", *SHOP, answers=refused)
    assert code == cli.FAILED
    assert "failed: manifest_kind" in out and "where: system.kind" in out
    [after] = _rows(migrated, "SELECT * FROM integration")
    assert after["check_error"] == "manifest_kind" and after["manifest"] == checked["manifest"]

    code, out, err = run("integration", "--help")
    assert code == cli.OK
    for command in cli.COMMANDS:
        if command.group == cli.INTEGRATION:
            code, out, err = run("integration", command.name, "--help")
            assert code == cli.OK

    # Each key in the one output that generated it, and in no other output, error or help.
    for secret in (outbound, inbound):
        carrying = [argv for argv, out, err in run.outputs if secret in out or secret in err]
        assert len(carrying) == 1 and carrying[0][1] == "generate-key"


def test_keys_are_switched_and_revoked_from_the_command_line(migrated, run):
    row = _created(run, migrated)
    first = _generate(run, "outbound")
    second = _generate(run, "outbound")
    assert run.outputs[-1][1].count("switch-key") == 1

    code, out, err = run("integration", "switch-key", "--actor", ACTOR, *SHOP, "--direction", "outbound")
    assert (code, err) == (cli.OK, ""), err
    statuses = {key["key_version"]: key["status"]
                for key in _rows(migrated, "SELECT * FROM integration_key WHERE direction = 'outbound'")}
    assert statuses == {1: "revoked", 2: "current"}

    _generate(run, "inbound")
    _generate(run, "inbound")
    code, out, err = run(
        "integration", "revoke-key", "--actor", ACTOR, *SHOP, "--direction", "inbound", "--key-version", "1"
    )
    assert (code, err) == (cli.OK, ""), err
    assert f"inbound key 1 revoked (id {row['id']})" in out

    code, out, err = run(
        "integration", "revoke-key", "--actor", ACTOR, *SHOP, "--direction", "inbound", "--key-version", "2"
    )
    assert code == cli.FAILED and "is the only one" in err

    code, out, err = run("integration", "switch-key", "--actor", ACTOR, *SHOP, "--direction", "inbound")
    assert code == cli.FAILED and "not switched to" in err

    for secret in (first, second):
        assert sum(secret in out or secret in err for argv, out, err in run.outputs) == 1


def test_a_new_address_after_a_members_write_needs_same_system(migrated, run):
    row = _created(run, migrated)
    bot = _insert(migrated, "bot", bot_row(row["tenant_id"], "web-bot"))
    channel = _insert(migrated, "channel", webchat_row(row["tenant_id"], bot))
    _insert(migrated, "business_action", action_row(
        row["tenant_id"], row["id"], channel, "invocation-cli-1", status="done", sent_at=A_DAY_AGO,
        subject="member-green-tree",
    ))
    move = ("integration", "update", "--actor", ACTOR, *SHOP, "--base-url", "https://new-shop.example.com")
    before = _everything(migrated)

    code, out, err = run(*move)

    assert code == cli.FAILED
    assert "still the same system" in err
    assert "run the command again with --same-system" in err
    assert "never give --same-system for another system" in err and "new tenant" in err
    assert _everything(migrated) == before

    code, out, err = run(*move, "--same-system")

    assert (code, err) == (cli.OK, ""), err
    assert "fetch the manifest again" in out
    [moved] = _rows(migrated, "SELECT base_url FROM integration")
    assert moved == {"base_url": "https://new-shop.example.com"}
    [change] = _rows(migrated, "SELECT changes FROM config_change WHERE action = 'integration.update'")
    assert json.loads(change["changes"])["same_system"] is True


def test_a_check_without_an_outbound_key_sends_and_writes_nothing(migrated, run):
    _created(run, migrated)
    answers = Recorder(MANIFEST_OK)
    before = _everything(migrated)

    code, out, err = run("integration", "check", *SHOP, answers=answers)

    assert code == cli.FAILED
    assert "no current outbound key" in err
    assert answers.requests == []
    assert _everything(migrated) == before
