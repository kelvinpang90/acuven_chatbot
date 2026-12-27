"""Reading the audit log back, and the token that now stands in front of it.

The rows here are handed in as fake query results rather than written first: what
these tests are for is the shape of the answer and the guard on the door. That
the SQL itself runs is settled by the live MySQL run recorded in tasks/todo.md.
"""
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.routers import console
from app.services import audit
from app.services.user_store import UserProfile

TOKEN = "s3cret-console-token"


@pytest.fixture
def client():
    with patch.object(settings, "console_token", TOKEN):
        with TestClient(app) as http:
            yield http


@pytest.fixture
def rows():
    """Answer each query in turn, in the order the router asks them."""
    answers: list[list[dict]] = []

    def query(sql, params=()):
        return answers.pop(0) if answers else []

    with patch.object(console.audit_store, "query", side_effect=query):
        yield answers


def _when(day=8, hour=13, minute=30, second=0, ms=0):
    return datetime(2026, 9, day, hour, minute, second, ms * 1000)


# --- the door ----------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/console/stream", "/console/history", "/console/history/c-1", "/console/history/customers"]
)
def test_no_token_no_console(client, path):
    assert client.get(path).status_code == 401


@pytest.mark.parametrize(
    "path", ["/console/stream", "/console/history", "/console/history/c-1", "/console/history/customers"]
)
def test_an_unconfigured_console_is_closed_not_open(path):
    """The opposite of how the chat side reads an empty password, deliberately.

    A deployment that forgets CONSOLE_TOKEN loses the console. If this defaulted
    open, it would instead publish every customer transcript the moment nginx
    started proxying /console/ -- which task 37.1 makes it do.
    """
    with patch.object(settings, "console_token", ""):
        with TestClient(app) as http:
            assert http.get(path).status_code == 503


def test_a_wrong_token_is_refused(client, rows):
    assert client.get("/console/history", headers={"X-Console-Token": "nope"}).status_code == 401


def test_the_token_may_travel_in_the_query_string(client, rows):
    """EventSource cannot set headers, so the live stream depends on this."""
    rows.append([])
    assert client.get(f"/console/history?token={TOKEN}").status_code == 200


def test_the_token_may_travel_in_a_header(client, rows):
    rows.append([])
    assert client.get("/console/history", headers={"X-Console-Token": TOKEN}).status_code == 200


# --- listing -----------------------------------------------------------------


def _summary_rows():
    return [
        {
            "conversation_id": "c-1",
            "key_id": "60173948123",
            "channel": "whatsapp",
            "bot_id": "retail",
            "messages": 6,
            "started_at": _when(minute=30),
            "last_at": _when(minute=44, ms=938),
        }
    ]


def test_a_conversation_carries_its_counts_and_its_bill(client, rows):
    rows.append(_summary_rows())
    rows.append([{"conversation_id": "c-1", "n": 3}])
    rows.append(
        [
            {
                "conversation_id": "c-1",
                "input_tokens": 12000,
                "output_tokens": 300,
                "api_turns": 4,
                "cost_myr": 0.0982,
            }
        ]
    )

    body = client.get("/console/history", headers={"X-Console-Token": TOKEN}).json()
    got = body["conversations"][0]
    assert got["messages"] == 6
    assert got["tool_calls"] == 3
    assert (got["input_tokens"], got["output_tokens"], got["api_turns"]) == (12000, 300, 4)
    assert got["cost_myr"] == 0.0982, "priced by the backend, not recomputed on the page"
    assert got["last_at"] == "2026-09-08 13:44:00.938"


def test_a_conversation_with_no_tools_and_no_usage_still_lists(client, rows):
    """A light bot has no tools, and a reply that failed before its first API
    call has no usage row. Neither is a reason to hide the conversation."""
    rows.append(_summary_rows())
    rows.append([])
    rows.append([])

    got = client.get("/console/history", headers={"X-Console-Token": TOKEN}).json()
    assert got["conversations"][0]["tool_calls"] == 0
    assert got["conversations"][0]["input_tokens"] == 0


def test_a_name_is_shown_where_the_profile_is_still_alive(client, rows):
    rows.append(_summary_rows())
    rows.append([])
    rows.append([])
    profile = UserProfile(key_id="60173948123", display_name="David Park")
    with patch.object(console.user_store, "get", return_value=profile):
        got = client.get("/console/history", headers={"X-Console-Token": TOKEN}).json()
    assert got["conversations"][0]["display_name"] == "David Park"


