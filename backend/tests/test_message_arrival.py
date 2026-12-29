"""Every customer message filed the moment it arrives (DESIGN_FULL_RECORD F-1 to F-4, CHAT-TASK-143).

A real `AuditStore` against test_audit.py's fake connection, so what reaches
the table is read back as it would stand: each INSERT with every UPDATE of it
applied (`_filed`). The last tests run the same against a real MySQL.
"""
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, crm_events, llm, whatsapp
from app.services.audit import AuditStore
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import realestate
from app.workbench import answering, followup, intake
from tests.test_audit import URL, FakeConnection
from tests.test_migrations import empty, migrate

PHONE = "60123450143"
REPLY = "We have 47 in stock."
MENU_LINE = "[list] 欢迎！想试哪一种 AI 客服？\nWelcome! Which AI assistant would you like to try?"
BOOKED = "I've booked a viewing of Unit 12-3 for Friday at 3pm."

COLUMNS = (
    "conversation_id", "key_id", "channel", "bot_id", "role", "content", "source", "created_at",
    "tenant_id", "channel_id", "customer_ref",
)

_seq = iter(range(1, 1_000_000))


def _message(kind: str, block, phone: str = PHONE) -> dict:
    return {"id": f"wamid.arrival.{phone}.{next(_seq)}", "from": phone, "type": kind, kind: block}


def _text(body: str, phone: str = PHONE) -> dict:
    return _message("text", {"body": body}, phone)


def _customer(bot_id: str | None = "retail", phone: str = PHONE):
    profile = user_store.get_or_create(phone)
    profile.bot_id = bot_id
    user_store.save(profile)
    return profile


def _filed(conn: FakeConnection) -> list[dict]:
    """The chat_messages rows as they stand: each INSERT, every UPDATE of it applied in order.

    Row ids are counted as the fake cursor counts them, one per INSERT into any table.
    """
    rows: dict[int, dict] = {}
    next_id = 0
    for sql, params in conn.statements:
        if sql.startswith("INSERT"):
            next_id += 1
            if "INTO chat_messages" in sql:
                rows[next_id] = {"id": next_id, **dict(zip(COLUMNS, params))}
        elif sql.startswith("UPDATE chat_messages"):
            assignments = sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0]
            columns = [each.split("=")[0].strip() for each in assignments.split(",")]
            *values, row_id, key_id = params
            row = rows.get(row_id)
            if row is not None and row["key_id"] == key_id:
                row.update(zip(columns, values))
    return list(rows.values())


def _lines(conn: FakeConnection) -> list[tuple[str, str, str]]:
    return [(row["role"], row["content"], row["source"]) for row in _filed(conn)]


def _said(sent: list[dict]) -> list[str]:
    return [crm_events.outbound_body(payload) for payload in sent]


def _is_only(sent: list[dict], line) -> bool:
    """Whether `sent` is `line` alone, in whichever language it was picked in."""
    return _said(sent) in ([line.zh], [line.en], [line.ms], [line.pick(None)])


@pytest.fixture
def recording():
    """The shared audit log, pointed at a fake connection; no message's row left over after."""
    conn = FakeConnection()
    with patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)):
        yield conn
    audit.forget_arrival()


@contextmanager
def _a_reply(text: str = REPLY):
    with patch.object(llm, "get_reply", return_value=text) as get_reply:
        yield get_reply


def _over_the_cap():
    return patch.object(session_store, "check_and_increment_daily_count", return_value=False)


def _a_colleague_has_it():
    return patch.object(whatsapp_webhook, "_person_has_it", return_value=True)


# --- each kind, one row as the design's table says --------------------------


