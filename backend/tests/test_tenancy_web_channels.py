"""The web chat channel's services (CHAT-TASK-162): DESIGN_WEB_CHAT.md 4.1, D-3 and D-4.

The checks, and what is refused before the database is touched, are unit tests.
Everything that writes is marked integration and runs against the migrated
database, the rows it starts from written with the migration tests' own
helpers. Sites, numbers and keys are plainly examples.
"""
import json
import re
from contextlib import contextmanager

import pymysql
import pytest
import sqlalchemy as sa

from app.bots import registry
from app.tenancy import db, service
from tests.test_migrations import (
    MOMENT,
    at_head,
    bot_row,
    channel_row,
    insert,
    meta_app_row,
    raw,
    tenant_row,
)

ACTOR = "kelvin"
SITE = "https://www.example.com"
OTHER_SITE = "https://shop.example.com"
PRIVACY = "https://www.example.com/privacy"
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"
PNID = "3000000001"
SITE_KEY = "ws_" + "0123456789abcdef01234567"
MISSING = "ws_" + "f" * 24
SITE_KEY_FORMAT = re.compile(r"ws_[0-9a-f]{24}")

WEB = {
    "slug": "acuven",
    "bot_key": "retail",
    "allowed_origins": [SITE],
    "contact_number": NUMBER,
    "privacy_url": PRIVACY,
}


def _config(bot_key="retail", **overrides) -> dict:
    text = {"zh": "零售助手", "en": "Retail assistant", "ms": "Pembantu runcit"}
    config = {
        "id": bot_key,
        "name": text,
        "menu_title": "Retail 零售",
        "description": text,
        "icon": "shop",
        "disclaimer": text,
        "persona_prompt": "You help visitors.",
    }
    return {**config, **overrides}


# --- the checks, without a database


def test_a_site_key_is_ws_and_24_hexadecimal_digits_and_new_each_time():
    made = {service.new_site_key() for _ in range(50)}

    assert len(made) == 50
    assert all(SITE_KEY_FORMAT.fullmatch(site_key) for site_key in made)
    assert all(service.check_site_key(site_key) == site_key for site_key in made)


@pytest.mark.parametrize(
    "site_key",
    ["", "ws_", "ws_" + "0" * 23, "ws_" + "0" * 25, "WS_" + "0" * 24, "ws_" + "A" * 24, "60123456789", None, 7],
)
def test_a_site_key_of_another_form_is_not_found_and_not_quoted(site_key):
    with pytest.raises(service.NotFound) as refused:
        service.check_site_key(site_key)

    assert "60123456789" not in str(refused.value)


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        (SITE, SITE),
        ("HTTPS://WWW.Example.COM", SITE),
        ("https://www.example.com:443", SITE),
        ("https://www.example.com:8443", "https://www.example.com:8443"),
        ("https://xn--fiqs8s.example", "https://xn--fiqs8s.example"),
        ("https://my-site.example", "https://my-site.example"),
    ],
)
@pytest.mark.parametrize("demo", [True, False])
def test_an_origin_is_stored_lowercased_without_its_default_port(given, stored, demo):
    assert service.check_origins([given], demo) == [stored]


def test_the_origins_keep_the_order_given():
    assert service.check_origins([OTHER_SITE, SITE], False) == [OTHER_SITE, SITE]
    assert service.check_origins([SITE, OTHER_SITE], False) == [SITE, OTHER_SITE]


@pytest.mark.parametrize(
    ("origins", "says"),
    [
        ([], "1 to 10"),
        ([f"https://site{n}.example" for n in range(11)], "1 to 10"),
        (SITE, "list"),
        (None, "list"),
        ([SITE, "https://WWW.example.com:443"], "origin 2 of the allowed origins is origin 1 again"),
        (["https://www.example.com/"], "trailing slash"),
        (["https://www.example.com/chat"], "path"),
        (["https://www.example.com?x=1"], "query"),
        (["https://www.example.com#top"], "https://host"),
        (["https://*.example.com"], "wildcard"),
        (["https://*"], "wildcard"),
        (["https://user@www.example.com"], "user"),
        (["https://user:secret@www.example.com"], "user"),
        (["http://www.example.com"], "must be https"),
        (["ftp://www.example.com"], "must be https"),
        (["www.example.com"], "https://host"),
        (["https://192.168.1.10"], "not an IP address"),
        (["https://127.0.0.1:8443"], "not an IP address"),
        (["https://[::1]"], "https://host"),
        (["https://例子.example"], "punycode"),
        (["https://www.example.com:0"], "port"),
        (["https://www.example.com:65536"], "port"),
        (["https://www.example.com:0443"], "port"),
        (["https://www.example.com:"], "port"),
        (["https://"], "domain name"),
        (["https://www.example.com."], "domain name"),
        (["https://under_score.example"], "domain name"),
        ([" https://www.example.com"], "https://host"),
        ([None], "text"),
    ],
)
@pytest.mark.parametrize("demo", [True, False])
def test_any_other_origin_is_refused(origins, says, demo):
    with pytest.raises(service.Refused, match=re.escape(says)):
        service.check_origins(origins, demo)


