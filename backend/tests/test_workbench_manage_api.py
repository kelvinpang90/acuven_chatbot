"""The supervisor's endpoints: the settings, the groups and their members, the categories (CHAT-TASK-086).

DESIGN_WORKBENCH.md 0.5 section 8, the end of 7.3 and W-14's endpoints. The
unit tests put stand-ins for app.workbench.sessions, manage, groups,
categories, desk.touch and followup.remind behind the endpoints, so what is
checked is the order of the checks, the bodies as passed on, the answers, each
reason's status and what counts as an operation; the tests marked
`integration` log in and use the endpoints against an empty database migrated
to head, with two tenants on the workbench written straight in. Nothing here
reaches Meta: no conversation is ever moved, so no reminder is claimed.
Numbers and names are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import json
import threading
from datetime import datetime
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from app import instance
from app.config import settings
from app.main import create_app
from app.routers import workbench_manage
from app.tenancy import db as tenancy_db
from app.workbench import auth, bulk, categories, desk, followup, groups, manage, sessions, views
from tests.test_migrations import (
    account_row,
    at_head,
    category_row,
    group_row,
    member_row,
    settings_row,
    tenant_row,
)
from tests.test_workbench_actions_api import _execute, _logged_in, _rows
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
from tests.test_workbench_desk_api import VIEWER
from tests.test_workbench_replies_db import _insert

API = "/api/workbench"
# The id in the path of the unit tests: the group and the category there.
ID = 7
MOMENT = datetime(2026, 12, 15, 21, 30, 0, 250000)

SETTINGS = manage.Settings(
    strategy="round_robin",
    default_group=views.Named(ID, "Sales"),
    menu_wait_seconds=120,
    idle_away_seconds=900,
    reply_timeout_seconds=300,
    max_auto_assigned=5,
    updated_at=MOMENT,
)
SETTINGS_JSON = {
    "strategy": "round_robin",
    "default_group": {"id": ID, "name": "Sales"},
    "menu_wait_seconds": 120,
    "idle_away_seconds": 900,
    "reply_timeout_seconds": 300,
    "max_auto_assigned": 5,
    "updated_at": MOMENT.astimezone().isoformat(timespec="milliseconds"),
}
GROUP = groups.Group(ID, "Sales", True, (groups.Member(2, "alice", True), groups.Member(5, "bob", False)))
GROUP_JSON = {
    "id": ID,
    "name": "Sales",
    "default": True,
    "members": [{"id": 2, "username": "alice", "enabled": True}, {"id": 5, "username": "bob", "enabled": False}],
}
CATEGORY = categories.Category(ID, "Orders", "Where is my order", views.Named(3, "Support"), 2)
CATEGORY_JSON = {
    "id": ID,
    "name": "Orders",
    "description": "Where is my order",
    "group": {"id": 3, "name": "Support"},
    "position": 2,
}

SETTINGS_BODY = {
    "strategy": "least_busy",
    "default_group_id": 3,
    "menu_wait_seconds": 60,
    "idle_away_seconds": 600,
    "reply_timeout_seconds": 120,
    "max_auto_assigned": 3,
}
# Each endpoint, by what it calls: its method, path and body.
ENDPOINTS = {
    "read_settings": ("GET", "/settings", None),
    "update_settings": ("PUT", "/settings", SETTINGS_BODY),
    "read_groups": ("GET", "/groups", None),
    "create_group": ("POST", "/groups", {"name": "Sales"}),
    "rename_group": ("PATCH", "/groups/{id}", {"name": "Sales"}),
    "set_members": ("PUT", "/groups/{id}/members", {"account_ids": [2, 5]}),
    "delete_group": ("DELETE", "/groups/{id}", None),
    "read_categories": ("GET", "/categories", None),
    "create_category": ("POST", "/categories", {"name": "Orders", "group_id": 3}),
    "update_category": ("PATCH", "/categories/{id}", {"name": "Orders"}),
    "delete_category": ("DELETE", "/categories/{id}", None),
}
READS = ("read_settings", "read_groups", "read_categories")
CHANGES = tuple(name for name in ENDPOINTS if name not in READS)
WITH_BODY = tuple(name for name in CHANGES if ENDPOINTS[name][2] is not None)
IN_PATH = tuple(name for name in ENDPOINTS if "{id}" in ENDPOINTS[name][1])
GROUP_CHANGES = ("create_group", "rename_group", "set_members")
# Where the group in the path not being there is group_not_found from the rules.
GROUP_IN_PATH = ("rename_group", "set_members", "delete_group")
DONE = {"create_group": 201, "create_category": 201, "delete_group": 204, "delete_category": 204}

# Each reason the rules give, and what it is answered with: status and detail. Written out here, not read.
ANSWERED = {
    "supervisor_only": (403, "supervisor_only"),
    "group_not_found": (404, "group_not_found"),
    "member_not_found": (404, "member_not_found"),
    "category_not_found": (404, "not_found"),
    "invalid_settings": (422, "invalid_request"),
    "invalid_name": (422, "invalid_request"),
    "too_many_members": (422, "invalid_request"),
    "invalid_description": (422, "invalid_request"),
    "invalid_position": (422, "invalid_request"),
    "name_taken": (409, "name_taken"),
    "default_group": (409, "default_group"),
    "group_has_categories": (409, "group_has_categories"),
    "no_default_group": (409, "no_default_group"),
    "too_many_categories": (409, "too_many_categories"),
    "default_group_required": (409, "default_group_required"),
}

DEFAULT = object()


def _agent_session() -> sessions.CurrentSession:
    return dataclasses.replace(_session(), role="agent")


class FakeManage:
    """manage's, groups', categories', desk.touch's and followup.remind's functions the endpoints call, in memory.

    `unavailable`, an exception class, is raised by every one but `touch` and
    `remind`, as the real ones raise when the database fails. `refused`, when
    set, is what every change answers. `groups` is what reading the groups
    answers, `claims` what deleting a group claimed.
    """

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.on_loop: list[bool] = []
        self.lock = threading.Lock()
        self.unavailable: type[Exception] | None = None
        self.refused: str | None = None
        self.settings: manage.Settings | None = SETTINGS
        self.groups = (GROUP,)
        self.claims: tuple = ()
        self.remind_error: Exception | None = None

    def _enter(self, name: str, /, **args) -> None:
        with self.lock:
            self.calls.append((name, args))
            self.on_loop.append(_on_event_loop())
        if self.unavailable is not None and name not in ("touch", "remind"):
            raise self.unavailable(f"cannot {name} (OperationalError, MySQL error 2003)")

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def args(self, name: str) -> dict:
        [found] = [args for called, args in self.calls if called == name]
        return found

    def read_settings(self, viewer):
        self._enter("read_settings", viewer=viewer)
        return self.settings

    def update_settings(self, viewer, *, now, **given):
        self._enter("update_settings", viewer=viewer, now=now, **given)
        if self.refused:
            return manage.SettingsChange(refused=self.refused)
        return manage.SettingsChange(changed=True, settings=SETTINGS)

    def read_groups(self, viewer, *, now):
        self._enter("read_groups", viewer=viewer, now=now)
        return self.groups

    def _group_change(self, group_id, **values):
        if self.refused:
            return groups.GroupChange(refused=self.refused)
        return groups.GroupChange(changed=True, group_id=group_id, **values)

    def create_group(self, viewer, *, name, now):
        self._enter("create_group", viewer=viewer, name=name, now=now)
        return self._group_change(ID, name=name)

    def rename_group(self, viewer, group_id, *, name, now):
        self._enter("rename_group", viewer=viewer, id=group_id, name=name, now=now)
        return self._group_change(group_id, name=name)

    def set_members(self, viewer, group_id, *, account_ids, now):
        self._enter("set_members", viewer=viewer, id=group_id, account_ids=account_ids, now=now)
        return self._group_change(group_id, account_ids=tuple(sorted(set(account_ids))))

    def delete_group(self, viewer, group_id, *, now):
        self._enter("delete_group", viewer=viewer, id=group_id, now=now)
        if self.refused:
            return groups.GroupDeletion(refused=self.refused)
        return groups.GroupDeletion(deleted=bulk.GroupDeleted(group_id, default_group_id=1), claims=self.claims)

    def read_categories(self, viewer):
        self._enter("read_categories", viewer=viewer)
        return (CATEGORY,)

    def _category_change(self, *, deleted=False):
        if self.refused:
            return categories.CategoryChange(refused=self.refused)
        return categories.CategoryChange(changed=True, category_id=ID, category=None if deleted else CATEGORY)

    def create_category(self, viewer, *, now, **given):
        self._enter("create_category", viewer=viewer, now=now, **given)
        return self._category_change()

    def update_category(self, viewer, category_id, *, now, **given):
        self._enter("update_category", viewer=viewer, id=category_id, now=now, **given)
        return self._category_change()

    def delete_category(self, viewer, category_id, *, now):
        self._enter("delete_category", viewer=viewer, id=category_id, now=now)
        return self._category_change(deleted=True)

    def touch(self, viewer, *, now):
        self._enter("touch", viewer=viewer, now=now)
        return True

    def remind(self, engine, claims):
        self._enter("remind", engine=engine, claims=claims)
        if self.remind_error is not None:
            raise self.remind_error
        return ()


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
    stand_in = FakeManage()
    for name in ("read_settings", "update_settings"):
        monkeypatch.setattr(manage, name, getattr(stand_in, name))
    for name in ("read_groups", "create_group", "rename_group", "set_members", "delete_group"):
        monkeypatch.setattr(groups, name, getattr(stand_in, name))
    for name in ("read_categories", "create_category", "update_category", "delete_category"):
        monkeypatch.setattr(categories, name, getattr(stand_in, name))
    monkeypatch.setattr(desk, "touch", stand_in.touch)
    monkeypatch.setattr(followup, "remind", stand_in.remind)
    return stand_in


@pytest.fixture
def app():
    with patch.object(settings, "workbench_enabled", True):
        return create_app()


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE_URL)


def _path(name: str, id=ID) -> str:
    return API + ENDPOINTS[name][1].format(id=id)


def _call(client, name, *, id=ID, token=TOKEN, csrf="right", body=DEFAULT, content=None, content_type=JSON):
    """A request as the workbench's page makes one; every answer is checked to carry no-store."""
    method = ENDPOINTS[name][0]
    if body is DEFAULT:
        body = ENDPOINTS[name][2]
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
    return _no_store(client.request(method, _path(name, id), headers=headers, content=content))


