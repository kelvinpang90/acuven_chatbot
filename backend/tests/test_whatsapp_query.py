"""What a WhatsApp sentence may look up, and one lookup (CHAT-TASK-241): `app.services.whatsapp_query`.

DESIGN_CAPABILITY_PACKS.md 7 and 14.1. What the bot may use now
(app.integrations.capabilities) and the contract's client are stand-ins that
answer as they would, built as test_webchat_query.py builds them; the clock is
held and moved by hand. test_whatsapp_query_db.py runs a lookup against a
database.
"""
import dataclasses
import json
import logging
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
import sqlalchemy as sa

from app.bots.registry import BotConfig
from app.config import settings
from app.integrations import capabilities, client, trim
from app.integrations import manifest as manifests
from app.services import webchat_query
from app.services import whatsapp_query as query
from app.services.user_store import UserProfile
from app.tenancy import resolve
from tests.test_webchat_query import ENDPOINT, PRODUCT, PRODUCTS, TEXT, _schema, _usable

CHANNEL = resolve.ResolvedChannel(
    id=51, phone_number_id="pn-51", status="active", tenant_id=4, tenant_slug="acuven", tenant_status="active",
    app_id="app-51", business_token="the-business-token", app_secret="the-app-secret", bot_selection="menu",
)
BOT = BotConfig.model_construct(id="shop-bot", capabilities=["shop_browse_catalog"])
BOT_ID = 7
CONN = object()
UNIX = datetime(2027, 1, 1, 12, 0, 0).timestamp()
NUMBER = "60123456789"
NAME = "Siti Aminah"

PAGE = {"type": "integer", "minimum": 1}
BROWSING = {"type": "object", "properties": {"category": TEXT, "page": PAGE}, "additionalProperties": False}
BROWSE = _usable("shop_browse_catalog", role="catalog.browse", schema=BROWSING)
FIND = _usable("shop_find_products", role="catalog.search")
ITEM = _usable("shop_product_detail", role="catalog.item", schema=_schema(item=TEXT))
SEARCH = _usable("shop_search_products")
ORDER = _usable("shop_order_status", role="orders.status", requires=True, schema=_schema(order=TEXT),
                title=manifests.Title(en="Where is my order"))
REFUND = _usable("shop_request_refund", role="refunds.request", risk="write_confirm", requires=True)
WRITE = _usable("shop_save_address", risk="write_low")
QUOTE = _usable("shop_delivery_fee", role="delivery.quote")
LINK = _usable("shop_cart_link", role="ordering.link")
CONFIRMED = dataclasses.replace(_usable("shop_find_confirmed", role="catalog.search"), effective_risk="write_confirm")
MEMBERS = _usable("shop_members_catalog", role="catalog.browse", requires=True, schema=BROWSING)
ALL = (SEARCH, BROWSE, ORDER, FIND, REFUND, WRITE, QUOTE, LINK, CONFIRMED, MEMBERS, ITEM)
GIVEN = [BROWSE.name, FIND.name, ITEM.name]
# The contract's client itself, for the one test that sends through it.
REAL_INVOKE = client.invoke

CATEGORIES = {"kind": "categories", "uncategorised": 0, "total": 1, "page": 1, "pages": 1, "items": [
    {"ref": "15", "name": {"en": "Personal Care"}, "available_items": 8, "children": []},
]}