def test_only_the_demo_instance_also_takes_a_local_http_page_with_its_port():
    assert service.check_origins(["http://localhost:5173", SITE], True) == ["http://localhost:5173", SITE]
    # As given: its port is kept, even http's own.
    assert service.check_origins(["http://localhost:80"], True) == ["http://localhost:80"]
    with pytest.raises(service.Refused, match="without a port"):
        service.check_origins(["http://localhost"], True)
    for refused in ("http://localhost:5173", "http://localhost:5173/"):
        with pytest.raises(service.Refused):
            service.check_origins([refused], False)
    with pytest.raises(service.Refused, match="only the demo instance"):
        service.check_origins(["http://localhost:5173"], False)
    for other in ("http://127.0.0.1:5173", "http://example.localhost:5173"):
        with pytest.raises(service.Refused, match="must be https"):
            service.check_origins([other], True)


@pytest.mark.parametrize(
    "url",
    [PRIVACY, "HTTPS://www.example.com/privacy", "https://www.example.com", "https://www.example.com/zh/privacy?v=2"],
)
def test_a_privacy_url_is_an_https_address_kept_as_given(url):
    assert service.check_privacy_url(url) == url


@pytest.mark.parametrize(
    ("url", "says"),
    [
        ("http://www.example.com/privacy", "https"),
        ("ftp://www.example.com/privacy", "https"),
        ("www.example.com/privacy", "https"),
        ("https://", "https"),
        ("https:///privacy", "https"),
        ("https://www.example.com:x/privacy", "https"),
        ("https://user@www.example.com/privacy", "user"),
        ("https://user:secret@www.example.com/privacy", "user"),
        ("https://www.example.com/ privacy", "whitespace"),
        ("https://www.example.com/\x00", "control"),
        ("https://www.example.com/" + "p" * 489, "1 to 512"),
        ("", "1 to 512"),
        (None, "text"),
    ],
)
def test_any_other_privacy_url_is_refused(url, says):
    with pytest.raises(service.Refused, match=says):
        service.check_privacy_url(url)


def test_a_privacy_url_as_long_as_the_column_is_taken():
    url = "https://www.example.com/" + "p" * 488

    assert len(url) == service.PRIVACY_URL_CHARS == 512
    assert service.check_privacy_url(url) == url


def test_a_site_daily_limit_is_what_the_column_holds():
    assert service.DEFAULT_SITE_DAILY_LIMIT == 1000
    for limit in (1, 1000, 4294967295):
        assert service.check_site_daily_limit(limit) == limit
    for limit in (0, -1, 4294967296, True, "1000", 1.5, None):
        with pytest.raises(service.Refused, match="site daily limit"):
            service.check_site_daily_limit(limit)


def test_a_web_chat_bot_declares_no_tool_but_request_human_help():
    assert service.web_chat_refused_tools({"tools": []}) == []
    assert service.web_chat_refused_tools({"tools": ["request_human_help"]}) == []
    assert service.web_chat_refused_tools({"id": "retail"}) == []
    assert service.web_chat_refused_tools(
        {"tools": ["erp_get_inventory", "request_human_help", "crm_create_lead", "erp_get_inventory"]}
    ) == ["erp_get_inventory", "crm_create_lead"]


# --- refused before the database is touched


WRITES = [
    (service.create_web_channel, WEB),
    (service.set_web_channel_origins, {"site_key": SITE_KEY, "allowed_origins": [SITE]}),
    (service.set_web_channel_contact_number, {"site_key": SITE_KEY, "contact_number": NUMBER}),
    (service.set_web_channel_privacy_url, {"site_key": SITE_KEY, "privacy_url": PRIVACY}),
    (service.set_web_channel_site_daily_limit, {"site_key": SITE_KEY, "site_daily_limit": 20}),
    (service.set_web_channel_bot, {"site_key": SITE_KEY, "bot_key": "food"}),
    (service.set_web_channel_status, {"site_key": SITE_KEY, "status": "active"}),
]


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_every_write_needs_an_actor(operation, arguments, actor):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match="actor"):
        operation(None, actor=actor, **arguments)