def test_an_expired_profile_costs_the_name_not_the_conversation(client, rows):
    """Profiles last seven days; transcripts do not expire. An older one shows a
    number, which is the honest answer rather than a missing row."""
    rows.append(_summary_rows())
    rows.append([])
    rows.append([])
    with patch.object(console.user_store, "get", return_value=None):
        got = client.get("/console/history", headers={"X-Console-Token": TOKEN}).json()
    assert got["conversations"][0]["display_name"] is None
    assert got["conversations"][0]["key_id"] == "60173948123"


def test_a_number_is_normalised_before_it_is_searched(client, rows):
    """The point of task 33's normalisation, applied to search: the national form
    a Malaysian actually types has to find the E.164 the webhook filed."""
    seen = []

    def query(sql, params=()):
        seen.append((sql, params))
        return []

    with patch.object(console.audit_store, "query", side_effect=query):
        client.get("/console/history?key=017-394 8123", headers={"X-Console-Token": TOKEN})
    assert "60173948123" in seen[0][1]


def test_an_unusable_number_matches_nothing_rather_than_everything(client, rows):
    got = client.get("/console/history?key=hello", headers={"X-Console-Token": TOKEN}).json()
    assert got["conversations"] == []


def test_the_page_size_is_capped(client, rows):
    seen = []

    def query(sql, params=()):
        seen.append(params)
        return []

    with patch.object(console.audit_store, "query", side_effect=query):
        client.get("/console/history?limit=99999", headers={"X-Console-Token": TOKEN})
    assert console.MAX_LIMIT in seen[0]


def _asked(client, path, params=None):
    seen = []

    def query(sql, params=()):
        seen.append((sql, params))
        return []

    with patch.object(console.audit_store, "query", side_effect=query):
        client.get(path, params=params, headers={"X-Console-Token": TOKEN})
    return seen


@pytest.mark.parametrize(
    "params", [None, {"key": "017-394 8123"}, {"bot_id": "retail"}, {"key": "017-394 8123", "bot_id": "retail"}]
)
def test_the_websites_window_is_left_out_before_the_list_is_grouped_and_paged(client, params):
    """DESIGN_INTEGRATION.md 15.5: in the SQL, or a page comes back short."""
    ((sql, asked),) = _asked(client, "/console/history", params)

    where = sql.index(" WHERE ")
    assert where < sql.index(f"m.channel <> '{audit.WEBCHAT}'") < sql.index("GROUP BY") < sql.index("LIMIT")
    params = params or {}
    expected = (["60173948123"] if "key" in params else []) + ([params["bot_id"]] if "bot_id" in params else [])
    assert asked == (*expected, console.DEFAULT_LIMIT, 0), "the channel is no parameter"


@pytest.mark.parametrize("params", [None, {"key": "+60 16-862 3902"}])
def test_the_websites_window_is_left_out_of_the_customers_before_they_are_grouped(client, params):
    ((sql, asked),) = _asked(client, "/console/history/customers", params)

    assert sql.index(" WHERE ") < sql.index(f"m.channel <> '{audit.WEBCHAT}'") < sql.index("GROUP BY")
    assert asked == (*(["60168623902"] if params else []), console.DEFAULT_LIMIT, 0)


# --- one conversation --------------------------------------------------------


