"""The web chat, the console, the automatic demo and the demo data run on the industry demo channel (CHAT-TASK-015).

None of them has a turn channel of its own, and since this task the customer
stores give none outside a turn. So each enters a turn on the industry demo
channel itself -- once a request, or once a run -- and without it the web chat
and the console's writes are a 503 with nothing read or written, the record
lists show no names, and the automatic demo and the seed do nothing.

Every call here is made under `resolve.serving(None)`: the turn conftest.py
gives every unit test would otherwise hide an entry that forgot to enter one.
The industry demo channel is DEMO, not the demo number's, and a customer a
test needs is filed on DEMO first. Every credential is a short example value.
"""
import dataclasses
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.console import autoplay, events
from app.main import app
from app.routers import console
from app.services import audit, crm_client, erp_client, handover, llm, whatsapp
from app.services.user_store import identity, user_store
from app.tasks import seed_console, seed_crm, seed_documents
from app.tenancy import resolve
from app.tools import registry as tool_registry

client = TestClient(app)

CONSOLE_TOKEN = "console-token-for-tests"
HEADERS = {"X-Console-Token": CONSOLE_TOKEN}
PHONE = "60123450015"
OTHER_PHONE = "60123450016"


def _channel(channel_id: int) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id=f"30000000{channel_id}",
        status="active",
        tenant_id=channel_id,
        tenant_slug=f"tenant-{channel_id}",
        tenant_status="active",
        app_id=f"10000000{channel_id}",
        business_token=f"demo-token-{channel_id}",
        app_secret=f"demo-secret-{channel_id}",
        handover="phone_app",
    )


# The industry demo channel, and one that is not it.
DEMO = _channel(66)
OTHER = _channel(67)

NO_DEMO = "the tenant 'demo' has no active WhatsApp channel, or is not active"


@pytest.fixture(autouse=True)
def console_token():
    with patch.object(settings, "console_token", CONSOLE_TOKEN):
        yield


@pytest.fixture
def demo():
    """DEMO as the industry demo channel; `resolve.demo_channel`, counted, as `found`."""
    with patch.object(resolve, "read_demo_channel", Mock(return_value=DEMO)), \
            patch.object(resolve, "demo_channel", wraps=resolve.demo_channel) as found:
        yield found


@pytest.fixture
def no_demo():
    """No industry demo channel; `resolve.demo_channel`, counted, as `found`."""
    with patch.object(resolve, "read_demo_channel", Mock(side_effect=resolve.ChannelUnavailable(NO_DEMO))), \
            patch.object(resolve, "demo_channel", wraps=resolve.demo_channel) as found:
        yield found


def _accepted(url, **kwargs):
    return httpx.Response(200, json={"messages": [{"id": "wamid.SENT15"}]}, request=httpx.Request("POST", url))


def _meta():
    return patch.object(whatsapp.httpx, "post", side_effect=_accepted)


def _file_on(channel, phone=PHONE, name=None, bot_id=None):
    with resolve.serving(channel):
        profile = user_store.get_or_create(phone)
        profile.display_name = name
        profile.bot_id = bot_id
        user_store.save(profile)


def _on(channel, phone=PHONE):
    with resolve.serving(channel):
        return user_store.get(phone)


def _hold(channel, phone=PHONE):
    _file_on(channel, phone)
    with resolve.serving(channel):
        handover.begin(user_store.get(phone), reason="taken over in the test")


def _held_on(channel, phone=PHONE):
    """Whether a person has the customer's conversation on `channel`, where its row is (CHAT-TASK-032)."""
    with resolve.serving(channel):
        return handover.active(user_store.get(phone))


# --- the web chat


def _identify():
    return client.post("/api/chat/identify", json={"phone": PHONE}, headers=HEADERS)


def _select(key=PHONE, bot_id="retail"):
    return client.post(f"/api/chat/{key}/select", json={"bot_id": bot_id}, headers=HEADERS)


def _message(key=PHONE):
    return client.post(f"/api/chat/{key}/message", json={"message": "Any earbuds?"}, headers=HEADERS)


def _reset(key=PHONE):
    return client.post(f"/api/chat/{key}/reset", headers=HEADERS)


