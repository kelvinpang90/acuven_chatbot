import json
import re
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import instance
from app.bots import registry
from app.config import Settings, settings
from app.integrations import capabilities
from app.main import BotsError, check_bots, create_app
from app.tenancy import db as tenancy_db
from app.tenancy import service
from app.tenancy.seed_demo import SLUG
from app.tools import registry as tool_registry
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row


# `banking` was retired in task 30: it was the one demo with no system behind it,
# so it could only ever answer out of its own JSON -- the exact thing the rest of
# this demo exists to argue against.
ALL_BOT_IDS = {"retail", "hotel", "food", "realestate", "saas"}


def test_all_bots_load_without_error():
    bots = registry.list_bots()
    ids = {bot.id for bot in bots}
    assert ids == ALL_BOT_IDS


def test_each_bot_has_localized_name_and_quick_questions():
    for bot in registry.list_bots():
        assert bot.name.zh and bot.name.en and bot.name.ms
        assert bot.description.zh and bot.description.en and bot.description.ms
        assert bot.disclaimer.zh and bot.disclaimer.en and bot.disclaimer.ms
        assert 3 <= len(bot.quick_questions) <= 4


def test_get_bot_returns_none_for_unknown_id():
    assert registry.get_bot("does-not-exist") is None


def test_no_bot_still_carries_a_pick_your_own_identity_menu():
    """Task 32: the phone number is the identity, so the menu of pretend ones is
    gone -- from the model, from the JSON, and from the loader.

    A leftover `identities` key would load silently (pydantic drops what the
    model does not declare) and read as still supported by whoever opens the
    file next.
    """
    assert not hasattr(registry, "Identity")
    assert not hasattr(registry, "get_identity")
    for path in sorted(registry.DATA_DIR.glob("*.json")):
        assert "identities" not in json.loads(path.read_text(encoding="utf-8")), path.name
        assert not hasattr(registry.get_bot(path.stem), "identities")


def test_every_tool_a_bot_declares_actually_exists():
    """A name that resolves to nothing is a bot that quietly makes things up."""
    for bot in registry.list_bots():
        for name in bot.tools:
            assert name in tool_registry.CATALOGUE


def test_retail_is_wired_to_the_erp_and_crm_it_demonstrates():
    retail = registry.get_bot("retail")
    assert retail is not None
    assert set(retail.tools) == {
        "erp_browse_products",
        "erp_search_sku",
        "erp_get_inventory",
        "erp_find_customer",
        "erp_create_customer",
        "erp_list_orders",
        "erp_create_sales_order",
        "erp_generate_einvoice",
        "erp_find_order_by_sku",
        "erp_create_credit_note",
        "crm_lookup_customer",
        "crm_create_lead",
        "request_human_help",
    }
    assert [tool.name for tool in tool_registry.get_tools(retail)] == retail.tools


def test_a_sale_is_told_to_reach_the_crm_as_well_as_the_erp():
    """Scene 1 shows two back-office screens and promises both light up. The
    persona used to send a customer who ordered straight past the CRM, so on a
    real run on 2026-09-12 the ERP grew an order and the pipeline board stayed
    exactly as it was. Pinned here because it is a sentence in a prompt and
    nothing else would notice it going missing."""
    persona = registry.get_bot("retail").persona_prompt

    assert "once an order is placed, call crm_create_lead for it too" in persona


def test_the_light_tier_bots_run_on_tools_too():
    """The point of task 11.2: five industries on the menu, one shell behind them.

    A guest who picks `hotel` and sees a console with nothing on it has learned
    that only one of the five demos is real.
    """
    hotel = registry.get_bot("hotel")
    saas = registry.get_bot("saas")
    assert hotel is not None and saas is not None
    assert set(hotel.tools) == {
        "hotel_search_rooms",
        "hotel_create_booking",
        "hotel_get_booking",
        "hotel_modify_booking",
        "request_human_help",
    }
    assert set(saas.tools) == {
        "saas_search_known_issues",
        "saas_create_ticket",
        "saas_get_tickets",
        "request_human_help",
    }
    assert [tool.name for tool in tool_registry.get_tools(hotel)] == hotel.tools
    assert [tool.name for tool in tool_registry.get_tools(saas)] == saas.tools


