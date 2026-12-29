"""Logging in to the workbench from the CRM, the endpoint (CHAT-TASK-097).

DESIGN_CRM_LINK.md 0.3 sections 5, 6.2 steps 3 to 6 and 7. The unit tests put
stand-ins for app.workbench.crm_login, sessions and views.one behind
`POST /api/workbench/session/crm`, so what is checked is the order of the
checks, the keys, the answers, the cookie and the conversation to open; the
tests marked `integration` log in against an empty database migrated to head,
with a tenant whose channel is linked to the CRM written straight in. Tokens
are signed with the standard library (test_workbench_crm_login.py's `sign`),
the keys plainly fake; Redis is that file's stand-in. Addresses and names are
plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app import instance
from app.config import Settings, settings
from app.main import create_app
from app.routers import workbench
from app.tenancy import db as tenancy_db
from app.workbench import auth, crm_login, sessions, views
from tests.test_audit_tenant_migration import _select
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    raw,
    settings_row,
    tenant_row,
)
from tests.test_workbench_api import (
    BASE_URL,
    COOKIE,
    EXPIRES,
    JSON,
    PEER,
    FakeSessions,
    _detail,
    _no_store,
    _on_event_loop,
    _session,
    _set_cookie,
)
from tests.test_workbench_crm_login import (
    CURRENT_KEY,
    JTI,
    PREVIOUS_KEY,
    SLUG,
    SUB,
    UNIX,
    FakeRedis,
    claims,
    sign,
)

CRM_PATH = "/api/workbench/session/crm"
SESSION_PATH = "/api/workbench/session"
PASSWORD_PATH = "/api/workbench/password"
LIST_PATH = "/api/workbench/conversations"
SOURCE = "203.0.113.7"
# The token the unit tests send: its contents are the stand-in's business.
TOKEN_TEXT = "a.crm-token-QX7.signed"
SEEN = 501


def _described(token: str, session: sessions.CurrentSession) -> dict:
    """What `GET /session` answers for `session`."""
    return {
        "username": session.username,
        "role": session.role,
        "must_change_password": session.temporary_password,
        "expires_at": session.expires_at.astimezone().isoformat(timespec="milliseconds"),
        "csrf_token": auth.csrf_token(token),
        "crm_user_ref": session.crm_user_ref,
    }


class FakeCrmLogin:
    """crm_login.login in memory: every call, and what the next one answers.

    `outcome` is the next login's; logged in, its session is `session` and its
    conversation `conversation_id`. `unavailable` makes it raise
    SessionsUnavailable.
    """

    def __init__(self, sessions_stand_in: FakeSessions):
        self.sessions = sessions_stand_in
        self.calls: list[dict] = []
        self.on_loop: list[bool] = []
        self.outcome = sessions.LOGGED_IN
        self.session = _session(username="carl", crm_user_ref=SUB)
        self.conversation_id: int | None = SEEN
        self.unavailable = False
        self.issued = 0

    def login(self, *, token, keys, source, now, unix_now):
        self.calls.append({"token": token, "keys": keys, "source": source, "now": now, "unix_now": unix_now})
        self.on_loop.append(_on_event_loop())
        if self.unavailable:
            raise sessions.SessionsUnavailable("cannot log in from the CRM (OperationalError, MySQL error 2003)")
        if self.outcome != sessions.LOGGED_IN:
            return crm_login.CrmLoginResult(self.outcome)
        self.issued += 1
        token = f"crm-token-{self.issued}"
        self.sessions.in_force[token] = self.session
        return crm_login.CrmLoginResult(
            sessions.LOGGED_IN, token=token, session=self.session, conversation_id=self.conversation_id
        )


class FakeOne:
    """views.one in memory: SEEN is seen, any other id is not; `error` makes it raise."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.on_loop: list[bool] = []
        self.error: Exception | None = None

    def __call__(self, viewer, conversation_id, *, now):
        self.calls.append((viewer, conversation_id, now))
        self.on_loop.append(_on_event_loop())
        if self.error is not None:
            raise self.error
        if conversation_id != SEEN:
            return None
        return type("Summary", (), {"id": conversation_id})()