CHAT = {"identify": _identify, "select": _select, "message": _message, "reset": _reset}


def test_the_web_chat_files_its_customer_on_the_industry_demo_channel(demo):
    with resolve.serving(None), patch.object(llm, "get_reply", return_value="We have three."):
        assert _identify().json()["key"] == PHONE
        assert _select().status_code == 200
        assert _message().json()["reply"] == "We have three."
        assert resolve.turn_channel() is None

    filed = _on(DEMO)
    assert filed.bot_id == "retail"
    assert [m.content for m in filed.history] == ["Any earbuds?", "We have three."]
    assert _on(OTHER) is None


def test_identify_finds_the_conversation_on_the_industry_demo_channel(demo):
    _file_on(DEMO, bot_id="retail")
    with resolve.serving(None):
        response = _identify()

    assert response.status_code == 200
    assert response.json()["bot"]["id"] == "retail"


def test_reset_starts_the_customer_over_on_the_industry_demo_channel(demo):
    _file_on(DEMO, bot_id="retail")
    _file_on(OTHER, bot_id="retail")
    with resolve.serving(None):
        assert _reset().status_code == 200

    assert _on(DEMO).bot_id is None
    assert _on(OTHER).bot_id == "retail"


@pytest.mark.parametrize("call", list(CHAT.values()), ids=list(CHAT))
def test_each_chat_call_looks_for_the_channel_once(demo, call):
    _file_on(DEMO, bot_id="retail")
    with resolve.serving(None), patch.object(llm, "get_reply", return_value="ok"):
        assert call().status_code == 200

    assert demo.call_count == 1


@pytest.mark.parametrize("call", list(CHAT.values()), ids=list(CHAT))
def test_without_the_industry_demo_channel_the_web_chat_is_a_503_and_reads_no_record(no_demo, call):
    with resolve.serving(None), \
            patch.object(user_store, "get") as read, \
            patch.object(user_store, "get_or_create") as made, \
            patch.object(user_store, "save") as saved, \
            patch.object(llm, "get_reply") as model:
        response = call()

    assert response.status_code == 503
    assert NO_DEMO in response.json()["detail"]
    for untouched in (read, made, saved, model):
        untouched.assert_not_called()


def test_an_unusable_number_is_a_400_before_the_channel_is_looked_for(no_demo):
    with resolve.serving(None):
        assert client.post("/api/chat/identify", json={"phone": "7"}, headers=HEADERS).status_code == 400
        for call in (_select, _message, _reset):
            assert call(key="not a number").status_code == 400

    no_demo.assert_not_called()


def test_a_bot_that_does_not_exist_is_a_404_before_the_channel_is_looked_for(no_demo):
    with resolve.serving(None):
        assert _select(bot_id="no-such-bot").status_code == 404

    no_demo.assert_not_called()


def test_the_list_of_demos_needs_no_channel(no_demo):
    with resolve.serving(None):
        assert client.get("/api/bots").status_code == 200
        assert client.get("/api/bots/retail").status_code == 200

    no_demo.assert_not_called()


# --- the console's record lists: names from the industry demo channel, or none


def _when(minute):
    return datetime(2026, 9, 8, 13, minute)


def _audit_log(sql, params=()):
    """The audit log of two customers' conversations, answered by the query's shape."""
    if "GROUP BY m.conversation_id" in sql:
        return [
            {
                "conversation_id": f"c-{n}",
                "key_id": key,
                "channel": audit.WEB,
                "bot_id": "retail",
                "messages": 2,
                "started_at": _when(n),
                "last_at": _when(n + 1),
            }
            for n, key in ((1, PHONE), (2, OTHER_PHONE))
        ]
    if "GROUP BY m.key_id" in sql:
        return [
            {
                "key_id": key,
                "conversations": 1,
                "messages": 2,
                "last_at": _when(n),
                "bots": "retail",
                "channels": audit.WEB,
            }
            for n, key in ((1, PHONE), (2, OTHER_PHONE))
        ]
    if sql.startswith("SELECT id, key_id, channel"):
        return [
            {
                "id": 1,
                "key_id": PHONE,
                "channel": audit.WEB,
                "bot_id": "retail",
                "role": "user",
                "content": "Any earbuds?",
                "source": audit.TEXT,
                "created_at": _when(1),
            }
        ]
    if sql.startswith("SELECT key_id, conversation_id FROM chat_messages"):
        return [{"key_id": PHONE, "conversation_id": "c-1"}]
    return []


