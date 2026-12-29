"""The workbench's read endpoints, presence and notices (CHAT-TASK-078).

DESIGN_WORKBENCH.md 0.5 section 8, D-32 and the end of 7.3. The unit tests put
stand-ins for app.workbench.sessions, views and desk behind the endpoints, so
what is checked is the order of the checks, the parameters as passed on, the
answers and what counts as an operation; the tests marked `integration` log in
and use the endpoints against an empty database migrated to head, with two
tenants on the workbench written straight in. Numbers and names are plainly
examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import json
import re
import threading
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import quote

import pymysql
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import instance
from app.config import settings
from app.main import create_app
from app.routers import workbench_desk
from app.tenancy import db as tenancy_db
from app.workbench import assignment, auth, desk, sessions, views
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    notice_row,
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
    _session,
)

API = "/api/workbench"
CHANGES_PATH = f"{API}/changes"
LIST_PATH = f"{API}/conversations"
TEAM_PATH = f"{API}/team"
NOTICES_PATH = f"{API}/notices"
PRESENCE_PATH = f"{API}/presence"

# The conversation and the notice the viewer sees; any other id is not there.
SEEN = 7
OWN_NOTICE = 9
GOOD_CURSOR = "a-marker-the-list-gave"
MOMENT = datetime(2026, 12, 15, 10, 0, 0, 123000)
SINCE = "2026-12-15T10:00:00.123+08:00"
# _session()'s account, tenant and role.
VIEWER = views.Viewer(3, 2, "supervisor")


def _iso(at: datetime) -> str:
    return at.astimezone().isoformat(timespec="milliseconds")


SUMMARY = views.Summary(
    id=SEEN,
    channel_id=4,
    customer_ref="60123000111",
    state="human",
    via="customer",
    since=MOMENT,
    hold=False,
    last_message_at=MOMENT,
    updated_at=MOMENT,
    assignee=views.Named(2, "alice"),
    assigned_at=MOMENT,
    group=views.Named(5, "Sales"),
    waiting_for_group=False,
    queued_at=None,
    reply_due_at=None,
    phone_touched=False,
    assigning=True,
)
SUMMARY_JSON = {
    "id": SEEN,
    "channel_id": 4,
    "customer_ref": "60123000111",
    "state": "human",
    "via": "customer",
    "since": _iso(MOMENT),
    "hold": False,
    "last_message_at": _iso(MOMENT),
    "updated_at": _iso(MOMENT),
    "assignee": {"id": 2, "name": "alice"},
    "assigned_at": _iso(MOMENT),
    "group": {"id": 5, "name": "Sales"},
    "waiting_for_group": False,
    "queued_at": None,
    "reply_due_at": None,
    "phone_touched": False,
    "assigning": True,
}
CHANGES = desk.Changes(
    read_at=MOMENT,
    conversations=(SUMMARY,),
    too_many=False,
    colleagues=(desk.Colleague(2, "alice", "online", 1),),
    unread_notices=3,
    marked_seen=True,
)
LIST = views.ConversationList(
    read_at=MOMENT,
    conversations=(SUMMARY,),
    next_page="next-marker",
    channels=(views.ChannelChoice(4, "60111000111", True),),
    groups=(views.Named(5, "Sales"),),
)
DETAIL = views.ConversationDetail(
    summary=SUMMARY,
    messages=(
        views.Message(11, "user", "Is my order ready?", "whatsapp", MOMENT, None),
        views.Message(12, "assistant", "It is.", "workbench", MOMENT, views.Named(2, "alice")),
    ),
    has_older=True,
    events=(
        views.Event(
            id=21,
            round_no=1,
            kind="assigned",
            from_account=None,
            to_account=views.Named(2, "alice"),
            from_group=None,
            to_group=views.Named(5, "Sales"),
            actor_kind="system",
            actor_account=None,
            reason="rotation",
            category=None,
            created_at=MOMENT,
        ),
    ),
    window_closes_at=MOMENT + timedelta(hours=24),
    unsent=(views.UnsentReply(5, "key-1", "One moment please.", "failed", MOMENT),),
)
OLDER = views.ConversationDetail(
    summary=SUMMARY, messages=(), has_older=False, events=None, window_closes_at=None, unsent=None
)
TEMPLATES = (views.Template(31, "follow_up", "en", "Hello {{1}}", 1),)
TEAM = (desk.Member(2, "alice", "supervisor", False, "online", 1, (views.Named(5, "Sales"),)),)
NOTICES = desk.NoticePage(
    notices=(desk.Notice(OWN_NOTICE, "assigned", SEEN, views.Named(5, "Sales"), views.Named(4, "bob"), MOMENT, None),),
    next_before=None,
)


class FakeDesk:
    """views' and desk's functions the endpoints call, in memory: every call, and what each answers.

    `unavailable` makes every one but `touch` raise DeskUnavailable, as the
    real ones do when the database fails; `touch` never raises. `refused`
    makes going online or away refused.
    """

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.on_loop: list[bool] = []
        self.lock = threading.Lock()
        self.unavailable = False
        self.changes_result = CHANGES
        self.refused: str | None = None

    def _enter(self, name: str, **args) -> None:
        with self.lock:
            self.calls.append((name, args))
            self.on_loop.append(_on_event_loop())
        if self.unavailable and name != "touch":
            raise desk.DeskUnavailable(f"cannot {name} (OperationalError, MySQL error 2003)")

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args(self, name: str) -> dict:
        [found] = [args for called, args in self.calls if called == name]
        return found

    def changes(self, viewer, *, since, now, held=()):
        self._enter("changes", viewer=viewer, since=since, now=now, held=held)
        return self.changes_result

    def conversations(self, viewer, *, now, show="all", group_id=None, channel_id=None, page=None):
        self._enter("conversations", viewer=viewer, now=now, show=show, group_id=group_id, channel_id=channel_id, page=page)
        if page not in (None, GOOD_CURSOR):
            raise ValueError("the page marker is not one the list gave")
        return LIST

    def conversation(self, viewer, conversation_id, *, now, before=None):
        self._enter("conversation", viewer=viewer, conversation_id=conversation_id, now=now, before=before)
        if conversation_id != SEEN:
            return None
        return DETAIL if before is None else OLDER

    def templates(self, viewer, conversation_id, *, now):
        self._enter("templates", viewer=viewer, conversation_id=conversation_id, now=now)
        return TEMPLATES if conversation_id == SEEN else None

    def team(self, viewer, *, now):
        self._enter("team", viewer=viewer, now=now)
        return TEAM

    def notices(self, viewer, *, now, before=None):
        self._enter("notices", viewer=viewer, now=now, before=before)
        return NOTICES

    def mark_notice_read(self, viewer, notice_id, *, now):
        self._enter("mark_notice_read", viewer=viewer, notice_id=notice_id, now=now)
        return MOMENT if notice_id == OWN_NOTICE else None

    def _presence(self, name, viewer, now, was, presence, openings=None):
        self._enter(name, viewer=viewer, now=now)
        if self.refused is not None:
            return desk.PresenceChange(viewer.account_id, refused=self.refused, was=was, presence=was)
        return desk.PresenceChange(viewer.account_id, was=was, presence=presence, openings=openings)

    def go_online(self, viewer, *, now):
        return self._presence(
            "go_online", viewer, now, "away", "online", (assignment.Selection(SEEN, "assigned", 2, "rotation"),)
        )

    def go_away(self, viewer, *, now):
        return self._presence("go_away", viewer, now, "online", "away")

    def touch(self, viewer, *, now):
        self._enter("touch", viewer=viewer, now=now)
        return True


@pytest.fixture
def fake_sessions(monkeypatch):
    """sessions in memory, with TOKEN a session of a password of its own."""
    stand_in = FakeSessions()
    for name in ("login", "current_session", "logout", "change_password"):
        monkeypatch.setattr(sessions, name, getattr(stand_in, name))
    stand_in.in_force[TOKEN] = _session()
    return stand_in


@pytest.fixture
def fake(monkeypatch, fake_sessions):
    stand_in = FakeDesk()
    for name in ("conversations", "conversation", "templates"):
        monkeypatch.setattr(views, name, getattr(stand_in, name))
    for name in ("changes", "team", "notices", "mark_notice_read", "go_online", "go_away", "touch"):
        monkeypatch.setattr(desk, name, getattr(stand_in, name))
    return stand_in


@pytest.fixture
def app():
    with patch.object(settings, "workbench_enabled", True):
        return create_app()


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE_URL)


def _request(client, method, path, *, token=TOKEN, csrf=None, params=None, body=None, content=None,
             content_type=JSON):
    """A request as the workbench's page makes one; every answer is checked to carry no-store."""
    headers = {}
    if token is not None:
        headers["Cookie"] = f"{COOKIE}={token}"
    if csrf is not None:
        headers["X-CSRF-Token"] = csrf
    if body is not None or content is not None:
        if content_type is not None:
            headers["Content-Type"] = content_type
        if content is None:
            content = json.dumps(body)
    client.cookies.clear()
    return _no_store(client.request(method, path, params=params, headers=headers, content=content))


