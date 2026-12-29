"""The originals registered as messages come and go (CHAT-TASK-147, DESIGN_FULL_RECORD.md 4.1 M-3, M-7).

A customer's message, a colleague's echo from the phone and a file we sent,
each registered against the chat_messages row it was filed as. The audit log is
a real `AuditStore` on test_audit.py's fake connection, so the row ids are the
ones the inserts were given; `message_media.register` is a stand-in that keeps
what it was asked; Meta is `whatsapp.send_raw`, standing in. Numbers are
plainly examples.
"""
import dataclasses
import logging
from contextlib import contextmanager, nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.channels import echo
from app.config import settings
from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, crm_events, llm, media_arrival, message_media, outbox, whatsapp
from app.services.audit import AuditStore
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_message_arrival import _filed

PHONE = "60123450147"
BUSINESS = "60100000147"
REPLY = "We have 47 in stock."
NOW = datetime(2026, 12, 26, 10, 0, 0)
FILE = outbox.Attachment(media_id="1000000000000147", filename="price.pdf", caption="this month")

WORKBENCH = resolve.ResolvedChannel(
    id=1470,
    phone_number_id="3000001470",
    status="active",
    tenant_id=147,
    tenant_slug="tenant-147",
    tenant_status="active",
    app_id="1000001470",
    business_token="demo-token-1470",
    app_secret="demo-secret-1470",
    handover="workbench",
    reply_scope="everyone",
    coexistence=True,
)
INBOX = dataclasses.replace(WORKBENCH, handover="crm_inbox")
UNSET = dataclasses.replace(WORKBENCH, handover=None)

_seq = iter(range(1, 1_000_000))


def _message(kind: str, block, sender: str = PHONE) -> dict:
    return {"id": f"wamid.media.{next(_seq)}", "from": sender, "type": kind, kind: block}


def _text(body: str) -> dict:
    return _message("text", {"body": body})


def _image() -> dict:
    return _message("image", {"id": "1000000000000001", "mime_type": "image/jpeg", "caption": "this one"})


def _echo(kind: str, message_id: str | None = None, **block) -> dict:
    return {"from": BUSINESS, "to": PHONE, "id": message_id or f"wamid.echo.{next(_seq)}",
            "timestamp": "1760000200", "type": kind, **block}


def _echo_image(message_id: str | None = None) -> dict:
    return _echo("image", message_id, image={"id": "1000000000000002", "mime_type": "image/jpeg"})


def _customer(bot_id: str | None = "retail", channel=WORKBENCH):
    """The customer in a demo, on `channel`: records are kept per channel, and the bot answers one in a demo."""
    with resolve.serving(channel):
        profile = user_store.get_or_create(PHONE)
        profile.bot_id = bot_id
        user_store.save(profile)
        return profile


@pytest.fixture
def recording():
    """The shared audit log, pointed at a fake connection; no message's row left over after."""
    conn = FakeConnection()
    with patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)):
        yield conn
    audit.forget_arrival()


@pytest.fixture
def registered(monkeypatch):
    """What `message_media.register` was asked to write, in order."""
    calls = []

    def register(chat_message_id, channel, media, now):
        calls.append(SimpleNamespace(row=chat_message_id, channel=channel, media=media, now=now))
        return True

    monkeypatch.setattr(message_media, "register", register)
    monkeypatch.setattr(media_arrival, "clock", lambda: NOW)
    return calls


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", True)


@pytest.fixture(autouse=True)
def _no_last_message_written():
    """A workbench channel moves the conversation's last message on; there is no database here."""
    with patch.object(conversation_store, "message_at"):
        yield


@contextmanager
def _unread():
    """Nothing the AI downloads itself comes to anything; the model answers REPLY."""
    with patch.object(whatsapp_webhook, "_fetch_photo", return_value=None), \
            patch.object(whatsapp_webhook, "_fetch_document", return_value=None), \
            patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value=""), \
            patch.object(llm, "get_reply", return_value=REPLY):
        yield


def _arrive(message: dict, channel=WORKBENCH) -> list[dict]:
    with resolve.serving(channel), _unread():
        return dispatch_message(message)


def _rows(conn, role: str) -> list[dict]:
    return [row for row in _filed(conn) if row["role"] == role]


