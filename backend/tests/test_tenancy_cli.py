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
from unittest.mock import patch

import pymysql
import pytest

from app.bots import registry
from app.config import settings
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


# The web chat channel's operations (CHAT-TASK-162), whose commands are CHAT-TASK-163's.
WITHOUT_COMMANDS = (
    service.create_web_channel,
    service.set_web_channel_origins,
    service.set_web_channel_contact_number,
    service.set_web_channel_privacy_url,
    service.set_web_channel_site_daily_limit,
    service.set_web_channel_bot,
    service.set_web_channel_status,
)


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
    assert len(WITHOUT_COMMANDS) == len(set(WITHOUT_COMMANDS)) == 7
    # Exactly these have no command yet: one more or one fewer fails.
    assert operations - set(commands) == set(WITHOUT_COMMANDS)
    assert set(commands) == operations - set(WITHOUT_COMMANDS)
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
