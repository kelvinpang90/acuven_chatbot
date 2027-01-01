"""The bot and channel services (CHAT-TASK-027): the checks, the operations, their records.

The checks, and what is refused before the database is touched, are unit tests.
Everything that writes is marked integration and runs against the migrated
database, the rows it starts from written with the migration tests' own helpers.
The key is made from one repeated byte and the credentials are short example
values, so no file carries anything that looks like a real one.
"""
import base64
import json
import logging
import re
from contextlib import contextmanager
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.bots import registry
from app.config import settings
from app.integrations import capabilities
from app.tenancy import db, models, service, vault
from tests.test_business_systems_migration import MOMENT, capability_row, integration_row
from tests.test_integrations_capabilities import OFF, ON_WHATSAPP, WHATSAPP, stored
from tests.test_migrations import (
    at_head,
    bot_row,
    channel_row,
    insert,
    meta_app_row,
    raw,
    tenant_row,
)

KEY = base64.b64encode(bytes([2]) * 32).decode()
TOKEN = "demo-business-token"
ACTOR = "kelvin"
PNID = "3000000001"
OTHER_PNID = "3000000002"
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"


@contextmanager
def keys(current: str = KEY):
    with patch.multiple(settings, chatbot_secrets_key=current, chatbot_secrets_key_previous=""):
        yield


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


# --- the checks, without a database


@pytest.mark.parametrize(
    ("number", "digits"),
    [
        (NUMBER, DIGITS),
        ("60123456789", DIGITS),
        ("(60) 12 345-6789", DIGITS),
        ("+65 9123 4567", "6591234567"),
        ("12345678", "12345678"),
        ("1" * 15, "1" * 15),
    ],
)
def test_a_number_is_kept_as_its_digits(number, digits):
    assert service.check_number(number, "display number") == digits


@pytest.mark.parametrize(
    "number",
    [
        "",
        "+",
        "1234567",
        "1" * 16,
        "012345678",
        "+0 12-345 6789",
        "60.12.345.6789",
        "60123456789x",
        "60\t123456789",
        "60123456789\n",
        "６０１２３４５６７８９",
        "٦٠١٢٣٤٥٦٧٨٩",
        60123456789,
        None,
    ],
)
def test_any_other_number_is_refused_without_quoting_it(number):
    with pytest.raises(service.Refused, match="display number") as refused:
        service.check_number(number, "display number")

    message = str(refused.value)
    assert "12345" not in message and "１２３" not in message and "١٢٣" not in message


def test_a_list_of_numbers_keeps_each_once_in_the_order_given():
    numbers = [NUMBER, "+65 9123 4567", DIGITS, "6591234567", "12345678"]

    assert service.check_numbers(numbers, "reply numbers") == [DIGITS, "6591234567", "12345678"]
    assert service.check_numbers((NUMBER,), "reply numbers") == [DIGITS]
    assert service.check_numbers([], "reply numbers") == []


@pytest.mark.parametrize("numbers", [DIGITS, None, {DIGITS}, 60123456789])
def test_numbers_that_are_not_a_list_are_refused(numbers):
    with pytest.raises(service.Refused, match="list"):
        service.check_numbers(numbers, "reply numbers")


def test_a_bad_number_in_a_list_is_named_by_its_place_not_its_value():
    with pytest.raises(service.Refused, match="number 2 of the admin numbers") as refused:
        service.check_numbers([DIGITS, "0123456789"], "admin numbers")

    assert "123456789" not in str(refused.value)


@pytest.mark.parametrize("value", ["1", PNID, "9" * 32])
def test_a_phone_number_id_or_waba_id_is_digits(value):
    assert service.check_meta_id(value, "phone_number_id") == value
    assert service.check_meta_id(value, "waba_id") == value


@pytest.mark.parametrize("value", ["", "9" * 33, "12a", " 12", "12\n", "+12", "١٢", 3000000001, None])
def test_any_other_phone_number_id_or_waba_id_is_refused(value):
    for what in ("phone_number_id", "waba_id"):
        with pytest.raises(service.Refused, match=what):
            service.check_meta_id(value, what)


@pytest.mark.parametrize("limit", [1, 100, 4294967295])
def test_a_daily_limit_is_what_the_column_holds(limit):
    assert service.check_daily_limit(limit) == limit


@pytest.mark.parametrize("limit", [0, -1, 4294967296, True, "100", 1.5, None])
def test_a_daily_limit_outside_it_is_refused(limit):
    with pytest.raises(service.Refused, match="daily limit"):
        service.check_daily_limit(limit)


def test_a_flag_is_true_or_false_and_nothing_else():
    assert service.check_flag(True, "coexistence") is True
    assert service.check_flag(False, "coexistence") is False
    for value in (1, 0, "true", None):
        with pytest.raises(service.Refused, match="coexistence"):
            service.check_flag(value, "coexistence")


def test_a_channels_handover_is_phone_app_or_the_workbench_or_none():
    assert service.check_handover(None) is None
    for handover in service.HANDOVERS:
        assert service.check_handover(handover) == handover
    # whatsapp_link is a web chat channel's alone (DESIGN_WEB_CHAT.md D-3).
    for handover in ("email", "", "Phone_App", "crm_inbox", "whatsapp_link"):
        with pytest.raises(service.Refused, match="channel handover must be one of phone_app, workbench"):
            service.check_handover(handover)


@pytest.mark.parametrize("bot_key", ["retail", "a", "7", "real_estate", "food-2", "-", "x" * 32])
def test_a_bot_key_is_lowercase_letters_digits_underscores_and_hyphens(bot_key):
    assert service.check_bot_key(bot_key) == bot_key


@pytest.mark.parametrize("bot_key", ["", "Retail", "a b", "a.b", "x" * 33, "é", "retail\n", None, 7])
def test_any_other_bot_key_is_refused(bot_key):
    with pytest.raises(service.Refused, match="bot_key"):
        service.check_bot_key(bot_key)


def test_a_bot_configuration_is_checked_by_botconfig_and_kept_whole():
    bot_key, stored = service.check_bot_config({**_config(), "unknown": "dropped"})

    assert bot_key == "retail"
    assert stored == registry.BotConfig(**_config()).model_dump(mode="json")
    # The defaults are written out: every field of the model is stored.
    assert set(stored) == set(registry.BotConfig.model_fields)
    assert (stored["tools"], stored["model"], stored["sequential_tools"]) == ([], None, False)


def test_a_bots_own_configuration_from_the_registry_is_taken_as_it_is():
    bot = registry.get_bot("retail")

    assert service.check_bot_config(bot) == ("retail", bot.model_dump(mode="json"))
    assert service.check_bot_config(bot.model_dump()) == ("retail", bot.model_dump(mode="json"))


@pytest.mark.parametrize(
    ("config", "says"),
    [
        ({key: value for key, value in _config().items() if key != "persona_prompt"}, "persona_prompt"),
        (_config(name={"zh": "零售"}), "name"),
        (_config(tools="crm"), "tools"),
        (_config(bot_key="Retail"), "bot_key"),
        (_config(bot_key="x" * 33), "bot_key"),
        (_config(bot_key=7), "id"),
        ([], "BotConfig"),
        (None, "BotConfig"),
    ],
)
def test_a_configuration_that_is_not_a_botconfig_is_refused(config, says):
    with pytest.raises(service.Refused, match=says):
        service.check_bot_config(config)


def test_a_bots_tools_are_checked_against_the_instances_catalogue():
    demo_only = _config(tools=["erp_get_inventory", "request_human_help"])

    assert service.check_bot_tools(demo_only, "demo") == service.check_bot_config(demo_only)
    assert service.check_bot_tools(_config(tools=["request_human_help"]), "production")[0] == "retail"
    with pytest.raises(service.Refused, match="production instance does not have: erp_get_inventory") as refused:
        service.check_bot_tools(demo_only, "production")
    assert "Known tools: request_human_help." in str(refused.value)
    with pytest.raises(service.Refused, match="BotConfig"):
        service.check_bot_tools({"id": "retail"}, "demo")


