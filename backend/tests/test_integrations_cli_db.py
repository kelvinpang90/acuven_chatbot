"""The `integration` operator commands (CHAT-TASK-189) against a database.

DESIGN_INTEGRATION.md 3.1, 15.7 and 15.10. Every test here is marked
`integration` and starts from a database migrated to head as the demo
instance, with a tenant, its bot and its web chat channel written straight
in. `main` is called in-process, its standard output a terminal unless the
test says otherwise. The business system is the client tests' stand-in
transport, which answers from a list and touches no network. Names, addresses
and keys are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import base64
import io
import logging
from dataclasses import dataclass
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.integrations import client
from app.tenancy import cli, vault
from tests.test_business_systems_migration import action_row
from tests.test_integrations_client import MANIFEST, MANIFEST_AS_WRITTEN, Recorder, reply
from tests.test_integrations_cli import _cli
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([5]) * 32).decode()
ACTOR = "kelvin"
SLUG = "acuven"
NAMED = ("--slug", SLUG, "--kind", "shop")
SHOP_URL = "https://shop.example.com"
CREATE = (
    cli.INTEGRATION, "create", "--actor", ACTOR, *NAMED, "--name", "Example shop", "--base-url", SHOP_URL,
    "--tenant-ref", "tenant-apple",
)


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
        for table in ("integration", "integration_key", "config_change")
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
    """The business system: each call sets what it answers, and gives the recorder of what it was sent."""

    def answering(*answers) -> Recorder:
        recorder = Recorder(*answers)
        monkeypatch.setattr(client, "_default_transport", recorder)
        return recorder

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


def _create(run) -> str:
    code, out, err = run(*CREATE)
    assert (code, err) == (cli.OK, ""), err
    return _line(out, "public id")


def _generate(run, direction) -> tuple[str, str]:
    code, out, err = run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", direction)
    assert (code, err) == (cli.OK, ""), err
    return _line(out, "key"), out


def _status(run, status):
    return run(cli.INTEGRATION, "set-status", "--actor", ACTOR, *NAMED, "--status", status)


def _opened(sealed) -> str:
    return vault.decrypt(bytes(sealed), table="integration_key", column="secret_enc").plaintext


def test_an_integration_made_keyed_checked_enabled_and_disabled_from_the_command_line(world, run, business, caplog):
    caplog.set_level(logging.DEBUG)

    public_id = _create(run)
    [row] = _rows(world.url, "SELECT * FROM integration")
    assert (row["public_id"], row["status"], row["base_url"]) == (public_id, "disabled", SHOP_URL)

    code, out, err = _status(run, "active")
    assert code == cli.FAILED
    assert "cannot be enabled" in err and "no current outbound key" in err and "no current inbound key" in err

    outbound, shown_outbound = _generate(run, "outbound")
    inbound, shown_inbound = _generate(run, "inbound")
    for shown in (shown_outbound, shown_inbound):
        assert f"public id: {public_id}" in shown.splitlines() and "key version: 1" in shown.splitlines()
        assert "shown this once only" in shown
    keys = _rows(world.url, "SELECT direction, key_version, status, secret_enc FROM integration_key ORDER BY id")
    assert [(key["direction"], key["key_version"], key["status"]) for key in keys] == [
        ("outbound", 1, "current"), ("inbound", 1, "current"),
    ]
    assert [_opened(key["secret_enc"]) for key in keys] == [outbound, inbound]

    recorder = business(reply(raw=MANIFEST_AS_WRITTEN))
    code, out, err = run(cli.INTEGRATION, "check", *NAMED)
    assert (code, err) == (cli.OK, ""), err
    lines = out.splitlines()
    assert "capabilities 1" in lines and "added shop_order_status" in lines and "removed none" in lines
    [request] = recorder.requests
    assert request.headers["X-Acuven-Api-Key"] == public_id and request.headers["X-Acuven-Key-Version"] == "1"
    [row] = _rows(world.url, "SELECT checked_at, check_error, manifest_at FROM integration")
    assert row["check_error"] is None and row["checked_at"] is not None and row["manifest_at"] is not None

    code, out, err = _status(run, "active")
    assert (code, err) == (cli.OK, ""), err
    assert "changed" in out
    assert _rows(world.url, "SELECT status FROM integration") == [{"status": "active"}]

    code, out, err = run(cli.INTEGRATION, "list", "--slug", SLUG)
    assert code == cli.OK
    assert f"public_id={public_id}" in out and "status=active" in out
    assert "keys: inbound 1 current, outbound 1 current" in out

    code, out, err = _status(run, "disabled")
    assert (code, err) == (cli.OK, ""), err
    assert _rows(world.url, "SELECT status FROM integration") == [{"status": "disabled"}]
    code, out, err = _status(run, "disabled")
    assert code == cli.OK and "nothing changed" in out

    code, out, err = run("tenant", "changes", "--slug", SLUG)
    assert code == cli.OK and "integration.generate_key" in out and "integration.set_status" in out
    for command in [command for command in cli.COMMANDS if command.group == cli.INTEGRATION]:
        assert run(cli.INTEGRATION, command.name, "--help")[0] == cli.OK

    # Each key is in the one output that showed it, and nowhere else: no other output, error, help or log line.
    for secret, shown in ((outbound, shown_outbound), (inbound, shown_inbound)):
        assert shown.count(secret) == 1
        assert sum(text.count(secret) for text in run.outputs) == 1
        assert secret not in caplog.text
        assert all(secret not in str(row) for row in _rows(world.url, "SELECT * FROM config_change"))


def test_a_key_is_not_generated_without_a_terminal(world, run):
    _create(run)
    before = _everything(world.url)

    code, out, err = run(
        cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound", terminal=False,
    )

    assert code == cli.FAILED
    assert "not a terminal" in err and "nothing was generated" in err and out == ""
    assert _everything(world.url) == before


def test_a_refused_key_shows_no_key_and_writes_nothing(world, run):
    _create(run)
    _generate(run, "inbound")
    _generate(run, "inbound")
    before = _everything(world.url)

    code, out, err = run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "inbound")

    assert code == cli.FAILED
    assert "has a previous inbound key still" in err and out == ""
    assert _everything(world.url) == before


def test_the_next_outbound_key_is_switched_to_and_the_current_one_not_revoked(world, run):
    _create(run)
    _generate(run, "outbound")
    _, shown = _generate(run, "outbound")
    assert "key version: 2" in shown.splitlines() and "switch-key" in shown

    code, out, err = run(cli.INTEGRATION, "switch-key", "--actor", ACTOR, *NAMED, "--direction", "outbound")
    assert (code, err) == (cli.OK, ""), err
    keys = _rows(world.url, "SELECT key_version, status, secret_enc FROM integration_key ORDER BY key_version")
    assert [(key["key_version"], key["status"]) for key in keys] == [(1, "revoked"), (2, "current")]
    assert keys[0]["secret_enc"] is None

    before = _everything(world.url)
    code, out, err = run(
        cli.INTEGRATION, "revoke-key", "--actor", ACTOR, *NAMED, "--direction", "outbound", "--key-version", "2",
    )
    assert code == cli.FAILED and "only the next one can be revoked" in err
    assert _everything(world.url) == before


@pytest.mark.parametrize(
    ("answer", "code", "where"),
    [
        (reply(500), "unsure", "-"),
        (reply(401), "signature_refused", "-"),
        (reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}), "manifest_kind", "system.kind"),
    ],
    ids=["500", "401", "another kind"],
)
def test_a_check_that_fails_says_its_code_and_where_and_exits_1(world, run, business, answer, code, where):
    _create(run)
    _generate(run, "outbound")
    business(answer)

    exit_code, out, err = run(cli.INTEGRATION, "check", *NAMED)

    assert exit_code == cli.FAILED
    lines = out.splitlines()
    assert f"error {code}" in lines and f"where {where}" in lines
    [row] = _rows(world.url, "SELECT manifest, check_error, checked_at FROM integration")
    assert (row["manifest"], row["check_error"]) == (None, code) and row["checked_at"] is not None


def test_a_check_without_an_outbound_key_is_refused_and_sends_nothing(world, run, business):
    _create(run)
    recorder = business(reply(raw=MANIFEST_AS_WRITTEN))
    before = _everything(world.url)

    code, out, err = run(cli.INTEGRATION, "check", *NAMED)

    assert code == cli.FAILED and "no current outbound key" in err
    assert recorder.made == 0
    assert _everything(world.url) == before


def test_a_kind_the_tenant_has_not_is_not_found(world, run, business):
    recorder = business(reply(raw=MANIFEST_AS_WRITTEN))

    code, out, err = run(cli.INTEGRATION, "check", "--slug", SLUG, "--kind", "crm")

    assert code == cli.FAILED and "has no crm integration" in err
    assert recorder.made == 0


def test_a_new_address_after_a_members_write_needs_same_system(world, run):
    _create(run)
    [row] = _rows(world.url, "SELECT id FROM integration")
    _insert(
        world.url,
        "business_action",
        action_row(world.tenant, row["id"], world.channel, "invocation-1", status="done",
                   sent_at="2026-12-05 12:00:00.000", subject="member-green-tree"),
    )
    before = _everything(world.url)
    move = (cli.INTEGRATION, "update", "--actor", ACTOR, *NAMED, "--base-url", "https://new-shop.example.com")

    code, out, err = run(*move)

    assert code == cli.FAILED
    said = " ".join(err.split())
    assert "run the command again with --same-system" in said and "new tenant" in said
    assert _everything(world.url) == before

    code, out, err = run(*move, "--same-system")

    assert (code, err) == (cli.OK, ""), err
    assert "check" in out
    assert _rows(world.url, "SELECT base_url FROM integration") == [{"base_url": "https://new-shop.example.com"}]