def _invalid(response) -> None:
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})


def _not_found(response) -> None:
    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})


def _supervisor_only(response) -> None:
    assert (response.status_code, response.json()) == (403, {"detail": "supervisor_only"})


# -- WORKBENCH_ENABLED ---------------------------------------------------------------


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_off_none_of_the_paths_is_there(env):
    with patch.object(settings, "workbench_enabled", False), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    for name, (method, _, _) in ENDPOINTS.items():
        assert http.request(method, _path(name)).status_code == 404, name


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_on_the_paths_are_there_on_either_instance(env):
    with patch.object(settings, "workbench_enabled", True), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    # Each refused before the database is touched, so each answers from the route itself.
    for name in ENDPOINTS:
        response = _call(http, name, token=None)
        assert (response.status_code, _detail(response)) == (401, "not_authenticated"), name


# -- the common rules ------------------------------------------------------------------


@pytest.mark.parametrize("name", ENDPOINTS)
@pytest.mark.parametrize("token", [None, "unknown-token"])
def test_without_a_session_every_endpoint_is_401(client, fake, name, token):
    response = _call(client, name, token=token, csrf="wrong")
    assert (response.status_code, response.json()) == (401, {"detail": "not_authenticated"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ENDPOINTS)
def test_with_a_temporary_password_every_endpoint_is_403(client, fake, fake_sessions, name):
    fake_sessions.in_force[TOKEN] = _session(temporary=True)
    response = _call(client, name)
    assert (response.status_code, response.json()) == (403, {"detail": "password_change_required"})
    assert fake.calls == []


@pytest.mark.parametrize("name", CHANGES)
@pytest.mark.parametrize("csrf", [None, "", "wrong", auth.csrf_token("another-token"), auth.session_token_hash(TOKEN)])
def test_without_the_right_anti_forgery_header_every_change_is_403(client, fake, name, csrf):
    response = _call(client, name, csrf=csrf)
    assert (response.status_code, response.json()) == (403, {"detail": "csrf_failed"})
    assert fake.calls == []


@pytest.mark.parametrize("name", READS)
def test_the_reads_want_no_anti_forgery_header(client, fake, name):
    assert _call(client, name, csrf=None).status_code == 200


@pytest.mark.parametrize("name", ENDPOINTS)
def test_the_session_failing_to_be_read_is_503(client, fake, fake_sessions, name):
    fake_sessions.unavailable = True
    response = _call(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ENDPOINTS)
def test_a_database_error_is_503_naming_nothing_and_no_operation(client, fake, name):
    fake.unavailable = manage.ManageUnavailable
    response = _call(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert "MySQL" not in response.text and "Operational" not in response.text
    assert fake.names() == [name]


@pytest.mark.parametrize("name", GROUP_CHANGES)
def test_the_group_failing_to_be_read_again_is_503(client, fake, monkeypatch, name):
    def failing(viewer, *, now):
        raise manage.ManageUnavailable("cannot read the groups (OperationalError, MySQL error 2003)")

    monkeypatch.setattr(groups, "read_groups", failing)
    response = _call(client, name)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})


