"""The Demo instance's industry demo tenant (CHAT-TASK-011): `seed_demo` and `demo seed`.

What needs no database -- the command's usage, its place in the app, what is
refused before anything is read -- are unit tests. Everything that writes is
marked integration and runs against the migrated database, the rows it starts
from written with the migration tests' own helpers. The key is made from one
repeated byte and the credentials are short example values, so no file carries
anything that looks like a real one.
"""
import base64
import io
import json
import re
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import pymysql
import pytest

from app.bots.registry import DATA_DIR, BotConfig
from app.config import settings
from app.tenancy import cli, db, seed_demo, service, vault
from tests.test_migrations import (
    _snapshot,
    at_head,
    channel_row,
    insert,
    meta_app_row,
    raw,
    tenant_row,
)

BACKEND = Path(__file__).resolve().parents[1]

KEY = base64.b64encode(bytes([5]) * 32).decode()
APP_SECRET = "demo-app-secret"
VERIFY_TOKEN = "demo-verify-token"
TOKEN = "demo-business-token"
CREDENTIALS = (APP_SECRET, VERIFY_TOKEN, TOKEN)
ACTOR = "kelvin"
APP_ID = "1000000001"
OTHER_APP_ID = "1000000002"
APP_NAME = "Acuven Connect"
PNID = "3000000001"
WABA_ID = "2000000001"
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"
# Not the default of 100, so the channel's is shown to come from the settings.
DAILY_LIMIT = 40

SEED = (
    "demo", "seed", "--actor", ACTOR, "--app-id", APP_ID, "--app-name", APP_NAME,
    "--waba-id", WABA_ID, "--display-number", NUMBER,
)


def _json_bots(bots_dir=DATA_DIR) -> dict[str, BotConfig]:
    """Each JSON file's BotConfig, read directly, by its id."""
    bots = [BotConfig(**json.loads(path.read_text(encoding="utf-8"))) for path in sorted(bots_dir.glob("*.json"))]
    return {bot.id: bot for bot in bots}


def _cli(capsys, monkeypatch, *argv):
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- without a database


def test_the_slug_is_the_one_chat_028_reads():
    assert seed_demo.SLUG == "industry-demo"


def test_the_command_is_not_a_service_operation_and_needs_an_actor(capsys, monkeypatch):
    [command] = [command for command in cli.COMMANDS if (command.group, command.name) == ("demo", "seed")]
    assert command.operation is None
    assert command.credentials == ()

    without_actor = [part for part in SEED if part not in ("--actor", ACTOR)]
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *without_actor)

    assert code == cli.USAGE_ERROR
    assert "--actor" in err
    engine.assert_not_called()


@pytest.mark.parametrize("credential", ["--app-secret", "--verify-token", "--business-token", "--phone-number-id"])
def test_a_credential_or_the_phone_number_id_is_not_an_argument(capsys, monkeypatch, credential):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *SEED, credential, "3000000009")

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()


def test_the_help_names_the_settings_it_reads(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, "demo", "seed", "--help")

    assert code == cli.OK
    for name in ("--actor", "--app-id", "--app-name", "--waba-id", "--display-number", seed_demo.ACCESS_TOKEN_VAR):
        assert name in out


@pytest.mark.parametrize(("actor", "app_id", "says"), [(" ", APP_ID, "actor"), (ACTOR, "app", "app_id")])
def test_a_bad_actor_or_app_id_is_refused_before_the_database(actor, app_id, says):
    # No connection at all: nothing may be asked of one.
    with pytest.raises(service.Refused, match=says):
        seed_demo.seed(None, actor=actor, app_id=app_id)


def test_the_module_runs_no_sql_of_its_own():
    source = Path(seed_demo.__file__).read_text(encoding="utf-8")

    assert ".execute(" not in source
    assert not re.search(r"^\s*import sqlalchemy", source, re.MULTILINE)
    assert not re.search(r"(?i)\b(select|insert\s+into|update|delete\s+from)\s+`?\w+`?\s", source)


def test_only_the_cli_uses_the_demo_seed():
    """The command line runs it; CHAT-028's bots registry may read its SLUG, inside a function."""
    imports = re.compile(
        r"^\s*(from\s+app\.tenancy\s+import\s.*\bseed_demo\b|(from|import)\s+app\.tenancy\.seed_demo\b)",
        re.MULTILINE,
    )
    users = [
        path.relative_to(BACKEND).as_posix()
        for path in (BACKEND / "app").rglob("*.py")
        if imports.search(path.read_text(encoding="utf-8"))
    ]
    assert "app/tenancy/cli.py" in users
    assert set(users) <= {"app/tenancy/cli.py", "app/bots/registry.py"}