@pytest.mark.parametrize(("operation", "arguments"), WRITES[1:])
@pytest.mark.parametrize("site_key", ["ws_123", "ws_" + "G" * 24, DIGITS])
def test_a_site_key_of_another_form_is_not_found_before_the_database(operation, arguments, site_key):
    with pytest.raises(service.NotFound) as refused:
        operation(None, actor=ACTOR, **{**arguments, "site_key": site_key})

    assert DIGITS not in str(refused.value)


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ({"slug": "Acuven"}, "slug"),
        ({"bot_key": "Retail"}, "bot_key"),
        ({"contact_number": "0123456789"}, "contact number"),
        ({"privacy_url": "http://www.example.com/privacy"}, "privacy URL"),
        ({"site_daily_limit": 0}, "site daily limit"),
    ],
)
def test_a_refused_web_channel_is_refused_before_the_database(arguments, says):
    with pytest.raises(service.Refused, match=says) as refused:
        service.create_web_channel(None, actor=ACTOR, **{**WEB, **arguments})

    assert "123456789" not in str(refused.value)


def test_a_refused_contact_number_is_not_quoted():
    with pytest.raises(service.Refused, match="contact number") as refused:
        service.set_web_channel_contact_number(None, actor=ACTOR, site_key=SITE_KEY, contact_number="0198765432")

    assert "198765432" not in str(refused.value)


# --- against the migrated database


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(migrated):
    engine = db.engine_from_url(migrated, feature="the web channel tests")
    yield engine
    engine.dispose()


@pytest.fixture
def production(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "production")
    engine = db.engine_from_url(mysql_url, feature="the web channel tests")
    yield engine
    engine.dispose()


def _run(engine, operation, **arguments):
    """One operation in a transaction of its own, committed."""
    with engine.begin() as connection:
        return operation(connection, **arguments)


def _rows(url, sql, params=()) -> list[dict]:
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
            if row[column] is not None:
                row[column] = json.loads(row[column])
    return rows


def _channels(url):
    rows = _rows(url, "SELECT * FROM channel ORDER BY id")
    return _json(rows, "reply_numbers", "admin_numbers", "allowed_origins")


def _records(url):
    return _json(_rows(url, "SELECT * FROM config_change ORDER BY id"), "changes")


def _everything(url):
    return {
        "tenant": _rows(url, "SELECT * FROM tenant ORDER BY id"),
        "bot": _json(_rows(url, "SELECT * FROM bot ORDER BY id"), "config"),
        "channel": _channels(url),
        "config_change": _records(url),
    }


def _seed(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _world(url, slug="acuven", bots=("retail", "food")) -> dict:
    """A tenant and its active bots, which declare no tool, written directly."""
    ids = {"tenant": _seed(url, "tenant", tenant_row(slug))}
    for bot_key in bots:
        ids[bot_key] = _seed(url, "bot", bot_row(ids["tenant"], bot_key))
    return ids


def web_row(tenant_id: int, bot_id: int, site_key: str = SITE_KEY, **overrides) -> dict:
    """A disabled web chat channel as the CHECK takes it."""
    row = {
        "tenant_id": tenant_id,
        "kind": "webchat",
        "site_key": site_key,
        "allowed_origins": json.dumps([SITE]),
        "contact_number": DIGITS,
        "privacy_url": PRIVACY,
        "site_daily_limit": 1000,
        "handover": "whatsapp_link",
        "bot_selection": "single",
        "bot_id": bot_id,
        "status": "disabled",
        "created_at": MOMENT,
        "updated_at": MOMENT,
    }
    if "allowed_origins" in overrides:
        overrides["allowed_origins"] = json.dumps(overrides["allowed_origins"])
    return {**row, **overrides}


def _with_web_channel(url, **overrides) -> dict:
    ids = _world(url)
    ids["channel"] = _seed(url, "channel", web_row(ids["tenant"], ids["retail"], **overrides))
    return ids


def _what(record):
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


@contextmanager
def _statements(engine):
    sent = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)


# --- creating one


@pytest.mark.integration
def test_a_web_channel_is_created_disabled_with_a_new_site_key_and_recorded(engine, migrated):
    ids = _world(migrated)

    made = _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, "allowed_origins": [SITE, "HTTPS://Shop.Example.com:443"]})

    [row] = _channels(migrated)
    assert made == service.WebChannel(row["id"], row["site_key"])
    assert SITE_KEY_FORMAT.fullmatch(made.site_key)
    assert {key: row[key] for key in row if key not in ("id", "created_at", "updated_at")} == {
        "tenant_id": ids["tenant"],
        "kind": "webchat",
        **{column: None for column in ("meta_app_id", "phone_number_id", "waba_id", "display_number", "business_token_enc")},
        "coexistence": 0,
        "reply_scope": "nobody",
        "reply_numbers": [],
        "admin_numbers": [],
        "daily_limit": 100,
        "handover": "whatsapp_link",
        "verification": None,
        "bot_selection": "single",
        "bot_id": ids["retail"],
        "status": "disabled",
        "assignment_enabled": 0,
        "crm_linked": 0,
        "site_key": made.site_key,
        "allowed_origins": [SITE, OTHER_SITE],
        "contact_number": DIGITS,
        "privacy_url": PRIVACY,
        "site_daily_limit": 1000,
        # Migration 0016's: a new web chat channel knows no members.
        "identity_key_enc": None,
        "identity_key_previous_enc": None,
    }
    assert row["created_at"] == row["updated_at"]
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "channel.create",
        "target_type": "channel",
        "target_id": row["id"],
        "changes": {
            "tenant_id": {"from": None, "to": ids["tenant"]},
            "kind": {"from": None, "to": "webchat"},
            "site_key": {"from": None, "to": made.site_key},
            "allowed_origins": {"from": None, "to": [SITE, OTHER_SITE]},
            "contact_number": {"from": None, "to": DIGITS},
            "privacy_url": {"from": None, "to": PRIVACY},
            "site_daily_limit": {"from": None, "to": 1000},
            "daily_limit": {"from": None, "to": 100},
            "handover": {"from": None, "to": "whatsapp_link"},
            "bot_selection": {"from": None, "to": "single"},
            "bot_id": {"from": None, "to": ids["retail"]},
            "status": {"from": None, "to": "disabled"},
        },
    }
    assert record["created_at"] == row["created_at"]


