"""Cancelling a card, "seen", the window's list and the words filed (CHAT-TASK-196): `app.services.webchat_actions`.

DESIGN_INTEGRATION.md 15.6 and 15.14. The visitors' records are the user store's
against test_user_store.py's stand-in Redis, until when a member's
conversation is theirs against test_webchat_identity.py's, the limits are in
memory and the audit log writes to test_audit.py's fake connection. The card's
rules (app.integrations.actions) are replaced by stand-ins that answer as
they would: test_webchat_actions_db.py runs the flow against a database.
"""
import json
import logging
from contextlib import nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app.config import settings
from app.integrations import actions, capabilities, client
from app.integrations import service as integrations
from app.services import audit, llm
from app.services import webchat_action_text as text
from app.services import webchat_actions as flow
from app.services import webchat_identity as identity
from app.services import webchat_limits as wl
from app.services import webchat_turn as turn
from app.services import webchat_visitor as visitor
from app.services.audit import AuditStore
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_audit import URL, FakeConnection
from tests.test_user_store import FakeRedis as StoreRedis
from tests.test_webchat_identity import FakeRedis as IdentityRedis
from tests.test_webchat_turn import CHANNEL as HOTEL
from tests.test_webchat_turn import _bot as hotel_bot
from tests.test_webchat_turn import _message as hotel_message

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
NOW = datetime(2026, 12, 6, 12, 0, 0)
UNIX = NOW.timestamp()
BOT_ID = 7
MEMBER = "member-green-tree"
INVOCATION = "0190f000-0000-7000-8000-000000000001"
SUMMARY = "Return one blue T-shirt (M), refund RM 59.00"
RESULT = "Refund RF-1 is waiting for review"
CONN = object()


