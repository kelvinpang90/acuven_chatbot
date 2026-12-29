"""What we send, on the record once Meta has it (DESIGN_FULL_RECORD F-5, CHAT-TASK-144).

The files, options and forms a tool leaves in the outbox, the quick-question
buttons after a demo is picked, and the canned apologies were never filed;
now `_answer` files each one Meta accepts, as the line the CRM is pushed for
it. What was filed already -- the model's words, the greeting, the demo list,
the category menu, the assignment and handover lines -- is filed once still.
The audit log is a stand-in that keeps what it was asked to file; Meta is
`whatsapp.send_raw`, standing in.
"""
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.bots.registry import list_bots
from app.conversations import store as conversation_store
from app.routers import whatsapp_webhook
from app.services import audit, crm_events, llm, outbox, whatsapp
from app.services.user_store import identity, user_store
from app.session_store import session_store
from app.tenancy import resolve
from app.tools import realestate
from app.workbench import grouping, intake

PHONE = "60123450144"
BSUID = "MY.1000000144"
REPLY = "Here is our price list."
FILE = outbox.Attachment(media_id="1000000000000144", filename="price.pdf", caption="this month")
CHOICES = outbox.Choices(
    body="Which helmet would you like?",
    button="Pick one",
    section_title="Helmets",
    rows=[whatsapp.list_row("sku:1", "Helmet A", "RM 120"), whatsapp.list_row("sku:2", "Helmet B", "RM 150")],
)
FORM = outbox.FlowForm(
    body="Pick a day for the viewing.",
    flow_id="1000000000000145",
    flow_token="token-144",
    cta="Book",
    screen=realestate.SCREEN,
    data={},
)

# A workbench channel that does not assign: the last message's moment is written on it.
WORKBENCH = resolve.ResolvedChannel(
    id=1440,
    phone_number_id="3000001440",
    status="active",
    tenant_id=144,
    tenant_slug="tenant-144",
    tenant_status="active",
    app_id="1000001440",
    business_token="demo-token-1440",
    app_secret="demo-secret-1440",
    handover="workbench",
    reply_scope="everyone",
)

_seq = iter(range(1, 1_000_000))


def _message(kind: str, block, sender: str = PHONE) -> dict:
    return {"id": f"wamid.sent.{next(_seq)}", "from": sender, "type": kind, kind: block}


def _text(body: str, sender: str = PHONE) -> dict:
    return _message("text", {"body": body}, sender)


def _customer(bot_id: str | None = "retail", key: str = PHONE):
    profile = user_store.get_or_create(key)
    profile.bot_id = bot_id
    user_store.save(profile)
    return profile


@pytest.fixture
def meta():
    """Meta accepting every send, and the record of what was sent, filed and pushed, in the order it happened.

    `log` is ("sent", body) for each send and ("filed", body) for each
    assistant line filed; `refuse` is a predicate on the payload Meta says no
    to; `fail_filing` one on the line whose filing raises.
    """
    state = SimpleNamespace(log=[], rows=[], sent=[], refuse=lambda payload: False, fail_filing=lambda line: False)

    def send(payload, *args, **kwargs):
        if state.refuse(payload):
            raise whatsapp.WhatsAppSendError("WhatsApp refused a message (HTTP 400): (#139000)")
        state.sent.append(payload)
        state.log.append(("sent", crm_events.outbound_body(payload)))
        return Mock(json=Mock(return_value={"messages": [{"id": f"wamid.out.{next(_seq)}"}]}))

    def record(role, content, source=audit.TEXT):
        if role == "assistant" and state.fail_filing(content):
            raise RuntimeError(f"cannot file for {PHONE}: {content}")
        state.rows.append((role, content, source, audit.current()))
        if role == "assistant":
            state.log.append(("filed", content))

    with patch.object(whatsapp, "send_raw", side_effect=send), patch.object(whatsapp, "send_typing_indicator"), \
            patch.object(audit, "record_message", side_effect=record), \
            patch.object(crm_events, "outbound") as pushed:
        state.pushed = pushed
        yield state


def _filed(meta) -> list[str]:
    return [content for role, content, _, _ in meta.rows if role == "assistant"]


def _pushed(meta) -> list[str]:
    return [crm_events.outbound_body(call.args[1], *call.args[3:]) for call in meta.pushed.call_args_list]


@contextmanager
def _a_reply(*left: outbox.Outgoing, text: str = REPLY):
    """The model answering `text`, a tool having left each of `left` in the outbox."""

    def reply(*args, **kwargs):
        for item in left:
            outbox.add(item)
        return text

    with patch.object(llm, "get_reply", side_effect=reply):
        yield


