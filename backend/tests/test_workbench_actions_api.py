"""The workbench's operations: reply, template, claim, transfer, assign, hand back (CHAT-TASK-083).

DESIGN_WORKBENCH.md 0.5 section 8, the end of 7.3 and W-13's endpoints. The
unit tests put stand-ins for app.workbench.sessions, sending, actions and
desk.touch behind the endpoints, so what is checked is the order of the
checks, the bodies as passed on, the answers, each reason's status and what
counts as an operation; the tests marked `integration` log in and use the
endpoints against an empty database migrated to head, with two tenants on the
workbench written straight in. The channels' credentials are stand-ins, so
`resolve.channel_by_id` is stood in for, and Meta is stood in for at
`httpx.post` and never reached. Numbers and names are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import json
import threading
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pymysql
import pytest
from fastapi.testclient import TestClient

from app import instance
from app.config import settings
from app.main import create_app
from app.routers import workbench_actions
from app.services import whatsapp
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import actions, auth, desk, operations, outgoing, replies, rounds, sending, sessions, telling, views
from tests.test_migrations import (
    account_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    member_row,
    meta_app_row,
    migrate,
    raw,
    settings_row,
    tenant_row,
)
from tests.test_workbench_api import (
    BASE_URL,
    COOKIE,
    JSON,
    TOKEN,
    FakeSessions,
    _detail,
    _no_store,
    _on_event_loop,
    _padded,
    _session,
)
from tests.test_workbench_desk_api import SUMMARY, SUMMARY_JSON, VIEWER
from tests.test_workbench_replies_db import _insert

API = "/api/workbench"
CONVERSATIONS = f"{API}/conversations"
# The conversation the viewer sees; any other id is not there.
SEEN = 7
UNSEEN = 8
REPLY_ID = 41
BODIES = {
    "reply": {"text": "Your order ships tomorrow.", "key": "k-1"},
    "template": {"template_id": 31, "params": ["Aminah", "4471"], "key": "k-1"},
    "claim": None,
    "transfer": {"account_id": 5},
    "assign": {"account_id": 5},
    "handback": None,
}
# What each endpoint calls.
CALLS = {
    "reply": "reply_text",
    "template": "send_template",
    "claim": "claim",
    "transfer": "transfer",
    "assign": "assign",
    "handback": "handback",
}
DELIVERIES = ("reply", "template")
ACTIONS = ("claim", "transfer", "assign", "handback")
WITH_BODY = ("reply", "template", "transfer", "assign")

# Each reason the rules give, and what it is answered with: status and detail. Written out here, not read.
ANSWERED = {
    "conversation_not_found": (404, "not_found"),
    "actor_not_found": (401, "not_authenticated"),
    "actor_disabled": (401, "not_authenticated"),
    "actor_expired": (401, "not_authenticated"),
    "supervisor_only": (403, "supervisor_only"),
    "target_not_found": (404, "target_not_found"),
    "group_not_found": (404, "group_not_found"),
    "text_empty": (422, "text_empty"),
    "text_too_long": (422, "text_too_long"),
    "not_assigning": (409, "not_assigning"),
    "round_in_progress": (409, "round_in_progress"),
    "no_round": (409, "no_round"),
    "already_assigned": (409, "already_assigned"),
    "not_holder": (409, "not_holder"),
    "target_disabled": (409, "target_disabled"),
    "target_expired": (409, "target_expired"),
    "target_is_assignee": (409, "target_is_assignee"),
    "already_in_group": (409, "already_in_group"),
    "not_staff_round": (409, "not_staff_round"),
    "no_assignee": (409, "no_assignee"),
    "round_over": (409, "round_over"),
    "key_taken": (409, "key_taken"),
    "reply_pending": (409, "reply_pending"),
    "reply_unknown": (409, "reply_unknown"),
    "reply_not_found": (409, "reply_not_found"),
    "channel_not_active": (409, "channel_not_active"),
    "window_closed": (409, "window_closed"),
    "template_not_available": (409, "template_not_available"),
    "template_params_invalid": (409, "template_params_invalid"),
}


# The real one, kept before any test stands in for it.
FINISH = actions.finish


def _agent_session() -> sessions.CurrentSession:
    return dataclasses.replace(_session(), role="agent")


class FakeOperations:
    """sending's, actions' and desk.touch's functions the endpoints call, in memory: every call, and its answer.

    `unavailable`, an exception class, is raised by every one but `touch` and
    `finish`, as the real ones raise when the database fails. `delivery` and
    `action` are what the conversation `SEEN` answers; any other is not seen.
    """

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.on_loop: list[bool] = []
        self.lock = threading.Lock()
        self.unavailable: type[Exception] | None = None
        self.delivery = sending.Delivery(SEEN, status="sent", outbound_id=REPLY_ID, claimed=True, summary=SUMMARY)
        self.action = actions.Action(SEEN, summary=SUMMARY)

    def _enter(self, name: str, **args) -> None:
        with self.lock:
            self.calls.append((name, args))
            self.on_loop.append(_on_event_loop())
        if self.unavailable is not None and name not in ("touch", "finish"):
            raise self.unavailable(f"cannot {name} (OperationalError, MySQL error 2003)")

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args(self, name: str) -> dict:
        [found] = [args for called, args in self.calls if called == name]
        return found

    def _delivered(self, conversation_id):
        return self.delivery if conversation_id == SEEN else sending.Delivery(
            conversation_id, refused=sending.CONVERSATION_NOT_FOUND
        )

    def _acted(self, conversation_id):
        return self.action if conversation_id == SEEN else actions.Action(
            conversation_id, refused=actions.CONVERSATION_NOT_FOUND
        )

    def reply_text(self, viewer, conversation_id, *, idempotency_key, text, now):
        self._enter("reply_text", viewer=viewer, conversation_id=conversation_id, key=idempotency_key, text=text, now=now)
        return self._delivered(conversation_id)

    def send_template(self, viewer, conversation_id, *, idempotency_key, template_id, params, now):
        self._enter(
            "send_template", viewer=viewer, conversation_id=conversation_id, key=idempotency_key,
            template_id=template_id, params=params, now=now,
        )
        return self._delivered(conversation_id)

    def claim(self, viewer, conversation_id, *, now):
        self._enter("claim", viewer=viewer, conversation_id=conversation_id, now=now)
        return self._acted(conversation_id)

    def transfer(self, viewer, conversation_id, *, target_id, now):
        self._enter("transfer", viewer=viewer, conversation_id=conversation_id, target_id=target_id, now=now)
        return self._acted(conversation_id)

    def transfer_to_group(self, viewer, conversation_id, *, group_id, now):
        self._enter("transfer_to_group", viewer=viewer, conversation_id=conversation_id, group_id=group_id, now=now)
        return self._acted(conversation_id)

    def assign(self, viewer, conversation_id, *, target_id, now):
        self._enter("assign", viewer=viewer, conversation_id=conversation_id, target_id=target_id, now=now)
        return self._acted(conversation_id)

    def handback(self, viewer, conversation_id, *, now):
        self._enter("handback", viewer=viewer, conversation_id=conversation_id, now=now)
        return self._acted(conversation_id)

    def touch(self, viewer, *, now):
        self._enter("touch", viewer=viewer, now=now)
        return True

    def finish(self, action):
        self._enter("finish", action=action)


@pytest.fixture
def fake_sessions(monkeypatch):
    """sessions in memory, with TOKEN a supervisor's session of a password of its own."""
    stand_in = FakeSessions()
    for name in ("login", "current_session", "logout", "change_password"):
        monkeypatch.setattr(sessions, name, getattr(stand_in, name))
    stand_in.in_force[TOKEN] = _session()
    return stand_in


