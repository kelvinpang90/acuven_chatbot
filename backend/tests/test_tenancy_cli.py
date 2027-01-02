"""The operator commands (CHAT-TASK-010): parsing, reading the inputs, and the whole flow.

What needs no database -- the usage, --actor, the environment checks, reading
credentials and files -- are unit tests. The flow, and every refusal that has to
leave the database as it was, are marked integration and run against the
migrated database, calling `main` in-process with standard input replaced. The
key is made from one repeated byte and the credentials are short example
values, so no file carries anything that looks like a real one.
"""
import base64
import inspect
import io
import json
import sys
from datetime import datetime
from unittest.mock import patch

import pymysql
import pytest

from app.bots import registry
from app.config import settings
from app.integrations import channel_identity
from app.tenancy import cli, db, service, vault
from tests.test_migrations import _snapshot, at_head, raw

KEY = base64.b64encode(bytes([3]) * 32).decode()
OTHER_KEY = base64.b64encode(bytes([4]) * 32).decode()
APP_SECRET = "demo-app-secret"
VERIFY_TOKEN = "demo-verify-token"
TOKEN = "demo-business-token"
CREDENTIALS = (APP_SECRET, VERIFY_TOKEN, TOKEN)
ACTOR = "kelvin"
OTHER_ACTOR = "wenkai"
APP_ID = "1000000001"
PNID = "3000000001"
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"
OTHER_NUMBER = "+65 9123 4567"
OTHER_DIGITS = "6591234567"
# Stands in for a connection string; no message may carry it, nor its password.
URL = "mysql://ops:demo-password@db:3306/acuven_chatbot"

WRITES = [command for command in cli.COMMANDS if command.operation is not None]


def _config(bot_key="retail", **overrides) -> dict:
    text = {"zh": "零售助手", "en": "Retail assistant", "ms": "Pembantu runcit"}
    config = {
        "id": bot_key,
        "name": text,
        "menu_title": "Retail 零售",
        "description": text,
        "icon": "shop",
        "disclaimer": text,
        "persona_prompt": "You help shoppers.",
    }
    return {**config, **overrides}


def _cli(capsys, monkeypatch, *argv, stdin=""):
    """`main` run in-process: its exit code, standard output and standard error."""
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


class Terminal(io.StringIO):
    def isatty(self):
        return True


# --- the usage


def test_no_arguments_prints_the_usage(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch)

    assert code == cli.USAGE_ERROR
    assert "usage:" in err
    for group in cli.GROUPS:
        assert group in err


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["channel", "--help"],
        ["channel", "create", "--help"],
        ["channel", "exchange", "--help"],
        ["channel", "subscribe", "--help"],
        ["channel", "sync", "--help"],
        ["channel", "check", "--help"],
        ["channel-template", "--help"],
        ["channel-template", "add", "--help"],
        ["channel-template", "disable", "--help"],
        ["demo", "--help"],
        ["demo", "seed-acceptance", "--help"],
        ["integration", "--help"],
        ["integration", "generate-key", "--help"],
        ["integration", "check", "--help"],
        ["contact", "--help"],
        ["contact", "find", "--help"],
        ["contact", "show", "--help"],
        ["contact", "delete", "--help"],
    ],
)
def test_help_prints_the_usage(capsys, monkeypatch, argv):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "usage:" in out


def test_the_retention_help_says_the_web_chat_is_not_kept_by_it(capsys, monkeypatch):
    # DESIGN_WEB_CHAT.md K-3 (CHAT-TASK-160).
    code, out, err = _cli(capsys, monkeypatch, "tenant", "set-retention-months", "--help")

    assert code == cli.OK
    said = " ".join(out.split())
    assert "The web chat's conversations" in said and "are kept for good and not by this retention" in said


def test_a_group_without_a_command_is_a_usage_error(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, "tenant")

    assert code == cli.USAGE_ERROR
    assert "usage:" in err


def test_every_operation_of_the_services_is_exactly_one_command():
    operations = {
        function
        for name, function in inspect.getmembers(service, inspect.isfunction)
        if function.__module__ == service.__name__
        and not name.startswith("_")
        and {"connection", "actor"} <= set(inspect.signature(function).parameters)
    }
    # The workbench accounts' operations are test_workbench_account_cli.py's to guard.
    commands = [command.operation for command in WRITES if command.operation.__module__ == service.__name__]

    assert len(commands) == len(set(commands))
    assert set(commands) == operations
    assert len({(command.group, command.name) for command in cli.COMMANDS}) == len(cli.COMMANDS)
    assert {command.group for command in cli.COMMANDS} == set(cli.GROUPS)


@pytest.mark.parametrize("command", WRITES, ids=lambda command: f"{command.group} {command.name}")
def test_every_command_that_changes_something_needs_an_actor(capsys, monkeypatch, command):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, command.group, command.name)

    assert code == cli.USAGE_ERROR
    assert "--actor" in err
    engine.assert_not_called()


def test_a_read_only_command_takes_no_actor(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, "tenant", "list", "--actor", ACTOR)

    assert code == cli.USAGE_ERROR


def test_a_credential_is_not_an_argument(capsys, monkeypatch):
    for argv in (
        ["meta-app", "create", "--actor", ACTOR, "--app-id", APP_ID, "--name", "Acuven", "--app-secret", APP_SECRET],
        ["channel", "set-business-token", "--actor", ACTOR, "--phone-number-id", PNID, "--business-token", TOKEN],
    ):
        code, out, err = _cli(capsys, monkeypatch, *argv)

        assert code == cli.USAGE_ERROR


# --- refused before the database


@pytest.mark.parametrize("env", [None, "", "staging", "Demo"])
def test_chatbot_env_has_to_name_an_instance(capsys, monkeypatch, env):
    if env is None:
        monkeypatch.delenv("CHATBOT_ENV", raising=False)
    else:
        monkeypatch.setenv("CHATBOT_ENV", env)
    monkeypatch.setenv("MYSQL_URL", URL)

    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, "tenant", "list")

    assert code == cli.FAILED
    assert "CHATBOT_ENV" in err
    assert "Traceback" not in err and "demo-password" not in err
    engine.assert_not_called()