@pytest.fixture
def world():
    """What the bot may use is `world.usable`, read one by one from `world.now` first; the clock is `world.clock`."""
    made = SimpleNamespace(usable=list(ALL), now={}, asked=[], clock=UNIX, bots=[])

    def bot_id(tenant_id, bot_key):
        made.bots.append((tenant_id, bot_key))
        return BOT_ID

    def usable_now(connection, *, tenant_id, bot_id):
        assert (connection, tenant_id, bot_id) == (CONN, CHANNEL.tenant_id, BOT_ID)
        return list(made.usable)

    def one_now(connection, *, tenant_id, bot_id, name, lock=False):
        made.asked.append(name)
        assert (connection, tenant_id, bot_id) == (CONN, CHANNEL.tenant_id, BOT_ID)
        found = made.now.get(name, next((usable for usable in made.usable if usable.name == name), None))
        if isinstance(found, BaseException):
            raise found
        return None if found is None else capabilities.Ready(found, ENDPOINT)

    with patch.multiple(settings, business_systems_enabled=True, chatbot_env="demo"), \
            patch.object(query, "_clock", side_effect=lambda: made.clock), \
            patch.object(query, "_bot_id", side_effect=bot_id), \
            patch.object(query, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
            patch.object(capabilities, "usable_capabilities", side_effect=usable_now), \
            patch.object(capabilities, "usable_capability", side_effect=one_now), \
            patch.object(client, "invoke", side_effect=AssertionError("sent")):
        yield made


def _profile(conversation_id="conv-0001", language="zh") -> UserProfile:
    return UserProfile(key_id="wa-key-1", phone=NUMBER, display_name=NAME, username=NAME,
                       conversation_id=conversation_id, language=language)


def _offer(profile=None, bot=BOT, channel=CHANNEL) -> query.Offer | None:
    return query.offer(channel, bot, profile or _profile())


def _look(offered, name, input, answer=None) -> query.Looked:
    """One lookup; `answer` is the client's, or what it raises."""
    def invoked(endpoint, capability, **arguments):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    stand_in = patch.object(client, "invoke", side_effect=invoked) if answer is not None else nullcontext()
    with stand_in:
        return query.look_up(offered, name, input)


def _ok(data) -> client.Answer:
    return client.Answer(client.ANSWERED, status="ok", data=data)


def _error(code, message=None) -> client.Answer:
    return client.Answer(client.ANSWERED, status="error", error_code=code, message=message)


def _told(looked) -> dict:
    return json.loads(looked.text)


# --- what the sentence may use


def test_only_the_catalogs_three_roles_read_and_needing_no_member_are_given(world):
    offered = _offer()

    assert [tool.name for tool in offered.tools] == GIVEN
    assert (offered.bot_id, offered.unreadable, offered.locale) == (BOT_ID, False, "zh")
    assert world.bots == [(CHANNEL.tenant_id, BOT.id)]
    # Nothing else is named to the model, in any form.
    shown = json.dumps([tool.for_model() for tool in offered.tools], ensure_ascii=False) + repr(offered)
    for one in ALL:
        if one.name not in GIVEN:
            assert one.name not in shown and one.capability.title.en not in shown


def test_a_tool_is_the_title_a_line_and_the_description_with_the_schema_as_written(world):
    [tool] = [tool for tool in _offer().tools if tool.name == FIND.name]

    assert tool.for_model() == {
        "name": FIND.name, "description": f"Title of {FIND.name}\nLooks something up.",
        "input_schema": _schema(query=TEXT),
    }


@pytest.mark.parametrize("channel, bot, switch", [
    (None, BOT, True), (CHANNEL, None, True),
    (CHANNEL, BotConfig.model_construct(id="shop-bot", capabilities=[]), True), (CHANNEL, BOT, False),
], ids=["no channel", "no bot", "a bot naming no capability", "the switch off"])
def test_no_channel_no_capabilities_or_the_switch_off_reads_no_database(world, channel, bot, switch):
    with patch.object(settings, "business_systems_enabled", switch), \
            patch.object(query, "_engine", side_effect=AssertionError("the database was read")):
        assert query.offer(channel, bot, _profile()) is None

    assert world.bots == []


def test_a_bot_not_active_has_nothing_and_is_not_unreadable(world):
    with patch.object(query, "_bot_id", return_value=None):
        offered = _offer()

    assert (offered.bot_id, offered.tools, offered.unreadable) == (None, (), False)


@pytest.mark.parametrize("where", ["bot", "capabilities"])
def test_a_database_not_read_is_an_offer_told_apart(world, where, caplog):
    broken = sa.exc.OperationalError("SELECT", {}, Exception("secret detail"))
    target = (query, "_bot_id") if where == "bot" else (capabilities, "usable_capabilities")

    with patch.object(*target, side_effect=broken), caplog.at_level(logging.INFO):
        offered = _offer()

    assert (offered.tools, offered.unreadable) == ((), True)
    assert "OperationalError" in caplog.text and "secret detail" not in caplog.text


# --- nothing sent


def test_a_name_not_among_the_tools_sends_nothing(world):
    offered = _offer()

    for name in (SEARCH.name, ORDER.name, QUOTE.name, CONFIRMED.name, "shop_unknown", 7):
        looked = _look(offered, name, {"query": "blue"})
        assert (looked.text, looked.kept, looked.role, looked.could_not_check, looked.sent) == (
            query.said(query.NO_SUCH_TOOL), query.said(query.NO_SUCH_TOOL), None, False, False
        )

    assert world.asked == [] and offered.sent == 0


def test_an_input_out_of_form_is_told_with_its_places_and_sends_nothing(world):
    offered = _offer()

    looked = _look(offered, FIND.name, {"query": "blue", "made_up": 1})

    assert _told(looked) == {"ok": False, "reason": "bad_input", "say": query.SAY["bad_input"],
                             "errors": ["input: has fields that are not allowed"]}
    assert (looked.kept, looked.role, looked.could_not_check, looked.sent) == (looked.text, "catalog.search",
                                                                               False, False)
    assert world.asked == []


@pytest.mark.parametrize("now", [
    None,
    _usable(FIND.name, role="catalog.search", risk="write_low"),
    dataclasses.replace(FIND, effective_risk="write_confirm"),
    _usable(FIND.name, role="catalog.search", requires=True),
    _usable(FIND.name, role=None),
], ids=["closed", "a write now", "tightened now", "needing a member now", "its role gone"])
def test_a_capability_changed_just_before_sending_sends_nothing(world, now):
    offered = _offer()
    world.now[FIND.name] = now

    looked = _look(offered, FIND.name, {"query": "blue"})

    assert (looked.text, looked.could_not_check, looked.sent) == (query.said(query.UNAVAILABLE), True, False)
    assert world.asked == [FIND.name] and offered.sent == 0


def test_a_database_not_read_before_sending_is_unavailable(world):
    offered = _offer()
    world.now[FIND.name] = sa.exc.OperationalError("SELECT", {}, Exception())

    looked = _look(offered, FIND.name, {"query": "blue"})

    assert (looked.text, looked.could_not_check, looked.sent) == (query.said(query.UNAVAILABLE), True, False)


@pytest.mark.parametrize("conversation_id", [None, ""])
def test_no_conversation_id_is_unavailable_and_not_raised(world, conversation_id):
    offered = _offer(_profile(conversation_id=conversation_id))

    looked = _look(offered, FIND.name, {"query": "blue"})

    assert (looked.text, looked.could_not_check, looked.sent) == (query.said(query.UNAVAILABLE), True, False)
    assert world.asked == []


@pytest.mark.parametrize("answer", [
    client.Answer(client.NOT_SENT), client.Answer(client.UNSURE), ValueError("refused before sending"),
    RuntimeError("half way"),
], ids=["not sent", "unsure", "raised before", "raised"])
def test_whatever_kept_the_answer_away_is_unavailable_and_not_raised(world, answer):
    offered = _offer()

    looked = _look(offered, FIND.name, {"query": "blue"}, answer=answer)

    assert (looked.text, looked.kept, looked.data, looked.could_not_check, looked.sent) == (
        query.said(query.UNAVAILABLE), query.said(query.UNAVAILABLE), None, True, True
    )
    assert offered.sent == 1


# --- what is sent


def test_the_request_is_whatsapps_with_the_conversations_id_and_no_customer(world):
    offered = _offer()

    with patch.object(client, "invoke", return_value=_ok(PRODUCTS)) as invoke:
        _look(offered, FIND.name, {"query": "蓝色"})

    assert invoke.call_args.args == (ENDPOINT, FIND.name)
    sent = invoke.call_args.kwargs
    assert (sent["risk"], sent["tenant_ref"], sent["input"], sent["customer"]) == (
        "read", "tenant-apple", {"query": "蓝色"}, None
    )
    assert sent["conversation"] == client.Conversation("conv-0001", "whatsapp", "zh")
    assert sent["seconds_left"] == query.SENTENCE_SECONDS


def test_the_whole_request_has_neither_the_customers_number_nor_name(world):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "ok", "data": PRODUCTS})

    offered = _offer(_profile(language="ms"))
    with patch.object(client, "invoke", REAL_INVOKE), \
            patch.object(query, "_transport_factory", lambda: httpx.MockTransport(handle)):
        looked = query.look_up(offered, FIND.name, {"query": "blue"})

    assert looked.data == PRODUCTS
    [request] = requests
    raw = request.content.decode("utf-8") + str(request.headers) + str(request.url)
    body = json.loads(request.content)
    assert body["customer"] is None
    assert body["conversation"] == {"id": "conv-0001", "channel": "whatsapp", "locale": "ms"}
    for secret in (NUMBER, NAME, "Siti"):
        assert secret not in raw