def _answer(message: dict, contact: dict | None = None, channel=None) -> None:
    whatsapp_webhook._handle_incoming_message(message, contact or {}, channel)


# --- what nothing filed, filed once it is sent


def test_a_reply_with_a_file_and_options_is_three_lines_in_the_order_sent(meta):
    _customer()

    with _a_reply(FILE, CHOICES):
        _answer(_text("price list please"))

    assert _filed(meta) == [REPLY, "[document] price.pdf this month", "[list] Which helmet would you like?"]
    # The same lines the CRM is pushed, each filed after Meta took it and before the next went.
    assert _filed(meta) == _pushed(meta)
    assert meta.log == [
        ("filed", REPLY),
        ("sent", REPLY),
        ("sent", "[document] price.pdf this month"),
        ("filed", "[document] price.pdf this month"),
        ("sent", "[list] Which helmet would you like?"),
        ("filed", "[list] Which helmet would you like?"),
    ]
    filed_under = {turn.conversation_id for role, _, _, turn in meta.rows if role == "assistant"}
    assert filed_under == {user_store.get(PHONE).conversation_id}
    assert audit.current() is None


def test_what_is_filed_once_sent_stays_out_of_the_models_history(meta):
    _customer()

    with _a_reply(FILE, CHOICES):
        _answer(_text("price list please"))

    assert [(m.role, m.content) for m in user_store.get(PHONE).history] == [
        ("user", "price list please"),
        ("assistant", REPLY),
    ]


def test_picking_a_demo_files_the_greeting_and_the_quick_questions_once_each(meta):
    bot = next(each for each in list_bots() if each.quick_questions)
    _customer(bot_id=None)

    _answer(_message("interactive", {"type": "list_reply", "list_reply": {"id": bot.id, "title": bot.menu_title}}))

    assert len(meta.sent) == 2
    assert _filed(meta) == [crm_events.outbound_body(payload) for payload in meta.sent]
    assert _filed(meta)[1] == "[buttons] Quick questions to get you started:"


@pytest.mark.parametrize(
    ("made", "line", "patched"),
    [
        (lambda: _message("sticker", {"id": "m-1"}), whatsapp_webhook.UNSUPPORTED_TYPE_MESSAGE, None),
        (
            lambda: _message("audio", {"id": "m-2", "mime_type": "audio/ogg"}),
            whatsapp_webhook.VOICE_UNREADABLE_MESSAGE,
            ("_transcribe_voice_note", ""),
        ),
        (
            lambda: _message("image", {"id": "m-3", "mime_type": "image/jpeg"}),
            whatsapp_webhook.IMAGE_UNREADABLE_MESSAGE,
            ("_fetch_photo", None),
        ),
        (
            lambda: _message("document", {"id": "m-4", "filename": "a.docx"}),
            whatsapp_webhook.DOCUMENT_UNREADABLE_MESSAGE,
            ("_fetch_document", None),
        ),
    ],
    ids=["text only", "not heard", "photo not seen", "file not seen"],
)
def test_each_canned_apology_is_one_line(meta, made, line, patched):
    _customer()
    with patch.object(whatsapp_webhook, patched[0], return_value=patched[1]) if patched else _nothing():
        _answer(made())

    [said] = _filed(meta)
    assert said in (line.zh, line.en, line.ms, line.pick(None))
    assert _filed(meta) == _pushed(meta)
    assert [m.content for m in user_store.get(PHONE).history] == []


def test_the_daily_cap_is_one_line(meta):
    _customer()
    with patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        _answer(_text("hello again"))

    [said] = _filed(meta)
    line = whatsapp_webhook.RATE_LIMIT_MESSAGE
    assert said in (line.zh, line.en, line.ms, line.pick(None))


@contextmanager
def _nothing():
    yield


# --- what was filed already, filed once still


def test_the_models_words_alone_are_one_line(meta):
    _customer()

    with _a_reply():
        _answer(_text("do you have helmets?"))

    assert _filed(meta) == [REPLY]


def test_the_demo_list_is_one_line(meta):
    _customer(bot_id=None)

    _answer(_text("hi"))

    assert len(meta.sent) == 1 and meta.sent[0]["interactive"]["type"] == "list"
    assert _filed(meta) == [crm_events.outbound_body(meta.sent[0])]


def test_the_handover_line_is_one_line(meta):
    _customer()

    _answer(_text("can I speak to a human please"))

    [said] = [payload for payload in meta.sent if payload.get("to") == PHONE]
    assert _filed(meta) == [said["text"]["body"]]