def test_a_channel_says_how_it_chooses_its_bot():
    assert service.check_bot_choice("single", "retail") == ("single", "retail")
    assert service.check_bot_choice("menu", None) == ("menu", None)
    for selection, bot_key, says in [
        (None, None, "bot selection"),
        ("all", None, "bot selection"),
        ("single", None, "bot_key"),
        ("single", "Retail", "bot_key"),
        ("menu", "retail", "no bot"),
    ]:
        with pytest.raises(service.Refused, match=says):
            service.check_bot_choice(selection, bot_key)


def test_only_a_whatsapp_channel_can_be_handed_over_to_the_workbench():
    # D-24: the web channel comes before the workbench takes it.
    assert service.workbench_allowed("whatsapp") is True
    for kind in ("web", "wecom", "", "WhatsApp"):
        assert service.workbench_allowed(kind) is False


def test_a_channels_handover_is_its_own_or_its_tenants_default():
    assert service.effective_handover(None, "workbench") == "workbench"
    assert service.effective_handover("phone_app", "workbench") == "phone_app"
    assert service.effective_handover("workbench", "crm_inbox") == "workbench"


def test_the_models_lists_are_the_ones_checked():
    assert service.BOT_SELECTIONS == ("single", "menu")
    assert service.REPLY_SCOPES == ("nobody", "listed", "everyone")
    assert service.ON_OFF == ("active", "disabled")
    # The web chat's kind is the models' since migration 0015; its channels are test_tenancy_web_channels.py's.
    assert service.CHANNEL_KINDS == ("whatsapp", "webchat")
    assert service.WHATSAPP == "whatsapp"
    assert service.WEBCHAT == "webchat"


# --- refused before the database or the vault is touched


CHANNEL = {
    "slug": "acuven",
    "app_id": "1000000001",
    "phone_number_id": PNID,
    "waba_id": "2000000001",
    "display_number": NUMBER,
    "business_token": TOKEN,
    "bot_selection": "single",
    "bot_key": "retail",
}

WRITES = [
    (service.import_bot, {"slug": "acuven", "config": _config()}),
    (service.set_bot_status, {"slug": "acuven", "bot_key": "retail", "status": "disabled"}),
    (service.create_channel, CHANNEL),
    (service.set_channel_business_token, {"phone_number_id": PNID, "business_token": TOKEN}),
    (service.set_channel_reply_scope, {"phone_number_id": PNID, "reply_scope": "listed", "reply_numbers": [NUMBER]}),
    (service.set_channel_admin_numbers, {"phone_number_id": PNID, "admin_numbers": [NUMBER]}),
    (service.set_channel_handover, {"phone_number_id": PNID, "handover": "phone_app"}),
    (service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "single", "bot_key": "food"}),
    (service.set_channel_daily_limit, {"phone_number_id": PNID, "daily_limit": 20}),
    (service.set_channel_coexistence, {"phone_number_id": PNID, "coexistence": True}),
    (service.set_channel_status, {"phone_number_id": PNID, "status": "disabled"}),
]


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_every_write_needs_an_actor(operation, arguments, actor):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match="actor"):
        operation(None, actor=actor, **arguments)


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ({"bot_selection": None, "bot_key": None}, "bot selection"),
        ({"bot_key": None}, "bot_key"),
        ({"bot_selection": "menu"}, "no bot"),
        ({"phone_number_id": "+3000000001"}, "phone_number_id"),
        ({"waba_id": ""}, "waba_id"),
        ({"display_number": "0123456789"}, "display number"),
        ({"app_id": "app"}, "app_id"),
        ({"slug": "Acuven"}, "slug"),
        ({"coexistence": 1}, "coexistence"),
        ({"handover": "email"}, "handover"),
        ({"handover": "crm_inbox"}, "channel handover must be one of phone_app, workbench; got 'crm_inbox'"),
        ({"handover": "whatsapp_link"}, "channel handover must be one of phone_app, workbench; got 'whatsapp_link'"),
        ({"daily_limit": 0}, "daily limit"),
        ({"business_token": "demo token"}, "business token"),
    ],
)
def test_a_refused_channel_is_refused_before_the_database_or_the_vault(arguments, says):
    with patch.object(vault, "encrypt") as encrypt, keys():
        with pytest.raises(service.Refused, match=says):
            service.create_channel(None, actor=ACTOR, **{**CHANNEL, **arguments})

    encrypt.assert_not_called()


@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.set_channel_handover, {"phone_number_id": PNID}),
        (service.connect_channel, CHANNEL),
    ],
)
def test_no_whatsapp_channel_is_handed_over_to_the_whatsapp_link(operation, arguments):
    """DESIGN_WEB_CHAT.md D-3: only the channel column's CHECK takes it, for web chat channels."""
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused) as refused:
        operation(None, actor=ACTOR, handover="whatsapp_link", **arguments)
    assert str(refused.value) == "the channel handover must be one of phone_app, workbench; got 'whatsapp_link'"


def test_a_refused_business_token_never_reaches_the_vault():
    with patch.object(vault, "encrypt") as encrypt, keys():
        for token in ("", "demo\x00", "x" * (vault.MAX_PLAINTEXT_BYTES + 1)):
            with pytest.raises(service.Refused, match="business token") as refused:
                service.set_channel_business_token(None, actor=ACTOR, phone_number_id=PNID, business_token=token)
            assert "demo" not in str(refused.value) and "xxxx" not in str(refused.value)

    encrypt.assert_not_called()


# --- against the migrated database


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    return mysql_url


@pytest.fixture
def engine(migrated):
    engine = db.engine_from_url(migrated, feature="the channel tests")
    yield engine
    engine.dispose()


def _run(engine, operation, **arguments):
    """One operation in a transaction of its own, committed."""
    with keys(), engine.begin() as connection:
        return operation(connection, **arguments)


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


def _json(rows, *columns):
    for row in rows:
        for column in columns:
            row[column] = json.loads(row[column])
    return rows


def _bots(url):
    return _json(_rows(url, "SELECT * FROM bot ORDER BY id"), "config")


def _channels(url):
    return _json(_rows(url, "SELECT * FROM channel ORDER BY id"), "reply_numbers", "admin_numbers")


def _records(url):
    return _json(_rows(url, "SELECT * FROM config_change ORDER BY id"), "changes")


def _everything(url):
    return {
        "tenant": _rows(url, "SELECT * FROM tenant ORDER BY id"),
        "meta_app": _rows(url, "SELECT * FROM meta_app ORDER BY id"),
        "bot": _bots(url),
        "channel": _channels(url),
        "config_change": _records(url),
    }


def _seed(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _world(url, kind="customer", slug="acuven", app_id="1000000001", bots=("retail",)) -> dict:
    """A tenant, a Meta App and the tenant's active bots, written directly."""
    ids = {"tenant": _seed(url, "tenant", tenant_row(slug, kind=kind))}
    ids["app"] = _seed(url, "meta_app", meta_app_row(app_id))
    for bot_key in bots:
        ids[bot_key] = _seed(url, "bot", bot_row(ids["tenant"], bot_key))
    return ids


def _with_channel(url, **overrides) -> dict:
    """`_world` with a single channel on its retail bot, written directly."""
    ids = _world(url, bots=("retail", "food"))
    values = {"bot_selection": "single", "bot_id": ids["retail"], **overrides}
    ids["channel"] = _seed(url, "channel", channel_row(ids["tenant"], ids["app"], PNID, **values))
    return ids


def _opened(data):
    with keys():
        return vault.decrypt(bytes(data), table="channel", column="business_token_enc")


@contextmanager
def _statements(engine):
    """The SQL the engine sends, as sent."""
    sent = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)


def _what(record):
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


# --- bots


@pytest.mark.integration
def test_a_bot_is_imported_active_and_recorded_with_every_column_it_wrote(engine, migrated):
    ids = _world(migrated, bots=())

    with _statements(engine) as sent:
        outcome = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())

    [row] = _bots(migrated)
    stored = registry.BotConfig(**_config()).model_dump(mode="json")
    assert outcome == service.Outcome(row["id"], True)
    assert (row["tenant_id"], row["bot_key"], row["config"], row["status"]) == (ids["tenant"], "retail", stored, "active")
    assert row["created_at"] == row["updated_at"]
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "bot.import",
        "target_type": "bot",
        "target_id": row["id"],
        "changes": {
            "tenant_id": {"from": None, "to": ids["tenant"]},
            "bot_key": {"from": None, "to": "retail"},
            "config": {"from": None, "to": stored},
            "status": {"from": None, "to": "active"},
        },
    }
    assert record["created_at"] == row["created_at"]
    # The status is written, not left to the column's default.
    [statement] = [s for s in sent if s.lstrip().upper().startswith("INSERT INTO BOT")]
    assert "status" in statement