@pytest.fixture
def fake_sessions(monkeypatch):
    stand_in = FakeSessions()
    for name in ("login", "current_session", "logout", "change_password"):
        monkeypatch.setattr(sessions, name, getattr(stand_in, name))
    return stand_in


@pytest.fixture
def fake(monkeypatch, fake_sessions):
    stand_in = FakeCrmLogin(fake_sessions)
    monkeypatch.setattr(crm_login, "login", stand_in.login)
    return stand_in


@pytest.fixture
def one(monkeypatch):
    stand_in = FakeOne()
    monkeypatch.setattr(views, "one", stand_in)
    return stand_in


@pytest.fixture
def keys():
    with (
        patch.object(settings, "crm_login_secret", CURRENT_KEY),
        patch.object(settings, "crm_login_secret_previous", PREVIOUS_KEY),
    ):
        yield


@pytest.fixture
def app():
    with patch.object(settings, "workbench_enabled", True):
        return create_app()


@pytest.fixture
def client(app):
    return TestClient(app, base_url=BASE_URL)


def _crm(client, body=None, *, content=None, content_type=JSON, cookie=None, headers=None):
    """`POST /session/crm` as the workbench's page sends it, by default with TOKEN_TEXT."""
    sent = dict(headers or {})
    if content_type is not None:
        sent["Content-Type"] = content_type
    if cookie is not None:
        sent["Cookie"] = f"{COOKIE}={cookie}"
    if content is None:
        content = json.dumps({"token": TOKEN_TEXT} if body is None else body)
    client.cookies.clear()
    return _no_store(client.post(CRM_PATH, content=content, headers=sent))


# -- the settings and the path ---------------------------------------------------------


def test_both_keys_are_empty_by_default():
    assert Settings.model_fields["crm_login_secret"].default == ""
    assert Settings.model_fields["crm_login_secret_previous"].default == ""


@pytest.mark.parametrize(
    "current, previous, expected",
    [
        (CURRENT_KEY, PREVIOUS_KEY, [CURRENT_KEY, PREVIOUS_KEY]),
        (CURRENT_KEY, "", [CURRENT_KEY]),
        ("", PREVIOUS_KEY, []),
        ("", "", []),
    ],
    ids=["both", "current-only", "previous-only", "neither"],
)
def test_the_keys_are_the_current_one_and_the_previous_one_beside_it(client, fake, one, current, previous, expected):
    with (
        patch.object(settings, "crm_login_secret", current),
        patch.object(settings, "crm_login_secret_previous", previous),
    ):
        assert workbench.crm_login_keys() == expected
        _crm(client)
    assert fake.calls[-1]["keys"] == expected


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_off_the_path_is_not_there(env):
    with patch.object(settings, "workbench_enabled", False), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    assert http.post(CRM_PATH).status_code == 404


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_on_the_path_is_there_on_either_instance(env):
    with patch.object(settings, "workbench_enabled", True), patch.object(settings, "chatbot_env", env):
        http = TestClient(create_app(), base_url=BASE_URL)
    refused = _no_store(http.post(CRM_PATH, headers={"Sec-Fetch-Site": "cross-site"}))
    assert (refused.status_code, _detail(refused)) == (403, "cross_site_request")


# -- the checks before the login ---------------------------------------------------------


@pytest.mark.parametrize("site", ["cross-site", "Cross-Site"])
def test_a_cross_site_request_is_refused_before_anything_else(client, fake, site):
    response = _crm(client, content=b"not json", content_type="text/plain", headers={"Sec-Fetch-Site": site})
    assert (response.status_code, _detail(response)) == (403, "cross_site_request")
    assert fake.calls == []


@pytest.mark.parametrize("site", [None, "same-site", "same-origin", "none"])
def test_without_the_header_or_from_the_same_site_it_goes_on(client, fake, one, site):
    response = _crm(client, headers={} if site is None else {"Sec-Fetch-Site": site})
    assert response.status_code == 200
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "content_type", [None, "text/plain", "application/x-www-form-urlencoded", "application/jsonx", "multipart/form-data"]
)
def test_not_json_is_415_before_the_body_is_read(client, fake, content_type):
    response = _crm(client, content=b"x" * 5000, content_type=content_type)
    assert (response.status_code, _detail(response)) == (415, "unsupported_media_type")
    assert fake.calls == []


