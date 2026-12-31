"""A web chat visitor's sentences on the migrated database (CHAT-TASK-167).

DESIGN_WEB_CHAT.md section 8, example 3: the first question files the
greeting, the question and the answer; the next one two rows more. The channel
and its bot are rows of the database, found as the interface will find them;
the record and the limits are in memory, and the model's client is the only
thing replaced.

The last test (CHAT-TASK-216, DESIGN_INTEGRATION.md 11 examples 3 and 5) has
the switch on and a shop connected as test_webchat_query_db.py's is, with an
order lookup and a refund opened and listed by the bot; the business system is
test_webchat_actions_db.py's `Business`, until when a member's conversation is
theirs test_webchat_identity.py's stand-in Redis, and the audit log the
database's own.
"""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pymysql
import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaToolUseBlock, BetaUsage

from app.bots import registry as bots_registry
from app.config import settings
from app.integrations import service as integrations
from app.routers.chat import GREETING_SUFFIX
from app.services import audit, llm
from app.services import webchat_action_text as text
from app.services import webchat_actions as flow
from app.services import webchat_identity as identity
from app.services import webchat_limits as wl
from app.services import webchat_loop as loop
from app.services import webchat_query as query
from app.services import webchat_turn as turn
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_integrations_capabilities_db import ORDERS, ORDERS_NAME, REFUND, REFUND_NAME, _lists, _ready
from tests.test_integrations_service_db import NOW, SLUG, _world, keys
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_tenancy_web_channels import SITE_KEY, web_row
from tests.test_webchat_actions_db import Business
from tests.test_webchat_identity import FakeRedis as IdentityRedis

pytestmark = pytest.mark.integration

SOURCE = "198.51.100.7"
DISCLAIMER = {
    "zh": "我是 AI 助手，回答可能有误。",
    "en": "I am an AI assistant and may get things wrong.",
    "ms": "Saya pembantu AI dan mungkin tersilap.",
}
CONFIG = {
    "id": "support",
    "name": {"zh": "客服", "en": "Support", "ms": "Sokongan"},
    "menu_title": "Support 客服",
    "description": {"zh": "客服", "en": "Support", "ms": "Sokongan"},
    "icon": "chat",
    "disclaimer": DISCLAIMER,
    "persona_prompt": "You answer visitors from the company's own material.",
}


def _message(text: str) -> BetaMessage:
    return BetaMessage(
        id="msg_webchat_db",
        model="claude-sonnet-5",
        role="assistant",
        type="message",
        stop_reason="end_turn",
        content=[BetaTextBlock(type="text", text=text)],
        usage=BetaUsage(input_tokens=1, output_tokens=1),
    )


def _seed(url, table, values) -> int:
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


@pytest.fixture
def world(mysql_url, monkeypatch):
    """An active web chat channel and its bot in the database; the record and limits in memory."""
    at_head(monkeypatch, mysql_url, "demo")
    tenant = _seed(mysql_url, "tenant", tenant_row("acuven"))
    bot = _seed(mysql_url, "bot", bot_row(tenant, "support", config=json.dumps(CONFIG)))
    channel_id = _seed(mysql_url, "channel", web_row(tenant, bot, status="active"))
    store = UserStore("")
    limits = wl.WebchatLimits()
    limits._url = ""
    tenancy_db.drop_runtime_engine()
    resolve.clear_cache()
    bots_registry.clear_cache()
    try:
        with patch.object(settings, "mysql_url", mysql_url), \
                patch.object(audit, "audit_store", AuditStore(mysql_url)), \
                patch.object(visitor, "user_store", store), patch.object(turn, "user_store", store), \
                patch.object(turn, "webchat_limits", limits), \
                patch.object(llm._web_client.messages, "create") as model:
            channel = resolve.find_web_channel(SITE_KEY)
            yield SimpleNamespace(url=mysql_url, tenant=tenant, channel_id=channel_id, channel=channel, model=model)
    finally:
        audit.forget_arrival()
        tenancy_db.drop_runtime_engine()
        resolve.clear_cache()
        bots_registry.clear_cache()


def _filed(url) -> list[dict]:
    return _rows(
        url,
        "SELECT conversation_id, key_id, channel, bot_id, role, content, tenant_id, channel_id, customer_ref"
        " FROM chat_messages ORDER BY id",
    )