def test_a_transcript_hangs_each_tool_call_under_the_message_that_caused_it(client, rows):
    rows.append(
        [
            {
                "id": 1,
                "key_id": "60173948123",
                "channel": "whatsapp",
                "bot_id": "retail",
                "role": "user",
                "content": "ada stock?",
                "source": "voice",
                "created_at": _when(),
            },
            {
                "id": 2,
                "key_id": "60173948123",
                "channel": "whatsapp",
                "bot_id": "retail",
                "role": "assistant",
                "content": "47 in stock.",
                "source": "text",
                "created_at": _when(second=3),
            },
        ]
    )
    rows.append(
        [
            {
                "message_id": 1,
                "tool": "erp_search_sku",
                "tool_use_id": "tu_1",
                "input": '{"term": "earbuds"}',
                "output": "[...]",
                "duration_ms": 201,
                "status": "ok",
                "created_at": _when(second=1),
            }
        ]
    )
    rows.append([{"input_tokens": 12000, "output_tokens": 300, "cache_write_tokens": 1097,
                  "cache_read_tokens": 0, "api_turns": 4, "cost_myr": 0.0982}])

    got = client.get("/console/history/c-1", headers={"X-Console-Token": TOKEN}).json()
    assert [m["role"] for m in got["messages"]] == ["user", "assistant"]
    assert got["messages"][0]["source"] == "voice"
    assert got["messages"][0]["tool_calls"][0]["tool"] == "erp_search_sku"
    # Parsed, so a page can render the arguments as fields rather than a blob.
    assert got["messages"][0]["tool_calls"][0]["input"] == {"term": "earbuds"}
    assert got["messages"][1]["tool_calls"] == []
    assert got["api_turns"] == 4


def test_a_json_column_already_parsed_by_the_driver_is_left_alone(client, rows):
    rows.append(
        [
            {
                "id": 1,
                "key_id": "60173948123",
                "channel": "web",
                "bot_id": "retail",
                "role": "user",
                "content": "hi",
                "source": "text",
                "created_at": _when(),
            }
        ]
    )
    rows.append(
        [
            {
                "message_id": 1,
                "tool": "t",
                "tool_use_id": "tu",
                "input": {"already": "parsed"},
                "output": None,
                "duration_ms": None,
                "status": "ok",
                "created_at": _when(),
            }
        ]
    )
    rows.append([])
    got = client.get("/console/history/c-1", headers={"X-Console-Token": TOKEN}).json()
    assert got["messages"][0]["tool_calls"][0]["input"] == {"already": "parsed"}


def test_an_old_reply_from_the_crm_still_reads_back_with_who_sent_it(client, rows):
    """The CRM no longer sends replies here (CHAT-TASK-153), but the ones it did
    stay in the log: `crm_agent` on the message, the colleague's name on its
    `crm.reply` row, which is what the console labels the line by."""
    rows.append(
        [
            {
                "id": 7,
                "key_id": "60173948123",
                "channel": "whatsapp",
                "bot_id": "retail",
                "role": "assistant",
                "content": "Hi, Mei from sales here.",
                "source": audit.CRM_AGENT,
                "created_at": _when(),
            }
        ]
    )
    rows.append(
        [
            {
                "message_id": 7,
                "tool": "crm.reply",
                "tool_use_id": "3f2b8c1e-5d4a-4e6f-9a7b-1c2d3e4f5a6b",
                "input": '{"agent_id": "user-7", "agent_name": "Mei",'
                         ' "request_id": "3f2b8c1e-5d4a-4e6f-9a7b-1c2d3e4f5a6b"}',
                "output": "wamid.SENT1",
                "duration_ms": 12,
                "status": "ok",
                "created_at": _when(),
            }
        ]
    )
    rows.append([])

    got = client.get("/console/history/c-1", headers={"X-Console-Token": TOKEN}).json()
    (message,) = got["messages"]
    assert (message["role"], message["content"], message["source"]) == (
        "assistant", "Hi, Mei from sales here.", "crm_agent"
    )
    (tool,) = message["tool_calls"]
    assert (tool["tool"], tool["output"]) == ("crm.reply", "wamid.SENT1")
    assert tool["input"]["agent_name"] == "Mei"


def test_an_unknown_conversation_is_a_404_not_an_empty_transcript(client, rows):
    rows.append([])
    assert client.get("/console/history/nope", headers={"X-Console-Token": TOKEN}).status_code == 404


def test_a_conversation_from_the_websites_window_is_answered_as_one_that_does_not_exist(client):
    """K-3: the same status and the same words, and its tool calls and usage are not even read."""
    seen = []
    webchat = [{"id": 1, "key_id": "m-1", "channel": audit.WEBCHAT, "bot_id": "support", "role": "user",
                "content": "where is my order?", "source": "text", "created_at": _when()}]

    def query(sql, params=()):
        seen.append(sql)
        return webchat if len(seen) == 1 else []

    with patch.object(console.audit_store, "query", side_effect=query):
        hidden = client.get("/console/history/c-web", headers={"X-Console-Token": TOKEN})
    assert len(seen) == 1

    with patch.object(console.audit_store, "query", return_value=[]):
        missing = client.get("/console/history/c-web", headers={"X-Console-Token": TOKEN})

    assert hidden.status_code == missing.status_code == 404
    assert hidden.content == missing.content