def test_no_connection_string_is_refused(capsys, monkeypatch):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.delenv("MYSQL_URL", raising=False)

    code, out, err = _cli(capsys, monkeypatch, "tenant", "list")

    assert code == cli.FAILED
    assert "MYSQL_URL" in err and "Traceback" not in err


def test_an_unexpected_error_is_named_by_its_type_alone(capsys, monkeypatch):
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    leaky = RuntimeError(f"(1062, \"Duplicate entry '{DIGITS}'\") with {URL}")

    with patch.object(cli, "_check_instance", side_effect=leaky):
        code, out, err = _cli(capsys, monkeypatch, "tenant", "list")

    assert code == cli.FAILED
    assert "RuntimeError" in err
    assert DIGITS not in err and "demo-password" not in err and "Duplicate" not in err
    assert "Traceback" not in err and out == ""


# --- reading the inputs


def test_credentials_are_read_one_per_line_without_surrounding_whitespace(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"  {APP_SECRET}\r\n\t{VERIFY_TOKEN}  \n"))

    found = cli.read_credentials((cli.APP_SECRET, cli.VERIFY_TOKEN))

    assert found == {cli.APP_SECRET: APP_SECRET, cli.VERIFY_TOKEN: VERIFY_TOKEN}


@pytest.mark.parametrize(
    ("stdin", "says"),
    [
        ("", "ended before the app secret"),
        (f"{APP_SECRET}\n", "ended before the verify token"),
        (f"\n{VERIFY_TOKEN}\n", "app secret is empty"),
        (f"{APP_SECRET}\n \r\n", "verify token is empty"),
    ],
)
def test_a_missing_or_empty_credential_is_refused_without_quoting_the_others(monkeypatch, stdin, says):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))

    with pytest.raises(cli.Failure, match=says) as refused:
        cli.read_credentials((cli.APP_SECRET, cli.VERIFY_TOKEN))

    assert APP_SECRET not in str(refused.value) and VERIFY_TOKEN not in str(refused.value)


def test_at_a_terminal_credentials_are_prompted_for_without_echo(monkeypatch):
    monkeypatch.setattr(sys, "stdin", Terminal())

    with patch.object(cli.getpass, "getpass", side_effect=[f" {TOKEN} "]) as prompt:
        found = cli.read_credentials((cli.BUSINESS_TOKEN,))

    assert found == {cli.BUSINESS_TOKEN: TOKEN}
    prompt.assert_called_once_with("business token: ")


def test_a_bot_file_is_read_as_json(tmp_path):
    path = tmp_path / "retail.json"
    path.write_text(json.dumps(_config(), ensure_ascii=False), encoding="utf-8")

    assert cli.read_bot_file(str(path)) == _config()


def test_a_bot_file_that_is_missing_or_not_json_is_refused(tmp_path):
    with pytest.raises(cli.Failure, match="does not exist"):
        cli.read_bot_file(str(tmp_path / "missing.json"))

    broken = tmp_path / "broken.json"
    broken.write_text('{"id": "retail",', encoding="utf-8")
    with pytest.raises(cli.Failure, match="not valid JSON"):
        cli.read_bot_file(str(broken))

    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(cli.Failure, match="not UTF-8"):
        cli.read_bot_file(str(binary))


def test_a_template_body_file_is_read_as_it_is(tmp_path):
    path = tmp_path / "body.txt"
    path.write_bytes("﻿「{{1}}」有新的对话在排队。\r\n".encode("utf-8"))

    # Tidying it is app.workbench.templates'.
    assert cli.read_template_body(str(path)) == "﻿「{{1}}」有新的对话在排队。\r\n"


def test_a_template_body_file_that_is_missing_or_not_utf8_is_refused(tmp_path):
    with pytest.raises(cli.Failure, match="does not exist"):
        cli.read_template_body(str(tmp_path / "missing.txt"))

    with pytest.raises(cli.Failure, match="cannot read"):
        cli.read_template_body(str(tmp_path))

    binary = tmp_path / "body.txt"
    binary.write_bytes("排队 {{1}}".encode("gb18030"))
    with pytest.raises(cli.Failure, match="not UTF-8"):
        cli.read_template_body(str(binary))


# --- against the migrated database


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated; MYSQL_URL and CHATBOT_ENV point at it."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous=""):
        yield mysql_url


@pytest.fixture
def run(capsys, monkeypatch):
    """`_cli` for these tests, keeping every output so none can be shown to carry a credential."""
    outputs: list[str] = []

    def run(*argv, stdin=""):
        code, out, err = _cli(capsys, monkeypatch, *argv, stdin=stdin)
        outputs.extend([out, err])
        return code, out, err

    yield run
    for text in outputs:
        for credential in CREDENTIALS:
            assert credential not in text
        assert "Traceback" not in text


def _rows(url, sql, params=()) -> list[dict]:
    """Read on a connection of its own, as anyone else would see the database."""
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _execute(url, sql, params=()):
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _opened(data, table, column) -> str:
    return vault.decrypt(data, table=table, column=column).plaintext


def _tenant(run, slug="acuven", kind="customer"):
    code, out, err = run(
        "tenant", "create", "--actor", ACTOR, "--slug", slug, "--name", "Acuven Retail",
        "--kind", kind, "--default-handover", "workbench",
    )
    assert (code, err) == (cli.OK, ""), err
    return out


def _meta_app(run):
    code, out, err = run(
        "meta-app", "create", "--actor", ACTOR, "--app-id", APP_ID, "--name", "Acuven Connect",
        stdin=f"  {APP_SECRET}\r\n{VERIFY_TOKEN}  \n",
    )
    assert (code, err) == (cli.OK, ""), err
    return out