@pytest.fixture
def unreachable(monkeypatch):
    """No usable database: MYSQL_URL empty, and no engine kept from before."""
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", "")
    yield
    tenancy_db.drop_runtime_engine()


def test_without_a_database_every_endpoint_is_503(client, fake_sessions, unreachable):
    for name in ENDPOINTS:
        response = _call(client, name)
        assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"}), name


@pytest.mark.parametrize("name", ENDPOINTS)
def test_every_call_runs_once_off_the_event_loop_for_the_viewer(client, fake, fake_sessions, name):
    assert _call(client, name).status_code == DONE.get(name, 200)
    assert fake.names()[0] == name and fake.names().count(name) == 1
    assert not any(fake.on_loop) and not any(fake_sessions.on_loop)
    for _, args in fake.calls:
        assert args["viewer"] == VIEWER
        if "now" in args:
            assert args["now"].tzinfo is None


# -- a colleague, not a supervisor --------------------------------------------------------


@pytest.mark.parametrize("name", READS)
def test_a_colleague_may_read(client, fake, fake_sessions, name):
    fake_sessions.in_force[TOKEN] = _agent_session()
    assert _call(client, name).status_code == 200
    assert fake.args(name)["viewer"] == dataclasses.replace(VIEWER, role="agent")


@pytest.mark.parametrize("name", CHANGES)
@pytest.mark.parametrize("id", [ID, "0", "abc"])
@pytest.mark.parametrize("content", [None, b"not json QX7"])
def test_a_colleague_changing_is_403_before_the_path_or_the_body_is_looked_at(
    client, fake, fake_sessions, name, id, content
):
    fake_sessions.in_force[TOKEN] = _agent_session()
    response = _call(client, name, id=id, content=content, content_type="text/plain")
    _supervisor_only(response)
    assert "QX7" not in response.text
    assert fake.calls == []


