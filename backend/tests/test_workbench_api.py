"""The workbench's sign-in endpoints and WORKBENCH_ENABLED (CHAT-TASK-045).

DESIGN_WORKBENCH.md sections 4.1, 4.2 and 8. The unit tests put a stand-in for
app.workbench.sessions behind the endpoints, so what is checked is the order
of the checks, the answers, the cookie and the limits; the tests marked
`integration` run the endpoints against an empty database migrated to head,
with a tenant and an account whose digest is made once. A route behind
`password_changed` is mounted for the test only, standing in for the
workbench endpoints still to come. Addresses and names are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from starlette.requests import Request

from app import instance
from app.config import Settings, settings
from app.main import create_app
from app.routers import workbench
from app.tenancy import db as tenancy_db
from app.workbench import auth, sessions
from tests.test_audit_tenant_migration import _select
from tests.test_migrations import account_row, at_head, insert, raw, tenant_row

BASE_URL = "https://testserver"
SESSION_PATH = "/api/workbench/session"
PASSWORD_PATH = "/api/workbench/password"
PROBE_PATH = "/api/workbench/probe"
JSON = "application/json"
COOKIE = "__Host-workbench_session"
SET_COOKIE_CLEARED = "__Host-workbench_session=; HttpOnly; Max-Age=0; Path=/; SameSite=Strict; Secure"

SLUG = "first-example"
USERNAME = "alice"
PASSWORD = "correct horse battery"
NEW_PASSWORD = "a brand new passphrase"
LOGIN = {"tenant": SLUG, "username": USERNAME, "password": PASSWORD}
CHANGE = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
SOURCE = "203.0.113.7"
# TestClient's peer address.
PEER = "testclient"
TOKEN = "a-session-token"
EXPIRES = datetime(2026, 12, 15, 22, 0, 0, 123000)


def _set_cookie(token: str) -> str:
    return f"__Host-workbench_session={token}; HttpOnly; Max-Age=43200; Path=/; SameSite=Strict; Secure"


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _session(
    *, temporary: bool = False, username: str = USERNAME, crm_user_ref: str | None = None
) -> sessions.CurrentSession:
    return sessions.CurrentSession(
        session_id=1,
        account_id=2,
        tenant_id=3,
        username=username,
        role="supervisor",
        temporary_password=temporary,
        expires_at=EXPIRES,
        crm_user_ref=crm_user_ref,
    )


class FakeSessions:
    """app.workbench.sessions in memory: the tokens in force, every call, and a gate on the digests.

    `in_force` maps a token to its session. `login_outcome` and `change_result`
    are what the next login and change answer. `unavailable` makes every call
    raise SessionsUnavailable. With `gate` set, a login or a change waits on it
    while `inside`, `entered` and `most` count them.
    """

    def __init__(self):
        self.in_force: dict[str, sessions.CurrentSession] = {}
        self.calls: list[tuple[str, dict]] = []
        self.on_loop: list[bool] = []
        self.login_outcome = sessions.LOGGED_IN
        self.login_session = _session()
        self.change_result = sessions.PasswordChange(sessions.CHANGED)
        self.unavailable = False
        self.gate: threading.Event | None = None
        self.lock = threading.Lock()
        self.inside = self.entered = self.most = 0
        self.issued = 0

    def _enter(self, name: str, **args) -> None:
        with self.lock:
            self.calls.append((name, args))
            self.on_loop.append(_on_event_loop())
        if self.unavailable:
            raise sessions.SessionsUnavailable("cannot read the session (OperationalError, MySQL error 2003)")

    def _digest(self) -> None:
        if self.gate is None:
            return
        with self.lock:
            self.inside += 1
            self.entered += 1
            self.most = max(self.most, self.inside)
        try:
            assert self.gate.wait(10)
        finally:
            with self.lock:
                self.inside -= 1

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def login(self, *, slug, username, password, source, now):
        self._enter("login", slug=slug, username=username, password=password, source=source, now=now)
        self._digest()
        if self.login_outcome != sessions.LOGGED_IN:
            return sessions.LoginResult(self.login_outcome)
        with self.lock:
            self.issued += 1
            token = f"new-token-{self.issued}"
            self.in_force[token] = self.login_session
        return sessions.LoginResult(sessions.LOGGED_IN, token=token, session=self.login_session)

    def current_session(self, token, now):
        self._enter("current_session", token=token, now=now)
        return self.in_force.get(token)

    def logout(self, token, now):
        self._enter("logout", token=token, now=now)
        return self.in_force.pop(token, None) is not None

    def change_password(self, token, current_password, new_password, now):
        self._enter("change_password", token=token, current=current_password, new=new_password, now=now)
        self._digest()
        return self.change_result


@pytest.fixture
def fake(monkeypatch):
    stand_in = FakeSessions()
    for name in ("login", "current_session", "logout", "change_password"):
        monkeypatch.setattr(sessions, name, getattr(stand_in, name))
    return stand_in


def _probed(app):
    """The app, with a route behind `password_changed` as the workbench's later endpoints will be."""

    @app.get(PROBE_PATH)
    async def probe(signed: workbench.SignedIn = Depends(workbench.password_changed)):
        return {"username": signed.session.username}

    return app


