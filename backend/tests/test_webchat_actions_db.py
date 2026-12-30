"""Making a card, confirming, cancelling, "seen" and the window's list against a database (CHAT-TASK-196, 197).

DESIGN_INTEGRATION.md 7.1, 15.6, 15.13 and 15.14. Every test here is marked
`integration` and starts from test_integrations_actions_db.py's world: a
database migrated to head as the demo instance, a tenant with its web chat
channel and bot, and a shop connected, enabled and its two writes opened.
The flow runs on that database at `NOW`; the visitors' records, until when a
member's conversation is theirs, the limits and the audit log are the
stand-ins test_webchat_actions.py uses. Cards are written straight in, in the
conversation the window has, unless a test makes one through the flow. The
business system is `Business`, a transport the contract's client sends
through; nothing goes on the network.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.integrations import actions
from app.integrations import service as integrations
from app.services import audit
from app.services import webchat_action_text as text
from app.services import webchat_actions as flow
from app.services import webchat_identity as identity
from app.services import webchat_limits as wl
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_integrations_actions_db import INPUT, MEMBER, OTHER_MEMBER, SUMMARY, TOKEN, _cards, _put, _row
from tests.test_integrations_capabilities_db import CANCEL, ORDERS, REFUND, REFUND_NAME, _close, _ready, _tighten
from tests.test_integrations_service_db import NOW, _world, keys
from tests.test_migrations import raw
from tests.test_user_store import FakeRedis as StoreRedis
from tests.test_webchat_identity import FakeRedis as IdentityRedis

pytestmark = pytest.mark.integration

UNIX = NOW.timestamp()
COLUMNS = ("updated_at", "status", "finished_at", "seen_at", "error_code", "input")


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), patch.object(flow, "_clock", return_value=UNIX), \
            keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


@pytest.fixture
def shop(world, request):
    """The shop; with the parameter true, it also opens a capability needing a member, so it is sent who they are."""
    listed = (REFUND, CANCEL, ORDERS) if getattr(request, "param", False) else (REFUND, CANCEL)
    return _ready(world, *listed)


class Business:
    """The business system, as a transport factory: each request kept, and answered with the next of `answers`.

    An answer is a dict sent back as a 200's JSON, or a function of the
    request. `on_request` runs as a request arrives, before it is answered.
    """

    def __init__(self):
        self.answers = []
        self.requests = []
        self.on_request = None

    def __call__(self):
        return httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        if self.on_request is not None:
            self.on_request(request)
        answer = self.answers.pop(0)
        return answer(request) if callable(answer) else httpx.Response(200, json=answer)

    def bodies(self, kind=None) -> list[dict]:
        return [json.loads(request.content) for request in self.requests
                if kind is None or f"/{kind}/" in request.url.path]


@pytest.fixture
def window(world, shop, monkeypatch):
    """The flow on the world's database, and the stand-ins around it."""
    store_redis = StoreRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: store_redis)
    member_redis = IdentityRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: member_redis)
    limits = wl.WebchatLimits()
    limits._url = ""
    conn = FakeConnection()
    channel = resolve.ResolvedChannel(
        id=world.channel, phone_number_id="", status="active", tenant_id=world.tenant, tenant_slug="acuven",
        tenant_status="active", app_id="", business_token="", app_secret="", bot_selection="single",
        bot_key="web-bot", kind=resolve.WEBCHAT, site_key="ws_0123456789abcdef01234567",
    )
    business = Business()
    with patch.multiple(settings, redis_url="redis://stand-in:6379/16", chatbot_env="demo"), \
            patch.object(visitor, "user_store", store), patch.object(flow, "user_store", store), \
            patch.object(flow, "webchat_limits", limits), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(flow, "_engine", return_value=world.engine), \
            patch.object(flow, "_transport_factory", business), \
            resolve.serving(None):
        yield SimpleNamespace(
            world=world, shop=shop, channel=channel, store=store, member_redis=member_redis, limits=limits, conn=conn,
            business=business,
        )
    identity.reset()