def _bot(run, tmp_path, actor=ACTOR):
    path = tmp_path / "retail.json"
    path.write_text(json.dumps(_config(), ensure_ascii=False), encoding="utf-8")
    code, out, err = run("bot", "import", "--actor", actor, "--slug", "acuven", "--file", str(path))
    assert (code, err) == (cli.OK, ""), err
    return out


CREATE_CHANNEL = (
    "channel", "create", "--actor", ACTOR, "--slug", "acuven", "--app-id", APP_ID,
    "--phone-number-id", PNID, "--waba-id", "2000000001", "--display-number", NUMBER,
    "--bot-selection", "single", "--bot-key", "retail",
)


@pytest.mark.integration
def test_configuring_a_tenant_from_nothing(migrated, run, tmp_path):
    assert "created tenant 'acuven'" in _tenant(run)
    assert "created Meta App" in _meta_app(run)
    assert "recorded in config_change" in _bot(run, tmp_path, actor=OTHER_ACTOR)

    code, out, err = run(*CREATE_CHANNEL, stdin=f"{TOKEN}\n")
    assert (code, err) == (cli.OK, ""), err
    assert "created channel" in out

    code, out, err = run(
        "channel", "set-reply-scope", "--actor", ACTOR, "--phone-number-id", PNID,
        "--reply-scope", "listed", "--reply-numbers", NUMBER, OTHER_NUMBER,
    )
    assert (code, err) == (cli.OK, ""), err
    assert out.startswith("changed") and DIGITS not in out

    admin = ("channel", "set-admin-numbers", "--actor", ACTOR, "--phone-number-id", PNID, "--admin-numbers", NUMBER)
    code, out, err = run(*admin)
    assert (code, err) == (cli.OK, ""), err
    assert out.startswith("changed")
    # The same again changes nothing, and says so.
    code, out, err = run(*admin)
    assert (code, err) == (cli.OK, ""), err
    assert out.startswith("nothing changed")

    code, out, err = run("tenant", "show", "--slug", "acuven")
    assert (code, err) == (cli.OK, ""), err
    assert "acuven" in out and "retail" in out and PNID in out
    assert "business token present" in out
    assert f"reply_numbers={DIGITS}, {OTHER_DIGITS}" in out
    assert f"admin_numbers={DIGITS}" in out
    # Not linked to the CRM (CHAT-TASK-102): a new channel never is.
    assert "daily_limit=100  crm_linked=false" in out
    assert "_enc" not in out

    code, out, err = run("tenant", "list")
    assert (code, err) == (cli.OK, ""), err
    assert out.startswith("acuven  id=")

    code, out, err = run("meta-app", "list")
    assert (code, err) == (cli.OK, ""), err
    assert APP_ID in out and "app secret present" in out and "verify token present" in out

    code, out, err = run("tenant", "changes", "--slug", "acuven")
    assert (code, err) == (cli.OK, ""), err
    assert "channel.set_admin_numbers" in out.splitlines()[0]
    assert "tenant.create" in out.splitlines()[-1]
    code, out, err = run("tenant", "changes")
    assert (code, err) == (cli.OK, ""), err
    assert "meta_app.create" in out and "tenant.create" not in out

    code, out, err = run("credentials", "check")
    assert (code, err) == (cli.OK, ""), err
    assert "meta_app.app_secret_enc: 1 open with the current key" in out

    [tenant] = _rows(migrated, "SELECT * FROM tenant")
    assert (tenant["slug"], tenant["name"], tenant["kind"], tenant["status"], tenant["default_handover"]) == (
        "acuven", "Acuven Retail", "customer", "active", "workbench"
    )
    [app] = _rows(migrated, "SELECT * FROM meta_app")
    assert (app["app_id"], app["name"]) == (APP_ID, "Acuven Connect")
    # Read without the surrounding whitespace and the line's end.
    assert _opened(app["app_secret_enc"], "meta_app", "app_secret_enc") == APP_SECRET
    assert _opened(app["verify_token_enc"], "meta_app", "verify_token_enc") == VERIFY_TOKEN
    [bot] = _rows(migrated, "SELECT * FROM bot")
    assert (bot["tenant_id"], bot["bot_key"], bot["status"]) == (tenant["id"], "retail", "active")
    assert json.loads(bot["config"]) == registry.BotConfig(**_config()).model_dump(mode="json")
    [channel] = _rows(migrated, "SELECT * FROM channel")
    assert (channel["tenant_id"], channel["meta_app_id"], channel["bot_id"]) == (tenant["id"], app["id"], bot["id"])
    assert (channel["phone_number_id"], channel["display_number"], channel["reply_scope"]) == (PNID, DIGITS, "listed")
    assert json.loads(channel["reply_numbers"]) == [DIGITS, OTHER_DIGITS]
    assert json.loads(channel["admin_numbers"]) == [DIGITS]
    assert _opened(channel["business_token_enc"], "channel", "business_token_enc") == TOKEN

    changes = _rows(migrated, "SELECT * FROM config_change ORDER BY id")
    assert [(row["action"], row["actor"], row["tenant_id"], row["target_id"]) for row in changes] == [
        ("tenant.create", ACTOR, tenant["id"], tenant["id"]),
        ("meta_app.create", ACTOR, None, app["id"]),
        ("bot.import", OTHER_ACTOR, tenant["id"], bot["id"]),
        ("channel.create", ACTOR, tenant["id"], channel["id"]),
        ("channel.set_reply_scope", ACTOR, tenant["id"], channel["id"]),
        ("channel.set_admin_numbers", ACTOR, tenant["id"], channel["id"]),
    ]
    assert json.loads(changes[3]["changes"])["business_token_enc"] == "changed"


