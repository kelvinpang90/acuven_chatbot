"""A colleague's reply or template, kept, sent and reported, without a database (CHAT-TASK-081).

`views.one` and the two steps of app.workbench.replies are stood in for: the
stand-in for `record` calls the `prepare` it is given on the conversation's row
(app.workbench.outgoing's, with the channel taken as active and the template
read off a stand-in connection) and hands back what it gave, as the real one
does. The channel is found through a stand-in for `resolve.channel_by_id`, and
sent on through `whatsapp.send_raw` with Meta stood in for at `httpx.post`. The
customer's records are user_store's, in memory. Numbers and texts are plainly
examples.
"""
import logging
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pytest

from app.services import crm_events, whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import crm_copy, outgoing, replies, sending, views

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
LATER = datetime(2026, 12, 15, 10, 0, 4, 500000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
TENANT = 3
CHANNEL_ID = 7
CONVERSATION = 41
OUTBOUND = 501
JIA = 11
CUSTOMER = "60100000081"
KEY = "key-0f3c9a"
MESSAGE_ID = "wamid.sending-1"
AUDIT_ID = "7b0c8a52-6f7e-4c43-9d2e-0a8f4f1b2c3d"
BODY = "Your order 4471 ships tomorrow."
TEMPLATE_BODY = "Hello {{1}}, your order {{2}} ships soon."
PARAMS = [" Puan Aminah ", "4471"]
FILLED = "Hello Puan Aminah, your order 4471 ships soon."
ENGINE = object()

VIEWER = views.Viewer(TENANT, JIA, "agent")


def _row(**overrides) -> dict:
    row = {
        "id": CONVERSATION,
        "tenant_id": TENANT,
        "channel_id": CHANNEL_ID,
        "customer_ref": CUSTOMER,
        "assignee_id": JIA,
        "assigned_at": MORNING,
        "round_no": 1,
        "last_customer_message_at": NOW_MS - timedelta(hours=1),
    }
    return {**row, **overrides}


def _summary(**overrides) -> views.Summary:
    values = {
        "id": CONVERSATION,
        "channel_id": CHANNEL_ID,
        "customer_ref": CUSTOMER,
        "state": "human",
        "via": "customer",
        "since": MORNING,
        "hold": False,
        "last_message_at": MORNING,
        "updated_at": MORNING,
        "assignee": views.Named(JIA, "jia"),
        "assigned_at": MORNING,
        "group": None,
        "waiting_for_group": False,
        "queued_at": None,
        "reply_due_at": None,
        "phone_touched": False,
        "assigning": True,
    }
    return views.Summary(**{**values, **overrides})


def _channel(**overrides) -> resolve.ResolvedChannel:
    values = {
        "id": CHANNEL_ID,
        "phone_number_id": "3000000081",
        "status": "active",
        "tenant_id": TENANT,
        "tenant_slug": "acme",
        "tenant_status": "active",
        "app_id": "1000000001",
        "business_token": "token-for-tests",
        "app_secret": "secret-for-tests",
        "handover": "workbench",
        "coexistence": True,
        "assignment_enabled": True,
    }
    return resolve.ResolvedChannel(**{**values, **overrides})


def _answer(status=200, body=None):
    def answer(*args, **kwargs) -> httpx.Response:
        content = {"messaging_product": "whatsapp", "messages": [{"id": MESSAGE_ID}]} if body is None else body
        return httpx.Response(status, json=content, request=httpx.Request("POST", args[0] if args else "https://graph.example"))

    return answer


class Record:
    """`replies.record`: `prepare` called on the row, and what it gave handed back, as the real one does."""

    def __init__(self, row: dict):
        self.row = row
        self.calls = []
        self.kept = None
        self.answer = None
        self.connection = Mock()
        # The channel's row as locked says it is linked to the CRM; the conversation's row as committed, None as it was.
        self.linked = False
        self.after = None

    def __call__(self, engine, *, tenant_id, conversation_id, account_id, idempotency_key, prepare, now, body=None):
        self.calls.append(
            {"engine": engine, "tenant_id": tenant_id, "conversation_id": conversation_id,
             "account_id": account_id, "key": idempotency_key, "now": now}
        )
        if self.answer is not None:
            return self.answer
        prepared = prepare(self.connection, self.row)
        if isinstance(prepared, str):
            return replies.Recorded(conversation_id, refused=prepared, assignee_id=JIA, assigned_at=MORNING)
        self.kept = prepared.body
        return replies.Recorded(
            conversation_id,
            status="pending",
            outbound_id=OUTBOUND,
            created_at=NOW_MS,
            round_no=1,
            assignee_id=JIA,
            assigned_at=MORNING,
            claimed=True,
            before=self.row,
            after=self.row if self.after is None else self.after,
            send=prepared.send,
            linked=self.linked,
        )


class Report:
    """`replies.report`: the reply's status as the real one would make it, from `pending`."""

    def __init__(self):
        self.calls = []
        self.error = None
        self.linked = False
        self.before = self.after = None

    def __call__(self, engine, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        status = replies.next_status("pending", kwargs["outcome"])
        return replies.Reported(
            kwargs["outbound_id"], conversation_id=CONVERSATION, status=status, changed=True,
            before=self.before, after=self.after, linked=self.linked,
        )


@pytest.fixture
def channel():
    channel = _channel()
    with patch.object(resolve, "channel_by_id", Mock(return_value=channel)):
        yield channel


@pytest.fixture
def meta():
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer())) as post:
        yield post