def _padded(size: int) -> bytes:
    """A body of exactly `size` bytes, padded with a field that is ignored."""
    base = json.dumps({"token": TOKEN_TEXT, "pad": ""}).encode()
    return json.dumps({"token": TOKEN_TEXT, "pad": "x" * (size - len(base))}).encode()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"[]",
        b'"a string"',
        b"null",
        b"\xff\xfe{",
        b"{}",
        json.dumps({"tokens": TOKEN_TEXT}).encode(),
        json.dumps({"token": None}).encode(),
        json.dumps({"token": 7}).encode(),
        json.dumps({"token": True}).encode(),
        json.dumps({"token": [TOKEN_TEXT]}).encode(),
        json.dumps({"token": {"value": TOKEN_TEXT}}).encode(),
        json.dumps({"token": ""}).encode(),
        _padded(4097),
        b"[" * 4000,
    ],
)
def test_a_body_that_is_no_token_is_422_and_echoes_nothing(client, fake, content):
    response = _crm(client, content=content)
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})
    assert "QX7" not in response.text
    assert fake.calls == []


def test_a_body_too_long_without_a_length_is_422(client, fake):
    response = _crm(client, content=(b"x" * 1000 for _ in range(5)))
    assert (response.status_code, _detail(response)) == (422, "invalid_request")
    assert fake.calls == []


def test_a_body_of_4096_bytes_and_other_fields_pass(client, fake, one):
    assert _crm(client, content=_padded(4096)).status_code == 200
    longest = "t" * (4096 - len(json.dumps({"token": ""})))
    assert _crm(client, {"token": longest}).status_code == 200
    assert [call["token"] for call in fake.calls] == [TOKEN_TEXT, longest]


# -- the answers ---------------------------------------------------------------------------


def test_a_login_answers_the_session_and_the_conversation_and_sets_the_cookie(client, fake, one, keys):
    response = _crm(client)

    assert response.status_code == 200
    [call] = fake.calls
    assert (call["token"], call["keys"], call["source"]) == (TOKEN_TEXT, [CURRENT_KEY, PREVIOUS_KEY], PEER)
    assert call["now"].tzinfo is None
    assert isinstance(call["unix_now"], float)
    assert response.json() == {**_described("crm-token-1", fake.session), "open_conversation": SEEN}
    assert response.json()["expires_at"] == EXPIRES.astimezone().isoformat(timespec="milliseconds")
    assert response.json()["crm_user_ref"] == SUB
    assert response.headers.get_list("set-cookie") == [_set_cookie("crm-token-1")]
    assert "domain" not in response.headers["set-cookie"].lower()


def test_the_answer_is_get_sessions_and_the_conversation(client, fake, one):
    logged_in = _crm(client).json()
    client.cookies.clear()
    current = client.get(SESSION_PATH, headers={"Cookie": f"{COOKIE}=crm-token-1"}).json()
    assert logged_in == {**current, "open_conversation": SEEN}


@pytest.mark.parametrize("temporary", [False, True])
def test_the_answer_gives_the_accounts_own_crm_user_and_nothing_else_changes(client, fake, one, temporary):
    fake.session = _session(username="carl", temporary=temporary, crm_user_ref=SUB)
    response = _crm(client)
    assert response.json() == {
        "username": "carl",
        "role": "supervisor",
        "must_change_password": temporary,
        "expires_at": EXPIRES.astimezone().isoformat(timespec="milliseconds"),
        "csrf_token": auth.csrf_token("crm-token-1"),
        "crm_user_ref": SUB,
        "open_conversation": SEEN,
    }


def test_the_crm_user_goes_into_no_log(client, fake, one, caplog):
    caplog.set_level(logging.DEBUG)
    one.error = RuntimeError("anything")
    assert _crm(client, cookie="gone").status_code == 200
    assert SUB not in caplog.text


