"""Logging in with the CRM's token, against a database (CHAT-TASK-096).

DESIGN_CRM_LINK.md L-7, L-8 and section 6.2 steps 2, 4, 5 and 6. Every test is
marked `integration` and starts from an empty database migrated to head, with
a tenant whose channel is linked to the CRM and an account bound to a CRM
user. Tokens are signed here with the standard library, the keys plainly
fake; Redis is test_workbench_crm_login.py's stand-in. Failures to lock out
on are written straight into the login record rather than logged in one by
one. Addresses are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.workbench import auth, crm_login, sessions
from tests.test_audit_tenant_migration import _select
from tests.test_migrations import account_row, at_head, channel_row, insert, meta_app_row, raw, tenant_row
from tests.test_workbench_crm_login import (
    CURRENT_KEY,
    INVALID,
    JTI,
    KEYS,
    PREVIOUS_KEY,
    SLUG,
    SUB,
    UNIX,
    UNSIGNED,
    FakeRedis,
    claims,
    sign,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 13, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 13, 10, 0, 0, 123000)
SOURCE = "203.0.113.7"
OTHER_SOURCE = "203.0.113.8"
OTHER_SLUG = "other-example"
OTHER_SUB = "7c1e2d3f-4a5b-4c6d-8e9f-0a1b2c3d4e5f"
PASSWORD = "correct horse battery"


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    crm_login.reset()
    monkeypatch.setattr(crm_login, "_client_factory", lambda url: fake)
    with patch.object(settings, "redis_url", "redis://stand-in:6379/16"):
        yield fake
    crm_login.reset()


@pytest.fixture
def database(mysql_url, monkeypatch, redis):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _tenant(url, slug=SLUG, *, linked=True, channel_status="active", phone_number_id="111", **overrides) -> int:
    tenant = _insert(url, "tenant", tenant_row(slug, **overrides))
    apps = _select(url, "SELECT id FROM meta_app WHERE app_id = '1000000001'")
    app = apps[0][0] if apps else _insert(url, "meta_app", meta_app_row())
    _insert(url, "channel", channel_row(tenant, app, phone_number_id, crm_linked=int(linked), status=channel_status))
    return tenant


def _bound(url, tenant, username="carl", sub=SUB, **overrides) -> int:
    return _insert(
        url, "workbench_account", account_row(tenant, username, password_hash=None, crm_user_ref=sub, **overrides)
    )


@pytest.fixture
def carl(database):
    """(url, tenant id, account id): carl, bound to the CRM user SUB, in a tenant whose channel is linked."""
    tenant = _tenant(database)
    return database, tenant, _bound(database, tenant)


_RIGHT = object()


def _login(token=_RIGHT, *, keys=KEYS, source=SOURCE, now=NOW, unix_now=UNIX):
    """A login with `token`; by default the right one, signed now with the current key."""
    return crm_login.login(
        token=sign() if token is _RIGHT else token, keys=keys, source=source, now=now, unix_now=unix_now
    )


def _attempts(url) -> list[tuple]:
    return _select(
        url,
        "SELECT occurred_at, throttle_key, source_key, tenant_id, account_id, outcome"
        " FROM workbench_login_attempt ORDER BY id",
    )


def _outcomes(url) -> list[tuple]:
    return [(tenant_id, account_id, outcome) for _, _, _, tenant_id, account_id, outcome in _attempts(url)]


def _sessions(url) -> int:
    return _select(url, "SELECT COUNT(*) FROM workbench_session")[0][0]


def _keys(slug=SLUG, sub=SUB, source=SOURCE) -> tuple[str, str]:
    """(throttle key, source key) of a signed token's login."""
    normalized = sessions.normalize_source(source)
    return sessions.throttle_key(normalized, slug, f"crm:{sub}"), sessions.source_key(normalized)


def _failures(url, count, *, throttle, source=SOURCE, outcome="crm_token_invalid", at=NOW_MS):
    row = (at, throttle, sessions.source_key(sessions.normalize_source(source)), outcome)
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO workbench_login_attempt (occurred_at, throttle_key, source_key, outcome)"
                " VALUES (%s, %s, %s, %s)",
                [row] * count,
            )
    finally:
        conn.close()