@pytest.fixture
def meta():
    """Meta taking every send but those `refuse` says no to; what it was given is `tried`, what it took `sent`."""
    state = SimpleNamespace(tried=[], sent=[], refuse=lambda payload: False)

    def send(payload, *args, **kwargs):
        state.tried.append(payload)
        if state.refuse(payload):
            raise whatsapp.WhatsAppSendError("WhatsApp refused a message (HTTP 400)")
        state.sent.append(payload)
        return Mock(json=Mock(return_value={"messages": [{"id": f"wamid.out.{next(_seq)}"}]}))

    with patch.object(whatsapp, "send_raw", side_effect=send), patch.object(whatsapp, "send_typing_indicator"), \
            patch.object(crm_events, "outbound"):
        yield state


def _a_reply_with(*left: outbox.Outgoing):
    def reply(*args, **kwargs):
        for item in left:
            outbox.add(item)
        return REPLY

    return patch.object(llm, "get_reply", side_effect=reply)


# --- the customer's -------------------------------------------------------------------------


ORIGINALS = [
    (lambda: _image(), message_media.Media("image", "1000000000000001", "image/jpeg", None)),
    (lambda: _message("video", {"id": "1000000000000003", "mime_type": "video/mp4"}),
     message_media.Media("video", "1000000000000003", "video/mp4", None)),
    (lambda: _message("audio", {"id": "1000000000000004", "mime_type": "audio/ogg; codecs=opus"}),
     message_media.Media("audio", "1000000000000004", "audio/ogg; codecs=opus", None)),
    (lambda: _message("document", {"id": "1000000000000005", "mime_type": "application/pdf",
                                   "filename": "quote.pdf", "caption": "check"}),
     message_media.Media("document", "1000000000000005", "application/pdf", "quote.pdf")),
    (lambda: _message("sticker", {"id": "1000000000000006", "mime_type": "image/webp"}),
     message_media.Media("sticker", "1000000000000006", "image/webp", None)),
]


@pytest.mark.parametrize(("made", "media"), ORIGINALS, ids=["photo", "video", "voice", "file", "sticker"])
def test_each_kind_with_an_original_is_registered_against_the_row_filed_on_arrival(
    recording, registered, on, made, media
):
    _customer()

    _arrive(made())

    [arrived] = _rows(recording, "user")
    [one] = registered
    assert (one.row, one.channel, one.media, one.now) == (arrived["id"], WORKBENCH, media, NOW)


@pytest.mark.parametrize(
    "made",
    [
        lambda: _text("ada stock?"),
        lambda: _message("location", {"name": "Pavilion KL", "latitude": 3.149, "longitude": 101.713}),
        lambda: {**_message("contacts", None), "contacts": [{"name": {"formatted_name": "Tan Mei Ling"}}]},
        lambda: _message("button", {"payload": "STOP", "text": "Stop promotions"}),
        lambda: _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Delivery?"}}),
    ],
    ids=["text", "location", "contact", "template button", "button"],
)
def test_a_message_with_no_original_registers_nothing(recording, registered, on, made):
    _customer()

    _arrive(made())

    assert len(_rows(recording, "user")) == 1
    assert registered == []


@pytest.mark.parametrize(
    "situation",
    [
        lambda: patch.object(session_store, "check_and_increment_daily_count", return_value=False),
        lambda: patch.object(whatsapp_webhook, "_person_has_it", return_value=True),
        nullcontext,
    ],
    ids=["over the cap", "with a colleague", "unreadable to the AI"],
)
def test_over_the_cap_with_a_colleague_or_unreadable_it_is_registered_all_the_same(
    recording, registered, on, situation
):
    _customer()

    with situation():
        _arrive(_image())

    [arrived] = _rows(recording, "user")
    assert [one.row for one in registered] == [arrived["id"]]


def test_registered_before_the_daily_cap_is_counted(recording, registered, on):
    _customer()
    order = []
    counted = session_store.check_and_increment_daily_count

    def count(key):
        order.append(("counted", len(registered)))
        return counted(key)

    with patch.object(session_store, "check_and_increment_daily_count", side_effect=count):
        _arrive(_image())

    assert order == [("counted", 1)]


def test_a_voice_note_heard_keeps_its_one_row_and_its_one_original(recording, registered, on):
    _customer()

    with resolve.serving(WORKBENCH), _unread(), \
            patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value="do you have helmets?"):
        dispatch_message(_message("audio", {"id": "1000000000000004", "mime_type": "audio/ogg"}))

    [arrived] = _rows(recording, "user")
    assert (arrived["content"], arrived["source"]) == ("do you have helmets?", audit.VOICE)
    assert [(one.row, one.media.kind) for one in registered] == [(arrived["id"], "audio")]