@pytest.fixture
def fake(monkeypatch, fake_sessions):
    stand_in = FakeOperations()
    for name in ("reply_text", "send_template"):
        monkeypatch.setattr(sending, name, getattr(stand_in, name))
    for name in ("claim", "transfer", "transfer_to_group", "assign", "handback", "finish"):
        monkeypatch.setattr(actions, name, getattr(stand_in, name))
    monkeypatch.setattr(desk, "touch", stand_in.touch)
    return stand_in


@pytest.fixture
def app():
    with patch.object(settings, "workbench_enabled", True):
        return create_app()


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE_URL)


def _path(name: str, conversation=SEEN) -> str:
    return f"{CONVERSATIONS}/{conversation}/{name}"


def _request(client, path, *, token=TOKEN, csrf="right", body=None, content=None, content_type=JSON):
    """A POST as the workbench's page makes one; every answer is checked to carry no-store."""
    headers = {}
    if token is not None:
        headers["Cookie"] = f"{COOKIE}={token}"
    if csrf == "right":
        csrf = auth.csrf_token(token) if token else None
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    if body is not None or content is not None:
        if content_type is not None:
            headers["Content-Type"] = content_type
        if content is None:
            content = json.dumps(body)
    client.cookies.clear()
    return _no_store(client.post(path, headers=headers, content=content))


def _send(client, name, *, conversation=SEEN, **kwargs):
    kwargs.setdefault("body", BODIES[name])
    return _request(client, _path(name, conversation), **kwargs)


def _invalid(response) -> None:
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})


def _not_found(response) -> None:
    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


# -- WORKBENCH_ENABLED ---------------------------------------------------------------


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_off_none_of_the_paths_is_there(env):
    with patch.object(settings, "workbench_enabled", False), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    for name in BODIES:
        assert http.post(_path(name)).status_code == 404, name


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_on_the_paths_are_there_on_either_instance(env):
    with patch.object(settings, "workbench_enabled", True), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    # Each refused before the database is touched, so each answers from the route itself.
    for name in BODIES:
        response = _send(http, name, token=None)
        assert (response.status_code, _detail(response)) == (401, "not_authenticated"), name


# -- the common rules ------------------------------------------------------------------


@pytest.mark.parametrize("name", BODIES)
@pytest.mark.parametrize("token", [None, "unknown-token"])
def test_without_a_session_every_endpoint_is_401(client, fake, name, token):
    response = _send(client, name, token=token, csrf="wrong")
    assert (response.status_code, response.json()) == (401, {"detail": "not_authenticated"})
    assert fake.calls == []