@pytest.mark.integration
def test_each_web_channel_gets_a_site_key_of_its_own_and_its_limit_can_be_given(engine, migrated):
    _world(migrated)

    first = _run(engine, service.create_web_channel, actor=ACTOR, **WEB)
    second = _run(engine, service.create_web_channel, actor=ACTOR, site_daily_limit=50, **WEB)

    assert first.site_key != second.site_key
    assert [(row["site_key"], row["site_daily_limit"]) for row in _channels(migrated)] == [
        (first.site_key, 1000),
        (second.site_key, 50),
    ]


@pytest.mark.integration
def test_a_bot_that_is_disabled_can_be_given_to_a_new_channel_which_is_disabled_too(engine, migrated):
    ids = _world(migrated)
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["retail"],))

    made = _run(engine, service.create_web_channel, actor=ACTOR, **WEB)

    with pytest.raises(service.Refused, match="'retail'.*disabled"):
        _run(engine, service.set_web_channel_status, actor=ACTOR, site_key=made.site_key, status="active")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("arguments", "error", "says"),
    [
        ({"slug": "nobody"}, service.NotFound, "nobody"),
        ({"bot_key": "hotel"}, service.NotFound, "hotel"),
        ({"bot_key": "saas"}, service.NotFound, "saas"),
        ({"allowed_origins": []}, service.Refused, "1 to 10"),
        ({"allowed_origins": [SITE, SITE]}, service.Refused, "again"),
        ({"allowed_origins": ["https://*.example.com"]}, service.Refused, "wildcard"),
        ({"allowed_origins": ["http://www.example.com"]}, service.Refused, "must be https"),
        ({"privacy_url": "http://www.example.com/privacy"}, service.Refused, "https"),
    ],
)
def test_a_refused_web_channel_writes_nothing(engine, migrated, arguments, error, says):
    _world(migrated)
    # Another tenant's bot is not this tenant's.
    _world(migrated, slug="beta", bots=("saas",))
    before = _everything(migrated)

    with pytest.raises(error, match=says):
        _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, **arguments})

    assert _everything(migrated) == before


@pytest.mark.integration
def test_the_production_instance_takes_no_local_page(production, mysql_url):
    _world(mysql_url)
    before = _everything(mysql_url)

    with pytest.raises(service.Refused, match="only the demo instance"):
        _run(production, service.create_web_channel, actor=ACTOR, **{**WEB, "allowed_origins": [SITE, "http://localhost:5173"]})
    assert _everything(mysql_url) == before

    made = _run(production, service.create_web_channel, actor=ACTOR, **WEB)
    assert _channels(mysql_url)[0]["allowed_origins"] == [SITE]
    with pytest.raises(service.Refused, match="only the demo instance"):
        _run(production, service.set_web_channel_origins, actor=ACTOR, site_key=made.site_key,
             allowed_origins=["http://localhost:5173"])


# --- the bot's tools (D-4)