@pytest.fixture
def world(monkeypatch):
    """The stores the flow uses, each a stand-in; the bot found, the database's transactions handed straight on."""
    store_redis = StoreRedis()
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: store_redis)
    member_redis = IdentityRedis()
    identity.reset()
    monkeypatch.setattr(identity, "_client_factory", lambda url: member_redis)
    limits = wl.WebchatLimits()
    limits._url = ""
    conn = FakeConnection()
    calls = []
    with patch.multiple(settings, redis_url="redis://stand-in:6379/16", chatbot_env="demo"), \
            patch.object(visitor, "user_store", store), patch.object(flow, "user_store", store), \
            patch.object(flow, "webchat_limits", limits), \
            patch.object(audit, "audit_store", AuditStore(URL, connect=lambda dsn: conn)), \
            patch.object(flow, "_clock", return_value=UNIX), \
            patch.object(flow, "_bot_id", return_value=BOT_ID), \
            patch.object(flow, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
            patch.object(integrations, "_transaction", side_effect=lambda engine, work: work(CONN)), \
            patch.object(actions, "cancel", side_effect=AssertionError("cancelled")), \
            patch.object(actions, "report_seen", side_effect=AssertionError("seen")), \
            patch.object(actions, "read_card", side_effect=AssertionError("read")), \
            patch.object(actions, "window_cards", side_effect=AssertionError("listed")), \
            patch.object(actions, "confirm", side_effect=AssertionError("confirmed")), \
            patch.object(actions, "record_answer", side_effect=AssertionError("answered")), \
            patch.object(actions, "holding_back", side_effect=AssertionError("held")), \
            patch.object(actions, "make_card", side_effect=AssertionError("made")), \
            patch.object(client, "preview", side_effect=AssertionError("previewed")), \
            resolve.serving(None):
        yield SimpleNamespace(store=store, member_redis=member_redis, limits=limits, conn=conn, calls=calls)
    identity.reset()


def _open(world, *, member=MEMBER, language="en", spoke=True, valid=True) -> str:
    """A conversation, a member's unless `member` is None, that has said a word unless `spoke` is false."""
    with resolve.serving(CHANNEL):
        credential = visitor.start(language=language, bot_id="web-bot", member=member)
        if spoke:
            profile = visitor.find(credential)
            profile.add_message("user", "I want a refund")
            world.store.save(profile)
    if member is not None and valid:
        world.member_redis.values[identity.valid_key(CHANNEL.id, visitor.visitor_id(credential))] = json.dumps(
            {"exp": int(UNIX) + 300, "verified_at": UNIX - 10}
        )
    return credential


def _profile(credential):
    with resolve.serving(CHANNEL):
        return visitor.find(credential)


def _lines(world) -> list[tuple[str, str]]:
    return [(params[4], params[5]) for _, params in world.conn.writes("chat_messages")]


def _context(credential) -> list[tuple[str, str]]:
    return [(m.role, m.content) for m in _profile(credential).history]


def _card(status, stored=None, **overrides) -> actions.Card:
    values = dict(
        id=1, invocation_id=INVOCATION, tenant_id=CHANNEL.tenant_id, integration_id=5, channel_id=CHANNEL.id,
        conversation_id="c", customer_ref="web-0", subject=MEMBER, capability="shop_request_refund",
        risk="write_low", stored=stored or status, status=status, late=False, can_recheck=False, error_code=None,
        summary=SUMMARY, result_text=RESULT, pending_id="RF-1", created_at=NOW - timedelta(minutes=1),
        expires_at=NOW + timedelta(minutes=9), sent_at=None, finished_at=None, seen_at=None,
    )
    return actions.Card(**{**values, **overrides})


def _answers(world, name, result):
    """The rules' `name` answering `result`, each call's arguments kept."""
    def answer(connection, **arguments):
        assert connection is CONN
        world.calls.append((name, arguments))
        if isinstance(result, BaseException):
            raise result
        return result
    return patch.object(actions, name, side_effect=answer)


def _cancel(credential, invocation_id=INVOCATION) -> flow.Pressed:
    return flow.cancel(CHANNEL, credential, invocation_id)


def _seen(credential, invocation_id=INVOCATION) -> flow.Pressed:
    return flow.seen(CHANNEL, credential, invocation_id)


def _confirm(credential, invocation_id=INVOCATION) -> flow.Pressed:
    return flow.confirm(CHANNEL, credential, "198.51.100.7", invocation_id)


def _hold(world, credential, message_id="m-1"):
    return world.limits.conversation(CHANNEL, visitor.visitor_id(credential), message_id)


# --- cancelling


def test_a_draft_cancelled_files_cancelled_once_in_the_rows_and_the_context(world):
    credential = _open(world, language="zh")
    with _answers(world, "cancel", actions.Cancelled(_card("draft"), _card("cancelled"))):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "cancelled", None)
    assert _lines(world) == [("assistant", "已取消，没有提交")]
    assert _context(credential) == [("user", "I want a refund"), ("assistant", "已取消，没有提交")]
    [(name, arguments)] = world.calls
    who = arguments["who"]
    assert (name, arguments["invocation_id"], arguments["bot_id"], arguments["now"]) == ("cancel", INVOCATION, BOT_ID,
                                                                                         NOW)
    assert (who.channel_id, who.conversation_id, who.subject) == (
        CHANNEL.id, _profile(credential).conversation_id, MEMBER
    )


def test_a_card_cancelled_again_files_nothing(world):
    credential = _open(world)
    with _answers(world, "cancel", actions.Cancelled(_card("cancelled"), _card("cancelled"))):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status) == (flow.OK, "cancelled")
    assert _lines(world) == [] and len(_context(credential)) == 1


def test_a_card_sent_is_answered_as_it_is_and_files_nothing(world):
    sent = _card("pending", sent_at=NOW - timedelta(minutes=2))
    credential = _open(world)
    with _answers(world, "cancel", actions.Cancelled(sent, sent)):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "pending", None)
    assert _lines(world) == []


def test_a_draft_expired_on_cancelling_files_nothing(world):
    credential = _open(world)
    with _answers(world, "cancel", actions.Cancelled(_card("expired", stored="draft"), _card("expired"))):
        assert _cancel(credential).card.status == "expired"

    assert _lines(world) == []


def test_an_anonymous_visitor_cancels_as_nobody(world):
    credential = _open(world, member=None)
    with _answers(world, "cancel", actions.Cancelled(_card("draft", subject=None), _card("cancelled", subject=None))):
        assert _cancel(credential).card.member is False

    assert world.calls[0][1]["who"].subject is None
    assert _lines(world) == [("assistant", "Cancelled, nothing was submitted")]


def test_a_card_not_the_askers_is_no_such_action(world):
    credential = _open(world)
    with _answers(world, "cancel", None):
        assert _cancel(credential) == flow.Pressed(flow.NO_SUCH_ACTION)

    assert _lines(world) == []


# --- the words, where they cannot be filed


