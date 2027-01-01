"""A WhatsApp conversation that looks up the catalog and taps its options, against a database (CHAT-TASK-244).

DESIGN_CAPABILITY_PACKS.md 14.3 and 14.4, end to end: the webhook reads what
the sentence may look up, the model's loop is `llm.get_reply` itself, and each
lookup goes through `whatsapp_query` to the business system. Every test here
is marked `integration` and starts from test_whatsapp_query_db.py's world: a
database migrated to head, a tenant with its bot, and a shop whose catalog
pack passed its acceptance, its three roles opened. The business system is
test_webchat_actions_db.py's `Business`, a transport, so nothing goes on the
network; the model is the SDK's endpoint patched, as test_llm.py patches it.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock

from app.bots.registry import BotConfig
from app.config import settings
from app.integrations import service as integrations
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import crm_events, llm
from app.services import whatsapp_query as query
from app.services.user_store import user_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_integrations_capabilities_db import BROWSE_NAME, FIND_NAME, ITEM, _catalog, _lists, _open_role
from tests.test_integrations_service_db import NOW, _enable, _world, keys
from tests.test_llm import _assistant_message
from tests.test_webchat_actions_db import Business

pytestmark = pytest.mark.integration

ITEM_NAME = ITEM["name"]
NUMBER = "60123450245"
NAME = "Siti Aminah"
CONVERSATION = "conv-0244"

CATEGORIES = {"kind": "categories", "uncategorised": 0, "total": 2, "page": 1, "pages": 1, "items": [
    {"ref": "15", "name": {"en": "Personal Care"}, "available_items": 8, "children": []},
    {"ref": "20", "name": {"en": "Household"}, "available_items": 3, "children": []},
]}
COLGATE = {"ref": "301", "name": {"en": "Colgate Total 150g"}, "price": {"amount": "12.90", "currency": "MYR"},
           "tax": "included", "stock": "in", "quantity": 40, "restricted": None, "variants": []}
SENSODYNE = {**COLGATE, "ref": "302", "name": {"en": "Sensodyne 100g"}, "price": {"amount": "15.50", "currency": "MYR"},
             "stock": "low", "quantity": 3}
PRODUCTS = {"kind": "products", "total": 2, "page": 1, "pages": 1, "items": [COLGATE, SENSODYNE], "suggestions": []}

_seq = iter(range(1, 1_000_000))


def _bot(names) -> BotConfig:
    text = {"zh": "Shop", "en": "Shop", "ms": "Shop"}
    return BotConfig(id="web-bot", name=text, menu_title="Shop", description=text, icon="x", disclaimer=text,
                     persona_prompt="You answer for a shop.", capabilities=list(names))


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), \
            patch.object(query, "_clock", return_value=NOW.timestamp()), keys():
        yield


@pytest.fixture
def shop(mysql_url, monkeypatch):
    world = _world(mysql_url, monkeypatch, "demo")
    made = _catalog(world)
    names = [BROWSE_NAME, FIND_NAME, ITEM_NAME]
    for name in names:
        _open_role(world, name)
    _enable(world, made.id)
    _lists(world, *names)
    channel = resolve.ResolvedChannel(
        id=world.channel, phone_number_id="pn-244", status="active", tenant_id=world.tenant, tenant_slug="acuven",
        tenant_status="active", app_id="app-244", business_token="token", app_secret="secret", bot_selection="menu",
    )
    business = Business()
    bot = _bot(names)
    with patch.multiple(settings, business_systems_enabled=True, chatbot_env="demo"), \
            patch.object(query, "_engine", return_value=world.engine), \
            patch.object(query, "_transport_factory", business), \
            patch.object(tenancy_db, "runtime_engine", return_value=world.engine), \
            patch.object(whatsapp_webhook, "get_bot", side_effect={bot.id: bot}.get), \
            patch.object(llm, "get_tools", return_value=[]):
        yield SimpleNamespace(world=world, channel=channel, business=business, bot=bot)
    world.engine.dispose()


def _asks(name: str, input: dict):
    block = BetaToolUseBlock(type="tool_use", id=f"tu_{next(_seq)}", name=name, input=input)
    return _assistant_message([block], "tool_use")


def _says(text: str):
    return _assistant_message([BetaTextBlock(type="text", text=text)], "end_turn")


def _message(kind: str, block: dict) -> dict:
    return {"id": f"wamid.catalog.db.{next(_seq)}", "from": NUMBER, "type": kind, kind: block}


def _tap(row_id: str, title: str) -> dict:
    return _message("interactive", {"type": "list_reply", "list_reply": {"id": row_id, "title": title}})


def _turn(shop, message: dict, model_turns: list, *answers) -> list[dict]:
    """One message from the customer, the model answering `model_turns`, the business system `answers`."""
    shop.business.answers.extend({"status": "ok", "data": data} for data in answers)
    with resolve.serving(shop.channel), \
            patch.object(llm._client.beta.messages, "parse", side_effect=model_turns):
        return dispatch_message(message)


def _rows(sent: list[dict]) -> list[list[str]]:
    return [[row["id"] for section in payload["interactive"]["action"]["sections"] for row in section["rows"]]
            for payload in sent if payload.get("type") == "interactive" and payload["interactive"]["type"] == "list"]


def test_what_is_sold_a_category_tapped_and_a_product_tapped(shop):
    with resolve.serving(shop.channel):
        profile = user_store.get_or_create(NUMBER)
        profile.bot_id, profile.conversation_id, profile.language = shop.bot.id, CONVERSATION, "en"
        profile.display_name = profile.username = NAME
        user_store.save(profile)

    asked = _turn(shop, _message("text", {"body": "What do you sell?"}),
                  [_asks(BROWSE_NAME, {}), _says("We have personal care and household goods.")], CATEGORIES)
    assert crm_events.outbound_body(asked[0]) == "We have personal care and household goods."
    assert _rows(asked) == [["catalog:category:15", "catalog:category:20"]] and len(asked) == 2

    category = _turn(shop, _tap("catalog:category:15", "Personal Care"),
                     [_asks(BROWSE_NAME, {"category": "15"}), _says("Two toothpastes.")], PRODUCTS)
    assert crm_events.outbound_body(category[0]) == "Two toothpastes."
    assert _rows(category) == [["catalog:item:301", "catalog:item:302"]] and len(category) == 2

    product = _turn(shop, _tap("catalog:item:301", "Colgate Total 150g"),
                    [_asks(ITEM_NAME, {"item": "301"}), _says("RM 12.90, 40 in stock. Shall I keep one?")], COLGATE)
    assert [crm_events.outbound_body(payload) for payload in product] == ["RM 12.90, 40 in stock. Shall I keep one?"]

    with resolve.serving(shop.channel):
        on_file = user_store.get(NUMBER)
    theirs = [said.content for said in on_file.history if said.role == "user"]
    assert theirs == [
        "What do you sell?",
        "Show me the products in the category Personal Care (ref 15).",
        "Tell me about the product Colgate Total 150g (ref 301).",
    ]
    assert on_file.language == "en"

    bodies = shop.business.bodies("invoke")
    assert [body["input"] for body in bodies] == [{}, {"category": "15"}, {"item": "301"}]
    for body, request in zip(bodies, shop.business.requests):
        assert (body["risk"], body["customer"]) == ("read", None)
        assert body["conversation"] == {"id": CONVERSATION, "channel": "whatsapp", "locale": "en"}
        raw = request.content.decode("utf-8") + str(request.headers) + str(request.url)
        assert NUMBER not in raw and NAME not in raw
    assert len(shop.business.requests) == 3
    assert NUMBER not in json.dumps(bodies)