def test_retail_no_longer_carries_the_answers_it_is_supposed_to_look_up():
    """The static catalogue and the fake order history were the thing to remove.

    Left in place they are not merely redundant: the model reads them, answers
    from them, and the console shows no tool call at all -- which is the one
    claim this whole demo is making.
    """
    retail = registry.get_bot("retail")
    assert retail is not None
    assert "products" not in retail.context_data


def _with_tools(*names):
    return registry.get_bot("retail").model_copy(update={"tools": list(names)})


def test_a_bot_without_tools_gets_an_empty_list():
    """The pre-tool path is a contract, not a gap: a bot without tools answers in
    one turn exactly as it did before the runner existed."""
    assert tool_registry.get_tools(_with_tools()) == []


def test_a_tool_name_nobody_has_heard_of_is_an_error_not_an_empty_list():
    """Since CHAT-TASK-028 a bot is passed in whole, so there is no unknown bot to
    get nothing for; what can be unknown is a name in its list, and that fails."""
    with pytest.raises(ValueError, match="erp_serch_sku"):
        tool_registry.get_tools(_with_tools("erp_search_sku", "erp_serch_sku"))


def test_a_tool_name_that_does_not_exist_stops_the_process_rather_than_the_demo():
    with pytest.raises(ValueError) as failure:
        tool_registry.check_tools(_with_tools("erp_search_sku", "erp_serch_sku"), instance.DEMO)

    # The message has to name the typo and the alternatives, or whoever hits it
    # at startup is left guessing which of eight names is wrong.
    assert "erp_serch_sku" in str(failure.value)
    assert "erp_search_sku" in str(failure.value)


# --- the catalogue of each instance (DESIGN.md sections 4 and 8.1)


def test_the_demo_has_every_tool_and_production_only_the_hand_over():
    assert tool_registry.catalogue_for(instance.DEMO) is tool_registry.CATALOGUE
    assert list(tool_registry.catalogue_for(instance.PRODUCTION)) == ["request_human_help"]
    assert tool_registry.CATALOGUE["request_human_help"] is tool_registry.catalogue_for(instance.PRODUCTION)[
        "request_human_help"
    ]


def test_a_demo_only_tool_is_unknown_on_production():
    with pytest.raises(ValueError) as failure:
        tool_registry.check_tools(registry.get_bot("retail"), instance.PRODUCTION)

    assert "erp_search_sku" in str(failure.value)
    assert "request_human_help" in str(failure.value)
    tool_registry.check_tools(_with_tools("request_human_help"), instance.PRODUCTION)


def test_get_tools_takes_the_instance_the_process_runs_as():
    # Built first: on production `get_bot` finds nothing to copy.
    hand_over_only = _with_tools("request_human_help")
    demo_only = _with_tools("erp_search_sku", "request_human_help")
    with patch.object(settings, "chatbot_env", instance.PRODUCTION):
        assert [tool.name for tool in tool_registry.get_tools(hand_over_only)] == ["request_human_help"]
        with pytest.raises(ValueError, match="erp_search_sku"):
            tool_registry.get_tools(demo_only)


def test_the_switch_still_empties_even_a_bot_whose_tools_are_wrong():
    tool_registry.set_tools_enabled(False)
    try:
        assert tool_registry.get_tools(_with_tools("erp_serch_sku")) == []
    finally:
        tool_registry.set_tools_enabled(True)


# --- the business system capabilities a bot uses (DESIGN_INTEGRATION.md 15.9)


def _bot_config(**overrides) -> dict:
    text = {"zh": "零售助手", "en": "Retail assistant", "ms": "Pembantu runcit"}
    config = {
        "id": "retail",
        "name": text,
        "menu_title": "Retail 零售",
        "description": text,
        "icon": "shop",
        "disclaimer": text,
        "persona_prompt": "You help shoppers.",
    }
    return {**config, **overrides}


def test_a_configuration_stored_before_capabilities_reads_as_listing_none():
    assert registry.BotConfig(**_bot_config()).capabilities == []
    assert registry.BotConfig(**_bot_config()).model_dump(mode="json")["capabilities"] == []
    for bot in registry.list_bots():
        assert bot.capabilities == []