@pytest.fixture
def app():
    with patch.object(settings, "workbench_enabled", True):
        return _probed(create_app())


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE_URL)


def _no_store(response):
    assert response.headers.get("cache-control") == "no-store", (response.status_code, response.text)
    return response


def _login(client, body=None, *, content=None, content_type=JSON, cookie=None, headers=None):
    sent = dict(headers or {})
    if content_type is not None:
        sent["Content-Type"] = content_type
    if cookie is not None:
        sent["Cookie"] = f"{COOKIE}={cookie}"
    if content is None:
        content = json.dumps(LOGIN if body is None else body)
    client.cookies.clear()
    return _no_store(client.post(SESSION_PATH, content=content, headers=sent))


def _call(client, method, path, *, token=None, csrf=None, body=None, content=None, content_type=JSON):
    """A request as the workbench's page makes one: its cookie, its anti-forgery header, a JSON body."""
    sent = {}
    if token is not None:
        sent["Cookie"] = f"{COOKIE}={token}"
    if csrf is not None:
        sent["X-CSRF-Token"] = csrf
    if body is not None or content is not None:
        if content_type is not None:
            sent["Content-Type"] = content_type
        if content is None:
            content = json.dumps(body)
    client.cookies.clear()
    return client.request(method, path, headers=sent, content=content)


def _change(client, body=None, *, token=TOKEN, csrf=None, **kwargs):
    csrf = auth.csrf_token(token) if csrf is None else csrf
    return _no_store(_call(client, "POST", PASSWORD_PATH, token=token, csrf=csrf, body=body or CHANGE, **kwargs))


def _detail(response) -> str:
    return response.json()["detail"]


# -- WORKBENCH_ENABLED ---------------------------------------------------------------


def test_the_workbench_is_off_by_default():
    assert Settings.model_fields["workbench_enabled"].default is False


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_off_none_of_the_four_paths_is_there(env):
    with patch.object(settings, "workbench_enabled", False), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    for method, path in (("POST", SESSION_PATH), ("GET", SESSION_PATH), ("DELETE", SESSION_PATH), ("POST", PASSWORD_PATH)):
        assert http.request(method, path).status_code == 404, (method, path)


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_on_the_four_paths_are_there_on_either_instance(env):
    with patch.object(settings, "workbench_enabled", True), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    # Each refused before the database is touched, so each answers from the route itself.
    assert _detail(_no_store(http.get(SESSION_PATH))) == "not_authenticated"
    assert _detail(_no_store(http.delete(SESSION_PATH))) == "not_authenticated"
    assert _detail(_no_store(http.post(PASSWORD_PATH))) == "not_authenticated"
    refused = _no_store(http.post(SESSION_PATH, headers={"Sec-Fetch-Site": "cross-site"}))
    assert (refused.status_code, _detail(refused)) == (403, "cross_site_request")


# -- logging in: the checks before the login -------------------------------------------


@pytest.mark.parametrize("site", ["cross-site", "Cross-Site"])
def test_a_cross_site_login_is_refused_before_anything_else(client, fake, site):
    response = _login(client, content=b"not json", content_type="text/plain", headers={"Sec-Fetch-Site": site})
    assert (response.status_code, _detail(response)) == (403, "cross_site_request")
    assert fake.calls == []


@pytest.mark.parametrize("site", [None, "same-site", "same-origin", "none"])
def test_a_login_without_the_header_or_from_the_same_site_goes_on(client, fake, site):
    response = _login(client, headers={} if site is None else {"Sec-Fetch-Site": site})
    assert response.status_code == 200
    assert fake.names() == ["login"]