KINDS = [
    (lambda: _text("  ada stock?  "), ("  ada stock?  ", "text")),
    (lambda: _message("image", {"id": "m-1", "caption": "this one"}), ("[photo] this one", "image")),
    (lambda: _message("video", {"id": "m-2", "caption": "the noise"}), ("[video] the noise", "video")),
    (
        lambda: _message("document", {"id": "m-3", "filename": "quote.pdf", "caption": "check"}),
        ("[document] quote.pdf check", "document"),
    ),
    (lambda: _message("audio", {"id": "m-4", "mime_type": "audio/ogg"}), ("[voice]", "voice")),
    (lambda: _message("sticker", {"id": "m-5"}), ("[sticker]", "sticker")),
    (
        lambda: _message("location", {"name": "Pavilion KL", "address": "168 Jalan Bukit Bintang",
                                      "latitude": 3.149, "longitude": 101.713}),
        ("[location] Pavilion KL | 168 Jalan Bukit Bintang | 3.149, 101.713", "location"),
    ),
    (
        lambda: {**_message("contacts", None), "contacts": [
            {"name": {"formatted_name": "Tan Mei Ling"}, "phones": [{"phone": "+60 12-345 6789"}]}
        ]},
        ("[contact] Tan Mei Ling +60 12-345 6789", "contacts"),
    ),
    (
        lambda: _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Delivery?"}}),
        ("Delivery?", "interactive"),
    ),
    (
        lambda: _message("interactive", {"type": "list_reply", "list_reply": {"id": "sku:12", "title": "TWS Pro"}}),
        ("TWS Pro", "interactive"),
    ),
    (lambda: _message("button", {"payload": "STOP", "text": "Stop promotions"}), ("Stop promotions", "interactive")),
    (
        lambda: _message("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}}),
        ("[form]", "interactive"),
    ),
    (lambda: _message("reaction", {"message_id": "wamid.ours", "emoji": "\N{THUMBS UP SIGN}"}),
     ("[reaction] \N{THUMBS UP SIGN}", "reaction")),
    (lambda: _message("order", {"catalog_id": "1"}), ("[unsupported]", "other")),
]
KIND_IDS = [
    "text", "photo", "video", "document", "voice", "sticker", "location", "contact", "button", "list row",
    "template button", "form", "reaction", "unknown",
]


@pytest.mark.parametrize(("made", "line"), KINDS, ids=KIND_IDS)
def test_over_the_cap_every_kind_is_one_row_and_the_cap_is_still_said(recording, made, line):
    heard = Mock(return_value="never heard")
    with _over_the_cap(), patch.object(whatsapp_webhook, "_transcribe_voice_note", heard):
        _customer()
        sent = dispatch_message(made())

    assert _lines(recording) == [("user", *line)]
    assert _is_only(sent, whatsapp_webhook.RATE_LIMIT_MESSAGE)
    # Whisper is paid by the minute: a voice note over the cap is not heard.
    heard.assert_not_called()


@pytest.mark.parametrize(
    "made",
    [
        lambda: _message("system", {"body": "The customer changed their number.", "type": "user_changed_number"}),
        lambda: _message("reaction", {"message_id": "wamid.ours", "emoji": ""}),
    ],
    ids=["system", "reaction taken back"],
)
def test_a_notice_and_a_reaction_taken_back_file_nothing_but_the_menu_they_were_shown(recording, made):
    _customer(bot_id=None)

    sent = dispatch_message(made())

    assert len(sent) == 1 and sent[0]["interactive"]["type"] == "list"
    assert _lines(recording) == [("assistant", MENU_LINE, "text")]


@pytest.mark.parametrize(
    "made",
    [
        lambda: _message("system", {"body": "The customer changed their number.", "type": "user_changed_number"}),
        lambda: _message("reaction", {"message_id": "wamid.ours"}),
    ],
    ids=["system", "reaction taken back"],
)
def test_a_notice_or_a_reaction_taken_back_makes_no_record_for_a_stranger(recording, made):
    with _over_the_cap():
        dispatch_message(made())

    assert _lines(recording) == []
    assert user_store.get(PHONE) is None


@pytest.mark.parametrize(
    ("made", "patched", "said", "line"),
    [
        (
            lambda: _message("audio", {"id": "m-4"}),
            ("_transcribe_voice_note", ""),
            whatsapp_webhook.VOICE_UNREADABLE_MESSAGE,
            ("[voice]", "voice"),
        ),
        (
            lambda: _message("image", {"id": "m-1", "caption": "this one"}),
            ("_fetch_photo", None),
            whatsapp_webhook.IMAGE_UNREADABLE_MESSAGE,
            ("[photo] this one", "image"),
        ),
        (
            lambda: _message("document", {"id": "m-3", "filename": "price.xlsx"}),
            ("_fetch_document", None),
            whatsapp_webhook.DOCUMENT_UNREADABLE_MESSAGE,
            ("[document] price.xlsx", "document"),
        ),
    ],
    ids=["voice", "photo", "document"],
)
def test_what_could_not_be_read_is_one_row_and_the_apology_is_still_said(recording, made, patched, said, line):
    name, value = patched
    with patch.object(whatsapp_webhook, name, return_value=value), _a_reply() as get_reply:
        _customer()
        sent = dispatch_message(made())

    assert _lines(recording) == [("user", *line)]
    assert _is_only(sent, said)
    get_reply.assert_not_called()


# --- a colleague has it -----------------------------------------------------


@pytest.mark.parametrize(
    ("made", "line"),
    [
        (lambda: _message("sticker", {"id": "m-5"}), ("[sticker]", "sticker")),
        (
            lambda: _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Delivery?"}}),
            ("Delivery?", "interactive"),
        ),
        (
            lambda: _message("location", {"address": "168 Jalan Bukit Bintang"}),
            ("[location] 168 Jalan Bukit Bintang", "location"),
        ),
    ],
    ids=["sticker", "button", "location"],
)
def test_with_a_colleague_a_sticker_a_tap_and_a_location_are_one_row_and_the_bot_says_nothing(recording, made, line):
    with _a_colleague_has_it(), _a_reply() as get_reply:
        _customer()
        sent = dispatch_message(made())

    assert sent == []
    get_reply.assert_not_called()
    assert _lines(recording) == [("user", *line)]


def test_with_a_colleague_a_form_is_the_sentence_it_booked_on_the_record_and_not_in_the_history(recording):
    form = _message("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}})
    with _a_colleague_has_it(), patch.object(realestate, "book_from_form", return_value=BOOKED) as booked, \
            _a_reply() as get_reply:
        _customer()
        sent = dispatch_message(form)

    assert sent == []
    get_reply.assert_not_called()
    booked.assert_called_once()
    assert _lines(recording) == [("user", BOOKED, "interactive")]
    assert user_store.get(PHONE).history == []


# --- one row for a message answered -----------------------------------------


def test_a_text_answered_is_one_row_and_the_reply(recording):
    with _a_reply():
        _customer()
        dispatch_message(_text("ada stock?"))

    assert _lines(recording) == [("user", "ada stock?", "text"), ("assistant", REPLY, "text")]
    # The customer's row written once, then moved onto the turn: no second INSERT for it.
    assert len(recording.writes("chat_messages")) == 2


def test_a_voice_note_is_its_marker_and_then_the_same_row_in_words(recording):
    with patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value="ada stock?"), _a_reply():
        _customer()
        dispatch_message(_message("audio", {"id": "m-4"}))

    [(_sql, first), _assistant] = recording.writes("chat_messages")
    assert (first[4], first[5], first[6]) == ("user", "[voice]", "voice")
    assert _lines(recording) == [("user", "ada stock?", "voice"), ("assistant", REPLY, "text")]


def test_a_form_the_bot_answers_is_the_same_row_in_the_sentence_it_booked(recording):
    form = _message("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}})
    with patch.object(realestate, "book_from_form", return_value=BOOKED), _a_reply():
        _customer()
        dispatch_message(form)

    [(_sql, first), _assistant] = recording.writes("chat_messages")
    assert first[5] == "[form]"
    assert _lines(recording) == [("user", BOOKED, "interactive"), ("assistant", REPLY, "text")]


def test_a_tapped_quick_question_keeps_its_title_and_the_model_still_reads_the_question(recording):
    seen = {}

    def reply(bot, profile, history, image=None, document=None, used=None):
        seen["said"] = history[-1].content
        return REPLY

    tap = _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Delivery?"}})
    with patch.object(llm, "get_reply", side_effect=reply):
        _customer()
        dispatch_message(tap)

    assert seen["said"] == whatsapp_webhook._resolve_quick_question("retail", "qq:0")
    assert _lines(recording)[0] == ("user", "Delivery?", "interactive")


def test_a_location_from_someone_yet_to_pick_a_demo_keeps_its_address(recording):
    _customer(bot_id=None)

    dispatch_message(_message("location", {"name": "Pavilion KL", "address": "168 Jalan Bukit Bintang"}))

    assert _lines(recording) == [
        ("user", "[location] Pavilion KL | 168 Jalan Bukit Bintang", "location"),
        ("assistant", MENU_LINE, "text"),
    ]


# --- the conversation and the demo the row is under --------------------------


def test_the_row_follows_the_demo_picked(recording):
    _customer(bot_id=None)

    dispatch_message(_message("interactive", {"type": "list_reply", "list_reply": {"id": "retail", "title": "Retail 零售"}}))

    [(_sql, first), *_greeting] = recording.writes("chat_messages")
    assert first[3] == "", "filed before the pick"
    [picked, *_] = _filed(recording)
    assert (picked["content"], picked["bot_id"]) == ("Retail 零售", "retail")
    assert picked["conversation_id"] == user_store.get(PHONE).conversation_id


def test_the_row_of_menu_opens_the_new_conversation(recording):
    profile = _customer()
    profile.conversation_id = "conversation-before"
    user_store.save(profile)

    dispatch_message(_text("menu"))

    [(_sql, first), _menu] = recording.writes("chat_messages")
    assert first[0] == "conversation-before"
    after = user_store.get(PHONE).conversation_id
    assert after and after != "conversation-before"
    assert [(row["content"], row["conversation_id"]) for row in _filed(recording)] == [
        ("menu", after), (MENU_LINE, after)
    ]


def _with_tools(text: str = REPLY):
    """`llm.get_reply`, standing in: one tool call and one bill, filed against the turn, then `text`."""

    def reply(bot, profile, history, image=None, document=None, used=None):
        audit.record_tool_call(tool="erp_search_sku", tool_use_id="tu_1")
        audit.record_usage(
            model="m", input_tokens=1, output_tokens=1, cache_write_tokens=0, cache_read_tokens=0, cost_myr=0.0
        )
        return text

    return patch.object(llm, "get_reply", side_effect=reply)


def test_the_tool_calls_and_usage_hang_off_the_row(recording):
    with _with_tools():
        _customer()
        dispatch_message(_text("ada stock?"))

    [user, _reply] = _filed(recording)
    [(_sql, call)] = recording.writes("tool_calls")
    [(_sql, usage)] = recording.writes("model_usage")
    assert call[2] == usage[2] == user["id"]


ASSIGNING = resolve.ResolvedChannel(
    id=1430,
    phone_number_id="3000001430",
    status="active",
    tenant_id=143,
    tenant_slug="tenant-143",
    tenant_status="active",
    app_id="1000000143",
    business_token="demo-token-1430",
    app_secret="demo-secret-1430",
    handover="workbench",
    reply_scope="everyone",
    assignment_enabled=True,
)


def test_a_person_asked_for_and_not_had_is_answered_with_the_tools_on_the_row(recording):
    """CHAT-TASK-068's void second step in the queue: the bot answers a message filed already (`filed`)."""
    readings = [answering.Reading(answering.NO_ROUND, conversation_id=7, round_no=1, round_origin="customer"),
                answering.Reading(answering.QUEUED, conversation_id=7, round_no=1, round_origin="customer")]
    read = Mock(side_effect=lambda *args, **kwargs: readings.pop(0) if len(readings) > 1 else readings[0])
    started = intake.Answer(intake.STARTED, conversation_id=7, round_no=1)
    void = intake.Answer(intake.VOID, None, True, conversation_id=7, round_no=1)
    with resolve.serving(ASSIGNING), patch.object(answering, "read", read), \
            patch.object(conversation_store, "message_at"), \
            patch.object(tenancy_db, "runtime_engine", return_value="engine"), \
            patch.object(followup, "remind"), \
            patch.object(intake, "ask", return_value=started), \
            patch.object(intake, "after_asking", return_value=void), _with_tools() as get_reply:
        _customer()
        sent = dispatch_message(_text("I want to speak to a human"))

    get_reply.assert_called_once()
    assert _said(sent) == [REPLY]
    [user, reply] = _filed(recording)
    assert (user["role"], user["content"], reply["content"]) == ("user", "I want to speak to a human", REPLY)
    [(_sql, call)] = recording.writes("tool_calls")
    [(_sql, usage)] = recording.writes("model_usage")
    assert call[2] == usage[2] == user["id"]


def test_one_message_s_row_is_not_moved_by_the_next_nor_by_the_web_chat(recording):
    with _a_reply():
        _customer()
        dispatch_message(_text("first"))
        dispatch_message(_text("second"))

    audit.begin(conversation_id="web-1", key_id=PHONE, channel=audit.WEB, bot_id="retail")
    try:
        audit.record_message("user", "from the web")
    finally:
        audit.close()

    assert _lines(recording) == [
        ("user", "first", "text"),
        ("assistant", REPLY, "text"),
        ("user", "second", "text"),
        ("assistant", REPLY, "text"),
        ("user", "from the web", "text"),
    ]
    assert _filed(recording)[-1]["channel"] == audit.WEB
    # Each message's UPDATE is its own row's.
    updated = [params[-2] for sql, params in recording.statements if sql.startswith("UPDATE")]
    assert updated == [1, 3]


# --- a write that fails -----------------------------------------------------


class _Connections:
    """`connect`, standing in: each call the next of `given`, the last one for every call after."""

    def __init__(self, *given: FakeConnection):
        self.given = list(given)
        self.calls = 0

    def __call__(self, dsn):
        self.calls += 1
        return self.given.pop(0) if len(self.given) > 1 else self.given[0]


def test_a_first_write_that_fails_is_tried_again_on_a_new_connection(caplog):
    stale, fresh = FakeConnection(fail_on="INTO chat_messages"), FakeConnection()
    connect = _Connections(stale, fresh)
    with patch.object(audit, "audit_store", AuditStore(URL, connect=connect)), _a_reply(), \
            caplog.at_level(logging.WARNING):
        _customer()
        dispatch_message(_text("ada stock?"))

    assert connect.calls == 2
    assert _lines(fresh) == [("user", "ada stock?", "text"), ("assistant", REPLY, "text")]
    assert not [r for r in caplog.records if r.name == "app.services.audit"]


def test_failing_twice_the_log_stops_for_half_a_minute_and_the_customer_is_answered(caplog):
    down = FakeConnection(fail_on="INTO chat_messages")
    connect = _Connections(down)
    store = AuditStore(URL, connect=connect)
    with patch.object(audit, "audit_store", store), _a_reply(), caplog.at_level(logging.WARNING):
        _customer()
        sent = dispatch_message(_text("ada stock?"))
        assert connect.calls == 2
        # Stopped: the next message is not tried at all, and is answered all the same.
        again = dispatch_message(_text("still there?"))
        assert connect.calls == 2

    assert _said(sent) == _said(again) == [REPLY]
    assert down.writes("chat_messages") == []
    [line] = [r for r in caplog.records if r.name == "app.services.audit" and r.levelno == logging.ERROR]
    assert line.args == ("RuntimeError",)
    assert PHONE not in line.getMessage()
    assert "ada stock" not in line.getMessage()
    # `_go_offline`'s own line, once.
    assert len([r for r in caplog.records if r.name == "app.services.audit" and r.levelno == logging.WARNING]) == 1

    # Half a minute later the next message is filed as ever.
    up = FakeConnection()
    connect.given = [up]
    later = SimpleNamespace(time=lambda: 9e9)
    with patch.object(audit, "audit_store", store), patch.object(audit, "time", later), _a_reply():
        dispatch_message(_text("hello again"))

    assert _lines(up) == [("user", "hello again", "text"), ("assistant", REPLY, "text")]


def test_a_failure_anywhere_in_filing_is_a_line_without_the_customer_and_the_message_is_answered(recording, caplog):
    with patch.object(audit, "arrive", side_effect=RuntimeError(f"cannot file {PHONE}")), _a_reply(), \
            caplog.at_level(logging.ERROR, logger=whatsapp_webhook.logger.name):
        _customer()
        sent = dispatch_message(_text("ada stock?"))

    assert _said(sent) == [REPLY]
    [line] = [r for r in caplog.records if "on arrival" in r.getMessage()]
    assert line.args == ("RuntimeError",)
    assert PHONE not in line.getMessage()
    # Inserted by the turn, as before there was a row filed on arrival.
    assert _lines(recording) == [("user", "ada stock?", "text"), ("assistant", REPLY, "text")]


def test_the_insert_after_a_failed_arrival_has_the_arrivals_words(recording):
    """F-3: a tap's row is its title on the turn's own insert too, not the sentence the model reads."""
    tap = _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Delivery?"}})
    with patch.object(audit.audit_store, "record_arrival", Mock(return_value=None)) as tried, _a_reply():
        _customer()
        dispatch_message(tap)

    tried.assert_called_once()
    assert _lines(recording)[0] == ("user", "Delivery?", "interactive")
    assert len(recording.writes("chat_messages")) == 2


# --- a stranger -------------------------------------------------------------


STRANGER = "60123450144"


def test_a_stranger_who_only_saw_the_menu_has_their_words_the_menu_and_a_record(recording):
    contact = {"wa_id": STRANGER, "user_id": "MY.1430000000000000001", "profile": {"name": "Mei"}}
    seen = {}

    def reply(bot, profile, history, image=None, document=None, used=None):
        seen["history"] = [m.content for m in history]
        return REPLY

    with patch.object(llm, "get_reply", side_effect=reply):
        dispatch_message(_text("hi", STRANGER), contact)
        on_file = user_store.get(STRANGER)
        dispatch_message(_message("interactive", {"type": "list_reply", "list_reply": {"id": "retail"}}, STRANGER),
                         contact)
        dispatch_message(_text("ada stock?", STRANGER), contact)

    assert _lines(recording)[:2] == [("user", "hi", "text"), ("assistant", MENU_LINE, "text")]
    assert (on_file.phone, on_file.user_id, on_file.username) == (STRANGER, "MY.1430000000000000001", "Mei")
    assert on_file.conversation_id
    assert {row["conversation_id"] for row in _filed(recording)[:2]} == {on_file.conversation_id}
    assert on_file.history == []
    # The model is handed what it always was: nothing of the menu stage.
    assert seen["history"][-1] == "ada stock?"
    assert "hi" not in seen["history"]


def test_the_crm_is_told_what_it_was_and_the_strangers_reply_names_them_as_their_message_does():
    contact = {"wa_id": STRANGER, "user_id": "MY.1430000000000000001", "profile": {"name": "Mei"}}
    sent = Mock(return_value=Mock(json=Mock(return_value={"messages": [{"id": "wamid.out.1"}]})))
    with patch.object(crm_events, "enabled", return_value=True), \
            patch.object(crm_events, "_not_the_crms", return_value=False), \
            patch.object(crm_events, "enqueue") as told, \
            patch.object(whatsapp, "send_typing_indicator"), patch.object(whatsapp, "send_raw", sent):
        whatsapp_webhook._handle_incoming_message(_text("hi", STRANGER), contact)

    assert [call.args[0] for call in told.call_args_list] == ["customer_message", "ai_reply"]
    asked, answered = told.call_args_list
    assert asked.kwargs["message"]["body"] == "hi"
    assert answered.kwargs["message"]["body"] == MENU_LINE
    assert asked.args[1] == answered.args[1] == {
        "phone": STRANGER, "bsuid": "MY.1430000000000000001", "profile_name": "Mei"
    }


# --- against MySQL ----------------------------------------------------------


@pytest.fixture
def mysql_log(mysql_url, monkeypatch):
    """The audit log on a real MySQL with the tables the migrations build, nothing in them."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo", target="0003")
    store = AuditStore(mysql_url)
    with resolve.serving(None), patch.object(audit, "audit_store", store):
        yield store
    audit.forget_arrival()
    audit.close()


def _turn_of(conversation_id: str, bot_id: str):
    audit.begin(conversation_id=conversation_id, key_id=PHONE, channel=audit.WHATSAPP, bot_id=bot_id)


@pytest.mark.integration
def test_on_mysql_filed_then_updated_is_one_row_with_the_later_words(mysql_log):
    _turn_of("conversation-arrived", "")
    audit.arrive("[voice]", audit.VOICE, rewrite=True)
    audit.close()

    _turn_of("conversation-later", "retail")
    audit.record_message("user", "ada stock?", audit.VOICE)
    first = audit.current().message_id
    audit.close()
    # The same words again: MySQL counts no row changed, and it is still that row.
    _turn_of("conversation-later", "retail")
    audit.record_message("user", "ada stock?", audit.VOICE)
    second = audit.current().message_id
    audit.close()

    rows = AuditStore(mysql_log._url).query(
        "SELECT id, conversation_id, bot_id, role, content, source FROM chat_messages"
    )
    assert rows == [{
        "id": first, "conversation_id": "conversation-later", "bot_id": "retail",
        "role": "user", "content": "ada stock?", "source": "voice",
    }]
    assert second == first


@pytest.mark.integration
def test_on_mysql_a_row_kept_as_filed_is_one_row_under_the_later_conversation(mysql_log):
    _turn_of("conversation-arrived", "")
    audit.arrive("[location] 168 Jalan Bukit Bintang", audit.LOCATION, rewrite=False)
    audit.close()

    _turn_of("conversation-arrived", "")
    audit.record_message("user", "[location]", audit.TEXT)
    unchanged = audit.current().message_id
    audit.close()

    rows = AuditStore(mysql_log._url).query("SELECT id, conversation_id, content, source FROM chat_messages")
    assert rows == [{
        "id": unchanged, "conversation_id": "conversation-arrived",
        "content": "[location] 168 Jalan Bukit Bintang", "source": "location",
    }]