@pytest.mark.parametrize("name", BODIES)
def test_with_a_temporary_password_every_endpoint_is_403(client, fake, fake_sessions, name):
    fake_sessions.in_force[TOKEN] = _session(temporary=True)
    response = _send(client, name)
    assert (response.status_code, response.json()) == (403, {"detail": "password_change_required"})
    assert fake.calls == []


@pytest.mark.parametrize("name", BODIES)
@pytest.mark.parametrize("csrf", [None, "", "wrong", auth.csrf_token("another-token"), auth.session_token_hash(TOKEN)])
def test_without_the_right_anti_forgery_header_every_endpoint_is_403(client, fake, name, csrf):
    response = _send(client, name, csrf=csrf)
    assert (response.status_code, response.json()) == (403, {"detail": "csrf_failed"})
    assert fake.calls == []


@pytest.mark.parametrize("name", BODIES)
def test_the_session_failing_to_be_read_is_503(client, fake, fake_sessions, name):
    fake_sessions.unavailable = True
    response = _send(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert fake.calls == []


@pytest.mark.parametrize(
    "name, error",
    [(name, error) for name in DELIVERIES for error in (views.ViewsUnavailable, replies.ReplyUnavailable)]
    + [(name, error) for name in ACTIONS for error in (views.ViewsUnavailable, actions.ActionUnavailable)],
)
def test_a_database_error_is_503_naming_nothing_and_no_operation(client, fake, name, error):
    fake.unavailable = error
    response = _send(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert "MySQL" not in response.text and "Operational" not in response.text
    assert fake.names() == [CALLS[name]]


@pytest.fixture
def unreachable(monkeypatch):
    """No usable database: MYSQL_URL empty, and no engine kept from before."""
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", "")
    yield
    tenancy_db.drop_runtime_engine()


def test_without_a_database_every_endpoint_is_503(client, fake_sessions, unreachable):
    for name in BODIES:
        response = _send(client, name)
        assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"}), name


@pytest.mark.parametrize("name", BODIES)
def test_every_call_runs_once_off_the_event_loop_for_the_viewer(client, fake, fake_sessions, name):
    assert _send(client, name).status_code == 200
    assert fake.names()[0] == CALLS[name] and fake.names().count(CALLS[name]) == 1
    assert not any(fake.on_loop) and not any(fake_sessions.on_loop)
    for called, args in fake.calls:
        if called != "finish":
            assert args["viewer"] == VIEWER
            assert args["now"].tzinfo is None


# -- what is written badly ------------------------------------------------------------------


@pytest.mark.parametrize("name", BODIES)
@pytest.mark.parametrize(
    "written",
    ["0", "-1", "abc", "1.0", "%2B1", "1e3", "%EF%BC%91", "9223372036854775808", "99999999999999999999999"],
)
def test_an_id_in_the_path_that_is_none_is_404(client, fake, name, written):
    _not_found(_send(client, name, conversation=written))
    assert fake.calls == []


@pytest.mark.parametrize("name", WITH_BODY)
@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded", "application/jsonx"])
def test_a_body_that_is_not_json_is_415(client, fake, name, content_type):
    response = _send(client, name, content=b"x" * 70000, content_type=content_type)
    assert (response.status_code, response.json()) == (415, {"detail": "unsupported_media_type"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ["claim", "handback"])
def test_claiming_and_handing_back_read_no_body_and_want_no_media_type(client, fake, name):
    response = _send(client, name, content=b"not json QX7" * 1000, content_type="text/plain")
    assert response.status_code == 200
    assert fake.names()[0] == CALLS[name]


def _bad(name: str, **fields) -> bytes:
    return json.dumps({**BODIES[name], **fields}).encode()


def _without(name: str, field: str) -> bytes:
    return json.dumps({key: value for key, value in BODIES[name].items() if key != field}).encode()


COMMON_BAD = [b"", b"not json QX7", b"[]", b'"QX7"', b"null", b"\xff\xfe{", b"[" * 4000]

BAD_BODIES = {
    "reply": COMMON_BAD + [
        b"{}",
        _without("reply", "text"),
        _without("reply", "key"),
        _bad("reply", text=7),
        _bad("reply", text=None),
        _bad("reply", text=["QX7"]),
        b'{"text": "QX7 \\ud800", "key": "k-1"}',
        b'{"text": "QX7 \\udfff and more", "key": "k-1"}',
        b'{"text": "QX7 \xff", "key": "k-1"}',
        _bad("reply", key=""),
        _bad("reply", key="QX7-key"),
        _bad("reply", key="k-QX7"),
        _bad("reply", key="k" * 65),
        _bad("reply", key="k 1"),
        _bad("reply", key="k.1"),
        _bad("reply", key="k-1\n"),
        _bad("reply", key="kéy"),
        _bad("reply", key=7),
        _bad("reply", key=None),
    ],
    "template": COMMON_BAD + [
        b"{}",
        _without("template", "template_id"),
        _without("template", "params"),
        _without("template", "key"),
        _bad("template", template_id="31"),
        _bad("template", template_id=31.0),
        _bad("template", template_id=True),
        _bad("template", template_id=0),
        _bad("template", template_id=-1),
        _bad("template", template_id=2**63),
        _bad("template", template_id=None),
        _bad("template", params="QX7"),
        _bad("template", params={"1": "QX7"}),
        _bad("template", params=None),
        _bad("template", params=[1]),
        _bad("template", params=[None]),
        _bad("template", params=[["QX7"]]),
        _bad("template", params=["QX7"] * 11),
        b'{"template_id": 31, "params": ["QX7 \\ud800"], "key": "k-1"}',
        _bad("template", key="K-1"),
    ],
    "transfer": COMMON_BAD + [
        b"{}",
        json.dumps({"account_id": 5, "group_id": 6}).encode(),
        json.dumps({"account_id": None, "group_id": None}).encode(),
        json.dumps({"account_id": "5"}).encode(),
        json.dumps({"account_id": True}).encode(),
        json.dumps({"account_id": 0}).encode(),
        json.dumps({"account_id": 1.5}).encode(),
        json.dumps({"account_id": 2**63}).encode(),
        json.dumps({"group_id": False}).encode(),
        json.dumps({"group_id": "QX7"}).encode(),
        json.dumps({"group_id": -6}).encode(),
        json.dumps({"account": 5}).encode(),
    ],
    "assign": COMMON_BAD + [
        b"{}",
        json.dumps({"account_id": "5"}).encode(),
        json.dumps({"account_id": True}).encode(),
        json.dumps({"account_id": 0}).encode(),
        json.dumps({"account_id": 5.0}).encode(),
        json.dumps({"account_id": None}).encode(),
        json.dumps({"group_id": 6}).encode(),
    ],
}


@pytest.mark.parametrize("name, content", [(name, content) for name, bodies in BAD_BODIES.items() for content in bodies])
def test_a_body_written_badly_is_422_and_echoes_nothing(client, fake, name, content):
    response = _send(client, name, content=content)
    _invalid(response)
    assert "QX7" not in response.text and "k-1" not in response.text
    assert fake.calls == []


def test_a_body_too_long_without_a_length_is_422(client, fake):
    chunks = (b" " * 10000 for _ in range(7))
    _invalid(_send(client, "reply", content=chunks))
    assert fake.calls == []


def _filled(name: str, size: int, **fields) -> bytes:
    """`name`'s body, with `fields`, padded to exactly `size` bytes with a field that is ignored."""
    base = json.dumps({**BODIES[name], **fields, "pad": ""}).encode()
    return json.dumps({**BODIES[name], **fields, "pad": "x" * (size - len(base))}).encode()


def test_4096_characters_past_ascii_each_escaped_at_its_longest_are_taken(client, fake):
    text = "\U0001F600" * 4096
    content = json.dumps({"text": text, "key": "k-1"}).encode()
    assert len(content) > 4096 * 12 and len(content) <= workbench_actions.TEXT_BODY_BYTES
    assert _send(client, "reply", content=content).status_code == 200
    assert fake.args("reply_text")["text"] == text


@pytest.mark.parametrize("name", DELIVERIES)
def test_a_reply_or_template_body_of_64_kib_is_taken_and_one_byte_more_is_not(client, fake, name):
    assert _send(client, name, content=_filled(name, 65536)).status_code == 200
    _invalid(_send(client, name, content=_filled(name, 65537)))
    assert fake.names().count(CALLS[name]) == 1


@pytest.mark.parametrize("name", ["transfer", "assign"])
def test_the_other_bodies_stay_at_4096_bytes(client, fake, name):
    assert _send(client, name, content=_filled(name, 4096)).status_code == 200
    _invalid(_send(client, name, content=_filled(name, 4097)))
    assert fake.names().count(CALLS[name]) == 1


def test_the_logins_limit_is_unchanged(client, fake, fake_sessions):
    response = _no_store(client.post(f"{API}/session", content=_padded(4097), headers={"Content-Type": JSON}))
    _invalid(response)
    assert fake_sessions.calls == []


def test_a_reply_without_the_anti_forgery_header_is_403_before_its_body(client, fake):
    response = _send(client, "reply", csrf="wrong", content=b"x", content_type="text/plain")
    assert (response.status_code, _detail(response)) == (403, "csrf_failed")


# -- the answers --------------------------------------------------------------------------


def test_a_reply_passes_the_text_as_given_and_answers_its_status(client, fake):
    body = {"text": "  Your order ships tomorrow.\n", "key": "a-key_0", "other": "ignored"}
    response = _send(client, "reply", body=body)
    assert response.status_code == 200
    assert response.json() == {"status": "sent", "reply_id": REPLY_ID, "claimed": True, "summary": SUMMARY_JSON}
    args = fake.args("reply_text")
    assert (args["conversation_id"], args["key"], args["text"]) == (SEEN, "a-key_0", "  Your order ships tomorrow.\n")


def test_a_template_passes_its_id_parameters_and_key(client, fake):
    response = _send(client, "template", body={"template_id": 31, "params": ["  Aminah ", "4471"], "key": "k-1"})
    assert response.status_code == 200
    assert response.json() == {"status": "sent", "reply_id": REPLY_ID, "claimed": True, "summary": SUMMARY_JSON}
    args = fake.args("send_template")
    assert (args["template_id"], list(args["params"]), args["key"]) == (31, ["  Aminah ", "4471"], "k-1")


def test_a_template_of_no_parameters_and_of_ten(client, fake):
    assert _send(client, "template", body={"template_id": 31, "params": [], "key": "k-1"}).status_code == 200
    assert _send(client, "template", body={"template_id": 31, "params": ["p"] * 10, "key": "k-2"}).status_code == 200


@pytest.mark.parametrize("name", DELIVERIES)
@pytest.mark.parametrize("status", sending.STATUSES)
def test_sent_failed_and_unknown_are_all_200_and_an_operation(client, fake, name, status):
    fake.delivery = sending.Delivery(SEEN, status=status, outbound_id=REPLY_ID, claimed=False, summary=SUMMARY)
    response = _send(client, name)
    assert (response.status_code, response.json()["status"]) == (200, status)
    assert fake.names() == [CALLS[name], "touch"]


def test_the_same_key_sent_before_is_sent_and_an_operation(client, fake):
    fake.delivery = sending.Delivery(SEEN, status="sent", outbound_id=REPLY_ID, sent_before=True, summary=SUMMARY)
    response = _send(client, "reply")
    assert response.json() == {"status": "sent", "reply_id": REPLY_ID, "claimed": False, "summary": SUMMARY_JSON}
    assert fake.names() == ["reply_text", "touch"]


def test_a_summary_not_read_is_null(client, fake):
    fake.delivery = sending.Delivery(SEEN, status="unknown", outbound_id=REPLY_ID)
    assert _send(client, "reply").json()["summary"] is None
    fake.action = actions.Action(SEEN)
    assert _send(client, "claim").json() == {"summary": None}


@pytest.mark.parametrize("name", ACTIONS)
def test_an_action_done_answers_the_summary(client, fake, name):
    response = _send(client, name)
    assert (response.status_code, response.json()) == (200, {"summary": SUMMARY_JSON})


@pytest.mark.parametrize(
    "body, called, args",
    [
        ({"account_id": 5}, "transfer", {"target_id": 5}),
        ({"account_id": 5, "group_id": None}, "transfer", {"target_id": 5}),
        ({"group_id": 6}, "transfer_to_group", {"group_id": 6}),
        ({"account_id": None, "group_id": 6}, "transfer_to_group", {"group_id": 6}),
        ({"account_id": 2**63 - 1}, "transfer", {"target_id": 2**63 - 1}),
    ],
)
def test_a_transfer_to_a_colleague_or_to_a_group(client, fake, body, called, args):
    assert _send(client, "transfer", body=body).status_code == 200
    given = fake.args(called)
    assert {key: given[key] for key in args} == args
    assert given["conversation_id"] == SEEN


def test_an_assignment_passes_the_colleague(client, fake):
    assert _send(client, "assign", body={"account_id": 9}).status_code == 200
    assert fake.args("assign")["target_id"] == 9


# -- what is not done -------------------------------------------------------------------------


def test_every_reason_the_rules_give_has_its_status():
    given = (
        set(operations.REASONS)
        | set(rounds.REASONS)
        | set(replies.REASONS)
        | set(outgoing.REASONS)
        | {sending.TEXT_EMPTY, sending.TEXT_TOO_LONG, sending.CONVERSATION_NOT_FOUND, actions.CONVERSATION_NOT_FOUND}
    )
    assert given <= set(workbench_actions.STATUSES)
    assert set(workbench_actions.STATUSES) == set(ANSWERED)
    for reason, status in workbench_actions.STATUSES.items():
        assert status == ANSWERED[reason][0], reason


def _refused_answer(response, reason: str) -> None:
    status, detail = ANSWERED[reason]
    if reason == "conversation_not_found":
        assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    else:
        assert (response.status_code, response.json()) == (status, {"detail": detail, "summary": SUMMARY_JSON})


@pytest.mark.parametrize("reason", ANSWERED)
@pytest.mark.parametrize("name", DELIVERIES)
def test_each_reason_a_reply_is_refused_for_is_answered_and_no_operation(client, fake, name, reason):
    summary = None if reason == "conversation_not_found" else SUMMARY
    fake.delivery = sending.Delivery(SEEN, refused=reason, summary=summary)
    _refused_answer(_send(client, name), reason)
    assert fake.names() == [CALLS[name]]


@pytest.mark.parametrize("reason", ANSWERED)
@pytest.mark.parametrize("name", ACTIONS)
def test_each_reason_an_action_is_refused_for_is_answered_and_no_operation(client, fake, name, reason):
    summary = None if reason == "conversation_not_found" else SUMMARY
    fake.action = actions.Action(SEEN, refused=reason, summary=summary)
    _refused_answer(_send(client, name), reason)
    assert fake.names() == [CALLS[name]]


@pytest.mark.parametrize("name", ["reply", "claim"])
def test_a_reason_not_in_the_table_is_409_as_given(client, fake, name):
    fake.delivery = sending.Delivery(SEEN, refused="some_new_reason", summary=SUMMARY)
    fake.action = actions.Action(SEEN, refused="some_new_reason", summary=SUMMARY)
    response = _send(client, name)
    assert (response.status_code, response.json()) == (409, {"detail": "some_new_reason", "summary": SUMMARY_JSON})


def test_a_409_says_who_has_it_now(client, fake):
    fake.delivery = sending.Delivery(SEEN, refused="not_holder", summary=SUMMARY)
    assert _send(client, "reply").json()["summary"]["assignee"] == {"id": 2, "name": "alice"}


@pytest.mark.parametrize("name", BODIES)
def test_a_conversation_not_seen_is_404_alone_and_no_operation(client, fake, name):
    _not_found(_send(client, name, conversation=UNSEEN))
    assert fake.names() == [CALLS[name]]
    assert fake.args(CALLS[name])["conversation_id"] == UNSEEN


@pytest.mark.parametrize("conversation", [SEEN, UNSEEN])
@pytest.mark.parametrize("body", [{"account_id": 5}, None])
def test_an_agent_assigning_is_403_before_the_conversation_or_the_body_is_looked_at(
    client, fake, fake_sessions, conversation, body
):
    fake_sessions.in_force[TOKEN] = _agent_session()
    response = _send(client, "assign", conversation=conversation, body=body)
    assert (response.status_code, response.json()) == (403, {"detail": "supervisor_only", "summary": None})
    assert fake.calls == []


@pytest.mark.parametrize("name", [name for name in BODIES if name != "assign"])
def test_an_agent_may_call_the_others(client, fake, fake_sessions, name):
    fake_sessions.in_force[TOKEN] = _agent_session()
    assert _send(client, name).status_code == 200


# -- after the answer, and what counts as an operation ---------------------------------------------


@pytest.mark.parametrize("name", BODIES)
def test_each_is_an_operation_once_done(client, fake, name):
    assert _send(client, name).status_code == 200
    assert fake.names()[:2] == [CALLS[name], "touch"]
    assert fake.args("touch")["viewer"] == VIEWER


@pytest.mark.parametrize("name", ACTIONS)
def test_an_action_done_is_finished_after_the_answer_off_the_event_loop(app, fake, name):
    async def noting_the_answer(scope, receive, send):
        async def sent(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                fake.calls.append(("answered", {}))

        await app(scope, receive, sent)

    assert _send(TestClient(noting_the_answer, base_url=BASE_URL), name).status_code == 200
    assert fake.names() == [CALLS[name], "touch", "answered", "finish"]
    assert fake.args("finish")["action"] is fake.action
    assert not any(fake.on_loop)


@pytest.mark.parametrize("name", ACTIONS)
def test_an_action_refused_is_not_finished(client, fake, name):
    fake.action = actions.Action(SEEN, refused="not_holder", summary=SUMMARY)
    assert _send(client, name).status_code == 409
    assert "finish" not in fake.names()


@pytest.mark.parametrize("name", DELIVERIES)
def test_a_reply_has_nothing_to_finish(client, fake, name):
    assert _send(client, name).status_code == 200
    assert "finish" not in fake.names()


def test_telling_the_customer_failing_after_the_answer_changes_nothing_in_it(client, fake, monkeypatch, caplog):
    monkeypatch.setattr(actions, "finish", FINISH)
    told = Mock(side_effect=RuntimeError("Meta is down"))
    monkeypatch.setattr(telling, "tell", told)
    reminded = Mock(side_effect=RuntimeError("Meta is down"))
    monkeypatch.setattr(actions.followup, "remind", reminded)
    later = actions._Later(engine=None, channel_id=4, customer_ref="60123000111", line=telling.ASSIGNED, claims=("x",))
    fake.action = actions.Action(SEEN, summary=SUMMARY, tell=operations.TELL_ASSIGNED, later=later)

    response = _send(client, "claim")

    assert (response.status_code, response.json()) == (200, {"summary": SUMMARY_JSON})
    told.assert_called_once_with(4, "60123000111", telling.ASSIGNED)
    reminded.assert_called_once()
    assert "60123000111" not in caplog.text


# -- against a database --------------------------------------------------------------------


SLUG = "first-example"
PASSWORD = "correct horse battery"
OLD = datetime(2026, 1, 1, 0, 0, 0)
MESSAGE_ID = "wamid.actions-api-1"


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads and writes."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@dataclasses.dataclass(frozen=True)
class World:
    url: str
    tenant: int
    assigning: int
    plain: int
    sales: int
    jia: int
    yi: int
    boss: int
    other_conversation: int
    other_account: int
    other_group: int


def _resolved(channel: int, pnid: str, tenant: int, assigning: bool) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=channel,
        phone_number_id=pnid,
        status="active",
        tenant_id=tenant,
        tenant_slug=SLUG,
        tenant_status="active",
        app_id="1000000001",
        business_token="token-for-tests",
        app_secret="secret-for-tests",
        handover="workbench",
        coexistence=False,
        assignment_enabled=assigning,
    )


@pytest.fixture
def world(database, digest) -> World:
    """A tenant with a channel that assigns and one that does not, 甲 and 乙 in sales and a supervisor; another tenant."""
    url = database
    app = _insert(url, "meta_app", meta_app_row())
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="workbench"))
    assigning = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1, status="active"))
    plain = _insert(url, "channel", channel_row(tenant, app, "222", assignment_enabled=0, status="active"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", password_hash=digest))
    yi = _insert(url, "workbench_account", account_row(tenant, "yiyi", password_hash=digest))
    boss = _insert(url, "workbench_account", account_row(tenant, "boss", password_hash=digest, role="supervisor"))
    for account in (jia, yi):
        _insert(url, "agent_group_member", member_row(sales, account))

    other = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other, app, "777", assignment_enabled=1, status="active"))
    other_group = _insert(url, "agent_group", group_row(other, "Sales"))
    _insert(url, "assignment_settings", settings_row(other, default_group_id=other_group))
    other_account = _insert(url, "workbench_account", account_row(other, "jia", password_hash=digest))
    recent = datetime.now() - timedelta(hours=1)
    other_conversation = _insert(
        url,
        "customer_conversation",
        conversation_row(other, other_channel, "60100000009", updated_at=recent, last_customer_message_at=recent),
    )
    return World(url, tenant, assigning, plain, sales, jia, yi, boss, other_conversation, other_account, other_group)