# Each endpoint, as a request that succeeds: method, path, query, body.
ENDPOINTS = {
    "changes": ("GET", CHANGES_PATH, {"since": SINCE}, None),
    "list": ("GET", LIST_PATH, None, None),
    "detail": ("GET", f"{LIST_PATH}/{SEEN}", None, None),
    "templates": ("GET", f"{LIST_PATH}/{SEEN}/templates", None, None),
    "team": ("GET", TEAM_PATH, None, None),
    "notices": ("GET", NOTICES_PATH, None, None),
    "read": ("POST", f"{NOTICES_PATH}/{OWN_NOTICE}/read", None, None),
    "presence": ("PUT", PRESENCE_PATH, None, {"presence": "online"}),
}
WRITES = ("read", "presence")


def _send(client, name, *, token=TOKEN, csrf="right"):
    method, path, params, body = ENDPOINTS[name]
    if csrf == "right":
        csrf = auth.csrf_token(token) if token else None
    return _request(client, method, path, token=token, csrf=csrf, params=params, body=body)


def _invalid(response) -> None:
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})


def _not_found(response) -> None:
    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


def _fields(cls) -> set[str]:
    return {field.name for field in dataclasses.fields(cls)}


# -- WORKBENCH_ENABLED ---------------------------------------------------------------


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_off_none_of_the_paths_is_there(env):
    with patch.object(settings, "workbench_enabled", False), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    for name, (method, path, params, _) in ENDPOINTS.items():
        assert http.request(method, path, params=params).status_code == 404, name


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_on_the_paths_are_there_on_either_instance(env):
    with patch.object(settings, "workbench_enabled", True), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    # Each refused before the database is touched, so each answers from the route itself.
    for name in ENDPOINTS:
        response = _send(http, name, token=None)
        assert (response.status_code, _detail(response)) == (401, "not_authenticated"), name


