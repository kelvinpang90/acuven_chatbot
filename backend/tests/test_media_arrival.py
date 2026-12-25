"""Originals registered where a message with a file is filed (CHAT-TASK-147, DESIGN_FULL_RECORD.md 4.1 M-3, M-7).

The three places -- a customer's message on arrival, a file the AI sent once
Meta has it, a colleague's from the phone -- against a real `AuditStore` on
test_audit.py's fake connection, so the row an original is registered against
is the row the table would have. `message_media.register` is a Mock: what it
writes is tests/test_message_media_db.py's, and tests/test_media_arrival_db.py
runs the whole way on a real MySQL. Numbers and ids are plainly examples.
"""
import dataclasses
import logging
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

import pytest

from app.channels import echo
from app.config import settings
from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, crm_events, llm, media_arrival, message_media, outbox, whatsapp, whatsapp_media
from app.services.audit import AuditStore
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_message_arrival import _a_colleague_has_it, _filed, _is_only, _message, _over_the_cap, _text

PHONE = "60123450147"
REPLY = "We have 47 in stock."
SPOKEN = "ada stock?"

WORKBENCH = resolve.ResolvedChannel(
    id=147,
    phone_number_id="3000000147",
    status="active",
    tenant_id=147,
    tenant_slug="tenant-147",
    tenant_status="active",
    app_id="1000000147",
    business_token="demo-token-147",
    app_secret="demo-secret-147",
    handover=conversation_store.WORKBENCH,
    reply_scope="everyone",
    coexistence=True,
)
CRM_INBOX = dataclasses.replace(WORKBENCH, handover="crm_inbox")
NO_HANDOVER = dataclasses.replace(WORKBENCH, handover=None)


@pytest.fixture
def conn():
    """The shared audit log on a fake connection; the conversation's moment and Meta's downloads stood in for."""
    conn = FakeConnection()
    with patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(conversation_store, "message_at"), \
            patch.object(whatsapp_media, "fetch_media", side_effect=whatsapp_media.MediaError("not in a test")), \
            patch.object(llm, "get_reply", return_value=REPLY):
        yield conn
    audit.forget_arrival()


@pytest.fixture
def registered(monkeypatch):
    """MEDIA_STORE_ENABLED on, and every row `message_media.register` was asked to write."""
    monkeypatch.setattr(settings, "media_store_enabled", True)
    with patch.object(message_media, "register", return_value=True) as register:
        yield register


def _customer(channel=WORKBENCH, bot_id="retail", phone=PHONE):
    with resolve.serving(channel):
        profile = user_store.get_or_create(phone)
        profile.bot_id = bot_id
        user_store.save(profile)


def _dispatch(message, channel=WORKBENCH) -> list[dict]:
    with resolve.serving(channel):
        return dispatch_message(message)


def _row_of(conn, content: str) -> int:
    [row_id] = [row["id"] for row in _filed(conn) if row["content"] == content]
    return row_id


def _one(registered):
    """The one registration: its row, channel and original."""
    registered.assert_called_once_with(ANY, ANY, ANY, ANY)
    row_id, channel, media, _now = registered.call_args.args
    return row_id, channel, media


# --- a customer's ----------------------------------------------------------------------------


CARRYING = [
    (_message("image", {"id": "147001", "mime_type": "image/jpeg"}, PHONE), "[photo]",
     message_media.Media("image", "147001", "image/jpeg", None)),
    (_message("video", {"id": "147002", "mime_type": "video/mp4", "caption": "the noise"}, PHONE),
     "[video] the noise", message_media.Media("video", "147002", "video/mp4", None)),
    (_message("audio", {"id": "147003", "mime_type": "audio/ogg"}, PHONE), "[voice]",
     message_media.Media("audio", "147003", "audio/ogg", None)),
    (_message("document", {"id": "147004", "filename": "quote.pdf"}, PHONE), "[document] quote.pdf",
     message_media.Media("document", "147004", None, "quote.pdf")),
    (_message("sticker", {"id": "147005", "mime_type": "image/webp"}, PHONE), "[sticker]",
     message_media.Media("sticker", "147005", "image/webp", None)),
]