@pytest.mark.integration
def test_the_other_commands_change_what_they_say(migrated, run, tmp_path):
    _tenant(run)
    _meta_app(run)
    _bot(run, tmp_path)
    assert run(*CREATE_CHANNEL, stdin=f"{TOKEN}\n")[0] == cli.OK
    pnid = ("--actor", OTHER_ACTOR, "--phone-number-id", PNID)
    for argv, stdin in [
        (("tenant", "set-status", "--actor", OTHER_ACTOR, "--slug", "acuven", "--status", "suspended"), ""),
        (("tenant", "set-default-handover", "--actor", OTHER_ACTOR, "--slug", "acuven", "--default-handover", "phone_app"), ""),
        (("tenant", "set-retention-months", "--actor", OTHER_ACTOR, "--slug", "acuven", "--retention-months", "6"), ""),
        (("meta-app", "set-app-secret", "--actor", OTHER_ACTOR, "--app-id", APP_ID), "demo-app-secret-2\n"),
        (("meta-app", "set-verify-token", "--actor", OTHER_ACTOR, "--app-id", APP_ID), "demo-verify-token-2\n"),
        (("channel", "set-business-token", *pnid), "demo-business-token-2\n"),
        (("channel", "set-handover", *pnid, "--handover", "workbench"), ""),
        (("channel", "set-handover", *pnid, "--tenant-default"), ""),
        (("channel", "set-daily-limit", *pnid, "--daily-limit", "20"), ""),
        (("channel", "set-coexistence", *pnid, "--coexistence", "true"), ""),
        (("channel", "set-status", *pnid, "--status", "disabled"), ""),
        (("bot", "set-status", "--actor", OTHER_ACTOR, "--slug", "acuven", "--bot-key", "retail", "--status", "disabled"), ""),
    ]:
        code, out, err = run(*argv, stdin=stdin)
        assert (code, err) == (cli.OK, ""), (argv, err)
        assert out.startswith("changed"), argv

    [tenant] = _rows(migrated, "SELECT * FROM tenant")
    assert (tenant["status"], tenant["default_handover"], tenant["retention_months"]) == ("suspended", "phone_app", 6)
    [app] = _rows(migrated, "SELECT * FROM meta_app")
    assert _opened(app["app_secret_enc"], "meta_app", "app_secret_enc") == "demo-app-secret-2"
    assert _opened(app["verify_token_enc"], "meta_app", "verify_token_enc") == "demo-verify-token-2"
    [channel] = _rows(migrated, "SELECT * FROM channel")
    assert (channel["handover"], channel["daily_limit"], channel["coexistence"], channel["status"]) == (
        None, 20, 1, "disabled"
    )
    assert _opened(channel["business_token_enc"], "channel", "business_token_enc") == "demo-business-token-2"
    [bot] = _rows(migrated, "SELECT * FROM bot")
    assert bot["status"] == "disabled"
    later = _rows(migrated, "SELECT action, actor FROM config_change WHERE actor = %s ORDER BY id", (OTHER_ACTOR,))
    assert [row["action"] for row in later] == [
        "tenant.set_status",
        "tenant.set_default_handover",
        "tenant.set_retention_months",
        "meta_app.set_app_secret",
        "meta_app.set_verify_token",
        "channel.set_business_token",
        "channel.set_handover",
        "channel.set_handover",
        "channel.set_daily_limit",
        "channel.set_coexistence",
        "channel.set_status",
        "bot.set_status",
    ]


@pytest.mark.integration
def test_a_handover_is_shown_as_stored_and_moved_but_crm_inbox_never_given(migrated, run, tmp_path):
    """DESIGN_CRM_LINK.md section 15 rule 15: crm_inbox is not given; the stored handover is read and changed."""
    _tenant(run)
    _meta_app(run)
    _bot(run, tmp_path)
    assert run(*CREATE_CHANNEL, stdin=f"{TOKEN}\n")[0] == cli.OK
    _execute(migrated, "UPDATE tenant SET default_handover = 'phone_app'")
    _execute(migrated, "UPDATE channel SET handover = 'workbench'")
    pnid = ("--actor", ACTOR, "--phone-number-id", PNID)

    code, out, err = run("tenant", "show", "--slug", "acuven")
    assert (code, err) == (cli.OK, ""), err
    assert "default_handover=phone_app  " in out and "handover=workbench  verification=" in out

    before = _snapshot(migrated)
    code, out, err = run("channel", "set-handover", *pnid, "--handover", "crm_inbox")
    assert (code, out) == (cli.FAILED, "")
    assert "the channel handover must be one of phone_app, workbench; got 'crm_inbox'" in err
    assert _snapshot(migrated) == before

    for argv, handover in [(("--handover", "phone_app"), "phone_app"), (("--tenant-default",), None)]:
        code, out, err = run("channel", "set-handover", *pnid, *argv)
        assert (code, err) == (cli.OK, ""), err
        assert out.startswith("changed")
        assert _rows(migrated, "SELECT handover FROM channel")[0]["handover"] == handover

    code, out, err = run("tenant", "show", "--slug", "acuven")
    assert "handover=the tenant's default (phone_app)" in out
    changes = _rows(migrated, "SELECT action, changes FROM config_change WHERE action = 'channel.set_handover' ORDER BY id")
    assert [json.loads(row["changes"]) for row in changes] == [
        {"handover": {"from": "workbench", "to": "phone_app"}},
        {"handover": {"from": "phone_app", "to": None}},
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ["tenant", "create", "--help"],
        ["tenant", "set-default-handover", "--help"],
        ["channel", "create", "--help"],
        ["channel", "set-handover", "--help"],
        ["channel", "exchange", "--help"],
    ],
)
def test_no_help_offers_crm_inbox(capsys, monkeypatch, argv):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "crm_inbox" not in out


def test_the_handover_help_lists_the_two_that_can_be_given():
    assert cli.HANDOVER_CHOICES == "phone_app or workbench"
    assert "crm_inbox" not in cli.EXCHANGE_DESCRIPTION
    assert f"a second channel of the {cli.seed_demo.SLUG} tenant stops the demo entry" in cli.EXCHANGE_DESCRIPTION