# -- the common rules ------------------------------------------------------------------


@pytest.mark.parametrize("name", ENDPOINTS)
@pytest.mark.parametrize("token", [None, "unknown-token"])
def test_without_a_session_every_endpoint_is_401(client, fake, name, token):
    response = _send(client, name, token=token, csrf="wrong")
    assert (response.status_code, _detail(response)) == (401, "not_authenticated")
    assert fake.calls == []


@pytest.mark.parametrize("name", ENDPOINTS)
def test_with_a_temporary_password_every_endpoint_is_403(client, fake, fake_sessions, name):
    fake_sessions.in_force[TOKEN] = _session(temporary=True)
    response = _send(client, name)
    assert (response.status_code, response.json()) == (403, {"detail": "password_change_required"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ENDPOINTS)
def test_the_session_failing_to_be_read_is_503(client, fake, fake_sessions, name):
    fake_sessions.unavailable = True
    response = _send(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ENDPOINTS)
def test_a_database_error_is_503_naming_nothing_and_no_operation(client, fake, name):
    fake.unavailable = True
    response = _send(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert "MySQL" not in response.text and "Operational" not in response.text
    assert len(fake.calls) == 1 and "touch" not in fake.names()


@pytest.fixture
def unreachable(monkeypatch):
    """No usable database: MYSQL_URL empty, and no engine kept from before."""
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", "")
    yield
    tenancy_db.drop_runtime_engine()


def test_without_a_database_every_endpoint_is_503(client, unreachable):
    for name in ENDPOINTS:
        response = _send(client, name)
        assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"}), name


@pytest.mark.parametrize("name", WRITES)
@pytest.mark.parametrize("csrf", [None, "", "wrong", auth.csrf_token("another-token"), auth.session_token_hash(TOKEN)])
def test_a_change_without_the_right_anti_forgery_header_is_403(client, fake, name, csrf):
    response = _send(client, name, csrf=csrf)
    assert (response.status_code, response.json()) == (403, {"detail": "csrf_failed"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ENDPOINTS)
def test_every_read_and_write_runs_off_the_event_loop_for_the_viewer(client, fake, fake_sessions, name):
    assert _send(client, name).status_code in (200, 204)
    assert fake.calls and not any(fake.on_loop) and not any(fake_sessions.on_loop)
    for _, args in fake.calls:
        assert args["viewer"] == VIEWER
        assert args["now"].tzinfo is None


@pytest.mark.parametrize("name", ENDPOINTS)
def test_no_answer_but_the_sessions_gives_the_accounts_crm_user(client, fake, fake_sessions, name):
    # The account's own CRM user is for the session's answers alone (CHAT-TASK-126).
    crm_user = "0b6a3f7e-2c1d-4e5f-8a9b-1c2d3e4f5a6b"
    fake_sessions.in_force[TOKEN] = _session(crm_user_ref=crm_user)
    response = _send(client, name)
    assert response.status_code in (200, 204)
    assert crm_user not in response.text and "crm_user_ref" not in response.text


# -- the answers ------------------------------------------------------------------------


def test_a_summary_gives_every_field_by_its_name():
    assert set(SUMMARY_JSON) == _fields(views.Summary)
    assert workbench_desk.as_json(SUMMARY) == SUMMARY_JSON


def test_the_changes(client, fake):
    response = _send(client, "changes")
    assert response.status_code == 200
    assert response.json() == {
        "read_at": _iso(MOMENT),
        "conversations": [SUMMARY_JSON],
        "too_many": False,
        "colleagues": [{"id": 2, "username": "alice", "presence": "online", "in_hand": 1}],
        "unread_notices": 3,
        "marked_seen": True,
        "gone": [],
    }
    assert set(response.json()) == _fields(desk.Changes)
    assert fake.args("changes")["held"] == ()


def test_too_many_changes_give_an_empty_list_and_the_rest(client, fake):
    fake.changes_result = dataclasses.replace(CHANGES, conversations=(), too_many=True, gone=(8, 12))
    answer = _send(client, "changes").json()
    assert (answer["too_many"], answer["conversations"]) == (True, [])
    assert answer["colleagues"] and answer["unread_notices"] == 3 and answer["read_at"] == _iso(MOMENT)
    assert answer["gone"] == [8, 12]


# -- held and gone (DESIGN_CRM_LINK.md 6.3) -----------------------------------------------------


def _changes_with(client, held) -> object:
    return _request(client, "GET", CHANGES_PATH, params={"since": SINCE, "held": held})


@pytest.mark.parametrize(
    "held, passed",
    [
        ("", ()),
        ("7", (7,)),
        ("12,7,12", (12, 7, 12)),
        ("007", (7,)),
        (str(2**63 - 1), (2**63 - 1,)),
        (",".join(["7"] * 200), (7,) * 200),
        (",".join(str(index) for index in range(1, 201)), tuple(range(1, 201))),
    ],
    ids=["empty", "one", "duplicates-kept", "leading-zeros", "largest", "200-the-same", "200"],
)
def test_held_is_passed_on_as_given(client, fake, held, passed):
    assert _changes_with(client, held).status_code == 200
    assert fake.args("changes")["held"] == passed


def test_gone_is_answered_as_desk_gives_it(client, fake):
    fake.changes_result = dataclasses.replace(CHANGES, gone=(7, 9))
    answer = _changes_with(client, "9,7,30").json()
    assert answer["gone"] == [7, 9]
    assert answer["conversations"] == [SUMMARY_JSON]


@pytest.mark.parametrize(
    "held",
    [
        ",",
        "7,",
        ",7",
        "7,,8",
        "0",
        "-7",
        "7.0",
        "7 ",
        " 7",
        "+7",
        "1e3",
        "seven-QX7",
        "７",
        str(2**63),
        "9" * 40,
        "7;8",
        ",".join(["7"] * 201),
        ",".join(str(index) for index in range(1, 202)),
        ["7", "8"],
        ["", ""],
    ],
    ids=lambda value: value if isinstance(value, str) and len(value) < 24 else None,
)
def test_held_written_badly_too_many_or_twice_is_422_and_reads_nothing(client, fake, held):
    response = _changes_with(client, held)
    _invalid(response)
    assert "QX7" not in response.text
    assert fake.calls == []


def test_the_list(client, fake):
    response = _send(client, "list")
    assert response.status_code == 200
    assert response.json() == {
        "read_at": _iso(MOMENT),
        "conversations": [SUMMARY_JSON],
        "next_page": "next-marker",
        "channels": [{"id": 4, "display_number": "60111000111", "assignment_enabled": True}],
        "groups": [{"id": 5, "name": "Sales"}],
    }
    assert set(response.json()) == _fields(views.ConversationList)
    assert fake.args("conversations") | {"now": None} == {
        "viewer": VIEWER, "now": None, "show": "all", "group_id": None, "channel_id": None, "page": None
    }


@pytest.mark.parametrize(
    "params, show, group_id, channel_id, page",
    [
        ({"view": "queue", "group": "5"}, "queue", 5, None, None),
        ({"view": "mine", "group": "5"}, "mine", None, None, None),
        ({"view": "requested", "channel": "4"}, "requested", None, 4, None),
        ({"view": "human", "cursor": GOOD_CURSOR}, "human", None, None, GOOD_CURSOR),
        ({"view": "all", "channel": "4", "other": "ignored"}, "all", None, 4, None),
    ],
)
def test_the_lists_parameters_as_passed_on(client, fake, params, show, group_id, channel_id, page):
    assert _request(client, "GET", LIST_PATH, params=params).status_code == 200
    args = fake.args("conversations")
    assert (args["show"], args["group_id"], args["channel_id"], args["page"]) == (show, group_id, channel_id, page)


def test_the_detail(client, fake):
    response = _send(client, "detail")
    assert response.status_code == 200
    assert response.json() == {
        "summary": SUMMARY_JSON,
        "messages": [
            {"id": 11, "role": "user", "body": "Is my order ready?", "source": "whatsapp",
             "created_at": _iso(MOMENT), "agent": None, "media": None},
            {"id": 12, "role": "assistant", "body": "It is.", "source": "workbench",
             "created_at": _iso(MOMENT), "agent": {"id": 2, "name": "alice"}, "media": None},
        ],
        "has_older": True,
        "events": [
            {"id": 21, "round_no": 1, "kind": "assigned", "from_account": None,
             "to_account": {"id": 2, "name": "alice"}, "from_group": None, "to_group": {"id": 5, "name": "Sales"},
             "actor_kind": "system", "actor_account": None, "reason": "rotation", "category": None,
             "created_at": _iso(MOMENT)},
        ],
        "window_closes_at": _iso(MOMENT + timedelta(hours=24)),
        "unsent": [
            {"id": 5, "idempotency_key": "key-1", "body": "One moment please.", "status": "failed",
             "created_at": _iso(MOMENT)},
        ],
    }
    assert set(response.json()) == _fields(views.ConversationDetail)
    assert set(response.json()["messages"][0]) == _fields(views.Message)
    assert set(response.json()["events"][0]) == _fields(views.Event)
    assert set(response.json()["unsent"][0]) == _fields(views.UnsentReply)
    assert fake.args("conversation")["conversation_id"] == SEEN


def test_a_page_further_back_and_a_window_not_known_are_null(client, fake):
    response = _request(client, "GET", f"{LIST_PATH}/{SEEN}", params={"before": "11"})
    assert response.status_code == 200
    assert fake.args("conversation")["before"] == 11
    answer = response.json()
    assert (answer["events"], answer["window_closes_at"], answer["unsent"], answer["messages"]) == (None, None, None, [])


def test_the_templates(client, fake):
    response = _send(client, "templates")
    assert response.status_code == 200
    assert response.json() == {
        "templates": [{"id": 31, "name": "follow_up", "language": "en", "body": "Hello {{1}}", "slot_count": 1}]
    }
    assert set(response.json()["templates"][0]) == _fields(views.Template)


def test_the_team(client, fake):
    response = _send(client, "team")
    assert response.status_code == 200
    assert response.json() == {
        "members": [
            {"id": 2, "username": "alice", "role": "supervisor", "platform_staff": False, "presence": "online",
             "in_hand": 1, "groups": [{"id": 5, "name": "Sales"}]},
        ]
    }
    assert set(response.json()["members"][0]) == _fields(desk.Member)


def test_the_notices(client, fake):
    response = _request(client, "GET", NOTICES_PATH, params={"before": "40"})
    assert response.status_code == 200
    assert response.json() == {
        "notices": [
            {"id": OWN_NOTICE, "kind": "assigned", "conversation_id": SEEN, "group": {"id": 5, "name": "Sales"},
             "subject": {"id": 4, "name": "bob"}, "created_at": _iso(MOMENT), "read_at": None},
        ],
        "next_before": None,
    }
    assert set(response.json()["notices"][0]) == _fields(desk.Notice)
    assert fake.args("notices")["before"] == 40


def test_marking_a_notice_read_is_204(client, fake):
    response = _send(client, "read")
    assert response.status_code == 204
    assert response.content == b""
    assert fake.args("mark_notice_read")["notice_id"] == OWN_NOTICE


def test_marking_one_not_ones_own_is_404(client, fake):
    _not_found(_request(client, "POST", f"{NOTICES_PATH}/10/read", csrf=auth.csrf_token(TOKEN)))


def test_going_online_answers_the_presence_now(client, fake):
    response = _send(client, "presence")
    assert response.status_code == 200
    assert response.json() == {
        "account_id": 2,
        "refused": None,
        "was": "away",
        "presence": "online",
        "openings": [{"conversation_id": SEEN, "outcome": "assigned", "account_id": 2, "reason": "rotation"}],
    }
    assert set(response.json()) == _fields(desk.PresenceChange)


def test_going_away(client, fake):
    response = _request(client, "PUT", PRESENCE_PATH, csrf=auth.csrf_token(TOKEN), body={"presence": "away"})
    assert response.status_code == 200
    assert response.json() == {"account_id": 2, "refused": None, "was": "online", "presence": "away", "openings": None}
    assert fake.names() == ["go_away", "touch"]


@pytest.mark.parametrize("refused", desk.REFUSALS)
def test_presence_refused_for_an_account_no_longer_usable_is_401(client, fake, refused):
    fake.refused = refused
    response = _send(client, "presence")
    assert (response.status_code, response.json()) == (401, {"detail": "not_authenticated"})
    assert "touch" not in fake.names()


def test_a_presence_with_other_fields_passes(client, fake):
    body = {"presence": "away", "note": "lunch"}
    assert _request(client, "PUT", PRESENCE_PATH, csrf=auth.csrf_token(TOKEN), body=body).status_code == 200


# -- what counts as an operation (7.3, D-32) ------------------------------------------------


@pytest.mark.parametrize(
    "name, operation",
    [
        ("changes", False),
        ("list", False),
        ("team", False),
        ("notices", False),
        ("detail", True),
        ("templates", True),
        ("read", True),
        ("presence", True),
    ],
)
def test_which_endpoints_are_an_operation_once_they_have_succeeded(client, fake, name, operation):
    assert _send(client, name).status_code in (200, 204)
    if operation:
        assert len(fake.calls) == 2 and fake.names()[-1] == "touch"
        assert fake.args("touch")["viewer"] == VIEWER
    else:
        assert "touch" not in fake.names()


def test_opening_a_conversation_in_the_background_is_no_operation(client, fake):
    response = _request(client, "GET", f"{LIST_PATH}/{SEEN}", params={"background": "1"})
    assert response.status_code == 200
    assert response.json()["summary"] == SUMMARY_JSON
    assert fake.names() == ["conversation"]


@pytest.mark.parametrize("value", ["0", "true", "", "01", "1 ", "yes", "2"])
def test_any_other_background_is_as_if_not_given(client, fake, value):
    assert _request(client, "GET", f"{LIST_PATH}/{SEEN}", params={"background": value}).status_code == 200
    assert fake.names() == ["conversation", "touch"]


def test_background_given_twice_is_as_if_not_given(client, fake):
    response = _request(client, "GET", f"{LIST_PATH}/{SEEN}?background=1&background=1")
    assert response.status_code == 200
    assert fake.names() == ["conversation", "touch"]


def test_paging_back_through_the_messages_is_an_operation(client, fake):
    assert _request(client, "GET", f"{LIST_PATH}/{SEEN}", params={"before": "11"}).status_code == 200
    assert fake.names() == ["conversation", "touch"]


def test_paging_back_in_the_background_is_no_operation(client, fake):
    response = _request(client, "GET", f"{LIST_PATH}/{SEEN}", params={"before": "11", "background": "1"})
    assert response.status_code == 200
    assert fake.names() == ["conversation"]


@pytest.mark.parametrize("path, read", [(f"{LIST_PATH}/8", "conversation"), (f"{LIST_PATH}/8/templates", "templates")])
def test_a_conversation_not_seen_is_404_and_no_operation(client, fake, path, read):
    _not_found(_request(client, "GET", path))
    assert fake.names() == [read]
    assert fake.args(read)["conversation_id"] == 8


def test_a_notice_not_ones_own_is_no_operation(client, fake):
    _request(client, "POST", f"{NOTICES_PATH}/10/read", csrf=auth.csrf_token(TOKEN))
    assert fake.names() == ["mark_notice_read"]


# -- what is written badly ------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [f"{LIST_PATH}/{{}}", f"{LIST_PATH}/{{}}/templates", f"{NOTICES_PATH}/{{}}/read"],
)
@pytest.mark.parametrize(
    "written",
    ["0", "-1", "abc", "1.0", "%2B1", "1e3", quote("１"), "9223372036854775808", "99999999999999999999999"],
)
def test_an_id_in_the_path_that_is_none_is_404(client, fake, path, written):
    method = "POST" if path.endswith("/read") else "GET"
    response = _request(client, method, path.format(written), csrf=auth.csrf_token(TOKEN))
    _not_found(response)
    assert fake.calls == []


def test_the_largest_id_is_an_id(client, fake):
    _not_found(_request(client, "GET", f"{LIST_PATH}/9223372036854775807"))
    assert fake.args("conversation")["conversation_id"] == 2**63 - 1


@pytest.mark.parametrize(
    "path, params",
    [
        (CHANGES_PATH, {}),
        (CHANGES_PATH, {"since": ""}),
        (CHANGES_PATH, {"since": "yesterday-QX7"}),
        (CHANGES_PATH, {"since": "2026-12-15T10:00:00.123"}),
        (CHANGES_PATH, {"since": "2026-12-15"}),
        (CHANGES_PATH, {"since": "2026-13-15T10:00:00.123+08:00"}),
        (CHANGES_PATH, {"since": "2026-12-15T10:00:00.123+08:00" + "0" * 40}),
        (CHANGES_PATH, {"since": "0001-01-01T00:00:00.000+14:00"}),
        (CHANGES_PATH, {"since": "9999-12-31T23:59:59.999-14:00"}),
        (CHANGES_PATH, {"since": [SINCE, SINCE]}),
        (LIST_PATH, {"view": "everything-QX7"}),
        (LIST_PATH, {"view": ""}),
        (LIST_PATH, {"view": "ALL"}),
        (LIST_PATH, {"view": ["all", "mine"]}),
        (LIST_PATH, {"view": "queue", "group": "0"}),
        (LIST_PATH, {"view": "queue", "group": "Sales-QX7"}),
        (LIST_PATH, {"view": "mine", "group": "-5"}),
        (LIST_PATH, {"channel": "4.0"}),
        (LIST_PATH, {"channel": ""}),
        (LIST_PATH, {"channel": "99999999999999999999"}),
        (LIST_PATH, {"cursor": "marker-QX7"}),
        (LIST_PATH, {"cursor": ""}),
        (f"{LIST_PATH}/{SEEN}", {"before": "0"}),
        (f"{LIST_PATH}/{SEEN}", {"before": "message-QX7"}),
        (f"{LIST_PATH}/{SEEN}", {"before": ["11", "12"]}),
        (NOTICES_PATH, {"before": "notice-QX7"}),
        (NOTICES_PATH, {"before": "-1"}),
    ],
)
def test_a_parameter_written_badly_is_422_and_echoes_nothing(client, fake, path, params):
    response = _request(client, "GET", path, params=params)
    _invalid(response)
    assert "QX7" not in response.text
    assert "touch" not in fake.names()
    # Only a cursor reaches the list, which refuses it before reading anything.
    assert fake.names() in ([], ["conversations"])


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded"])
def test_a_presence_that_is_not_json_is_415(client, fake, content_type):
    response = _request(
        client, "PUT", PRESENCE_PATH, csrf=auth.csrf_token(TOKEN), content=b"x" * 5000, content_type=content_type
    )
    assert (response.status_code, response.json()) == (415, {"detail": "unsupported_media_type"})
    assert fake.calls == []


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"[]",
        b'"online"',
        b"{}",
        json.dumps({"presence": "busy-QX7"}).encode(),
        json.dumps({"presence": "Online"}).encode(),
        json.dumps({"presence": ""}).encode(),
        json.dumps({"presence": 1}).encode(),
        json.dumps({"presence": ["online"]}).encode(),
        json.dumps({"presence": "online", "pad": "x" * 4096}).encode(),
    ],
)
def test_a_presence_body_written_badly_is_422_and_echoes_nothing(client, fake, content):
    response = _request(client, "PUT", PRESENCE_PATH, csrf=auth.csrf_token(TOKEN), content=content)
    _invalid(response)
    assert "QX7" not in response.text
    assert fake.calls == []