@pytest.mark.parametrize("message, line, media", CARRYING, ids=lambda value: getattr(value, "kind", None))
def test_each_original_a_customer_sends_is_registered_against_the_row_filed_on_arrival(
    conn, registered, message, line, media
):
    _customer()
    _dispatch(message)

    row_id, channel, got = _one(registered)
    assert row_id == _row_of(conn, line)
    assert (channel, got) == (WORKBENCH, media)


NOT_CARRYING = [
    _text("ada stock?", PHONE),
    _message("location", {"name": "Pavilion KL", "latitude": 3.149, "longitude": 101.713}, PHONE),
    {**_message("contacts", None, PHONE), "contacts": [{"name": {"formatted_name": "Tan Mei Ling"}}]},
    _message("button", {"text": "Yes please", "payload": "yes"}, PHONE),
    _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Delivery?"}}, PHONE),
]


@pytest.mark.parametrize("message", NOT_CARRYING, ids=lambda message: message["type"])
def test_a_message_with_no_original_registers_nothing(conn, registered, message):
    _customer()
    _dispatch(message)

    assert _filed(conn)
    registered.assert_not_called()


@pytest.mark.parametrize("situation", [_over_the_cap, _a_colleague_has_it], ids=["over the cap", "a colleague"])
def test_over_the_cap_or_with_a_colleague_it_is_registered_all_the_same(conn, registered, situation):
    _customer()
    with situation():
        _dispatch(_message("image", {"id": "147011"}, PHONE))

    row_id, _channel, media = _one(registered)
    assert row_id == _row_of(conn, "[photo]")
    assert media.meta_media_id == "147011"


def test_one_the_ai_could_not_read_is_registered_and_the_customer_told(conn, registered):
    _customer()
    sent = _dispatch(_message("image", {"id": "147012"}, PHONE))

    assert _is_only(sent, whatsapp_webhook.IMAGE_UNREADABLE_MESSAGE)
    assert _one(registered)[0] == _row_of(conn, "[photo]")


def test_a_voice_note_transcribed_is_still_one_row_with_one_original(conn, registered):
    _customer()
    with patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value=SPOKEN):
        _dispatch(_message("audio", {"id": "147013", "mime_type": "audio/ogg"}, PHONE))

    users = [row for row in _filed(conn) if row["role"] == "user"]
    assert [(row["content"], row["source"]) for row in users] == [(SPOKEN, audit.VOICE)]
    assert _one(registered)[0] == users[0]["id"]


def test_a_row_the_turn_inserted_after_a_failed_arrival_has_no_original(conn, registered):
    _customer()
    with patch.object(audit.audit_store, "record_arrival", Mock(return_value=None)), \
            patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value=SPOKEN):
        _dispatch(_message("audio", {"id": "147014", "mime_type": "audio/ogg"}, PHONE))

    assert [row["content"] for row in _filed(conn) if row["role"] == "user"] == [SPOKEN]
    registered.assert_not_called()


# --- what the AI sent ------------------------------------------------------------------------


def _a_file(to=PHONE) -> dict:
    return outbox.Unfiled(whatsapp.build_document_message(to, "9147", "Q-147.pdf", caption="Your quote"))


def _answer(channel=WORKBENCH, payloads=None, send=None):
    with resolve.serving(channel):
        profile = user_store.get_or_create(PHONE)
        profile.conversation_id = "conversation-147"
        user_store.save(profile)
        sent = send or Mock(return_value=Mock(json=Mock(return_value={"messages": [{"id": "wamid.out.147"}]})))
        with patch.object(whatsapp_webhook, "dispatch_message", return_value=payloads or [_a_file()]), \
                patch.object(whatsapp, "send_typing_indicator"), patch.object(whatsapp, "send_raw", sent), \
                patch.object(crm_events, "outbound"):
            whatsapp_webhook._answer({"id": "wamid.in.147", "from": PHONE}, {})