def _open(window, *, member=MEMBER, spoke=True, valid=True) -> tuple[str, str]:
    """A conversation's credential and id: a member's unless `member` is None, one word said unless `spoke` is false."""
    with resolve.serving(window.channel):
        credential = visitor.start(language="en", bot_id="web-bot", member=member)
        profile = visitor.find(credential)
        if spoke:
            profile.add_message("user", "I want a refund")
            window.store.save(profile)
    if member is not None and valid:
        window.member_redis.values[identity.valid_key(window.channel.id, profile.key_id)] = json.dumps(
            {"exp": int(UNIX) + 300, "verified_at": UNIX - 10}
        )
    return credential, profile.conversation_id


def _card(window, status, conversation, *, subject=MEMBER, **options) -> str:
    return _put(window.world, window.shop, status, conversation=conversation, subject=subject, **options)


def _draft(window, conversation, **options) -> str:
    """A card waiting at NOW: asked for a minute before, so nine minutes are left."""
    return _card(window, "draft", conversation, created_at=NOW - timedelta(minutes=1), **options)


def _result(window, status, conversation, **options) -> str:
    """A card with a result, sent an hour before NOW and finished half an hour before."""
    return _card(
        window, status, conversation, sent_at=NOW - timedelta(hours=1),
        finished_at=integrations._sql(NOW - timedelta(minutes=30)), **options
    )


def _lines(window) -> list[str]:
    return [params[5] for _, params in window.conn.writes("chat_messages")]


def _context(window, credential) -> list[str]:
    with resolve.serving(window.channel):
        return [m.content for m in visitor.find(credential).history if m.role == "assistant"]


def _state(window, invocation_id) -> tuple:
    row = _row(window.world, invocation_id)
    return tuple(row[column] for column in COLUMNS)


def _cancel(window, credential, invocation_id) -> flow.Pressed:
    return flow.cancel(window.channel, credential, invocation_id)


def _seen(window, credential, invocation_id) -> flow.Pressed:
    return flow.seen(window.channel, credential, invocation_id)


# --- cancelling


def test_a_draft_cancelled_files_one_line_and_a_second_cancel_none(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)

    first = _cancel(window, credential, card)
    again = _cancel(window, credential, card)

    assert (first.outcome, first.card.status, again.outcome, again.card.status) == (
        flow.OK, "cancelled", flow.OK, "cancelled"
    )
    row = _row(window.world, card)
    assert (row["status"], row["finished_at"], row["input"], row["seen_at"]) == ("cancelled", NOW, None, None)
    assert _lines(window) == [text.LINES["cancelled"].en]
    assert _context(window, credential) == [text.LINES["cancelled"].en]


def test_an_anonymous_visitors_draft_is_cancelled_in_their_conversation(window):
    credential, conversation = _open(window, member=None)
    card = _draft(window, conversation, subject=None)

    assert _cancel(window, credential, card).card.status == "cancelled"
    assert _lines(window) == [text.LINES["cancelled"].en]


@pytest.mark.parametrize("status", ["sending", "unknown", "pending", "done"])
def test_a_card_sent_is_answered_as_it_is_and_left(window, status):
    credential, conversation = _open(window)
    card = _result(window, status, conversation) if status == "done" else _card(
        window, status, conversation, sent_at=NOW - timedelta(seconds=5)
    )
    before = _state(window, card)

    pressed = _cancel(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, status, None)
    assert _state(window, card) == before
    assert _lines(window) == []


def test_a_draft_at_its_expiry_is_expired_on_cancelling_and_files_nothing(window):
    credential, conversation = _open(window)
    card = _card(window, "draft", conversation, created_at=NOW - timedelta(minutes=10))

    assert _cancel(window, credential, card).card.status == "expired"
    assert _row(window.world, card)["status"] == "expired"
    assert _lines(window) == []


# --- seen