@pytest.fixture
def seen():
    with patch.object(views, "one", Mock(return_value=_summary())) as one:
        yield one


@pytest.fixture
def record():
    fake = Record(_row())
    with patch.object(replies, "record", fake), patch.object(outgoing, "channel_active", Mock(return_value=True)):
        yield fake


@pytest.fixture
def report():
    fake = Report()
    with patch.object(replies, "report", fake):
        yield fake


@pytest.fixture(autouse=True)
def _clock_and_engine():
    with patch.object(sending, "_now", Mock(return_value=LATER)), \
            patch.object(tenancy_db, "runtime_engine", Mock(return_value=ENGINE)):
        yield


@pytest.fixture
def world(channel, meta, seen, record, report):
    return {"channel": channel, "meta": meta, "seen": seen, "record": record, "report": report}


def _template_row(**overrides) -> dict:
    row = {
        "channel_id": CHANNEL_ID,
        "purpose": "agent_reply",
        "name": "order_update",
        "language": "en",
        "body": TEMPLATE_BODY,
        "slot_count": 2,
        "status": "active",
    }
    return {**row, **overrides}


def _with_template(record: Record, **overrides) -> None:
    record.connection.execute.return_value.mappings.return_value.first.return_value = _template_row(**overrides)


def _reply(text=BODY, key=KEY, viewer=VIEWER):
    return sending.reply_text(viewer, CONVERSATION, idempotency_key=key, text=text, now=NOW)


def _template(params=PARAMS, template_id=9):
    return sending.send_template(VIEWER, CONVERSATION, idempotency_key=KEY, template_id=template_id, params=params, now=NOW)


def _on_file(channel, **values):
    with resolve.serving(channel):
        profile = user_store.get_or_create(CUSTOMER)
        for name, value in values.items():
            setattr(profile, name, value)
        user_store.save(profile)


def _profile(channel):
    with resolve.serving(channel):
        return user_store.get(CUSTOMER)


def _shown(caplog, *results) -> str:
    return caplog.text + " ".join(repr(record.args) for record in caplog.records) + "".join(map(repr, results))


# -- sent ------------------------------------------------------------------------------------------


