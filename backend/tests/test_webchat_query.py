"""What a web chat conversation may look up, and one lookup (CHAT-TASK-214): `app.services.webchat_query`.

DESIGN_INTEGRATION.md 15.15. The visitors' records are the user store's against
test_user_store.py's stand-in Redis, until when a member's conversation is
theirs against test_webchat_identity.py's, and the audit log writes to
test_audit.py's fake connection. What the bot may use now
(app.integrations.capabilities) and the contract's client are stand-ins that
answer as they would: test_webchat_query_db.py runs the lookup against a
database.
"""
import json
import logging
from contextlib import nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app.config import settings
from app.console import events
from app.integrations import capabilities, channel_identity, client, inputs
from app.integrations import manifest as manifests
from app.services import audit
from app.services import webchat_identity as identity
from app.services import webchat_query as query
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_user_store import FakeRedis as StoreRedis
from tests.test_webchat_identity import FakeRedis as IdentityRedis

CHANNEL = resolve.ResolvedChannel(
    id=41,
    phone_number_id="",
    status="active",
    tenant_id=4,
    tenant_slug="acuven",
    tenant_status="active",
    app_id="",
    business_token="",
    app_secret="",
    handover="whatsapp_link",
    bot_selection="single",
    bot_key="web-bot",
    kind=resolve.WEBCHAT,
    site_key="ws_0123456789abcdef01234567",
)
UNIX = datetime(2026, 12, 6, 12, 0, 0).timestamp()
BOT_ID = 7
MEMBER = "member-green-tree"
CONN = object()
ENDPOINT = client.Endpoint("https://shop.example.com", "ig_" + "0" * 24, 1, "the-shops-secret-key")

TEXT = {"type": "string", "maxLength": 50, "description": "What the visitor typed"}


