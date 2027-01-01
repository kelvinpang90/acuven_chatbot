"""The WhatsApp conversation given what its sentence may look up, and a tapped catalog row (CHAT-TASK-244).

DESIGN_CAPABILITY_PACKS.md 14.4, and 14.3's 「点了以后」. Both flows: a
workbench channel that does not assign, and one that does. A unit test has no
database, so on the channel that assigns the conversation is what
`answering.read` is made to answer, as test_webhook_assignment.py does; what
the bot may use is read through `whatsapp_query.offer`, its database stood in
for where a test needs one. The model is a stand-in that queues the list a
catalog answer leaves (`catalog_options.offer`), as `llm.get_reply` does.
test_whatsapp_catalog_db.py runs the whole of it against a database.
"""
import dataclasses
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.bots.registry import BotConfig
from app.config import settings
from app.conversations import store as conversation_store
from app.integrations import capabilities
from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, catalog_options, crm_events, handover, llm, outbox
from app.services import whatsapp_query as query
from app.services.human_request import asked_for_a_person
from app.services.user_store import user_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import human, local
from app.workbench import answering, intake

PHONE = "60123450244"
REPLY = "We have personal care and household goods."
CONVERSATION = "conversation-244"

ASSIGNING = resolve.ResolvedChannel(
    id=2440,
    phone_number_id="3000002440",
    status="active",
    tenant_id=244,
    tenant_slug="tenant-244",
    tenant_status="active",
    app_id="1000000244",
    business_token="demo-token-2440",
    app_secret="demo-secret-2440",
    handover="workbench",
    reply_scope="everyone",
    assignment_enabled=True,
)
NOT_ASSIGNING = dataclasses.replace(ASSIGNING, id=2441, phone_number_id="3000002441", assignment_enabled=False)
FLOWS = pytest.mark.parametrize("channel", [NOT_ASSIGNING, ASSIGNING], ids=["not assigning", "assigning"])

CAPABILITIES = ["shop_browse_catalog", "shop_find_products", "shop_product_detail"]


def _bot(bot_id: str, names=()) -> BotConfig:
    text = {"zh": bot_id, "en": bot_id, "ms": bot_id}
    return BotConfig(id=bot_id, name=text, menu_title=bot_id, description=text, icon="x", disclaimer=text,
                     persona_prompt=bot_id, capabilities=list(names))


SHOP, OTHER, PLAIN = "shop", "other-shop", "plain"
BOTS = {SHOP: _bot(SHOP, CAPABILITIES), OTHER: _bot(OTHER, CAPABILITIES[:1]), PLAIN: _bot(PLAIN)}

CATEGORIES = {"kind": "categories", "uncategorised": 0, "total": 2, "page": 1, "pages": 1, "items": [
    {"ref": "15", "name": {"en": "Personal Care"}, "available_items": 8, "children": []},
    {"ref": "20", "name": {"en": "Household"}, "available_items": 3, "children": []},
]}
CATEGORY_ROWS = ["catalog:category:15", "catalog:category:20"]
STARTED = intake.Answer(intake.STARTED, conversation_id=7, round_no=1)
ASSIGNED = intake.Answer(intake.ASSIGNED, intake.SAY_ASSIGNED, conversation_id=7, round_no=1)

_seq = iter(range(1, 1_000_000))


def _message(kind: str, block: dict) -> dict:
    return {"id": f"wamid.catalog.{PHONE}.{next(_seq)}", "from": PHONE, "type": kind, kind: block}


def _text(body: str = "what do you sell?") -> dict:
    return _message("text", {"body": body})


def _tap(row_id: str, title: str) -> dict:
    return _message("interactive", {"type": "list_reply", "list_reply": {"id": row_id, "title": title}})


def _customer(bot_id: str | None = SHOP, language: str | None = "en"):
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = bot_id
    profile.language = language
    profile.conversation_id = CONVERSATION
    user_store.save(profile)
    return profile


def _reading(which: str) -> answering.Reading:
    return answering.Reading(which, conversation_id=7, round_no=1, round_origin="customer")


@contextmanager
def _on(channel, *which: str):
    """A turn on `channel`; on one that assigns, the conversation read as each of `which`, the last for every read after."""
    readings = [_reading(each) for each in (which or (answering.NO_ROUND,))]
    read = Mock(side_effect=lambda *args, **kwargs: readings.pop(0) if len(readings) > 1 else readings[0])
    with resolve.serving(channel), patch.object(answering, "read", read):
        yield read