@pytest.mark.parametrize(
    "names",
    [
        [],
        ["shop_search_products"],
        ["shop_search_products", "shop_get_order", "crm_find_customer"],
        ["ab_c", "shop_x9", "shop__x", "s" * 15 + "z_" + "x" * 31],
        [f"shop_item{n}" for n in range(20)],
    ],
)
def test_capabilities_in_the_contracts_form_are_kept_in_their_order(names):
    assert registry.BotConfig(**_bot_config(capabilities=names)).capabilities == names


@pytest.mark.parametrize(
    ("names", "says"),
    [
        ([f"shop_item{n}" for n in range(21)], "at most 20"),
        (["shop_get_order", "shop_list", "shop_get_order"], "capability 3 is capability 1 again"),
        (["Shop_get_order"], "capability 1 is not a capability name"),
        (["shop"], "capability 1 is not"),
        (["shop_"], "capability 1 is not"),
        (["_shop_get"], "capability 1 is not"),
        (["s_get_order"], "capability 1 is not"),
        (["1shop_get"], "capability 1 is not"),
        (["shop-get"], "capability 1 is not"),
        (["shop_get order"], "capability 1 is not"),
        (["shop_get", "shop_" + "x" * 44], "capability 2 is not"),
        (["a" * 17 + "_get"], "capability 1 is not"),
        ([7], "capabilities.0"),
        (["shop_get", None], "capabilities.1"),
        ("shop_get_order", "capabilities"),
    ],
)
def test_capabilities_out_of_form_too_many_or_twice_are_refused(names, says):
    with pytest.raises(ValueError, match=re.escape(says)):
        registry.BotConfig(**_bot_config(capabilities=names))
    with pytest.raises(service.Refused, match=re.escape(says)):
        service.check_bot_config(_bot_config(capabilities=names))


def test_a_configuration_stored_with_capabilities_is_read_by_what_a_bot_may_use():
    names = ["shop_search_products", "shop_get_order"]
    _bot_key, stored = service.check_bot_config(_bot_config(capabilities=names))

    assert stored["capabilities"] == names
    assert capabilities.bot_capabilities(stored) == tuple(names)
    assert service.bot_capabilities(stored) == names
    assert capabilities.bot_capabilities(service.check_bot_config(_bot_config())[1]) == ()
    # What was stored before the field lists none, at both readers.
    assert capabilities.bot_capabilities({"id": "retail"}) == ()
    assert service.bot_capabilities({"id": "retail"}) == []
    assert service.bot_capabilities({"capabilities": "shop_x"}) == []
    assert service.bot_capabilities({"capabilities": ["shop_x", 7, "shop_x", "shop_y"]}) == ["shop_x", "shop_y"]
    assert service.bot_capabilities(None) == []


# --- reading per tenant, without a database


@pytest.fixture
def fresh_cache():
    registry.clear_cache()
    yield
    registry.clear_cache()


def test_the_old_lookups_mean_the_industry_demo_tenant(fresh_cache):
    bots = registry.list_bots()
    with patch.object(registry, "read_bots", Mock(return_value=bots)) as read:
        registry.clear_cache()
        assert registry.get_bot("retail") == registry.tenant_bot(SLUG, "retail")

    read.assert_called_once_with(SLUG)


def test_on_production_the_old_lookups_find_nothing_and_read_nothing(fresh_cache):
    with patch.object(settings, "chatbot_env", instance.PRODUCTION):
        with patch.object(registry, "read_bots") as read:
            assert registry.list_bots() == []
            assert registry.get_bot("retail") is None
    read.assert_not_called()


def test_a_tenants_bots_are_read_again_after_five_seconds(fresh_cache):
    clock = SimpleNamespace(now=1000.0)
    bots = registry.list_bots()
    with patch.object(registry, "time", SimpleNamespace(monotonic=lambda: clock.now)):
        with patch.object(registry, "read_bots", Mock(return_value=bots)) as read:
            registry.tenant_bots("acme")
            clock.now += registry.CACHE_SECONDS - 0.1
            registry.tenant_bot("acme", "retail")
            assert read.call_count == 1
            clock.now += 0.1
            registry.tenant_bots("acme")
            assert read.call_count == 2