@pytest.mark.integration
def test_a_missing_actor_is_a_usage_error_and_changes_nothing(migrated, run):
    _tenant(run)
    before = _snapshot(migrated)

    code, out, err = run("tenant", "set-status", "--slug", "acuven", "--status", "closed")

    assert code == cli.USAGE_ERROR
    assert "--actor" in err
    assert _snapshot(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("argv", "stdin", "says"),
    [
        (("tenant", "create", "--actor", ACTOR, "--slug", "Acuven", "--name", "A", "--kind", "customer",
          "--default-handover", "phone_app"), "", "slug"),
        (("tenant", "create", "--actor", " ", "--slug", "other", "--name", "A", "--kind", "customer",
          "--default-handover", "phone_app"), "", "actor"),
        (("tenant", "create", "--actor", ACTOR, "--slug", "acuven", "--name", "A", "--kind", "customer",
          "--default-handover", "phone_app"), "", "already exists"),
        (("tenant", "create", "--actor", ACTOR, "--slug", "other", "--name", "A", "--kind", "reseller",
          "--default-handover", "phone_app"), "", "tenant kind"),
        (("tenant", "create", "--actor", ACTOR, "--slug", "other", "--name", "A", "--kind", "customer",
          "--default-handover", "crm_inbox"), "", "default handover must be one of phone_app, workbench"),
        (("tenant", "set-default-handover", "--actor", ACTOR, "--slug", "acuven", "--default-handover", "crm_inbox"),
         "", "default handover must be one of phone_app, workbench"),
        ((*CREATE_CHANNEL, "--handover", "crm_inbox"), f"{TOKEN}\n", "channel handover must be one of phone_app, workbench"),
        (("tenant", "set-status", "--actor", ACTOR, "--slug", "nobody", "--status", "closed"), "", "no tenant"),
        (CREATE_CHANNEL, f"{TOKEN}\n", "no bot"),
        (CREATE_CHANNEL, "demo business token\n", "whitespace"),
        (CREATE_CHANNEL, "\n", "business token is empty"),
        (CREATE_CHANNEL, "", "ended before the business token"),
        (("meta-app", "create", "--actor", ACTOR, "--app-id", "2000000002", "--name", "Other"),
         f"{APP_SECRET}\n", "ended before the verify token"),
        (("meta-app", "create", "--actor", ACTOR, "--app-id", APP_ID, "--name", "Again"),
         f"{APP_SECRET}\n{VERIFY_TOKEN}\n", "already exists"),
        (("channel", "set-daily-limit", "--actor", ACTOR, "--phone-number-id", PNID, "--daily-limit", "0"), "",
         "daily limit"),
        (("channel", "set-daily-limit", "--actor", ACTOR, "--phone-number-id", PNID, "--daily-limit", "20"), "",
         "no channel"),
        (("credentials", "reencrypt", "--actor", ACTOR), "", vault.PREVIOUS_KEY_VAR),
    ],
)
def test_a_refusal_exits_1_says_why_and_changes_nothing(migrated, run, argv, stdin, says):
    _tenant(run)
    _meta_app(run)
    before = _snapshot(migrated)

    code, out, err = run(*argv, stdin=stdin)

    assert code == cli.FAILED
    assert says in err and out == ""
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_bot_file_that_is_missing_not_json_or_not_a_bot_is_refused(migrated, run, tmp_path):
    _tenant(run)
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    not_a_bot = tmp_path / "not-a-bot.json"
    not_a_bot.write_text(json.dumps({"id": "retail"}), encoding="utf-8")
    before = _snapshot(migrated)

    for path, says in [
        (tmp_path / "missing.json", "does not exist"),
        (broken, "not valid JSON"),
        (not_a_bot, "BotConfig"),
    ]:
        code, out, err = run("bot", "import", "--actor", ACTOR, "--slug", "acuven", "--file", str(path))
        assert code == cli.FAILED
        assert says in err

    assert _snapshot(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("env", "says"),
    [("production", "belongs to the demo instance"), (None, "CHATBOT_ENV"), ("staging", "CHATBOT_ENV")],
)
def test_the_wrong_instance_is_refused_and_nothing_changes(migrated, run, monkeypatch, env, says):
    _tenant(run)
    if env is None:
        monkeypatch.delenv("CHATBOT_ENV")
    else:
        monkeypatch.setenv("CHATBOT_ENV", env)
    before = _snapshot(migrated)

    code, out, err = run("tenant", "set-status", "--actor", ACTOR, "--slug", "acuven", "--status", "closed")

    assert code == cli.FAILED
    assert says in err and migrated not in err
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_an_instance_record_without_its_row_or_its_table_is_refused(migrated, run):
    _execute(migrated, "DELETE FROM chatbot_instance")
    before = _snapshot(migrated)

    code, out, err = run("tenant", "create", "--actor", ACTOR, "--slug", "acuven", "--name", "A",
                         "--kind", "customer", "--default-handover", "phone_app")
    assert code == cli.FAILED
    assert "no row" in err and migrated not in err
    assert _snapshot(migrated) == before

    _execute(migrated, "DROP TABLE chatbot_instance")
    code, out, err = run("tenant", "list")
    assert code == cli.FAILED
    assert "no chatbot_instance table" in err


@pytest.mark.integration
def test_rotating_the_key_is_checked_then_reencrypted_then_checked_again(migrated, run):
    _tenant(run)
    _meta_app(run)

    with patch.multiple(settings, chatbot_secrets_key=OTHER_KEY, chatbot_secrets_key_previous=KEY):
        code, out, err = run("credentials", "check")
        assert code == cli.FAILED
        assert "meta_app.app_secret_enc: 0 open with the current key, 1 only with the previous key" in out

        code, out, err = run("credentials", "reencrypt", "--actor", OTHER_ACTOR)
        assert (code, err) == (cli.OK, ""), err
        assert "meta_app.app_secret_enc: 1 re-encrypted, 0 already on the current key" in out
        assert "recorded in config_change" in out

        code, out, err = run("credentials", "check")
        assert code == cli.OK
        [app] = _rows(migrated, "SELECT * FROM meta_app")
        assert vault.decrypt(app["app_secret_enc"], table="meta_app", column="app_secret_enc").key == vault.CURRENT

    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous=""):
        code, out, err = run("credentials", "check")
        assert code == cli.FAILED
        assert "1 with neither" in out

    [record] = _rows(migrated, "SELECT * FROM config_change WHERE actor = %s", (OTHER_ACTOR,))
    assert (record["action"], record["tenant_id"]) == ("chatbot_instance.reencrypt", None)


