"""A web chat visitor's sentences on the migrated database (CHAT-TASK-167).

DESIGN_WEB_CHAT.md section 8, example 3: the first question files the
greeting, the question and the answer; the next one two rows more. The channel
and its bot are rows of the database, found as the interface will find them;
the record and the limits are in memory, and the model's client is the only
thing replaced.
"""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pymysql
import pytest
from anthropic.types.beta import BetaMessage, BetaTextBlock, BetaUsage

from app.bots import registry as bots_registry
from app.config import settings
from app.routers.chat import GREETING_SUFFIX
from app.services import audit, llm
from app.services import webchat_limits as wl
from app.services import webchat_turn as turn
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_tenancy_web_channels import SITE_KEY, web_row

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
