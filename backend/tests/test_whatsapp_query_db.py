"""What a WhatsApp sentence may look up, and one lookup, against a database (CHAT-TASK-241).

DESIGN_CAPABILITY_PACKS.md 14.1. Every test here is marked `integration` and
starts from test_integrations_capabilities_db.py's world: a database migrated
to head as the demo instance, a tenant with its channel and bot, and a shop
whose catalog pack passed its acceptance, its three roles opened beside a
search with no role. The business system is test_webchat_actions_db.py's
`Business`, a transport the contract's client sends through, so nothing goes
on the network.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.bots.registry import BotConfig
from app.config import settings
from app.integrations import service as integrations
from app.services import whatsapp_query as query
from app.services.user_store import UserProfile
from app.tenancy import resolve
from tests.test_integrations_capabilities_db import (
    BROWSE_NAME,
    FIND_NAME,
    ITEM,
    SEARCH,
    SEARCH_NAME,
    _catalog,
    _close,
    _lists,
    _open,
    _open_role,
)
from tests.test_integrations_service_db import NOW, _enable, _world, keys
from tests.test_webchat_actions_db import Business

pytestmark = pytest.mark.integration

ITEM_NAME = ITEM["name"]
NUMBER = "60123456789"
NAME = "Siti Aminah"
CATEGORIES = {"kind": "categories", "uncategorised": 0, "total": 1, "page": 1, "pages": 1, "items": [
    {"ref": "15", "name": {"en": "Personal Care", "zh": "个人护理"}, "available_items": 8, "children": [
        {"ref": "16", "name": {"en": "Oral Care"}, "available_items": 8},
    ]},
]}
PRODUCT = {"ref": "301", "name": {"en": "Colgate Total 150g"}, "price": {"amount": "12.90", "currency": "MYR"},
           "tax": "included", "stock": "in", "quantity": 40, "restricted": None, "variants": []}


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), \
            patch.object(query, "_clock", return_value=NOW.timestamp()), keys():
        yield


@pytest.fixture
def window(mysql_url, monkeypatch):
    world = _world(mysql_url, monkeypatch, "demo")
    shop = _catalog(world, SEARCH)
    for name in (BROWSE_NAME, FIND_NAME, ITEM_NAME):
        _open_role(world, name)
    _open(world, SEARCH_NAME)
    _enable(world, shop.id)
    names = [BROWSE_NAME, SEARCH_NAME, FIND_NAME, ITEM_NAME]
    _lists(world, *names)
    channel = resolve.ResolvedChannel(
        id=world.channel, phone_number_id="pn-1", status="active", tenant_id=world.tenant, tenant_slug="acuven",
        tenant_status="active", app_id="app-1", business_token="token", app_secret="secret", bot_selection="menu",
    )
    business = Business()
    with patch.multiple(settings, business_systems_enabled=True, chatbot_env="demo"), \
            patch.object(query, "_engine", return_value=world.engine), \
            patch.object(query, "_transport_factory", business):
        yield SimpleNamespace(world=world, shop=shop, channel=channel, business=business,
                              bot=BotConfig.model_construct(id="web-bot", capabilities=names))
    world.engine.dispose()


def _offer(window) -> query.Offer:
    profile = UserProfile(key_id="wa-key-1", phone=NUMBER, display_name=NAME, username=NAME,
                          conversation_id="conv-0001", language="en")
    return query.offer(window.channel, window.bot, profile)


def _look(window, offered, name, input, *answers) -> query.Looked:
    window.business.answers.extend(answers)
    return query.look_up(offered, name, input)


def test_a_category_and_a_product_are_looked_up_on_whatsapp_with_no_customer(window, caplog):
    offered = _offer(window)
    assert ([tool.name for tool in offered.tools], offered.unreadable) == ([BROWSE_NAME, FIND_NAME, ITEM_NAME], False)

    with caplog.at_level(logging.DEBUG):
        categories = _look(window, offered, BROWSE_NAME, {}, {"status": "ok", "data": CATEGORIES})
        product = _look(window, offered, ITEM_NAME, {"item": "301"}, {"status": "ok", "data": PRODUCT})

    assert json.loads(categories.text)["data"]["items"][0]["children"][0]["ref"] == "16"
    assert (categories.role, categories.kept, categories.sent) == ("catalog.browse", categories.text, True)
    assert json.loads(product.text) == {"ok": True, "data": PRODUCT}
    assert (product.role, product.data, product.could_not_check) == ("catalog.item", PRODUCT, False)
    assert (offered.sent, offered.bytes) == (2, len(categories.text.encode()) + len(product.text.encode()))

    bodies = window.business.bodies("invoke")
    assert [body["input"] for body in bodies] == [{}, {"item": "301"}]
    for body, request in zip(bodies, window.business.requests):
        assert (body["risk"], body["customer"]) == ("read", None)
        assert body["conversation"] == {"id": "conv-0001", "channel": "whatsapp", "locale": "en"}
        raw = request.content.decode("utf-8") + str(request.headers)
        assert NUMBER not in raw and NAME not in raw
    for hidden in ("Personal Care", "Colgate"):
        assert hidden not in caplog.text


def test_a_capability_closed_after_the_sentence_began_sends_nothing(window):
    offered = _offer(window)
    _close(window.world, FIND_NAME)

    looked = _look(window, offered, FIND_NAME, {"query": "colgate"})

    assert (looked.text, looked.could_not_check, looked.sent) == (query.said(query.UNAVAILABLE), True, False)
    assert window.business.requests == [] and offered.sent == 0