def test_each_lookup_has_a_new_invocation_id(world):
    offered = _offer()
    with patch.object(client, "invoke", return_value=_ok(PRODUCTS)) as invoke:
        _look(offered, FIND.name, {"query": "a"})
        _look(offered, FIND.name, {"query": "b"})

    first, second = (call.kwargs["invocation_id"] for call in invoke.call_args_list)
    assert first != second


# --- the sentence's count


def test_the_seventh_request_is_not_sent(world):
    offered = _offer()

    with patch.object(client, "invoke", return_value=_ok(PRODUCTS)) as invoke:
        given = [_look(offered, FIND.name, {"query": f"q{n}"}) for n in range(6)]
        seventh = _look(offered, FIND.name, {"query": "q7"})

    assert invoke.call_count == 6 and all(looked.sent for looked in given)
    assert (seventh.text, seventh.could_not_check, seventh.sent) == (query.said(query.NO_MORE), True, False)
    assert offered.sent == 6


def test_a_lookup_not_sent_does_not_count_towards_the_six(world):
    offered = _offer()
    world.now[FIND.name] = None
    for _ in range(6):
        _look(offered, FIND.name, {"query": "a"})
    del world.now[FIND.name]

    assert offered.sent == 0
    assert _look(offered, FIND.name, {"query": "a"}, answer=_ok(PRODUCTS)).sent