def test_a_text_is_kept_sent_on_the_conversations_channel_and_reported_sent(world):
    channel, meta, record, report = world["channel"], world["meta"], world["record"], world["report"]
    _on_file(channel, conversation_id=AUDIT_ID, bot_id="retail")

    result = _reply()

    assert (result.refused, result.status, result.outbound_id, result.claimed, result.sent_before) == (
        None, "sent", OUTBOUND, True, False
    )
    assert result.summary == _summary()
    [kept] = record.calls
    assert kept == {"engine": ENGINE, "tenant_id": TENANT, "conversation_id": CONVERSATION, "account_id": JIA,
                    "key": KEY, "now": NOW_MS}
    [call] = meta.call_args_list
    assert call.args[0] == f"{whatsapp.GRAPH_API_BASE}/3000000081/messages"
    assert call.kwargs["headers"]["Authorization"] == "Bearer token-for-tests"
    assert call.kwargs["json"] == {"messaging_product": "whatsapp", "to": CUSTOMER, "type": "text", "text": {"body": BODY}}
    [reported] = report.calls
    assert reported == {
        "tenant_id": TENANT,
        "outbound_id": OUTBOUND,
        "created_at": NOW_MS,
        "assignee_id": JIA,
        "assigned_at": MORNING,
        "outcome": "sent",
        "now": datetime(2026, 12, 15, 10, 0, 4, 500000),
        "audit_conversation_id": AUDIT_ID,
        "bot_id": "retail",
    }
    # Read before and again after, the second at the report's moment.
    assert [c.kwargs["now"] for c in world["seen"].call_args_list] == [NOW_MS, LATER]
    assert session_store.was_sent(channel, MESSAGE_ID)


def test_once_sent_the_text_is_in_the_customers_history_as_the_bots_on_the_channel(world):
    channel = world["channel"]
    _on_file(channel, conversation_id=AUDIT_ID)

    _reply()

    assert [(m.role, m.content) for m in _profile(channel).history] == [("assistant", BODY)]
    # Filed by channel: the same customer on another channel is someone else.
    assert _profile(_channel(id=CHANNEL_ID + 1)) is None


@pytest.mark.parametrize(
    "typed, sent",
    [
        ("  *bold* and `code` and **strong**\n", "*bold* and `code` and **strong**"),
        ("```\nmonospace\n```", "```\nmonospace\n```"),
        ("\tline one\n\nline two  ", "line one\n\nline two"),
    ],
)
def test_the_text_is_sent_and_kept_as_typed_only_trimmed(world, typed, sent):
    result = _reply(typed)

    assert result.status == "sent"
    assert world["meta"].call_args.kwargs["json"]["text"]["body"] == sent
    assert world["record"].kept == sent
    assert _profile(world["channel"]).history[-1].content == sent


def test_a_failed_reply_sent_again_with_its_kept_text_goes_out_letter_for_letter(world):
    typed = "  Use *code* `4471` and **this**  "
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer(400, {"error": {"message": "no"}}))):
        first = _reply(typed)
    assert first.status == "failed"
    kept = world["record"].kept

    again = _reply(kept)

    assert again.status == "sent"
    assert world["record"].kept == kept
    assert world["meta"].call_args.kwargs["json"]["text"]["body"] == kept == typed.strip()


def test_exactly_the_longest_text_is_sent_whole(world):
    text = "x" * whatsapp.MAX_TEXT_BODY_CHARS

    result = _reply(f"  {text}  ")

    assert result.status == "sent"
    assert world["meta"].call_args.kwargs["json"]["text"]["body"] == text
    assert world["record"].kept == text


@pytest.mark.parametrize(
    "text, reason",
    [("x" * (whatsapp.MAX_TEXT_BODY_CHARS + 1), "text_too_long"), ("   \n\t ", "text_empty"), ("", "text_empty")],
)
def test_a_text_too_long_or_empty_is_neither_kept_nor_sent(world, text, reason):
    result = _reply(text)

    assert (result.refused, result.status, result.outbound_id) == (reason, None, None)
    assert result.summary == _summary()
    assert world["record"].calls == []
    world["meta"].assert_not_called()
    assert world["report"].calls == []


def test_a_template_is_sent_with_the_parameters_it_was_kept_with(world):
    _with_template(world["record"])

    result = _template()

    assert result.status == "sent"
    assert world["record"].kept == FILLED
    payload = world["meta"].call_args.kwargs["json"]
    assert payload == {
        "messaging_product": "whatsapp",
        "to": CUSTOMER,
        "type": "template",
        "template": {
            "name": "order_update",
            "language": {"code": "en"},
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": "Puan Aminah"}, {"type": "text", "text": "4471"}]}
            ],
        },
    }
    assert outgoing.fill(TEMPLATE_BODY, [p["text"] for p in payload["template"]["components"][0]["parameters"]]) == FILLED
    assert _profile(world["channel"]).history[-1].content == FILLED