@pytest.mark.integration
def test_importing_again_replaces_the_configuration_whole_and_keeps_the_status(engine, migrated):
    ids = _world(migrated, bots=())
    _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["erp_get_inventory"]))
    _execute(migrated, "UPDATE bot SET status = 'disabled'")
    [before] = _bots(migrated)

    outcome = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(persona_prompt="Be brief."))

    [after] = _bots(migrated)
    replaced = registry.BotConfig(**_config(persona_prompt="Be brief.")).model_dump(mode="json")
    assert outcome == service.Outcome(before["id"], True)
    # Whole: the tools the first import had are gone, not merged in.
    assert after["config"] == replaced and after["config"]["tools"] == []
    assert after["status"] == "disabled"
    assert after["created_at"] == before["created_at"] and after["updated_at"] >= before["updated_at"]
    record = _records(migrated)[-1]
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "bot.import",
        "target_type": "bot",
        "target_id": before["id"],
        "changes": {"config": {"from": before["config"], "to": replaced}},
    }


@pytest.mark.integration
def test_importing_the_same_configuration_again_changes_and_records_nothing(engine, migrated):
    _world(migrated, bots=())
    first = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())
    before = _everything(migrated)

    again = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())

    assert again == service.Outcome(first.id, False)
    assert _everything(migrated) == before


@pytest.mark.integration
def test_the_same_bot_key_belongs_to_each_tenant_separately(engine, migrated):
    _world(migrated, bots=())
    _seed(migrated, "tenant", tenant_row("beta"))

    first = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())
    second = _run(engine, service.import_bot, actor=ACTOR, slug="beta", config=_config())

    assert first.id != second.id and first.changed and second.changed
    assert [row["bot_key"] for row in _bots(migrated)] == ["retail", "retail"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"slug": "nobody", "config": _config()}, service.NotFound),
        ({"slug": "acuven", "config": _config(bot_key="Retail")}, service.Refused),
        ({"slug": "acuven", "config": {"id": "retail"}}, service.Refused),
    ],
)
def test_a_refused_import_writes_nothing(engine, migrated, arguments, error):
    _world(migrated)
    before = _everything(migrated)

    with pytest.raises(error):
        _run(engine, service.import_bot, actor=ACTOR, **arguments)

    assert _everything(migrated) == before


@pytest.mark.integration
def test_a_new_bot_declaring_a_tool_the_instance_does_not_have_is_refused_and_nothing_written(engine, migrated):
    _world(migrated, bots=())
    before = _everything(migrated)

    config = _config(tools=["erp_get_inventory", "check_stock"])

    with pytest.raises(service.Refused, match="demo instance does not have: check_stock") as refused:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=config)

    # check_tools' own message: the unknown name, and the known ones.
    known = str(refused.value).split("Known tools:")[1]
    assert "erp_get_inventory" in known and "check_stock" not in known
    assert _everything(migrated) == before


@pytest.mark.integration
def test_replacing_a_bots_configuration_with_an_unknown_tool_is_refused_and_it_stays_as_it_was(engine, migrated):
    _world(migrated, bots=())
    _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["erp_get_inventory"]))
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="check_stock"):
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["check_stock"]))

    assert _everything(migrated) == before
    assert before["bot"][0]["config"]["tools"] == ["erp_get_inventory"]


@pytest.mark.integration
def test_without_an_instance_record_no_bot_is_imported(engine, migrated):
    _world(migrated, bots=())
    _execute(migrated, "DELETE FROM chatbot_instance")
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="no chatbot_instance record"):
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())

    assert _everything(migrated) == before


@pytest.fixture
def production(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "production")
    monkeypatch.setenv("CHATBOT_ENV", "production")
    engine = db.engine_from_url(mysql_url, feature="the channel tests")
    yield engine
    engine.dispose()


@pytest.mark.integration
def test_the_production_instance_takes_only_the_tools_it_has(production, mysql_url):
    _world(mysql_url, bots=())
    before = _everything(mysql_url)

    with pytest.raises(service.Refused, match="production instance does not have: erp_get_inventory"):
        _run(production, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["erp_get_inventory"]))
    assert _everything(mysql_url) == before

    outcome = _run(production, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["request_human_help"]))

    [row] = _bots(mysql_url)
    assert outcome == service.Outcome(row["id"], True)
    assert row["config"]["tools"] == ["request_human_help"]
    assert [record["action"] for record in _records(mysql_url)] == ["bot.import"]


@pytest.mark.integration
@pytest.mark.parametrize(("start", "to"), [("active", "disabled"), ("disabled", "active")])
def test_a_bots_status_is_changed_and_recorded(engine, migrated, start, to):
    ids = _world(migrated)
    _execute(migrated, "UPDATE bot SET status = %s", (start,))

    outcome = _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status=to)

    assert outcome == service.Outcome(ids["retail"], True)
    assert _bots(migrated)[0]["status"] == to
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "bot.set_status",
        "target_type": "bot",
        "target_id": ids["retail"],
        "changes": {"status": {"from": start, "to": to}},
    }


@pytest.mark.integration
def test_a_bot_that_is_not_there_is_not_found(engine, migrated):
    _world(migrated)
    _seed(migrated, "tenant", tenant_row("beta"))

    for slug, bot_key in (("acuven", "food"), ("beta", "retail"), ("nobody", "retail")):
        with pytest.raises(service.NotFound):
            _run(engine, service.set_bot_status, actor=ACTOR, slug=slug, bot_key=bot_key, status="disabled")

    assert _records(migrated) == []


@pytest.mark.integration
def test_a_bot_an_active_channel_answers_with_is_not_disabled(engine, migrated):
    ids = _with_channel(migrated)
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], OTHER_PNID, bot_id=ids["retail"]))
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")

    assert PNID in str(refused.value) and OTHER_PNID in str(refused.value)
    assert _everything(migrated) == before


@pytest.mark.integration
def test_a_bot_only_disabled_channels_answer_with_can_be_disabled(engine, migrated):
    ids = _with_channel(migrated, status="disabled")

    outcome = _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")

    assert outcome == service.Outcome(ids["retail"], True)


@pytest.mark.integration
def test_a_bot_offered_on_a_menu_can_be_disabled(engine, migrated):
    ids = _world(migrated, kind="demo")
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_selection="menu", bot_id=None))

    outcome = _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")

    assert outcome.changed


# --- creating a channel


@pytest.mark.integration
def test_a_channel_is_created_active_answering_nobody_and_recorded(engine, migrated, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    ids = _world(migrated)

    outcome = _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    [row] = _channels(migrated)
    assert outcome == service.Outcome(row["id"], True)
    assert {key: row[key] for key in row if key not in ("id", "business_token_enc", "created_at", "updated_at")} == {
        "tenant_id": ids["tenant"],
        "kind": "whatsapp",
        "meta_app_id": ids["app"],
        "phone_number_id": PNID,
        "waba_id": "2000000001",
        "display_number": DIGITS,
        "coexistence": 0,
        "reply_scope": "nobody",
        "reply_numbers": [],
        "admin_numbers": [],
        "daily_limit": 100,
        "handover": None,
        "verification": None,
        "bot_selection": "single",
        "bot_id": ids["retail"],
        "status": "active",
        # Migration 0007's default: a new channel does not assign.
        "assignment_enabled": 0,
        # Migration 0010's default: a new channel is not linked to the CRM.
        "crm_linked": 0,
        # Migration 0015's web chat columns: a WhatsApp channel leaves them empty.
        **{column: None for column in models.WEBCHAT_COLUMNS},
        # Migration 0016's identity keys: a WhatsApp channel has none.
        **{column: None for column in models.IDENTITY_KEY_COLUMNS},
    }
    assert row["created_at"] == row["updated_at"]
    # The raw bytes carry no plaintext; the vault opens them, for this table and column, to the original.
    stored = bytes(row["business_token_enc"])
    assert TOKEN.encode() not in stored
    assert (_opened(stored).plaintext, _opened(stored).key) == (TOKEN, vault.CURRENT)
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "channel.create",
        "target_type": "channel",
        "target_id": row["id"],
        "changes": {
            "tenant_id": {"from": None, "to": ids["tenant"]},
            "kind": {"from": None, "to": "whatsapp"},
            "meta_app_id": {"from": None, "to": ids["app"]},
            "phone_number_id": {"from": None, "to": PNID},
            "waba_id": {"from": None, "to": "2000000001"},
            "display_number": {"from": None, "to": DIGITS},
            "business_token_enc": "changed",
            "coexistence": {"from": None, "to": False},
            "reply_scope": {"from": None, "to": "nobody"},
            "reply_numbers": {"from": None, "to": []},
            "admin_numbers": {"from": None, "to": []},
            "daily_limit": {"from": None, "to": 100},
            "handover": {"from": None, "to": None},
            "bot_selection": {"from": None, "to": "single"},
            "bot_id": {"from": None, "to": ids["retail"]},
            "status": {"from": None, "to": "active"},
        },
    }
    assert record["created_at"] == row["created_at"]
    shown = repr(outcome) + json.dumps(record["changes"]) + caplog.text
    assert TOKEN not in shown
    assert DIGITS not in caplog.text