def test_the_first_sentence_is_three_rows_and_the_second_two_more_with_no_conversation_row(world):
    assert world.channel is not None and world.channel.id == world.channel_id
    opened = turn.open_conversation(world.channel, SOURCE, "en")
    assert opened.outcome == turn.OK
    visitor_id = visitor.visitor_id(opened.credential)
    world.model.return_value = _message("Yes, we build ERP systems.")

    first = turn.send(world.channel, opened.credential, SOURCE, "m-1", "Do you do ERP?")

    assert first == turn.Sent(turn.OK, "Yes, we build ERP systems.", False)
    rows = _filed(world.url)
    greeting = f"{DISCLAIMER['en']}\n\n{GREETING_SUFFIX['en']}"
    assert [(row["role"], row["content"]) for row in rows] == [
        ("assistant", greeting), ("user", "Do you do ERP?"), ("assistant", "Yes, we build ERP systems."),
    ]
    for row in rows:
        assert row["channel"] == "webchat"
        assert (row["tenant_id"], row["channel_id"]) == (world.tenant, world.channel_id)
        assert row["key_id"] == row["customer_ref"] == visitor_id
        assert row["bot_id"] == "support"
    assert len({row["conversation_id"] for row in rows}) == 1

    world.model.return_value = _message("Prices depend on the modules you need.")
    second = turn.send(world.channel, opened.credential, SOURCE, "m-2", "How much is it?")

    assert second.outcome == turn.OK
    rows = _filed(world.url)
    assert [(row["role"], row["content"]) for row in rows[3:]] == [
        ("user", "How much is it?"), ("assistant", "Prices depend on the modules you need."),
    ]
    assert len(rows) == 5
    assert _rows(world.url, "SELECT * FROM customer_conversation") == []
    usage = _rows(world.url, "SELECT tenant_id, channel_id, customer_ref FROM model_usage ORDER BY id")
    assert usage == [{"tenant_id": world.tenant, "channel_id": world.channel_id, "customer_ref": visitor_id}] * 2


def test_the_same_sentence_again_files_nothing_more(world):
    opened = turn.open_conversation(world.channel, SOURCE, "en")
    world.model.return_value = _message("Yes, we build ERP systems.")
    first = turn.send(world.channel, opened.credential, SOURCE, "m-1", "Do you do ERP?")

    again = turn.send(world.channel, opened.credential, SOURCE, "m-1", "Do you do ERP?")

    assert again == first
    assert len(_filed(world.url)) == 3
    assert world.model.call_count == 1


def test_a_disabled_bot_is_a_channel_not_available_and_files_nothing(world):
    opened = turn.open_conversation(world.channel, SOURCE, "en")
    conn = raw(world.url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("UPDATE bot SET status = 'disabled'")
    finally:
        conn.close()
    bots_registry.clear_cache()

    sent = turn.send(world.channel, opened.credential, SOURCE, "m-1", "Do you do ERP?")

    assert sent == turn.Sent(turn.NOT_AVAILABLE)
    assert _filed(world.url) == []
    world.model.assert_not_called()


# --- a member asks about an order, then for a refund (CHAT-TASK-216)

UNIX = NOW.timestamp()
MEMBER = "member-green-tree"
ADDRESS = "Jalan Ampang 7"
ORDER = {"status": "ok", "data": {"order": "A100", "status": "shipped", "address": ADDRESS}}
SUMMARY = "Refund 1 Blue T-shirt (M), RM 59.00"
READY = {"status": "ready", "summary": SUMMARY, "preview_token": "preview-token-apple"}
SHIPPED = "Your order A100 has shipped."


def _asks(call_id: str, name: str, input: dict) -> BetaMessage:
    return BetaMessage(
        id=f"msg_{call_id}", model="claude-sonnet-5", role="assistant", type="message", stop_reason="tool_use",
        content=[BetaToolUseBlock(type="tool_use", id=call_id, name=name, input=input)],
        usage=BetaUsage(input_tokens=1, output_tokens=1),
    )


@pytest.fixture
def shop(mysql_url, monkeypatch):
    """The switch on, a shop whose order lookup and refund the bot lists, and a member's conversation open."""
    world = _world(mysql_url, monkeypatch, "demo")
    store = UserStore("")
    limits = wl.WebchatLimits()
    limits._url = ""
    member_redis = IdentityRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: member_redis)
    business = Business()
    channel = resolve.ResolvedChannel(
        id=world.channel, phone_number_id="", status="active", tenant_id=world.tenant, tenant_slug=SLUG,
        tenant_status="active", app_id="", business_token="", app_secret="", bot_selection="single",
        bot_key="web-bot", kind=resolve.WEBCHAT, site_key=SITE_KEY,
    )
    tenancy_db.drop_runtime_engine()
    resolve.clear_cache()
    bots_registry.clear_cache()
    try:
        with patch.multiple(settings, mysql_url=world.url, redis_url="redis://stand-in:6379/16", chatbot_env="demo",
                            business_systems_enabled=True), \
                keys(), patch.object(integrations, "_now", return_value=NOW), \
                patch.object(flow, "_clock", return_value=UNIX), patch.object(query, "_clock", return_value=UNIX), \
                patch.object(loop, "_wall", return_value=UNIX), patch.object(turn, "_wall", return_value=UNIX), \
                patch.object(query, "_transport_factory", business), patch.object(flow, "_transport_factory", business), \
                patch.object(audit, "audit_store", AuditStore(world.url)), \
                patch.object(visitor, "user_store", store), patch.object(turn, "user_store", store), \
                patch.object(query, "user_store", store), patch.object(flow, "user_store", store), \
                patch.object(turn, "webchat_limits", limits), \
                patch.object(llm._web_client.messages, "create") as model:
            _ready(world, ORDERS, REFUND)
            _lists(world, config={**CONFIG, "id": "web-bot", "capabilities": [ORDERS_NAME, REFUND_NAME]})
            bots_registry.clear_cache()
            with resolve.serving(channel):
                credential = visitor.start(language="en", bot_id="web-bot", member=MEMBER)
            member_redis.values[identity.valid_key(channel.id, visitor.visitor_id(credential))] = json.dumps(
                {"exp": int(UNIX) + 300, "verified_at": UNIX - 10}
            )
            yield SimpleNamespace(world=world, channel=channel, credential=credential, business=business,
                                  model=model, store=store)
    finally:
        identity.reset()
        audit.forget_arrival()
        tenancy_db.drop_runtime_engine()
        resolve.clear_cache()
        bots_registry.clear_cache()
        world.engine.dispose()


