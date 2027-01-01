"""The window's members and cards (CHAT-TASK-217): `app.routers.widget` with the business systems on.

DESIGN_INTEGRATION.md 9 and 15.18. The app is the demo instance's with
WEB_CHAT_ENABLED and BUSINESS_SYSTEMS_ENABLED on, its lifespan not run; the
switch off is test_widget_api.py's, and what is mounted test_instance.py's. The
stores are test_widget_api.py's stand-ins. Where a test goes through the card
flow itself (app.services.webchat_actions), its rules (app.integrations.actions)
and the contract's client are stand-ins that raise unless a test gives them an
answer, as in test_webchat_actions.py; elsewhere the flow's outcome is given
and only what the window is answered is looked at.
"""
import json
import logging
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.config import settings
from app.integrations import actions, channel_identity, client
from app.integrations import service as integrations
from app.main import create_app
from app.routers import widget
from app.services import webchat_actions as flow
from app.services import webchat_identity as identity
from app.services import webchat_turn as turn
from app.services import webchat_visitor as visitor
from tests.test_webchat_actions import BOT_ID, CONN, INVOCATION, MEMBER, NOW, RESULT, SUMMARY, UNIX, _card, _send
from tests.test_widget_api import (  # noqa: F401 - world is a fixture
    CHANNEL,
    QUERY,
    SAME_ORIGIN,
    SOURCE,
    _bearer,
    _detail,
    _no_store,
    _snapshot,
    world,
)

TOKEN = "a-token-of-plain-words"
IDENTITY = f"{widget.PREFIX}/identity"
ACTIONS = f"{widget.PREFIX}/actions"
CONVERSATIONS = f"{widget.PREFIX}/conversations"
CONFIG = f"{widget.PREFIX}/config"
BUTTONS = ("confirm", "cancel", "seen")
SHOWN = actions.Shown(
    invocation_id=INVOCATION, status="draft", error_code=None, summary=SUMMARY, result_text=None, expires_in=540,
    can_recheck=False, member=True, seen=False,
)


def _button(name: str, action_id: str = INVOCATION) -> str:
    return f"{ACTIONS}/{action_id}/{name}"