def _meta_answer(*args, **kwargs) -> httpx.Response:
    content = {"messaging_product": "whatsapp", "messages": [{"id": MESSAGE_ID}]}
    return httpx.Response(200, json=content, request=httpx.Request("POST", args[0] if args else "https://graph.example"))


@pytest.fixture
def meta(world):
    """The channels as they would be read, and Meta, stood in for: every message it was given."""
    found = {
        world.assigning: _resolved(world.assigning, "111", world.tenant, True),
        world.plain: _resolved(world.plain, "222", world.tenant, False),
    }
    with patch.object(resolve, "channel_by_id", Mock(side_effect=found.get)), \
            patch.object(whatsapp.httpx, "post", Mock(side_effect=_meta_answer)) as post:
        yield post


_refs = iter(range(60600000001, 60699999999))


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _conversation(world: World, channel: int, **values) -> int:
    recent = _now() - timedelta(hours=1)
    row = conversation_row(
        world.tenant, channel, str(next(_refs)), updated_at=recent, last_customer_message_at=recent, **values
    )
    return _insert(world.url, "customer_conversation", row)


def _queued(world: World) -> int:
    """The customer asked for a person an hour ago and waits in the sales queue: no one's."""
    began = _now() - timedelta(hours=1)
    return _conversation(
        world,
        world.assigning,
        state="requested",
        via="customer",
        since=began,
        expires_at=began + timedelta(hours=24),
        round_no=1,
        round_origin="customer",
        group_id=world.sales,
        queued_at=began,
    )


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _idle_due_at(world: World, account: int):
    [row] = _rows(world.url, "SELECT idle_due_at FROM workbench_account WHERE id = %s", (account,))
    return row["idle_due_at"]