# --- against the migrated database


def _configured(**overrides):
    values = {
        "chatbot_secrets_key": KEY,
        "chatbot_secrets_key_previous": "",
        "whatsapp_app_secret": APP_SECRET,
        "whatsapp_verify_token": VERIFY_TOKEN,
        "whatsapp_access_token": TOKEN,
        "whatsapp_phone_number_id": PNID,
        "whatsapp_daily_msg_limit": DAILY_LIMIT,
    }
    return patch.multiple(settings, **{**values, **overrides})


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated; MYSQL_URL and CHATBOT_ENV point at it."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    with _configured():
        yield mysql_url


@pytest.fixture
def engine(migrated):
    engine = db.engine_from_url(migrated, feature="the demo seed tests")
    yield engine
    engine.dispose()


def _seed(engine, **overrides) -> seed_demo.Seeded:
    """`seed` in a transaction of its own, committed even when it is refused.

    So a test that finds nothing written after a refusal shows it came before any
    write, not that a rollback hid one. Any other error rolls back.
    """
    arguments = {
        "actor": ACTOR,
        "app_id": APP_ID,
        "app_name": APP_NAME,
        "waba_id": WABA_ID,
        "display_number": NUMBER,
        **overrides,
    }
    with engine.begin() as connection:
        try:
            return seed_demo.seed(connection, **arguments)
        except service.Refused as error:
            refused = error
    raise refused


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _opened(data, table, column) -> str:
    return vault.decrypt(data, table=table, column=column).plaintext


def _seed_rows(url, *rows) -> list[int]:
    """Each (table, values) inserted, in order; their ids."""
    conn = raw(url)
    try:
        return [insert(conn, table, values) for table, values in rows]
    finally:
        conn.close()


def _bots_copy(tmp_path) -> Path:
    copy = tmp_path / "bots"
    copy.mkdir()
    for path in DATA_DIR.glob("*.json"):
        shutil.copy(path, copy / path.name)
    return copy


@pytest.mark.integration
def test_seeding_from_nothing(engine, migrated):
    seeded = _seed(engine)

    [tenant] = _rows(migrated, "SELECT * FROM tenant")
    assert (tenant["slug"], tenant["name"], tenant["kind"], tenant["status"], tenant["default_handover"]) == (
        seed_demo.SLUG, "行业演示", "demo", "active", "workbench"
    )
    assert tenant["retention_months"] == service.DEFAULT_RETENTION_MONTHS
    assert seed_demo.DEFAULT_HANDOVER == service.WORKBENCH

    [app] = _rows(migrated, "SELECT * FROM meta_app")
    assert (app["app_id"], app["name"]) == (APP_ID, APP_NAME)
    assert _opened(app["app_secret_enc"], "meta_app", "app_secret_enc") == APP_SECRET
    assert _opened(app["verify_token_enc"], "meta_app", "verify_token_enc") == VERIFY_TOKEN

    [channel] = _rows(migrated, "SELECT * FROM channel")
    assert (channel["tenant_id"], channel["meta_app_id"], channel["kind"], channel["status"]) == (
        tenant["id"], app["id"], "whatsapp", "active"
    )
    assert (channel["phone_number_id"], channel["waba_id"], channel["display_number"]) == (PNID, WABA_ID, DIGITS)
    assert (channel["bot_selection"], channel["bot_id"], channel["handover"], channel["coexistence"]) == (
        "menu", None, None, 0
    )
    assert (channel["daily_limit"], channel["reply_scope"]) == (DAILY_LIMIT, "everyone")
    # Following the tenant's default, and not linked to the CRM: the seed does not link it.
    assert (channel["assignment_enabled"], channel["crm_linked"]) == (0, 0)
    assert _opened(channel["business_token_enc"], "channel", "business_token_enc") == TOKEN

    bots = _rows(migrated, "SELECT * FROM bot ORDER BY id")
    expected = _json_bots()
    assert len(expected) == 5
    assert {bot["bot_key"] for bot in bots} == set(expected)
    for bot in bots:
        assert (bot["tenant_id"], bot["status"]) == (tenant["id"], "active")
        stored = BotConfig.model_validate(json.loads(bot["config"]))
        for field in BotConfig.model_fields:
            assert getattr(stored, field) == getattr(expected[bot["bot_key"]], field), (bot["bot_key"], field)

    changes = _rows(migrated, "SELECT * FROM config_change ORDER BY id")
    assert [(row["action"], row["actor"], row["target_id"]) for row in changes] == [
        ("tenant.create", ACTOR, tenant["id"]),
        ("meta_app.create", ACTOR, app["id"]),
        ("channel.create", ACTOR, channel["id"]),
        ("channel.set_reply_scope", ACTOR, channel["id"]),
        # By the files' names: food, hotel, realestate, retail, saas.
        *[("bot.import", ACTOR, bot["id"]) for bot in bots],
    ]
    assert [bot["bot_key"] for bot in bots] == sorted(path.stem for path in DATA_DIR.glob("*.json"))

    assert (seeded.tenant.state, seeded.meta_app.state, seeded.channel.state) == (
        seed_demo.CREATED, seed_demo.CREATED, seed_demo.CREATED
    )
    assert [done.state for done in seeded.bots] == [seed_demo.IMPORTED] * 5