@pytest.mark.parametrize(
    "content_type", [None, "text/plain", "application/x-www-form-urlencoded", "application/jsonx", "multipart/form-data"]
)
def test_a_login_that_is_not_json_is_415_before_its_body_is_read(client, fake, content_type):
    response = _login(client, content=b"x" * 5000, content_type=content_type)
    assert (response.status_code, _detail(response)) == (415, "unsupported_media_type")
    assert fake.calls == []


@pytest.mark.parametrize("content_type", ["application/json; charset=utf-8", "Application/JSON"])
def test_json_with_parameters_or_in_capitals_is_json(client, fake, content_type):
    assert _login(client, content_type=content_type).status_code == 200


def _padded(size: int) -> bytes:
    """A login body of exactly `size` bytes, padded with a field that is ignored."""
    base = json.dumps({**LOGIN, "pad": ""}).encode()
    return json.dumps({**LOGIN, "pad": "x" * (size - len(base))}).encode()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"[]",
        b'"a string"',
        b"null",
        b"\xff\xfe{",
        json.dumps({"username": USERNAME, "password": PASSWORD}).encode(),
        json.dumps({"tenant": SLUG, "password": PASSWORD}).encode(),
        json.dumps({"tenant": SLUG, "username": USERNAME}).encode(),
        json.dumps({**LOGIN, "tenant": 7}).encode(),
        json.dumps({**LOGIN, "username": None}).encode(),
        json.dumps({**LOGIN, "password": [PASSWORD]}).encode(),
        json.dumps({**LOGIN, "tenant": ""}).encode(),
        json.dumps({**LOGIN, "username": ""}).encode(),
        json.dumps({**LOGIN, "password": ""}).encode(),
        json.dumps({**LOGIN, "tenant": "a" * 65}).encode(),
        json.dumps({**LOGIN, "username": "a" * 65}).encode(),
        json.dumps({**LOGIN, "password": "p" * 257}).encode(),
        _padded(4097),
        b"[" * 4000,
    ],
)
def test_a_body_that_is_no_login_is_422_invalid_request_and_echoes_nothing(client, fake, content):
    response = _login(client, content=content)
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})
    assert PASSWORD not in response.text
    assert fake.calls == []


def test_a_body_too_long_without_a_length_is_422(client, fake):
    chunks = (b"x" * 1000 for _ in range(5))
    response = _login(client, content=chunks)
    assert (response.status_code, _detail(response)) == (422, "invalid_request")
    assert fake.calls == []


def test_the_longest_fields_and_a_body_of_4096_bytes_pass_and_other_fields_are_ignored(client, fake):
    longest = {"tenant": "t" * 64, "username": "u" * 64, "password": "p" * 256, "remember": True}
    assert _login(client, longest).status_code == 200
    assert _login(client, content=_padded(4096)).status_code == 200
    first, second = (args for name, args in fake.calls)
    assert (first["slug"], first["username"], first["password"]) == ("t" * 64, "u" * 64, "p" * 256)
    assert (second["slug"], second["username"], second["password"]) == (SLUG, USERNAME, PASSWORD)


# -- logging in: the answers -----------------------------------------------------------


def test_a_login_answers_the_session_and_sets_the_cookie(client, fake):
    response = _login(client)

    assert response.status_code == 200
    [(_, args)] = fake.calls
    assert (args["slug"], args["username"], args["password"], args["source"]) == (SLUG, USERNAME, PASSWORD, PEER)
    assert args["now"].tzinfo is None
    assert response.json() == {
        "username": USERNAME,
        "role": "supervisor",
        "must_change_password": False,
        "expires_at": EXPIRES.astimezone().isoformat(timespec="milliseconds"),
        "csrf_token": auth.csrf_token("new-token-1"),
        "crm_user_ref": None,
    }
    assert response.headers.get_list("set-cookie") == [_set_cookie("new-token-1")]
    assert "domain" not in response.headers["set-cookie"].lower()


def test_the_expiry_is_the_local_moment_with_its_offset(client, fake):
    expires_at = datetime.fromisoformat(_login(client).json()["expires_at"])
    assert expires_at.utcoffset() is not None
    assert expires_at.replace(tzinfo=None) == EXPIRES
    assert expires_at.microsecond == 123000


def test_a_login_with_a_temporary_password_must_change_it(client, fake):
    fake.login_session = _session(temporary=True)
    assert _login(client).json()["must_change_password"] is True


def test_a_locked_out_login_is_429(client, fake):
    fake.login_outcome = sessions.LOCKED_OUT
    response = _login(client)
    assert (response.status_code, _detail(response)) == (429, "login_locked")
    assert "set-cookie" not in response.headers