@pytest.mark.parametrize(("status", "keys"), [
    ("approved", ("approved",)), ("rejected", ("rejected",)), ("lapsed", ("lapsed", "again")),
])
def test_a_result_seen_files_its_words_once(window, status, keys):
    credential, conversation = _open(window)
    card = _result(window, status, conversation)

    first = _seen(window, credential, card)
    again = _seen(window, credential, card)

    assert (first.outcome, first.card.seen, again.outcome) == (flow.OK, True, flow.OK)
    assert _row(window.world, card)["seen_at"] == NOW
    assert _lines(window) == [text.words(keys, "en")]
    assert _context(window, credential) == [text.words(keys, "en")]


@pytest.mark.parametrize("status", ["done", "failed"])
def test_done_and_failed_seen_have_seen_at_and_no_words(window, status):
    credential, conversation = _open(window)
    card = _result(window, status, conversation)

    assert _seen(window, credential, card).card.seen is True
    assert _row(window.world, card)["seen_at"] == NOW
    assert _lines(window) == []


def test_a_draft_expired_but_not_yet_written_so_is_expired_seen_and_told_once(window):
    credential, conversation = _open(window)
    card = _card(window, "draft", conversation, created_at=NOW - timedelta(minutes=11))

    pressed = _seen(window, credential, card)
    _seen(window, credential, card)

    row = _row(window.world, card)
    assert (pressed.card.status, row["status"], row["seen_at"]) == ("expired", "expired", NOW)
    assert row["finished_at"] == NOW - timedelta(minutes=1)
    assert _lines(window) == [text.words(("expired", "again"), "en")]


def test_a_result_seen_before_the_first_word_has_seen_at_and_no_words(window):
    credential, conversation = _open(window, spoke=False)
    card = _result(window, "approved", conversation)

    assert _seen(window, credential, card).outcome == flow.OK
    assert _row(window.world, card)["seen_at"] == NOW
    assert _lines(window) == [] and _context(window, credential) == []


def test_a_members_result_from_another_conversation_is_told_in_this_one(window):
    credential, conversation = _open(window)
    card = _result(window, "approved", "c0ffee00-0000-4000-8000-0000000000aa")

    assert _seen(window, credential, card).outcome == flow.OK
    assert _context(window, credential) == [text.LINES["approved"].en]
    [(_, params)] = window.conn.writes("chat_messages")
    assert params[0] == conversation


# --- not this person, and identity


def test_another_members_card_is_no_such_action_and_left(window):
    credential, conversation = _open(window)
    theirs = _result(window, "approved", conversation, subject=OTHER_MEMBER)
    draft = _draft(window, conversation, subject=OTHER_MEMBER)
    before = (_state(window, theirs), _state(window, draft))

    assert _seen(window, credential, theirs) == flow.Pressed(flow.NO_SUCH_ACTION)
    assert _cancel(window, credential, draft) == flow.Pressed(flow.NO_SUCH_ACTION)
    assert [card.invocation_id for card in flow.window_cards(window.channel, credential).cards] == []
    assert (_state(window, theirs), _state(window, draft)) == before
    assert _lines(window) == []


def test_an_identity_expired_changes_nothing_and_is_told_apart(window):
    credential, conversation = _open(window, valid=False)
    draft = _draft(window, conversation)
    result = _result(window, "approved", conversation)
    before = (_state(window, draft), _state(window, result))

    assert _cancel(window, credential, draft) == flow.Pressed(flow.IDENTITY_EXPIRED)
    assert _seen(window, credential, result) == flow.Pressed(flow.IDENTITY_EXPIRED)
    assert flow.window_cards(window.channel, credential) == flow.Listed(flow.IDENTITY_EXPIRED)
    assert (_state(window, draft), _state(window, result)) == before


def test_an_identity_redis_cannot_say_of_changes_nothing(window):
    credential, conversation = _open(window)
    draft = _draft(window, conversation)
    before = _state(window, draft)
    window.member_redis.broken = True

    assert _cancel(window, credential, draft) == flow.Pressed(flow.UNAVAILABLE)
    assert _state(window, draft) == before