# -- logging in --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    [
        sign(key=CURRENT_KEY),
        sign(key=PREVIOUS_KEY, header={"alg": "HS256", "typ": "JWT", "kid": "previous"}),
        sign(header={"alg": "HS256"}),
    ],
    ids=["current-key", "previous-key", "no-kid-or-typ"],
)
def test_a_right_token_makes_a_session_for_12_hours_and_names_the_conversation(carl, redis, token):
    url, tenant, account = carl

    result = _login(token)

    assert result.outcome == sessions.LOGGED_IN
    assert result.conversation_id == 501
    assert result.session == sessions.CurrentSession(
        session_id=result.session.session_id,
        account_id=account,
        tenant_id=tenant,
        username="carl",
        role="agent",
        temporary_password=False,
        expires_at=NOW_MS + timedelta(hours=12),
        crm_user_ref=SUB,
    )
    assert result.session.crm_user_ref == SUB
    assert _select(
        url, "SELECT token_hash, created_at, expires_at, revoked_at FROM workbench_session"
    ) == [(auth.session_token_hash(result.token), NOW_MS, NOW_MS + timedelta(hours=12), None)]
    throttle, source = _keys()
    assert _attempts(url) == [(NOW_MS, throttle, source, tenant, account, "success")]
    assert sessions.current_session(result.token, NOW) == result.session
    assert sessions.current_session(result.token, NOW_MS + timedelta(hours=12)) is None
    assert redis.ttls == {f"chat:crm_login:{SLUG}:{JTI}": 90}


def test_each_crm_user_gets_a_session_of_its_own_account_naming_it(carl):
    url, tenant, account = carl
    dave = _bound(url, tenant, "dave", OTHER_SUB)

    first = _login(sign(claims(jti="jti-carl")))
    second = _login(sign(claims(sub=OTHER_SUB, jti="jti-dave")))

    assert (first.session.account_id, first.session.crm_user_ref) == (account, SUB)
    assert (second.session.account_id, second.session.crm_user_ref) == (dave, OTHER_SUB)
    assert sessions.current_session(first.token, NOW).crm_user_ref == SUB
    assert sessions.current_session(second.token, NOW).crm_user_ref == OTHER_SUB
    for result in (first, second):
        assert SUB not in repr(result) and OTHER_SUB not in repr(result)


def test_without_conv_the_session_names_no_conversation(carl):
    result = _login(sign(claims(conv=None)))
    assert result.outcome == sessions.LOGGED_IN
    assert result.conversation_id is None


def test_the_slug_is_matched_lowercased(carl):
    assert _login(sign(claims(ten="First-Example"))).outcome == sessions.LOGGED_IN


def test_a_suspended_tenant_is_logged_in_to(database):
    tenant = _tenant(database, status="suspended")
    account = _bound(database, tenant)
    assert _login().outcome == sessions.LOGGED_IN
    assert _outcomes(database) == [(tenant, account, "success")]


def test_a_disabled_linked_channel_still_counts(database):
    tenant = _tenant(database, channel_status="disabled")
    _bound(database, tenant)
    assert _login().outcome == sessions.LOGGED_IN


# -- wrong tokens ------------------------------------------------------------------------


@pytest.mark.parametrize("token", UNSIGNED)
def test_a_token_of_the_wrong_shape_or_signature_fails_with_an_empty_username_digest(carl, redis, token):
    url, _, _ = carl

    assert _login(token) == crm_login.CrmLoginResult(sessions.FAILED)

    _, source = _keys()
    assert _attempts(url) == [(NOW_MS, "", source, None, None, "crm_token_invalid")]
    assert redis.calls == []
    assert _sessions(url) == 0


@pytest.mark.parametrize("body", INVALID)
def test_a_signed_token_with_a_claim_wrong_fails_under_its_crm_user(carl, redis, body):
    url, _, _ = carl

    assert _login(sign(body)) == crm_login.CrmLoginResult(sessions.FAILED)

    [(_, throttle, source, tenant_id, account_id, outcome)] = _attempts(url)
    raw_slug, raw_sub = body.get("ten"), body.get("sub")
    expected = sessions.throttle_key(
        sessions.normalize_source(SOURCE),
        raw_slug if isinstance(raw_slug, str) else "",
        "crm:" + (raw_sub if isinstance(raw_sub, str) else ""),
    )
    assert (throttle, source, tenant_id, account_id, outcome) == (expected, _keys()[1], None, None, "crm_token_invalid")
    assert redis.calls == []
    assert _sessions(url) == 0


def test_no_key_at_all_lets_no_token_in(carl):
    url, _, _ = carl
    assert _login(keys=[]).outcome == sessions.FAILED
    assert _login(keys=["", ""]).outcome == sessions.FAILED
    assert [row[1] for row in _attempts(url)] == ["", ""]