# -- what is written badly ------------------------------------------------------------------


@pytest.mark.parametrize("name", IN_PATH)
@pytest.mark.parametrize(
    "written",
    ["0", "-1", "abc", "1.0", "%2B1", "1e3", "%EF%BC%91", "9223372036854775808", "99999999999999999999999"],
)
def test_an_id_in_the_path_that_is_none_is_404(client, fake, name, written):
    _not_found(_call(client, name, id=written))
    assert fake.calls == []


@pytest.mark.parametrize("name", WITH_BODY)
@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded", "application/jsonx"])
def test_a_body_that_is_not_json_is_415(client, fake, name, content_type):
    response = _call(client, name, content=b"x" * 70000, content_type=content_type)
    assert (response.status_code, response.json()) == (415, {"detail": "unsupported_media_type"})
    assert fake.calls == []


@pytest.mark.parametrize("name", ["delete_group", "delete_category"])
def test_deleting_reads_no_body_and_wants_no_media_type(client, fake, name):
    response = _call(client, name, content=b"not json QX7" * 1000, content_type="text/plain")
    assert response.status_code == 204
    assert fake.names() == [name, "touch"]


def _with(name: str, /, **fields) -> bytes:
    return json.dumps({**ENDPOINTS[name][2], **fields}).encode()


def _without(name: str, field: str) -> bytes:
    return json.dumps({key: value for key, value in ENDPOINTS[name][2].items() if key != field}).encode()


COMMON_BAD = [b"", b"not json QX7", b"[]", b'"QX7"', b"null", b"\xff\xfe{", b"[" * 4000]
NOT_WHOLE = [True, False, 1.0, 1.5, "7", None, [7], {"QX7": 7}]
NOT_AN_ID = [*NOT_WHOLE, 0, -1, 2**63]
NAME_BAD = [None, 7, True, ["QX7"], {"QX7": 1}]

BAD_BODIES = {
    "update_settings": COMMON_BAD + [
        b"{}",
        *(_without("update_settings", field) for field in SETTINGS_BODY),
        _with("update_settings", QX7=1),
        _with("update_settings", strategy=None),
        _with("update_settings", strategy=7),
        _with("update_settings", strategy=["QX7"]),
        b'{"strategy": "QX7 \\ud800", "default_group_id": 3, "menu_wait_seconds": 60, "idle_away_seconds": 600,'
        b' "reply_timeout_seconds": 120, "max_auto_assigned": 3}',
        *(_with("update_settings", default_group_id=value) for value in NOT_AN_ID if value is not None),
        *(
            _with("update_settings", **{field: value})
            for field in manage.NUMBERS
            for value in NOT_WHOLE
        ),
    ],
    "create_group": COMMON_BAD + [
        b"{}",
        _with("create_group", QX7=1),
        *(_with("create_group", name=value) for value in NAME_BAD),
        b'{"name": "QX7 \\ud800"}',
    ],
    "rename_group": COMMON_BAD + [
        b"{}",
        _with("rename_group", QX7=1),
        *(_with("rename_group", name=value) for value in NAME_BAD),
        b'{"name": "QX7 \\udfff and more"}',
    ],
    "set_members": COMMON_BAD + [
        b"{}",
        _with("set_members", QX7=1),
        _with("set_members", account_ids=None),
        _with("set_members", account_ids=5),
        _with("set_members", account_ids="QX7"),
        _with("set_members", account_ids={"5": 5}),
        *(_with("set_members", account_ids=[2, value]) for value in NOT_AN_ID),
        _with("set_members", account_ids=[[5]]),
    ],
    "create_category": COMMON_BAD + [
        b"{}",
        _without("create_category", "name"),
        _without("create_category", "group_id"),
        json.dumps({"description": "QX7", "position": 1}).encode(),
        _with("create_category", QX7=1),
        *(_with("create_category", name=value) for value in NAME_BAD),
        *(_with("create_category", group_id=value) for value in NOT_AN_ID),
        *(_with("create_category", description=value) for value in (7, True, ["QX7"], {"QX7": 1})),
        *(_with("create_category", position=value) for value in NOT_WHOLE),
        b'{"name": "Orders", "group_id": 3, "description": "QX7 \\ud800"}',
    ],
    "update_category": COMMON_BAD + [
        b"{}",
        json.dumps({"QX7": 1}).encode(),
        _with("update_category", QX7=1),
        *(json.dumps({"name": value}).encode() for value in NAME_BAD),
        *(json.dumps({"group_id": value}).encode() for value in NOT_AN_ID),
        *(json.dumps({"description": value}).encode() for value in (7, False, ["QX7"])),
        *(json.dumps({"position": value}).encode() for value in NOT_WHOLE),
        b'{"description": "QX7 \\ud800"}',
    ],
}