def test_an_empty_context_files_neither_and_the_greeting_stays_first(world):
    credential = _open(world, spoke=False)
    with _answers(world, "cancel", actions.Cancelled(_card("draft"), _card("cancelled"))):
        assert _cancel(credential).outcome == flow.OK

    assert _lines(world) == [] and _context(credential) == []


def test_a_result_seen_before_the_first_word_leaves_the_greeting_first(world):
    """The window's own sentence flow (app.services.webchat_turn), on test_webchat_turn.py's hotel."""
    with resolve.serving(HOTEL):
        credential = visitor.start(language="en", bot_id=HOTEL.bot_key)
    with _answers(world, "report_seen", actions.Seen(True, _card("approved", subject=None, seen_at=NOW))):
        assert flow.seen(HOTEL, credential, INVOCATION).outcome == flow.OK
    assert _lines(world) == []

    with patch.object(turn, "user_store", world.store), patch.object(turn, "webchat_limits", world.limits), \
            patch.object(llm._web_client.messages, "create", return_value=hotel_message("Sure.")):
        assert turn.send(HOTEL, credential, "198.51.100.7", "m-1", "Hello there").outcome == turn.OK

    assert _lines(world) == [
        ("assistant", turn.greeting(hotel_bot(), "en")), ("user", "Hello there"), ("assistant", "Sure."),
    ]


def test_words_the_context_does_not_take_do_not_change_the_answer(world, caplog):
    credential = _open(world)
    with _answers(world, "cancel", actions.Cancelled(_card("draft"), _card("cancelled"))), \
            patch.object(world.store, "save", return_value=False), caplog.at_level(logging.INFO):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status) == (flow.OK, "cancelled")
    assert f"business action {INVOCATION}: its words were not kept" in caplog.text


def test_words_that_raise_do_not_change_the_answer(world, caplog):
    credential = _open(world)
    with _answers(world, "cancel", actions.Cancelled(_card("draft"), _card("cancelled"))), \
            patch.object(audit, "record_message", side_effect=RuntimeError(SUMMARY)), caplog.at_level(logging.INFO):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status) == (flow.OK, "cancelled")
    assert "its words were not filed (RuntimeError)" in caplog.text
    assert SUMMARY not in caplog.text
    assert audit.current() is None


# --- identity first


def _expired(world):
    return _open(world, valid=False)


def _unavailable(world):
    credential = _open(world)
    world.member_redis.broken = True
    return credential


def _gone(world):
    return visitor.new_credential()


@pytest.mark.parametrize(
    ("make", "outcome"),
    [(_expired, flow.IDENTITY_EXPIRED), (_unavailable, flow.UNAVAILABLE), (_gone, flow.CONVERSATION_ENDED)],
    ids=["expired", "unavailable", "gone"],
)
def test_an_identity_not_good_now_changes_nothing_in_any_of_the_three(world, make, outcome):
    credential = make(world)

    # The rules' stand-ins raise when called: nothing is read or written.
    assert _cancel(credential) == flow.Pressed(outcome)
    assert _confirm(credential) == flow.Pressed(outcome)
    assert _seen(credential) == flow.Pressed(outcome)
    assert flow.window_cards(CHANNEL, credential) == flow.Listed(outcome)
    assert _lines(world) == []


def test_a_bot_gone_or_unreadable_changes_nothing(world):
    credential = _open(world)
    with patch.object(flow, "_bot_id", return_value=None):
        assert _cancel(credential) == flow.Pressed(flow.NOT_AVAILABLE)
    with patch.object(flow, "_bot_id", side_effect=sa.exc.OperationalError("SELECT", {}, Exception())):
        assert _seen(credential) == flow.Pressed(flow.UNAVAILABLE)


def test_an_identity_expired_while_waiting_for_the_lock_changes_nothing(world):
    credential = _open(world)
    real = flow._asker
    seen = []

    def expiring(channel, credential_, unix):
        seen.append(unix)
        # The second reading, under the lock, finds it expired.
        return real(channel, credential_, unix) if len(seen) == 1 else flow.IDENTITY_EXPIRED

    with patch.object(flow, "_asker", side_effect=expiring):
        assert _cancel(credential) == flow.Pressed(flow.IDENTITY_EXPIRED)
    assert len(seen) == 2


# --- not getting through