@pytest.fixture
def audit_log():
    with patch.object(console.audit_store, "query", side_effect=_audit_log):
        yield


def _conversations():
    return [row["display_name"] for row in client.get("/console/history", headers=HEADERS).json()["conversations"]]


def _customers():
    return [row["display_name"] for row in client.get("/console/history/customers", headers=HEADERS).json()["customers"]]


def _conversation():
    return [client.get("/console/history/c-1", headers=HEADERS).json()["display_name"]]


LISTS = {"conversations": _conversations, "customers": _customers, "conversation": _conversation}


def _named():
    _file_on(DEMO, PHONE, name="Tan")
    _file_on(DEMO, OTHER_PHONE, name="Lee")
    _file_on(OTHER, PHONE, name="Tan elsewhere")


@pytest.mark.parametrize("names", list(LISTS.values()), ids=list(LISTS))
def test_the_record_lists_name_the_industry_demo_channels_customers_looking_once(audit_log, demo, names):
    _named()
    with resolve.serving(None):
        shown = names()

    assert shown == (["Tan"] if names is _conversation else ["Tan", "Lee"])
    assert demo.call_count == 1


@pytest.mark.parametrize("names", list(LISTS.values()), ids=list(LISTS))
def test_without_the_industry_demo_channel_the_record_lists_still_answer_with_no_names(
    audit_log, no_demo, names, caplog
):
    _named()
    with resolve.serving(None):
        shown = names()

    assert shown and all(name is None for name in shown)
    assert no_demo.call_count == 1
    assert "industry demo channel" in caplog.text


@pytest.mark.parametrize("path", ["/console/history", "/console/history/customers", "/console/history/c-1"])
def test_without_the_industry_demo_channel_the_record_lists_are_200(audit_log, no_demo, path):
    with resolve.serving(None):
        assert client.get(path, headers=HEADERS).status_code == 200


# --- the console's writes, and the handover list


@pytest.fixture
def summary_ready():
    with patch.object(console.summary, "tally", return_value=SimpleNamespace(minutes=3, counted=2)), \
            patch.object(console.summary, "compose", return_value="Thanks for trying the demo."):
        yield


def _handovers():
    return client.get("/console/handover", headers=HEADERS)


def _switch(active=False):
    return client.post("/console/handover", json={"key_id": PHONE, "active": active}, headers=HEADERS)


def _reply():
    return client.post("/console/reply", json={"key_id": PHONE, "text": "A person here."}, headers=HEADERS)


def _summary():
    return client.post("/console/demo-summary", json={"key_id": PHONE}, headers=HEADERS)


WRITES = {"handover list": _handovers, "handover switch": _switch, "reply": _reply, "demo summary": _summary}


def test_the_handover_list_is_the_industry_demo_channels(demo):
    _hold(DEMO)
    _hold(OTHER, OTHER_PHONE)
    with resolve.serving(None):
        response = _handovers()

    assert response.status_code == 200
    assert [row["key_id"] for row in response.json()["customers"]] == [PHONE]


def test_the_handover_switch_looks_for_the_channel_once_for_the_switch_and_the_list(demo):
    _file_on(DEMO)
    with resolve.serving(None):
        response = _switch(active=True)

    assert response.status_code == 200
    assert [row["key_id"] for row in response.json()["customers"]] == [PHONE]
    assert _held_on(DEMO)
    with resolve.serving(DEMO):
        assert handover.mode(user_store.get(PHONE)) == handover.MODE_HUMAN
    assert demo.call_count == 1


def test_the_handover_switch_gives_back_on_the_industry_demo_channel(demo):
    _hold(DEMO)
    _hold(OTHER)
    with resolve.serving(None):
        assert _switch(active=False).json()["customers"] == []

    assert not _held_on(DEMO)
    assert _held_on(OTHER)