@pytest.mark.parametrize("name, content", [(name, content) for name, bodies in BAD_BODIES.items() for content in bodies])
def test_a_body_written_badly_is_422_and_echoes_nothing(client, fake, name, content):
    response = _call(client, name, content=content)
    _invalid(response)
    assert "QX7" not in response.text and "Orders" not in response.text
    assert fake.calls == []


def test_a_body_too_long_without_a_length_is_422(client, fake):
    chunks = (b" " * 1000 for _ in range(5))
    _invalid(_call(client, "create_group", content=chunks))
    assert fake.calls == []


def _named(size: int) -> bytes:
    """A group's body of exactly `size` bytes, its name padded."""
    base = len(json.dumps({"name": ""}).encode())
    return json.dumps({"name": "x" * (size - base)}).encode()


@pytest.mark.parametrize("name", ["create_group", "rename_group"])
def test_a_body_of_4096_bytes_is_taken_and_one_byte_more_is_not(client, fake, name):
    assert _call(client, name, content=_named(4096)).status_code == DONE.get(name, 200)
    _invalid(_call(client, name, content=_named(4097)))
    assert fake.names().count(name) == 1


# -- the answers --------------------------------------------------------------------------


def test_the_settings_read(client, fake):
    response = _call(client, "read_settings")
    assert (response.status_code, response.json()) == (200, SETTINGS_JSON)
    assert fake.names() == ["read_settings"]


def test_a_tenant_without_settings_is_404(client, fake):
    fake.settings = None
    _not_found(_call(client, "read_settings"))


@pytest.mark.parametrize("default_group_id", [3, None, 2**63 - 1])
def test_the_six_settings_are_passed_and_the_settings_answered(client, fake, default_group_id):
    body = {**SETTINGS_BODY, "default_group_id": default_group_id, "menu_wait_seconds": 99999}
    response = _call(client, "update_settings", body=body)
    assert (response.status_code, response.json()) == (200, SETTINGS_JSON)
    args = fake.args("update_settings")
    assert {key: args[key] for key in body} == body


def test_the_groups_read(client, fake):
    response = _call(client, "read_groups")
    assert (response.status_code, response.json()) == (200, {"groups": [GROUP_JSON]})


def test_a_group_created_is_201_and_read_again(client, fake):
    response = _call(client, "create_group", body={"name": "  Sales "})
    assert (response.status_code, response.json()) == (201, GROUP_JSON)
    assert fake.args("create_group")["name"] == "  Sales "
    assert fake.names() == ["create_group", "touch", "read_groups"]


def test_a_group_renamed_answers_the_group(client, fake):
    response = _call(client, "rename_group", body={"name": "Sales"})
    assert (response.status_code, response.json()) == (200, GROUP_JSON)
    assert (fake.args("rename_group")["id"], fake.args("rename_group")["name"]) == (ID, "Sales")


@pytest.mark.parametrize("ids", [[], [5, 2, 5], [2**63 - 1]])
def test_the_members_are_passed_as_given(client, fake, ids):
    response = _call(client, "set_members", body={"account_ids": ids})
    assert (response.status_code, response.json()) == (200, GROUP_JSON)
    assert (fake.args("set_members")["id"], list(fake.args("set_members")["account_ids"])) == (ID, ids)


@pytest.mark.parametrize("name", GROUP_CHANGES)
def test_a_group_gone_before_it_is_read_again_is_404(client, fake, name):
    fake.groups = ()
    _not_found(_call(client, name))
    assert fake.names() == [name, "touch", "read_groups"]


def test_a_group_deleted_is_204_with_no_body(client, fake):
    response = _call(client, "delete_group")
    assert (response.status_code, response.content) == (204, b"")
    assert fake.args("delete_group")["id"] == ID


def test_the_categories_read(client, fake):
    response = _call(client, "read_categories")
    assert (response.status_code, response.json()) == (200, {"categories": [CATEGORY_JSON]})


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Orders", "group_id": 3},
        {"name": " Orders ", "group_id": 3, "description": None},
        {"name": "Orders", "group_id": 3, "description": "  Where is my order ", "position": 0},
        {"name": "Orders", "group_id": 3, "position": 99999},
    ],
)
def test_a_category_created_passes_what_is_given_and_is_201(client, fake, body):
    response = _call(client, "create_category", body=body)
    assert (response.status_code, response.json()) == (201, CATEGORY_JSON)
    args = fake.args("create_category")
    assert {key: value for key, value in args.items() if key not in ("viewer", "now")} == body


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Orders"},
        {"description": None},
        {"description": ""},
        {"group_id": 3},
        {"position": 0},
        {"name": "Orders", "description": "x", "group_id": 3, "position": 4},
    ],
)
def test_a_category_updated_passes_only_what_is_given(client, fake, body):
    response = _call(client, "update_category", body=body)
    assert (response.status_code, response.json()) == (200, CATEGORY_JSON)
    args = fake.args("update_category")
    assert args["id"] == ID
    assert {key: value for key, value in args.items() if key not in ("viewer", "now", "id")} == body