@pytest.mark.integration
def test_a_bot_declaring_another_tool_is_refused_for_a_new_channel_and_as_its_new_bot(engine, migrated):
    ids = _with_web_channel(migrated)
    tools = json.dumps({"id": "food", "tools": ["request_human_help", "food_place_order", "crm_create_lead"]})
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (tools, ids["food"]))
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="food_place_order, crm_create_lead") as refused:
        _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, "bot_key": "food"})
    assert "request_human_help" in str(refused.value).split(":")[-1]
    with pytest.raises(service.Refused, match="food_place_order, crm_create_lead"):
        _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food")

    assert _everything(migrated) == before
    only_human = json.dumps({"id": "food", "tools": ["request_human_help"]})
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (only_human, ids["food"]))
    assert _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food").changed


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_a_bot_a_web_channel_answers_with_is_not_imported_again_with_another_tool(engine, migrated, status):
    ids = _world(migrated, bots=())
    _seed(migrated, "tenant", tenant_row("beta"))
    _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())
    made = _run(engine, service.create_web_channel, actor=ACTOR, **WEB)
    other = _run(engine, service.create_web_channel, actor=ACTOR, **WEB)
    _execute(migrated, "UPDATE channel SET status = %s", (status,))
    before = _everything(migrated)

    config = _config(tools=["request_human_help", "erp_get_inventory"])
    with pytest.raises(service.Refused) as refused:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=config)

    message = str(refused.value)
    assert "erp_get_inventory" in message
    assert f"{made.site_key}, {other.site_key}" in message
    assert _everything(migrated) == before

    # Without another tool it is imported as ever, and the same bot_key of another tenant is not judged.
    assert _run(engine, service.import_bot, actor=ACTOR, slug="beta", config=config).changed
    outcome = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["request_human_help"]))
    assert outcome.changed
    stored = registry.BotConfig(**_config(tools=["request_human_help"])).model_dump(mode="json")
    record = _records(migrated)[-1]
    assert (record["tenant_id"], record["action"], record["changes"]["config"]["to"]) == (
        ids["tenant"], "bot.import", stored
    )


@pytest.mark.integration
def test_a_bot_no_web_channel_answers_with_is_imported_with_any_tool_as_before(engine, migrated):
    ids = _world(migrated, bots=())
    _seed(migrated, "meta_app", meta_app_row())
    _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())
    _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config("food"))
    [app] = _rows(migrated, "SELECT id FROM meta_app")
    [retail] = _rows(migrated, "SELECT id FROM bot WHERE bot_key = 'retail'")
    _seed(migrated, "channel", channel_row(ids["tenant"], app["id"], PNID, bot_id=retail["id"]))
    _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, "bot_key": "food"})

    outcome = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(tools=["erp_get_inventory"]))

    assert outcome == service.Outcome(retail["id"], True)
    assert _records(migrated)[-1]["action"] == "bot.import"


# --- the business system capabilities a bot uses (DESIGN_INTEGRATION.md I-9)


CAPABLE = ["shop_search_products", "shop_get_order"]


@pytest.mark.integration
def test_a_bot_using_capabilities_answers_a_web_channel_new_or_changed(engine, migrated):
    ids = _with_web_channel(migrated)
    capable = json.dumps({"id": "food", "capabilities": CAPABLE, "tools": ["request_human_help"]})
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (capable, ids["food"]))

    made = _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, "bot_key": "food"})
    assert _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food").changed

    assert [row["bot_id"] for row in _channels(migrated)] == [ids["food"], ids["food"]]
    assert made.site_key != SITE_KEY


@pytest.mark.integration
def test_a_bot_using_capabilities_still_declares_no_other_tool_on_a_web_channel(engine, migrated):
    ids = _with_web_channel(migrated)
    both = json.dumps({"id": "food", "capabilities": CAPABLE, "tools": ["request_human_help", "food_place_order"]})
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (both, ids["food"]))
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="declares food_place_order"):
        _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, "bot_key": "food"})
    with pytest.raises(service.Refused, match="declares food_place_order"):
        _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food")

    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_a_bot_only_web_channels_answer_with_is_imported_with_capabilities(engine, migrated, status):
    ids = _world(migrated, bots=())
    _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config())
    _run(engine, service.create_web_channel, actor=ACTOR, **WEB)
    _execute(migrated, "UPDATE channel SET status = %s", (status,))

    outcome = _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    assert outcome.changed
    stored = registry.BotConfig(**_config(capabilities=CAPABLE)).model_dump(mode="json")
    record = _records(migrated)[-1]
    assert (record["tenant_id"], record["action"], record["changes"]["config"]["to"]) == (
        ids["tenant"], "bot.import", stored
    )
    assert _everything(migrated)["bot"][0]["config"]["capabilities"] == CAPABLE
    # With a tool it is refused as before, capabilities or not.
    with pytest.raises(service.Refused, match="erp_get_inventory"):
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven",
             config=_config(capabilities=CAPABLE, tools=["erp_get_inventory"]))


@pytest.mark.integration
def test_what_keeps_a_bot_off_whatsapp_is_never_asked_for_a_web_channel(engine, migrated):
    """DESIGN_CAPABILITY_PACKS.md 14.5 changes WhatsApp's rule only: any capability, of no business system even,
    still answers on a web chat channel, and the business systems' tables are not read."""
    ids = _with_web_channel(migrated)
    capable = json.dumps({"id": "food", "capabilities": CAPABLE, "tools": ["request_human_help"]})
    _execute(migrated, "UPDATE bot SET config = %s WHERE id = %s", (capable, ids["food"]))

    with _statements(engine) as sent:
        _run(engine, service.create_web_channel, actor=ACTOR, **{**WEB, "bot_key": "food"})
        _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food")
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    assert not any(re.search(r"\bFROM\s+`?integration", statement, re.IGNORECASE) for statement in sent)
    assert [row["bot_id"] for row in _channels(migrated)] == [ids["food"], ids["food"]]