@pytest.mark.integration
def test_seeding_again_writes_nothing(engine, migrated):
    _seed(engine)
    before = _snapshot(migrated)

    seeded = _seed(engine)

    assert _snapshot(migrated) == before
    assert (seeded.tenant.state, seeded.meta_app.state, seeded.channel.state) == (
        seed_demo.KEPT, seed_demo.KEPT, seed_demo.KEPT
    )
    assert [done.state for done in seeded.bots] == [seed_demo.UNCHANGED] * 5


@pytest.mark.integration
def test_a_tenant_seeded_when_the_default_was_crm_inbox_is_left_as_it_is(engine, migrated):
    """Seeded before CHAT-TASK-152, the tenant hands over to crm_inbox by default: run again, not a thing changes."""
    _seed(engine)
    with engine.begin() as connection:
        # The one tenant there.
        connection.exec_driver_sql("UPDATE tenant SET default_handover = 'crm_inbox'")
    before = _snapshot(migrated)

    seeded = _seed(engine)

    assert _snapshot(migrated) == before
    assert _rows(migrated, "SELECT default_handover FROM tenant")[0]["default_handover"] == "crm_inbox"
    [channel] = _rows(migrated, "SELECT handover, crm_linked FROM channel")
    assert (channel["handover"], channel["crm_linked"]) == (None, 0)
    assert (seeded.tenant.state, seeded.meta_app.state, seeded.channel.state) == (
        seed_demo.KEPT, seed_demo.KEPT, seed_demo.KEPT
    )


@pytest.mark.integration
def test_what_is_there_is_left_as_it_is_whatever_the_settings_now_say(engine, migrated):
    _seed(engine)
    with engine.begin() as connection:
        service.set_channel_reply_scope(connection, actor=ACTOR, phone_number_id=PNID, reply_scope="nobody")
        service.set_channel_handover(connection, actor=ACTOR, phone_number_id=PNID, handover="workbench")
    before = _snapshot(migrated)

    with _configured(
        whatsapp_app_secret="demo-app-secret-2",
        whatsapp_verify_token="demo-verify-token-2",
        whatsapp_access_token="demo-token-2",
        whatsapp_daily_msg_limit=7,
    ):
        _seed(engine, app_name="Another name", waba_id="2000000009", display_number="+65 9123 4567")

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_values_are_only_needed_for_what_is_created(engine, migrated):
    _seed(engine)
    before = _snapshot(migrated)

    with _configured(whatsapp_app_secret="", whatsapp_verify_token="", whatsapp_access_token=""):
        seeded = _seed(engine, app_name=None, waba_id=None, display_number=None)

    assert _snapshot(migrated) == before
    assert seeded.channel.state == seed_demo.KEPT


@pytest.mark.integration
def test_an_existing_meta_app_is_used_without_its_credentials(engine, migrated):
    [app_id] = _seed_rows(migrated, ("meta_app", meta_app_row(APP_ID, name="Existing")))
    [app_before] = _rows(migrated, "SELECT * FROM meta_app")

    with _configured(whatsapp_app_secret="", whatsapp_verify_token=""):
        seeded = _seed(engine, app_name=None)

    assert seeded.meta_app == seed_demo.Done(f"Meta App {APP_ID!r}", app_id, seed_demo.KEPT)
    assert _rows(migrated, "SELECT * FROM meta_app") == [app_before]
    [channel] = _rows(migrated, "SELECT * FROM channel")
    assert channel["meta_app_id"] == app_id
    assert [row["action"] for row in _rows(migrated, "SELECT action FROM config_change ORDER BY id")][:3] == [
        "tenant.create", "channel.create", "channel.set_reply_scope"
    ]