def _model(*, during=None, words: str = REPLY) -> Mock:
    """`llm.get_reply`, standing in: queues the list a page of categories leaves, then runs `during(bot, profile)`."""
    def get_reply(bot, profile, history, image=None, document=None, used=None, **given):
        catalog_options.offer("catalog.browse", CATEGORIES, "en")
        if during is not None:
            during(bot, profile)
        return words

    return Mock(side_effect=get_reply)


def _plain() -> Mock:
    """`llm.get_reply`, standing in: answers `REPLY`; the last line of the history it was given, as it was then, in `heard`."""
    heard = []

    def get_reply(bot, profile, history, image=None, document=None, used=None, **given):
        heard.append(history[-1].content)
        return REPLY

    model = Mock(side_effect=get_reply)
    model.heard = heard
    return model


def _asking(model: Mock):
    return patch.object(llm, "get_reply", model)


def _lists(sent: list[dict]) -> list[list[str]]:
    """The row ids of each list sent."""
    return [[row["id"] for section in payload["interactive"]["action"]["sections"] for row in section["rows"]]
            for payload in sent if payload.get("type") == "interactive" and payload["interactive"]["type"] == "list"]


def _history() -> list[tuple[str, str]]:
    return [(said.role, said.content) for said in user_store.get(PHONE).history]


@pytest.fixture(autouse=True)
def _moment_moved():
    with patch.object(conversation_store, "message_at"):
        yield


@pytest.fixture(autouse=True)
def bots():
    """The conversation's bot, by the id on the record: the menu's channels find it by `get_bot`."""
    with patch.object(whatsapp_webhook, "get_bot", side_effect=BOTS.get):
        yield


@pytest.fixture
def switched_on():
    with patch.object(settings, "business_systems_enabled", True):
        yield


@pytest.fixture
def database():
    """What the bot may use, read through a stand-in database: the keys asked for, in `database.asked`."""
    made = SimpleNamespace(asked=[], connection=object())

    def bot_id(tenant_id, bot_key):
        made.asked.append((tenant_id, bot_key))
        return 7

    with patch.object(query, "_bot_id", side_effect=bot_id), \
            patch.object(query, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(made.connection))), \
            patch.object(capabilities, "usable_capabilities", return_value=[]):
        yield made


@pytest.fixture
def audited():
    """What went into the audit log: role, words and source, in order."""
    recorded = []
    real = audit.record_message

    def record(role, content, source=audit.TEXT):
        recorded.append((role, content, source))
        return real(role, content, source)

    with patch.object(audit, "record_message", side_effect=record):
        yield recorded


# --- what the sentence may look up, read before the model is asked


@FLOWS
@pytest.mark.parametrize(("bot_id", "switch"), [(PLAIN, True), (SHOP, False)], ids=["no capability", "switch off"])
def test_nothing_is_read_and_the_model_is_asked_as_ever(channel, bot_id, switch):
    model = Mock(return_value=REPLY)
    with _on(channel), _asking(model), patch.object(settings, "business_systems_enabled", switch), \
            patch.object(query, "_engine", side_effect=AssertionError("the database was read")) as engine:
        _customer(bot_id)
        sent = dispatch_message(_text())

    assert [payload["text"]["body"] for payload in sent] == [REPLY]
    assert set(model.call_args.kwargs) == {"image", "document", "used"}
    engine.assert_not_called()


@FLOWS
def test_the_list_goes_after_the_reply_for_the_bot_the_conversation_uses(channel, switched_on, database):
    model = _model()
    with _on(channel), _asking(model):
        _customer(OTHER)
        sent = dispatch_message(_text())

    assert crm_events.outbound_body(sent[0]) == REPLY
    assert _lists(sent) == [CATEGORY_ROWS] and sent[1]["type"] == "interactive" and len(sent) == 2
    offered = model.call_args.kwargs["offered"]
    assert isinstance(offered, query.Offer)
    assert (offered.bot_id, offered.conversation_id, offered.channel) == (7, CONVERSATION, channel)
    assert model.call_args.args[0].id == OTHER
    assert database.asked == [(channel.tenant_id, OTHER)]