@pytest.mark.integration
def test_a_bot_a_web_and_a_whatsapp_channel_answer_with_is_not_imported_with_capabilities(engine, migrated):
    _both(migrated)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match=f"WhatsApp channels \\(phone_number_id\\): {PNID}"):
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    assert _everything(migrated) == before


@pytest.mark.integration
def test_each_channel_check_refuses_with_a_subclass_of_its_own(engine, migrated):
    """DESIGN_SELF_SERVICE_CONTENT.md 15.6: publishing tells the two apart by their kind, not their words."""
    _both(migrated)
    before = _everything(migrated)

    with pytest.raises(service.WebChatToolsRefused) as tools:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven",
             config=_config(tools=["request_human_help", "erp_get_inventory"]))
    with pytest.raises(service.WhatsAppCapabilitiesRefused) as capable:
        _run(engine, service.import_bot, actor=ACTOR, slug="acuven", config=_config(capabilities=CAPABLE))

    assert not isinstance(tools.value, service.WhatsAppCapabilitiesRefused)
    assert not isinstance(capable.value, service.WebChatToolsRefused)
    assert issubclass(service.WebChatToolsRefused, service.Refused)
    assert issubclass(service.WhatsAppCapabilitiesRefused, service.Refused)
    assert _everything(migrated) == before


# --- each change, recorded


def _changes(ids):
    return [
        (service.set_web_channel_origins, {"allowed_origins": [OTHER_SITE, SITE]},
         {"allowed_origins": {"from": [SITE], "to": [OTHER_SITE, SITE]}}, "set_origins"),
        (service.set_web_channel_contact_number, {"contact_number": "+65 9123 4567"},
         {"contact_number": {"from": DIGITS, "to": "6591234567"}}, "set_contact_number"),
        (service.set_web_channel_privacy_url, {"privacy_url": "https://www.example.com/en/privacy"},
         {"privacy_url": {"from": PRIVACY, "to": "https://www.example.com/en/privacy"}}, "set_privacy_url"),
        (service.set_web_channel_site_daily_limit, {"site_daily_limit": 50},
         {"site_daily_limit": {"from": 1000, "to": 50}}, "set_site_daily_limit"),
        (service.set_web_channel_bot, {"bot_key": "food"},
         {"bot_id": {"from": ids["retail"], "to": ids["food"]}}, "set_bot"),
        (service.set_web_channel_status, {"status": "active"},
         {"status": {"from": "disabled", "to": "active"}}, "set_status"),
    ]


OPERATIONS = ["origins", "contact_number", "privacy_url", "site_daily_limit", "bot", "status"]


@pytest.mark.integration
@pytest.mark.parametrize("which", range(len(OPERATIONS)), ids=OPERATIONS)
def test_each_web_channel_change_records_only_what_changed(engine, migrated, which):
    ids = _with_web_channel(migrated)
    operation, arguments, changes, action = _changes(ids)[which]
    [before] = _channels(migrated)

    outcome = _run(engine, operation, actor=ACTOR, site_key=SITE_KEY, **arguments)

    [after] = _channels(migrated)
    assert outcome == service.Outcome(ids["channel"], True)
    assert {key for key in after if after[key] != before[key]} == {*changes, "updated_at"}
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