def test_a_console_reply_is_read_and_sent_on_the_industry_demo_channel(demo):
    _hold(DEMO)
    with resolve.serving(None), _meta() as post:
        response = _reply()

    assert response.status_code == 200
    post.assert_called_once()
    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{DEMO.phone_number_id}/messages"
    assert demo.call_count == 1


def test_the_demo_summary_is_read_and_sent_on_the_industry_demo_channel(audit_log, summary_ready, demo):
    _file_on(DEMO)
    with resolve.serving(None), _meta() as post:
        response = _summary()

    assert response.status_code == 200
    post.assert_called_once()
    assert post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{DEMO.phone_number_id}/messages"
    assert demo.call_count == 1


@pytest.mark.parametrize("call", list(WRITES.values()), ids=list(WRITES))
def test_without_the_industry_demo_channel_the_console_writes_are_a_503_and_send_nothing(
    audit_log, summary_ready, no_demo, call
):
    with resolve.serving(None), _meta() as post, \
            patch.object(user_store, "get") as read, \
            patch.object(handover, "begin") as begun, \
            patch.object(handover, "hold") as held, \
            patch.object(handover, "end") as ended:
        response = call()

    assert response.status_code == 503
    assert NO_DEMO in response.json()["detail"]
    for untouched in (post, read, begun, held, ended):
        untouched.assert_not_called()


# The industry demo channel, switched to assigning its conversations (CHAT-TASK-070).
ASSIGNING_DEMO = dataclasses.replace(DEMO, assignment_enabled=True)


@pytest.fixture
def assigning_demo():
    """ASSIGNING_DEMO as the industry demo channel."""
    with patch.object(resolve, "read_demo_channel", Mock(return_value=ASSIGNING_DEMO)):
        yield


CONSOLE_ACTIONS = {
    "take over": lambda: _switch(active=True),
    "give back": lambda: _switch(active=False),
    "reply": _reply,
}


@pytest.mark.parametrize("call", list(CONSOLE_ACTIONS.values()), ids=list(CONSOLE_ACTIONS))
def test_on_a_channel_that_assigns_the_console_actions_are_a_409_writing_and_sending_nothing(assigning_demo, call):
    _hold(ASSIGNING_DEMO)
    with resolve.serving(ASSIGNING_DEMO):
        before = handover.mode(user_store.get(PHONE))
    with resolve.serving(None), _meta() as post, \
            patch.object(handover, "hold") as held, \
            patch.object(handover, "end") as ended, \
            patch.object(handover, "touch") as touched:
        response = call()

    assert response.status_code == 409
    assert "workbench" in response.json()["detail"]
    for untouched in (post, held, ended, touched):
        untouched.assert_not_called()
    with resolve.serving(ASSIGNING_DEMO):
        assert handover.mode(user_store.get(PHONE)) == before


def test_on_a_channel_that_assigns_the_console_lists_still_answer(assigning_demo):
    _hold(ASSIGNING_DEMO)
    with resolve.serving(None):
        response = _handovers()

    assert response.status_code == 200
    assert [row["key_id"] for row in response.json()["customers"]] == [PHONE]


def test_the_console_reads_the_number_before_the_channel(no_demo):
    with resolve.serving(None):
        assert client.post(
            "/console/handover", json={"key_id": "not a number", "active": True}, headers=HEADERS
        ).status_code == 400
        assert client.post(
            "/console/reply", json={"key_id": "not a number", "text": "hi"}, headers=HEADERS
        ).status_code == 400
        assert client.post(
            "/console/demo-summary", json={"key_id": "not a number"}, headers=HEADERS
        ).status_code == 400

    no_demo.assert_not_called()


def test_the_demo_summary_finds_its_conversation_before_the_channel(no_demo):
    with resolve.serving(None), patch.object(console.audit_store, "query", return_value=[]):
        assert _summary().status_code == 404

    no_demo.assert_not_called()