def test_any_other_failure_is_one_401(client, fake):
    fake.login_outcome = sessions.FAILED
    response = _login(client)
    assert (response.status_code, response.json()) == (401, {"detail": "invalid_credentials"})
    assert "set-cookie" not in response.headers


def test_the_login_runs_off_the_event_loop(client, fake):
    _login(client, cookie="old")
    assert fake.names() == ["login", "current_session"]
    assert fake.on_loop == [False, False]


def test_a_database_error_is_503_naming_nothing(client, fake):
    fake.unavailable = True
    response = _login(client)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert "MySQL" not in response.text and "Operational" not in response.text


@pytest.fixture
def unreachable(monkeypatch):
    """No usable database: MYSQL_URL empty, and no engine kept from before."""
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", "")
    yield
    tenancy_db.drop_runtime_engine()


def test_without_a_database_every_endpoint_is_503(client, unreachable):
    for response in (
        _login(client),
        _no_store(_call(client, "GET", SESSION_PATH, token=TOKEN)),
        _no_store(_call(client, "DELETE", SESSION_PATH, token=TOKEN, csrf=auth.csrf_token(TOKEN))),
        _change(client),
    ):
        assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})


# -- logging in: the earlier session ---------------------------------------------------


def test_a_login_revokes_the_session_still_in_force_it_came_with(client, fake):
    fake.in_force["old"] = _session()
    response = _login(client, cookie="old")
    assert response.status_code == 200
    assert "old" not in fake.in_force
    assert fake.names() == ["login", "current_session", "logout"]


def test_a_login_leaves_an_earlier_session_no_longer_in_force_alone(client, fake):
    assert _login(client, cookie="gone").status_code == 200
    assert fake.names() == ["login", "current_session"]


def test_a_failed_login_revokes_nothing(client, fake):
    fake.in_force["old"] = _session()
    fake.login_outcome = sessions.FAILED
    assert _login(client, cookie="old").status_code == 401
    assert "old" in fake.in_force


@pytest.mark.parametrize("error", [sessions.SessionsUnavailable("cannot log out"), RuntimeError("anything")])
def test_failing_to_revoke_the_earlier_session_is_still_a_200(client, fake, monkeypatch, error):
    fake.in_force["old"] = _session()

    def refuse(token, now):
        raise error

    monkeypatch.setattr(sessions, "logout", refuse)
    response = _login(client, cookie="old")
    assert response.status_code == 200
    assert response.headers["set-cookie"] == _set_cookie("new-token-1")


# -- the source --------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers, expected",
    [
        ([("X-Real-IP", SOURCE)], SOURCE),
        ([("X-Real-IP", "2001:db8::1")], "2001:db8::1"),
        ([("X-Real-IP", "::ffff:203.0.113.7")], "::ffff:203.0.113.7"),
        ([], PEER),
        ([("X-Real-IP", SOURCE), ("X-Real-IP", "198.51.100.1")], PEER),
        ([("X-Real-IP", "not-an-address")], PEER),
        ([("X-Real-IP", f"{SOURCE}, 198.51.100.1")], PEER),
        ([("X-Real-IP", "")], PEER),
        ([("X-Forwarded-For", SOURCE)], PEER),
    ],
)
def test_the_source_is_one_valid_x_real_ip_or_else_the_peer(client, fake, headers, expected):
    client.cookies.clear()
    response = client.post(SESSION_PATH, content=json.dumps(LOGIN), headers=[("Content-Type", JSON), *headers])
    assert response.status_code == 200
    [(_, args)] = fake.calls
    assert args["source"] == expected


def _request(headers, client) -> Request:
    return Request({"type": "http", "method": "POST", "path": "/", "headers": headers, "client": client})


def test_without_a_peer_the_source_is_unknown():
    assert workbench.source_address(_request([], None)) == "unknown"
    assert workbench.source_address(_request([(b"x-real-ip", b"bad")], None)) == "unknown"
    assert workbench.source_address(_request([(b"x-real-ip", SOURCE.encode())], None)) == SOURCE
    assert workbench.source_address(_request([], ("198.51.100.9", 4321))) == "198.51.100.9"


# -- the limits --------------------------------------------------------------------


def _until(condition, what: str, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.01)


def _in_flight(app) -> int:
    """The logins in flight; none before the first request makes the app's limits."""
    limits = getattr(app.state, workbench.LIMITS_STATE, None)
    return 0 if limits is None else limits.logins