@pytest.mark.parametrize(
    "answer",
    [
        intake.Answer(outcome=intake.QUEUED, say=intake.SAY_MENU, menu=(grouping.MenuRow("wb-category:1", "Sales", 1),)),
        intake.Answer(outcome=intake.ASSIGNED, say=intake.SAY_ASSIGNED),
        intake.Answer(outcome=intake.QUEUED, say=intake.SAY_QUEUED),
    ],
    ids=["category menu", "assigned", "queued"],
)
def test_the_category_menu_and_the_assignment_lines_are_one_line(meta, answer):
    profile = _customer()
    sender = whatsapp_webhook.Sender(key=PHONE, phone=PHONE, user_id=None, username=None)

    def told(message, contact=None):
        return whatsapp_webhook._tell(sender, profile, answer)

    with patch.object(whatsapp_webhook, "dispatch_message", side_effect=told):
        _answer(_text("sales"))

    assert len(meta.sent) == 1
    assert _filed(meta) == [crm_events.outbound_body(meta.sent[0])]


# --- what Meta did not take, and a filing that failed


def test_a_message_meta_refused_is_not_filed(meta):
    _customer()
    meta.refuse = lambda payload: payload.get("type") == "document"

    with _a_reply(FILE, CHOICES):
        _answer(_text("price list please"))

    assert _filed(meta) == [REPLY]


def test_a_refused_form_leaves_only_the_question_asked_instead(meta):
    _customer(bot_id="realestate")
    meta.refuse = lambda payload: (payload.get("interactive") or {}).get("type") == "flow"

    with _a_reply(FORM, text="A form is coming for you."):
        _answer(_text("I want to see it"))

    instead = realestate.UNDELIVERED_FORM_MESSAGE
    assert len(_filed(meta)) == 2
    assert _filed(meta)[0] == "A form is coming for you."
    assert _filed(meta)[1] in (instead.zh, instead.en, instead.ms, instead.pick(None))
    assert not any(line.startswith("[form]") for line in _filed(meta))


def test_a_filing_that_fails_is_a_line_without_the_customer_and_the_rest_still_go(meta, caplog):
    caplog.set_level(logging.ERROR, logger=whatsapp_webhook.logger.name)
    _customer()
    meta.fail_filing = lambda line: line.startswith("[document]")

    with _a_reply(FILE, CHOICES):
        _answer(_text("price list please"))

    assert [payload["type"] for payload in meta.sent] == ["text", "document", "interactive"]
    assert _filed(meta) == [REPLY, "[list] Which helmet would you like?"]
    [line] = [record for record in caplog.records if "message we sent was not filed" in record.getMessage()]
    shown = line.getMessage() + repr(line.args)
    assert "RuntimeError" in shown
    for secret in (PHONE, "price.pdf", "this month"):
        assert secret not in shown


def test_nothing_is_filed_for_a_customer_with_no_conversation(meta):
    payload = outbox.Unfiled(whatsapp.build_text_message(PHONE, "hello"))

    whatsapp_webhook._file_sent(PHONE, payload)
    _customer()
    whatsapp_webhook._file_sent(PHONE, payload)

    assert _filed(meta) == []


# --- a customer who hid their number


def test_a_customer_known_by_bsuid_has_what_was_sent_filed_and_the_row_moved_on(meta):
    with resolve.serving(WORKBENCH):
        _customer(key=BSUID)
    hidden = {"id": f"wamid.sent.{next(_seq)}", "from_user_id": BSUID, "type": "text", "text": {"body": "price?"}}

    with _a_reply(FILE), patch.object(conversation_store, "message_at") as message_at:
        _answer(hidden, {}, WORKBENCH)

    assert [payload.get("recipient") for payload in meta.sent] == [BSUID, BSUID]
    assert _filed(meta) == [REPLY, "[document] price.pdf this month"]
    # The customer's message, and then each of the two sent.
    assert len(message_at.call_args_list) == 3
    assert all(call.args[1] == identity(BSUID) for call in message_at.call_args_list)
    assert [call.kwargs for call in message_at.call_args_list][1:] == [{}, {}]


# --- the mark itself


def test_a_marked_message_is_the_dict_it_marks():
    built = whatsapp.build_text_message(PHONE, "hello")

    marked = outbox.Unfiled(built)

    assert marked == built
    assert isinstance(marked, dict)
    assert marked is not built


def test_drain_marks_every_item():
    outbox.begin()
    outbox.add(FILE)
    outbox.add(CHOICES)

    drained = outbox.drain(PHONE)

    assert [type(each) for each in drained] == [outbox.Unfiled, outbox.Unfiled]
    assert drained == [FILE.build(PHONE), CHOICES.build(PHONE)]