def _big_page() -> dict:
    """A page of ten products with every name as long as the contract allows, in three languages."""
    items = [{**PRODUCT, "ref": f"P-{n}", "name": {"en": f"{n} " + "e" * 198, "zh": "蓝" * 200, "ms": "m" * 200}}
             for n in range(10)]
    return {**PRODUCTS, "total": 10, "items": items}


def test_answers_past_32_kb_together_are_too_much(world):
    offered = _offer()
    page = _big_page()
    size = len(webchat_query.encoded({"ok": True, "data": page}).encode("utf-8"))
    assert 2 * size <= query.SENTENCE_BYTES < 3 * size

    with patch.object(client, "invoke", return_value=_ok(page)):
        first, second, third = (_look(offered, FIND.name, {"query": "a"}) for _ in range(3))

    assert first.data == page and second.data == page
    assert (third.text, third.kept, third.data, third.could_not_check, third.sent) == (
        query.said(query.TOO_MUCH), query.said(query.TOO_MUCH), None, True, True
    )
    assert offered.bytes == 2 * size


def test_the_fixed_words_do_not_count_towards_the_bytes(world):
    offered = _offer()
    offered.bytes = query.SENTENCE_BYTES

    looked = _look(offered, ITEM.name, {"item": "P-1"}, answer=_error("NOT_FOUND", "Gone"))

    assert (looked.text, looked.could_not_check) == (query.said(query.NOT_FOUND), False)


def test_fifty_seconds_from_the_first_lookup_is_unavailable(world):
    offered = _offer()

    with patch.object(client, "invoke", return_value=_ok(PRODUCTS)) as invoke:
        _look(offered, FIND.name, {"query": "a"})
        world.clock = UNIX + 49.5
        late = _look(offered, FIND.name, {"query": "b"})
        world.clock = UNIX + 50
        over = _look(offered, FIND.name, {"query": "c"})

    assert late.data == PRODUCTS
    assert [call.kwargs["seconds_left"] for call in invoke.call_args_list] == [50.0, 0.5]
    assert (over.text, over.could_not_check, over.sent) == (query.said(query.UNAVAILABLE), True, False)


def test_the_fifty_seconds_start_at_the_first_lookup_not_at_the_offer(world):
    offered = _offer()
    world.clock = UNIX + 120

    looked = _look(offered, FIND.name, {"query": "a"}, answer=_ok(PRODUCTS))

    assert looked.data == PRODUCTS and offered.started == UNIX + 120


# --- the copy kept


def test_a_page_too_long_to_keep_loses_whole_products_and_says_how_many_and_the_model_has_it_whole(world):
    page = _big_page()

    looked = _look(_offer(), FIND.name, {"query": "a"}, answer=_ok(page))

    assert _told(looked) == {"ok": True, "data": page}
    kept = json.loads(looked.kept)
    assert len(looked.kept) <= trim.MAX_KEPT_CHARS
    assert kept["ok"] is True and kept["data"]["total"] == 10
    assert len(kept["data"]["items"]) + kept["data"]["items_not_kept"] == 10
    assert kept["data"]["items"] == page["items"][:len(kept["data"]["items"])]
    assert (looked.role, looked.could_not_check, looked.sent) == ("catalog.search", False, True)


def test_a_short_answer_is_kept_as_told(world):
    looked = _look(_offer(), BROWSE.name, {}, answer=_ok(CATEGORIES))

    assert looked.kept == looked.text and looked.role == "catalog.browse"
    assert [category["ref"] for category in looked.data["items"]] == ["15"]


def test_an_error_of_the_other_side_is_kept_as_told_for_the_loop_to_cut(world):
    looked = _look(_offer(), FIND.name, {"query": "a"}, answer=_error("BUSY", "Try later"))

    assert _told(looked) == {"ok": False, "reason": "BUSY", "message": "Try later"}
    assert (looked.kept, looked.data, looked.could_not_check) == (looked.text, None, False)