@pytest.mark.parametrize(
    "body, unix_now, outcome",
    [
        (claims(iat=UNIX - 60, exp=UNIX), UNIX, "crm_token_expired"),
        (claims(iat=UNIX - 59, exp=UNIX + 1), UNIX, "success"),
        (claims(iat=UNIX + 30, exp=UNIX + 90), UNIX, "success"),
        (claims(iat=UNIX + 31, exp=UNIX + 91), UNIX, "crm_token_invalid"),
        (claims(iat=UNIX, exp=UNIX + 60), UNIX, "success"),
        (claims(iat=UNIX, exp=UNIX + 61), UNIX, "crm_token_invalid"),
    ],
    ids=["exp-at-now", "exp-1-after", "iat-30-ahead", "iat-31-ahead", "lifetime-60", "lifetime-61"],
)
def test_each_limit_on_either_side(carl, body, unix_now, outcome):
    url, _, _ = carl
    _login(sign(body), unix_now=unix_now)
    assert _outcomes(url)[-1][2] == outcome


def test_an_expired_token_fails_under_its_crm_user_and_takes_no_id(carl, redis):
    url, _, _ = carl

    assert _login(unix_now=UNIX + 60) == crm_login.CrmLoginResult(sessions.FAILED)

    throttle, source = _keys()
    assert _attempts(url) == [(NOW_MS, throttle, source, None, None, "crm_token_expired")]
    assert redis.calls == []


# -- used once ---------------------------------------------------------------------------


def test_a_token_used_again_fails_as_reused(carl, redis):
    url, tenant, account = carl
    token = sign()

    assert _login(token).outcome == sessions.LOGGED_IN
    assert _login(token, unix_now=UNIX + 5) == crm_login.CrmLoginResult(sessions.FAILED)

    throttle, source = _keys()
    assert _attempts(url) == [
        (NOW_MS, throttle, source, tenant, account, "success"),
        (NOW_MS, throttle, source, None, None, "crm_token_reused"),
    ]
    assert _sessions(url) == 1
    # Taken once, with the time the first login left the token.
    assert redis.ttls == {f"chat:crm_login:{SLUG}:{JTI}": 90}


def test_the_key_expires_with_the_token_plus_30_seconds_rounded_up(carl, redis):
    _login(sign(claims(iat=UNIX - 20, exp=UNIX + 40)), unix_now=UNIX + 0.5)
    assert redis.ttls == {f"chat:crm_login:{SLUG}:{JTI}": 70}


def test_two_logins_at_once_with_one_token_let_one_in(carl):
    url, _, _ = carl
    token = sign()
    results = []
    start = threading.Barrier(2)

    def run():
        start.wait(10)
        results.append(_login(token))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert sorted(result.outcome for result in results) == [sessions.FAILED, sessions.LOGGED_IN]
    assert sorted(outcome for _, _, outcome in _outcomes(url)) == ["crm_token_reused", "success"]
    assert _sessions(url) == 1


@pytest.mark.parametrize("broken", ["failing", "not-configured"])
def test_redis_failing_refuses_makes_no_session_and_logs_one_error(carl, redis, caplog, broken):
    url, _, _ = carl
    caplog.set_level(logging.DEBUG)
    if broken == "failing":
        redis.broken = True
        result = _login()
    else:
        with patch.object(settings, "redis_url", ""):
            result = _login()

    assert result == crm_login.CrmLoginResult(sessions.FAILED)
    throttle, source = _keys()
    assert _attempts(url) == [(NOW_MS, throttle, source, None, None, "crm_token_invalid")]
    assert _sessions(url) == 0
    errors = [record for record in caplog.records if record.name == crm_login.__name__]
    assert [record.levelno for record in errors] == [logging.ERROR]


def _deadlock() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("INSERT", {}, pymysql.err.OperationalError(1213, "Deadlock found"))


def test_a_deadlock_runs_the_last_transaction_again_without_taking_the_id_again(carl, redis, monkeypatch):
    url, tenant, account = carl
    real = sessions.open_session
    calls = []

    def deadlocked_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise _deadlock()
        return real(*args, **kwargs)

    monkeypatch.setattr(sessions, "open_session", deadlocked_once)

    result = _login()

    assert result.outcome == sessions.LOGGED_IN and len(calls) == 2
    assert len(redis.calls) == 1
    assert _outcomes(url) == [(tenant, account, "success")]
    assert _sessions(url) == 1


def test_a_database_failing_after_the_id_is_taken_spends_the_token(carl, redis):
    url, _, _ = carl

    def failing(*args, **kwargs):
        raise sa.exc.OperationalError("INSERT", {}, pymysql.err.OperationalError(2013, "Lost connection"))

    with patch.object(sessions, "open_session", failing), pytest.raises(sessions.SessionsUnavailable) as raised:
        _login()

    for text in (str(raised.value), repr(raised.value)):
        for secret in (SUB, JTI, CURRENT_KEY):
            assert secret not in text
    assert _attempts(url) == []
    # Spent: clicked again in the CRM, a new token gets in.
    assert _login(unix_now=UNIX + 1).outcome == sessions.FAILED
    assert _login(sign(claims(jti="jti-a-new-one")), unix_now=UNIX + 1).outcome == sessions.LOGGED_IN