@pytest.mark.integration
def test_every_column_but_verification_is_written_not_left_to_its_default(engine, migrated):
    _world(migrated)

    with _statements(engine) as sent:
        _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    [statement] = [s for s in sent if s.lstrip().upper().startswith("INSERT INTO CHANNEL")]
    for column in service.CHANNEL.c:
        # Migration 0015's web chat columns have no default and stay empty: only a web
        # chat channel has them, and CHAT-TASK-162 writes them. So do migration 0016's
        # identity keys, which a WhatsApp channel never has.
        if column.name not in (
            "id", "verification", "assignment_enabled", "crm_linked", *models.WEBCHAT_COLUMNS,
            *models.IDENTITY_KEY_COLUMNS,
        ):
            assert f"{column.name}" in statement, column.name
    assert "verification" not in statement
    # Left to migration 0007's default: a new channel does not assign.
    assert "assignment_enabled" not in statement
    # Left to migration 0010's default: a new channel is not linked to the CRM.
    assert "crm_linked" not in statement


@pytest.mark.integration
def test_the_optional_columns_can_be_given(engine, migrated):
    _world(migrated)

    _run(
        engine,
        service.create_channel,
        actor=ACTOR,
        coexistence=True,
        handover="phone_app",
        daily_limit=4294967295,
        **CHANNEL,
    )

    [row] = _channels(migrated)
    assert (row["coexistence"], row["handover"], row["daily_limit"]) == (1, "phone_app", 4294967295)
    # The reply scope is still nobody: who is answered is set on its own.
    assert row["reply_scope"] == "nobody"


@pytest.mark.integration
def test_a_menu_channel_is_created_for_a_demo_tenant_without_a_bot(engine, migrated):
    _world(migrated, kind="demo")

    _run(engine, service.create_channel, actor=ACTOR, **{**CHANNEL, "bot_selection": "menu", "bot_key": None})

    [row] = _channels(migrated)
    assert (row["bot_selection"], row["bot_id"]) == ("menu", None)
    assert _records(migrated)[0]["changes"]["bot_id"] == {"from": None, "to": None}


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["internal", "customer"])
def test_a_menu_channel_is_refused_for_any_other_tenant(engine, migrated, kind):
    _world(migrated, kind=kind)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="demo"):
        _run(engine, service.create_channel, actor=ACTOR, **{**CHANNEL, "bot_selection": "menu", "bot_key": None})

    assert _everything(migrated) == before


@pytest.mark.integration
def test_a_phone_number_id_already_taken_anywhere_is_refused_and_the_transaction_goes_on(engine, migrated):
    _with_channel(migrated)
    beta = _world(migrated, slug="beta", app_id="1000000002")

    with keys(), engine.begin() as connection:
        other = service.create_channel(
            connection, actor=ACTOR, **{**CHANNEL, "slug": "beta", "phone_number_id": OTHER_PNID}
        )
        with pytest.raises(service.AlreadyExists, match=PNID) as refused:
            service.create_channel(connection, actor=ACTOR, **{**CHANNEL, "slug": "beta"})

    assert refused.value.__cause__ is None and refused.value.__suppress_context__
    assert "Duplicate entry" not in str(refused.value) and TOKEN not in str(refused.value)
    assert [row["phone_number_id"] for row in _channels(migrated)] == [PNID, OTHER_PNID]
    assert [(r["action"], r["target_id"], r["tenant_id"]) for r in _records(migrated)] == [
        ("channel.create", other.id, beta["tenant"])
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "error", "says"),
    [
        ({"slug": "nobody"}, service.NotFound, "nobody"),
        ({"app_id": "1000000009"}, service.NotFound, "1000000009"),
        ({"bot_key": "food"}, service.NotFound, "food"),
    ],
)
def test_a_channel_needs_its_tenant_meta_app_and_bot_to_be_there(engine, migrated, arguments, error, says):
    _world(migrated)
    before = _everything(migrated)

    with pytest.raises(error, match=says):
        _run(engine, service.create_channel, actor=ACTOR, **{**CHANNEL, **arguments})

    assert _everything(migrated) == before


@pytest.mark.integration
def test_a_channel_cannot_answer_with_another_tenants_bot(engine, migrated):
    _world(migrated, bots=())
    _world(migrated, slug="beta", app_id="1000000002")
    before = _everything(migrated)

    with pytest.raises(service.NotFound, match="acuven"):
        _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    assert _everything(migrated) == before


@pytest.mark.integration
def test_a_channel_cannot_answer_with_a_disabled_bot(engine, migrated):
    _world(migrated)
    _execute(migrated, "UPDATE bot SET status = 'disabled'")
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="disabled"):
        _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    assert _everything(migrated) == before


@pytest.mark.integration
def test_without_a_key_the_vaults_own_error_comes_through_and_nothing_is_written(engine, migrated):
    _with_channel(migrated)
    before = _everything(migrated)

    with keys(""), engine.begin() as connection:
        with pytest.raises(vault.KeyConfigError):
            service.create_channel(connection, actor=ACTOR, **{**CHANNEL, "phone_number_id": OTHER_PNID})
        with pytest.raises(vault.KeyConfigError):
            service.set_channel_business_token(connection, actor=ACTOR, phone_number_id=PNID, business_token="demo-new")

    assert _everything(migrated) == before


# --- the business token


@pytest.mark.integration
def test_the_business_token_is_replaced_and_recorded_as_changed(engine, migrated, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    ids = _with_channel(migrated)
    [before] = _channels(migrated)

    outcome = _run(engine, service.set_channel_business_token, actor=ACTOR, phone_number_id=PNID, business_token="demo-new")

    [after] = _channels(migrated)
    assert outcome == service.Outcome(ids["channel"], True)
    assert b"demo-new" not in bytes(after["business_token_enc"])
    assert _opened(after["business_token_enc"]).plaintext == "demo-new"
    assert {key for key in after if after[key] != before[key]} == {"business_token_enc", "updated_at"}
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "channel.set_business_token",
        "target_type": "channel",
        "target_id": ids["channel"],
        "changes": {"business_token_enc": "changed"},
    }
    assert "demo-new" not in repr(outcome) + caplog.text


@pytest.mark.integration
def test_the_same_business_token_again_still_counts_as_a_change(engine, migrated):
    _world(migrated)
    _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    outcome = _run(engine, service.set_channel_business_token, actor=ACTOR, phone_number_id=PNID, business_token=TOKEN)

    assert outcome.changed
    assert [record["action"] for record in _records(migrated)] == ["channel.create", "channel.set_business_token"]


# --- who is answered