def test_a_template_goes_out_with_the_window_closed(world):
    world["record"].row = _row(last_customer_message_at=None)
    _with_template(world["record"])

    assert _template().status == "sent"
    assert world["meta"].call_count == 1


# -- what came of it ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer, outcome, status",
    [
        (_answer(400, {"error": {"message": f"cannot send to {CUSTOMER}"}}), "rejected", "failed"),
        (_answer(403, {"error": {"message": "no"}}), "rejected", "failed"),
        (_answer(500, {"error": {"message": "oops"}}), "no_answer", "unknown"),
        (_answer(503, {}), "no_answer", "unknown"),
        (httpx.ReadTimeout("timed out"), "no_answer", "unknown"),
        (httpx.ConnectError("refused"), "no_answer", "unknown"),
        (_answer(200, {"messaging_product": "whatsapp"}), "no_answer", "unknown"),
        (_answer(200, {"messages": [{"id": ""}]}), "no_answer", "unknown"),
        (RuntimeError("something else"), "no_answer", "unknown"),
    ],
    ids=["400", "403", "500", "503", "timeout", "connection", "no-messages", "empty-id", "unexpected"],
)
def test_each_answer_from_meta_is_kept_as_what_it_proves_and_sent_once(world, caplog, answer, outcome, status):
    _on_file(world["channel"], conversation_id=AUDIT_ID)
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=answer)) as post:
        result = _reply()

    assert post.call_count == 1
    assert result.status == status
    assert [call["outcome"] for call in world["report"].calls] == [outcome]
    assert _profile(world["channel"]).history == []
    assert CUSTOMER not in _shown(caplog, result)


def test_a_channel_not_found_sends_nothing_and_is_kept_failed(world):
    with patch.object(resolve, "channel_by_id", Mock(return_value=None)):
        result = _reply()

    world["meta"].assert_not_called()
    assert result.status == "failed"
    [reported] = world["report"].calls
    assert reported["outcome"] == "rejected"
    assert len(reported["audit_conversation_id"]) == 36


def test_a_channel_that_cannot_be_read_sends_nothing_and_is_kept_failed(world):
    failing = Mock(side_effect=resolve.ChannelUnavailable("cannot read the channel 7 (OperationalError)"))
    with patch.object(resolve, "channel_by_id", failing):
        result = _reply()

    world["meta"].assert_not_called()
    assert result.status == "failed"
    assert [call["outcome"] for call in world["report"].calls] == ["rejected"]


def test_no_channel_at_the_send_itself_is_kept_failed(world):
    with patch.object(whatsapp, "send_raw", Mock(side_effect=whatsapp.ChannelUnavailable("none"))) as send:
        result = _reply()

    assert send.call_count == 1
    assert result.status == "failed"


def test_a_message_that_cannot_be_built_is_kept_failed(world):
    with patch.object(whatsapp, "build_text_message", Mock(side_effect=whatsapp.UnsendableMessage("no"))):
        result = _reply()

    world["meta"].assert_not_called()
    assert result.status == "failed"
    assert [call["outcome"] for call in world["report"].calls] == ["rejected"]


@pytest.mark.parametrize(
    "answer, outcome, history",
    [(_answer(), "sent", [BODY]), (_answer(400, {"error": {"message": "no"}}), "rejected", [])],
    ids=["taken", "refused"],
)
def test_a_report_that_fails_is_answered_unknown_and_sent_once(world, caplog, answer, outcome, history):
    world["report"].error = replies.ReplyUnavailable("cannot report the reply (OperationalError, MySQL error 2013)")
    _on_file(world["channel"], conversation_id=AUDIT_ID)

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=answer)) as post:
        result = _reply()

    assert post.call_count == 1
    assert result.status == "unknown"
    assert [call["outcome"] for call in world["report"].calls] == [outcome]
    assert "ReplyUnavailable" in caplog.text
    # Taken by Meta, the customer has it: so does the history.
    assert [m.content for m in _profile(world["channel"]).history] == history