def test_the_source_is_the_logins(client, fake, one):
    _crm(client, headers={"X-Real-IP": SOURCE})
    assert fake.calls[-1]["source"] == SOURCE


def test_a_locked_out_login_is_429(client, fake):
    fake.outcome = sessions.LOCKED_OUT
    response = _crm(client)
    assert (response.status_code, response.json()) == (429, {"detail": "login_locked"})
    assert "set-cookie" not in response.headers


def test_any_failure_is_the_password_logins_401(client, fake, fake_sessions):
    fake.outcome = sessions.FAILED
    fake_sessions.login_outcome = sessions.FAILED
    response = _crm(client)
    client.cookies.clear()
    by_password = client.post(
        SESSION_PATH,
        content=json.dumps({"tenant": SLUG, "username": "carl", "password": "not the password"}),
        headers={"Content-Type": JSON},
    )
    assert (response.status_code, response.json()) == (401, {"detail": "invalid_credentials"})
    assert (response.status_code, response.content) == (by_password.status_code, by_password.content)
    assert "set-cookie" not in response.headers


def test_a_database_error_is_503_naming_nothing(client, fake):
    fake.unavailable = True
    response = _crm(client)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert "MySQL" not in response.text and "Operational" not in response.text


@pytest.fixture
def unreachable(monkeypatch):
    """No usable database: MYSQL_URL empty, and no engine kept from before."""
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", "")
    yield
    tenancy_db.drop_runtime_engine()


def test_without_a_database_it_is_503(client, unreachable, keys):
    response = _crm(client, {"token": sign()})
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})


def test_it_runs_off_the_event_loop(client, fake, fake_sessions, one):
    fake_sessions.in_force["old"] = _session()
    _crm(client, cookie="old")
    assert fake.on_loop == [False]
    assert one.on_loop == [False]
    assert not any(fake_sessions.on_loop)


def test_it_is_no_digest_and_no_login_in_flight(app, fake, one):
    limits = workbench._Limits()
    limits.logins = workbench.LOGINS_IN_FLIGHT
    setattr(app.state, workbench.LIMITS_STATE, limits)
    response = _crm(TestClient(app, base_url=BASE_URL))
    assert response.status_code == 200
    assert limits.logins == workbench.LOGINS_IN_FLIGHT
    assert limits.digests._value == workbench.DIGESTS_AT_ONCE


def test_it_wants_no_anti_forgery_header(client, fake, one):
    assert _crm(client, headers={"X-CSRF-Token": "wrong"}).status_code == 200
    assert _crm(client).status_code == 200


# -- the conversation to open ---------------------------------------------------------------


def test_the_conversation_is_read_for_the_account_logged_in(client, fake, one):
    _crm(client)
    [(viewer, conversation_id, now)] = one.calls
    assert viewer == views.Viewer(fake.session.tenant_id, fake.session.account_id, fake.session.role)
    assert conversation_id == SEEN and now.tzinfo is None


def test_a_conversation_not_seen_is_null(client, fake, one):
    fake.conversation_id = 8
    response = _crm(client)
    assert response.status_code == 200
    assert response.json()["open_conversation"] is None
    assert response.headers["set-cookie"] == _set_cookie("crm-token-1")


def test_no_conversation_named_is_null_and_nothing_read(client, fake, one):
    fake.conversation_id = None
    response = _crm(client)
    assert response.status_code == 200
    assert response.json()["open_conversation"] is None
    assert one.calls == []


@pytest.mark.parametrize(
    "error", [views.ViewsUnavailable("cannot read the conversation's summary"), RuntimeError("anything")]
)
def test_failing_to_read_the_conversation_is_null_and_still_a_login(client, fake, one, caplog, error):
    one.error = error
    response = _crm(client)
    assert response.status_code == 200
    assert response.json()["open_conversation"] is None
    assert response.headers["set-cookie"] == _set_cookie("crm-token-1")
    assert "anything" not in caplog.text


# -- the earlier session ---------------------------------------------------------------------