@pytest.mark.integration
def test_the_reply_list_is_replaced_only_when_given_and_kept_whatever_the_scope(engine, migrated, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    _world(migrated)
    _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    def reply(scope, numbers=None):
        arguments = {} if numbers is None else {"reply_numbers": numbers}
        _run(engine, service.set_channel_reply_scope, actor=ACTOR, phone_number_id=PNID, reply_scope=scope, **arguments)
        [row] = _channels(migrated)
        return row["reply_scope"], row["reply_numbers"]

    assert reply("listed", [NUMBER, "+65 9123 4567", DIGITS]) == ("listed", [DIGITS, "6591234567"])
    assert reply("everyone") == ("everyone", [DIGITS, "6591234567"])
    assert reply("nobody") == ("nobody", [DIGITS, "6591234567"])
    assert reply("listed") == ("listed", [DIGITS, "6591234567"])
    assert reply("listed", ["6591234567"]) == ("listed", ["6591234567"])
    # Listed with nobody on the list is allowed: it answers nobody.
    assert reply("listed", []) == ("listed", [])

    changes = [record["changes"] for record in _records(migrated)[1:]]
    assert changes == [
        {
            "reply_scope": {"from": "nobody", "to": "listed"},
            "reply_numbers": {"from": [], "to": [DIGITS, "6591234567"]},
        },
        {"reply_scope": {"from": "listed", "to": "everyone"}},
        {"reply_scope": {"from": "everyone", "to": "nobody"}},
        {"reply_scope": {"from": "nobody", "to": "listed"}},
        {"reply_numbers": {"from": [DIGITS, "6591234567"], "to": ["6591234567"]}},
        {"reply_numbers": {"from": ["6591234567"], "to": []}},
    ]
    assert {record["action"] for record in _records(migrated)[1:]} == {"channel.set_reply_scope"}
    assert DIGITS not in caplog.text


@pytest.mark.integration
def test_a_refused_reply_list_writes_nothing_and_does_not_quote_the_number(engine, migrated):
    _with_channel(migrated)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="number 2 of the reply numbers") as refused:
        _run(
            engine,
            service.set_channel_reply_scope,
            actor=ACTOR,
            phone_number_id=PNID,
            reply_scope="listed",
            reply_numbers=[DIGITS, "0198765432"],
        )

    assert "198765432" not in str(refused.value)
    assert _everything(migrated) == before


# --- each change, recorded


CHANGES = [
    (service.set_channel_admin_numbers, {"admin_numbers": [NUMBER, DIGITS]}, {"admin_numbers": {"from": [], "to": [DIGITS]}}, "set_admin_numbers"),
    (service.set_channel_handover, {"handover": "workbench"}, {"handover": {"from": None, "to": "workbench"}}, "set_handover"),
    (service.set_channel_daily_limit, {"daily_limit": 20}, {"daily_limit": {"from": 100, "to": 20}}, "set_daily_limit"),
    (service.set_channel_coexistence, {"coexistence": True}, {"coexistence": {"from": False, "to": True}}, "set_coexistence"),
    (service.set_channel_status, {"status": "disabled"}, {"status": {"from": "active", "to": "disabled"}}, "set_status"),
    (service.set_channel_reply_scope, {"reply_scope": "everyone"}, {"reply_scope": {"from": "nobody", "to": "everyone"}}, "set_reply_scope"),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments", "changes", "action"), CHANGES)
def test_each_channel_change_records_only_what_changed(engine, migrated, operation, arguments, changes, action):
    ids = _with_channel(migrated)
    [before] = _channels(migrated)

    outcome = _run(engine, operation, actor=ACTOR, phone_number_id=PNID, **arguments)

    [after] = _channels(migrated)
    assert outcome == service.Outcome(ids["channel"], True)
    assert {key for key in after if after[key] != before[key]} == {*changes, "updated_at"}
    assert after["created_at"] == before["created_at"]
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": f"channel.{action}",
        "target_type": "channel",
        "target_id": ids["channel"],
        "changes": changes,
    }
    assert record["created_at"] == after["updated_at"]


def _assigning(url, *, own, default):
    """`_with_channel` with its own handover `own`, its tenant's default `default`, and its assignment on."""
    ids = _with_channel(url, handover=own, assignment_enabled=1)
    _execute(url, "UPDATE tenant SET default_handover = %s WHERE id = %s", (default, ids["tenant"]))
    return ids


@pytest.mark.integration
@pytest.mark.parametrize(
    ("own", "default", "handover"),
    [
        ("workbench", "workbench", "phone_app"),
        ("workbench", "phone_app", "phone_app"),
        ("workbench", "phone_app", None),
        (None, "workbench", "phone_app"),
    ],
)
def test_a_channel_that_assigns_keeps_the_workbench_until_its_assignment_is_off(engine, migrated, own, default, handover):
    _assigning(migrated, own=own, default=default)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match=f"{PNID}.*assignment disable") as refused:
        _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover=handover)

    assert not isinstance(refused.value, service.NotFound)
    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(("own", "handover"), [("workbench", None), (None, "workbench")])
def test_a_channel_that_assigns_can_change_to_what_comes_to_the_same(engine, migrated, own, handover):
    _assigning(migrated, own=own, default="workbench")

    outcome = _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover=handover)

    assert outcome.changed
    [row] = _channels(migrated)
    assert (row["handover"], row["assignment_enabled"]) == (handover, 1)
    assert _records(migrated)[0]["changes"] == {"handover": {"from": own, "to": handover}}


@pytest.mark.integration
def test_a_channel_that_does_not_assign_leaves_the_workbench_freely(engine, migrated):
    _with_channel(migrated, handover="workbench")

    assert _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="phone_app").changed


@pytest.mark.integration
def test_a_channel_not_whatsapps_is_not_handed_over_to_the_workbench(engine, migrated):
    # Every channel in the database is WhatsApp's (its CHECK): the kind is judged by `workbench_allowed`.
    ids = _with_channel(migrated, handover="phone_app")
    _execute(migrated, "UPDATE tenant SET default_handover = 'phone_app' WHERE id = %s", (ids["tenant"],))
    before = _everything(migrated)

    with patch.object(service, "workbench_allowed", return_value=False) as allowed:
        with pytest.raises(service.Refused, match=f"{PNID}.*only a whatsapp channel"):
            _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="workbench")
        assert _everything(migrated) == before
        allowed.assert_called_once_with("whatsapp")

        # Another handover is not judged by it -- here its tenant's default, set above to phone_app --
        # nor is a workbench it already has through its tenant's default.
        assert _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover=None).changed
        _execute(migrated, "UPDATE tenant SET default_handover = 'workbench' WHERE id = %s", (ids["tenant"],))
        _execute(migrated, "UPDATE channel SET handover = NULL WHERE id = %s", (ids["channel"],))
        assert _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="workbench").changed
        assert allowed.call_count == 1

    # As it is, a WhatsApp channel is.
    _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="phone_app")
    assert _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="workbench").changed


@pytest.mark.integration
def test_a_channel_goes_back_to_its_tenants_handover(engine, migrated):
    _with_channel(migrated, handover="phone_app")

    outcome = _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover=None)

    assert outcome.changed
    assert _channels(migrated)[0]["handover"] is None
    assert _records(migrated)[0]["changes"] == {"handover": {"from": "phone_app", "to": None}}


# --- crm_inbox is no longer given (DESIGN_CRM_LINK.md section 15 rule 15)

NOT_SELECTABLE = "the channel handover must be one of phone_app, workbench; got 'crm_inbox'"


@pytest.mark.integration
def test_a_channel_is_not_created_handed_over_to_the_crm_inbox(engine, migrated):
    _world(migrated)
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.create_channel, actor=ACTOR, handover="crm_inbox", **CHANNEL)

    assert str(refused.value) == NOT_SELECTABLE
    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize("own", ["phone_app", "workbench", None])
def test_a_channel_is_not_handed_over_to_the_crm_inbox(engine, migrated, own):
    _with_channel(migrated, handover=own)
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="crm_inbox")

    assert str(refused.value) == NOT_SELECTABLE
    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(("own", "handover"), [("workbench", "phone_app"), ("phone_app", "workbench")])
def test_a_channel_is_moved_from_one_handover_to_the_other_and_recorded(engine, migrated, own, handover):
    ids = _with_channel(migrated, handover=own)

    with engine.connect() as connection:
        [shown] = service.list_channels(connection, "acuven")
    assert shown.handover == own

    outcome = _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover=handover)

    assert outcome == service.Outcome(ids["channel"], True)
    assert _channels(migrated)[0]["handover"] == handover
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "channel.set_handover",
        "target_type": "channel",
        "target_id": ids["channel"],
        "changes": {"handover": {"from": own, "to": handover}},
    }