# --- the lock held


def test_a_draft_the_lock_keeps_from_cancelling_is_busy_and_left(window):
    credential, conversation = _open(window)
    draft = _draft(window, conversation)
    before = _state(window, draft)

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), draft):
        pressed = _cancel(window, credential, draft)

    assert (pressed.outcome, pressed.card.status) == (flow.ANSWERING_ANOTHER, "draft")
    assert _state(window, draft) == before


def test_a_card_sent_the_lock_keeps_from_cancelling_is_answered_as_it_is(window):
    credential, conversation = _open(window)
    card = _card(window, "sending", conversation, sent_at=NOW - timedelta(seconds=5))

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), card):
        pressed = _cancel(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "sending", flow.ANSWERING_ANOTHER)


def test_seen_the_lock_keeps_out_is_reported_again_later(window):
    credential, conversation = _open(window)
    card = _result(window, "approved", conversation)

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), "m-1"):
        assert _seen(window, credential, card) == flow.Pressed(flow.ANSWERING_ANOTHER)
    assert _row(window.world, card)["seen_at"] is None

    assert _seen(window, credential, card).card.seen is True
    assert _lines(window) == [text.LINES["approved"].en]


# --- the window's list


def test_the_window_lists_the_askers_cards(window):
    credential, conversation = _open(window)
    draft = _draft(window, conversation)
    result = _result(window, "approved", conversation)
    _draft(window, conversation, subject=OTHER_MEMBER)

    listed = flow.window_cards(window.channel, credential)

    assert listed.outcome == flow.OK
    assert [(card.invocation_id, card.status, card.member) for card in listed.cards] == [
        (draft, "draft", True), (result, "approved", True),
    ]
    assert listed.cards[0].expires_in == 9 * 60


# --- making a card (CHAT-TASK-197)

SOURCE = "198.51.100.7"
OTHER_CONVERSATION = "c0ffee00-0000-4000-8000-0000000000bb"
READY = {"status": "ready", "summary": SUMMARY, "preview_token": TOKEN}
DONE = {"status": "ok", "display": "Refunded RM 59.00"}
NOT_ALLOWED = {"status": "error", "error": {"code": "NOT_ALLOWED", "message": "Past the refund period"}}


def _unsure(request):
    return httpx.Response(503)


def _failing(statement="UPDATE"):
    return sa.exc.OperationalError(statement, {}, Exception())


def _profile(window, credential):
    with resolve.serving(window.channel):
        return visitor.find(credential)


def _make(window, credential, *answers, more=False) -> flow.Made:
    window.business.answers.extend(answers)
    return flow.make_card(window.channel, _profile(window, credential), REFUND_NAME, INPUT, seconds_left=40.0,
                          more=more)


def _confirm(window, credential, invocation_id, *answers, channel=None) -> flow.Pressed:
    window.business.answers.extend(answers)
    return flow.confirm(channel or window.channel, credential, SOURCE, invocation_id)


def _sent(window, conversation, status="unknown", **options) -> str:
    """A card sent five minutes before NOW, still to be checked again, its preview token kept."""
    return _card(window, status, conversation, sent_at=NOW - timedelta(minutes=5), preview_token=TOKEN, **options)


def _all_slots(window):
    taken = [window.limits.take_slot() for _ in range(wl.SLOTS)]
    assert all(taken)


def _free_slots(window):
    for _ in range(wl.SLOTS):
        window.limits.release_slot()