@FLOWS
def test_a_database_that_cannot_be_read_is_answered_all_the_same(channel, switched_on):
    model = _model()
    with _on(channel), _asking(model), \
            patch.object(query, "_engine", side_effect=tenancy_db.InstanceError("MYSQL_URL must be set")):
        _customer()
        sent = dispatch_message(_text())

    assert crm_events.outbound_body(sent[0]) == REPLY
    offered = model.call_args.kwargs["offered"]
    assert (offered.unreadable, offered.tools) == (True, ())


@FLOWS
def test_an_offer_that_fails_unexpectedly_is_answered_without_it(channel, switched_on, caplog):
    model = Mock(return_value=REPLY)
    with _on(channel), _asking(model), patch.object(query, "offer", side_effect=RuntimeError("Siti's number")):
        _customer()
        sent = dispatch_message(_text())

    assert [payload["text"]["body"] for payload in sent] == [REPLY]
    assert "offered" not in model.call_args.kwargs
    assert "RuntimeError" in caplog.text and "Siti" not in caplog.text


# --- a tapped row


@FLOWS
@pytest.mark.parametrize(
    ("row_id", "title", "sentence"),
    [
        ("catalog:category:15", "Personal\nCare​", "Show me the products in the category Personal Care (ref 15)."),
        ("catalog:item:301", "Colgate Total 150g", "Tell me about the product Colgate Total 150g (ref 301)."),
    ],
    ids=["category", "product"],
)
def test_a_tapped_row_is_the_designs_sentence_filed_as_a_tap(channel, row_id, title, sentence, audited):
    model = _plain()
    with _on(channel), _asking(model):
        _customer(language="zh")
        sent = dispatch_message(_tap(row_id, title))
        on_file = user_store.get(PHONE)

    assert [payload["text"]["body"] for payload in sent] == [REPLY]
    assert model.heard == [sentence]
    assert [(said.role, said.content) for said in on_file.history] == [("user", sentence), ("assistant", REPLY)]
    assert ("user", sentence, audit.INTERACTIVE) in audited
    assert on_file.language == "zh"


NAMED_FOR_A_PERSON = pytest.mark.parametrize("title", ["Talk to a Person Doll", "找真人客服吗 Figure"])


@FLOWS
@NAMED_FOR_A_PERSON
def test_a_product_named_for_a_person_is_not_handed_over(channel, title):
    sentence = f"Tell me about the product {title} (ref 77)."
    # Words that, typed, would ask for a person.
    assert asked_for_a_person(sentence)
    model = _plain()
    with _on(channel), _asking(model), \
            patch.object(intake, "ask", side_effect=AssertionError("a person was asked for")), \
            patch.object(handover, "begin", side_effect=AssertionError("handed over")):
        _customer()
        sent = dispatch_message(_tap("catalog:item:77", title))

    assert [payload["text"]["body"] for payload in sent] == [REPLY]
    assert model.heard == [sentence]


def _grouped_tap(title: str, model: Mock) -> tuple[list[dict], list[tuple[str, str]]]:
    """A product tapped in the message that set the group, on the channel that assigns: what was sent, and the history."""
    sender = whatsapp_webhook.Sender(key=PHONE, phone=PHONE, user_id=None, username=None)
    selected = {"type": "list_reply", "list_reply": {"id": "catalog:item:77", "title": title}}
    with _on(ASSIGNING), _asking(model), handover.turn(), \
            patch.object(intake, "ask", side_effect=AssertionError("a person was asked for")), \
            patch.object(handover, "begin", side_effect=AssertionError("handed over")):
        _customer()
        outbox.begin()
        sent = whatsapp_webhook._handle_interactive_reply(sender, selected, whatsapp_webhook.GROUPED)
        return sent, _history()


def test_a_tap_in_the_message_that_set_the_group_is_answered():
    model = _plain()
    sent, history = _grouped_tap("Colgate Total 150g", model)

    sentence = "Tell me about the product Colgate Total 150g (ref 77)."
    assert [payload["text"]["body"] for payload in sent] == [REPLY]
    assert model.heard == [sentence]
    assert history == [("user", sentence), ("assistant", REPLY)]


@NAMED_FOR_A_PERSON
def test_a_tap_named_for_a_person_in_the_message_that_set_the_group_is_only_recorded(title):
    """As a row of the category menu: told where they went a moment ago, the bot says nothing more."""
    model = Mock(return_value=REPLY)
    sent, history = _grouped_tap(title, model)

    assert sent == []
    model.assert_not_called()
    assert history == [("user", f"Tell me about the product {title} (ref 77).")]