def test_the_report_is_given_a_moment_read_after_sending(world):
    order = []
    world["meta"].side_effect = lambda *a, **k: (order.append("sent"), _answer()(*a, **k))[1]
    sending._now.side_effect = lambda: (order.append("now"), LATER)[1]

    _reply()

    assert order == ["sent", "now"]


# -- nothing sent ----------------------------------------------------------------------------------


def test_a_conversation_not_seen_is_not_kept_or_sent(world):
    world["seen"].return_value = None

    result = _reply()

    assert (result.refused, result.summary) == ("conversation_not_found", None)
    assert world["record"].calls == []
    world["meta"].assert_not_called()


@pytest.mark.parametrize("reason", ["not_holder", "reply_pending", "reply_unknown", "key_taken", "actor_disabled"])
def test_a_refusal_of_records_is_answered_as_it_is_with_the_summary_read_again(world, reason):
    world["record"].answer = replies.Recorded(CONVERSATION, refused=reason, assignee_id=99, assigned_at=MORNING)
    world["seen"].side_effect = [_summary(), _summary(assignee=views.Named(99, "yi"))]

    result = _reply()

    assert (result.refused, result.status) == (reason, None)
    assert result.summary.assignee == views.Named(99, "yi")
    world["meta"].assert_not_called()
    assert world["report"].calls == []


def test_a_closed_window_is_not_sent(world):
    world["record"].row = _row(last_customer_message_at=NOW_MS - views.WINDOW)

    result = _reply()

    assert result.refused == "window_closed"
    world["meta"].assert_not_called()


@pytest.mark.parametrize(
    "template",
    [{"status": "disabled"}, {"purpose": "queue_reminder"}, {"channel_id": CHANNEL_ID + 1}],
    ids=["disabled", "not-for-replies", "another-channel"],
)
def test_a_template_not_available_is_not_sent(world, template):
    _with_template(world["record"], **template)

    result = _template()

    assert result.refused == "template_not_available"
    world["meta"].assert_not_called()


def test_a_channel_not_active_is_not_sent(world):
    with patch.object(outgoing, "channel_active", Mock(return_value=False)):
        result = _reply()

    assert result.refused == "channel_not_active"
    world["meta"].assert_not_called()


def test_the_same_key_sent_before_is_not_sent_again(world):
    world["record"].answer = replies.Recorded(
        CONVERSATION, status="sent", outbound_id=OUTBOUND, created_at=NOW_MS, assignee_id=JIA, assigned_at=MORNING
    )
    # Even with no channel to be had now.
    with patch.object(resolve, "channel_by_id", Mock(return_value=None)):
        result = _reply()

    assert (result.status, result.sent_before, result.outbound_id) == ("sent", True, OUTBOUND)
    world["meta"].assert_not_called()
    assert world["report"].calls == []


def test_a_database_error_reading_the_conversation_is_raised_and_nothing_sent(world):
    world["seen"].side_effect = views.ViewsUnavailable("cannot read the conversation's summary (OperationalError, MySQL error 2003)")

    with pytest.raises(views.ViewsUnavailable):
        _reply()

    assert world["record"].calls == []
    world["meta"].assert_not_called()


def test_a_database_error_keeping_the_reply_is_raised_and_nothing_sent(world):
    with patch.object(replies, "record", Mock(side_effect=replies.ReplyUnavailable("cannot record the reply"))):
        with pytest.raises(replies.ReplyUnavailable):
            _reply()

    world["meta"].assert_not_called()


def test_no_database_configured_is_a_reply_unavailable(world):
    with patch.object(tenancy_db, "runtime_engine", Mock(side_effect=tenancy_db.InstanceError("MYSQL_URL must be set"))):
        with pytest.raises(replies.ReplyUnavailable, match=r"InstanceError"):
            _reply()

    world["meta"].assert_not_called()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"text": None},
        {"key": ""},
        {"key": "k" * 65},
        {"viewer": views.Viewer(TENANT, JIA, "owner")},
    ],
)
def test_arguments_of_the_wrong_kind_are_raised_before_anything(world, kwargs):
    with pytest.raises((ValueError, TypeError)):
        _reply(**kwargs)

    world["seen"].assert_not_called()
    world["meta"].assert_not_called()