def test_a_card_is_made_from_what_the_business_system_previewed(window):
    credential, conversation = _open(window)

    made = _make(window, credential, READY, more=True)

    assert (made.outcome, made.card.status, made.card.summary, made.card.expires_in) == (
        flow.CARD, "draft", SUMMARY, 600
    )
    assert made.words == text.ask("en", more=True)
    row = _row(window.world, made.card.invocation_id)
    assert (row["status"], row["conversation_id"], row["subject"], row["preview_token"], row["created_at"]) == (
        "draft", conversation, MEMBER, TOKEN, NOW
    )
    assert row["input"] == actions.stored_input(INPUT)
    [body] = window.business.bodies("preview")
    assert (body["risk"], body["input"], body["conversation"], body["customer"]) == (
        "write_low", INPUT, {"id": conversation, "channel": "webchat", "locale": "en"}, None
    )
    # The sentence files its own answer.
    assert _lines(window) == []


def test_a_preview_saying_no_gives_the_model_its_code_and_message_and_writes_nothing(window):
    credential, _ = _open(window)

    assert _make(window, credential, NOT_ALLOWED) == flow.Made(
        flow.REFUSED, error_code="NOT_ALLOWED", message="Past the refund period"
    )
    assert _cards(window.world) == []


@pytest.mark.parametrize(("status", "sent_ago", "words"), [
    ("sending", timedelta(seconds=5), text.wait), ("unknown", timedelta(minutes=5), text.first),
])
def test_a_request_held_back_is_not_previewed(window, status, sent_ago, words):
    credential, _ = _open(window)
    _card(window, status, OTHER_CONVERSATION, sent_at=NOW - sent_ago)
    before = _cards(window.world)

    assert _make(window, credential, READY) == flow.Made(flow.HELD, words=words("en"))
    assert window.business.requests == [] and _cards(window.world) == before


def test_a_preview_not_answered_is_unavailable(window):
    credential, _ = _open(window)

    assert _make(window, credential, _unsure) == flow.Made(flow.UNAVAILABLE)
    assert _cards(window.world) == []


def _closed(window):
    _close(window.world, REFUND_NAME)


def _tightened(window):
    _tighten(window.world, REFUND_NAME, True)


def _sent_meanwhile(window):
    _card(window, "done", OTHER_CONVERSATION, sent_at=NOW, finished_at=integrations._sql(NOW))


def _sending_meanwhile(window):
    _card(window, "sending", OTHER_CONVERSATION, sent_at=NOW)


@pytest.mark.parametrize(("meanwhile", "outcome"), [
    (_closed, flow.UNAVAILABLE), (_tightened, flow.UNAVAILABLE), (_sent_meanwhile, flow.UNAVAILABLE),
    (_sending_meanwhile, flow.HELD),
], ids=["closed", "level changed", "the same sent", "the same sending"])
def test_what_changed_while_previewing_is_found_on_writing_and_no_card_is_made(window, meanwhile, outcome):
    credential, _ = _open(window)
    window.business.on_request = lambda request: meanwhile(window)

    made = _make(window, credential, READY)

    assert (made.outcome, made.card) == (outcome, None)
    assert made.words == (text.wait("en") if outcome == flow.HELD else None)
    assert "draft" not in [row["status"] for row in _cards(window.world)]


def test_a_card_the_database_does_not_take_is_unavailable(window):
    credential, _ = _open(window)

    with patch.object(actions, "make_card", side_effect=_failing("INSERT")):
        assert _make(window, credential, READY) == flow.Made(flow.UNAVAILABLE)
    assert len(window.business.requests) == 1 and _cards(window.world) == []


# --- confirming (CHAT-TASK-197)