def test_a_category_deleted_is_204_with_no_body(client, fake):
    response = _call(client, "delete_category")
    assert (response.status_code, response.content) == (204, b"")
    assert fake.args("delete_category")["id"] == ID


# -- what is not done -------------------------------------------------------------------------


def test_every_reason_the_rules_give_has_its_status():
    given = set(manage.REASONS) | set(groups.REASONS) | set(categories.REASONS) | set(bulk.REASONS)
    given -= {bulk.CHANNEL_NOT_FOUND}  # switching a channel off, not an endpoint here
    assert given == set(workbench_manage.STATUSES) == set(ANSWERED)
    for reason, status in workbench_manage.STATUSES.items():
        assert status == ANSWERED[reason][0], reason


def _expected(name: str, reason: str) -> tuple[int, str]:
    if reason == "group_not_found" and name in GROUP_IN_PATH:
        return 404, "not_found"
    return ANSWERED[reason]


@pytest.mark.parametrize("reason", ANSWERED)
@pytest.mark.parametrize("name", CHANGES)
def test_each_reason_a_change_is_refused_for_is_answered_and_no_operation(client, fake, name, reason):
    fake.refused = reason
    response = _call(client, name)
    status, detail = _expected(name, reason)
    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert fake.names() == [name]


@pytest.mark.parametrize("name", CHANGES)
def test_a_reason_not_in_the_table_is_409_as_given(client, fake, name):
    fake.refused = "some_new_reason"
    response = _call(client, name)
    assert (response.status_code, response.json()) == (409, {"detail": "some_new_reason"})


# -- what counts as an operation, and after the answer ---------------------------------------------


@pytest.mark.parametrize("name", CHANGES)
def test_each_change_is_an_operation_once_done(client, fake, name):
    assert _call(client, name).status_code == DONE.get(name, 200)
    assert fake.names()[:2] == [name, "touch"]
    assert fake.args("touch")["viewer"] == VIEWER


def test_a_change_that_changed_nothing_is_an_operation_too(client, fake, monkeypatch):
    def unchanged(viewer, *, now, **given):
        fake._enter("update_settings", viewer=viewer, now=now, **given)
        return manage.SettingsChange(changed=False, settings=SETTINGS)

    monkeypatch.setattr(manage, "update_settings", unchanged)
    assert _call(client, "update_settings").status_code == 200
    assert fake.names() == ["update_settings", "touch"]


@pytest.mark.parametrize("name", READS)
def test_the_reads_are_no_operation(client, fake, name):
    assert _call(client, name).status_code == 200
    assert "touch" not in fake.names()


def test_a_group_deleted_with_no_reminders_sends_none(client, fake):
    assert _call(client, "delete_group").status_code == 204
    assert "remind" not in fake.names()


def test_the_reminders_of_a_group_deleted_are_sent_after_the_answer_off_the_event_loop(app, fake, monkeypatch):
    engine = object()
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: engine)
    fake.claims = ("claim-1", "claim-2")

    async def noting_the_answer(scope, receive, send):
        async def sent(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                fake.calls.append(("answered", {}))

        await app(scope, receive, sent)

    assert _call(TestClient(noting_the_answer, base_url=BASE_URL), "delete_group").status_code == 204
    assert fake.names() == ["delete_group", "touch", "answered", "remind"]
    assert fake.args("remind") == {"engine": engine, "claims": ("claim-1", "claim-2")}
    assert not any(fake.on_loop)


def test_the_reminders_failing_change_nothing_in_the_answer(client, fake, monkeypatch, caplog):
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: object())
    fake.claims = ("claim-1",)
    fake.remind_error = RuntimeError("Meta is down")
    response = _call(client, "delete_group")
    assert (response.status_code, response.content) == (204, b"")
    assert fake.names()[-1] == "remind"
    assert "RuntimeError" in caplog.text and "Meta is down" not in caplog.text


def test_no_engine_for_the_reminders_changes_nothing_in_the_answer(client, fake, monkeypatch):
    monkeypatch.setattr(tenancy_db, "runtime_engine", Mock(side_effect=tenancy_db.InstanceError("no database")))
    fake.claims = ("claim-1",)
    assert _call(client, "delete_group").status_code == 204
    assert "remind" not in fake.names()


# -- against a database --------------------------------------------------------------------


SLUG = "first-example"
PASSWORD = "correct horse battery"
OLD = datetime(2026, 1, 1, 0, 0, 0)


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads and writes."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@dataclasses.dataclass(frozen=True)
class World:
    url: str
    tenant: int
    sales: int
    jia: int
    boss: int
    other_group: int
    other_category: int
    other_account: int