# -- the customer's record -----------------------------------------------------------------------


def test_a_customer_with_no_record_gets_one_with_the_audit_id_written_with_the_message(world):
    _reply()

    profile = _profile(world["channel"])
    [reported] = world["report"].calls
    assert profile is not None and profile.conversation_id == reported["audit_conversation_id"]
    assert reported["bot_id"] == ""
    assert [m.content for m in profile.history] == [BODY]


def test_a_record_with_no_audit_id_has_one_minted_and_saved_before_sending(world):
    _on_file(world["channel"], bot_id="retail")
    at_send = []
    world["meta"].side_effect = lambda *a, **k: (at_send.append(_profile(world["channel"]).conversation_id), _answer()(*a, **k))[1]

    _reply()

    [reported] = world["report"].calls
    assert at_send == [reported["audit_conversation_id"]]
    assert _profile(world["channel"]).conversation_id == reported["audit_conversation_id"]
    assert reported["bot_id"] == "retail"


def test_a_message_saved_while_sending_is_kept_too(world):
    _on_file(world["channel"], conversation_id=AUDIT_ID)

    def customer_writes(*args, **kwargs):
        with resolve.serving(world["channel"]):
            profile = user_store.get(CUSTOMER)
            profile.add_message("user", "hello?")
            user_store.save(profile)
        return _answer()(*args, **kwargs)

    world["meta"].side_effect = customer_writes
    _reply()

    assert [m.content for m in _profile(world["channel"]).history] == ["hello?", BODY]


@pytest.mark.parametrize("failing", ["get", "save"])
def test_a_record_that_cannot_be_read_or_written_still_answers_sent(world, caplog, failing):
    _on_file(world["channel"], conversation_id=AUDIT_ID)
    with patch.object(user_store, failing, Mock(side_effect=RuntimeError(f"cannot reach {CUSTOMER}"))):
        result = _reply()

    assert result.status == "sent"
    assert world["meta"].call_count == 1
    [reported] = world["report"].calls
    assert reported["outcome"] == "sent"
    assert len(reported["audit_conversation_id"]) == 36
    assert "RuntimeError" in caplog.text
    assert CUSTOMER not in _shown(caplog, result)


def test_a_summary_that_cannot_be_read_after_is_none_and_the_answer_stands(world, caplog):
    world["seen"].side_effect = [_summary(), views.ViewsUnavailable("cannot read (OperationalError, MySQL error 2013)")]

    result = _reply()

    assert (result.status, result.summary) == ("sent", None)
    assert "ViewsUnavailable" in caplog.text


# -- what is shown -------------------------------------------------------------------------------


def test_neither_the_customer_the_text_a_parameter_nor_the_key_is_logged_or_in_a_repr(world, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    _with_template(world["record"])
    results = []
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_answer(400, {"error": {"message": f"{CUSTOMER} {BODY}"}}))):
        results.append(_reply())
        results.append(_template())
    world["report"].error = RuntimeError(f"cannot write {BODY} for {CUSTOMER}")
    results.append(_reply())
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=httpx.ReadTimeout(f"no answer for {CUSTOMER}"))):
        results.append(_template())

    assert [result.status for result in results] == ["failed", "failed", "unknown", "unknown"]
    shown = _shown(caplog, *results)
    for secret in (CUSTOMER, BODY, "Aminah", "4471", KEY, FILLED):
        assert secret not in shown


# -- the CRM the channel is linked to (CHAT-TASK-099) -----------------------------------------------

CRM_JIA = "6f1e2d3c-4b5a-4968-8776-5a4b3c2d1e0f"
# The top half of the conversation's row: with the AI, a round begun by the reply, the round renewed by the report.
WITH_THE_AI = {"state": "ai", "via": None, "since": None, "last_human_at": None, "expires_at": None, "hold": 0,
               "round_no": 0}
BEGUN = {"state": "human", "via": "workbench", "since": NOW_MS, "last_human_at": NOW_MS,
         "expires_at": NOW_MS + timedelta(hours=2), "hold": 0, "round_no": 1}