def test_a_repeated_message_is_registered_once(recording, registered, on):
    _customer()
    message = _image()

    _arrive(message)
    _arrive(message)

    assert len(registered) == 1


def test_a_row_not_written_on_arrival_has_no_original(registered, on):
    conn = FakeConnection(fail_on="INTO chat_messages")
    _customer()

    with patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)):
        _arrive(_image())

    assert registered == []


# --- a file we sent -------------------------------------------------------------------------


def test_a_file_the_ai_sent_is_registered_by_the_id_we_uploaded_it_as(recording, registered, on, meta):
    _customer()

    with _a_reply_with(FILE):
        whatsapp_webhook._handle_incoming_message(_text("price list please"), {}, WORKBENCH)

    [sent] = [row for row in _rows(recording, "assistant") if row["content"].startswith("[document]")]
    [one] = registered
    assert (one.row, one.channel, one.media) == (
        sent["id"],
        WORKBENCH,
        message_media.Media("document", FILE.media_id, None, "price.pdf"),
    )


def test_a_file_meta_refused_is_not_registered(recording, registered, on, meta):
    _customer()
    meta.refuse = lambda payload: payload.get("type") == "document"

    with _a_reply_with(FILE):
        whatsapp_webhook._handle_incoming_message(_text("price list please"), {}, WORKBENCH)

    assert [payload["type"] for payload in meta.tried] == ["text", "document"]
    assert [payload["type"] for payload in meta.sent] == ["text"]
    assert registered == []


# --- the colleague's, from the phone --------------------------------------------------------


@pytest.fixture
def crm():
    with patch.object(crm_events, "enqueue") as enqueue:
        yield enqueue


def test_a_photo_from_the_phone_is_registered_against_the_colleagues_line(recording, registered, on, crm):
    echo.handle(_echo_image(), WORKBENCH)

    [line] = _rows(recording, "assistant")
    assert (line["content"], line["source"]) == ("[photo]", audit.HUMAN)
    [one] = registered
    assert (one.row, one.channel, one.media) == (
        line["id"],
        WORKBENCH,
        message_media.Media("image", "1000000000000002", "image/jpeg", None),
    )


def test_an_echo_repeated_or_of_ours_is_not_registered(recording, registered, on, crm):
    repeated = _echo_image("wamid.echo.photo-twice")
    session_store.mark_sent(WORKBENCH, "wamid.echo.photo-ours")

    echo.handle(repeated, WORKBENCH)
    echo.handle(repeated, WORKBENCH)
    echo.handle(_echo_image("wamid.echo.photo-ours"), WORKBENCH)

    assert len(registered) == 1


@pytest.mark.parametrize(
    "made",
    [
        lambda: _echo("text", text={"body": "one moment"}),
        lambda: _echo("edit", edit={"original_message_id": "wamid.echo.0",
                                    "message": {"type": "text", "text": {"body": "RM 110"}}}),
    ],
    ids=["text", "edited text"],
)
def test_a_text_or_an_edit_from_the_phone_registers_nothing(recording, registered, on, crm, made):
    echo.handle(made(), WORKBENCH)

    assert _rows(recording, "assistant")
    assert registered == []


# --- switched off, or not the workbench -----------------------------------------------------


def _all_three(channel) -> None:
    """A customer's photo, a file the AI sent and a colleague's photo, each on `channel`."""
    _customer(channel=channel)
    with resolve.serving(channel), _unread():
        dispatch_message(_image())
    with _a_reply_with(FILE):
        whatsapp_webhook._handle_incoming_message(_text("price list please"), {}, channel)
    echo.handle(_echo_image(), channel)


@pytest.mark.parametrize(
    ("enabled", "channel"),
    [(False, WORKBENCH), (True, INBOX), (True, UNSET)],
    ids=["switched off", "the CRM inbox's", "no handover"],
)
def test_switched_off_or_not_the_workbench_nothing_is_registered(
    recording, registered, meta, crm, monkeypatch, enabled, channel
):
    monkeypatch.setattr(settings, "media_store_enabled", enabled)

    _all_three(channel)

    assert any(row["content"].startswith("[document]") for row in _rows(recording, "assistant"))
    assert registered == []


def test_switched_on_on_the_workbench_all_three_are_registered(recording, registered, on, meta, crm):
    _all_three(WORKBENCH)

    assert [one.media.kind for one in registered] == ["image", "document", "image"]