def _schema(**properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _usable(name, *, role=None, risk="read", requires=False, sends=True, title=None, schema=None, allowed=(),
            description="Looks something up.") -> capabilities.Usable:
    schema = schema or _schema(query=TEXT)
    capability = manifests.Capability(
        name=name, title=title or manifests.Title(en=f"Title of {name}", zh="查找"), description=description,
        risk=risk, requires_customer=requires, confirmable=False, input_schema=inputs.parse_schema(schema),
        verifies=False, role=role,
    )
    return capabilities.Usable(
        integration_id=5, public_id=ENDPOINT.public_id, kind="shop", base_url=ENDPOINT.base_url,
        tenant_ref="tenant-apple", name=name, capability=capability, effective_risk=risk, requires_customer=requires,
        sends_customer=sends, input_schema=capabilities.schema_text({"input_schema": schema}),
        allowed_restricted=allowed,
    )


SEARCH = _usable("shop_search_products", description="Products matching a query.")
ITEM = _usable("shop_product_detail", role="catalog.item", schema=_schema(item=TEXT))
FIND = _usable("shop_find_products", role="catalog.search")
ORDER = _usable("shop_order_status", role="orders.status", requires=True, schema=_schema(order=TEXT),
                title=manifests.Title(en="Where is my order", zh="我的订单"))
REFUND = _usable("shop_request_refund", risk="write_low")
QUOTE = _usable("shop_delivery_fee", role="delivery.quote")
LINK = _usable("shop_cart_link", role="ordering.link", requires=True)
ALL = (SEARCH, QUOTE, ORDER, ITEM, LINK, REFUND, FIND)

PRODUCT = {"ref": "P-1", "name": {"en": "Blue T-shirt", "zh": "蓝色 T 恤"}, "price": {"amount": "59.00", "currency": "MYR"},
           "tax": "included", "stock": "in", "restricted": None}
PRODUCTS = {"kind": "products", "total": 1, "page": 1, "pages": 1, "items": [PRODUCT], "suggestions": []}


@pytest.fixture
def world(monkeypatch):
    """The stores the lookup uses, each a stand-in; what the bot may use is `world.usable`, read one by one."""
    store_redis = StoreRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: store_redis)
    member_redis = IdentityRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: member_redis)
    conn = FakeConnection()
    made = SimpleNamespace(store=store, member_redis=member_redis, conn=conn, usable=list(ALL), keyed=True,
                           now={}, asked=[])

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

    with patch.multiple(settings, redis_url="redis://stand-in:6379/16", chatbot_env="demo"), \
            patch.object(visitor, "user_store", store), patch.object(query, "user_store", store), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(query, "_clock", return_value=UNIX), \
            patch.object(query, "_bot_id", return_value=BOT_ID), \
            patch.object(query, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
            patch.object(capabilities, "usable_capabilities", side_effect=usable_now), \
            patch.object(capabilities, "usable_capability", side_effect=one_now), \
            patch.object(channel_identity, "has_identity_key", side_effect=lambda connection, channel_id: made.keyed), \
            patch.object(client, "invoke", side_effect=AssertionError("sent")), \
            patch.object(events, "emit", side_effect=AssertionError("a console event")), \
            resolve.serving(None):
        yield made
    identity.reset()


def _open(world, *, member=MEMBER, language="en", valid=True):
    """A conversation's record: a member's unless `member` is None, their identity good unless `valid` is false."""
    with resolve.serving(CHANNEL):
        credential = visitor.start(language=language, bot_id="web-bot", member=member)
        profile = visitor.find(credential)
    if member is not None and valid:
        world.member_redis.values[identity.valid_key(CHANNEL.id, profile.key_id)] = json.dumps(
            {"exp": int(UNIX) + 300, "verified_at": UNIX - 10}
        )
    return profile


def _offer(profile) -> query.Offer:
    with resolve.serving(CHANNEL):
        return query.offer(CHANNEL, profile)


def _look(profile, name, input, *, offered=None, used=0, answer=None) -> query.Looked:
    """One lookup in a turn on the channel; `answer` is the client's, or what it raises."""
    offered = offered or _offer(profile)

    def invoked(endpoint, capability, **arguments):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    stand_in = patch.object(client, "invoke", side_effect=invoked) if answer is not None else nullcontext()
    with resolve.serving(CHANNEL), stand_in:
        audit.begin_for(profile, audit.WEBCHAT)
        try:
            return query.look_up(CHANNEL, profile, offered, name, input, tool_use_id="toolu_1", seconds_left=40.0,
                                 used_bytes=used)
        finally:
            audit.close()


def _ok(data=None, display=None) -> client.Answer:
    return client.Answer(client.ANSWERED, status="ok", data=data, display=display)


def _error(code, message=None) -> client.Answer:
    return client.Answer(client.ANSWERED, status="error", error_code=code, message=message)


def _rows(world) -> list[tuple]:
    return [params for _, params in world.conn.writes("tool_calls")]


def _told(looked) -> dict:
    return json.loads(looked.text)


# --- what the conversation may use


def test_an_anonymous_visitor_has_the_tools_needing_no_member_and_only_the_names_of_the_rest(world):
    offered = _offer(_open(world, member=None, language="zh"))

    assert [tool.name for tool in offered.tools] == [SEARCH.name, ITEM.name, REFUND.name, FIND.name]
    assert offered.signed_in_only == ("我的订单",)
    assert (offered.bot_id, offered.member) == (BOT_ID, False)


def test_a_member_has_every_tool_and_no_names(world):
    offered = _offer(_open(world))

    assert [tool.name for tool in offered.tools] == [SEARCH.name, ORDER.name, ITEM.name, REFUND.name, FIND.name]
    assert (offered.signed_in_only, offered.member) == ((), True)


def test_a_channel_with_no_identity_key_names_nothing_to_an_anonymous_visitor(world):
    world.keyed = False

    anonymous = _offer(_open(world, member=None))
    member = _offer(_open(world))

    assert anonymous.signed_in_only == () and ORDER.name not in [tool.name for tool in anonymous.tools]
    # Revoked while the member's identity holds: their conversation carries on.
    assert ORDER.name in [tool.name for tool in member.tools]


def test_the_roles_not_in_conversations_yet_are_neither_tools_nor_names(world):
    for profile in (_open(world), _open(world, member=None)):
        offered = _offer(profile)
        shown = [tool.name for tool in offered.tools] + list(offered.signed_in_only)
        assert QUOTE.name not in shown and LINK.name not in shown
        assert not any(LINK.capability.title.en in name for name in offered.signed_in_only)


def test_a_tool_is_the_title_a_line_and_the_description_with_the_schema_as_written(world):
    [tool] = [tool for tool in _offer(_open(world)).tools if tool.name == SEARCH.name]

    assert tool.for_model() == {
        "name": SEARCH.name,
        "description": f"Title of {SEARCH.name}\nProducts matching a query.",
        "input_schema": _schema(query=TEXT),
    }
    assert tool.for_model()["input_schema"]["properties"]["query"]["description"] == "What the visitor typed"


def test_the_same_tools_in_the_same_order_each_time(world):
    profile = _open(world)

    assert _offer(profile) == _offer(profile)
    world.usable = [FIND, SEARCH]
    assert [tool.name for tool in _offer(profile).tools] == [FIND.name, SEARCH.name]


@pytest.mark.parametrize(("title", "language", "name", "description"), [
    (manifests.Title(en="Orders", zh="订单", ms="Pesanan"), "ms", "Pesanan", "Orders"),
    (manifests.Title(en="Orders", zh="订单"), "ms", "Orders", "Orders"),
    (manifests.Title(zh="订单", ms="Pesanan"), "en", "订单", "订单"),
    (manifests.Title(ms="Pesanan"), "zh", "Pesanan", "Pesanan"),
    (manifests.Title(), "zh", "shop_orders", "shop_orders"),
])
def test_titles_fall_back_as_15_15_has_them(title, language, name, description):
    usable = _usable("shop_orders", title=title)

    assert query.signed_in_name(usable, language) == name
    assert query.tool_description(usable) == f"{description}\nLooks something up."


def test_a_lone_surrogate_in_the_manifests_text_is_made_u_fffd(world):
    world.usable = [_usable("shop_odd", description="Odd \ud800 text", title=manifests.Title(en="T\udfff"))]

    [tool] = _offer(_open(world)).tools

    assert tool.description == "T�\nOdd � text"
    json.dumps(tool.for_model(), ensure_ascii=False).encode("utf-8")


def test_no_bot_offers_nothing_and_a_database_not_read_is_unreadable(world):
    profile = _open(world)
    with patch.object(query, "_bot_id", return_value=None):
        assert _offer(profile) == query.Offer(None, True)
    with patch.object(query, "_bot_id", side_effect=sa.exc.OperationalError("SELECT", {}, Exception())):
        with pytest.raises(query.Unreadable, match="OperationalError"):
            _offer(profile)


# --- nothing sent


def test_a_name_not_among_the_tools_sends_nothing(world):
    profile = _open(world, member=None)

    for name in ("shop_unknown", ORDER.name, QUOTE.name, 7):
        looked = _look(profile, name, {"query": "blue"})
        assert (looked, _told(looked)["reason"]) == (query.Looked(query.said(query.NO_SUCH_TOOL)), "no_such_tool")

    assert world.asked == [] and _rows(world) == []


@pytest.mark.parametrize(("input", "errors"), [
    ({}, ["input.query: is required"]),
    ({"query": "x" * 51}, ["input.query: is longer than 50 characters"]),
    ({"query": "blue", "made_up": 1}, ["input: has fields that are not allowed"]),
    ("blue", ["input: is not an object"]),
])
def test_an_input_out_of_form_is_told_with_its_places_and_rules_and_sends_nothing(world, input, errors):
    looked = _look(_open(world), SEARCH.name, input)

    assert _told(looked) == {"ok": False, "reason": "bad_input", "say": query.SAY["bad_input"], "errors": errors}
    assert (looked.bytes, looked.sent, world.asked, _rows(world)) == (0, False, [], [])
    assert "made_up" not in looked.text


@pytest.mark.parametrize("now", [
    None, _usable(SEARCH.name, risk="write_low"), _usable(SEARCH.name, requires=True),
], ids=["closed", "a write now", "needing a member now"])
def test_a_capability_changed_just_before_sending_sends_nothing(world, now):
    world.now[SEARCH.name] = now

    looked = _look(_open(world, member=None), SEARCH.name, {"query": "blue"})

    assert (looked.text, looked.sent) == (query.said(query.UNAVAILABLE), False)
    assert world.asked == [SEARCH.name] and _rows(world) == []


def test_a_database_not_read_before_sending_is_unavailable(world):
    world.now[SEARCH.name] = sa.exc.OperationalError("SELECT", {}, Exception())

    looked = _look(_open(world), SEARCH.name, {"query": "blue"})

    assert (looked.text, looked.sent) == (query.said(query.UNAVAILABLE), False)


# --- a member's conversation


def _expired(world, profile):
    world.member_redis.values.clear()


def _gone(world, profile):
    with resolve.serving(CHANNEL):
        world.store.delete(profile.key_id)


def _not_told(world, profile):
    world.member_redis.broken = True


@pytest.mark.parametrize(("change", "reason"), [
    (_expired, query.SIGNED_OUT), (_gone, query.SIGNED_OUT), (_not_told, query.UNAVAILABLE),
], ids=["expired", "gone", "Redis not answering"])
@pytest.mark.parametrize("usable", [SEARCH, ORDER], ids=["needing no member", "needing one"])
def test_a_members_conversation_no_longer_good_looks_nothing_up(world, change, reason, usable):
    profile = _open(world)
    offered = _offer(profile)
    change(world, profile)

    looked = _look(profile, usable.name, {"query": "blue"} if usable is SEARCH else {"order": "A-1"},
                   offered=offered)

    assert (looked.text, looked.sent) == (query.said(reason), False)
    assert world.asked == [] and _rows(world) == []


@pytest.mark.parametrize(("member", "sends", "subject"), [
    (MEMBER, True, MEMBER), (MEMBER, False, None), (None, True, None),
], ids=["a member, the integration sent who", "a member, another integration", "anonymous"])
def test_the_customer_goes_only_where_the_integration_is_sent_it(world, member, sends, subject):
    world.usable = [_usable(SEARCH.name, sends=sends)]
    profile = _open(world, member=member, language="zh")

    with patch.object(client, "invoke", return_value=_ok({"found": 1})) as invoke:
        _look(profile, SEARCH.name, {"query": "蓝色"})

    sent = invoke.call_args.kwargs
    assert invoke.call_args.args == (ENDPOINT, SEARCH.name)
    assert (sent["risk"], sent["tenant_ref"], sent["input"], sent["seconds_left"]) == (
        "read", "tenant-apple", {"query": "蓝色"}, 40.0
    )
    assert sent["conversation"] == client.Conversation(profile.conversation_id, "webchat", "zh")
    assert sent["invocation_id"][14] == "7"
    customer = sent["customer"]
    if subject is None:
        assert customer is None
    else:
        assert (customer.subject, customer.verified_via, customer.verified_at.timestamp()) == (
            MEMBER, "webchat_token", UNIX - 10
        )


def test_each_lookup_has_a_new_invocation_id(world):
    profile = _open(world)
    with patch.object(client, "invoke", return_value=_ok()) as invoke:
        _look(profile, SEARCH.name, {"query": "a"})
        _look(profile, SEARCH.name, {"query": "b"})

    first, second = (call.kwargs["invocation_id"] for call in invoke.call_args_list)
    assert first != second


# --- the answers


def test_an_answer_with_no_role_is_given_as_it_came(world):
    profile = _open(world)

    given = _look(profile, SEARCH.name, {"query": "blue"}, answer=_ok({"any": ["thing", 1]}, display="Two found"))
    bare = _look(profile, SEARCH.name, {"query": "blue"}, answer=_ok({"any": 1}))
    refused = _look(profile, SEARCH.name, {"query": "blue"}, answer=_error("NOT_FOUND", "No such product"))
    quiet = _look(profile, SEARCH.name, {"query": "blue"}, answer=_error("NOT_ALLOWED"))

    assert _told(given) == {"ok": True, "data": {"any": ["thing", 1]}, "display": "Two found"}
    assert _told(bare) == {"ok": True, "data": {"any": 1}}
    assert _told(refused) == {"ok": False, "reason": "NOT_FOUND", "message": "No such product"}
    assert _told(quiet) == {"ok": False, "reason": "NOT_ALLOWED"}
    for looked in (given, bare, refused, quiet):
        assert looked.bytes == len(looked.text.encode("utf-8")) and looked.sent


def test_an_answer_with_a_role_is_cut_to_the_contracts_fields_and_its_display_is_not_given(world):
    extra = {**PRODUCTS, "cost_price": "12.00", "items": [{**PRODUCT, "supplier": "Acme"}]}

    looked = _look(_open(world), FIND.name, {"query": "blue"}, answer=_ok(extra, display="See our sale"))

    assert _told(looked) == {"ok": True, "data": PRODUCTS}
    for hidden in ("cost_price", "Acme", "See our sale"):
        assert hidden not in looked.text


def test_an_answer_with_a_role_out_of_form_is_unavailable_logged_with_its_place_only(world, caplog):
    with caplog.at_level(logging.INFO):
        looked = _look(_open(world), ORDER.name, {"order": "A-1"}, answer=_ok({"ref": "SECRET-REF-9"}))

    assert (looked.text, looked.bytes, looked.sent) == (query.said(query.UNAVAILABLE), 0, True)
    assert f"{ORDER.name} answered out of form at answer.ordered_on" in caplog.text
    assert "SECRET-REF-9" not in caplog.text and "is missing" not in caplog.text


def test_one_product_answered_null_is_out_of_form_not_none(world):
    looked = _look(_open(world), ITEM.name, {"item": "P-1"}, answer=_ok(None))

    assert looked.text == query.said(query.UNAVAILABLE)


def _alcohol(**more) -> dict:
    return {**PRODUCTS, "total": 2, "items": [PRODUCT, {**PRODUCT, "ref": "P-2", "restricted": "alcohol"}], **more}


def test_restricted_products_are_withheld_unless_the_operator_opened_their_kind(world):
    profile = _open(world)

    world.usable = [_usable(FIND.name, role="catalog.search")]
    withheld = _look(profile, FIND.name, {"query": "beer"}, answer=_ok(_alcohol()))
    world.usable = [_usable(FIND.name, role="catalog.search", allowed=("alcohol",))]
    opened = _look(profile, FIND.name, {"query": "beer"}, answer=_ok(_alcohol()))

    assert [item["ref"] for item in _told(withheld)["data"]["items"]] == ["P-1"]
    assert _told(withheld)["data"]["withheld"] == 1
    assert [item["ref"] for item in _told(opened)["data"]["items"]] == ["P-1", "P-2"]


def test_a_kind_never_sold_here_is_withheld_whatever_was_opened_and_logged(world, caplog):
    world.usable = [_usable(ITEM.name, role="catalog.item", schema=_schema(item=TEXT), allowed=("alcohol",))]
    tobacco = {**PRODUCT, "restricted": "tobacco", "variants": []}

    with caplog.at_level(logging.INFO):
        looked = _look(_open(world), ITEM.name, {"item": "P-1"}, answer=_ok(tobacco))

    assert (looked.text, looked.bytes) == (query.said(query.NOT_FOUND), 0)
    assert f"{ITEM.name} answered a kind never sold in the chat" in caplog.text


def test_every_none_of_the_orders_and_refunds_comes_to_the_same_words(world):
    profile = _open(world)
    refunds = _usable("shop_refund_status", role="refunds.status", requires=True, schema=_schema(refund=TEXT))
    world.usable = [ORDER, refunds, ITEM]
    tobacco = {**PRODUCT, "restricted": "tobacco", "variants": []}

    told = [
        _look(profile, ORDER.name, {"order": "A-1"}, answer=_ok(None)),
        _look(profile, ORDER.name, {"order": "A-1"}, answer=_ok({})),
        _look(profile, ORDER.name, {"order": "A-1"}, answer=_error("NOT_FOUND", "Order A-1 is someone else's")),
        _look(profile, ORDER.name, {"order": "A-1"}, answer=_error("NOT_ALLOWED", "Not yours")),
        _look(profile, refunds.name, {"refund": "R-1"}, answer=_ok({})),
        _look(profile, refunds.name, {"refund": "R-1"}, answer=_error("NOT_ALLOWED", "Not yours")),
        _look(profile, ITEM.name, {"item": "P-1"}, answer=_error("NOT_FOUND", "Gone")),
        _look(profile, ITEM.name, {"item": "P-1"}, answer=_ok(tobacco)),
    ]

    assert {looked.text for looked in told} == {query.said(query.NOT_FOUND)}
    assert _told(told[0]) == {"ok": False, "reason": "NOT_FOUND", "say": query.SAY["NOT_FOUND"]}
    assert all(looked.bytes == 0 and looked.sent for looked in told)


def test_reading_an_answer_is_what_the_model_is_told_before_the_words(world):
    tobacco = {**PRODUCT, "restricted": "tobacco", "variants": []}
    alcohol = _alcohol()

    assert query.reading(ITEM, client.Answer(client.UNSURE), {"item": "P-1"}) == query.Reading(query.UNAVAILABLE)
    assert query.reading(ITEM, _ok(tobacco), {"item": "P-1"}) == query.Reading(query.NOT_FOUND)
    assert query.reading(ORDER, _error("NOT_ALLOWED"), {"order": "A-1"}) == query.Reading(query.NOT_FOUND)
    assert query.reading(FIND, _error("BUSY", "Later"), {"query": "a"}) == query.Reading(
        told={"ok": False, "reason": "BUSY", "message": "Later"}
    )
    read = query.reading(FIND, _ok(alcohol), {"query": "beer"})
    assert (read.reason, read.ok, [item["ref"] for item in read.data["items"]]) == (None, True, ["P-1"])
    assert read.told == {"ok": True, "data": read.data}
    assert query.reading(SEARCH, _ok({"any": 1}), {"query": "a"}) == query.Reading(
        told={"ok": True, "data": {"any": 1}}, ok=True
    )
    assert "P-1" not in repr(read) and "BUSY" not in repr(query.reading(FIND, _error("BUSY"), {"query": "a"}))


def test_the_catalogs_not_allowed_and_other_codes_are_told_with_their_message(world):
    looked = _look(_open(world), ITEM.name, {"item": "P-1"}, answer=_error("NOT_ALLOWED", "Members only"))

    assert _told(looked) == {"ok": False, "reason": "NOT_ALLOWED", "message": "Members only"}


# --- the sentence's 32 KB


def _filler(size) -> dict:
    """Data whose answer comes to exactly `size` bytes."""
    empty = len(query.encoded({"ok": True, "data": {"x": ""}}).encode("utf-8"))
    return {"x": "a" * (size - empty)}


def test_an_answer_that_would_go_past_32_kb_is_not_given_and_exactly_32_kb_is(world):
    profile = _open(world)
    data = _filler(1000)

    exactly = _look(profile, SEARCH.name, {"query": "a"}, used=query.SENTENCE_BYTES - 1000, answer=_ok(data))
    past = _look(profile, SEARCH.name, {"query": "a"}, used=query.SENTENCE_BYTES - 999, answer=_ok(data))

    assert (_told(exactly)["data"], exactly.bytes) == (data, 1000)
    assert (past.text, past.bytes, past.sent) == (query.said(query.TOO_MUCH), 0, True)


def test_a_business_refusal_counts_and_the_fixed_words_do_not(world):
    profile = _open(world)

    refused = _look(profile, SEARCH.name, {"query": "a"}, used=query.SENTENCE_BYTES, answer=_error("BUSY", "Later"))
    fixed = _look(profile, ORDER.name, {"order": "A-1"}, used=query.SENTENCE_BYTES, answer=_ok(None))

    assert refused.text == query.said(query.TOO_MUCH)
    assert (fixed.text, fixed.bytes) == (query.said(query.NOT_FOUND), 0)


def test_chinese_is_not_escaped_and_counted_as_utf_8(world):
    looked = _look(_open(world), SEARCH.name, {"query": "蓝色"}, answer=_ok({"名称": "蓝色 T 恤"}))

    assert "蓝色 T 恤" in looked.text and "\\u" not in looked.text
    assert looked.bytes == len(looked.text.encode("utf-8")) > len(looked.text)


def test_lone_surrogates_from_the_other_side_are_made_u_fffd(world):
    profile = _open(world)

    given = _look(profile, SEARCH.name, {"query": "a"}, answer=_ok({"k\udc00": "v\ud800"}, display="d\udfff"))
    refused = _look(profile, SEARCH.name, {"query": "a"}, answer=_error("BUSY", "m\ud83d"))

    assert _told(given) == {"ok": True, "data": {"k�": "v�"}, "display": "d�"}
    assert _told(refused)["message"] == "m�"
    for looked in (given, refused):
        assert looked.bytes == len(looked.text.encode("utf-8"))


# --- not available


@pytest.mark.parametrize("answer", [
    client.Answer(client.NOT_SENT), client.Answer(client.SIGNATURE_REFUSED), client.Answer(client.NO_CAPABILITY),
    client.Answer(client.UNSURE), ValueError("refused before sending"), RuntimeError("half way"),
], ids=["not sent", "signature refused", "no capability", "unsure", "raised before", "raised"])
def test_whatever_kept_the_answer_away_is_the_same_unavailable_and_counted_as_sent(world, answer):
    looked = _look(_open(world), SEARCH.name, {"query": "blue"}, answer=answer)

    assert (looked.text, looked.bytes, looked.sent) == (query.said(query.UNAVAILABLE), 0, True)
    assert _told(looked)["say"] == (
        "This cannot be looked up right now. Say so, and that they can use the WhatsApp button."
    )
    [row] = _rows(world)
    assert (row[6], row[8]) == (json.dumps({"bytes": len(looked.text.encode("utf-8"))}), "error")


# --- what is written down


def test_each_request_sent_has_one_tool_calls_row_with_the_bytes_only(world):
    profile = _open(world)

    given = _look(profile, SEARCH.name, {"query": "蓝色"}, answer=_ok({"secret": "RM 59.00 to Jalan Ampang"}))
    _look(profile, SEARCH.name, {"made_up": 1})
    hidden = _look(profile, ORDER.name, {"order": "A-1"}, answer=_ok({}))

    rows = _rows(world)
    assert [(row[0], row[3], row[4], json.loads(row[5]), json.loads(row[6]), row[8]) for row in rows] == [
        (profile.conversation_id, SEARCH.name, "toolu_1", {"query": "蓝色"},
         {"bytes": len(given.text.encode("utf-8"))}, "ok"),
        (profile.conversation_id, ORDER.name, "toolu_1", {"order": "A-1"},
         {"bytes": len(hidden.text.encode("utf-8"))}, "error"),
    ]
    assert all(isinstance(row[7], int) for row in rows)
    assert "Jalan Ampang" not in str(world.conn.statements)


def test_no_log_row_exception_or_repr_has_the_answer_the_customer_or_the_key(world, caplog):
    profile = _open(world)
    with caplog.at_level(logging.DEBUG):
        given = _look(profile, SEARCH.name, {"query": "a"},
                      answer=_ok({"address": "Jalan Ampang 7"}, display="Shipped to Jalan Ampang"))
        refused = _look(profile, SEARCH.name, {"query": "a"}, answer=_error("BUSY", "Ask Siti at Jalan Ampang"))
        offered = _offer(profile)

    shown = repr(given) + repr(refused) + repr(offered) + str(world.conn.statements)
    for secret in ("Jalan Ampang", MEMBER, ENDPOINT.secret, "shop.example.com", "Products matching", "我的订单"):
        assert secret not in caplog.text
        assert secret not in shown
    assert f"integration {ENDPOINT.public_id}: {SEARCH.name}, invocation" in caplog.text