@pytest.fixture
def world(database, digest) -> World:
    """A tenant with Sales its default group, 甲 in it and a supervisor; another tenant with a group and a category."""
    url = database
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="workbench"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", password_hash=digest))
    boss = _insert(url, "workbench_account", account_row(tenant, "boss", password_hash=digest, role="supervisor"))
    _insert(url, "agent_group_member", member_row(sales, jia))

    other = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_group = _insert(url, "agent_group", group_row(other, "Sales"))
    _insert(url, "assignment_settings", settings_row(other, default_group_id=other_group))
    other_category = _insert(url, "conversation_category", category_row(other, other_group, "Orders"))
    other_account = _insert(url, "workbench_account", account_row(other, "jia", password_hash=digest))
    return World(url, tenant, sales, jia, boss, other_group, other_category, other_account)


def _records(world: World) -> list[dict]:
    return _rows(
        world.url,
        "SELECT actor, action, target_type, target_id FROM config_change WHERE tenant_id = %s ORDER BY id",
        (world.tenant,),
    )


def _idle_due_at(world: World, account: int):
    [row] = _rows(world.url, "SELECT idle_due_at FROM workbench_account WHERE id = %s", (account,))
    return row["idle_due_at"]


def _set_idle(world: World, account: int) -> None:
    _execute(world.url, "UPDATE workbench_account SET idle_due_at = %s WHERE id = %s", (OLD, account))


def _snapshot(world: World) -> dict:
    """Everything a change could touch, of both tenants."""
    return {
        table: _rows(world.url, f"SELECT * FROM {table} ORDER BY 1, 2")
        for table in ("assignment_settings", "agent_group", "agent_group_member", "conversation_category", "config_change")
    }


@pytest.mark.integration
def test_a_supervisor_changes_everything_and_reads_back_what_was_changed(world, client):
    boss = _logged_in(client, "boss")
    _set_idle(world, world.boss)

    settings_body = {
        "strategy": "least_busy",
        "default_group_id": world.sales,
        "menu_wait_seconds": 60,
        "idle_away_seconds": 600,
        "reply_timeout_seconds": 120,
        "max_auto_assigned": 3,
    }
    put = _call(client, "update_settings", token=boss, body=settings_body)
    assert put.status_code == 200
    assert put.json() == _call(client, "read_settings", token=boss).json()
    assert put.json()["default_group"] == {"id": world.sales, "name": "Sales"}
    assert {key: put.json()[key] for key in manage.NUMBERS} == {key: settings_body[key] for key in manage.NUMBERS}
    assert put.json()["strategy"] == "least_busy"
    assert _idle_due_at(world, world.boss) > OLD

    created = _call(client, "create_group", token=boss, body={"name": "  Billing "})
    assert created.status_code == 201
    billing = created.json()["id"]
    assert created.json() == {"id": billing, "name": "Billing", "default": False, "members": []}

    members = _call(client, "set_members", id=billing, token=boss, body={"account_ids": [world.jia, world.jia]})
    assert members.status_code == 200
    assert members.json()["members"] == [{"id": world.jia, "username": "jia", "enabled": True}]
    read = _call(client, "read_groups", token=boss).json()["groups"]
    assert read == [
        {"id": world.sales, "name": "Sales", "default": True,
         "members": [{"id": world.jia, "username": "jia", "enabled": True}]},
        members.json(),
    ]

    category = _call(
        client, "create_category", token=boss,
        body={"name": "Invoices", "group_id": billing, "description": " Paying and refunds "},
    )
    assert category.status_code == 201
    category_id = category.json()["id"]
    assert category.json() == {
        "id": category_id,
        "name": "Invoices",
        "description": "Paying and refunds",
        "group": {"id": billing, "name": "Billing"},
        "position": 0,
    }
    assert _call(client, "read_categories", token=boss).json() == {"categories": [category.json()]}

    updated = _call(client, "update_category", id=category_id, token=boss, body={"description": None, "position": 4})
    assert updated.status_code == 200
    assert updated.json() == {**category.json(), "description": None, "position": 4}
    assert _call(client, "read_categories", token=boss).json() == {"categories": [updated.json()]}

    renamed = _call(client, "rename_group", id=billing, token=boss, body={"name": "Accounts"})
    assert (renamed.status_code, renamed.json()["name"]) == (200, "Accounts")
    assert _call(client, "read_categories", token=boss).json()["categories"][0]["group"] == {
        "id": billing, "name": "Accounts"
    }

    assert _call(client, "delete_category", id=category_id, token=boss).status_code == 204
    assert _call(client, "read_categories", token=boss).json() == {"categories": []}
    assert _call(client, "delete_group", id=billing, token=boss).status_code == 204
    assert [group["id"] for group in _call(client, "read_groups", token=boss).json()["groups"]] == [world.sales]

    assert _records(world) == [
        {"actor": "workbench:boss", "action": action, "target_type": target_type, "target_id": target_id}
        for action, target_type, target_id in [
            ("assignment_settings.update", "assignment_settings", world.tenant),
            ("agent_group.create", "agent_group", billing),
            ("agent_group.set_members", "agent_group", billing),
            ("conversation_category.create", "conversation_category", category_id),
            ("conversation_category.update", "conversation_category", category_id),
            ("agent_group.rename", "agent_group", billing),
            ("conversation_category.delete", "conversation_category", category_id),
            ("agent_group.delete", "agent_group", billing),
        ]
    ]

    # The same six again: done, recorded nothing, and still an operation.
    _set_idle(world, world.boss)
    again = _call(client, "update_settings", token=boss, body=settings_body)
    assert again.status_code == 200
    assert len(_records(world)) == 8
    assert _idle_due_at(world, world.boss) > OLD