def test_a_presence_without_the_anti_forgery_header_is_403_before_its_body(client, fake):
    response = _request(client, "PUT", PRESENCE_PATH, csrf="wrong", content=b"x", content_type="text/plain")
    assert (response.status_code, _detail(response)) == (403, "csrf_failed")


# -- moments ----------------------------------------------------------------------------------


MILLISECONDS_WITH_OFFSET = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}")


def test_moments_carry_their_offset_to_the_millisecond(client, fake):
    answer = _send(client, "detail").json()
    for moment in (answer["summary"]["since"], answer["window_closes_at"], answer["messages"][0]["created_at"]):
        assert MILLISECONDS_WITH_OFFSET.fullmatch(moment), moment
    assert datetime.fromisoformat(answer["window_closes_at"]).replace(tzinfo=None) == MOMENT + timedelta(hours=24)
    read_at = datetime.fromisoformat(_send(client, "changes").json()["read_at"])
    assert read_at.utcoffset() is not None
    assert read_at.replace(tzinfo=None) == MOMENT
    assert read_at.microsecond == 123000


def _since_given(fake) -> datetime:
    return fake.args("changes")["since"]


def test_since_is_taken_as_the_local_moment_it_writes(client, fake):
    assert _request(client, "GET", CHANGES_PATH, params={"since": SINCE}).status_code == 200
    expected = datetime.fromisoformat(SINCE).astimezone().replace(tzinfo=None)
    assert _since_given(fake) == expected
    assert _since_given(fake).tzinfo is None