@FLOWS
@pytest.mark.parametrize("row_id", ["catalog:item:bad ref", "catalog:category:", "catalog:item:" + "x" * 101])
def test_a_row_whose_ref_breaks_the_rules_is_not_tapped(channel, row_id):
    model = Mock(return_value=REPLY)
    with _on(channel), _asking(model):
        _customer()
        sent = dispatch_message(_tap(row_id, "Kettle"))

    assert sent == []
    model.assert_not_called()


@FLOWS
@pytest.mark.parametrize(
    ("row_id", "title", "sentence"),
    [
        ("sku:A-1", "Kettle", "I'd like to order the product with ERP sku_id A-1 (Kettle)."),
        ("category:7", "Fans", "What do you have in the category Fans (number 7)?"),
    ],
    ids=["product", "category"],
)
def test_the_old_erp_rows_keep_their_way(channel, row_id, title, sentence):
    model = _plain()
    with _on(channel), _asking(model):
        _customer()
        sent = dispatch_message(_tap(row_id, title))

    assert [payload["text"]["body"] for payload in sent] == [REPLY]
    assert model.heard == [sentence]


@FLOWS
def test_a_tap_while_a_colleague_has_it_is_not_answered(channel):
    model = Mock(return_value=REPLY)
    with _on(channel, answering.ASSIGNED), _asking(model):
        profile = _customer()
        if not channel.assignment_enabled:
            assert handover.begin(profile, reason="a colleague took it")
        sent = dispatch_message(_tap("catalog:item:301", "Colgate Total 150g"))

    assert sent == []
    model.assert_not_called()


@pytest.mark.parametrize("row_id", ["catalog:item:301", "catalog:category:15", "sku:A-1"])
def test_a_tap_before_a_bot_is_picked_gets_the_demo_list(row_id):
    model = Mock(return_value=REPLY)
    with _on(NOT_ASSIGNING), _asking(model):
        _customer(bot_id=None)
        sent = dispatch_message(_tap(row_id, "Colgate Total 150g"))

    assert len(sent) == 1 and sent[0]["interactive"]["type"] == "list"
    assert sent == whatsapp_webhook._send_bot_list(PHONE)
    model.assert_not_called()


# --- an answer not sent takes its list with it


def _taken_over(channel):
    def during(bot, profile):
        if not channel.assignment_enabled:
            assert handover.begin(user_store.get(PHONE), reason="a colleague took it")

    return during


def _menu_meanwhile(bot, profile):
    """`menu` from another thread: the record back at the demo list, its conversation gone."""
    on_file = user_store.get(PHONE)
    on_file.bot_id = None
    on_file.conversation_id = None
    on_file.history.clear()
    user_store.save(on_file)


@FLOWS
def test_a_colleague_taking_over_mid_turn_sends_no_list(channel, switched_on, database):
    # On the channel that assigns, assigned by the time the model has answered.
    with _on(channel, answering.NO_ROUND, answering.ASSIGNED), _asking(_model(during=_taken_over(channel))):
        _customer()
        sent = dispatch_message(_text())
        history = _history()

    assert sent == []
    assert ("assistant", REPLY) not in history


@FLOWS
def test_menu_mid_turn_sends_no_list(channel, switched_on, database):
    with _on(channel), _asking(_model(during=_menu_meanwhile)):
        _customer()
        sent = dispatch_message(_text())

    assert sent == []


def test_handed_to_a_colleague_by_the_tool_sends_the_line_and_no_list(switched_on, database):
    def during(bot, profile):
        with local.serving(bot, profile):
            human.request_human_help("wants a person")

    with _on(ASSIGNING), _asking(_model(during=during)), \
            patch.object(tenancy_db, "runtime_engine", return_value="engine"), \
            patch.object(intake, "ask", return_value=STARTED), \
            patch.object(intake, "after_asking", return_value=ASSIGNED):
        _customer()
        sent = dispatch_message(_text())
        history = _history()

    assert [crm_events.outbound_body(payload) for payload in sent] == [intake.LINES[intake.SAY_ASSIGNED].pick("en")]
    assert [payload["type"] for payload in sent] == ["text"]
    assert ("assistant", REPLY) not in history