@pytest.mark.integration
def test_a_colleague_reads_and_every_change_is_403_changing_nothing(world, client):
    jia = _logged_in(client, "jia")
    for name in READS:
        assert _call(client, name, token=jia).status_code == 200, name
    groups_read = _call(client, "read_groups", token=jia).json()["groups"]
    assert [group["id"] for group in groups_read] == [world.sales]

    before = _snapshot(world)
    _set_idle(world, world.jia)
    for name in CHANGES:
        _supervisor_only(_call(client, name, id=world.sales, token=jia))
    assert _snapshot(world) == before
    assert _idle_due_at(world, world.jia) == OLD


@pytest.mark.integration
def test_another_tenants_groups_categories_and_accounts_are_not_found(world, client):
    boss = _logged_in(client, "boss")
    before = _snapshot(world)

    _not_found(_call(client, "rename_group", id=world.other_group, token=boss))
    _not_found(_call(client, "set_members", id=world.other_group, token=boss, body={"account_ids": []}))
    _not_found(_call(client, "delete_group", id=world.other_group, token=boss))
    _not_found(_call(client, "update_category", id=world.other_category, token=boss))
    _not_found(_call(client, "delete_category", id=world.other_category, token=boss))

    pointed = _call(client, "update_settings", token=boss, body={**SETTINGS_BODY, "default_group_id": world.other_group})
    assert (pointed.status_code, pointed.json()) == (404, {"detail": "group_not_found"})
    category = _call(client, "create_category", token=boss, body={"name": "Orders", "group_id": world.other_group})
    assert (category.status_code, category.json()) == (404, {"detail": "group_not_found"})
    member = _call(client, "set_members", id=world.sales, token=boss, body={"account_ids": [world.other_account]})
    assert (member.status_code, member.json()) == (404, {"detail": "member_not_found"})

    assert _call(client, "read_categories", token=boss).json() == {"categories": []}
    assert [group["id"] for group in _call(client, "read_groups", token=boss).json()["groups"]] == [world.sales]
    assert _snapshot(world) == before


@pytest.mark.integration
def test_what_the_rules_refuse_is_answered_and_changes_nothing_nor_counts(world, client):
    boss = _logged_in(client, "boss")
    support = _call(client, "create_group", token=boss, body={"name": "Support"}).json()["id"]
    _call(client, "create_category", token=boss, body={"name": "Topic 0", "group_id": support})
    before = _snapshot(world)
    _set_idle(world, world.boss)

    def refused(name, detail, status, **kwargs):
        response = _call(client, name, token=boss, **kwargs)
        assert (response.status_code, response.json()) == (status, {"detail": detail}), (name, detail)

    refused("create_group", "name_taken", 409, body={"name": " sales "})
    refused("rename_group", "name_taken", 409, id=support, body={"name": "SALES"})
    refused("create_group", "invalid_request", 422, body={"name": "a\nb"})
    refused("set_members", "invalid_request", 422, id=support, body={"account_ids": list(range(1, 202))})
    refused("delete_group", "default_group", 409, id=world.sales)
    refused("delete_group", "group_has_categories", 409, id=support)
    refused("update_settings", "default_group_required", 409, body={**SETTINGS_BODY, "default_group_id": None})
    refused("update_settings", "invalid_request", 422, body={**SETTINGS_BODY, "menu_wait_seconds": 10})
    refused("update_settings", "invalid_request", 422, body={**SETTINGS_BODY, "strategy": "fastest"})
    refused("create_category", "name_taken", 409, body={"name": "topic 0", "group_id": support})
    refused("create_category", "invalid_request", 422, body={"name": "1", "group_id": support})
    refused("create_category", "invalid_request", 422, body={"name": "Orders", "group_id": support, "position": 40000})
    refused("update_category", "not_found", 404, id=2**62)
    refused("rename_group", "not_found", 404, id=2**62, body={"name": "Elsewhere"})
    for name in ("read_settings", "read_groups", "read_categories"):
        assert _call(client, name, token=boss).status_code == 200

    assert _snapshot(world) == before
    assert _idle_due_at(world, world.boss) == OLD

    for number in range(1, 10):
        assert _call(
            client, "create_category", token=boss, body={"name": f"Topic {number}", "group_id": support}
        ).status_code == 201
    refused("create_category", "too_many_categories", 409, body={"name": "Topic 10", "group_id": support})
    assert len(_call(client, "read_categories", token=boss).json()["categories"]) == 10