def test_a_file_the_ai_sent_is_registered_by_the_id_our_upload_got(conn, registered):
    _answer()

    row_id, channel, media = _one(registered)
    [row] = _filed(conn)
    assert row_id == row["id"] and row["role"] == "assistant"
    assert (channel, media) == (WORKBENCH, message_media.Media("document", "9147", None, "Q-147.pdf"))


def test_a_file_meta_did_not_take_is_neither_filed_nor_registered(conn, registered):
    _answer(send=Mock(side_effect=whatsapp.WhatsAppSendError("refused", status_code=400)))

    assert _filed(conn) == []
    registered.assert_not_called()


def test_a_text_the_ai_sent_registers_nothing(conn, registered):
    _answer(payloads=[outbox.Unfiled(whatsapp.build_text_message(PHONE, "Sorry, not that one."))])

    assert len(_filed(conn)) == 1
    registered.assert_not_called()


# --- a colleague's from the phone ------------------------------------------------------------


def _echo(kind="image", message_id=None, **block) -> dict:
    block = block or {kind: {"id": "147021", "mime_type": "image/jpeg"}}
    return {"from": "60100000147", "to": PHONE, "id": message_id or f"wamid.echo.147.{kind}",
            "timestamp": "1760000200", "type": kind, **block}


@pytest.fixture
def crm():
    with patch.object(crm_events, "enqueue") as enqueue:
        yield enqueue


def test_a_photo_a_colleague_sent_from_the_phone_is_registered_against_its_line(conn, registered, crm):
    echo.handle(_echo(), WORKBENCH)

    row_id, channel, media = _one(registered)
    [row] = _filed(conn)
    assert row_id == row["id"] and row["source"] == audit.HUMAN
    assert (channel, media) == (WORKBENCH, message_media.Media("image", "147021", "image/jpeg", None))


def test_an_edited_text_registers_nothing(conn, registered, crm):
    edit = {"original_message_id": "wamid.echo.0", "message": {"type": "text", "text": {"body": "3pm, not 2pm"}}}
    echo.handle(_echo("edit", edit=edit), WORKBENCH)

    assert [row["content"] for row in _filed(conn)] == ["[edited] 3pm, not 2pm"]
    registered.assert_not_called()


def test_a_repeated_echo_is_registered_once(conn, registered, crm):
    echo.handle(_echo(message_id="wamid.echo.147.again"), WORKBENCH)
    echo.handle(_echo(message_id="wamid.echo.147.again"), WORKBENCH)

    assert len(_filed(conn)) == 1
    registered.assert_called_once()


def test_the_echo_of_a_file_we_sent_registers_nothing(conn, registered, crm):
    with resolve.serving(WORKBENCH):
        session_store.mark_sent(WORKBENCH, "wamid.echo.147.ours")
    echo.handle(_echo(message_id="wamid.echo.147.ours"), WORKBENCH)

    assert _filed(conn) == []
    registered.assert_not_called()


# --- the switch and the handover -------------------------------------------------------------


def _from_the_customer(channel):
    _customer(channel)
    _dispatch(_message("image", {"id": "147031"}, PHONE), channel)


def _from_the_ai(channel):
    _answer(channel)


def _from_the_phone(channel):
    echo.handle(_echo(message_id=f"wamid.echo.147.{channel.handover}"), channel)


SOURCES = [_from_the_customer, _from_the_ai, _from_the_phone]


@pytest.mark.parametrize("source", SOURCES, ids=["customer", "ai", "phone"])
def test_switched_off_nothing_is_registered(conn, crm, monkeypatch, source):
    monkeypatch.setattr(settings, "media_store_enabled", False)
    with patch.object(message_media, "register") as register:
        source(WORKBENCH)

    assert _filed(conn)
    register.assert_not_called()


