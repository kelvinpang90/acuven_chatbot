"""A colleague's reply or template, kept, sent and reported, against a database (CHAT-TASK-081).

DESIGN_WORKBENCH.md 0.5 section 6.3's reply in two steps, D-18, D-28 to D-30
and the end of 7.4. Every test here is marked `integration` and starts from an
empty database migrated to head, read and written through the app's runtime
engine, with a tenant written straight in: a WhatsApp channel that assigns,
one handed over to the phone app, 甲 (`jia`) and 乙 (`yi`) in sales, and
templates. The channel's credentials are stand-ins, so `resolve.channel_by_id`
is stood in for with the channel as it would be read; Meta is stood in for at
`httpx.post`, and never reached. The customer's records are user_store's, in
memory. Numbers and texts are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.services import whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import replies, sending, views
from tests.test_migrations import (
    account_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    member_row,
    meta_app_row,
    migrate,
    raw,
    settings_row,
    template_row,
    tenant_row,
)
from tests.test_workbench_replies_db import _conversation_of, _everything, _execute, _insert, _messages, _replies

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
# When the reply was sent, and reported.
LATER = NOW_MS + timedelta(seconds=4)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
PNID = "111"
MESSAGE_ID = "wamid.sending-db-1"
AUDIT_ID = "7b0c8a52-6f7e-4c43-9d2e-0a8f4f1b2c3d"
BODY = "Your order 4471 ships tomorrow."
TEMPLATE_BODY = "Hello {{1}}, your order {{2}} ships soon."
PARAMS = [" Puan Aminah ", "4471"]
FILLED = "Hello Puan Aminah, your order 4471 ships soon."


def _idle() -> timedelta:
    return timedelta(seconds=settings.handover_idle_seconds)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads and writes."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    phone: int
    jia: int
    yi: int
    template: int
    disabled: int
    found: resolve.ResolvedChannel


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, PNID, assignment_enabled=1, status="active"))
    phone = _insert(url, "channel", channel_row(tenant, app, "222", handover="phone_app"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi"))
    for account in (jia, yi):
        _insert(url, "agent_group_member", member_row(sales, account))
    template = _insert(
        url, "channel_template", template_row(channel, "order_update", body=TEMPLATE_BODY, slot_count=2)
    )
    disabled = _insert(
        url, "channel_template", template_row(channel, "order_old", body=TEMPLATE_BODY, slot_count=2, status="disabled")
    )
    found = resolve.ResolvedChannel(
        id=channel,
        phone_number_id=PNID,
        status="active",
        tenant_id=tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="token-for-tests",
        app_secret="secret-for-tests",
        handover="workbench",
        coexistence=True,
        assignment_enabled=True,
    )
    return World(url, tenant, channel, phone, jia, yi, template, disabled, found)


def _answer(status=200, body=None):
    def answer(*args, **kwargs) -> httpx.Response:
        content = {"messaging_product": "whatsapp", "messages": [{"id": MESSAGE_ID}]} if body is None else body
        return httpx.Response(status, json=content, request=httpx.Request("POST", args[0] if args else "https://graph.example"))

    return answer


@pytest.fixture
def meta():
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer())) as post:
        yield post


@pytest.fixture(autouse=True)
def _channel_and_clock(world):
    with patch.object(resolve, "channel_by_id", Mock(return_value=world.found)), \
            patch.object(sending, "_now", Mock(return_value=LATER)):
        yield


_refs = iter(range(60500000001, 60599999999))


def _conversation(world: World, *, channel=None, **values) -> int:
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, str(next(_refs)), **values))


def _queued(world: World, last=NOW_MS - timedelta(hours=1), **overrides) -> int:
    """The customer asked for a person and waits in the sales queue; they last wrote at `last`."""
    sales = _rows_one(world.url, "SELECT id FROM agent_group WHERE name = 'Sales'")["id"]
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": MORNING,
        "group_id": sales,
        "queued_at": MORNING,
        "last_customer_message_at": last,
    }
    return _conversation(world, **{**row, **overrides})


def _held(world: World, account: int, last=NOW_MS - timedelta(hours=1)) -> int:
    """`account` has it and has replied in it."""
    return _queued(
        world, last, state="human", last_human_at=MORNING, queued_at=None, assignee_id=account, assigned_at=MORNING,
        round_last_replier_id=account,
    )


def _rows_one(url, sql, params=()) -> dict:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone()
    finally:
        conn.close()


def _viewer(world: World, account=None) -> views.Viewer:
    return views.Viewer(world.tenant, world.jia if account is None else account, "agent")


def _reply(world, conversation, text=BODY, key="k-1", account=None):
    return sending.reply_text(_viewer(world, account), conversation, idempotency_key=key, text=text, now=NOW)


def _template(world, conversation, template=None, params=PARAMS, key="k-1"):
    template = world.template if template is None else template
    return sending.send_template(
        _viewer(world), conversation, idempotency_key=key, template_id=template, params=params, now=NOW
    )


def _ref(world, conversation) -> str:
    return _conversation_of(world.url, conversation)["customer_ref"]


def _profile(world, conversation):
    with resolve.serving(world.found):
        return user_store.get(_ref(world, conversation))


def _on_file(world, conversation, **values) -> None:
    with resolve.serving(world.found):
        profile = user_store.get_or_create(_ref(world, conversation))
        for name, value in values.items():
            setattr(profile, name, value)
        user_store.save(profile)


# -- sent -----------------------------------------------------------------------------------------


def test_a_reply_is_kept_sent_and_reported_and_the_same_key_is_not_sent_again(world, meta):
    conversation = _queued(world)
    _on_file(world, conversation, conversation_id=AUDIT_ID, bot_id="retail")
    before = _conversation_of(world.url, conversation)

    result = _reply(world, conversation)

    assert (result.refused, result.status, result.claimed, result.sent_before) == (None, "sent", True, False)
    assert result.summary.assignee == views.Named(world.jia, "jia")
    assert result.summary.state == "human"
    [call] = meta.call_args_list
    assert call.args[0] == f"{whatsapp.GRAPH_API_BASE}/{PNID}/messages"
    sent = call.kwargs["json"]["text"]["body"]
    assert sent == BODY
    [message] = _messages(world.url, conversation)
    assert {key: message[key] for key in ("conversation_id", "bot_id", "role", "content", "source", "created_at",
                                          "agent_account_id", "channel_id", "customer_ref")} == {
        "conversation_id": AUDIT_ID,
        "bot_id": "retail",
        "role": "assistant",
        "content": sent,
        "source": "workbench",
        "created_at": LATER,
        "agent_account_id": world.jia,
        "channel_id": world.channel,
        "customer_ref": before["customer_ref"],
    }
    [reply] = _replies(world.url, conversation)
    assert (reply["id"], reply["status"], reply["body"], reply["sent_at"], reply["created_at"]) == (
        result.outbound_id, "sent", None, LATER, NOW_MS
    )
    after = _conversation_of(world.url, conversation)
    assert (after["state"], after["assignee_id"], after["expires_at"], after["reply_due_at"], after["last_message_at"]) == (
        "human", world.jia, LATER + _idle(), None, LATER
    )
    assert [m.content for m in _profile(world, conversation).history] == [BODY]
    assert session_store.was_sent(world.found, MESSAGE_ID)

    again = _reply(world, conversation)

    assert (again.status, again.sent_before, again.outbound_id) == ("sent", True, result.outbound_id)
    assert meta.call_count == 1
    assert len(_messages(world.url, conversation)) == 1
    assert [m.content for m in _profile(world, conversation).history] == [BODY]


def test_no_transaction_is_open_while_meta_is_asked(world):
    conversation = _queued(world)
    reply_ids = []
    engine = tenancy_db.runtime_engine()
    # The runtime engine's connections out of its pool right now.
    out = {"count": 0}

    def checked_out(*args):
        out["count"] += 1

    def checked_in(*args):
        out["count"] -= 1

    sa.event.listen(engine, "checkout", checked_out)
    sa.event.listen(engine, "checkin", checked_in)
    seen = []

    def meta_answers(*args, **kwargs):
        seen.append(out["count"])
        [reply] = _replies(world.url, conversation)
        reply_ids.append(reply["id"])
        conn = raw(world.url)
        try:
            conn.begin()
            with conn.cursor() as cursor:
                # Would fail at once were the conversation or the reply still locked.
                cursor.execute("SELECT id FROM customer_conversation WHERE id = %s FOR UPDATE NOWAIT", (conversation,))
                cursor.execute("SELECT id FROM agent_outbound WHERE id = %s FOR UPDATE NOWAIT", (reply["id"],))
                cursor.execute("SELECT id FROM tenant WHERE id = %s FOR UPDATE NOWAIT", (world.tenant,))
            conn.rollback()
        finally:
            conn.close()
        return _answer()(*args, **kwargs)

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=meta_answers)):
        result = _reply(world, conversation)

    assert result.status == "sent"
    assert seen == [0]
    assert reply_ids == [result.outbound_id]


def test_exactly_the_longest_text_is_sent_and_kept_whole(world, meta):
    conversation = _held(world, world.jia)
    text = "y" * whatsapp.MAX_TEXT_BODY_CHARS

    result = _reply(world, conversation, f"\n{text} ")

    assert result.status == "sent"
    assert meta.call_args.kwargs["json"]["text"]["body"] == text
    assert [message["content"] for message in _messages(world.url, conversation)] == [text]


def test_a_text_too_long_is_neither_kept_nor_sent(world, meta):
    conversation = _held(world, world.jia)
    before = _everything(world.url)

    result = _reply(world, conversation, "y" * (whatsapp.MAX_TEXT_BODY_CHARS + 1))

    assert result.refused == "text_too_long"
    assert result.summary.id == conversation
    meta.assert_not_called()
    assert _everything(world.url) == before


def test_marks_are_sent_as_typed_and_a_failed_reply_sent_again_with_its_kept_text_is_the_same(world, meta):
    conversation = _held(world, world.jia)
    typed = "  Use *bold*, `code` and **this**:\n```\n4471\n```  "

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer(400, {"error": {"message": "no"}}))) as refused:
        first = _reply(world, conversation, typed)
    assert first.status == "failed"
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"]) == ("failed", typed.strip())
    assert refused.call_args.kwargs["json"]["text"]["body"] == typed.strip()

    again = _reply(world, conversation, reply["body"])

    assert (again.status, again.outbound_id) == ("sent", first.outbound_id)
    assert meta.call_args.kwargs["json"]["text"]["body"] == typed.strip()
    assert [message["content"] for message in _messages(world.url, conversation)] == [typed.strip()]


def test_a_template_is_sent_with_the_window_closed_and_the_parameters_kept(world, meta):
    conversation = _held(world, world.jia, last=None)

    result = _template(world, conversation)

    assert result.status == "sent"
    payload = meta.call_args.kwargs["json"]
    assert payload["type"] == "template"
    assert payload["template"]["name"] == "order_update"
    params = [param["text"] for param in payload["template"]["components"][0]["parameters"]]
    assert params == ["Puan Aminah", "4471"]
    assert TEMPLATE_BODY.replace("{{1}}", params[0]).replace("{{2}}", params[1]) == FILLED
    assert [message["content"] for message in _messages(world.url, conversation)] == [FILLED]
    assert [m.content for m in _profile(world, conversation).history] == [FILLED]


# -- what came of it ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer, status",
    [
        (_answer(400, {"error": {"message": "no"}}), "failed"),
        (_answer(500, {"error": {"message": "oops"}}), "unknown"),
        (httpx.ReadTimeout("timed out"), "unknown"),
        (_answer(200, {"messaging_product": "whatsapp"}), "unknown"),
    ],
    ids=["4xx", "5xx", "timeout", "no-message-id"],
)
def test_each_answer_is_kept_as_what_it_proves_and_sent_once(world, answer, status):
    conversation = _held(world, world.jia)

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=answer)) as post:
        result = _reply(world, conversation)

    assert post.call_count == 1
    assert result.status == status
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"]) == (status, BODY)
    assert _messages(world.url, conversation) == []


def test_no_channel_to_send_on_is_kept_failed(world, meta):
    conversation = _held(world, world.jia)

    with patch.object(resolve, "channel_by_id", Mock(return_value=None)):
        result = _reply(world, conversation)

    meta.assert_not_called()
    assert result.status == "failed"
    assert _replies(world.url, conversation)[0]["status"] == "failed"


def test_a_report_failing_after_meta_took_it_is_unknown_and_left_pending(world, caplog):
    conversation = _held(world, world.jia)
    _on_file(world, conversation, conversation_id=AUDIT_ID)

    def taken_and_then_the_database_fails(*args, **kwargs):
        _execute(world.url, "RENAME TABLE chat_messages TO chat_messages_away")
        return _answer()(*args, **kwargs)

    try:
        with patch.object(whatsapp.httpx, "post", Mock(side_effect=taken_and_then_the_database_fails)) as post:
            result = _reply(world, conversation)
    finally:
        _execute(world.url, "RENAME TABLE chat_messages_away TO chat_messages")

    assert post.call_count == 1
    assert result.status == "unknown"
    assert _replies(world.url, conversation)[0]["status"] == "pending"
    assert "ReplyUnavailable" in caplog.text
    # The customer has it: so does the history.
    assert [m.content for m in _profile(world, conversation).history] == [BODY]


def test_a_report_failing_after_meta_refused_is_unknown_and_left_pending(world):
    conversation = _held(world, world.jia)
    failing = Mock(side_effect=replies.ReplyUnavailable("cannot report the reply (OperationalError, MySQL error 2013)"))

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer(400, {"error": {"message": "no"}}))) as post, \
            patch.object(replies, "report", failing):
        result = _reply(world, conversation)

    assert post.call_count == 1
    assert result.status == "unknown"
    assert _replies(world.url, conversation)[0]["status"] == "pending"
    assert _profile(world, conversation).history == []


# -- nothing sent ----------------------------------------------------------------------------------


def test_what_is_refused_keeps_nothing_and_sends_nothing(world, meta):
    on_the_phone = _conversation(world, channel=world.phone, last_customer_message_at=NOW_MS)
    window_closed = _held(world, world.jia, last=NOW_MS - views.WINDOW)
    yis = _held(world, world.yi)
    template_off = _held(world, world.jia)
    before = _everything(world.url)

    results = [
        _reply(world, on_the_phone),
        _reply(world, 999_999),
        _reply(world, window_closed),
        _template(world, template_off, template=world.disabled),
        _reply(world, yis),
    ]

    assert [result.refused for result in results] == [
        "conversation_not_found", "conversation_not_found", "window_closed", "template_not_available", "not_holder"
    ]
    assert results[0].summary is None
    assert results[4].summary.assignee == views.Named(world.yi, "yi")
    meta.assert_not_called()
    assert _everything(world.url) == before


# -- the customer's record -----------------------------------------------------------------------


def test_a_customer_with_no_record_gets_one_whose_audit_id_is_the_messages(world, meta):
    conversation = _held(world, world.jia)

    _reply(world, conversation)

    profile = _profile(world, conversation)
    [message] = _messages(world.url, conversation)
    assert profile.conversation_id == message["conversation_id"]
    assert [m.content for m in profile.history] == [BODY]
    # Filed under the conversation's channel only.
    with resolve.serving(resolve.ResolvedChannel(**{**world.found.__dict__, "id": world.phone})):
        assert user_store.get(_ref(world, conversation)) is None


def test_a_record_that_cannot_be_read_still_sends_and_answers_sent(world, meta, caplog):
    conversation = _held(world, world.jia)
    ref = _ref(world, conversation)

    with patch.object(user_store, "get", Mock(side_effect=RuntimeError(f"cannot reach {ref}"))):
        result = _reply(world, conversation)

    assert result.status == "sent"
    [message] = _messages(world.url, conversation)
    assert len(message["conversation_id"]) == 36
    assert "RuntimeError" in caplog.text
    assert ref not in caplog.text


# -- what is shown -------------------------------------------------------------------------------


def test_neither_the_customer_the_text_a_parameter_nor_the_key_is_logged_or_in_a_repr(world, caplog):
    conversation = _held(world, world.jia)
    ref = _ref(world, conversation)
    key = "key-5d1e77"

    with caplog.at_level(logging.DEBUG, logger="app"):
        with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer(400, {"error": {"message": f"{ref} {BODY}"}}))):
            results = [_reply(world, conversation, key=key), _template(world, conversation, key="k-2")]
        with patch.object(whatsapp.httpx, "post", Mock(side_effect=httpx.ReadTimeout(f"no answer for {ref}"))):
            results.append(_template(world, conversation, key="k-3"))

    assert [result.status for result in results] == ["failed", "failed", "unknown"]
    shown = caplog.text + " ".join(repr(record.args) for record in caplog.records) + "".join(map(repr, results))
    for secret in (ref, BODY, "Aminah", "4471", key, FILLED):
        assert secret not in shown