@pytest.mark.parametrize(
    ("row", "channel", "message"),
    [
        (None, WORKBENCH, _image()),
        (0, WORKBENCH, _image()),
        (True, WORKBENCH, _image()),
        (7, None, _image()),
        (7, WORKBENCH, {"type": "image", "image": {}}),
        (7, WORKBENCH, None),
    ],
    ids=["no row", "row zero", "not a number", "no channel", "no id", "nothing"],
)
def test_short_of_any_one_of_the_four_nothing_is_registered(registered, on, row, channel, message):
    assert media_arrival.original_of(row, channel, message) is None
    assert media_arrival.register(row, channel, message) is False
    assert registered == []


# --- a registering that fails changes nothing -----------------------------------------------


def _run(monkeypatch, mode: str) -> SimpleNamespace:
    """A photo the AI reads and answers with a file, on the workbench: what came of it, `mode` the originals'."""
    user_store.reset()
    session_store.reset()
    monkeypatch.setattr(settings, "media_store_enabled", mode != "off")
    if mode == "failing":
        monkeypatch.setattr(message_media, "register", Mock(side_effect=RuntimeError(f"no row for {PHONE}")))
    _customer()
    histories = []

    def reply(bot, profile, history, **kwargs):
        histories.append([(said.role, said.content) for said in history])
        outbox.add(FILE)
        return REPLY

    photo = {"id": "wamid.media.same", "from": PHONE, "type": "image",
             "image": {"id": "1000000000000001", "mime_type": "image/jpeg", "caption": "this one"}}
    sent = []

    def send(payload, *args, **kwargs):
        sent.append(dict(payload))
        return Mock(json=Mock(return_value={"messages": [{"id": "wamid.out.same"}]}))

    with patch.object(whatsapp_webhook, "_fetch_photo", return_value=llm.Image(data=b"jpeg", media_type="image/jpeg")), \
            patch.object(llm, "get_reply", side_effect=reply), \
            patch.object(whatsapp, "send_raw", side_effect=send), patch.object(whatsapp, "send_typing_indicator"), \
            patch.object(crm_events, "enqueue") as enqueue, patch.object(crm_events, "outbound") as outbound:
        whatsapp_webhook._handle_incoming_message(photo, {}, WORKBENCH)
    with resolve.serving(WORKBENCH):
        kept = [(said.role, said.content) for said in user_store.get(PHONE).history]

    return SimpleNamespace(
        sent=sent,
        histories=histories,
        kept=kept,
        enqueued=[(call.args, call.kwargs) for call in enqueue.call_args_list],
        outbound=[(call.args[0], dict(call.args[1])) for call in outbound.call_args_list],
    )


def _same(left: SimpleNamespace, right: SimpleNamespace) -> None:
    assert left.sent == right.sent
    assert left.histories == right.histories
    assert left.kept == right.kept
    assert left.enqueued == right.enqueued
    assert left.outbound == right.outbound


def test_a_registering_that_fails_answers_the_customer_as_if_nothing_were_registered(
    recording, monkeypatch, caplog
):
    off = _run(monkeypatch, "off")
    with caplog.at_level(logging.ERROR, logger=media_arrival.logger.name):
        failing = _run(monkeypatch, "failing")

    assert [payload["type"] for payload in off.sent] == ["text", "document"]
    _same(failing, off)
    errors = [record for record in caplog.records if record.name == media_arrival.logger.name]
    assert len(errors) == 2
    for record in errors:
        assert "RuntimeError" in record.getMessage()
        assert PHONE not in record.getMessage()


def test_registering_answers_the_customer_as_if_nothing_were_registered(recording, registered, monkeypatch):
    off = _run(monkeypatch, "off")
    kept = _run(monkeypatch, "on")

    _same(kept, off)
    assert [one.media.kind for one in registered] == ["image", "document"]


# --- the row's id ---------------------------------------------------------------------------


def test_record_message_gives_the_rows_id_and_none_when_there_is_none(recording):
    assert audit.record_message("assistant", "outside a turn") is None

    profile = _customer()
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        arrived = audit.arrive("[photo]", audit.IMAGE, rewrite=False)
        assert arrived is not None
        assert audit.record_message("user", "[photo]", audit.IMAGE) == arrived
        replied = audit.record_message("assistant", REPLY)
    finally:
        audit.close()

    assert [row["id"] for row in _filed(recording)] == [arrived, replied]