@pytest.fixture
def desk(world):  # noqa: F811
    """test_widget_api.py's stores for the card flow too; its rules and the client raise unless given an answer."""
    with patch.object(flow, "user_store", world.store), patch.object(flow, "webchat_limits", world.limits), \
            patch.object(flow, "_clock", return_value=UNIX), \
            patch.object(flow, "_bot_id", return_value=BOT_ID), \
            patch.object(flow, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
            patch.object(integrations, "_transaction", side_effect=lambda engine, work: work(CONN)), \
            patch.object(actions, "read_card", side_effect=AssertionError("read")), \
            patch.object(actions, "confirm", side_effect=AssertionError("confirmed")), \
            patch.object(actions, "cancel", side_effect=AssertionError("cancelled")), \
            patch.object(actions, "report_seen", side_effect=AssertionError("seen")), \
            patch.object(actions, "window_cards", side_effect=AssertionError("listed")), \
            patch.object(actions, "record_answer", side_effect=AssertionError("answered")), \
            patch.object(client, "invoke", side_effect=AssertionError("sent")):
        yield world


@pytest.fixture
def http(desk):
    """The app with both switches on, from SOURCE. The lifespan, which would check the switch's keys, is not run."""
    with patch.multiple(settings, web_chat_enabled=True, business_systems_enabled=True):
        yield TestClient(create_app(), headers={"X-Real-IP": SOURCE})


def _post(http, path, body=None, *, credential=None, headers=SAME_ORIGIN):
    sent = dict(headers)
    if credential is not None:
        sent.update(_bearer(credential))
    return http.post(path, params=QUERY, json={} if body is None else body, headers=sent)


def _anonymous() -> str:
    with widget.resolve.serving(CHANNEL):
        return visitor.start(language="en", bot_id="hotel")


def _answers(name, *results):
    """The rules' `name` answering each of `results` in turn."""
    given = iter(results)

    def answer(connection, **arguments):
        result = next(given)
        if isinstance(result, BaseException):
            raise result
        return result
    return patch.object(actions, name, side_effect=answer)


def _keyed(keyed):
    return patch.object(widget, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
        patch.object(channel_identity, "has_identity_key", side_effect=lambda connection, channel_id: keyed)


# --- config


@pytest.mark.parametrize("keyed", [True, False])
def test_config_says_whether_members_are_recognised_and_that_there_are_cards(http, keyed):
    engine, has = _keyed(keyed)
    with engine, has:
        response = http.get(CONFIG, params=QUERY)

    assert response.status_code == 200
    _no_store(response)
    assert (response.json()["identity"], response.json()["actions"]) == (keyed, True)


def test_config_answers_as_ever_when_the_stored_key_does_not_open(http):
    stored = SimpleNamespace(execute=lambda statement: SimpleNamespace(first=lambda: SimpleNamespace(stored=True)))
    with patch.object(widget, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(stored))), \
            patch.object(channel_identity.vault, "decrypt", side_effect=channel_identity.vault.VaultError("no")):
        response = http.get(CONFIG, params=QUERY)

    assert (response.status_code, response.json()["identity"]) == (200, True)


def test_config_whose_key_cannot_be_read_is_503_unavailable(http):
    with patch.object(widget, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
            patch.object(channel_identity, "has_identity_key",
                         side_effect=sa.exc.OperationalError("SELECT", {}, Exception())):
        response = http.get(CONFIG, params=QUERY)

    assert (response.status_code, _detail(response)) == (503, "unavailable")
    _no_store(response)


# --- a member's conversation and renewing


@pytest.mark.parametrize(("opened", "status", "answer"), [
    (turn.Opened("ok", "the-credential", 290), 201, {"credential": "the-credential", "expires_in": 290}),
    (turn.Opened(turn.IDENTITY_REFUSED), 403, {"detail": "identity_refused"}),
    (turn.Opened("day"), 429, {"detail": "day"}),
    (turn.Opened(turn.UNAVAILABLE), 503, {"detail": "unavailable"}),
], ids=["opened", "refused", "day", "unavailable"])
def test_opening_with_a_token_answers_the_flows_outcome(http, opened, status, answer):
    with patch.object(turn, "open_conversation", return_value=opened) as opening:
        response = _post(http, CONVERSATIONS, {"language": "zh", "token": TOKEN})

    assert (response.status_code, response.json()) == (status, answer)
    assert opening.call_args.args[1:] == (SOURCE, "zh", TOKEN)
    _no_store(response)


@pytest.mark.parametrize(("renewed", "status", "answer"), [
    (turn.Renewed("ok", 300), 200, {"expires_in": 300}),
    (turn.Renewed("ok"), 200, {"expires_in": None}),
    (turn.Renewed(turn.IDENTITY_REFUSED), 403, {"detail": "identity_refused"}),
    (turn.Renewed(turn.ANOTHER_PERSON), 409, {"detail": "another_person"}),
    (turn.Renewed(turn.CONVERSATION_ENDED), 401, {"detail": "conversation_ended"}),
    (turn.Renewed(turn.NOT_AVAILABLE), 404, {"detail": "not_available"}),
    (turn.Renewed(turn.UNAVAILABLE), 503, {"detail": "unavailable"}),
], ids=["member", "anonymous", "refused", "another", "ended", "not-available", "unavailable"])
def test_renewing_answers_each_of_the_flows_outcomes(http, renewed, status, answer):
    with patch.object(turn, "renew", return_value=renewed) as renewing:
        response = _post(http, IDENTITY, {"token": TOKEN}, credential="the-credential")

    assert (response.status_code, response.json()) == (status, answer)
    assert renewing.call_args.args[1:] == ("the-credential", TOKEN)
    _no_store(response)


@pytest.mark.parametrize("token", [None, ""])
def test_renewing_with_null_or_empty_is_nobody_signed_in(http, token):
    with patch.object(turn, "renew", return_value=turn.Renewed("ok")) as renewing:
        assert _post(http, IDENTITY, {"token": token}).status_code == 200
    assert renewing.call_args.args[2] is None


@pytest.mark.parametrize("body", [{}, {"token": 7}, {"token": False}, {"token": [TOKEN]}, [TOKEN]])
def test_renewing_without_a_token_or_one_not_text_is_422_and_reads_nothing(desk, http, body):
    with patch.object(turn, "renew", side_effect=AssertionError("renewed")):
        response = _post(http, IDENTITY, body)

    assert (response.status_code, _detail(response)) == (422, "invalid_request")
    assert desk.reads == []


# --- the list


def test_the_list_gives_the_cards_oldest_first(http):
    later = actions.Shown(INVOCATION[:-1] + "2", "unknown", "CLOSED", "Another", None, None, False, False, False)
    with patch.object(flow, "window_cards", return_value=flow.Listed("ok", (SHOWN, later))):
        response = http.get(ACTIONS, params=QUERY, headers=_bearer("the-credential"))

    assert response.status_code == 200
    _no_store(response)
    assert [one["id"] for one in response.json()["actions"]] == [INVOCATION, later.invocation_id]
    assert response.json()["actions"][1]["code"] == "CLOSED"


@pytest.mark.parametrize(("outcome", "status"), [
    (flow.IDENTITY_EXPIRED, 403), (flow.CONVERSATION_ENDED, 401), (flow.NOT_AVAILABLE, 404),
    (flow.UNAVAILABLE, 503),
])
def test_the_list_not_given_answers_the_flows_outcome(http, outcome, status):
    with patch.object(flow, "window_cards", return_value=flow.Listed(outcome)):
        response = http.get(ACTIONS, params=QUERY)

    assert (response.status_code, response.json()) == (status, {"detail": outcome})


# --- the three buttons: each outcome the flow has


@pytest.mark.parametrize("button", BUTTONS)
@pytest.mark.parametrize(("pressed", "status", "detail"), [
    (flow.Pressed(flow.ANSWERING_ANOTHER, SHOWN), 409, "answering_another"),
    (flow.Pressed(flow.BUSY, SHOWN), 503, "busy"),
    (flow.Pressed(flow.MINUTE, SHOWN), 429, "minute"),
    (flow.Pressed(flow.DAY, SHOWN), 429, "day"),
    (flow.Pressed(flow.UNAVAILABLE, SHOWN), 503, "unavailable"),
    (flow.Pressed(flow.IDENTITY_EXPIRED), 403, "identity_expired"),
    (flow.Pressed(flow.CONVERSATION_ENDED), 401, "conversation_ended"),
    (flow.Pressed(flow.NO_SUCH_ACTION), 404, "no_such_action"),
    (flow.Pressed(flow.NOT_AVAILABLE), 404, "not_available"),
], ids=["another", "busy", "minute", "day", "unavailable-card", "expired", "ended", "no-such", "not-available"])
def test_a_press_not_through_answers_the_reason_alone(http, button, pressed, status, detail):
    with patch.object(flow, button, return_value=pressed):
        response = _post(http, _button(button), credential="the-credential")

    # Only the code: the card was certainly not sent, and the window keeps the one it has.
    assert (response.status_code, response.json()) == (status, {"detail": detail})
    _no_store(response)


@pytest.mark.parametrize("button", ["confirm", "cancel"])
@pytest.mark.parametrize("pressed", [
    flow.Pressed(flow.UNSURE), flow.Pressed(flow.UNAVAILABLE), flow.Pressed(flow.BUSY),
    flow.Pressed(flow.ANSWERING_ANOTHER), flow.Pressed(flow.OK),
], ids=["unsure", "unavailable", "busy", "another", "ok-without-a-card"])
def test_a_confirm_or_cancel_the_flow_cannot_say_of_is_503_unsure(http, button, pressed):
    with patch.object(flow, button, return_value=pressed):
        response = _post(http, _button(button))

    assert (response.status_code, _detail(response)) == (503, "unsure")


@pytest.mark.parametrize(("pressed", "status", "detail"), [
    (flow.Pressed(flow.UNAVAILABLE), 503, "unavailable"),
    (flow.Pressed(flow.ANSWERING_ANOTHER), 409, "answering_another"),
])
def test_seen_answers_unavailable_as_it_is(http, pressed, status, detail):
    with patch.object(flow, "seen", return_value=pressed):
        response = _post(http, _button("seen"))

    assert (response.status_code, _detail(response)) == (status, detail)


@pytest.mark.parametrize("button", BUTTONS)
@pytest.mark.parametrize("not_through", [None, flow.ANSWERING_ANOTHER, flow.MINUTE])
def test_a_press_answered_with_its_card_is_200(http, button, not_through):
    with patch.object(flow, button, return_value=flow.Pressed(flow.OK, SHOWN, not_through)):
        response = _post(http, _button(button))

    assert response.status_code == 200
    assert response.json() == {"action": widget.card(SHOWN), "not_through": not_through}


@pytest.mark.parametrize("button", ["confirm", "cancel"])
def test_a_channel_that_cannot_be_read_on_confirm_or_cancel_is_unsure(http, button):
    with patch.object(widget.resolve, "find_web_channel", side_effect=widget.resolve.ChannelUnavailable("down")):
        response = _post(http, _button(button))

    assert (response.status_code, _detail(response)) == (503, "unsure")


# --- the buttons through the card flow


def test_a_card_gives_exactly_the_designs_fields(desk, http):
    credential = _anonymous()
    done = _card("done", subject=MEMBER, sent_at=NOW, finished_at=NOW, result_text=RESULT, pending_id="other-side-pending-ref",
                 customer_ref="web-customer-ref")
    with _answers("read_card", _card("draft")), \
            _answers("confirm", actions.Confirmed(_card("draft"), _card("sending", sent_at=NOW), _send())), \
            _answers("record_answer", done), \
            patch.object(client, "invoke", return_value=client.Answer(client.ANSWERED, status="ok")):
        response = _post(http, _button("confirm"), credential=credential)

    assert response.status_code == 200
    assert response.json() == {"action": {
        "id": INVOCATION, "status": "done", "code": None, "summary": SUMMARY, "result": RESULT, "expires_in": None,
        "can_recheck": False, "member": True, "seen": False,
    }, "not_through": None}
    for kept in (MEMBER, "other-side-pending-ref", "web-customer-ref", _send().ready.endpoint.public_id, "shop_request_refund"):
        assert kept not in response.text


def test_confirming_twice_sends_one_request(desk, http):
    credential = _anonymous()
    done = _card("done", sent_at=NOW, finished_at=NOW)
    with _answers("read_card", _card("draft"), done), \
            _answers("confirm", actions.Confirmed(_card("draft"), _card("sending", sent_at=NOW), _send()),
                     actions.Confirmed(done, done, None)), \
            _answers("record_answer", done), \
            patch.object(client, "invoke", return_value=client.Answer(client.ANSWERED, status="ok")) as invoke:
        first = _post(http, _button("confirm"), credential=credential)
        second = _post(http, _button("confirm"), credential=credential)

    assert invoke.call_count == 1
    assert [r.json()["action"]["status"] for r in (first, second)] == ["done", "done"]


def test_a_second_press_while_the_first_holds_the_card_is_sending_and_sends_nothing(desk, http):
    credential = _anonymous()
    with _answers("read_card", _card("draft")), \
            desk.limits.conversation(CHANNEL, visitor.visitor_id(credential), INVOCATION):
        response = _post(http, _button("confirm"), credential=credential)

    assert response.status_code == 200
    assert (response.json()["action"]["status"], response.json()["not_through"]) == ("sending", "answering_another")


@pytest.mark.parametrize("button", ["confirm", "cancel"])
def test_a_press_not_through_on_a_card_sent_already_is_200_with_its_status_and_why(desk, http, button):
    credential = _anonymous()
    unknown = _card("unknown", sent_at=NOW - timedelta(minutes=5), can_recheck=True)
    with _answers("read_card", unknown), desk.limits.conversation(CHANNEL, visitor.visitor_id(credential), "m-1"):
        response = _post(http, _button(button), credential=credential)

    assert response.status_code == 200
    assert response.json()["action"]["status"] == "unknown"
    assert response.json()["not_through"] == "answering_another"


def test_a_press_not_through_on_a_draft_is_409_with_the_code_alone(desk, http):
    credential = _anonymous()
    with _answers("read_card", _card("draft")), \
            desk.limits.conversation(CHANNEL, visitor.visitor_id(credential), "m-1"):
        response = _post(http, _button("confirm"), credential=credential)

    assert (response.status_code, response.json()) == (409, {"detail": "answering_another"})


def test_a_card_that_cannot_be_read_after_a_press_not_through_is_unsure(desk, http):
    credential = _anonymous()
    with _answers("read_card", sa.exc.OperationalError("SELECT", {}, Exception())), \
            desk.limits.conversation(CHANNEL, visitor.visitor_id(credential), "m-1"):
        response = _post(http, _button("confirm"), credential=credential)

    assert (response.status_code, _detail(response)) == (503, "unsure")


def _identity_unsaid():
    return patch.object(identity, "who", return_value=identity.Now(identity.UNAVAILABLE))


def _record_unreadable():
    return patch.object(visitor, "find", side_effect=visitor.VisitorUnavailable("the record is not to be read"))


@pytest.mark.parametrize("unreadable", [_identity_unsaid, _record_unreadable], ids=["identity", "record"])
@pytest.mark.parametrize("button", ["confirm", "cancel"])
def test_an_identity_or_record_not_to_be_read_is_unsure_never_not_sent(desk, http, unreadable, button):
    credential = _anonymous()
    with unreadable():
        response = _post(http, _button(button), credential=credential)

    # The rules' stand-ins raise if anything was read.
    assert (response.status_code, _detail(response)) == (503, "unsure")


def test_an_identity_expired_is_403(desk, http):
    credential = _anonymous()
    with patch.object(identity, "who", return_value=identity.Now(identity.EXPIRED)):
        response = _post(http, _button("confirm"), credential=credential)

    assert (response.status_code, _detail(response)) == (403, "identity_expired")


# --- refused before anything is read


@pytest.mark.parametrize("button", BUTTONS)
@pytest.mark.parametrize("sent", [
    dict(headers={"Sec-Fetch-Site": "cross-site"}),
    dict(headers={"Origin": "https://www.example.com"}),
    dict(content=b"{}", headers={**SAME_ORIGIN, "Content-Type": "text/plain"}),
    dict(content=json.dumps({"padding": "x" * widget.MAX_BODY_BYTES}).encode(),
         headers={**SAME_ORIGIN, "Content-Type": "application/json"}),
    dict(content=b"[]", headers={**SAME_ORIGIN, "Content-Type": "application/json"}),
], ids=["cross-site", "other-origin", "not-json", "past-8kb", "not-an-object"])
def test_a_press_not_as_a_write_must_be_is_refused_and_reads_nothing(desk, http, button, sent):
    before = _snapshot(desk)
    if "content" in sent:
        response = http.post(_button(button), params=QUERY, content=sent["content"], headers=sent["headers"])
    else:
        response = http.post(_button(button), params=QUERY, json={}, headers=sent["headers"])

    assert response.status_code in (403, 415, 422)
    _no_store(response)
    assert desk.reads == []
    assert _snapshot(desk) == before


@pytest.mark.parametrize("button", BUTTONS)
@pytest.mark.parametrize("action_id", [
    INVOCATION.upper(), INVOCATION + "0", INVOCATION[:-1], INVOCATION.replace("-", "_"), "not-a-card", "1",
])
def test_an_id_not_in_its_form_is_no_such_action_and_reads_nothing(desk, http, button, action_id):
    response = _post(http, _button(button, action_id))

    assert (response.status_code, _detail(response)) == (404, "no_such_action")
    assert desk.reads == []


@pytest.mark.parametrize("path", [IDENTITY, ACTIONS, _button("confirm"), _button("cancel"), _button("seen")])
def test_a_preflight_to_a_new_path_is_given_no_permission(desk, http, path):
    response = http.options(path, params=QUERY, headers={
        "Origin": "https://www.example.com", "Access-Control-Request-Method": "POST",
    })

    assert response.status_code == 405
    _no_store(response)
    assert desk.reads == []


# --- nothing said, nothing kept


def test_no_token_credential_or_card_is_logged_or_in_an_error(desk, http, caplog):
    credential = _anonymous()
    answers = []
    with caplog.at_level(logging.DEBUG):
        with patch.object(turn, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))), \
                patch.object(identity, "renew", return_value=identity.REJECTED):
            answers.append(_post(http, IDENTITY, {"token": TOKEN}, credential=credential))
        with patch.object(identity, "open_member", side_effect=sa.exc.OperationalError("INSERT", {}, Exception())), \
                patch.object(turn, "_engine", return_value=SimpleNamespace(connect=lambda: nullcontext(CONN))):
            answers.append(_post(http, CONVERSATIONS, {"token": TOKEN}))
        with _answers("read_card", _card("draft")), \
                _answers("confirm", actions.Confirmed(_card("draft"), _card("sending", sent_at=NOW), _send())), \
                _answers("record_answer", _card("failed", sent_at=NOW, result_text=RESULT)), \
                patch.object(client, "invoke", return_value=client.Answer(client.ANSWERED, status="error")):
            answers.append(_post(http, _button("confirm"), credential=credential))
        with _answers("read_card", _card("draft")), \
                desk.limits.conversation(CHANNEL, visitor.visitor_id(credential), "m-1"):
            answers.append(_post(http, _button("cancel"), credential=credential))

    assert [a.status_code for a in answers] == [403, 503, 200, 409]
    for secret in (TOKEN, credential, SUMMARY, RESULT, MEMBER):
        assert secret not in caplog.text
        assert all(secret not in a.text for a in answers if a.status_code != 200)
    for answer in answers:
        _no_store(answer)