def test_a_draft_the_lock_keeps_from_cancelling_is_answering_another(world):
    credential = _open(world)
    with _hold(world, credential), _answers(world, "read_card", _card("draft")):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.ANSWERING_ANOTHER, "draft", None)
    assert [name for name, _ in world.calls] == ["read_card"]


def test_a_card_sent_the_lock_keeps_from_cancelling_is_answered_as_it_is(world):
    credential = _open(world)
    with _hold(world, credential, INVOCATION), _answers(world, "read_card", _card("sending", sent_at=NOW)):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "sending", flow.ANSWERING_ANOTHER)


def test_no_slot_reads_the_card_first(world):
    credential = _open(world)
    taken = [world.limits.take_slot() for _ in range(wl.SLOTS)]
    try:
        with _answers(world, "read_card", _card("draft")):
            assert _cancel(credential).outcome == flow.BUSY
    finally:
        for _ in taken:
            world.limits.release_slot()


def test_a_database_not_writing_reads_the_card_first(world):
    credential = _open(world)
    with _answers(world, "cancel", sa.exc.OperationalError("UPDATE", {}, Exception())), \
            _answers(world, "read_card", _card("unknown", sent_at=NOW - timedelta(minutes=1))):
        pressed = _cancel(credential)

    assert (pressed.outcome, pressed.card.status, pressed.not_through) == (flow.OK, "unknown", flow.UNAVAILABLE)
    assert _lines(world) == []


def test_a_card_that_cannot_even_be_read_is_unsure_never_not_cancelled(world):
    credential = _open(world)
    with _hold(world, credential), _answers(world, "read_card", sa.exc.OperationalError("SELECT", {}, Exception())):
        assert _cancel(credential) == flow.Pressed(flow.UNSURE)


def test_the_lock_and_the_slot_are_given_back(world):
    credential = _open(world)
    with _answers(world, "cancel", actions.Cancelled(_card("draft"), _card("cancelled"))):
        _cancel(credential)

    with _hold(world, credential):
        pass
    assert all(world.limits.take_slot() for _ in range(wl.SLOTS))


# --- seen


@pytest.mark.parametrize(("status", "keys"), [
    ("approved", ("approved",)), ("rejected", ("rejected",)), ("lapsed", ("lapsed", "again")),
    ("expired", ("expired", "again")),
])
def test_a_result_seen_the_first_time_files_its_words(world, status, keys):
    credential = _open(world, language="ms")
    with _answers(world, "report_seen", actions.Seen(True, _card(status, seen_at=NOW))):
        pressed = _seen(credential)

    assert (pressed.outcome, pressed.card.status, pressed.card.seen) == (flow.OK, status, True)
    assert _lines(world) == [("assistant", text.words(keys, "ms"))]
    assert _context(credential)[-1] == ("assistant", text.words(keys, "ms"))


@pytest.mark.parametrize("status", ["done", "failed"])
def test_done_and_failed_seen_file_nothing(world, status):
    credential = _open(world)
    with _answers(world, "report_seen", actions.Seen(True, _card(status, seen_at=NOW))):
        assert _seen(credential).outcome == flow.OK

    assert _lines(world) == []


def test_seen_a_second_time_files_nothing(world):
    credential = _open(world)
    with _answers(world, "report_seen", actions.Seen(False, _card("approved", seen_at=NOW))):
        assert _seen(credential).outcome == flow.OK

    assert _lines(world) == []


def test_seen_held_by_the_lock_is_answering_another_and_reads_nothing(world):
    credential = _open(world)
    with _hold(world, credential):
        assert _seen(credential) == flow.Pressed(flow.ANSWERING_ANOTHER)


def test_seen_takes_no_slot(world):
    credential = _open(world)
    taken = [world.limits.take_slot() for _ in range(wl.SLOTS)]
    try:
        with _answers(world, "report_seen", actions.Seen(True, _card("approved", seen_at=NOW))):
            assert _seen(credential).outcome == flow.OK
    finally:
        for _ in taken:
            world.limits.release_slot()


def test_seen_the_database_not_writing_is_unavailable(world):
    credential = _open(world)
    with _answers(world, "report_seen", sa.exc.OperationalError("UPDATE", {}, Exception())):
        assert _seen(credential) == flow.Pressed(flow.UNAVAILABLE)


# --- the window's list