# --- the same as the web chat


def _out_of_form() -> dict:
    return {**PRODUCTS, "total": "one"}


def _alcohol() -> dict:
    return {**PRODUCTS, "total": 2, "items": [PRODUCT, {**PRODUCT, "ref": "P-2", "restricted": "alcohol"}]}


def _tobacco() -> dict:
    return {**PRODUCT, "restricted": "tobacco", "variants": []}


@pytest.mark.parametrize("usable, input, answer, reason", [
    (FIND, {"query": "a"}, _ok(_out_of_form()), "unavailable"),
    (ITEM, {"item": "P-1"}, _ok(None), "unavailable"),
    (ITEM, {"item": "P-1"}, _ok(_tobacco()), "NOT_FOUND"),
    (ITEM, {"item": "P-1"}, _error("NOT_FOUND", "Gone"), "NOT_FOUND"),
    (FIND, {"query": "beer"}, _ok(_alcohol()), None),
    (FIND, {"query": "beer"}, _ok({**PRODUCTS, "items": [], "total": 0, "pages": 0}), None),
], ids=["out of form", "one product null", "tobacco", "not found", "alcohol withheld", "none found"])
def test_an_answer_comes_to_what_it_comes_to_on_the_web_chat(world, usable, input, answer, reason):
    looked = _look(_offer(), usable.name, input, answer=answer)
    web = webchat_query.reading(usable, answer, input)

    assert web.reason == reason
    if reason is None:
        assert (looked.data, _told(looked)) == (web.data, web.told)
    else:
        assert (looked.text, looked.data) == (query.said(reason), None)
        assert looked.could_not_check == (reason == "unavailable")


def test_restricted_products_are_withheld_unless_the_operator_opened_their_kind(world):
    world.usable = [_usable(FIND.name, role="catalog.search")]
    withheld = _look(_offer(), FIND.name, {"query": "beer"}, answer=_ok(_alcohol()))
    world.usable = [_usable(FIND.name, role="catalog.search", allowed=("alcohol",))]
    opened = _look(_offer(), FIND.name, {"query": "beer"}, answer=_ok(_alcohol()))

    assert [item["ref"] for item in withheld.data["items"]] == ["P-1"] and withheld.data["withheld"] == 1
    assert "P-2" not in withheld.text and "P-2" not in withheld.kept
    assert [item["ref"] for item in opened.data["items"]] == ["P-1", "P-2"]


def test_the_fixed_words_are_of_a_customer_and_name_no_website_sign_in_or_button():
    assert set(query.SAY) == {"no_such_tool", "bad_input", "unavailable", "NOT_FOUND", "too_much", "no_more"}
    assert query.SAY["unavailable"] == (
        "This cannot be looked up right now. Say so plainly. If you have a tool that brings in a person, offer that."
    )
    for reason, words in query.SAY.items():
        lowered = words.lower()
        for word in ("web", "site", "sign", "log in", "login", "button", "visitor", "whatsapp"):
            assert word not in lowered, (reason, word)
    for reason in ("no_such_tool", "NOT_FOUND", "no_more"):
        assert query.SAY[reason] == webchat_query.SAY[reason]
    for reason in ("bad_input", "too_much"):
        assert query.SAY[reason] == webchat_query.SAY[reason].replace("visitor", "customer")


# --- what is not shown


def test_no_log_line_or_repr_has_the_answer(world, caplog):
    secret = {**PRODUCTS, "items": [{**PRODUCT, "name": {"en": "Delivered to Jalan Ampang 7"}}]}
    offered = _offer()

    with caplog.at_level(logging.DEBUG):
        given = _look(offered, FIND.name, {"query": "a"}, answer=_ok(secret))
        refused = _look(offered, FIND.name, {"query": "a"}, answer=_error("BUSY", "Ask at Jalan Ampang"))
        broken = _look(offered, FIND.name, {"query": "a"}, answer=_ok({**secret, "total": "Jalan Ampang"}))

    assert "Jalan Ampang" in given.text
    shown = repr(given) + repr(refused) + repr(broken) + repr(offered)
    for hidden in ("Jalan Ampang", "conv-0001", NUMBER, NAME, ENDPOINT.secret, CHANNEL.app_secret):
        assert hidden not in caplog.text
        assert hidden not in shown
    assert f"integration {ENDPOINT.public_id}: {FIND.name}, invocation" in caplog.text