def test_the_console_switches_need_no_channel(no_demo):
    enabled = tool_registry.tools_enabled()
    with resolve.serving(None):
        for response in (
            client.get("/console/tools", headers=HEADERS),
            client.post("/console/tools", json={"enabled": enabled}, headers=HEADERS),
            client.get("/console/fault-drill", headers=HEADERS),
            client.post("/console/fault-drill", json={"armed": False}, headers=HEADERS),
            client.get("/console/autoplay", headers=HEADERS),
            client.post("/console/autoplay", json={"playing": False}, headers=HEADERS),
        ):
            assert response.status_code == 200

    no_demo.assert_not_called()


# --- the automatic demo


AUTOPLAY_KEY = identity(settings.autoplay_phone)


@pytest.fixture
def quiet():
    events.clear()
    with patch.object(autoplay, "PAUSE_SECONDS", 0):
        yield
    autoplay.stop()
    autoplay.join()
    autoplay.reset()
    events.clear()


def test_the_automatic_demo_plays_on_the_industry_demo_channel_looking_once(quiet, demo):
    with resolve.serving(None), patch.object(llm, "get_reply", return_value="ok"):
        autoplay.play()

    state = autoplay.state()
    assert state.error is None and state.running is False
    said = [m.content for m in _on(DEMO, AUTOPLAY_KEY).history if m.role == "user"]
    assert said == [step.say for step in autoplay.SCRIPT]
    assert _on(OTHER, AUTOPLAY_KEY) is None
    assert demo.call_count == 1


def test_the_automatic_demo_started_from_the_console_plays_on_the_industry_demo_channel(quiet, demo):
    with resolve.serving(None), patch.object(llm, "get_reply", return_value="ok"):
        assert client.post("/console/autoplay", json={"playing": True}, headers=HEADERS).status_code == 200
        autoplay.join()

    assert autoplay.state().error is None
    assert _on(DEMO, AUTOPLAY_KEY).bot_id == "retail"


def test_without_the_industry_demo_channel_the_automatic_demo_says_nothing(quiet, no_demo, caplog):
    with resolve.serving(None), patch.object(llm, "get_reply") as model, \
            patch.object(user_store, "get_or_create") as made:
        autoplay.play()

    model.assert_not_called()
    made.assert_not_called()
    state = autoplay.state()
    assert state.running is False
    assert "industry demo channel" in state.error
    assert "industry demo channel" in caplog.text


# --- the demo data


SEED_SETTINGS = {
    "mysql_url": "mysql://u:p@db:3306/chat",
    "redis_url": "redis://r:6379/0",
    "verticals_mysql_url": "mysql://u:p@db:3306/verticals",
    "crm_base_url": "https://crm.example.com",
    "crm_email": "demo@example.com",
    "crm_password": "secret",
}


@pytest.mark.parametrize("argv", [[], ["--clear"]], ids=["seed", "clear"])
def test_without_the_industry_demo_channel_the_seed_reads_and_clears_nothing(no_demo, argv, capsys):
    with resolve.serving(None), patch.multiple(settings, **SEED_SETTINGS), \
            patch.object(erp_client, "client") as erp, \
            patch.object(crm_client, "client") as crm, \
            patch.object(seed_crm, "clear") as clear_leads, \
            patch.object(seed_documents, "clear") as clear_documents, \
            patch.object(seed_console, "reseed") as reseed:
        assert seed_console.main(argv) == 1

    for untouched in (erp, crm, clear_leads, clear_documents, reseed):
        untouched.assert_not_called()
    assert "industry demo channel" in capsys.readouterr().out


def test_the_seed_runs_in_a_turn_on_the_industry_demo_channel(demo):
    seen = []

    def reseed(customers):
        seen.append(resolve.turn_channel())
        return seed_console.Counts()

    with resolve.serving(None), patch.multiple(settings, **SEED_SETTINGS), \
            patch.object(crm_client, "client"), \
            patch.object(seed_crm, "clear", return_value=0), \
            patch.object(seed_documents, "clear"), \
            patch.object(seed_console, "reseed", side_effect=reseed), \
            patch.object(seed_console, "_profiles_landed", return_value=True):
        assert seed_console.main(["--clear"]) == 0

    assert seen == [DEMO]
    assert demo.call_count == 1