def test_a_plus_sent_unencoded_is_read_as_a_plus(client, fake):
    assert _request(client, "GET", f"{CHANGES_PATH}?since={SINCE}").status_code == 200
    assert _since_given(fake) == datetime.fromisoformat(SINCE).astimezone().replace(tzinfo=None)


@pytest.mark.parametrize("encoded", [True, False])
def test_the_read_at_given_back_as_it_was_is_the_same_moment(client, fake, encoded):
    read_at = _send(client, "changes").json()["read_at"]
    fake.calls.clear()
    path = f"{CHANGES_PATH}?since={quote(read_at) if encoded else read_at}"
    assert _request(client, "GET", path).status_code == 200
    assert _since_given(fake) == MOMENT


@pytest.mark.parametrize("since", ["2026-12-15T02:00:00.123Z", "2026-12-15T02:00:00+00:00", "2026-12-14T21:00:00-05:00"])
def test_other_offsets_are_converted(client, fake, since):
    assert _request(client, "GET", CHANGES_PATH, params={"since": since}).status_code == 200
    assert _since_given(fake) == datetime.fromisoformat(since).astimezone().replace(tzinfo=None)


@pytest.mark.parametrize(
    "written",
    ["0001-01-01T00:00:00.000+14:00", "9999-12-31T23:59:59.999-14:00"],
)
def test_a_moment_that_cannot_be_converted_is_422(written):
    with pytest.raises(HTTPException) as raised:
        workbench_desk.read_moment(written)
    assert (raised.value.status_code, raised.value.detail) == (422, "invalid_request")
    assert raised.value.headers == {"Cache-Control": "no-store"}