@pytest.mark.integration
def test_a_changed_file_replaces_only_its_bot(engine, migrated, tmp_path):
    bots_dir = _bots_copy(tmp_path)
    _seed(engine, bots_dir=bots_dir)
    before = _snapshot(migrated)
    bots_before = {row["bot_key"]: row for row in _rows(migrated, "SELECT * FROM bot")}
    changes_before = _rows(migrated, "SELECT * FROM config_change ORDER BY id")

    retail = bots_dir / "retail.json"
    config = json.loads(retail.read_text(encoding="utf-8"))
    config["persona_prompt"] += " Always greet in Malay first."
    retail.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    seeded = _seed(engine, bots_dir=bots_dir)

    after = _snapshot(migrated)
    for table in ("tenant", "meta_app", "channel", "chatbot_instance"):
        assert after[table] == before[table], table
    bots_after = {row["bot_key"]: row for row in _rows(migrated, "SELECT * FROM bot")}
    assert set(bots_after) == set(bots_before)
    for key, row in bots_after.items():
        if key != "retail":
            assert row == bots_before[key], key
    assert BotConfig.model_validate(json.loads(bots_after["retail"]["config"])) == BotConfig(**config)

    changes = _rows(migrated, "SELECT * FROM config_change ORDER BY id")
    assert changes[: len(changes_before)] == changes_before
    [added] = changes[len(changes_before):]
    assert (added["action"], added["target_id"], added["actor"]) == ("bot.import", bots_after["retail"]["id"], ACTOR)
    assert {done.what: done.state for done in seeded.bots} == {
        "bot 'food' from food.json": seed_demo.UNCHANGED,
        "bot 'hotel' from hotel.json": seed_demo.UNCHANGED,
        "bot 'realestate' from realestate.json": seed_demo.UNCHANGED,
        "bot 'retail' from retail.json": seed_demo.REPLACED,
        "bot 'saas' from saas.json": seed_demo.UNCHANGED,
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    ("setting", "argument", "says"),
    [
        ("whatsapp_app_secret", None, seed_demo.APP_SECRET_VAR),
        ("whatsapp_verify_token", None, seed_demo.VERIFY_TOKEN_VAR),
        ("whatsapp_access_token", None, seed_demo.ACCESS_TOKEN_VAR),
        ("whatsapp_phone_number_id", None, seed_demo.PHONE_NUMBER_ID_VAR),
        (None, "app_name", seed_demo.APP_NAME_ARG),
        (None, "waba_id", seed_demo.WABA_ID_ARG),
        (None, "display_number", seed_demo.DISPLAY_NUMBER_ARG),
    ],
)
def test_a_missing_value_is_refused_by_name_and_nothing_is_written(engine, migrated, setting, argument, says):
    before = _snapshot(migrated)
    overrides = {argument: None} if argument else {}

    with _configured(**({setting: ""} if setting else {})):
        with pytest.raises(service.Refused) as refused:
            _seed(engine, **overrides)

    message = str(refused.value)
    assert message.startswith(says) and "not set" in message
    for credential in CREDENTIALS:
        assert credential not in message
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_an_invalid_credential_is_refused_by_name_without_quoting_it(engine, migrated):
    before = _snapshot(migrated)

    with _configured(whatsapp_access_token="demo business token"):
        with pytest.raises(service.Refused) as refused:
            _seed(engine)

    message = str(refused.value)
    assert message.startswith(seed_demo.ACCESS_TOKEN_VAR) and "whitespace" in message
    assert "demo business token" not in message
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_file_that_is_not_a_bot_is_refused_by_name_before_anything_is_written(engine, migrated, tmp_path):
    bots_dir = _bots_copy(tmp_path)
    # Last by name, so every real bot would be imported before it.
    (bots_dir / "zzz.json").write_text(json.dumps({"id": "zzz"}), encoding="utf-8")
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match=r"^zzz\.json: the bot configuration is not a valid BotConfig"):
        _seed(engine, bots_dir=bots_dir)

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_file_declaring_a_tool_the_demo_does_not_have_is_refused_by_name_before_anything_is_written(
    engine, migrated, tmp_path
):
    bots_dir = _bots_copy(tmp_path)
    config = json.loads((bots_dir / "retail.json").read_text(encoding="utf-8"))
    config["id"] = "zzz"
    config["tools"] = [*config["tools"], "check_stock"]
    # Last by name, so every real bot would be imported before it.
    (bots_dir / "zzz.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match=r"^zzz\.json: bot 'zzz' declares tools the demo instance does not have: check_stock\."):
        _seed(engine, bots_dir=bots_dir)

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_tenant_with_the_slug_that_is_not_a_demo_tenant_is_refused(engine, migrated):
    _seed_rows(migrated, ("tenant", tenant_row(seed_demo.SLUG, kind="customer")))
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match="customer, not demo"):
        _seed(engine)

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_demo_number_in_another_tenant_is_refused(engine, migrated):
    tenant_id, app_id = _seed_rows(migrated, ("tenant", tenant_row("acuven")), ("meta_app", meta_app_row(APP_ID)))
    _seed_rows(migrated, ("channel", channel_row(tenant_id, app_id, PNID)))
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match="belongs to the tenant 'acuven'"):
        _seed(engine)

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_demo_number_through_another_meta_app_is_refused(engine, migrated):
    tenant_id, other_app = _seed_rows(
        migrated,
        ("tenant", tenant_row(seed_demo.SLUG, kind="demo")),
        ("meta_app", meta_app_row(OTHER_APP_ID)),
    )
    _seed_rows(migrated, ("channel", channel_row(tenant_id, other_app, PNID, bot_selection="menu")))
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match=f"Meta App '{OTHER_APP_ID}', not '{APP_ID}'"):
        _seed(engine)

    assert _snapshot(migrated) == before


