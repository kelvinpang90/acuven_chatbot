"""The console's history on the migrated database, with the website's window in it (CHAT-TASK-183).

DESIGN_INTEGRATION.md K-3 and 15.5: a WhatsApp demo, the operator's own chat
page and the window on a tenant's website, the window's the newest. The first
two are listed, opened and summarised; the third is in none of the four, and a
page of two holds the two others -- which only a filter in the SQL gives.
"""
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.routers import console
from app.services import audit
from app.services.audit import AuditStore, Turn
from tests.test_migrations import at_head

pytestmark = pytest.mark.integration

AT = 1789000000.0
WHATSAPP_KEY = "60173948123"
WEB_KEY = "60168623902"
WEBCHAT_KEY = "60123456789"


@pytest.fixture
def log(mysql_url, monkeypatch):
    """Three conversations on file, oldest first: WhatsApp, the operator's page, the website's window."""
    at_head(monkeypatch, mysql_url, "demo")
    store = AuditStore(mysql_url)
    ids = {}
    for n, (channel, key_id) in enumerate(
        [(audit.WHATSAPP, WHATSAPP_KEY), (audit.WEB, WEB_KEY), (audit.WEBCHAT, WEBCHAT_KEY)]
    ):
        turn = Turn(conversation_id=audit.new_conversation_id(), key_id=key_id, channel=channel, bot_id="retail")
        store.record_message(turn=turn, role="user", content="ada stock?", at=AT + 10 * n)
        store.record_message(turn=turn, role="assistant", content="Ada.", at=AT + 10 * n + 1)
        ids[channel] = turn.conversation_id
    with patch.object(console, "audit_store", store), patch.object(console, "_known_names", lambda keys: {}):
        yield ids


def _missing(call) -> tuple[int, str]:
    with pytest.raises(HTTPException) as refused:
        call()
    return refused.value.status_code, refused.value.detail


def test_the_list_pages_over_the_two_others(log):
    first = console.list_conversations(key=None, bot_id=None, limit=2, offset=0)
    second = console.list_conversations(key=None, bot_id=None, limit=2, offset=2)

    assert [c.channel for c in first.conversations] == [audit.WEB, audit.WHATSAPP]
    assert [c.messages for c in first.conversations] == [2, 2]
    assert second.conversations == []
    assert console.list_conversations(key=WEBCHAT_KEY, bot_id="retail", limit=50, offset=0).conversations == []
    assert len(console.list_conversations(key=WEB_KEY, bot_id="retail", limit=50, offset=0).conversations) == 1


def test_the_customers_page_over_the_two_others(log):
    first = console.list_customers(key=None, limit=2, offset=0)

    assert [c.key_id for c in first.customers] == [WEB_KEY, WHATSAPP_KEY]
    assert console.list_customers(key=None, limit=2, offset=2).customers == []
    assert console.list_customers(key=WEBCHAT_KEY, limit=50, offset=0).customers == []


def test_the_window_opens_as_nothing_and_the_others_open(log):
    assert console.read_conversation(log[audit.WHATSAPP]).channel == audit.WHATSAPP
    assert console.read_conversation(log[audit.WEB]).channel == audit.WEB
    assert _missing(lambda: console.read_conversation(log[audit.WEBCHAT])) == _missing(
        lambda: console.read_conversation(audit.new_conversation_id())
    )


def test_the_summary_picks_the_newest_of_the_two_others(log):
    assert console._conversation_to_close(None) == (WEB_KEY, log[audit.WEB])
    assert console._conversation_to_close(WHATSAPP_KEY) == (WHATSAPP_KEY, log[audit.WHATSAPP])
    assert _missing(lambda: console._conversation_to_close(WEBCHAT_KEY)) == (404, "No conversation to summarise")