# -- against a database --------------------------------------------------------------------


SLUG = "first-example"
USERNAME = "alice"
PASSWORD = "correct horse battery"
OLD = datetime(2026, 1, 1, 0, 0, 0)


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@dataclasses.dataclass(frozen=True)
class World:
    url: str
    alice: int
    conversation: int
    notice: int
    other_conversation: int
    other_notice: int


@pytest.fixture
def world(database, digest) -> World:
    """Alice's tenant on the workbench, with one conversation and a notice; another tenant with the same."""
    url = database
    recent = datetime.now() - timedelta(minutes=1)
    conn = raw(url)
    try:
        app = insert(conn, "meta_app", meta_app_row())
        tenant = insert(conn, "tenant", tenant_row(SLUG, default_handover="workbench"))
        channel = insert(conn, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
        insert(conn, "assignment_settings", settings_row(tenant))
        alice = insert(conn, "workbench_account", account_row(tenant, USERNAME, password_hash=digest))
        conversation = insert(conn, "customer_conversation", conversation_row(tenant, channel, updated_at=recent))
        notice = insert(conn, "workbench_notice", notice_row(tenant, alice))

        other = insert(conn, "tenant", tenant_row("other-example", default_handover="workbench"))
        other_channel = insert(conn, "channel", channel_row(other, app, "777", assignment_enabled=1))
        insert(conn, "assignment_settings", settings_row(other))
        other_account = insert(conn, "workbench_account", account_row(other, USERNAME, password_hash=digest))
        other_conversation = insert(
            conn, "customer_conversation", conversation_row(other, other_channel, "60100000002", updated_at=recent)
        )
        other_notice = insert(conn, "workbench_notice", notice_row(other, other_account))
        conn.commit()
    finally:
        conn.close()
    return World(url, alice, conversation, notice, other_conversation, other_notice)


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


def _idle_due_at(world: World):
    [row] = _rows(world.url, "SELECT idle_due_at FROM workbench_account WHERE id = %s", (world.alice,))
    return row["idle_due_at"]


def _set_idle_due_at_old(world: World) -> None:
    _execute(world.url, "UPDATE workbench_account SET idle_due_at = %s WHERE id = %s", (OLD, world.alice))


def _logged_in(client) -> str:
    client.cookies.clear()
    response = client.post(
        f"{API}/session",
        content=json.dumps({"tenant": SLUG, "username": USERNAME, "password": PASSWORD}),
        headers={"Content-Type": JSON},
    )
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    return cookie[len(f"{COOKIE}="):].split(";", 1)[0]


@pytest.mark.integration
def test_logging_in_going_online_reading_and_marking_a_notice_read(world, client):
    token = _logged_in(client)
    csrf = auth.csrf_token(token)

    online = _request(client, "PUT", PRESENCE_PATH, token=token, csrf=csrf, body={"presence": "online"})
    assert online.status_code == 200
    assert (online.json()["was"], online.json()["presence"], online.json()["refused"]) == ("away", "online", None)
    [account] = _rows(world.url, "SELECT presence, idle_due_at FROM workbench_account WHERE id = %s", (world.alice,))
    assert account["presence"] == "online" and account["idle_due_at"] is not None

    _set_idle_due_at_old(world)
    listed = _request(client, "GET", LIST_PATH, token=token)
    assert listed.status_code == 200
    assert [summary["id"] for summary in listed.json()["conversations"]] == [world.conversation]
    read_at = listed.json()["read_at"]
    assert MILLISECONDS_WITH_OFFSET.fullmatch(read_at)
    assert _idle_due_at(world) == OLD

    background = _request(client, "GET", f"{LIST_PATH}/{world.conversation}", token=token, params={"background": "1"})
    assert background.status_code == 200
    assert background.json()["summary"]["id"] == world.conversation
    assert _idle_due_at(world) == OLD

    opened = _request(client, "GET", f"{LIST_PATH}/{world.conversation}", token=token)
    assert opened.status_code == 200
    assert opened.json()["window_closes_at"] is None
    assert _idle_due_at(world) > OLD

    _set_idle_due_at_old(world)
    for path in (f"{CHANGES_PATH}?since={quote(read_at)}", f"{CHANGES_PATH}?since={read_at}"):
        changed = _request(client, "GET", path, token=token)
        assert changed.status_code == 200
        assert changed.json()["too_many"] is False
        assert [summary["id"] for summary in changed.json()["conversations"]] == [world.conversation]
        assert changed.json()["unread_notices"] == 1
    assert _idle_due_at(world) == OLD

    # Nothing updated in the window from the last read_at less the overlap: an empty list, the rest given.
    _execute(
        world.url,
        "UPDATE customer_conversation SET updated_at = %s WHERE id = %s",
        (datetime.now() - timedelta(hours=1), world.conversation),
    )
    last_read_at = changed.json()["read_at"]
    empty_window = _request(client, "GET", CHANGES_PATH, token=token, params={"since": last_read_at})
    assert empty_window.status_code == 200
    assert empty_window.json()["conversations"] == [] and empty_window.json()["too_many"] is False
    assert MILLISECONDS_WITH_OFFSET.fullmatch(empty_window.json()["read_at"])
    assert [colleague["username"] for colleague in empty_window.json()["colleagues"]] == [USERNAME]
    assert empty_window.json()["unread_notices"] == 1
    assert _idle_due_at(world) == OLD

    templates = _request(client, "GET", f"{LIST_PATH}/{world.conversation}/templates", token=token)
    assert (templates.status_code, templates.json()) == (200, {"templates": []})
    assert _idle_due_at(world) > OLD

    _set_idle_due_at_old(world)
    marked = _request(client, "POST", f"{NOTICES_PATH}/{world.notice}/read", token=token, csrf=csrf)
    assert marked.status_code == 204
    [notice] = _rows(world.url, "SELECT read_at FROM workbench_notice WHERE id = %s", (world.notice,))
    assert notice["read_at"] is not None
    assert _idle_due_at(world) > OLD

    listed_notices = _request(client, "GET", NOTICES_PATH, token=token).json()
    assert [(item["id"], item["read_at"] is not None) for item in listed_notices["notices"]] == [(world.notice, True)]
    assert [member["username"] for member in _request(client, "GET", TEAM_PATH, token=token).json()["members"]] == [
        USERNAME
    ]


@pytest.mark.integration
def test_another_tenants_ids_are_not_found(world, client):
    token = _logged_in(client)
    csrf = auth.csrf_token(token)
    _set_idle_due_at_old(world)

    _not_found(_request(client, "GET", f"{LIST_PATH}/{world.other_conversation}", token=token))
    _not_found(_request(client, "GET", f"{LIST_PATH}/{world.other_conversation}/templates", token=token))
    _not_found(_request(client, "POST", f"{NOTICES_PATH}/{world.other_notice}/read", token=token, csrf=csrf))
    _not_found(_request(client, "GET", f"{LIST_PATH}/{2**63 - 1}", token=token))

    [other] = _rows(world.url, "SELECT read_at FROM workbench_notice WHERE id = %s", (world.other_notice,))
    assert other["read_at"] is None
    assert _idle_due_at(world) == OLD
    listed = _request(client, "GET", LIST_PATH, token=token).json()
    assert world.other_conversation not in [summary["id"] for summary in listed["conversations"]]


@pytest.mark.integration
def test_held_ids_not_seen_come_back_gone_and_only_those(world, client):
    token = _logged_in(client)
    since = _iso(datetime.now())
    largest = 2**63 - 1
    held = f"{largest},{world.other_conversation},{world.conversation},{world.other_conversation}"

    changed = _request(client, "GET", CHANGES_PATH, token=token, params={"since": since, "held": held})

    assert changed.status_code == 200
    assert changed.json()["gone"] == sorted([world.other_conversation, largest])
    unheld = _request(client, "GET", CHANGES_PATH, token=token, params={"since": since})
    assert unheld.status_code == 200 and unheld.json()["gone"] == []
    assert set(unheld.json()) == set(changed.json()) == _fields(desk.Changes)