def test_the_window_has_the_rules_list(world):
    credential = _open(world)
    shown = actions.shown(_card("draft"), NOW)
    with _answers(world, "window_cards", [shown]):
        assert flow.window_cards(CHANNEL, credential) == flow.Listed(flow.OK, (shown,))

    [(name, arguments)] = world.calls
    assert (arguments["who"].subject, arguments["bot_id"], arguments["now"]) == (MEMBER, BOT_ID, NOW)


def test_the_window_list_unreadable_is_unavailable(world):
    credential = _open(world)
    with _answers(world, "window_cards", sa.exc.OperationalError("SELECT", {}, Exception())):
        assert flow.window_cards(CHANNEL, credential) == flow.Listed(flow.UNAVAILABLE)


# --- one card, for a sentence sent again (DESIGN_INTEGRATION.md 15.17, CHAT-TASK-216)


@pytest.mark.parametrize("member", [MEMBER, None], ids=["member", "anonymous"])
def test_a_card_for_a_sentence_sent_again_is_read_as_it_is_now(world, member):
    credential = _open(world, member=member)
    profile = _profile(credential)
    card = _card("sending", subject=member, sent_at=NOW)

    with _answers(world, "read_card", card), resolve.serving(CHANNEL):
        shown = flow.card_now(CHANNEL, profile, INVOCATION)

    assert shown == actions.shown(card, NOW)
    [(name, arguments)] = world.calls
    assert (name, arguments["invocation_id"], arguments["who"], arguments["bot_id"], arguments["now"]) == (
        "read_card", INVOCATION, actions.Who(CHANNEL.id, profile.conversation_id, member), BOT_ID, NOW
    )
    # Whose the conversation is, the sentence has looked at already.
    assert world.member_redis.reads == 0


@pytest.mark.parametrize(
    "read", [None, sa.exc.OperationalError("SELECT", {}, Exception()), RuntimeError("broke")],
    ids=["not the askers or not there", "the database", "anything else"],
)
def test_a_card_not_there_or_not_read_for_a_sentence_sent_again_is_none(world, read, caplog):
    profile = _profile(_open(world))

    with _answers(world, "read_card", read), resolve.serving(CHANNEL), caplog.at_level(logging.INFO):
        assert flow.card_now(CHANNEL, profile, INVOCATION) is None

    assert len(world.calls) == 1
    assert MEMBER not in caplog.text and SUMMARY not in caplog.text


@pytest.mark.parametrize("bot", ["gone", "unreadable"])
def test_a_bot_gone_or_unreadable_is_no_card_for_a_sentence_sent_again(world, bot):
    profile = _profile(_open(world))
    found = {"return_value": None} if bot == "gone" else {"side_effect": sa.exc.OperationalError("SELECT", {},
                                                                                                  Exception())}

    with patch.object(flow, "_bot_id", **found), _answers(world, "read_card", _card("draft")), \
            resolve.serving(CHANNEL):
        assert flow.card_now(CHANNEL, profile, INVOCATION) is None

    assert world.calls == []


# --- what is never written down


def test_no_log_repr_or_exception_has_what_the_customer_or_the_other_side_wrote(world, caplog):
    credential = _open(world)
    with caplog.at_level(logging.DEBUG), \
            _answers(world, "cancel", actions.Cancelled(_card("draft"), _card("cancelled"))):
        pressed = _cancel(credential)
    with caplog.at_level(logging.DEBUG), _hold(world, credential), _answers(world, "read_card", _card("draft")):
        held = _cancel(credential)

    shown = repr(pressed) + repr(held) + repr(flow.Listed(flow.OK, (pressed.card,)))
    for secret in (SUMMARY, RESULT, MEMBER, credential, visitor.visitor_id(credential), "I want a refund"):
        assert secret not in caplog.text
        assert secret not in shown
    assert f"business action {INVOCATION}: cancel came to ok, cancelled" in caplog.text


def test_an_invocation_id_from_the_window_is_not_logged_when_no_card_has_it(world, caplog):
    credential = _open(world)
    with caplog.at_level(logging.DEBUG), _answers(world, "cancel", None):
        _cancel(credential, "made-up <script>")

    assert "made-up" not in caplog.text


# --- making a card and confirming, with the rules' stand-ins (CHAT-TASK-197)