# -- no account to log in to ------------------------------------------------------------------


def test_a_tenant_not_there_is_unlinked_naming_none(carl):
    url, _, _ = carl
    assert _login(sign(claims(ten="nobody-here"))).outcome == sessions.FAILED
    assert _outcomes(url) == [(None, None, "crm_user_unlinked")]


def test_a_closed_tenant_is_unlinked(database):
    tenant = _tenant(database, status="closed")
    _bound(database, tenant)
    assert _login().outcome == sessions.FAILED
    assert _outcomes(database) == [(tenant, None, "crm_user_unlinked")]


def test_a_tenant_with_no_linked_channel_is_unlinked(database):
    tenant = _tenant(database, linked=False)
    _bound(database, tenant)
    assert _login().outcome == sessions.FAILED
    assert _outcomes(database) == [(tenant, None, "crm_user_unlinked")]


def test_a_crm_user_bound_to_no_account_is_unlinked(carl):
    url, tenant, _ = carl
    assert _login(sign(claims(sub=OTHER_SUB))).outcome == sessions.FAILED
    # Byte for byte: another case is another CRM user.
    assert _login(sign(claims(sub=SUB.upper(), jti="jti-upper"))).outcome == sessions.FAILED
    assert _outcomes(url) == [(tenant, None, "crm_user_unlinked")] * 2


def test_a_crm_user_bound_in_another_tenant_is_unlinked_in_this_one(database):
    tenant = _tenant(database)
    other = _tenant(database, OTHER_SLUG, phone_number_id="222")
    _bound(database, other)

    assert _login().outcome == sessions.FAILED
    result = _login(sign(claims(ten=OTHER_SLUG)))

    assert result.outcome == sessions.LOGGED_IN and result.session.tenant_id == other
    assert [outcome[:1] + outcome[2:] for outcome in _outcomes(database)] == [
        (tenant, "crm_user_unlinked"), (other, "success"),
    ]


@pytest.mark.parametrize(
    "overrides",
    [{"disabled_at": NOW_MS - timedelta(days=1)}, {"disabled_at": NOW_MS}],
    ids=["disabled-before", "disabled-at-now"],
)
def test_a_disabled_account_is_disabled(database, overrides):
    tenant = _tenant(database)
    account = _bound(database, tenant, **overrides)
    assert _login().outcome == sessions.FAILED
    assert _outcomes(database) == [(tenant, account, "disabled")]
    assert _select(database, "SELECT COUNT(*) FROM workbench_session") == [(0,)]


def test_a_password_account_of_the_same_name_is_not_the_crm_users(database):
    tenant = _tenant(database)
    _insert(database, "workbench_account", account_row(tenant, "carl"))
    assert _login().outcome == sessions.FAILED
    assert _outcomes(database) == [(tenant, None, "crm_user_unlinked")]


# -- locking out -------------------------------------------------------------------------


def test_thirty_failures_from_the_source_lock_out_before_the_token_is_read(carl, redis):
    url, _, _ = carl
    _failures(url, 30, throttle="e" * 64, outcome="bad_password")

    assert _login() == crm_login.CrmLoginResult(sessions.LOCKED_OUT)
    assert _login(sign(key="fake-some-other-key")).outcome == sessions.LOCKED_OUT
    assert _login(source=OTHER_SOURCE).outcome == sessions.LOGGED_IN

    throttle, source = _keys()
    assert _attempts(url)[30:32] == [
        (NOW_MS, throttle, source, None, None, "locked"),
        (NOW_MS, "", source, None, None, "locked"),
    ]
    # Locked out, the token's id is not taken: it still works from elsewhere.
    assert len(redis.calls) == 1


def test_twenty_nine_failures_from_the_source_do_not_lock_out(carl):
    url, _, _ = carl
    _failures(url, 29, throttle="e" * 64)
    assert _login().outcome == sessions.LOGGED_IN