def test_two_digests_at_once_the_others_waiting_and_the_eleventh_login_busy(app, fake):
    fake.gate = threading.Event()
    with TestClient(app, base_url=BASE_URL) as http, ThreadPoolExecutor(max_workers=10) as pool:
        waiting = [pool.submit(http.post, SESSION_PATH, content=json.dumps(LOGIN), headers={"Content-Type": JSON})
                   for _ in range(10)]
        try:
            _until(lambda: fake.entered == 2, "two digests")
            _until(lambda: _in_flight(app) == 10, "ten logins in flight")
            # The eight others wait without a thread: none has reached the service.
            assert fake.entered == 2

            busy = _no_store(http.post(SESSION_PATH, content=json.dumps(LOGIN), headers={"Content-Type": JSON}))
            assert (busy.status_code, _detail(busy)) == (503, "login_busy")
            assert fake.names().count("login") == 2
        finally:
            fake.gate.set()
        assert [future.result().status_code for future in waiting] == [200] * 10

    assert fake.most == 2
    assert fake.entered == 10
    assert _in_flight(app) == 0


def test_a_change_of_password_waits_for_the_same_two_and_is_not_counted_as_a_login(app, fake):
    fake.in_force[TOKEN] = _session()
    fake.gate = threading.Event()
    with TestClient(app, base_url=BASE_URL) as http, ThreadPoolExecutor(max_workers=11) as pool:
        logins = [pool.submit(http.post, SESSION_PATH, content=json.dumps(LOGIN), headers={"Content-Type": JSON})
                  for _ in range(10)]
        try:
            _until(lambda: _in_flight(app) == 10 and fake.entered == 2, "ten logins, two digests")
            change = pool.submit(_change, http)
            _until(lambda: "change_password" not in fake.names() and fake.names().count("current_session") == 1,
                   "the change's session read")
            time.sleep(0.3)
            # Waiting, not turned away, and not one of the ten.
            assert not change.done()
            assert "change_password" not in fake.names()
            assert _in_flight(app) == 10
        finally:
            fake.gate.set()
        assert change.result().status_code == 204
        assert [future.result().status_code for future in logins] == [200] * 10

    assert fake.most == 2
    assert fake.entered == 11


# -- the session -------------------------------------------------------------------


def test_the_session_names_the_account_its_expiry_and_its_anti_forgery_token(client, fake):
    fake.in_force[TOKEN] = _session(temporary=True)
    response = _no_store(_call(client, "GET", SESSION_PATH, token=TOKEN))
    assert response.status_code == 200
    assert response.json() == {
        "username": USERNAME,
        "role": "supervisor",
        "must_change_password": True,
        "expires_at": EXPIRES.astimezone().isoformat(timespec="milliseconds"),
        "csrf_token": auth.csrf_token(TOKEN),
        "crm_user_ref": None,
    }
    assert fake.on_loop == [False]


# -- the account's own CRM user (CHAT-TASK-126) ----------------------------------------

CRM_USER = "0b6a3f7e-2c1d-4e5f-8a9b-1c2d3e4f5a6b"


def test_a_session_must_be_given_its_crm_user():
    given = dict(session_id=1, account_id=2, tenant_id=3, username=USERNAME, role="agent",
                 temporary_password=False, expires_at=EXPIRES)
    with pytest.raises(TypeError):
        sessions.CurrentSession(**given)
    assert sessions.CurrentSession(**given, crm_user_ref=None).crm_user_ref is None


def test_the_repr_of_a_session_does_not_name_its_crm_user():
    session = _session(crm_user_ref=CRM_USER)
    for text in (repr(session), str(session)):
        assert CRM_USER not in text
        assert "crm_user_ref" not in text


@pytest.mark.parametrize("temporary", [False, True])
@pytest.mark.parametrize("crm_user_ref", [None, CRM_USER])
def test_the_login_and_the_session_give_the_accounts_own_crm_user(client, fake, temporary, crm_user_ref):
    fake.login_session = _session(temporary=temporary, crm_user_ref=crm_user_ref)
    fake.in_force[TOKEN] = fake.login_session

    logged_in = _login(client)
    current = _no_store(_call(client, "GET", SESSION_PATH, token=TOKEN))

    assert logged_in.status_code == current.status_code == 200
    for response, token in ((logged_in, "new-token-1"), (current, TOKEN)):
        assert response.json() == {
            "username": USERNAME,
            "role": "supervisor",
            "must_change_password": temporary,
            "expires_at": EXPIRES.astimezone().isoformat(timespec="milliseconds"),
            "csrf_token": auth.csrf_token(token),
            "crm_user_ref": crm_user_ref,
        }