SAME = [
    (service.set_web_channel_origins, {"allowed_origins": ["HTTPS://www.example.com:443"]}),
    (service.set_web_channel_contact_number, {"contact_number": NUMBER}),
    (service.set_web_channel_privacy_url, {"privacy_url": PRIVACY}),
    (service.set_web_channel_site_daily_limit, {"site_daily_limit": 1000}),
    (service.set_web_channel_bot, {"bot_key": "retail"}),
    (service.set_web_channel_status, {"status": "disabled"}),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments"), SAME, ids=OPERATIONS)
def test_setting_what_a_web_channel_already_has_records_nothing(engine, migrated, operation, arguments):
    ids = _with_web_channel(migrated)
    before = _everything(migrated)

    outcome = _run(engine, operation, actor=ACTOR, site_key=SITE_KEY, **arguments)

    assert outcome == service.Outcome(ids["channel"], False)
    assert _everything(migrated) == before


@pytest.mark.integration
def test_the_same_origins_in_another_order_are_a_change(engine, migrated):
    _with_web_channel(migrated, allowed_origins=[SITE, OTHER_SITE])

    assert _run(engine, service.set_web_channel_origins, actor=ACTOR, site_key=SITE_KEY,
                allowed_origins=[OTHER_SITE, SITE]).changed

    assert _channels(migrated)[0]["allowed_origins"] == [OTHER_SITE, SITE]
    assert _records(migrated)[0]["changes"] == {
        "allowed_origins": {"from": [SITE, OTHER_SITE], "to": [OTHER_SITE, SITE]}
    }


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "arguments"), WRITES[1:], ids=OPERATIONS)
def test_a_web_channel_that_is_not_there_is_not_found(engine, migrated, operation, arguments):
    ids = _with_web_channel(migrated)
    # A WhatsApp channel is not found by a site_key either.
    _seed(migrated, "meta_app", meta_app_row())
    [app] = _rows(migrated, "SELECT id FROM meta_app")
    _seed(migrated, "channel", channel_row(ids["tenant"], app["id"], PNID, bot_id=ids["retail"]))
    before = _everything(migrated)

    with pytest.raises(service.NotFound, match=MISSING):
        _run(engine, operation, actor=ACTOR, **{**arguments, "site_key": MISSING})

    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "arguments", "says"),
    [
        (service.set_web_channel_origins, {"allowed_origins": ["https://www.example.com/chat"]}, "path"),
        (service.set_web_channel_origins, {"allowed_origins": [SITE] * 2}, "again"),
        (service.set_web_channel_privacy_url, {"privacy_url": "http://www.example.com/privacy"}, "https"),
        (service.set_web_channel_contact_number, {"contact_number": "12"}, "contact number"),
        (service.set_web_channel_site_daily_limit, {"site_daily_limit": 0}, "site daily limit"),
        (service.set_web_channel_bot, {"bot_key": "hotel"}, "hotel"),
        (service.set_web_channel_status, {"status": "on"}, "channel status"),
    ],
)
def test_a_refused_web_channel_change_writes_nothing(engine, migrated, operation, arguments, says):
    _with_web_channel(migrated)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match=says):
        _run(engine, operation, actor=ACTOR, site_key=SITE_KEY, **arguments)

    assert _everything(migrated) == before


# --- enabling, and the bot of an active channel


@pytest.mark.integration
def test_a_web_channel_is_enabled_only_while_its_bot_is_active(engine, migrated):
    ids = _with_web_channel(migrated)
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["retail"],))
    before = _everything(migrated)

    with pytest.raises(service.Refused, match=f"{SITE_KEY}.*'retail'.*disabled") as refused:
        _run(engine, service.set_web_channel_status, actor=ACTOR, site_key=SITE_KEY, status="active")
    assert not isinstance(refused.value, service.NotFound)
    assert _everything(migrated) == before

    _execute(migrated, "UPDATE bot SET status = 'active' WHERE id = %s", (ids["retail"],))
    assert _run(engine, service.set_web_channel_status, actor=ACTOR, site_key=SITE_KEY, status="active").changed
    # Disabling is never judged on the bot.
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["food"],))
    assert _run(engine, service.set_web_channel_status, actor=ACTOR, site_key=SITE_KEY, status="disabled").changed


@pytest.mark.integration
def test_an_active_web_channel_is_given_only_an_active_bot(engine, migrated):
    ids = _with_web_channel(migrated, status="active")
    _execute(migrated, "UPDATE bot SET status = 'disabled' WHERE id = %s", (ids["food"],))
    before = _everything(migrated)

    with pytest.raises(service.Refused, match="'food'.*disabled"):
        _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food")
    assert _everything(migrated) == before

    # Disabled, it may: it is judged again when it is enabled.
    _execute(migrated, "UPDATE channel SET status = 'disabled'")
    assert _run(engine, service.set_web_channel_bot, actor=ACTOR, site_key=SITE_KEY, bot_key="food").changed


# --- the bot's status, with web channels


def _both(url) -> dict:
    """The retail bot answering an active WhatsApp channel and an active web chat channel."""
    ids = _world(url)
    ids["app"] = _seed(url, "meta_app", meta_app_row())
    ids["whatsapp"] = _seed(url, "channel", channel_row(ids["tenant"], ids["app"], PNID, bot_id=ids["retail"]))
    ids["web"] = _seed(url, "channel", web_row(ids["tenant"], ids["retail"], status="active"))
    return ids


@pytest.mark.integration
def test_a_bot_an_active_web_channel_answers_with_is_not_disabled_naming_its_site_key(engine, migrated):
    ids = _with_web_channel(migrated, status="active")
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")

    assert str(refused.value) == (
        "the bot 'retail' of the tenant 'acuven' is the one bot of these active web chat channels "
        f"(site_key): {SITE_KEY}; give each another bot or disable it first"
    )
    assert _everything(migrated) == before
    _execute(migrated, "UPDATE channel SET status = 'disabled' WHERE id = %s", (ids["channel"],))
    assert _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled").changed