def _unlocked(world, table, column, value) -> bool:
    """Whether another connection can lock the row at once: no transaction holds it."""
    conn = raw(world.url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT id FROM {table} WHERE {column} = %s FOR UPDATE NOWAIT", (value,))
            cursor.fetchall()
        return True
    except pymysql.err.OperationalError:
        return False
    finally:
        conn.rollback()
        conn.close()


def test_when_the_request_arrives_the_card_is_sending_to_all_and_no_transaction_is_open(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation, preview_token=TOKEN)
    engine, depth, seen = window.world.engine, [], []
    listeners = [("begin", lambda connection: depth.append(1)), ("commit", lambda connection: depth.append(-1)),
                 ("rollback", lambda connection: depth.append(-1))]
    for name, listener in listeners:
        sa.event.listen(engine, name, listener)

    def look(request):
        seen.append((
            sum(depth), _row(window.world, card)["status"],
            _unlocked(window.world, "business_action", "invocation_id", card),
            _unlocked(window.world, "integration", "id", window.shop.id),
            _unlocked(window.world, "tenant", "id", window.world.tenant),
        ))

    window.business.on_request = look
    try:
        pressed = _confirm(window, credential, card, DONE)
    finally:
        for name, listener in listeners:
            sa.event.remove(engine, name, listener)

    assert seen == [(0, "sending", True, True, True)]
    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "done", None)
    row = _row(window.world, card)
    assert (row["status"], row["result_text"], row["sent_at"], row["finished_at"]) == (
        "done", "Refunded RM 59.00", NOW, NOW
    )
    [body] = window.business.bodies("invoke")
    assert (body["invocation_id"], body["risk"], body["input"], body["preview_token"]) == (
        card, "write_low", INPUT, TOKEN
    )
    assert body["conversation"]["id"] == conversation
    assert _lines(window) == [text.LINES["done"].en]
    assert _context(window, credential) == [text.LINES["done"].en]


@pytest.mark.parametrize(("shop", "sends"), [(False, False), (True, True)], indirect=["shop"],
                         ids=["an integration not sent who", "the one sent who"])
def test_who_the_member_is_goes_only_to_the_integration_sent_it(window, sends):
    credential, _ = _open(window)

    made = _make(window, credential, READY)
    unsure = _confirm(window, credential, made.card.invocation_id, _unsure)
    again = _confirm(window, credential, made.card.invocation_id, DONE)

    assert (unsure.card.status, again.card.status) == ("unknown", "done")
    kinds = [request.url.path.split("/")[3] for request in window.business.requests]
    assert kinds == ["preview", "invoke", "invoke"]
    customers = [body["customer"] for body in window.business.bodies()]
    if sends:
        assert [(customer["subject"], customer["verified_via"]) for customer in customers] == [
            (MEMBER, "webchat_token")
        ] * 3
    else:
        assert customers == [None] * 3


def test_a_draft_not_pressed_through_sends_nothing_changes_nothing_and_says_why(window):
    pressed = {}

    def case(name, *, valid=True, subject=MEMBER, channel=None, around=lambda credential: nullcontext()):
        credential, conversation = _open(window, valid=valid)
        card = _draft(window, conversation, subject=subject)
        before = _state(window, card)
        with around(credential):
            pressed[name] = _confirm(window, credential, card, channel=channel)
        assert _state(window, card) == before, name

    def held(credential):
        return window.limits.conversation(window.channel, visitor.visitor_id(credential), "m-1")

    @contextmanager
    def no_slot(credential):
        _all_slots(window)
        try:
            yield
        finally:
            _free_slots(window)

    @contextmanager
    def too_fast(credential):
        for _ in range(wl.SOURCE_MINUTE_LIMIT):
            window.limits.count_minute(window.channel, SOURCE)
        yield
        window.limits.reset()

    case("expired", valid=False)
    case("not theirs", subject=OTHER_MEMBER)
    case("lock", around=held)
    case("slot", around=no_slot)
    case("minute", around=too_fast)
    case("day", channel=replace(window.channel, daily_limit=0))
    case("database", around=lambda credential: patch.object(actions, "confirm", side_effect=_failing()))

    assert pressed["expired"] == flow.Pressed(flow.IDENTITY_EXPIRED)
    assert pressed["not theirs"] == flow.Pressed(flow.NO_SUCH_ACTION)
    said = {name: (one.outcome, one.card.status, one.not_through) for name, one in pressed.items()
            if one.card is not None}
    assert said == {
        "lock": (flow.ANSWERING_ANOTHER, "draft", None), "slot": (flow.BUSY, "draft", None),
        "minute": (flow.MINUTE, "draft", None), "day": (flow.DAY, "draft", None),
        "database": (flow.UNAVAILABLE, "draft", None),
    }
    assert window.business.requests == [] and _lines(window) == []