def test_the_crm_user_is_given_as_stored(client, fake):
    # Byte for byte: neither trimmed nor lowercased.
    stored = "CRM-User_01~!"
    fake.in_force[TOKEN] = _session(crm_user_ref=stored)
    assert _call(client, "GET", SESSION_PATH, token=TOKEN).json()["crm_user_ref"] == stored


def test_the_crm_user_goes_into_no_log(client, fake, caplog):
    caplog.set_level("DEBUG")
    fake.login_session = fake.in_force[TOKEN] = _session(crm_user_ref=CRM_USER)
    assert _call(client, "GET", SESSION_PATH, token=TOKEN).status_code == 200
    assert _login(client, cookie=TOKEN).status_code == 200
    assert CRM_USER not in caplog.text


@pytest.mark.parametrize("token", [None, "", "unknown-token"])
def test_without_a_session_in_force_it_is_401(client, fake, token):
    response = _no_store(_call(client, "GET", SESSION_PATH, token=token))
    assert (response.status_code, _detail(response)) == (401, "not_authenticated")


# -- logging out -------------------------------------------------------------------


def test_logging_out_revokes_the_session_and_clears_the_cookie(client, fake):
    fake.in_force[TOKEN] = _session()
    response = _no_store(_call(client, "DELETE", SESSION_PATH, token=TOKEN, csrf=auth.csrf_token(TOKEN)))
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers.get_list("set-cookie") == [SET_COOKIE_CLEARED]
    assert TOKEN not in fake.in_force
    assert fake.on_loop == [False, False]


@pytest.mark.parametrize("csrf", [None, "", "wrong", auth.csrf_token("another-token"), auth.session_token_hash(TOKEN)])
def test_logging_out_without_the_right_anti_forgery_header_is_403(client, fake, csrf):
    fake.in_force[TOKEN] = _session()
    response = _no_store(_call(client, "DELETE", SESSION_PATH, token=TOKEN, csrf=csrf))
    assert (response.status_code, _detail(response)) == (403, "csrf_failed")
    assert TOKEN in fake.in_force


def test_logging_out_without_a_session_is_401_before_the_header_is_looked_at(client, fake):
    response = _no_store(_call(client, "DELETE", SESSION_PATH, token="unknown-token", csrf="wrong"))
    assert (response.status_code, _detail(response)) == (401, "not_authenticated")


# -- changing one's password ---------------------------------------------------------


def test_changing_the_password_passes_the_token_and_both_passwords(client, fake):
    fake.in_force[TOKEN] = _session()
    response = _change(client)
    assert response.status_code == 204
    assert response.content == b""
    assert "set-cookie" not in response.headers
    name, args = fake.calls[-1]
    assert (name, args["token"], args["current"], args["new"]) == ("change_password", TOKEN, PASSWORD, NEW_PASSWORD)
    assert args["now"].tzinfo is None
    assert fake.on_loop == [False, False]


@pytest.mark.parametrize(
    "result, status, code, clears",
    [
        (sessions.PasswordChange(sessions.WRONG_PASSWORD), 403, "bad_current_password", False),
        (sessions.PasswordChange(sessions.WRONG_PASSWORD_REVOKED), 401, "not_authenticated", True),
        (sessions.PasswordChange(sessions.NO_SESSION), 401, "not_authenticated", True),
        (sessions.PasswordChange(sessions.NEW_PASSWORD_REFUSED, auth.TOO_SHORT), 422, "weak_password", False),
        # Bound to a CRM user (CHAT-TASK-097).
        (sessions.PasswordChange(sessions.NO_PASSWORD), 403, "password_not_used", False),
    ],
)
def test_what_a_change_of_password_answers(client, fake, result, status, code, clears):
    fake.in_force[TOKEN] = _session()
    fake.change_result = result
    response = _change(client)
    assert (response.status_code, response.json()) == (status, {"detail": code})
    assert response.headers.get_list("set-cookie") == ([SET_COOKIE_CLEARED] if clears else [])


def test_a_change_without_a_session_is_401_before_anything_else(client, fake):
    response = _change(client, token="unknown-token", csrf="wrong", content=b"x", content_type="text/plain")
    assert (response.status_code, _detail(response)) == (401, "not_authenticated")
    assert fake.names() == ["current_session"]