def test_a_login_revokes_the_session_still_in_force_it_came_with(client, fake, fake_sessions, one):
    fake_sessions.in_force["old"] = _session()
    assert _crm(client, cookie="old").status_code == 200
    assert "old" not in fake_sessions.in_force
    assert fake_sessions.names() == ["current_session", "logout"]


def test_a_login_leaves_an_earlier_session_no_longer_in_force_alone(client, fake, fake_sessions, one):
    assert _crm(client, cookie="gone").status_code == 200
    assert fake_sessions.names() == ["current_session"]


def test_a_failed_login_revokes_nothing(client, fake, fake_sessions):
    fake_sessions.in_force["old"] = _session()
    fake.outcome = sessions.FAILED
    assert _crm(client, cookie="old").status_code == 401
    assert "old" in fake_sessions.in_force and fake_sessions.calls == []


@pytest.mark.parametrize("error", [sessions.SessionsUnavailable("cannot log out"), RuntimeError("anything")])
def test_failing_to_revoke_the_earlier_session_is_still_a_login(client, fake, fake_sessions, one, monkeypatch, error):
    fake_sessions.in_force["old"] = _session()

    def refuse(token, now):
        raise error

    monkeypatch.setattr(sessions, "logout", refuse)
    response = _crm(client, cookie="old")
    assert response.status_code == 200
    assert response.headers["set-cookie"] == _set_cookie("crm-token-1")
    assert response.json()["open_conversation"] == SEEN


# -- against a database ----------------------------------------------------------------------


PASSWORD = "correct horse battery"
OTHER_SUB = "7c1e2d3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"


@pytest.fixture
def redis(monkeypatch):
    stand_in = FakeRedis()
    crm_login.reset()
    monkeypatch.setattr(crm_login, "_client_factory", lambda url: stand_in)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield stand_in
    crm_login.reset()