@pytest.mark.integration
def test_no_secrets_key_is_refused_by_name(migrated, run):
    _tenant(run)
    before = _snapshot(migrated)

    with patch.multiple(settings, chatbot_secrets_key="", chatbot_secrets_key_previous=""):
        code, out, err = run(
            "meta-app", "create", "--actor", ACTOR, "--app-id", APP_ID, "--name", "Acuven Connect",
            stdin=f"{APP_SECRET}\n{VERIFY_TOKEN}\n",
        )

    assert code == cli.FAILED
    assert vault.KEY_VAR in err
    assert _snapshot(migrated) == before


# --- web chat channels (CHAT-TASK-163, DESIGN_WEB_CHAT.md section 4.1)

ORIGIN = "https://www.acuven.com"
OTHER_ORIGIN = "https://shop.acuven.com:8443"
PRIVACY_URL = "https://www.acuven.com/privacy"
# A site_key as the service makes them, that no channel has.
NO_SITE_KEY = "ws_" + "0" * 24
# Stands in for the channel's site_key in an argv, which is known only once it is made.
SITE = "SITE"

CREATE_WEB_CHANNEL = (
    "web-channel", "create", "--actor", ACTOR, "--slug", "acuven", "--bot-key", "retail",
    "--allowed-origin", ORIGIN, "--allowed-origin", OTHER_ORIGIN,
    "--contact-number", NUMBER, "--privacy-url", PRIVACY_URL,
)


@pytest.mark.parametrize(
    "argv",
    [
        ["web-channel", "--help"],
        ["web-channel", "create", "--help"],
        ["web-channel", "set-origins", "--help"],
        ["web-channel", "set-status", "--help"],
    ],
)
def test_the_web_channel_help_prints_the_usage(capsys, monkeypatch, argv):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "usage:" in out and "crm_inbox" not in out


def test_the_allowed_origins_are_the_argument_given_once_for_each_in_order():
    args = cli.build_parser().parse_args(
        ["web-channel", "set-origins", "--actor", ACTOR, "--site-key", NO_SITE_KEY,
         "--allowed-origin", OTHER_ORIGIN, "--allowed-origin", ORIGIN]
    )

    assert args.allowed_origins == [OTHER_ORIGIN, ORIGIN]
    assert args.command.operation is service.set_web_channel_origins


def test_the_web_channel_commands_are_the_seven_operations_and_the_two_of_the_identity_keys():
    commands = {command.name: command.operation for command in cli.COMMANDS if command.group == cli.WEB_CHANNEL}

    assert commands == {
        "generate-identity-key": channel_identity.generate_identity_key,
        "revoke-identity-key": channel_identity.revoke_identity_key,
        "create": service.create_web_channel,
        "set-origins": service.set_web_channel_origins,
        "set-contact-number": service.set_web_channel_contact_number,
        "set-privacy-url": service.set_web_channel_privacy_url,
        "set-site-daily-limit": service.set_web_channel_site_daily_limit,
        "set-bot": service.set_web_channel_bot,
        "set-status": service.set_web_channel_status,
    }


@pytest.mark.parametrize(
    "argv",
    [
        ["web-channel", "create", "--actor", ACTOR, "--slug", "acuven", "--bot-key", "retail",
         "--contact-number", NUMBER, "--privacy-url", PRIVACY_URL],
        ["web-channel", "set-origins", "--actor", ACTOR, "--site-key", NO_SITE_KEY],
        ["web-channel", "set-status", "--actor", ACTOR, "--status", "active"],
    ],
)
def test_a_web_channel_command_without_its_arguments_is_a_usage_error(capsys, monkeypatch, argv):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.USAGE_ERROR
    assert "--allowed-origin" in err or "--site-key" in err
    engine.assert_not_called()


def _whatsapp_view(**overrides) -> service.ChannelView:
    at = datetime(2026, 12, 27, 9, 0, 0)
    view = dict(
        id=1, kind="whatsapp", app_id=APP_ID, phone_number_id=PNID, waba_id="2000000001", display_number=DIGITS,
        has_business_token=True, coexistence=False, reply_scope="listed", reply_numbers=[DIGITS],
        admin_numbers=[], daily_limit=100, handover=None, verification=None, bot_selection="single",
        bot_key="retail", status="active", created_at=at, updated_at=at,
    )
    return service.ChannelView(**{**view, **overrides})


# A WhatsApp channel's lines in tenant show, as they were before the web chat channel was shown.
WHATSAPP_LINES = [
    f"  {PNID}  id=1  kind=whatsapp  status=active  app_id={APP_ID}  waba_id=2000000001  "
    f"display_number={DIGITS}  business token present",
    "    bot_selection=single  bot=retail  handover=the tenant's default (workbench)  verification=None  "
    "coexistence=false  daily_limit=100  crm_linked=false",
    f"    reply_scope=listed  reply_numbers={DIGITS}",
    "    admin_numbers=(none)",
]