def test_a_draft_whose_capability_closed_is_answered_as_the_first_transaction_left_it(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)
    _close(window.world, REFUND_NAME)

    pressed = _confirm(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.card.error_code) == (flow.OK, "cancelled", "CLOSED")
    assert window.business.requests == []
    assert _lines(window) == [text.words(("shut", "shut2"), "en")]


# --- pressing twice (CHAT-TASK-197)


def test_a_second_press_while_the_first_waits_for_the_business_system_is_sending(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)
    second = []
    window.business.on_request = lambda request: second.append(
        flow.confirm(window.channel, credential, SOURCE, card)
    )

    first = _confirm(window, credential, card, DONE)

    [pressed] = second
    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "sending", flow.ANSWERING_ANOTHER)
    assert first.card.status == "done" and len(window.business.requests) == 1


def test_a_second_press_while_the_first_holds_the_lock_and_has_written_nothing_is_sending(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)
    before = _state(window, card)

    with window.limits.conversation(window.channel, visitor.visitor_id(credential), card):
        pressed = _confirm(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "sending", flow.ANSWERING_ANOTHER)
    assert _state(window, card) == before and window.business.requests == []


def test_a_press_once_the_first_is_done_with_every_slot_taken_is_answered_done(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)
    _confirm(window, credential, card, DONE)

    _all_slots(window)
    try:
        pressed = _confirm(window, credential, card)
    finally:
        _free_slots(window)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "done", flow.BUSY)
    assert len(window.business.requests) == 1


def test_a_press_that_cannot_even_read_the_card_is_unsure(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)

    _all_slots(window)
    try:
        with patch.object(actions, "read_card", side_effect=_failing("SELECT")):
            assert _confirm(window, credential, card) == flow.Pressed(flow.UNSURE)
    finally:
        _free_slots(window)
    assert window.business.requests == []


# --- after the request went out (CHAT-TASK-197)


def _answer_unwritten():
    return patch.object(actions, "record_answer", side_effect=_failing())


def _row_unfiled():
    return patch.object(audit, "record_message", side_effect=RuntimeError(SUMMARY))


@pytest.mark.parametrize(("breaking", "status", "lines"), [
    # The visitor's record not saved, the conversation's row is there all the same.
    ("answer", "sending", []), ("row", "done", []), ("record", "done", [text.LINES["done"].en]),
], ids=["the status", "the conversation's row", "the visitor's record"])
def test_after_sending_what_breaks_is_answered_with_the_card_as_it_is_now(window, breaking, status, lines):
    credential, conversation = _open(window)
    card = _draft(window, conversation)
    breaks = {
        "answer": _answer_unwritten,
        "row": _row_unfiled,
        "record": lambda: patch.object(window.store, "save", side_effect=RuntimeError(SUMMARY)),
    }[breaking]

    with breaks():
        pressed = _confirm(window, credential, card, DONE)

    assert (pressed.outcome, pressed.card.status) == (flow.OK, status)
    assert _row(window.world, card)["status"] == status
    assert _lines(window) == lines and len(window.business.requests) == 1


def test_a_deadlock_writing_the_answer_is_run_again_and_the_request_is_not_sent_again(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)
    real, tries = actions.record_answer, []

    def deadlocking(connection, **arguments):
        tries.append(1)
        if len(tries) == 1:
            raise sa.exc.OperationalError(
                "UPDATE", {}, pymysql.err.OperationalError(integrations.ER_LOCK_DEADLOCK, "Deadlock found")
            )
        return real(connection, **arguments)

    with patch.object(actions, "record_answer", side_effect=deadlocking):
        pressed = _confirm(window, credential, card, DONE)

    assert (pressed.card.status, _row(window.world, card)["status"]) == ("done", "done")
    assert (len(tries), len(window.business.requests)) == (2, 1)
    assert _lines(window) == [text.LINES["done"].en]