ENDPOINT = client.Endpoint("https://shop.example.com", "ig_" + "0" * 24, 1, "the-shops-secret-key")
USABLE = capabilities.Usable(
    integration_id=5, public_id=ENDPOINT.public_id, kind="shop", base_url=ENDPOINT.base_url,
    tenant_ref="tenant-apple", name="shop_request_refund", capability=None, effective_risk="write_low",
    requires_customer=False, sends_customer=True,
)
INPUT = {"order_number": "A-1", "reason": "颜色不对"}
TOKEN = "preview-token-apple"


def _send(again=False) -> actions.Send:
    return actions.Send(capabilities.Ready(USABLE, ENDPOINT), INVOCATION, "write_low", INPUT, TOKEN, again)


def test_making_a_card_for_a_member_whose_identity_ran_out_asks_nothing(world):
    credential = _open(world, valid=False)

    # The rules' and the client's stand-ins raise when called.
    made = flow.make_card(CHANNEL, _profile(credential), USABLE.name, INPUT, seconds_left=40.0)

    assert made == flow.Made(flow.UNAVAILABLE)


def test_a_made_cards_words_and_the_business_systems_message_are_not_in_its_repr():
    made = flow.Made(flow.REFUSED, words=text.ask("en"), error_code="NOT_ALLOWED", message=SUMMARY)

    assert "NOT_ALLOWED" in repr(made)
    assert SUMMARY not in repr(made) and text.ask("en") not in repr(made)


@pytest.mark.parametrize(("raised", "outcome"), [
    (ValueError("refused before sending"), client.NOT_SENT), (RuntimeError("half way"), client.UNSURE),
], ids=["before sending", "not known"])
def test_a_request_the_client_raises_for_is_written_as_what_is_known_of_it(world, raised, outcome):
    credential = _open(world)
    sending = _card("sending", sent_at=NOW)
    written = _card("failed" if outcome == client.NOT_SENT else "unknown", sent_at=NOW)
    with _answers(world, "read_card", _card("draft")), \
            _answers(world, "confirm", actions.Confirmed(_card("draft"), sending, _send())), \
            _answers(world, "record_answer", written), \
            patch.object(client, "invoke", side_effect=raised):
        pressed = _confirm(credential)

    [answer] = [arguments["answer"] for name, arguments in world.calls if name == "record_answer"]
    assert answer.outcome == outcome
    assert (pressed.outcome, pressed.card.status) == (flow.OK, written.status)


def test_the_customer_sent_on_checking_again_is_the_cards_own_with_this_conversations_moment(world):
    credential = _open(world, language="zh")
    unknown = _card("unknown", sent_at=NOW - timedelta(minutes=5), can_recheck=True, conversation_id="c-elsewhere")
    with _answers(world, "read_card", unknown), \
            _answers(world, "confirm", actions.Confirmed(unknown, unknown, _send(again=True))), \
            _answers(world, "record_answer", _card("done", sent_at=NOW, conversation_id="c-elsewhere")), \
            patch.object(client, "invoke", return_value=client.Answer(client.ANSWERED, status="ok")) as invoke:
        assert _confirm(credential).card.status == "done"

    sent = invoke.call_args.kwargs
    assert (sent["invocation_id"], sent["risk"], sent["input"], sent["preview_token"]) == (
        INVOCATION, "write_low", INPUT, TOKEN
    )
    assert sent["conversation"] == client.Conversation("c-elsewhere", "webchat", "zh")
    customer = sent["customer"]
    assert (customer.subject, customer.verified_via, customer.verified_at.timestamp()) == (
        MEMBER, "webchat_token", UNIX - 10
    )
    assert sent["seconds_left"] == flow.SEND_SECONDS


def test_an_answer_not_written_and_a_card_not_read_back_is_answered_sending(world):
    credential = _open(world)
    unknown = _card("unknown", sent_at=NOW - timedelta(minutes=5), can_recheck=True)
    reads = iter([unknown])

    def read(connection, **arguments):
        for card in reads:
            return card
        raise sa.exc.OperationalError("SELECT", {}, Exception())

    with patch.object(actions, "read_card", side_effect=read), \
            _answers(world, "confirm", actions.Confirmed(unknown, unknown, _send(again=True))), \
            _answers(world, "record_answer", sa.exc.OperationalError("UPDATE", {}, Exception())), \
            patch.object(client, "invoke", return_value=client.Answer(client.ANSWERED, status="ok")):
        pressed = _confirm(credential)

    assert (pressed.outcome, pressed.card.status, pressed.card.can_recheck, pressed.not_through) == (
        flow.OK, "sending", False, None
    )
    assert _lines(world) == []