RENEWED = {**BEGUN, "last_human_at": LATER, "expires_at": LATER + timedelta(hours=2)}


@pytest.fixture
def crm(world):
    """What the CRM is queued, in order with Meta's answer and the report; the replier bound to `CRM_JIA`."""
    order = []
    events = []

    def enqueue(event_type, who, **kwargs):
        order.append(event_type)
        events.append({"type": event_type, "who": who, "turn": resolve.turn_channel(), **kwargs})

    def meta_answers(*args, **kwargs):
        order.append("meta")
        return _answer()(*args, **kwargs)

    real_report = world["report"]

    def reporting(engine, **kwargs):
        order.append("report")
        return real_report(engine, **kwargs)

    world["meta"].side_effect = meta_answers
    with patch.object(crm_events, "enqueue", Mock(side_effect=enqueue)) as queued, \
            patch.object(replies, "report", reporting), \
            patch.object(crm_copy, "user_ref", Mock(return_value=CRM_JIA)) as user_ref:
        yield {"order": order, "events": events, "enqueue": queued, "user_ref": user_ref}


def _linked(world, *, begun=False, renewed=False):
    """A linked channel; the reply in the round going on, or (`begun`) beginning one; the report renewing it or not."""
    world["record"].linked = world["report"].linked = True
    world["record"].row = _row(**(WITH_THE_AI if begun else BEGUN))
    if begun:
        world["record"].after = _row(**BEGUN)
    if renewed:
        world["report"].before = _row(**BEGUN)
        world["report"].after = _row(**RENEWED)


def _of(crm, event_type) -> list:
    return [event for event in crm["events"] if event["type"] == event_type]


def test_a_text_on_a_linked_channel_is_queued_as_the_crms_workbench_reply(world, crm):
    _linked(world)

    result = _reply()

    assert result.status == "sent"
    [event] = crm["events"]
    assert event == {
        "type": "workbench_reply",
        "who": {"phone": CUSTOMER, "bsuid": None, "profile_name": None},
        "turn": world["channel"],
        "occurred_at": LATER.timestamp(),
        "key_id": CUSTOMER,
        "message": {"wa_message_id": MESSAGE_ID, "body": BODY},
        "crm_user_ref": CRM_JIA,
    }
    # The body is the one the report writes to chat_messages: the text kept.
    assert event["message"]["body"] == world["record"].kept
    crm["user_ref"].assert_called_once_with(ENGINE, tenant_id=TENANT, account_id=JIA)
    # Queued before the report, at the report's moment.
    assert crm["order"] == ["meta", "workbench_reply", "report"]
    assert world["report"].calls[0]["now"].timestamp() == event["occurred_at"]


def test_a_template_on_a_linked_channel_carries_its_filled_text_name_and_language(world, crm):
    _linked(world)
    _with_template(world["record"])

    assert _template().status == "sent"

    [event] = crm["events"]
    assert event["message"] == {"wa_message_id": MESSAGE_ID, "body": FILLED}
    assert event["template"] == {"name": "order_update", "language": "en"}
    assert "template" not in event["message"] and "crm_user_ref" not in event["message"]


def test_a_replier_bound_to_no_crm_user_is_pushed_as_none(world, crm):
    _linked(world)
    crm["user_ref"].return_value = None

    _reply()

    [event] = crm["events"]
    assert event["crm_user_ref"] is None


@pytest.mark.parametrize(
    "answer",
    [
        _answer(400, {"error": {"message": "no"}}),
        _answer(500, {"error": {"message": "oops"}}),
        httpx.ReadTimeout("timed out"),
        _answer(200, {"messaging_product": "whatsapp"}),
    ],
    ids=["refused", "5xx", "no-answer", "no-message-id"],
)
def test_a_reply_meta_did_not_take_with_an_id_is_not_pushed(world, crm, answer):
    _linked(world)
    world["meta"].side_effect = answer

    result = _reply()

    assert result.status in ("failed", "unknown")
    assert crm["events"] == []
    crm["user_ref"].assert_not_called()