def test_a_conversation_reads_back_with_the_log_switched_off(client):
    """MYSQL_URL unset: every query returns [], so the page says "not found"
    rather than raising at whoever opened it."""
    assert client.get("/console/history/c-1", headers={"X-Console-Token": TOKEN}).status_code == 404
    assert client.get("/console/history", headers={"X-Console-Token": TOKEN}).json()[
        "conversations"
    ] == []


# --- one row per customer (task 37.7) -----------------------------------------
#
# The console's list had a row per conversation, and one number that demoed a
# dozen times filled it with a dozen rows of the same name. The list is now a row
# per customer; that customer's conversations are the existing list above,
# filtered by their number and paged.


def _customer_rows():
    return [
        {
            "key_id": "60168623902",
            "conversations": 12,
            "messages": 97,
            "channels": "whatsapp",
            "bots": "realestate,retail",
            "last_at": _when(day=14, hour=10, minute=23),
        }
    ]


def _customers(client):
    return client.get("/console/history/customers", headers={"X-Console-Token": TOKEN})


def test_a_customer_carries_the_totals_of_every_conversation_they_had(client, rows):
    rows.append(_customer_rows())
    rows.append([{"key_id": "60168623902", "n": 61}])
    rows.append([{"key_id": "60168623902", "cost_myr": 8.1234}])

    response = _customers(client)

    assert response.status_code == 200
    got = response.json()["customers"][0]
    assert got["key_id"] == "60168623902"
    assert got["conversations"] == 12
    assert got["messages"] == 97
    assert got["tool_calls"] == 61
    assert got["cost_myr"] == 8.1234, "priced by the backend, not recomputed on the page"
    assert got["bots"] == ["realestate", "retail"]
    assert got["channels"] == ["whatsapp"]
    assert got["last_at"] == "2026-09-14 10:23:00.000"


def test_the_customers_path_is_not_read_as_a_conversation_id(client, rows):
    """`/history/{conversation_id}` would take "customers" for an id and answer
    404 -- or a transcript -- if it were declared first. Asserted on the shape of
    the answer, which only the customers route gives."""
    rows.append([])

    response = _customers(client)

    assert response.status_code == 200
    assert response.json()["customers"] == []


def test_a_customer_with_no_tools_and_no_usage_still_lists(client, rows):
    rows.append(_customer_rows())
    rows.append([])
    rows.append([])

    got = _customers(client).json()["customers"][0]

    assert (got["tool_calls"], got["cost_myr"]) == (0, 0.0)


def test_a_customer_is_named_where_their_profile_is_still_alive(client, rows):
    rows.append(_customer_rows())
    rows.append([])
    rows.append([])
    profile = UserProfile(key_id="60168623902", phone="60168623902", display_name="Kelvin Peng")

    with patch.object(console.user_store, "get", return_value=profile):
        got = _customers(client).json()["customers"][0]

    assert got["display_name"] == "Kelvin Peng"


def test_the_customer_search_normalises_the_number_like_the_conversation_search(client):
    seen = []

    def query(sql, params=()):
        seen.append((sql, params))
        return []

    with patch.object(console.audit_store, "query", side_effect=query):
        client.get(
            "/console/history/customers",
            params={"key": "+60 16-862 3902"},
            headers={"X-Console-Token": TOKEN},
        )

    sql, params = seen[0]
    assert "key_id = %s" in sql
    assert "60168623902" in params


def test_an_unusable_number_finds_no_customer_rather_than_all_of_them(client, rows):
    got = client.get(
        "/console/history/customers",
        params={"key": "not a number"},
        headers={"X-Console-Token": TOKEN},
    ).json()

    assert got["customers"] == []


def test_the_customer_page_size_is_capped(client):
    seen = []

    def query(sql, params=()):
        seen.append(params)
        return []

    with patch.object(console.audit_store, "query", side_effect=query):
        body = client.get(
            "/console/history/customers",
            params={"limit": 100000},
            headers={"X-Console-Token": TOKEN},
        ).json()

    assert body["limit"] == console.MAX_LIMIT
    assert console.MAX_LIMIT in seen[0]