@pytest.mark.integration
def test_a_channel_follows_its_tenants_default_of_the_phone_app(engine, migrated):
    # The default is the tenant's, as stored.
    ids = _with_channel(migrated, handover="workbench")
    _execute(migrated, "UPDATE tenant SET default_handover = 'phone_app' WHERE id = %s", (ids["tenant"],))

    outcome = _run(engine, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover=None)

    assert outcome == service.Outcome(ids["channel"], True)
    assert _channels(migrated)[0]["handover"] is None
    [record] = _records(migrated)
    assert (record["action"], record["changes"]) == (
        "channel.set_handover", {"handover": {"from": "workbench", "to": None}}
    )


@pytest.mark.integration
def test_a_channel_is_created_following_a_tenants_default_of_the_phone_app(engine, migrated):
    ids = _world(migrated)
    _execute(migrated, "UPDATE tenant SET default_handover = 'phone_app' WHERE id = %s", (ids["tenant"],))

    outcome = _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)

    [row] = _channels(migrated)
    assert outcome == service.Outcome(row["id"], True)
    assert row["handover"] is None
    assert _records(migrated)[0]["changes"]["handover"] == {"from": None, "to": None}


SAME = [
    (service.set_channel_reply_scope, {"reply_scope": "nobody", "reply_numbers": []}),
    (service.set_channel_admin_numbers, {"admin_numbers": []}),
    (service.set_channel_handover, {"handover": None}),
    (service.set_channel_bot, {"bot_selection": "single", "bot_key": "retail"}),
    (service.set_channel_daily_limit, {"daily_limit": 100}),
    (service.set_channel_coexistence, {"coexistence": False}),
    (service.set_channel_status, {"status": "active"}),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments"), SAME)
def test_setting_what_is_already_there_changes_and_records_nothing(engine, migrated, operation, arguments):
    ids = _with_channel(migrated)
    before = _everything(migrated)

    outcome = _run(engine, operation, actor=ACTOR, phone_number_id=PNID, **arguments)

    assert outcome == service.Outcome(ids["channel"], False)
    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments"), WRITES[3:])
def test_a_channel_that_is_not_there_is_not_found(engine, migrated, operation, arguments):
    _with_channel(migrated)
    before = _everything(migrated)

    with pytest.raises(service.NotFound, match="3000000009"):
        _run(engine, operation, actor=ACTOR, **{**arguments, "phone_number_id": "3000000009"})

    assert _everything(migrated) == before


# --- the channel's bot


@pytest.mark.integration
def test_a_channel_is_given_another_active_bot_of_its_tenant(engine, migrated):
    ids = _with_channel(migrated)

    outcome = _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, bot_selection="single", bot_key="food")

    assert outcome == service.Outcome(ids["channel"], True)
    assert _channels(migrated)[0]["bot_id"] == ids["food"]
    [record] = _records(migrated)
    assert (record["action"], record["changes"]) == (
        "channel.set_bot",
        {"bot_id": {"from": ids["retail"], "to": ids["food"]}},
    )


@pytest.mark.integration
def test_a_demo_tenants_channel_can_offer_the_menu_and_go_back(engine, migrated):
    ids = _world(migrated, kind="demo")
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_selection="single", bot_id=ids["retail"]))

    _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, bot_selection="menu")
    _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, bot_selection="single", bot_key="retail")

    assert [record["changes"] for record in _records(migrated)] == [
        {"bot_selection": {"from": "single", "to": "menu"}, "bot_id": {"from": ids["retail"], "to": None}},
        {"bot_selection": {"from": "menu", "to": "single"}, "bot_id": {"from": None, "to": ids["retail"]}},
    ]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "error", "says"),
    [
        ({"bot_selection": "menu"}, service.Refused, "demo"),
        ({"bot_selection": "single", "bot_key": "hotel"}, service.NotFound, "hotel"),
        ({"bot_selection": "single", "bot_key": "saas"}, service.NotFound, "saas"),
        ({"bot_selection": "single", "bot_key": "food"}, service.Refused, "disabled"),
    ],
)
def test_a_channels_bot_is_refused_unless_the_rules_allow_it(engine, migrated, arguments, error, says):
    ids = _with_channel(migrated)
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["food"],))
    # Another tenant's bot is not this channel's to answer with.
    _world(migrated, slug="beta", app_id="1000000002", bots=("saas",))
    before = _everything(migrated)

    with pytest.raises(error, match=says):
        _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, **arguments)

    assert _everything(migrated) == before


# --- the channel's status


@pytest.mark.integration
def test_a_channel_comes_back_only_while_its_bot_is_active(engine, migrated):
    ids = _with_channel(migrated, status="disabled")
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["retail"],))
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="retail"):
        _run(engine, service.set_channel_status, actor=ACTOR, phone_number_id=PNID, status="active")
    assert _everything(migrated) == before

    _execute(migrated, "UPDATE bot SET status = 'active' WHERE id = %s", (ids["retail"],))
    outcome = _run(engine, service.set_channel_status, actor=ACTOR, phone_number_id=PNID, status="active")

    assert outcome.changed
    assert _records(migrated)[0]["changes"] == {"status": {"from": "disabled", "to": "active"}}


@pytest.mark.integration
def test_a_menu_channel_comes_back_whatever_its_tenants_bots_are(engine, migrated):
    ids = _world(migrated, kind="demo")
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_selection="menu", status="disabled"))
    _execute(migrated, "UPDATE bot SET status = 'disabled'")

    assert _run(engine, service.set_channel_status, actor=ACTOR, phone_number_id=PNID, status="active").changed


# --- locks


def _locking(statement: str) -> bool:
    return statement.rstrip().upper().endswith(("FOR UPDATE", "FOR SHARE", "LOCK IN SHARE MODE"))


# A read of the configuration tables, not of anything the driver asks on its own.
TABLE_READ = re.compile(r"^\s*SELECT\b.*\bFROM\s+`?(tenant|meta_app|bot|channel)\b", re.IGNORECASE | re.DOTALL)


LOCKED = [
    pytest.param(service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID}, id="create_channel"),
    pytest.param(service.import_bot, {"slug": "acuven", "config": _config()}, id="import_bot"),
    pytest.param(
        service.set_bot_status, {"slug": "acuven", "bot_key": "food", "status": "disabled"}, id="set_bot_status"
    ),
    pytest.param(
        service.set_channel_bot,
        {"phone_number_id": PNID, "bot_selection": "single", "bot_key": "food"},
        id="set_channel_bot",
    ),
    pytest.param(service.set_channel_daily_limit, {"phone_number_id": PNID, "daily_limit": 7}, id="set_daily_limit"),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments"), LOCKED)
def test_the_tenant_is_locked_first_and_every_later_read_is_a_locking_one(engine, migrated, operation, arguments):
    _with_channel(migrated)

    with _statements(engine) as sent:
        assert _run(engine, operation, actor=ACTOR, **arguments).changed

    selects = [s for s in sent if TABLE_READ.match(s)]
    locked = [index for index, s in enumerate(selects) if _locking(s)]
    assert locked, selects
    first = selects[locked[0]]
    assert "FROM tenant" in first and first.rstrip().upper().endswith("FOR UPDATE")
    assert all(_locking(s) for s in selects[locked[0]:]), selects