def test_a_change_without_the_anti_forgery_header_is_403_before_its_body(client, fake):
    fake.in_force[TOKEN] = _session()
    response = _change(client, csrf="wrong", content=b"x", content_type="text/plain")
    assert (response.status_code, _detail(response)) == (403, "csrf_failed")
    assert "change_password" not in fake.names()


def test_a_change_that_is_not_json_is_415(client, fake):
    fake.in_force[TOKEN] = _session()
    response = _change(client, content=b"x" * 5000, content_type="text/plain")
    assert (response.status_code, _detail(response)) == (415, "unsupported_media_type")
    assert "change_password" not in fake.names()


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        json.dumps({"current_password": PASSWORD}).encode(),
        json.dumps({"new_password": NEW_PASSWORD}).encode(),
        json.dumps({**CHANGE, "current_password": 12}).encode(),
        json.dumps({**CHANGE, "new_password": ""}).encode(),
        json.dumps({**CHANGE, "current_password": "p" * 257}).encode(),
        json.dumps({**CHANGE, "new_password": "p" * 257}).encode(),
        json.dumps({**CHANGE, "pad": "x" * 4096}).encode(),
    ],
)
def test_a_body_that_is_no_change_is_422_invalid_request(client, fake, content):
    fake.in_force[TOKEN] = _session()
    response = _change(client, content=content)
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})
    assert PASSWORD not in response.text and NEW_PASSWORD not in response.text
    assert "change_password" not in fake.names()


def test_a_change_ignores_other_fields(client, fake):
    fake.in_force[TOKEN] = _session()
    assert _change(client, {**CHANGE, "confirm": NEW_PASSWORD}).status_code == 204


# -- a temporary password ------------------------------------------------------------


def test_with_a_temporary_password_another_workbench_endpoint_is_403(client, fake):
    fake.in_force[TOKEN] = _session(temporary=True)
    response = _no_store(_call(client, "GET", PROBE_PATH, token=TOKEN))
    assert (response.status_code, response.json()) == (403, {"detail": "password_change_required"})


def test_with_a_password_of_ones_own_another_workbench_endpoint_is_open(client, fake):
    fake.in_force[TOKEN] = _session()
    response = _call(client, "GET", PROBE_PATH, token=TOKEN)
    assert (response.status_code, response.json()) == (200, {"username": USERNAME})


def test_without_a_session_another_workbench_endpoint_is_401(client, fake):
    response = _no_store(_call(client, "GET", PROBE_PATH))
    assert (response.status_code, _detail(response)) == (401, "not_authenticated")


def test_with_a_temporary_password_the_four_endpoints_are_open(client, fake):
    fake.in_force[TOKEN] = _session(temporary=True)
    assert _call(client, "GET", SESSION_PATH, token=TOKEN).status_code == 200
    assert _change(client).status_code == 204
    assert _call(client, "DELETE", SESSION_PATH, token=TOKEN, csrf=auth.csrf_token(TOKEN)).status_code == 204
    assert _login(client).status_code == 200


# -- against a database --------------------------------------------------------------


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url


def _account(url, digest, **overrides) -> int:
    conn = raw(url)
    try:
        tenant = insert(conn, "tenant", tenant_row(SLUG))
        return insert(conn, "workbench_account", account_row(tenant, USERNAME, password_hash=digest, **overrides))
    finally:
        conn.close()


@pytest.fixture
def alice(database, digest):
    """The database's url, with alice in an active tenant and a password of her own."""
    _account(database, digest)
    return database


def _token(response) -> str:
    cookie = response.headers["set-cookie"]
    prefix = f"{COOKIE}="
    assert cookie.startswith(prefix)
    return cookie[len(prefix):].split(";", 1)[0]


def _outcomes(url) -> list[str]:
    return [outcome for (outcome,) in _select(url, "SELECT outcome FROM workbench_login_attempt ORDER BY id")]


@pytest.mark.integration
def test_logging_in_reading_the_session_and_logging_out(alice, client):
    logged_in = _login(client, headers={"X-Real-IP": SOURCE})
    assert logged_in.status_code == 200
    token = _token(logged_in)
    assert logged_in.json()["csrf_token"] == auth.csrf_token(token)
    assert logged_in.json()["must_change_password"] is False
    # A password of its own: bound to no CRM user.
    assert "crm_user_ref" in logged_in.json() and logged_in.json()["crm_user_ref"] is None
    [(source_key, expires_at)] = _select(
        alice,
        "SELECT a.source_key, s.expires_at FROM workbench_login_attempt a"
        " JOIN workbench_session s ON s.account_id = a.account_id",
    )
    assert source_key == sessions.source_key(SOURCE)
    assert datetime.fromisoformat(logged_in.json()["expires_at"]) == expires_at.astimezone()

    current = _no_store(_call(client, "GET", SESSION_PATH, token=token))
    assert current.json() == logged_in.json()

    assert _call(client, "DELETE", SESSION_PATH, token=token, csrf=auth.csrf_token(token)).status_code == 204
    assert _call(client, "GET", SESSION_PATH, token=token).status_code == 401