def test_the_same_key_sent_before_is_not_pushed_again(world, crm):
    world["record"].answer = replies.Recorded(
        CONVERSATION, status="sent", outbound_id=OUTBOUND, created_at=NOW_MS, assignee_id=JIA, assigned_at=MORNING,
        linked=True,
    )

    assert _reply().sent_before

    assert crm["events"] == []


def test_a_report_that_fails_after_meta_took_it_is_pushed_all_the_same(world, crm):
    _linked(world)
    world["report"].error = replies.ReplyUnavailable("cannot report the reply (OperationalError, MySQL error 2013)")

    result = _reply()

    assert result.status == "unknown"
    assert [event["type"] for event in crm["events"]] == ["workbench_reply"]


def test_a_round_the_reply_began_is_pushed_before_meta_and_its_renewal_after_the_report(world, crm):
    _linked(world, begun=True, renewed=True)

    assert _reply().status == "sent"

    assert crm["order"] == ["handover_changed", "meta", "workbench_reply", "report", "handover_changed"]
    begun, renewed = _of(crm, "handover_changed")
    assert (begun["occurred_at"], begun["handover"]) == (
        NOW_MS.timestamp(), {"active": True, "expires_at": crm_events.utc((NOW_MS + timedelta(hours=2)).timestamp())}
    )
    assert (renewed["occurred_at"], renewed["handover"]) == (
        LATER.timestamp(), {"active": True, "expires_at": crm_events.utc((LATER + timedelta(hours=2)).timestamp())}
    )
    assert {event["turn"] for event in crm["events"]} == {world["channel"]}


def test_a_round_the_reply_began_is_pushed_though_the_message_did_not_go(world, crm):
    _linked(world, begun=True)
    world["meta"].side_effect = _answer(400, {"error": {"message": "no"}})

    assert _reply().status == "failed"

    assert [event["type"] for event in crm["events"]] == ["handover_changed"]


def test_a_round_begun_with_no_channel_to_be_had_is_not_pushed_and_is_a_warning(world, crm, caplog):
    _linked(world, begun=True)

    with patch.object(resolve, "channel_by_id", Mock(return_value=None)):
        assert _reply().status == "failed"

    assert crm["events"] == []
    assert "handover_changed event is not pushed" in caplog.text


def test_a_reply_in_the_round_going_on_and_a_report_that_changed_no_takeover_push_the_reply_alone(world, crm):
    _linked(world)
    world["report"].before = world["report"].after = _row(**BEGUN)

    _reply()

    assert [event["type"] for event in crm["events"]] == ["workbench_reply"]


def test_nothing_is_pushed_or_read_for_a_channel_not_linked(world, crm):
    world["record"].row = _row(**WITH_THE_AI)
    world["record"].after = _row(**BEGUN)
    world["report"].before, world["report"].after = _row(**BEGUN), _row(**RENEWED)
    _with_template(world["record"])

    results = [_reply(), _template()]

    assert [result.status for result in results] == ["sent", "sent"]
    crm["enqueue"].assert_not_called()
    crm["user_ref"].assert_not_called()
    # The channel was read to send on, and only that.
    assert resolve.channel_by_id.call_count == 2


def test_a_queue_that_raises_changes_nothing_of_the_reply_and_logs_neither_the_customer_nor_the_text(world, crm, caplog):
    _linked(world, begun=True, renewed=True)
    crm["enqueue"].side_effect = RuntimeError(f"cannot queue {CUSTOMER}: {BODY}")

    result = _reply()

    assert (result.status, result.outbound_id) == ("sent", OUTBOUND)
    assert crm["enqueue"].call_count == 3
    assert [m.content for m in _profile(world["channel"]).history] == [BODY]
    shown = _shown(caplog, result)
    for secret in (CUSTOMER, BODY, MESSAGE_ID, KEY):
        assert secret not in shown


def test_no_workbench_username_goes_to_the_crm(world, crm):
    _linked(world, begun=True, renewed=True)

    _reply()

    assert len(crm["events"]) == 3
    for event in crm["events"]:
        assert "jia" not in repr({key: value for key, value in event.items() if key != "turn"})
        assert JIA not in event.values()