@pytest.mark.integration
def test_a_bot_is_not_disabled_under_a_channel_another_connection_has_just_added(engine, migrated):
    _world(migrated)

    with engine.connect() as other:
        # REPEATABLE READ: this read sets the other transaction's snapshot.
        assert other.execute(sa.text("SELECT env FROM chatbot_instance")).scalar_one() == "demo"
        _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)
        # A plain read still sees the snapshot, without the channel...
        assert other.execute(sa.text("SELECT COUNT(*) FROM channel")).scalar_one() == 0
        # ...and the rule is not judged on it.
        with pytest.raises(service.Refused, match=PNID):
            service.set_bot_status(other, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")
        other.rollback()

    assert _bots(migrated)[0]["status"] == "active"
    assert [record["action"] for record in _records(migrated)] == ["channel.create"]


# --- the caller's transaction


TRANSACTIONAL = [
    pytest.param(service.import_bot, {"slug": "acuven", "config": _config("hotel")}, id="import_bot"),
    pytest.param(service.set_bot_status, {"slug": "acuven", "bot_key": "food", "status": "disabled"}, id="set_bot_status"),
    pytest.param(service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID}, id="create_channel"),
    *(
        pytest.param(operation, {"phone_number_id": PNID, **arguments}, id=operation.__name__)
        for operation, arguments, _changes, _action in CHANGES
    ),
    pytest.param(
        service.set_channel_business_token, {"phone_number_id": PNID, "business_token": "demo-new"}, id="set_business_token"
    ),
    pytest.param(
        service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "single", "bot_key": "food"}, id="set_channel_bot"
    ),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments"), TRANSACTIONAL)
@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_the_change_and_its_record_are_the_callers_to_commit(engine, migrated, operation, arguments, ending):
    _with_channel(migrated)
    before = _everything(migrated)

    with keys(), engine.connect() as connection:
        assert operation(connection, actor=ACTOR, **arguments).changed
        # Not committed here: another connection sees neither the change nor its record.
        assert _everything(migrated) == before
        getattr(connection, ending)()

    after = _everything(migrated)
    if ending == "rollback":
        assert after == before
    else:
        assert len(after["config_change"]) == len(before["config_change"]) + 1
        assert after["bot"] != before["bot"] or after["channel"] != before["channel"]


# --- reading


@pytest.mark.integration
def test_a_tenants_bots_are_listed(engine, migrated):
    _world(migrated, bots=())
    _seed(migrated, "tenant", tenant_row("beta"))
    for bot_key in ("retail", "food"):
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(bot_key))
    _run(engine, service.import_bot, actor=ACTOR, slug="beta", config=_config("saas"))
    _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="food", status="disabled")
    rows = _bots(migrated)

    with engine.connect() as connection:
        listed = service.list_bots(connection, "acuven")
        with pytest.raises(service.NotFound):
            service.list_bots(connection, "nobody")

    assert listed == [
        service.BotView(
            id=row["id"],
            bot_key=row["bot_key"],
            status=row["status"],
            config=row["config"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
        for row in rows[:2]
    ]
    assert [(bot.bot_key, bot.status) for bot in listed] == [("retail", "active"), ("food", "disabled")]


@pytest.mark.integration
def test_a_tenants_channels_are_listed_without_their_business_tokens(engine, migrated):
    ids = _world(migrated, kind="demo")
    _world(migrated, slug="beta", app_id="1000000002")
    _run(engine, service.create_channel, actor=ACTOR, **CHANNEL)
    _run(engine, service.create_channel, actor=ACTOR, **{**CHANNEL, "phone_number_id": OTHER_PNID, "bot_selection": "menu", "bot_key": None})
    _run(engine, service.create_channel, actor=ACTOR, **{**CHANNEL, "slug": "beta", "phone_number_id": "3000000003", "app_id": "1000000002"})
    _run(engine, service.set_channel_admin_numbers, actor=ACTOR, phone_number_id=PNID, admin_numbers=["+65 9123 4567"])
    rows = _channels(migrated)

    with engine.connect() as connection:
        listed = service.list_channels(connection, "acuven")
        with pytest.raises(service.NotFound):
            service.list_channels(connection, "nobody")

    assert listed[0] == service.ChannelView(
        id=rows[0]["id"],
        kind="whatsapp",
        app_id="1000000001",
        phone_number_id=PNID,
        waba_id="2000000001",
        display_number=DIGITS,
        has_business_token=True,
        coexistence=False,
        reply_scope="nobody",
        reply_numbers=[],
        admin_numbers=["6591234567"],
        daily_limit=100,
        handover=None,
        verification=None,
        bot_selection="single",
        bot_key="retail",
        status="active",
        created_at=rows[0]["created_at"],
        updated_at=rows[0]["updated_at"],
    )
    assert (listed[1].phone_number_id, listed[1].bot_selection, listed[1].bot_key) == (OTHER_PNID, "menu", None)
    assert len(listed) == 2 and ids["tenant"] == rows[0]["tenant_id"]
    shown = repr(listed)
    for row in rows:
        token = bytes(row["business_token_enc"])
        assert repr(token) not in shown and token.hex() not in shown
    assert TOKEN not in shown


# --- a bot using capabilities not given on WhatsApp answers on web chat channels only (DESIGN_CAPABILITY_PACKS.md
# 14.5; DESIGN_INTEGRATION.md I-9 before it). The tenants here have connected no business system.


CAPABLE = ["shop_search_products", "shop_get_order"]


def _said(name, reason=capabilities.NOT_CONNECTED):
    """How a refusal names one capability keeping a bot off WhatsApp, and why."""
    return f"{name} ({reason}: {capabilities.OFF_WHATSAPP_SAID[reason]})"


NOT_CONNECTED = "; ".join(_said(name) for name in CAPABLE)


def _capable(url, bot_id, bot_key="food", names=CAPABLE):
    """The bot's stored configuration made to list `names`, written directly."""
    _execute(url, "UPDATE bot SET config = %s WHERE id = %s", (json.dumps({"id": bot_key, "capabilities": names}), bot_id))


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_a_whatsapp_channels_bot_is_not_imported_with_capabilities_and_nothing_is_written(engine, migrated, status):
    _with_channel(migrated, status=status)
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    assert str(refused.value) == (
        "the new configuration of the bot 'retail' of the tenant 'acuven' uses business system capabilities not "
        f"given on WhatsApp: {NOT_CONNECTED}; and it answers on these WhatsApp channels (phone_number_id): {PNID}, "
        "disabled ones counted; nothing is imported"
    )
    assert _everything(migrated) == before
    # Without capabilities it is imported as ever; a bot no channel answers with takes them.
    assert _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config()).changed
    assert _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config("food", capabilities=CAPABLE)).changed
    assert _bots(migrated)[1]["config"]["capabilities"] == CAPABLE


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_no_bot_is_imported_with_capabilities_in_a_tenant_offering_the_menu(engine, migrated, status):
    ids = _world(migrated, kind="demo", bots=())
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_selection="menu", status=status))
    _seed(migrated, "tenant", tenant_row("beta"))
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    message = str(refused.value)
    assert "'retail'" in message and f"not given on WhatsApp: {NOT_CONNECTED};" in message
    assert f"the tenant 'acuven' has these channels offering the menu (phone_number_id): {PNID}" in message
    assert message.endswith("disabled ones counted; nothing is imported")
    assert _everything(migrated) == before
    # Another tenant has no menu; without capabilities it is imported as ever.
    assert _run(engine, service.import_bot, actor=ACTOR, slug="beta", config=_config(capabilities=CAPABLE)).changed
    assert _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config()).changed


@pytest.mark.integration
def test_a_bot_on_a_channel_and_a_menu_is_refused_naming_both(engine, migrated):
    ids = _world(migrated, kind="demo")
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_id=ids["retail"]))
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], OTHER_PNID, bot_selection="menu"))

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    message = str(refused.value)
    assert f"it answers on these WhatsApp channels (phone_number_id): {PNID}; and the tenant 'acuven'" in message
    assert f"offering the menu (phone_number_id): {OTHER_PNID}" in message


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "arguments", "channel"),
    [
        (service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_key": "food"}, OTHER_PNID),
        (service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "single", "bot_key": "food"}, PNID),
        (service.connect_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_key": "food"}, OTHER_PNID),
    ],
    ids=["create_channel", "set_channel_bot", "connect_channel"],
)
def test_a_bot_using_capabilities_is_not_chosen_for_a_whatsapp_channel(engine, migrated, operation, arguments, channel):
    ids = _with_channel(migrated)
    _capable(migrated, ids["food"])
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, operation, actor=ACTOR, **arguments)

    assert str(refused.value) == (
        f"the bot 'food' of the tenant 'acuven' uses business system capabilities not given on WhatsApp: "
        f"{NOT_CONNECTED}; so it cannot answer on the channel with the phone_number_id {channel!r}"
    )
    assert _everything(migrated) == before
    # A bot without them is chosen as ever.
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (json.dumps({"id": "food"}), ids["food"]))
    assert _run(engine, operation, actor=ACTOR, **arguments)


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_selection": "menu", "bot_key": None}),
        (service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "menu"}),
    ],
    ids=["create_channel", "set_channel_bot"],
)
def test_no_channel_offers_the_menu_while_a_bot_of_the_tenant_uses_capabilities(
    engine, migrated, operation, arguments, status
):
    ids = _world(migrated, kind="demo", bots=("retail", "food"))
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_id=ids["retail"]))
    _capable(migrated, ids["food"])
    _execute(migrated, "UPDATE bot SET status = %s WHERE id = %s", (status, ids["food"]))
    # Another tenant's bot is not this tenant's.
    other = _world(migrated, kind="demo", slug="beta", app_id="1000000002", bots=("hotel",))
    _capable(migrated, other["hotel"], "hotel")
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, operation, actor=ACTOR, **arguments)

    message = str(refused.value)
    assert message.startswith(
        "these bots of the tenant 'acuven', disabled ones counted, use business system capabilities not given on "
        f"WhatsApp: the bot 'food': {NOT_CONNECTED}; so "
    )
    assert "'retail'" not in message and "'hotel'" not in message
    assert message.endswith("cannot offer the menu")
    assert _everything(migrated) == before
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (json.dumps({"id": "food"}), ids["food"]))
    assert _run(engine, operation, actor=ACTOR, **arguments)