@pytest.fixture
def database(mysql_url, monkeypatch, redis, keys):
    """The url of an empty database migrated to head, which the runtime engine reads; tokens checked at UNIX."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(workbench, "unix_now", lambda: float(UNIX))
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


class World:
    """carl, bound to SUB, and alice, with a password, in a tenant with a channel linked to the CRM.

    `owned` is a conversation carl owns; `others` one another CRM user owns.
    """

    def __init__(self, url):
        self.url = url
        conn = raw(url)
        try:
            app = insert(conn, "meta_app", meta_app_row())
            self.tenant = insert(conn, "tenant", tenant_row(SLUG, default_handover="workbench"))
            linked = insert(conn, "channel", channel_row(self.tenant, app, "111", handover="workbench", crm_linked=1))
            insert(conn, "assignment_settings", settings_row(self.tenant))
            self.carl = insert(
                conn,
                "workbench_account",
                account_row(self.tenant, "carl", password_hash=None, crm_user_ref=SUB),
            )
            self.alice = insert(
                conn, "workbench_account", account_row(self.tenant, "alice", password_hash=auth.hash_password(PASSWORD))
            )
            recent = datetime.now() - timedelta(minutes=1)
            self.owned = insert(
                conn,
                "customer_conversation",
                conversation_row(self.tenant, linked, "60100000001", crm_owner_ref=SUB, updated_at=recent),
            )
            self.others = insert(
                conn,
                "customer_conversation",
                conversation_row(self.tenant, linked, "60100000002", crm_owner_ref=OTHER_SUB, updated_at=recent),
            )
            conn.commit()
        finally:
            conn.close()


@pytest.fixture
def world(database) -> World:
    return World(database)


def _token(response) -> str:
    cookie = response.headers["set-cookie"]
    prefix = f"{COOKIE}="
    assert cookie.startswith(prefix)
    return cookie[len(prefix):].split(";", 1)[0]


def _outcomes(url) -> list[str]:
    return [outcome for (outcome,) in _select(url, "SELECT outcome FROM workbench_login_attempt ORDER BY id")]


def _get(client, path, token, **kwargs):
    client.cookies.clear()
    return _no_store(client.get(path, headers={"Cookie": f"{COOKIE}={token}"}, **kwargs))


def _password_login(client) -> str:
    client.cookies.clear()
    response = client.post(
        SESSION_PATH,
        content=json.dumps({"tenant": SLUG, "username": "alice", "password": PASSWORD}),
        headers={"Content-Type": JSON},
    )
    assert response.status_code == 200
    return _token(response)


@pytest.mark.integration
def test_logging_in_from_the_crm_then_reading_the_session_and_the_list(world, client):
    logged_in = _crm(client, {"token": sign(claims(conv=str(world.owned)))}, headers={"X-Real-IP": SOURCE})

    assert logged_in.status_code == 200
    token = _token(logged_in)
    assert logged_in.headers.get_list("set-cookie") == [_set_cookie(token)]
    assert logged_in.json()["open_conversation"] == world.owned
    assert logged_in.json()["csrf_token"] == auth.csrf_token(token)
    assert (logged_in.json()["username"], logged_in.json()["role"]) == ("carl", "agent")
    assert logged_in.json()["must_change_password"] is False
    assert logged_in.json()["crm_user_ref"] == SUB

    current = _get(client, SESSION_PATH, token)
    assert current.status_code == 200
    assert {**current.json(), "open_conversation": world.owned} == logged_in.json()
    assert current.json()["crm_user_ref"] == SUB
    listed = _get(client, LIST_PATH, token)
    assert listed.status_code == 200
    assert [summary["id"] for summary in listed.json()["conversations"]] == [world.owned]
    assert _get(client, f"{LIST_PATH}/{world.owned}", token).status_code == 200

    [(account_id, source_key, outcome)] = _select(
        world.url, "SELECT account_id, source_key, outcome FROM workbench_login_attempt"
    )
    assert (account_id, source_key, outcome) == (world.carl, sessions.source_key(SOURCE), "success")
    [(expires_at,)] = _select(world.url, "SELECT expires_at FROM workbench_session")
    assert datetime.fromisoformat(logged_in.json()["expires_at"]) == expires_at.astimezone()


@pytest.mark.integration
def test_the_conversation_to_open_seen_not_seen_or_not_named(world, client):
    seen = _crm(client, {"token": sign(claims(conv=world.owned, jti="jti-seen"))})
    others = _crm(client, {"token": sign(claims(conv=str(world.others), jti="jti-others"))})
    missing = _crm(client, {"token": sign(claims(conv=str(2**63 - 1), jti="jti-missing"))})
    unnamed = _crm(client, {"token": sign(claims(conv=None, jti="jti-unnamed"))})

    assert seen.json()["open_conversation"] == world.owned
    for response in (others, missing, unnamed):
        assert response.status_code == 200
        assert response.json()["open_conversation"] is None
        assert _get(client, SESSION_PATH, _token(response)).status_code == 200
    assert _outcomes(world.url) == ["success"] * 4


@pytest.mark.integration
def test_failing_to_read_the_conversation_still_logs_in(world, client, monkeypatch):
    def failing(*args, **kwargs):
        raise views.ViewsUnavailable("cannot read the conversation's summary (OperationalError, MySQL error 2013)")

    monkeypatch.setattr(views, "one", failing)
    response = _crm(client, {"token": sign(claims(conv=str(world.owned)))})

    assert response.status_code == 200
    assert response.json()["open_conversation"] is None
    assert _get(client, SESSION_PATH, _token(response)).status_code == 200
    assert _outcomes(world.url) == ["success"]


@pytest.mark.integration
def test_the_browsers_earlier_session_is_revoked(world, client):
    earlier = _password_login(client)

    response = _crm(client, {"token": sign()}, cookie=earlier)

    assert response.status_code == 200
    assert _get(client, SESSION_PATH, earlier).status_code == 401
    assert _get(client, SESSION_PATH, _token(response)).json()["username"] == "carl"


@pytest.mark.integration
def test_each_account_is_given_its_own_crm_user(world, client):
    conn = raw(world.url)
    try:
        insert(
            conn, "workbench_account", account_row(world.tenant, "dave", password_hash=None, crm_user_ref=OTHER_SUB)
        )
        conn.commit()
    finally:
        conn.close()

    carl = _crm(client, {"token": sign(claims(jti="jti-carl"))})
    dave = _crm(client, {"token": sign(claims(sub=OTHER_SUB, jti="jti-dave"))})
    alice = _password_login(client)

    assert (carl.json()["username"], carl.json()["crm_user_ref"]) == ("carl", SUB)
    assert (dave.json()["username"], dave.json()["crm_user_ref"]) == ("dave", OTHER_SUB)
    for response in (carl, dave):
        current = _get(client, SESSION_PATH, _token(response)).json()
        assert current == {key: value for key, value in response.json().items() if key != "open_conversation"}
    alice_now = _get(client, SESSION_PATH, alice).json()
    assert alice_now["username"] == "alice"
    assert "crm_user_ref" in alice_now and alice_now["crm_user_ref"] is None


@pytest.mark.integration
def test_failing_to_revoke_the_earlier_session_still_logs_in(world, client, monkeypatch):
    earlier = _password_login(client)

    def failing(token, now):
        raise sessions.SessionsUnavailable("cannot log out (OperationalError, MySQL error 2013)")

    monkeypatch.setattr(sessions, "logout", failing)
    response = _crm(client, {"token": sign()}, cookie=earlier)

    assert response.status_code == 200
    assert response.headers["set-cookie"] == _set_cookie(_token(response))
    # Reading a session does not log out: both are in force.
    assert _get(client, SESSION_PATH, _token(response)).json()["username"] == "carl"
    assert _get(client, SESSION_PATH, earlier).json()["username"] == "alice"


@pytest.mark.integration
def test_the_checks_before_the_login_write_no_login_record(world, client):
    assert _crm(client, {"token": sign()}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert _crm(client, {"token": sign()}, content_type="text/plain").status_code == 415
    assert _crm(client, content=_padded(4097)).status_code == 422
    assert _crm(client, content=b"[]").status_code == 422
    assert _crm(client, {}).status_code == 422
    assert _crm(client, {"token": 7}).status_code == 422
    assert _crm(client, {"token": ""}).status_code == 422
    assert _outcomes(world.url) == []
    assert _select(world.url, "SELECT COUNT(*) FROM workbench_session") == [(0,)]


def _same_refusal(responses) -> None:
    first = responses[0]
    assert (first.status_code, first.json()) == (401, {"detail": "invalid_credentials"})
    for response in responses:
        assert (response.status_code, response.content) == (first.status_code, first.content)
        assert dict(response.headers) == dict(first.headers)
        assert "set-cookie" not in response.headers


@pytest.mark.integration
def test_every_failure_is_one_401_byte_for_byte(world, client):
    used = sign(claims(jti="jti-used"))
    assert _crm(client, {"token": used}).status_code == 200

    with patch.object(settings, "crm_login_secret", ""):
        no_key = _crm(client, {"token": sign(claims(jti="jti-no-key"))})
    wrong_key = _crm(client, {"token": sign(claims(jti="jti-wrong-key"), key="fake-some-other-key")})
    with (
        patch.object(settings, "crm_login_secret", ""),
        patch.object(settings, "crm_login_secret_previous", PREVIOUS_KEY),
    ):
        previous_alone = _crm(client, {"token": sign(claims(jti="jti-previous"), key=PREVIOUS_KEY)})
    reused = _crm(client, {"token": used})
    unlinked = _crm(client, {"token": sign(claims(sub=OTHER_SUB, jti="jti-unlinked"))})
    expired = _crm(client, {"token": sign(claims(iat=UNIX - 60, exp=UNIX, jti="jti-expired"))})
    not_a_token = _crm(client, {"token": "not-a-token"})

    _same_refusal([no_key, wrong_key, previous_alone, reused, unlinked, expired, not_a_token])
    assert _outcomes(world.url) == [
        "success",
        "crm_token_invalid",
        "crm_token_invalid",
        "crm_token_invalid",
        "crm_token_reused",
        "crm_user_unlinked",
        "crm_token_expired",
        "crm_token_invalid",
    ]


@pytest.mark.integration
def test_thirty_failures_from_the_source_lock_out(world, client):
    row = (datetime.now() - timedelta(minutes=1), "", sessions.source_key(SOURCE), "crm_token_invalid")
    conn = raw(world.url)
    try:
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO workbench_login_attempt (occurred_at, throttle_key, source_key, outcome)"
                " VALUES (%s, %s, %s, %s)",
                [row] * 30,
            )
        conn.commit()
    finally:
        conn.close()

    locked = _crm(client, {"token": sign()}, headers={"X-Real-IP": SOURCE})

    assert (locked.status_code, locked.json()) == (429, {"detail": "login_locked"})
    assert "set-cookie" not in locked.headers
    assert _outcomes(world.url)[-1] == "locked"
    # Another source is not locked out, and the token was not spent.
    assert _crm(client, {"token": sign()}, headers={"X-Real-IP": "198.51.100.1"}).status_code == 200


@pytest.mark.integration
def test_a_database_error_is_503(world, client, monkeypatch):
    def failing(*args, **kwargs):
        raise sa.exc.OperationalError("INSERT", {}, pymysql.err.OperationalError(2013, "Lost connection"))

    monkeypatch.setattr(sessions, "open_session", failing)
    response = _crm(client, {"token": sign()})

    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})
    assert "set-cookie" not in response.headers


@pytest.mark.integration
def test_a_bound_account_changing_its_password_is_403_and_a_password_of_ones_own_is_not(world, client):
    token = _token(_crm(client, {"token": sign()}))
    change = {"current_password": PASSWORD, "new_password": "a brand new passphrase"}

    client.cookies.clear()
    bound = _no_store(
        client.post(
            PASSWORD_PATH,
            content=json.dumps(change),
            headers={"Content-Type": JSON, "Cookie": f"{COOKIE}={token}", "X-CSRF-Token": auth.csrf_token(token)},
        )
    )
    assert (bound.status_code, bound.json()) == (403, {"detail": "password_not_used"})
    assert "set-cookie" not in bound.headers
    assert _get(client, SESSION_PATH, token).status_code == 200

    alice = _password_login(client)
    client.cookies.clear()
    own = client.post(
        PASSWORD_PATH,
        content=json.dumps(change),
        headers={"Content-Type": JSON, "Cookie": f"{COOKIE}={alice}", "X-CSRF-Token": auth.csrf_token(alice)},
    )
    assert own.status_code == 204


@pytest.mark.integration
def test_no_token_or_key_goes_into_a_log_or_an_answer(world, client, caplog):
    caplog.set_level(logging.DEBUG)
    token = sign()
    texts = []
    logged_in = _crm(client, {"token": token})
    for response in (
        logged_in,
        _crm(client, {"token": token}),
        _crm(client, {"token": sign(claims(jti="jti-wrong"), key="fake-some-other-key")}),
    ):
        texts.append(response.text)
        texts.append(json.dumps(dict(response.headers)))
    stored = " ".join(str(value) for row in _select(world.url, "SELECT * FROM workbench_login_attempt") for value in row)
    for text in texts + [caplog.text, stored]:
        for secret in (token, CURRENT_KEY, PREVIOUS_KEY, JTI, "jti-wrong"):
            assert secret not in text
    # The CRM user is the account's own, given to it alone (CHAT-TASK-126): in its login's answer
    # and none other, never in a log or the login record.
    assert logged_in.json()["crm_user_ref"] == SUB
    for text in texts[1:] + [caplog.text, stored]:
        assert SUB not in text


@pytest.mark.integration
def test_two_logins_at_once_with_one_token_let_one_in(world, app):
    token = sign()
    results = []
    start = threading.Barrier(2)

    def run():
        start.wait(10)
        http = TestClient(app, base_url=BASE_URL)
        results.append(http.post(CRM_PATH, content=json.dumps({"token": token}), headers={"Content-Type": JSON}))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(response.status_code for response in results) == [200, 401]
    assert sorted(_outcomes(world.url)) == ["crm_token_reused", "success"]
