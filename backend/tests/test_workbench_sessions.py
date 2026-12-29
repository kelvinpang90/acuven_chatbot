"""Logging in, sessions, logging out and changing one's password (CHAT-TASK-041).

DESIGN_WORKBENCH.md sections 4.1, 4.2 and 5.1 to 5.3. The source and the keys,
and what needs no row, are unit tests; the rest is marked `integration` and
starts from an empty database migrated to head, with a tenant and an account
whose digest is made once, since each scrypt costs a noticeable fraction of a
second. Failures to lock out on are written straight into the login record
rather than logged in one by one. Addresses and numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import ast
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import auth, sessions
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_migrations import account_row, at_head, insert, raw, session_row, tenant_row

NOW = datetime(2026, 12, 13, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 13, 10, 0, 0, 123000)
MS = timedelta(milliseconds=1)
SLUG = "first-example"
USERNAME = "alice"
PASSWORD = "correct horse battery"
NEW_PASSWORD = "a brand new passphrase"
SOURCE = "203.0.113.7"
OTHER_SOURCE = "203.0.113.8"


# -- the source -------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_source, expected",
    [
        ("203.0.113.7", "203.0.113.7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("::FFFF:cb00:7107", "203.0.113.7"),
        ("2001:DB8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("2001:0db8:0001:0002:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
        ("2001:db8::1", "2001:db8::/64"),
    ],
)
def test_a_valid_address_is_counted_in_its_canonical_form(raw_source, expected):
    assert sessions.normalize_source(raw_source) == expected


@pytest.mark.parametrize(
    "raw_source",
    ["fe80::1%eth0", "2001:db8::1%3", "not an address", " 203.0.113.7", "203.0.113.7/32", "203.0.113.256", "密"],
)
def test_an_address_with_a_zone_or_no_address_is_kept_as_it_is(raw_source):
    assert sessions.normalize_source(raw_source) == raw_source


@pytest.mark.parametrize("raw_source", ["", None, 42, b"203.0.113.7", ["203.0.113.7"]])
def test_a_source_that_is_no_non_empty_string_is_unknown(raw_source):
    assert sessions.normalize_source(raw_source) == "unknown"


def test_the_source_key_is_the_sha256_of_the_normalized_source():
    assert sessions.source_key("203.0.113.7") == hashlib.sha256(b"203.0.113.7").hexdigest()


def test_the_throttle_key_joins_source_slug_and_username_lowercased():
    expected = hashlib.sha256(b"203.0.113.7\nfirst-example\nalice").hexdigest()
    assert sessions.throttle_key(SOURCE, SLUG, USERNAME) == expected
    assert sessions.throttle_key(SOURCE, "First-EXAMPLE", "ALICE") == expected
    assert sessions.throttle_key(OTHER_SOURCE, SLUG, USERNAME) != expected
    assert sessions.throttle_key(SOURCE, "other", USERNAME) != expected


def test_the_throttle_key_is_counted_for_a_slug_or_username_that_is_no_valid_one():
    assert sessions.throttle_key(SOURCE, "No Such Tenant!", "A B") == (
        hashlib.sha256("203.0.113.7\nno such tenant!\na b".encode()).hexdigest()
    )
    # Not text counts as empty; a lone surrogate is encoded with replace, not raised on.
    assert sessions.throttle_key(SOURCE, None, 42) == hashlib.sha256(b"203.0.113.7\n\n").hexdigest()
    assert sessions.throttle_key(SOURCE, SLUG, "ali\ud800") == (
        hashlib.sha256(b"203.0.113.7\nfirst-example\nali?").hexdigest()
    )
    assert sessions.source_key("\ud800") == hashlib.sha256(b"?").hexdigest()


@pytest.mark.parametrize(
    "raw_slug, expected",
    [("first-example", "first-example"), ("First-Example", "first-example"), ("a", "a"), ("0-9", "0-9")],
)
def test_a_valid_slug_comes_back_lowercased(raw_slug, expected):
    assert sessions.normalize_slug(raw_slug) == expected


@pytest.mark.parametrize("raw_slug", ["", "-first", "first_example", "first example", "a" * 33, "ｆｉｒｓｔ", None, 7])
def test_an_invalid_slug_is_none(raw_slug):
    assert sessions.normalize_slug(raw_slug) is None


# -- what needs no row ----------------------------------------------------------------


@pytest.fixture
def no_database(monkeypatch):
    """Any reach for the database fails the test."""

    def refuse():
        raise AssertionError("touched the database")

    monkeypatch.setattr(tenancy_db, "runtime_engine", refuse)


@pytest.mark.parametrize("token", [None, "", 42, b"token", ["token"]])
def test_a_token_that_is_no_non_empty_string_is_no_session(no_database, token):
    assert sessions.current_session(token, NOW) is None
    assert sessions.logout(token, NOW) is False
    assert sessions.change_password(token, PASSWORD, NEW_PASSWORD, NOW) == sessions.PasswordChange(
        sessions.NO_SESSION
    )


def test_a_moment_with_a_timezone_or_none_at_all_is_refused(no_database):
    with pytest.raises(ValueError):
        sessions.current_session("token", NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(TypeError):
        sessions.login(slug=SLUG, username=USERNAME, password=PASSWORD, source=SOURCE, now="2026-12-13 10:00:00")


def test_the_module_reads_no_clock():
    tree = ast.parse(Path(sessions.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}


@pytest.fixture
def unreachable(monkeypatch):
    """No usable database: MYSQL_URL empty, and no engine kept from before."""
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", "")
    yield
    tenancy_db.drop_runtime_engine()


def test_without_a_database_the_errors_name_no_secret(unreachable):
    secret = "a secret value 123"
    for call in (
        lambda: sessions.login(slug=SLUG, username=USERNAME, password=secret, source=SOURCE, now=NOW),
        lambda: sessions.current_session(secret, NOW),
        lambda: sessions.logout(secret, NOW),
        lambda: sessions.change_password(secret, secret, secret, NOW),
    ):
        with pytest.raises(sessions.SessionsUnavailable) as raised:
            call()
        for text in (str(raised.value), repr(raised.value)):
            assert secret not in text
            assert auth.session_token_hash(secret) not in text
        assert raised.value.__cause__ is None


def test_the_crm_tokens_failures_count_and_an_expired_one_does_not():
    assert sessions.FAILURES == (
        "bad_password", "unknown_user", "disabled", "crm_token_invalid", "crm_token_reused", "crm_user_unlinked",
    )
    assert sessions.CRM_TOKEN_EXPIRED == "crm_token_expired"
    assert sessions.CRM_TOKEN_EXPIRED not in sessions.FAILURES and sessions.LOCKED not in sessions.FAILURES


def test_the_repr_of_a_login_names_no_token():
    token = "a-token-in-clear"
    result = sessions.LoginResult(sessions.LOGGED_IN, token=token)
    for text in (repr(result), str(result)):
        assert token not in text
        assert auth.session_token_hash(token) not in text


def test_the_repr_of_a_session_names_no_crm_user():
    crm_user = "crm-user-in-clear"
    session = sessions.CurrentSession(
        session_id=1, account_id=2, tenant_id=3, username="carl", role="agent",
        temporary_password=False, expires_at=NOW_MS, crm_user_ref=crm_user,
    )
    result = sessions.LoginResult(sessions.LOGGED_IN, token="a-token", session=session)
    for text in (repr(session), str(session), repr(result), str(result)):
        assert crm_user not in text
    assert session.crm_user_ref == crm_user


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


def _tenant(url, slug=SLUG, **overrides) -> int:
    conn = raw(url)
    try:
        return insert(conn, "tenant", tenant_row(slug, **overrides))
    finally:
        conn.close()


def _account(url, tenant_id, digest, username=USERNAME, **overrides) -> int:
    conn = raw(url)
    try:
        return insert(conn, "workbench_account", account_row(tenant_id, username, password_hash=digest, **overrides))
    finally:
        conn.close()


@pytest.fixture
def alice(database, digest):
    """(url, tenant id, account id): alice in an active tenant, with a password of her own."""
    tenant = _tenant(database)
    return database, tenant, _account(database, tenant, digest)


def _attempts(url) -> list[tuple]:
    return _select(
        url,
        "SELECT occurred_at, throttle_key, source_key, tenant_id, account_id, outcome"
        " FROM workbench_login_attempt ORDER BY id",
    )


def _outcomes(url) -> list[tuple]:
    return [(tenant_id, account_id, outcome) for _, _, _, tenant_id, account_id, outcome in _attempts(url)]


def _failures(url, count, at, *, source=SOURCE, slug=SLUG, username=USERNAME, outcome="bad_password", throttle=None):
    normalized = sessions.normalize_source(source)
    row = (
        at,
        throttle or sessions.throttle_key(normalized, slug, username),
        sessions.source_key(normalized),
        outcome,
    )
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


def _login(password=PASSWORD, *, slug=SLUG, username=USERNAME, source=SOURCE, now=NOW):
    return sessions.login(slug=slug, username=username, password=password, source=source, now=now)


def _session_row(url, session_id) -> tuple:
    [row] = _select(
        url,
        "SELECT token_hash, created_at, expires_at, revoked_at, bad_password_count FROM workbench_session WHERE id = %s",
        (session_id,),
    )
    return row


@pytest.fixture
def counted_digests(monkeypatch):
    """How many dummy and real password checks a login made."""
    calls = {"dummy": 0, "real": 0}
    real_dummy, real_accepted = auth.dummy_verify, auth.password_accepted

    def dummy(password):
        calls["dummy"] += 1
        return real_dummy(password)

    def accepted(*args):
        calls["real"] += 1
        return real_accepted(*args)

    monkeypatch.setattr(auth, "dummy_verify", dummy)
    monkeypatch.setattr(auth, "password_accepted", accepted)
    return calls


# -- logging in ------------------------------------------------------------------------


@pytest.mark.integration
def test_the_right_password_makes_a_session_and_records_a_success(alice):
    url, tenant, account = alice

    result = _login()

    assert result.outcome == sessions.LOGGED_IN
    assert result.session == sessions.CurrentSession(
        session_id=result.session.session_id,
        account_id=account,
        tenant_id=tenant,
        username=USERNAME,
        role="agent",
        temporary_password=False,
        expires_at=NOW_MS + timedelta(hours=12),
        crm_user_ref=None,
    )
    token_hash, created_at, expires_at, revoked_at, bad = _session_row(url, result.session.session_id)
    assert token_hash == hashlib.sha256(result.token.encode()).hexdigest()
    assert (created_at, expires_at, revoked_at, bad) == (NOW_MS, NOW_MS + timedelta(hours=12), None, 0)
    normalized = sessions.normalize_source(SOURCE)
    assert _attempts(url) == [
        (
            NOW_MS,
            sessions.throttle_key(normalized, SLUG, USERNAME),
            sessions.source_key(normalized),
            tenant,
            account,
            "success",
        )
    ]
    assert sessions.current_session(result.token, NOW) == result.session


@pytest.mark.integration
def test_two_logins_make_two_sessions_with_different_tokens(alice):
    first, second = _login(), _login()
    assert first.token != second.token
    assert first.session.session_id != second.session.session_id


@pytest.mark.integration
def test_the_slug_and_username_are_matched_lowercased(alice):
    _, _, account = alice
    result = _login(slug="First-Example", username="ALICE")
    assert result.outcome == sessions.LOGGED_IN
    assert result.session.account_id == account


@pytest.mark.integration
def test_a_wrong_password_is_a_bad_password_and_makes_no_session(alice):
    url, tenant, account = alice

    result = _login("wrong password!!")

    assert result == sessions.LoginResult(sessions.FAILED)
    assert _outcomes(url) == [(tenant, account, "bad_password")]
    assert _select(url, "SELECT COUNT(*) FROM workbench_session") == [(0,)]


@pytest.mark.integration
@pytest.mark.parametrize("slug, username", [("first example", USERNAME), (SLUG, "a b"), (None, USERNAME), (SLUG, 42)])
def test_a_slug_or_username_that_is_no_valid_one_is_an_unknown_user_with_one_dummy_digest(
    alice, counted_digests, slug, username
):
    url, _, _ = alice

    assert _login(slug=slug, username=username) == sessions.LoginResult(sessions.FAILED)

    assert counted_digests == {"dummy": 1, "real": 0}
    assert _outcomes(url) == [(None, None, "unknown_user")]


@pytest.mark.integration
def test_an_unknown_tenant_is_an_unknown_user_with_one_dummy_digest(alice, counted_digests):
    url, _, _ = alice

    assert _login(slug="no-such-tenant").outcome == sessions.FAILED

    assert counted_digests == {"dummy": 1, "real": 0}
    assert _outcomes(url) == [(None, None, "unknown_user")]


@pytest.mark.integration
def test_an_unknown_account_is_an_unknown_user_in_its_tenant(alice, counted_digests):
    url, tenant, _ = alice

    assert _login(username="bob").outcome == sessions.FAILED

    assert counted_digests == {"dummy": 1, "real": 0}
    assert _outcomes(url) == [(tenant, None, "unknown_user")]


@pytest.mark.integration
def test_a_closed_tenant_is_an_unknown_user_and_its_accounts_are_not_looked_at(database, digest, counted_digests):
    tenant = _tenant(database, status="closed")
    _account(database, tenant, digest)

    assert _login().outcome == sessions.FAILED

    assert counted_digests == {"dummy": 1, "real": 0}
    assert _outcomes(database) == [(tenant, None, "unknown_user")]


@pytest.mark.integration
def test_a_suspended_tenant_can_be_logged_in_to(database, digest):
    tenant = _tenant(database, status="suspended")
    account = _account(database, tenant, digest)

    result = _login()

    assert result.outcome == sessions.LOGGED_IN
    assert _outcomes(database) == [(tenant, account, "success")]


@pytest.mark.integration
def test_the_same_username_in_another_tenant_is_another_account(database, digest):
    first = _tenant(database)
    other = _tenant(database, "other-example")
    first_account = _account(database, first, auth.hash_password("someone else's password"))
    account = _account(database, other, digest)

    assert _login().outcome == sessions.FAILED
    result = _login(slug="other-example")

    assert result.session.account_id == account
    assert _outcomes(database) == [(first, first_account, "bad_password"), (other, account, "success")]


@pytest.mark.integration
def test_a_temporary_password_logs_in_until_it_runs_out(database, digest):
    tenant = _tenant(database)
    account = _account(database, tenant, digest, temp_password_expires_at=NOW_MS + MS)

    result = _login()
    assert result.outcome == sessions.LOGGED_IN
    assert result.session.temporary_password is True

    assert _login(now=NOW_MS + MS).outcome == sessions.FAILED
    assert _outcomes(database) == [(tenant, account, "success"), (tenant, account, "bad_password")]


@pytest.mark.integration
@pytest.mark.parametrize(
    "overrides",
    [
        {"disabled_at": NOW_MS - timedelta(days=1)},
        {"platform_staff": 1, "expires_at": NOW_MS},
        {"platform_staff": 1, "expires_at": NOW_MS - timedelta(days=1)},
    ],
    ids=["disabled", "expired-at-now", "expired-before"],
)
def test_a_disabled_or_expired_account_with_the_right_password_is_disabled(database, digest, overrides):
    tenant = _tenant(database)
    account = _account(database, tenant, digest, **overrides)

    assert _login() == sessions.LoginResult(sessions.FAILED)

    assert _outcomes(database) == [(tenant, account, "disabled")]
    assert _select(database, "SELECT COUNT(*) FROM workbench_session") == [(0,)]


@pytest.mark.integration
def test_the_password_is_checked_before_whether_the_account_is_disabled(database, digest):
    tenant = _tenant(database)
    account = _account(database, tenant, digest, disabled_at=NOW_MS - timedelta(days=1))

    _login("wrong password!!")

    assert _outcomes(database) == [(tenant, account, "bad_password")]


@pytest.mark.integration
def test_an_account_expiring_later_logs_in(database, digest):
    tenant = _tenant(database)
    _account(database, tenant, digest, platform_staff=1, expires_at=NOW_MS + MS)
    assert _login().outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_the_login_record_holds_no_source_slug_username_or_secret(alice):
    url, _, _ = alice
    result = _login(source="2001:db8:1:2::77", username="ALICE")
    _login("wrong password!!", source="2001:db8:1:2::77")

    stored = " ".join(str(value) for row in _attempts(url) for value in row)

    for clear in ("2001:db8", SLUG, USERNAME, PASSWORD, "wrong password", result.token):
        assert clear.lower() not in stored.lower()
    assert auth.session_token_hash(result.token) not in stored


# -- locking out -----------------------------------------------------------------------


@pytest.mark.integration
def test_ten_failures_for_one_source_and_username_lock_out_without_looking(alice, monkeypatch):
    url, tenant, account = alice
    _failures(url, 9, NOW_MS - timedelta(minutes=30), username="Alice")
    _failures(url, 1, NOW_MS - timedelta(minutes=30), username="alice", outcome="unknown_user")

    def refuse(*args):
        raise AssertionError("checked a password while locked out")

    monkeypatch.setattr(auth, "password_accepted", refuse)
    monkeypatch.setattr(auth, "dummy_verify", refuse)

    result = _login(username="ALICE")

    assert result == sessions.LoginResult(sessions.LOCKED_OUT)
    assert result.token is None and result.session is None
    assert _outcomes(url)[-1] == (None, None, "locked")
    assert len(_outcomes(url)) == 11
    assert _select(url, "SELECT COUNT(*) FROM workbench_session") == [(0,)]


@pytest.mark.integration
def test_nine_failures_do_not_lock_out(alice):
    url, _, _ = alice
    _failures(url, 9, NOW_MS)
    assert _login().outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_each_failure_counts_whatever_kind(alice):
    url, _, _ = alice
    for outcome, count in (("bad_password", 4), ("unknown_user", 3), ("disabled", 3)):
        _failures(url, count, NOW_MS, outcome=outcome)
    assert _login().outcome == sessions.LOCKED_OUT


@pytest.mark.integration
def test_a_lockout_and_a_success_are_no_failures(alice):
    url, _, _ = alice
    _failures(url, 20, NOW_MS, outcome="locked")
    _failures(url, 20, NOW_MS, outcome="success")
    assert _login().outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_a_success_clears_no_failure(alice):
    url, _, _ = alice
    _failures(url, 8, NOW_MS - timedelta(minutes=10))

    assert _login().outcome == sessions.LOGGED_IN
    assert _login("wrong password!!").outcome == sessions.FAILED
    # The tenth failure is the last one let through; the right password does not help after it.
    assert _login("wrong password!!").outcome == sessions.FAILED
    assert _login().outcome == sessions.LOCKED_OUT
    assert [outcome for _, _, outcome in _outcomes(url)][-4:] == ["success", "bad_password", "bad_password", "locked"]


@pytest.mark.integration
def test_the_window_runs_from_60_minutes_ago_exclusive_to_now_inclusive(alice):
    url, _, _ = alice
    _failures(url, 10, NOW_MS)

    assert _login(now=NOW_MS).outcome == sessions.LOCKED_OUT
    assert _login(now=NOW_MS + timedelta(minutes=60) - MS).outcome == sessions.LOCKED_OUT
    # Slid past: lifted by itself.
    assert _login(now=NOW_MS + timedelta(minutes=60)).outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_failures_after_now_do_not_count(alice):
    url, _, _ = alice
    _failures(url, 10, NOW_MS + MS)
    assert _login(now=NOW_MS).outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_another_source_or_another_username_is_not_locked_out(alice, digest):
    url, tenant, _ = alice
    _account(url, tenant, digest, username="bob")
    _failures(url, 10, NOW_MS)

    assert _login(source=OTHER_SOURCE).outcome == sessions.LOGGED_IN
    assert _login(username="bob").outcome == sessions.LOGGED_IN
    assert _login().outcome == sessions.LOCKED_OUT


@pytest.mark.integration
def test_an_ipv6_source_is_counted_by_its_64(alice):
    url, _, _ = alice
    _failures(url, 10, NOW_MS, source="2001:db8:1:2::1")

    assert _login(source="2001:db8:1:2:ffff::9").outcome == sessions.LOCKED_OUT
    assert _login(source="2001:db8:1:3::1").outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_thirty_failures_from_one_source_lock_out_every_username(alice):
    url, tenant, account = alice
    _failures(url, 30, NOW_MS, throttle="e" * 64)

    assert _login().outcome == sessions.LOCKED_OUT
    assert _login(slug="no-such-tenant", username="anyone").outcome == sessions.LOCKED_OUT
    assert _login(source=OTHER_SOURCE).outcome == sessions.LOGGED_IN
    assert _outcomes(url)[-3:] == [(None, None, "locked"), (None, None, "locked"), (tenant, account, "success")]


@pytest.mark.integration
def test_twenty_nine_failures_from_one_source_do_not_lock_out(alice):
    url, _, _ = alice
    _failures(url, 29, NOW_MS, throttle="e" * 64)
    assert _login().outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_the_crm_tokens_failures_lock_password_logins_out(alice):
    url, _, _ = alice
    # The source's 30, none of them under alice's username.
    for outcome in ("crm_token_invalid", "crm_token_reused", "crm_user_unlinked"):
        _failures(url, 10, NOW_MS, outcome=outcome, throttle="e" * 64)

    assert _login().outcome == sessions.LOCKED_OUT
    assert _login(source=OTHER_SOURCE).outcome == sessions.LOGGED_IN
    # And 10 of a CRM kind under alice's own key: the throttle counts them too.
    _failures(url, 10, NOW_MS, source=OTHER_SOURCE, outcome="crm_user_unlinked")
    assert _login(source=OTHER_SOURCE).outcome == sessions.LOCKED_OUT


@pytest.mark.integration
def test_expired_crm_tokens_lock_nothing_out(alice):
    url, _, _ = alice
    _failures(url, 30, NOW_MS, outcome="crm_token_expired")
    assert _login().outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_an_unknown_source_is_one_source(alice):
    url, _, _ = alice
    _failures(url, 10, NOW_MS, source="unknown")
    assert _login(source=None).outcome == sessions.LOCKED_OUT
    assert _login(source="").outcome == sessions.LOCKED_OUT


# -- sessions ---------------------------------------------------------------------------


@pytest.mark.integration
def test_a_session_runs_out_12_hours_after_the_login_however_used(alice):
    url, _, _ = alice
    result = _login()
    expires = NOW_MS + timedelta(hours=12)

    assert sessions.current_session(result.token, expires - MS) == result.session
    assert sessions.current_session(result.token, expires) is None
    assert _session_row(url, result.session.session_id)[2] == expires


@pytest.mark.integration
def test_an_unknown_token_is_no_session(alice):
    _login()
    assert sessions.current_session(auth.new_session().token, NOW) is None


@pytest.mark.integration
def test_the_role_is_read_from_the_account_each_time(alice):
    url, _, account = alice
    result = _login()

    _execute(url, f"UPDATE workbench_account SET role = 'supervisor' WHERE id = {account}")

    assert sessions.current_session(result.token, NOW).role == "supervisor"


@pytest.mark.integration
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE workbench_account SET disabled_at = '2026-12-13 10:30:00'",
        "UPDATE workbench_account SET platform_staff = 1, expires_at = '2026-12-13 11:00:00'",
        "UPDATE tenant SET status = 'closed'",
    ],
    ids=["account-disabled", "account-expired", "tenant-closed"],
)
def test_a_session_of_an_account_disabled_or_expired_or_a_closed_tenant_is_none(alice, statement):
    url, _, _ = alice
    result = _login()

    _execute(url, statement)

    assert sessions.current_session(result.token, NOW_MS + timedelta(hours=1)) is None


@pytest.mark.integration
def test_a_session_of_a_suspended_tenant_still_counts(alice):
    url, _, _ = alice
    result = _login()
    _execute(url, "UPDATE tenant SET status = 'suspended'")
    assert sessions.current_session(result.token, NOW) == result.session


@pytest.mark.integration
def test_a_session_made_with_a_temporary_password_goes_with_it(database, digest):
    tenant = _tenant(database)
    _account(database, tenant, digest, temp_password_expires_at=NOW_MS + timedelta(hours=1))
    result = _login()

    assert sessions.current_session(result.token, NOW_MS + timedelta(hours=1) - MS).temporary_password is True
    assert sessions.current_session(result.token, NOW_MS + timedelta(hours=1)) is None


@pytest.mark.integration
def test_logging_out_revokes_the_session_once(alice):
    url, _, _ = alice
    result = _login()
    other = _login()

    assert sessions.logout(result.token, NOW + timedelta(minutes=5)) is True
    assert sessions.logout(result.token, NOW + timedelta(minutes=9)) is False

    assert sessions.current_session(result.token, NOW + timedelta(minutes=6)) is None
    assert _session_row(url, result.session.session_id)[3] == NOW_MS + timedelta(minutes=5)
    assert sessions.current_session(other.token, NOW + timedelta(minutes=6)) == other.session
    assert sessions.logout(auth.new_session().token, NOW) is False


@pytest.mark.integration
def test_revoking_an_accounts_sessions_leaves_the_others_and_the_already_revoked(alice, digest):
    url, tenant, account = alice
    _account(url, tenant, digest, username="bob")
    first, second, revoked = _login(), _login(), _login()
    bob = _login(username="bob")
    sessions.logout(revoked.token, NOW)

    with tenancy_db.runtime_engine().begin() as connection:
        count = sessions.revoke_account_sessions(connection, account, NOW + timedelta(minutes=1))

    assert count == 2
    later = NOW + timedelta(minutes=2)
    assert sessions.current_session(first.token, later) is None
    assert sessions.current_session(second.token, later) is None
    assert sessions.current_session(bob.token, later) == bob.session
    assert _session_row(url, revoked.session.session_id)[3] == NOW_MS
    assert _session_row(url, first.session.session_id)[3] == NOW_MS + timedelta(minutes=1)


@pytest.mark.integration
def test_revoking_an_accounts_sessions_is_kept_or_dropped_with_the_callers_transaction(alice):
    _, _, account = alice
    result = _login()

    with tenancy_db.runtime_engine().connect() as connection:
        transaction = connection.begin()
        assert sessions.revoke_account_sessions(connection, account, NOW) == 1
        transaction.rollback()

    assert sessions.current_session(result.token, NOW) == result.session


@pytest.mark.integration
def test_revoking_can_keep_one_session(alice):
    _, _, account = alice
    kept, other = _login(), _login()

    with tenancy_db.runtime_engine().begin() as connection:
        sessions.revoke_account_sessions(connection, account, NOW, keep_session_id=kept.session.session_id)

    assert sessions.current_session(kept.token, NOW) == kept.session
    assert sessions.current_session(other.token, NOW) is None


# -- changing one's password -------------------------------------------------------------


def _account_password(url, account) -> tuple:
    [row] = _select(
        url,
        "SELECT password_hash, temp_password_expires_at, password_updated_at FROM workbench_account WHERE id = %s",
        (account,),
    )
    return row


@pytest.mark.integration
def test_changing_the_password_keeps_this_session_and_revokes_the_others(database, digest):
    tenant = _tenant(database)
    account = _account(database, tenant, digest, temp_password_expires_at=NOW_MS + timedelta(hours=72))
    this, other = _login(), _login()
    later = NOW_MS + timedelta(minutes=10)
    assert sessions.change_password(this.token, "wrong password!!", NEW_PASSWORD, later).outcome == (
        sessions.WRONG_PASSWORD
    )

    changed = sessions.change_password(this.token, PASSWORD, NEW_PASSWORD, later)

    assert changed == sessions.PasswordChange(sessions.CHANGED)
    stored, temp_expires, updated_at = _account_password(database, account)
    assert auth.verify_password(NEW_PASSWORD, stored) is True
    assert (temp_expires, updated_at) == (None, later)
    assert _session_row(database, this.session.session_id)[3:] == (None, 0)
    assert _session_row(database, other.session.session_id)[3] == later
    current = sessions.current_session(this.token, later)
    assert current.temporary_password is False
    assert sessions.current_session(other.token, later) is None
    assert _login(now=later).outcome == sessions.FAILED
    assert _login(NEW_PASSWORD, now=later).outcome == sessions.LOGGED_IN


@pytest.mark.integration
def test_a_wrong_current_password_counts_against_the_session(alice):
    url, _, account = alice
    result = _login()
    before = _account_password(url, account)

    assert sessions.change_password(result.token, "wrong password!!", NEW_PASSWORD, NOW) == sessions.PasswordChange(
        sessions.WRONG_PASSWORD
    )

    assert _session_row(url, result.session.session_id)[3:] == (None, 1)
    assert _account_password(url, account) == before
    assert sessions.current_session(result.token, NOW) == result.session


@pytest.mark.integration
def test_the_fifth_wrong_current_password_revokes_the_session(alice):
    url, _, _ = alice
    result = _login()
    other = _login()
    _execute(url, f"UPDATE workbench_session SET bad_password_count = 4 WHERE id = {result.session.session_id}")

    changed = sessions.change_password(result.token, "wrong password!!", NEW_PASSWORD, NOW)

    assert changed == sessions.PasswordChange(sessions.WRONG_PASSWORD_REVOKED)
    assert _session_row(url, result.session.session_id)[3:] == (NOW_MS, 5)
    assert sessions.current_session(result.token, NOW) is None
    assert sessions.change_password(result.token, PASSWORD, NEW_PASSWORD, NOW).outcome == sessions.NO_SESSION
    # The other session is not this one's count.
    assert sessions.current_session(other.token, NOW) == other.session


@pytest.mark.integration
@pytest.mark.parametrize(
    "new_password, problem",
    [("too short", auth.TOO_SHORT), ("x" * 129, auth.TOO_LONG), (None, auth.TOO_SHORT)],
)
def test_a_new_password_auth_refuses_changes_nothing(alice, new_password, problem):
    url, _, account = alice
    result = _login()
    other = _login()
    before = _account_password(url, account)

    changed = sessions.change_password(result.token, PASSWORD, new_password, NOW)

    assert changed == sessions.PasswordChange(sessions.NEW_PASSWORD_REFUSED, problem)
    assert _account_password(url, account) == before
    assert sessions.current_session(other.token, NOW) == other.session


@pytest.mark.integration
def test_a_new_password_that_is_the_username_is_refused(database, digest):
    tenant = _tenant(database)
    _account(database, tenant, digest, username="kelvin.tan.01")
    result = _login(username="kelvin.tan.01")

    changed = sessions.change_password(result.token, PASSWORD, "KELVIN.TAN.01", NOW)

    assert changed == sessions.PasswordChange(sessions.NEW_PASSWORD_REFUSED, auth.SAME_AS_USERNAME)


@pytest.mark.integration
def test_the_current_password_is_checked_before_the_new_one(alice):
    url, _, _ = alice
    result = _login()
    assert sessions.change_password(result.token, "wrong password!!", "short", NOW).outcome == sessions.WRONG_PASSWORD
    assert _session_row(url, result.session.session_id)[4] == 1


@pytest.mark.integration
@pytest.mark.parametrize(
    "spoil",
    [
        lambda url, token: sessions.logout(token, NOW),
        lambda url, token: _execute(url, "UPDATE workbench_account SET disabled_at = '2026-12-13 09:00:00'"),
        lambda url, token: _execute(url, "UPDATE tenant SET status = 'closed'"),
        lambda url, token: _execute(
            url, "UPDATE workbench_session SET created_at = '2026-12-12 22:00:00.123', expires_at = '2026-12-13 10:00:00.123'"
        ),
    ],
    ids=["logged-out", "disabled", "tenant-closed", "run-out"],
)
def test_changing_the_password_without_a_session_in_force_is_no_session(alice, spoil):
    url, _, account = alice
    result = _login()
    before = _account_password(url, account)

    spoil(url, result.token)

    assert sessions.change_password(result.token, PASSWORD, NEW_PASSWORD, NOW) == sessions.PasswordChange(
        sessions.NO_SESSION
    )
    assert _account_password(url, account) == before
    assert sessions.change_password(auth.new_session().token, PASSWORD, NEW_PASSWORD, NOW).outcome == (
        sessions.NO_SESSION
    )


@pytest.mark.integration
def test_a_temporary_password_run_out_is_no_session_to_change_it_in(database, digest):
    tenant = _tenant(database)
    _account(database, tenant, digest, temp_password_expires_at=NOW_MS + timedelta(hours=1))
    result = _login()

    changed = sessions.change_password(result.token, PASSWORD, NEW_PASSWORD, NOW_MS + timedelta(hours=1))

    assert changed == sessions.PasswordChange(sessions.NO_SESSION)
    assert _session_row(database, result.session.session_id)[4] == 0


# -- an account bound to a CRM user -------------------------------------------------------

CRM_USER = "0b6a3f7e-2c1d-4e5f-8a9b-1c2d3e4f5a6b"


def _bound(url, tenant, username="carl") -> int:
    return _account(url, tenant, None, username=username, crm_user_ref=CRM_USER)


@pytest.mark.integration
@pytest.mark.parametrize("password", [PASSWORD, "", None])
def test_a_password_login_to_a_bound_account_is_as_for_no_account(alice, counted_digests, password):
    url, tenant, _ = alice
    _bound(url, tenant)

    bound = _login(password, username="carl")
    nobody = _login(password, username="nobody")

    assert bound == nobody == sessions.LoginResult(sessions.FAILED)
    assert counted_digests == {"dummy": 2, "real": 0}
    normalized = sessions.normalize_source(SOURCE)
    assert _attempts(url) == [
        (NOW_MS, sessions.throttle_key(normalized, SLUG, name), sessions.source_key(normalized), tenant, None, "unknown_user")
        for name in ("carl", "nobody")
    ]
    assert _select(url, "SELECT COUNT(*) FROM workbench_session") == [(0,)]


def _bound_session(url, tenant, account) -> str:
    """A session of a bound account, as a CRM login makes one; its token."""
    issued = auth.new_session()
    conn = raw(url)
    try:
        insert(
            conn,
            "workbench_session",
            session_row(tenant, account, issued.token_hash, created_at=NOW_MS, expires_at=NOW_MS + timedelta(hours=12)),
        )
    finally:
        conn.close()
    return issued.token


@pytest.mark.integration
@pytest.mark.parametrize("current", [PASSWORD, "", None])
def test_a_bound_account_has_no_password_to_change(database, current):
    tenant = _tenant(database)
    account = _bound(database, tenant)
    token = _bound_session(database, tenant, account)
    other = _bound_session(database, tenant, account)
    before = _account_password(database, account)
    sessions_before = _select(database, "SELECT * FROM workbench_session ORDER BY id")

    changed = sessions.change_password(token, current, NEW_PASSWORD, NOW)

    assert changed == sessions.PasswordChange(sessions.NO_PASSWORD)
    assert _account_password(database, account) == before
    assert before[0] is None
    # Not a wrong password: nothing counted, nothing revoked.
    assert _select(database, "SELECT * FROM workbench_session ORDER BY id") == sessions_before
    current_session = sessions.current_session(token, NOW)
    assert current_session.account_id == account and current_session.temporary_password is False
    assert sessions.current_session(other, NOW) is not None


@pytest.mark.integration
def test_a_session_carries_its_own_accounts_crm_user(alice, digest):
    url, tenant, _ = alice
    carl = _bound(url, tenant)
    bound = _bound_session(url, tenant, carl)
    temporary = _account(url, tenant, digest, username="bob", temp_password_expires_at=NOW_MS + timedelta(hours=72))

    by_password = _login()
    by_temporary = _login(username="bob")

    assert by_password.session.crm_user_ref is None
    assert sessions.current_session(by_password.token, NOW).crm_user_ref is None
    assert by_temporary.session.account_id == temporary and by_temporary.session.temporary_password is True
    assert by_temporary.session.crm_user_ref is None
    assert sessions.current_session(by_temporary.token, NOW) == by_temporary.session
    current = sessions.current_session(bound, NOW)
    assert (current.account_id, current.crm_user_ref) == (carl, CRM_USER)
    for text in (repr(current), str(current)):
        assert CRM_USER not in text


@pytest.mark.integration
def test_a_bound_account_without_a_session_in_force_is_still_no_session(database):
    tenant = _tenant(database)
    account = _bound(database, tenant)
    token = _bound_session(database, tenant, account)
    sessions.logout(token, NOW)

    assert sessions.change_password(token, PASSWORD, NEW_PASSWORD, NOW).outcome == sessions.NO_SESSION


# -- nothing in clear ---------------------------------------------------------------------


@pytest.mark.integration
def test_no_secret_goes_into_a_log_or_a_repr(alice, caplog):
    caplog.set_level(logging.DEBUG)

    result = _login()
    failed = _login("wrong password!!")
    current = sessions.current_session(result.token, NOW)
    wrong = sessions.change_password(result.token, "wrong password!!", NEW_PASSWORD, NOW)
    changed = sessions.change_password(result.token, PASSWORD, NEW_PASSWORD, NOW)
    sessions.logout(result.token, NOW)

    secrets = (PASSWORD, NEW_PASSWORD, "wrong password!!", result.token, auth.session_token_hash(result.token))
    texts = [caplog.text] + [repr(value) for value in (result, failed, current, wrong, changed)]
    texts += [str(value) for value in (result, current)]
    for text in texts:
        for secret in secrets:
            assert secret not in text
        assert "scrypt$" not in text