def test_tenant_show_shows_a_web_channel_by_its_own_fields_beside_a_whatsapp_one():
    at = datetime(2026, 12, 27, 9, 0, 0)
    tenant = service.TenantView(
        id=7, slug="acuven", name="Acuven Retail", kind="customer", status="active",
        default_handover="workbench", retention_months=12, created_at=at, updated_at=at,
    )
    web = _whatsapp_view(
        id=2, kind="webchat", app_id=None, phone_number_id=None, waba_id=None, display_number=None,
        has_business_token=False, reply_scope="nobody", reply_numbers=[], handover="whatsapp_link",
        status="disabled", site_key=NO_SITE_KEY, allowed_origins=[ORIGIN, OTHER_ORIGIN],
        contact_number=OTHER_DIGITS, privacy_url=PRIVACY_URL, site_daily_limit=1000,
    )
    args = cli.build_parser().parse_args(["tenant", "show", "--slug", "acuven"])

    with patch.object(service, "get_tenant", return_value=tenant), patch.object(service, "list_bots", return_value=[]):
        with patch.object(service, "list_channels", return_value=[_whatsapp_view(), web]):
            lines = cli._show_tenant(None, args, {}).lines

    channels = lines.index("channels: 2")
    assert lines[channels + 1:channels + 5] == WHATSAPP_LINES
    assert lines[channels + 5:] == [
        f"  {NO_SITE_KEY}  id=2  kind=webchat  status=disabled",
        "    bot=retail  handover=whatsapp_link  site_daily_limit=1000",
        f"    allowed_origins={ORIGIN}, {OTHER_ORIGIN}",
        f"    contact_number={OTHER_DIGITS}  privacy_url={PRIVACY_URL}",
    ]
    for meta in ("app_id", "waba_id", "display_number", "business token", "tenant's default", "reply_scope"):
        assert meta not in " ".join(lines[channels + 5:])


def _web_channel(run) -> str:
    """A web chat channel made from the command line; its site_key, as create printed it."""
    code, out, err = run(*CREATE_WEB_CHANNEL)
    assert (code, err) == (cli.OK, ""), err
    [site_key] = [line.removeprefix("site_key ") for line in out.splitlines() if line.startswith("site_key ")]
    return site_key


def _web_lines_as_stored(url) -> list[str]:
    """What tenant show has to say of the one web chat channel, made from its row as anyone reads it."""
    [channel] = _rows(
        url,
        "SELECT channel.*, bot.bot_key FROM channel JOIN bot ON bot.id = channel.bot_id "
        "WHERE channel.kind = 'webchat'",
    )
    return [
        f"  {channel['site_key']}  id={channel['id']}  kind=webchat  status={channel['status']}",
        f"    bot={channel['bot_key']}  handover={channel['handover']}  site_daily_limit={channel['site_daily_limit']}",
        f"    allowed_origins={', '.join(json.loads(channel['allowed_origins']))}",
        f"    contact_number={channel['contact_number']}  privacy_url={channel['privacy_url']}",
    ]


def _shown(run) -> list[str]:
    code, out, err = run("tenant", "show", "--slug", "acuven")
    assert (code, err) == (cli.OK, ""), err
    return out.splitlines()


def _with_site_key(argv, site_key) -> list[str]:
    return [site_key if arg == SITE else arg for arg in argv]


@pytest.mark.integration
def test_a_web_channel_made_changed_enabled_and_disabled_from_the_command_line(migrated, run, tmp_path):
    _tenant(run)
    _bot(run, tmp_path)

    code, out, err = run(*CREATE_WEB_CHANNEL)
    assert (code, err) == (cli.OK, ""), err
    [channel] = _rows(migrated, "SELECT * FROM channel")
    site_key = channel["site_key"]
    assert out.splitlines() == [
        f"created web chat channel {site_key!r} of tenant 'acuven' (id {channel['id']}); recorded in config_change",
        f"site_key {site_key}",
        f"the channel is disabled: once it is set up, enable it with {cli.PROG} web-channel set-status "
        f"--actor ACTOR --site-key {site_key} --status active",
    ]
    assert (channel["kind"], channel["status"], channel["handover"]) == ("webchat", "disabled", "whatsapp_link")
    assert (channel["contact_number"], channel["privacy_url"], channel["site_daily_limit"]) == (
        DIGITS, PRIVACY_URL, service.DEFAULT_SITE_DAILY_LIMIT
    )
    assert json.loads(channel["allowed_origins"]) == [ORIGIN, OTHER_ORIGIN]

    shown = _shown(run)
    assert "channels: 1" in shown and "\n".join(_web_lines_as_stored(migrated)) in "\n".join(shown)
    assert "the tenant's default" not in "\n".join(shown) and "app_id=" not in "\n".join(shown)

    key = ("--actor", ACTOR, "--site-key", site_key)
    for argv, status, origins in [
        (("web-channel", "set-origins", *key, "--allowed-origin", OTHER_ORIGIN), "disabled", [OTHER_ORIGIN]),
        (("web-channel", "set-status", *key, "--status", "active"), "active", [OTHER_ORIGIN]),
        (("web-channel", "set-status", *key, "--status", "disabled"), "disabled", [OTHER_ORIGIN]),
    ]:
        code, out, err = run(*argv)
        assert (code, err) == (cli.OK, ""), (argv, err)
        assert out.startswith(f"changed web chat channel {site_key!r}"), argv
        [channel] = _rows(migrated, "SELECT * FROM channel")
        assert (channel["status"], json.loads(channel["allowed_origins"])) == (status, origins)
        assert "\n".join(_web_lines_as_stored(migrated)) in "\n".join(_shown(run))

    changes = _rows(migrated, "SELECT action, actor, target_id FROM config_change WHERE target_type = 'channel' ORDER BY id")
    assert [(row["action"], row["actor"], row["target_id"]) for row in changes] == [
        ("channel.create", ACTOR, channel["id"]),
        ("channel.set_origins", ACTOR, channel["id"]),
        ("channel.set_status", ACTOR, channel["id"]),
        ("channel.set_status", ACTOR, channel["id"]),
    ]