def test_a_failed_read_is_raised_not_taken_for_no_bots(fresh_cache):
    with patch.object(registry, "read_bots", side_effect=tenancy_db.InstanceError("unreachable")):
        with pytest.raises(tenancy_db.InstanceError):
            registry.get_bot("retail")
        with pytest.raises(tenancy_db.InstanceError):
            registry.list_bots()


# --- the startup check, without a database


def test_the_startup_check_passes_the_seeded_demo_and_an_empty_production():
    check_bots(instance.DEMO)
    check_bots(instance.PRODUCTION)


def test_the_startup_check_names_the_tenant_and_bot_with_an_unknown_tool():
    found = {SLUG: registry.list_bots(), "acme": [_with_tools("erp_serch_sku")]}
    with patch.object(registry, "read_bots", Mock(return_value=found)):
        with pytest.raises(BotsError) as refused:
            check_bots(instance.DEMO)

    assert "'acme'" in str(refused.value)
    assert "'retail'" in str(refused.value)
    assert "erp_serch_sku" in str(refused.value)


def test_the_startup_check_refuses_a_demo_without_its_tenant():
    with patch.object(registry, "read_bots", Mock(return_value={"acme": [_with_tools()]})):
        with pytest.raises(BotsError, match="demo seed"):
            check_bots(instance.DEMO)


def test_the_startup_check_reads_every_tenant_of_the_instance_not_the_cache():
    with patch.object(registry, "read_bots", Mock(return_value={SLUG: registry.list_bots()})) as read:
        check_bots(instance.DEMO)

    read.assert_called_once_with(env=instance.DEMO)


def test_importing_the_app_reads_no_bots():
    with patch.object(registry, "read_bots") as read:
        create_app()
    read.assert_not_called()


# --- against the migrated database


def _file_config(bot_key: str, **overrides) -> str:
    config = json.loads((registry.DATA_DIR / f"{bot_key}.json").read_text(encoding="utf-8"))
    return json.dumps({**config, **overrides})


@pytest.fixture
def database(mysql_url, monkeypatch):
    """An empty database migrated as `env`, which MYSQL_URL names; a raw connection to it."""
    connections = []

    def migrated(env):
        at_head(monkeypatch, mysql_url, env)
        conn = raw(mysql_url)
        connections.append(conn)
        return conn

    with patch.object(settings, "mysql_url", mysql_url):
        yield migrated
    for conn in connections:
        conn.close()


def _tenant(conn, slug, **overrides) -> int:
    return insert(conn, "tenant", tenant_row(slug, **overrides))


def _bot(conn, tenant_id, bot_key, status="active", **config) -> int:
    return insert(conn, "bot", bot_row(tenant_id, bot_key, config=_file_config(bot_key, **config), status=status))


@pytest.mark.integration
def test_a_tenants_active_bots_are_read_from_the_database_by_bot_key(database):
    conn = database(instance.DEMO)
    demo = _tenant(conn, SLUG, kind="demo")
    acme = _tenant(conn, "acme")
    _bot(conn, demo, "saas")
    _bot(conn, demo, "hotel")
    _bot(conn, demo, "retail", status="disabled")
    _bot(conn, acme, "food", persona_prompt="Acme's own")
    conn.commit()

    assert [bot.id for bot in registry.tenant_bots(SLUG)] == ["hotel", "saas"]
    assert registry.tenant_bots(SLUG)[0] == registry.BotConfig(**json.loads(_file_config("hotel")))
    assert registry.tenant_bot(SLUG, "retail") is None
    assert registry.tenant_bot(SLUG, "food") is None
    assert registry.tenant_bot("acme", "food").persona_prompt == "Acme's own"
    assert registry.tenant_bots("nobody") == []
    assert [bot.id for bot in registry.list_bots()] == ["hotel", "saas"]
    assert registry.get_bot("hotel").id == "hotel"
    assert {slug: [bot.id for bot in bots] for slug, bots in registry.all_tenant_bots(instance.DEMO).items()} == {
        "acme": ["food"],
        SLUG: ["hotel", "saas"],
    }