def test_ten_failures_for_the_source_and_crm_user_lock_out(carl, redis):
    url, _, _ = carl
    throttle, _ = _keys()
    _failures(url, 9, throttle=throttle)
    _failures(url, 1, throttle=throttle, outcome="crm_user_unlinked")

    assert _login().outcome == sessions.LOCKED_OUT
    assert _outcomes(url)[-1] == (None, None, "locked")
    assert redis.calls == []
    # Another CRM user, another source: not locked out.
    assert _login(sign(claims(sub=OTHER_SUB, jti="jti-other-user"))).outcome == sessions.FAILED
    assert _outcomes(url)[-1][2] == "crm_user_unlinked"
    assert _login(source=OTHER_SOURCE).outcome == sessions.LOGGED_IN


def test_nine_failures_for_the_crm_user_do_not_lock_out(carl):
    url, _, _ = carl
    _failures(url, 9, throttle=_keys()[0], outcome="crm_token_reused")
    assert _login().outcome == sessions.LOGGED_IN


def test_the_crm_user_is_counted_lowercased_by_the_password_logins_key(carl):
    url, _, _ = carl
    # A password login as "crm:<sub>" counts against the CRM user from that source.
    _failures(url, 10, throttle=sessions.throttle_key(SOURCE, SLUG.upper(), f"CRM:{SUB}".upper()), outcome="bad_password")
    assert _login().outcome == sessions.LOCKED_OUT


def test_a_wrong_signature_counts_for_the_source_only(carl):
    url, _, _ = carl
    for index in range(12):
        assert _login(sign(key="fake-some-other-key")).outcome == sessions.FAILED

    assert _login().outcome == sessions.LOGGED_IN
    assert [row[1] for row in _attempts(url)[:12]] == [""] * 12


def test_thirty_wrong_signatures_lock_out_the_source(carl):
    url, _, _ = carl
    _failures(url, 30, throttle="")
    assert _login().outcome == sessions.LOCKED_OUT


def test_an_expired_token_counts_for_neither(carl):
    url, _, _ = carl
    _failures(url, 30, throttle=_keys()[0], outcome="crm_token_expired")
    assert _login().outcome == sessions.LOGGED_IN


def test_twelve_expired_tokens_do_not_lock_out(carl):
    for index in range(12):
        assert _login(sign(claims(jti=f"jti-{index}")), unix_now=UNIX + 60).outcome == sessions.FAILED
    assert _login().outcome == sessions.LOGGED_IN


def test_the_crm_tokens_failures_count_against_password_logins_from_the_source(carl):
    url, tenant, _ = carl
    _insert(url, "workbench_account", account_row(tenant, "alice", password_hash=auth.hash_password(PASSWORD)))
    _failures(url, 10, throttle="")
    _failures(url, 10, throttle=_keys()[0], outcome="crm_token_reused")
    _failures(url, 10, throttle=_keys(sub=OTHER_SUB)[0], outcome="crm_user_unlinked")

    password = sessions.login(slug=SLUG, username="alice", password=PASSWORD, source=SOURCE, now=NOW)
    elsewhere = sessions.login(slug=SLUG, username="alice", password=PASSWORD, source=OTHER_SOURCE, now=NOW)

    assert password.outcome == sessions.LOCKED_OUT
    assert elsewhere.outcome == sessions.LOGGED_IN


def test_expired_tokens_do_not_count_against_password_logins(carl):
    url, tenant, _ = carl
    _insert(url, "workbench_account", account_row(tenant, "alice", password_hash=auth.hash_password(PASSWORD)))
    _failures(url, 30, throttle="", outcome="crm_token_expired")

    password = sessions.login(slug=SLUG, username="alice", password=PASSWORD, source=SOURCE, now=NOW)
    assert password.outcome == sessions.LOGGED_IN


def test_the_window_is_sessions_60_minutes(carl):
    url, _, _ = carl
    _failures(url, 30, throttle="", at=NOW_MS - timedelta(minutes=60))
    assert _login().outcome == sessions.LOGGED_IN


# -- nothing in clear -------------------------------------------------------------------------


def test_no_token_key_id_or_crm_user_goes_into_a_log_a_record_or_a_repr(carl, redis, caplog):
    url, _, _ = carl
    caplog.set_level(logging.DEBUG)
    token = sign()

    logged_in = _login(token)
    reused = _login(token)
    redis.broken = True
    broken = _login(sign(claims(jti="jti-while-broken")))
    unsigned = _login(sign(key="fake-some-other-key"))

    stored = " ".join(str(value) for row in _attempts(url) for value in row)
    texts = [caplog.text, stored] + [repr(value) for value in (logged_in, reused, broken, unsigned)]
    texts += [str(logged_in)]
    for text in texts:
        for secret in (token, CURRENT_KEY, PREVIOUS_KEY, JTI, "jti-while-broken", SUB, logged_in.token):
            assert secret not in text
        assert auth.session_token_hash(logged_in.token) not in text