@pytest.mark.integration
def test_the_web_channel_commands_hand_their_arguments_on_and_say_what_changed(migrated, run, tmp_path):
    _tenant(run)
    _bot(run, tmp_path)
    other = tmp_path / "other.json"
    other.write_text(json.dumps(_config("other"), ensure_ascii=False), encoding="utf-8")
    assert run("bot", "import", "--actor", ACTOR, "--slug", "acuven", "--file", str(other))[0] == cli.OK
    site_key = _web_channel(run)
    key = ("--actor", OTHER_ACTOR, "--site-key", site_key)

    for argv, column, stored in [
        # Stored as the service has it: lowercased, without the default port; another order is a change.
        (("web-channel", "set-origins", *key, "--allowed-origin", OTHER_ORIGIN,
          "--allowed-origin", "https://WWW.Acuven.com:443"), "allowed_origins", json.dumps([OTHER_ORIGIN, ORIGIN])),
        (("web-channel", "set-contact-number", *key, "--contact-number", OTHER_NUMBER), "contact_number", OTHER_DIGITS),
        (("web-channel", "set-privacy-url", *key, "--privacy-url", f"{PRIVACY_URL}/en"), "privacy_url", f"{PRIVACY_URL}/en"),
        (("web-channel", "set-site-daily-limit", *key, "--site-daily-limit", "250"), "site_daily_limit", 250),
        (("web-channel", "set-bot", *key, "--bot-key", "other"), "bot_key", "other"),
        (("web-channel", "set-status", *key, "--status", "active"), "status", "active"),
    ]:
        code, out, err = run(*argv)
        assert (code, err) == (cli.OK, ""), (argv, err)
        assert out.startswith(f"changed web chat channel {site_key!r}") and "recorded in config_change" in out, argv
        assert OTHER_DIGITS not in out
        [channel] = _rows(
            migrated, "SELECT channel.*, bot.bot_key FROM channel JOIN bot ON bot.id = channel.bot_id"
        )
        found = channel[column]
        assert (json.dumps(json.loads(found)) if column == "allowed_origins" else found) == stored, argv

        # The same again changes nothing, says so, and exits 0.
        before = _snapshot(migrated)
        code, out, err = run(*argv)
        assert (code, err) == (cli.OK, ""), (argv, err)
        assert out.startswith(f"nothing changed: web chat channel {site_key!r}") and "nothing recorded" in out
        assert _snapshot(migrated) == before

    later = _rows(migrated, "SELECT action FROM config_change WHERE actor = %s ORDER BY id", (OTHER_ACTOR,))
    assert [row["action"] for row in later] == [
        "channel.set_origins",
        "channel.set_contact_number",
        "channel.set_privacy_url",
        "channel.set_site_daily_limit",
        "channel.set_bot",
        "channel.set_status",
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (("web-channel", "create", "--actor", ACTOR, "--slug", "nobody", "--bot-key", "retail",
          "--allowed-origin", ORIGIN, "--contact-number", NUMBER, "--privacy-url", PRIVACY_URL), "no tenant"),
        (("web-channel", "create", "--actor", " ", "--slug", "acuven", "--bot-key", "retail",
          "--allowed-origin", ORIGIN, "--contact-number", NUMBER, "--privacy-url", PRIVACY_URL), "actor"),
        (("web-channel", "set-origins", "--actor", ACTOR, "--site-key", SITE, "--allowed-origin", "http://www.acuven.com"),
         "must be https"),
        (("web-channel", "set-origins", "--actor", ACTOR, "--site-key", SITE, "--allowed-origin", ORIGIN,
          "--allowed-origin", f"{ORIGIN}:443"), "again"),
        (("web-channel", "set-origins", "--actor", ACTOR, "--site-key", NO_SITE_KEY, "--allowed-origin", ORIGIN),
         "no web chat channel"),
        (("web-channel", "set-contact-number", "--actor", ACTOR, "--site-key", SITE, "--contact-number", "12"),
         "contact number"),
        (("web-channel", "set-privacy-url", "--actor", ACTOR, "--site-key", SITE, "--privacy-url",
          "http://www.acuven.com/privacy"), "https address"),
        (("web-channel", "set-site-daily-limit", "--actor", ACTOR, "--site-key", SITE, "--site-daily-limit", "0"),
         "site daily limit"),
        (("web-channel", "set-bot", "--actor", ACTOR, "--site-key", SITE, "--bot-key", "nobody"), "no bot"),
        (("web-channel", "set-status", "--actor", ACTOR, "--site-key", SITE, "--status", "closed"), "channel status"),
        (("web-channel", "set-status", "--actor", ACTOR, "--site-key", "ws_not-a-key", "--status", "active"),
         "no web chat channel"),
    ],
)
def test_a_web_channel_refusal_exits_1_says_why_and_changes_nothing(migrated, run, tmp_path, argv, says):
    _tenant(run)
    _bot(run, tmp_path)
    site_key = _web_channel(run)
    before = _snapshot(migrated)

    code, out, err = run(*_with_site_key(argv, site_key))

    assert code == cli.FAILED
    assert says in err and out == ""
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_web_channel_is_not_enabled_while_its_bot_is_disabled(migrated, run, tmp_path):
    _tenant(run)
    _bot(run, tmp_path)
    site_key = _web_channel(run)
    assert run("bot", "set-status", "--actor", ACTOR, "--slug", "acuven", "--bot-key", "retail",
               "--status", "disabled")[0] == cli.OK
    before = _snapshot(migrated)

    code, out, err = run("web-channel", "set-status", "--actor", ACTOR, "--site-key", site_key, "--status", "active")

    assert (code, out) == (cli.FAILED, "")
    assert "enable the bot or give the channel another one first" in err
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_tenant_show_keeps_a_whatsapp_channel_word_for_word_beside_a_web_channel(migrated, run, tmp_path):
    _tenant(run)
    _meta_app(run)
    _bot(run, tmp_path)
    assert run(*CREATE_CHANNEL, stdin=f"{TOKEN}\n")[0] == cli.OK
    alone = _shown(run)
    whatsapp = alone[alone.index("channels: 1") + 1:]
    assert len(whatsapp) == 4 and whatsapp[0].startswith(f"  {PNID}  ")

    _web_channel(run)
    beside = _shown(run)

    channels = beside.index("channels: 2")
    assert beside[channels + 1:channels + 5] == whatsapp
    assert beside[channels + 5:] == _web_lines_as_stored(migrated)