# --- the command


@pytest.fixture
def run(capsys, monkeypatch):
    """`main` in-process, keeping every output so none can be shown to carry a credential."""
    outputs: list[str] = []

    def run(*argv):
        code, out, err = _cli(capsys, monkeypatch, *argv)
        outputs.extend([out, err])
        return code, out, err

    yield run
    for text in outputs:
        for credential in CREDENTIALS:
            assert credential not in text
        assert DIGITS not in text
        assert "Traceback" not in text


@pytest.mark.integration
def test_the_command_seeds_and_says_what_it_did(migrated, run):
    code, out, err = run(*SEED)

    assert (code, err) == (cli.OK, ""), err
    lines = out.splitlines()
    assert lines[0].startswith(f"created tenant '{seed_demo.SLUG}'")
    assert lines[1].startswith(f"created Meta App '{APP_ID}'")
    assert lines[2].startswith(f"created channel '{PNID}'") and "everyone" in lines[2]
    assert [line.split(" (id")[0] for line in lines[3:]] == [
        f"imported bot '{key}' from {key}.json" for key in sorted(_json_bots())
    ]
    [tenant] = _rows(migrated, "SELECT * FROM tenant")
    assert tenant["slug"] == seed_demo.SLUG
    before = _snapshot(migrated)

    code, out, err = run(*SEED)

    assert (code, err) == (cli.OK, ""), err
    lines = out.splitlines()
    assert all(line.startswith("already there, left as it was") for line in lines[:3])
    assert len(lines) == 8 and all(line.startswith("nothing changed: bot") for line in lines[3:])
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_command_refuses_a_missing_value_by_name(migrated, run):
    before = _snapshot(migrated)

    code, out, err = run(*[part for part in SEED if part not in ("--waba-id", WABA_ID)])
    assert code == cli.FAILED
    assert seed_demo.WABA_ID_ARG in err and out == ""

    with _configured(whatsapp_access_token=""):
        code, out, err = run(*SEED)
    assert code == cli.FAILED
    assert seed_demo.ACCESS_TOKEN_VAR in err and out == ""

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_command_refuses_a_tenant_that_is_not_the_demo_one(migrated, run):
    _seed_rows(migrated, ("tenant", tenant_row(seed_demo.SLUG, kind="internal")))
    before = _snapshot(migrated)

    code, out, err = run(*SEED)

    assert code == cli.FAILED
    assert "internal, not demo" in err and out == ""
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_production_instance_is_refused_as_the_service_says(mysql_url, monkeypatch, run):
    at_head(monkeypatch, mysql_url, "production")
    monkeypatch.setenv("CHATBOT_ENV", "production")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    before = _snapshot(mysql_url)

    with _configured():
        code, out, err = run(*SEED)

    assert code == cli.FAILED
    assert out == ""
    assert err == (
        f"{cli.PROG}: error: a demo tenant can only be created in the demo instance; "
        "this database is the production instance's\n"
    )
    assert _snapshot(mysql_url) == before