def test_a_member_asks_about_their_order_then_for_a_refund_and_gets_one_card(shop):
    shop.model.side_effect = [_asks("toolu_1", ORDERS_NAME, {}), _message(SHIPPED)]
    shop.business.answers.append(ORDER)

    first = turn.send(shop.channel, shop.credential, SOURCE, "m-1", "Where is my order?")

    assert first == turn.Sent(turn.OK, SHIPPED, False, action=None, held=False)
    [invoked] = shop.business.bodies("invoke")
    assert (invoked["risk"], invoked["customer"]["subject"]) == ("read", MEMBER)
    rows = _filed(shop.world.url)
    assert [(row["role"], row["content"]) for row in rows][1:] == [
        ("user", "Where is my order?"), ("assistant", SHIPPED),
    ]
    # What the business system answered is in no row of the tools' calls: its size alone.
    [call] = _rows(shop.world.url, "SELECT * FROM tool_calls")
    assert call["tool"] == ORDERS_NAME
    assert list(json.loads(call["output"])) == ["bytes"]
    for hidden in (ADDRESS, "shipped", MEMBER):
        assert hidden not in json.dumps(call, default=str)

    shop.model.side_effect = [_asks("toolu_2", REFUND_NAME, {"order_number": "A100"})]
    shop.business.answers.append(READY)

    second = turn.send(shop.channel, shop.credential, SOURCE, "m-2", "Please refund it")

    card = second.action
    assert (second.outcome, second.reply, second.held) == (turn.OK, text.ask("en", more=False), False)
    assert (card.status, card.summary, card.expires_in, card.member) == ("draft", SUMMARY, 600, True)
    assert shop.model.call_count == 3
    [action] = _rows(shop.world.url, "SELECT * FROM business_action")
    with resolve.serving(shop.channel):
        profile = visitor.find(shop.credential)
    assert (action["invocation_id"], action["status"], action["subject"], action["conversation_id"]) == (
        card.invocation_id, "draft", MEMBER, profile.conversation_id
    )
    assert (profile.web_last.action, profile.web_last.held) == (card.invocation_id, False)
    assert _filed(shop.world.url)[-1]["content"] == second.reply

    requests = len(shop.business.requests)
    again = turn.send(shop.channel, shop.credential, SOURCE, "m-2", "Please refund it")

    assert again == second
    assert (shop.model.call_count, len(shop.business.requests)) == (3, requests)