@pytest.mark.integration
def test_the_checks_before_the_login_write_no_login_record(alice, client):
    assert _login(client, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert _login(client, content_type="text/plain").status_code == 415
    assert _login(client, {**LOGIN, "password": 1}).status_code == 422
    assert _outcomes(alice) == []

    assert _detail(_login(client, {**LOGIN, "password": "a wrong password"})) == "invalid_credentials"
    assert _detail(_login(client, {**LOGIN, "username": "nobody"})) == "invalid_credentials"
    assert _detail(_login(client, {**LOGIN, "tenant": "no-such-tenant"})) == "invalid_credentials"
    assert _outcomes(alice) == ["bad_password", "unknown_user", "unknown_user"]


@pytest.mark.integration
def test_ten_failures_from_the_source_for_the_username_lock_out(alice, client):
    normalized = sessions.normalize_source(SOURCE)
    row = (
        datetime.now() - timedelta(minutes=1),
        sessions.throttle_key(normalized, SLUG, USERNAME),
        sessions.source_key(normalized),
        "bad_password",
    )
    conn = raw(alice)
    try:
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO workbench_login_attempt (occurred_at, throttle_key, source_key, outcome)"
                " VALUES (%s, %s, %s, %s)",
                [row] * 10,
            )
    finally:
        conn.close()

    locked = _login(client, headers={"X-Real-IP": SOURCE})
    assert (locked.status_code, _detail(locked)) == (429, "login_locked")
    assert _outcomes(alice)[-1] == "locked"
    # Another source is not locked out.
    assert _login(client, headers={"X-Real-IP": "198.51.100.1"}).status_code == 200


@pytest.mark.integration
def test_a_new_login_revokes_the_session_it_came_with(alice, client):
    first = _token(_login(client))
    second = _token(_login(client, cookie=first))
    assert _call(client, "GET", SESSION_PATH, token=first).status_code == 401
    assert _call(client, "GET", SESSION_PATH, token=second).status_code == 200


@pytest.mark.integration
def test_a_temporary_password_opens_only_the_four_until_it_is_changed(database, digest, app):
    _account(database, digest, temp_password_expires_at=datetime.now() + timedelta(hours=72))
    client = TestClient(app, base_url=BASE_URL)

    logged_in = _login(client)
    assert logged_in.json()["must_change_password"] is True
    assert logged_in.json()["crm_user_ref"] is None
    token = _token(logged_in)
    assert _detail(_call(client, "GET", PROBE_PATH, token=token)) == "password_change_required"

    assert _change(client, token=token).status_code == 204

    assert _call(client, "GET", PROBE_PATH, token=token).json() == {"username": USERNAME}
    assert _call(client, "GET", SESSION_PATH, token=token).json()["must_change_password"] is False
    assert _call(client, "GET", SESSION_PATH, token=token).json()["crm_user_ref"] is None
    assert _login(client).status_code == 401
    assert _login(client, {**LOGIN, "password": NEW_PASSWORD}).status_code == 200


@pytest.mark.integration
def test_the_fifth_wrong_current_password_revokes_the_session(alice, client):
    token = _token(_login(client))
    wrong = {"current_password": "not the password", "new_password": NEW_PASSWORD}
    for _ in range(4):
        assert _detail(_change(client, wrong, token=token)) == "bad_current_password"

    revoked = _change(client, wrong, token=token)

    assert (revoked.status_code, _detail(revoked)) == (401, "not_authenticated")
    assert revoked.headers.get_list("set-cookie") == [SET_COOKIE_CLEARED]
    assert _call(client, "GET", SESSION_PATH, token=token).status_code == 401


@pytest.mark.integration
@pytest.mark.parametrize("new_password", ["too short", "p" * 129])
def test_a_new_password_that_cannot_be_set_is_422_weak_password(alice, client, new_password):
    token = _token(_login(client))
    response = _change(client, {"current_password": PASSWORD, "new_password": new_password}, token=token)
    assert (response.status_code, _detail(response)) == (422, "weak_password")
    assert _login(client).status_code == 200