@pytest.mark.parametrize("shop", [True], indirect=True)
def test_no_log_exception_or_repr_has_the_input_texts_member_or_key(window, caplog):
    credential, _ = _open(window)
    with window.world.engine.connect() as connection:
        secret = integrations.outbound_key(connection, window.shop.id).endpoint.secret

    with caplog.at_level(logging.DEBUG):
        made = _make(window, credential, READY)
        refused = _make(window, credential, NOT_ALLOWED)
        pressed = _confirm(window, credential, made.card.invocation_id, DONE)

    assert (made.outcome, refused.outcome, pressed.card.status) == (flow.CARD, flow.REFUSED, "done")
    shown = repr(made) + repr(refused) + repr(pressed)
    for hidden in (INPUT["reason"], SUMMARY, "Refunded RM 59.00", "Past the refund period", MEMBER, TOKEN, secret,
                   text.ask("en")):
        assert hidden not in caplog.text
        assert hidden not in shown
    assert f"business action {made.card.invocation_id}: confirm came to ok, done" in caplog.text


# --- checking again (CHAT-TASK-197)


def test_checking_again_sends_the_same_request_at_its_own_level_with_the_day_used_up(window):
    credential, conversation = _open(window)
    card = _sent(window, conversation)
    _tightened(window)

    pressed = _confirm(window, credential, card, DONE, channel=replace(window.channel, daily_limit=0))

    assert (pressed.outcome, pressed.card.status) == (flow.OK, "done")
    [body] = window.business.bodies("invoke")
    assert (body["invocation_id"], body["risk"], body["input"], body["preview_token"]) == (
        card, "write_low", INPUT, TOKEN
    )
    assert _lines(window) == [text.LINES["done"].en]


def test_checking_again_with_the_minute_used_up_sends_nothing_and_says_so(window):
    credential, conversation = _open(window)
    card = _sent(window, conversation)
    before = _state(window, card)
    for _ in range(wl.SOURCE_MINUTE_LIMIT):
        window.limits.count_minute(window.channel, SOURCE)

    pressed = _confirm(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.card.can_recheck, pressed.not_through) == (
        flow.OK, "unknown", True, flow.MINUTE
    )
    assert window.business.requests == [] and _state(window, card) == before


def test_a_member_checks_again_from_another_conversation_and_the_words_are_filed_there(window):
    credential, conversation = _open(window)
    card = _sent(window, OTHER_CONVERSATION)

    assert _confirm(window, credential, card, DONE).card.status == "done"

    [body] = window.business.bodies("invoke")
    assert body["conversation"]["id"] == OTHER_CONVERSATION
    [(_, params)] = window.conn.writes("chat_messages")
    assert (params[0], params[5]) == (conversation, text.LINES["done"].en)
    assert _context(window, credential) == [text.LINES["done"].en]


def test_still_unsure_after_checking_again_files_no_words_a_second_time(window):
    credential, conversation = _open(window)
    card = _draft(window, conversation)

    first = _confirm(window, credential, card, _unsure)
    again = _confirm(window, credential, card, _unsure)

    assert (first.card.status, again.card.status, len(window.business.requests)) == ("unknown", "unknown", 2)
    assert _lines(window) == [text.words(("unsure", "unsure2"), "en")]


def test_a_sending_an_interruption_left_pressed_once_it_cannot_be_checked_again_files_late(window):
    credential, conversation = _open(window)
    card = _card(window, "sending", conversation, sent_at=NOW - timedelta(hours=23))

    pressed = _confirm(window, credential, card)

    assert (pressed.outcome, pressed.card.status, pressed.card.can_recheck) == (flow.OK, "unknown", False)
    assert window.business.requests == [] and _row(window.world, card)["status"] == "unknown"
    assert _lines(window) == [text.words(("unsure", "late"), "en")]