@pytest.mark.integration
def test_choosing_a_bot_with_capabilities_reads_the_bots_under_shared_locks(engine, migrated):
    ids = _world(migrated, kind="demo", bots=("retail", "food"))
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_id=ids["retail"]))

    with _statements(engine) as sent:
        _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, bot_selection="menu")

    selects = [s for s in sent if TABLE_READ.match(s)]
    locked = [index for index, s in enumerate(selects) if _locking(s)]
    assert "FROM tenant" in selects[locked[0]]
    assert any("FROM bot" in s for s in selects[locked[0]:])
    assert all(_locking(s) for s in selects[locked[0]:]), selects


# --- a bot only looking at products answers on WhatsApp too (DESIGN_CAPABILITY_PACKS.md 7 and 14.5, CHAT-TASK-245)


def _shop(url, tenant_id, public_id="ig_" + "a" * 24, **overrides) -> int:
    """The tenant's shop, disabled and none of its capabilities opened, its stored manifest WHATSAPP's.

    The manifest and when it came go in together, or neither (ck_integration_manifest).
    """
    row = {"manifest": stored(WHATSAPP), **overrides}
    row.setdefault("manifest_at", None if row["manifest"] is None else MOMENT)
    return _seed(url, "integration", integration_row(tenant_id, public_id, **row))


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_a_bot_only_looking_at_products_is_imported_for_a_whatsapp_channel(engine, migrated, status):
    ids = _with_channel(migrated, status=status)
    _shop(migrated, ids["tenant"])

    outcome = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=ON_WHATSAPP))

    assert outcome == service.Outcome(ids["retail"], True)
    assert _bots(migrated)[0]["config"]["capabilities"] == ON_WHATSAPP
    assert _records(migrated)[-1]["action"] == "bot.import"


@pytest.mark.integration
def test_a_bot_only_looking_at_products_is_imported_in_a_tenant_offering_the_menu(engine, migrated):
    ids = _world(migrated, kind="demo", bots=())
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_selection="menu", status="disabled"))
    _shop(migrated, ids["tenant"])

    assert _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=ON_WHATSAPP)).changed


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_key": "food"}),
        (service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "single", "bot_key": "food"}),
        (service.connect_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_key": "food"}),
    ],
    ids=["create_channel", "set_channel_bot", "connect_channel"],
)
def test_a_bot_only_looking_at_products_is_chosen_for_a_whatsapp_channel(engine, migrated, operation, arguments):
    ids = _with_channel(migrated)
    _shop(migrated, ids["tenant"])
    _capable(migrated, ids["food"], names=ON_WHATSAPP)

    assert _run(engine, operation, actor=ACTOR, **arguments)
    assert ids["food"] in [row["bot_id"] for row in _channels(migrated)]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_selection": "menu", "bot_key": None}),
        (service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "menu"}),
    ],
    ids=["create_channel", "set_channel_bot"],
)
def test_a_menu_is_offered_while_the_tenants_bots_only_look_at_products(engine, migrated, operation, arguments):
    ids = _world(migrated, kind="demo", bots=("retail", "food"))
    _seed(migrated, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_id=ids["retail"]))
    _shop(migrated, ids["tenant"])
    _capable(migrated, ids["food"], names=ON_WHATSAPP)
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["food"],))

    assert _run(engine, operation, actor=ACTOR, **arguments).changed


REFUSED = [*OFF.items(), ("shop_gone", capabilities.NOT_IN_MANIFEST), ("erp_browse", capabilities.NOT_CONNECTED)]


@pytest.mark.integration
@pytest.mark.parametrize(("name", "reason"), REFUSED, ids=[name for name, _reason in REFUSED])
def test_one_not_for_looking_at_products_is_refused_at_both_ends_naming_it_and_why(engine, migrated, name, reason):
    ids = _with_channel(migrated)
    _shop(migrated, ids["tenant"])
    listed = [*ON_WHATSAPP, name]
    _capable(migrated, ids["food"], names=listed)
    before = _everything(migrated)

    with pytest.raises(service.Refused) as imported:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=listed))
    with pytest.raises(service.Refused) as chosen:
        _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, bot_selection="single", bot_key="food")

    for refused in (imported, chosen):
        message = str(refused.value)
        assert f"not given on WhatsApp: {_said(name, reason)};" in message
        assert not any(f"{given} (" in message for given in ON_WHATSAPP)
    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize("manifest", [None, json.dumps({"text": "{not json"})], ids=["none", "unreadable"])
def test_a_manifest_not_there_or_unreadable_is_refused(engine, migrated, manifest):
    ids = _with_channel(migrated)
    _shop(migrated, ids["tenant"], manifest=manifest)
    _capable(migrated, ids["food"], names=ON_WHATSAPP)

    with pytest.raises(service.Refused, match=re.escape(_said("shop_browse", capabilities.NO_MANIFEST))):
        _run(engine, service.set_channel_bot, actor=ACTOR, phone_number_id=PNID, bot_selection="single", bot_key="food")


@pytest.mark.integration
def test_another_tenants_shop_is_not_this_tenants(engine, migrated):
    ids = _with_channel(migrated)
    other = _world(migrated, slug="beta", app_id="1000000002", bots=())
    _shop(migrated, other["tenant"])
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=ON_WHATSAPP))

    assert "; ".join(_said(name) for name in ON_WHATSAPP) in str(refused.value)
    assert _everything(migrated) == before
    assert ids["tenant"] != other["tenant"]


# A read of the business systems' tables.
INTEGRATION_READ = re.compile(r"^\s*SELECT\b.*\bFROM\s+`?(integration|integration_capability)\b", re.IGNORECASE | re.DOTALL)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.import_bot, {"slug": "acuven", "config": _config(capabilities=ON_WHATSAPP)}),
        (service.set_channel_bot, {"phone_number_id": PNID, "bot_selection": "single", "bot_key": "food"}),
        (service.create_channel, {**CHANNEL, "phone_number_id": OTHER_PNID, "bot_key": "food"}),
    ],
    ids=["import_bot", "set_channel_bot", "create_channel"],
)
def test_the_integrations_and_capabilities_are_locking_reads_after_the_tenant(engine, migrated, operation, arguments):
    ids = _with_channel(migrated)
    made = _shop(migrated, ids["tenant"])
    _seed(migrated, "integration_capability", capability_row(made, "shop_browse"))
    _capable(migrated, ids["food"], names=ON_WHATSAPP)

    with _statements(engine) as sent:
        assert _run(engine, operation, actor=ACTOR, **arguments)

    reads = [s for s in sent if INTEGRATION_READ.match(s)]
    assert len(reads) == 2 and "integration_capability" in reads[1]
    assert all(_locking(s) for s in reads), reads
    first = next(index for index, s in enumerate(sent) if TABLE_READ.match(s) and _locking(s))
    assert "FROM tenant" in sent[first] and sent.index(reads[0]) > first