def _logged_in(client, username: str) -> str:
    client.cookies.clear()
    response = client.post(
        f"{API}/session",
        content=json.dumps({"tenant": SLUG, "username": username, "password": PASSWORD}),
        headers={"Content-Type": JSON},
    )
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    return cookie[len(f"{COOKIE}="):].split(";", 1)[0]


@pytest.mark.integration
def test_two_colleagues_replying_at_once_send_one_and_the_other_is_told_who_has_it(world, meta, app):
    """Example 6: two colleagues reply to the same conversation no one has, at the same moment."""
    conversation = _queued(world)
    clients = {account: TestClient(app, base_url=BASE_URL) for account in (world.jia, world.yi)}
    tokens = {world.jia: _logged_in(clients[world.jia], "jia"), world.yi: _logged_in(clients[world.yi], "yiyi")}
    _execute(world.url, "UPDATE workbench_account SET idle_due_at = %s WHERE tenant_id = %s", (OLD, world.tenant))
    together = threading.Barrier(2)
    answers = {}

    def reply(account: int, key: str) -> None:
        together.wait(10)
        answers[account] = _request(
            clients[account], _path("reply", conversation), token=tokens[account],
            body={"text": f"Hello from {account}.", "key": key},
        )

    threads = [threading.Thread(target=reply, args=(world.jia, "jia-1")), threading.Thread(target=reply, args=(world.yi, "yi-1"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(answer.status_code for answer in answers.values()) == [200, 409]
    [winner] = [account for account, answer in answers.items() if answer.status_code == 200]
    [loser] = [account for account, answer in answers.items() if answer.status_code == 409]
    sent = answers[winner].json()
    assert (sent["status"], sent["claimed"], sent["summary"]["assignee"]["id"]) == ("sent", True, winner)
    refused = answers[loser].json()
    assert refused["detail"] == "not_holder"
    assert refused["summary"]["assignee"]["id"] == winner
    assert meta.call_count == 1
    assert meta.call_args.kwargs["json"]["text"]["body"] == f"Hello from {winner}."
    [kept] = _rows(world.url, "SELECT account_id, status FROM agent_outbound WHERE customer_conversation_id = %s",
                   (conversation,))
    assert (kept["account_id"], kept["status"]) == (winner, "sent")
    assert _idle_due_at(world, winner) > OLD
    assert _idle_due_at(world, loser) == OLD

    # The same key again: answered as sent, not sent again; still an operation.
    _execute(world.url, "UPDATE workbench_account SET idle_due_at = %s WHERE id = %s", (OLD, winner))
    key = "jia-1" if winner == world.jia else "yi-1"
    again = _request(
        clients[winner], _path("reply", conversation), token=tokens[winner],
        body={"text": f"Hello from {winner}.", "key": key},
    )
    assert again.status_code == 200
    assert (again.json()["status"], again.json()["reply_id"], again.json()["claimed"]) == ("sent", sent["reply_id"], False)
    assert meta.call_count == 1
    assert _idle_due_at(world, winner) > OLD


@pytest.mark.integration
def test_another_tenants_ids_are_not_found_and_only_a_supervisor_assigns(world, meta, client):
    jia = _logged_in(client, "jia")
    boss = _logged_in(client, "boss")
    mine = _conversation(world, world.assigning)

    for name in BODIES:
        if name != "assign":
            _not_found(_send(client, name, conversation=world.other_conversation, token=jia))
        _not_found(_send(client, name, conversation=world.other_conversation, token=boss))
    assert meta.call_count == 0

    claimed = _send(client, "claim", conversation=mine, token=jia)
    assert claimed.status_code == 200
    assert claimed.json()["summary"]["assignee"]["id"] == world.jia

    to_colleague = _send(client, "transfer", conversation=mine, token=jia, body={"account_id": world.other_account})
    assert to_colleague.status_code == 404
    assert (to_colleague.json()["detail"], to_colleague.json()["summary"]["assignee"]["id"]) == (
        "target_not_found", world.jia
    )
    to_group = _send(client, "transfer", conversation=mine, token=jia, body={"group_id": world.other_group})
    assert to_group.status_code == 404
    assert (to_group.json()["detail"], to_group.json()["summary"]["assignee"]["id"]) == ("group_not_found", world.jia)
    assigned = _send(client, "assign", conversation=mine, token=boss, body={"account_id": world.other_account})
    assert (assigned.status_code, assigned.json()["detail"]) == (404, "target_not_found")

    for conversation in (mine, world.other_conversation):
        refused = _send(client, "assign", conversation=conversation, token=jia, body={"account_id": world.yi})
        assert (refused.status_code, refused.json()) == (403, {"detail": "supervisor_only", "summary": None})

    [row] = _rows(world.url, "SELECT assignee_id, group_id FROM customer_conversation WHERE id = %s", (mine,))
    assert row["assignee_id"] == world.jia
    [other] = _rows(world.url, "SELECT state, assignee_id FROM customer_conversation WHERE id = %s",
                    (world.other_conversation,))
    assert (other["state"], other["assignee_id"]) == ("ai", None)

    assigned = _send(client, "assign", conversation=mine, token=boss, body={"account_id": world.yi})
    assert (assigned.status_code, assigned.json()["summary"]["assignee"]["id"]) == (200, world.yi)


@pytest.mark.integration
def test_on_a_channel_that_does_not_assign_replying_claiming_and_handing_back_work(world, meta, client):
    jia = _logged_in(client, "jia")
    boss = _logged_in(client, "boss")
    conversation = _conversation(world, world.plain)

    claimed = _send(client, "claim", conversation=conversation, token=jia)
    assert claimed.status_code == 200
    assert (claimed.json()["summary"]["state"], claimed.json()["summary"]["assignee"]) == ("human", None)

    replied = _send(client, "reply", conversation=conversation, token=jia, body={"text": "Hello.", "key": "k-1"})
    assert (replied.status_code, replied.json()["status"]) == (200, "sent")
    assert meta.call_count == 1

    transferred = _send(client, "transfer", conversation=conversation, token=jia, body={"account_id": world.yi})
    assert (transferred.status_code, transferred.json()["detail"]) == (409, "not_assigning")
    to_group = _send(client, "transfer", conversation=conversation, token=jia, body={"group_id": world.sales})
    assert (to_group.status_code, to_group.json()["detail"]) == (409, "not_assigning")
    assigned = _send(client, "assign", conversation=conversation, token=boss, body={"account_id": world.yi})
    assert (assigned.status_code, assigned.json()["detail"]) == (409, "not_assigning")
    assert assigned.json()["summary"]["state"] == "human"

    handed_back = _send(client, "handback", conversation=conversation, token=jia)
    assert (handed_back.status_code, handed_back.json()["summary"]["state"]) == (200, "ai")
    again = _send(client, "handback", conversation=conversation, token=jia)
    assert (again.status_code, again.json()["detail"]) == (409, "no_round")