@pytest.mark.integration
def test_a_bot_both_kinds_answer_with_names_every_channel(engine, migrated):
    _both(migrated)
    before = _everything(migrated)

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")

    assert str(refused.value) == (
        f"the bot 'retail' of the tenant 'acuven' is the one bot of these active channels (phone_number_id): {PNID}; "
        f"and of these active web chat channels (site_key): {SITE_KEY}; give each another bot or disable it first"
    )
    assert _everything(migrated) == before


@pytest.mark.integration
def test_a_bot_only_whatsapp_channels_answer_with_is_refused_in_the_same_words_as_before(engine, migrated):
    ids = _both(migrated)
    _execute(migrated, "UPDATE channel SET status = 'disabled' WHERE id = %s", (ids["web"],))

    with pytest.raises(service.Refused) as refused:
        _run(engine, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="retail", status="disabled")

    assert str(refused.value) == (
        f"the bot 'retail' of the tenant 'acuven' is the one bot of these active channels (phone_number_id): {PNID}; "
        "give each another bot or disable it first"
    )


# --- listing


@pytest.mark.integration
def test_both_kinds_of_channel_are_listed_the_whatsapp_one_as_before(engine, migrated):
    ids = _both(migrated)
    rows = _channels(migrated)

    with engine.connect() as connection:
        listed = service.list_channels(connection, "acuven")

    assert listed[0] == service.ChannelView(
        id=ids["whatsapp"],
        kind="whatsapp",
        app_id="1000000001",
        phone_number_id=PNID,
        waba_id="2000000001",
        display_number=DIGITS,
        has_business_token=True,
        coexistence=False,
        reply_scope="nobody",
        reply_numbers=[],
        admin_numbers=[],
        daily_limit=100,
        handover=None,
        verification=None,
        bot_selection="single",
        bot_key="retail",
        status="active",
        created_at=rows[0]["created_at"],
        updated_at=rows[0]["updated_at"],
    )
    assert listed[1] == service.ChannelView(
        id=ids["web"],
        kind="webchat",
        app_id=None,
        phone_number_id=None,
        waba_id=None,
        display_number=None,
        has_business_token=False,
        coexistence=False,
        reply_scope="nobody",
        reply_numbers=[],
        admin_numbers=[],
        daily_limit=100,
        handover="whatsapp_link",
        verification=None,
        bot_selection="single",
        bot_key="retail",
        status="active",
        created_at=rows[1]["created_at"],
        updated_at=rows[1]["updated_at"],
        crm_linked=False,
        site_key=SITE_KEY,
        allowed_origins=[SITE],
        contact_number=DIGITS,
        privacy_url=PRIVACY,
        site_daily_limit=1000,
    )
    assert len(listed) == 2


# --- locks


def _locking(statement: str) -> bool:
    return statement.rstrip().upper().endswith(("FOR UPDATE", "FOR SHARE", "LOCK IN SHARE MODE"))


TABLE_READ = re.compile(r"^\s*SELECT\b.*\bFROM\s+`?(tenant|meta_app|bot|channel)\b", re.IGNORECASE | re.DOTALL)


@pytest.mark.integration
@pytest.mark.parametrize("which", [*range(len(OPERATIONS)), "create"], ids=[*OPERATIONS, "create"])
def test_the_tenant_is_locked_first_and_every_later_read_is_a_locking_one(engine, migrated, which):
    ids = _with_web_channel(migrated)
    if which == "create":
        operation, arguments = service.create_web_channel, WEB
    else:
        operation, arguments, _, _ = _changes(ids)[which]
        arguments = {"site_key": SITE_KEY, **arguments}

    with _statements(engine) as sent:
        _run(engine, operation, actor=ACTOR, **arguments)
    assert len(_records(migrated)) == 1

    selects = [s for s in sent if TABLE_READ.match(s)]
    locked = [index for index, s in enumerate(selects) if _locking(s)]
    assert locked, selects
    first = selects[locked[0]]
    assert "FROM tenant" in first and first.rstrip().upper().endswith("FOR UPDATE")
    assert all(_locking(s) for s in selects[locked[0]:]), selects


@pytest.mark.integration
@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_the_change_and_its_record_are_the_callers_to_commit(engine, migrated, ending):
    _with_web_channel(migrated)
    before = _everything(migrated)

    with engine.connect() as connection:
        service.create_web_channel(connection, actor=ACTOR, **WEB)
        assert service.set_web_channel_site_daily_limit(
            connection, actor=ACTOR, site_key=SITE_KEY, site_daily_limit=5
        ).changed
        assert _everything(migrated) == before
        getattr(connection, ending)()

    after = _everything(migrated)
    if ending == "rollback":
        assert after == before
    else:
        assert len(after["config_change"]) == 2 and len(after["channel"]) == 2