@pytest.mark.integration
def test_a_tenant_without_an_active_bot_is_not_among_every_tenants(database):
    conn = database(instance.DEMO)
    _bot(conn, _tenant(conn, "acme"), "food", status="disabled")
    _tenant(conn, "empty")
    conn.commit()

    assert registry.all_tenant_bots(instance.DEMO) == {}


@pytest.mark.integration
def test_the_bots_tenant_status_does_not_filter_them(database):
    conn = database(instance.DEMO)
    _bot(conn, _tenant(conn, "acme", status="suspended"), "food")
    conn.commit()

    assert [bot.id for bot in registry.tenant_bots("acme")] == ["food"]


@pytest.mark.integration
def test_a_change_is_seen_once_the_cache_has_expired(database):
    conn = database(instance.DEMO)
    bot_id = _bot(conn, _tenant(conn, "acme"), "food")
    conn.commit()
    clock = SimpleNamespace(now=1000.0)

    with patch.object(registry, "time", SimpleNamespace(monotonic=lambda: clock.now)):
        assert registry.tenant_bot("acme", "food") is not None
        with conn.cursor() as cursor:
            cursor.execute("UPDATE bot SET status = 'disabled' WHERE id = %s", (bot_id,))
        conn.commit()

        assert registry.tenant_bot("acme", "food") is not None
        clock.now += registry.CACHE_SECONDS
        assert registry.tenant_bot("acme", "food") is None


# database_check rather than integration: these need the real reader, not a
# database, so they run in the unit job too.


@pytest.mark.database_check
def test_a_database_that_cannot_be_read_is_raised():
    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        with pytest.raises(sa.exc.SQLAlchemyError):
            registry.tenant_bots("acme")
        # A failed read is not remembered as a tenant with no bots.
        assert registry._cache == {}


@pytest.mark.database_check
def test_an_engine_that_cannot_be_built_is_built_again_next_time():
    with patch.object(settings, "mysql_url", ""):
        with pytest.raises(tenancy_db.InstanceError, match="MYSQL_URL"):
            registry.get_bot("retail")
    assert tenancy_db._runtime_engine is None

    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        engine = tenancy_db.runtime_engine()
        assert tenancy_db.runtime_engine() is engine


@pytest.mark.integration
def test_the_app_refuses_to_start_on_a_bot_with_a_tool_it_does_not_have(database):
    conn = database(instance.DEMO)
    demo = _tenant(conn, SLUG, kind="demo")
    _bot(conn, demo, "hotel")
    _bot(conn, demo, "saas", tools=["saas_search_known_issues", "saas_serch_tickets"])
    conn.commit()

    with patch.object(settings, "chatbot_env", instance.DEMO):
        app = create_app()
    with pytest.raises(BotsError) as refused:
        with TestClient(app):
            pass

    assert f"'{SLUG}'" in str(refused.value)
    assert "'saas'" in str(refused.value)
    assert "saas_serch_tickets" in str(refused.value)


@pytest.mark.integration
def test_production_refuses_to_start_on_a_bot_with_a_demo_only_tool(database):
    conn = database(instance.PRODUCTION)
    acme = _tenant(conn, "acme")
    _bot(conn, acme, "hotel", tools=["request_human_help"])
    _bot(conn, acme, "retail")
    conn.commit()
    defaults = {name: Settings.model_fields[name].default for name in instance.DEMO_ONLY_SETTINGS}

    with patch.object(settings, "chatbot_env", instance.PRODUCTION):
        app = create_app()
    with patch.multiple(settings, **defaults):
        with pytest.raises(BotsError) as refused:
            with TestClient(app):
                pass

    assert "'acme'" in str(refused.value)
    assert "'retail'" in str(refused.value)
    assert "erp_search_sku" in str(refused.value)


@pytest.mark.integration
def test_production_starts_with_bots_that_use_only_the_hand_over(database):
    conn = database(instance.PRODUCTION)
    _bot(conn, _tenant(conn, "acme"), "hotel", tools=["request_human_help"])
    conn.commit()
    defaults = {name: Settings.model_fields[name].default for name in instance.DEMO_ONLY_SETTINGS}

    with patch.object(settings, "chatbot_env", instance.PRODUCTION):
        app = create_app()
    with patch.multiple(settings, **defaults):
        with TestClient(app) as http:
            assert http.get("/health").status_code == 200