@pytest.mark.parametrize("channel", [CRM_INBOX, NO_HANDOVER], ids=["crm inbox", "none"])
@pytest.mark.parametrize("source", SOURCES, ids=["customer", "ai", "phone"])
def test_on_a_channel_not_handed_to_the_workbench_nothing_is_registered(conn, registered, crm, source, channel):
    source(channel)

    assert _filed(conn)
    registered.assert_not_called()


@pytest.mark.parametrize(
    "row_id, channel, message",
    [
        (None, WORKBENCH, _echo()),
        (1, None, _echo()),
        (1, WORKBENCH, {"type": "image", "image": {}}),
        (1, WORKBENCH, "not a message"),
    ],
    ids=["no row", "no channel", "no media id", "no message"],
)
def test_short_of_any_condition_the_rule_registers_nothing(registered, row_id, channel, message):
    assert media_arrival.register(row_id, channel, message) is False
    registered.assert_not_called()


# --- a registration that fails ---------------------------------------------------------------


VOICE_NOTE = _message("audio", {"id": "147041", "mime_type": "audio/ogg"}, PHONE)


def _voice_turn():
    """`VOICE_NOTE`, transcribed and answered: what the customer was sent, the model read and the CRM was told."""
    user_store.reset()
    session_store.reset()
    _customer()
    seen = {}

    def reply(bot, profile, history, image=None, document=None):
        seen["history"] = [(m.role, m.content) for m in history]
        return REPLY

    with patch.object(whatsapp_webhook, "_transcribe_voice_note", return_value=SPOKEN), \
            patch.object(llm, "get_reply", side_effect=reply), \
            patch.object(crm_events, "enqueue") as told:
        sent = _dispatch(VOICE_NOTE)
    with resolve.serving(WORKBENCH):
        history = [(m.role, m.content) for m in user_store.get(PHONE).history]
    return SimpleNamespace(
        said=[crm_events.outbound_body(payload) for payload in sent],
        model=seen["history"],
        history=history,
        crm=[(call.args, call.kwargs) for call in told.call_args_list],
    )


def _fails_in_the_store():
    return patch.object(message_media, "register", side_effect=RuntimeError("the database said no"))


def _fails_reading():
    return patch.object(message_media, "media_of", side_effect=RuntimeError("misshapen"))


def _registers():
    return patch.object(message_media, "register", return_value=True)


@pytest.mark.parametrize("registering", [_registers, _fails_in_the_store, _fails_reading],
                         ids=["registered", "store fails", "reading fails"])
def test_registering_or_failing_to_changes_nothing_the_customer_the_model_or_the_crm_get(
    conn, monkeypatch, caplog, registering
):
    off = _voice_turn()
    monkeypatch.setattr(settings, "media_store_enabled", True)
    with registering(), caplog.at_level(logging.ERROR, logger=media_arrival.logger.name):
        on = _voice_turn()

    assert off.said == on.said == [REPLY]
    assert off.model == on.model and off.model[-1] == ("user", SPOKEN)
    assert off.history == on.history
    assert off.crm == on.crm and off.crm
    assert not any(PHONE in r.getMessage() for r in caplog.records if r.name == media_arrival.logger.name)


def test_a_failure_is_one_line_naming_the_channel_and_the_kind_only(registered, caplog):
    registered.side_effect = RuntimeError(f"cannot register for {PHONE}")
    with caplog.at_level(logging.ERROR, logger=media_arrival.logger.name):
        assert media_arrival.register(5, WORKBENCH, _echo()) is False

    [line] = [r for r in caplog.records if r.name == media_arrival.logger.name]
    assert line.args == (WORKBENCH.id, "RuntimeError")
    assert PHONE not in line.getMessage()
