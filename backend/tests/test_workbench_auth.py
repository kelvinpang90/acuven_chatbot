"""The workbench's usernames, passwords, digests and session tokens (CHAT-TASK-040).

DESIGN_WORKBENCH.md sections 4.1 and 4.2. Each scrypt costs a noticeable
fraction of a second, so the digest most tests check against is made once.
"""
import ast
import base64
import hashlib
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.workbench import auth

PASSWORD = "correct horse battery"
USERNAME = "kelvin.tan-01"


@pytest.fixture(scope="module")
def stored():
    return auth.hash_password(PASSWORD)


# -- usernames ----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("kelvin", "kelvin"),
        ("Kelvin.Tan_01", "kelvin.tan_01"),
        ("abc", "abc"),
        ("0-a", "0-a"),
        ("a" * 32, "a" * 32),
    ],
)
def test_a_valid_username_comes_back_lowercased(raw, expected):
    assert auth.normalize_username(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "ab",
        "a" * 33,
        "-abc",
        ".abc",
        "_abc",
        "ab c",
        "abc\n",
        "abc$",
        "chén",
        "ａｂｃ",
        None,
        123,
        b"kelvin",
    ],
)
def test_an_invalid_username_is_none_and_raises_nothing(raw):
    assert auth.normalize_username(raw) is None


# -- passwords ----------------------------------------------------------------


def test_a_password_of_12_to_128_characters_of_any_kind_is_accepted():
    assert auth.password_problem("a" * 12, USERNAME) is None
    assert auth.password_problem("a" * 128, USERNAME) is None
    # No rule on what the characters are: all one letter, all digits, Chinese.
    assert auth.password_problem("111111111111", USERNAME) is None
    assert auth.password_problem("一二三四五六七八九十一二", USERNAME) is None


def test_a_password_too_short_or_too_long_is_refused():
    assert auth.password_problem("a" * 11, USERNAME) == auth.TOO_SHORT
    assert auth.password_problem("", USERNAME) == auth.TOO_SHORT
    assert auth.password_problem("a" * 129, USERNAME) == auth.TOO_LONG


def test_the_length_is_counted_in_characters_not_bytes():
    # Twelve characters, thirty-six bytes in UTF-8.
    assert auth.password_problem("密" * 12, USERNAME) is None
    assert auth.password_problem("密" * 11, USERNAME) == auth.TOO_SHORT


def test_a_password_that_lowercased_is_the_username_is_refused():
    name = "kelvin.tan.01"
    assert auth.password_problem("KELVIN.TAN.01", name) == auth.SAME_AS_USERNAME
    assert auth.password_problem("kelvin.tan.01", name) == auth.SAME_AS_USERNAME
    assert auth.password_problem("kelvin.tan.01", "Kelvin.Tan.01") == auth.SAME_AS_USERNAME
    assert auth.password_problem("kelvin.tan.012", name) is None


def test_a_password_that_is_not_text_is_refused_without_raising():
    assert auth.password_problem(None, USERNAME) == auth.TOO_SHORT
    assert auth.password_problem(b"a" * 20, USERNAME) == auth.TOO_SHORT


# -- digests ------------------------------------------------------------------


def test_the_digest_carries_its_parameters_and_fits_the_column(stored):
    scheme, n, r, p, salt, digest = stored.split("$")
    assert (scheme, n, r, p) == ("scrypt", "16384", "8", "5")
    assert len(base64.b64decode(salt, validate=True)) == 16
    assert len(base64.b64decode(digest, validate=True)) == 64
    assert len(stored) <= 255


def test_the_digest_is_scrypt_with_the_designs_values(stored):
    _, _, _, _, salt, digest = stored.split("$")
    expected = hashlib.scrypt(
        PASSWORD.encode("utf-8"), salt=base64.b64decode(salt), n=2**14, r=8, p=5, maxmem=64 * 1024 * 1024, dklen=64
    )
    assert base64.b64decode(digest) == expected


def test_the_right_password_matches_and_a_wrong_one_does_not(stored):
    assert auth.verify_password(PASSWORD, stored) is True
    assert auth.verify_password(PASSWORD.upper(), stored) is False
    assert auth.verify_password("", stored) is False


def test_the_same_password_twice_gives_two_different_digests(stored):
    again = auth.hash_password(PASSWORD)
    assert again != stored
    assert again.split("$")[4] != stored.split("$")[4]
    assert auth.verify_password(PASSWORD, again) is True


def test_the_comparison_is_constant_time(stored, monkeypatch):
    calls = []
    real = auth.hmac.compare_digest

    def watching(a, b):
        calls.append((len(a), len(b)))
        return real(a, b)

    monkeypatch.setattr(auth.hmac, "compare_digest", watching)
    assert auth.verify_password(PASSWORD, stored) is True
    assert calls == [(64, 64)]


def _with(stored, index, value):
    parts = stored.split("$")
    parts[index] = value
    return "$".join(parts)


@pytest.mark.parametrize(
    "spoil",
    [
        lambda s: _with(s, 0, "pbkdf2"),
        lambda s: _with(s, 1, "1024"),
        lambda s: _with(s, 1, "016384"),
        lambda s: _with(s, 2, "16"),
        lambda s: _with(s, 3, "1"),
        lambda s: _with(s, 3, " 5"),
        lambda s: _with(s, 4, base64.b64encode(bytes(8)).decode()),
        lambda s: _with(s, 4, "!!!not-base64!!!"),
        lambda s: _with(s, 5, base64.b64encode(bytes(32)).decode()),
        lambda s: _with(s, 5, "密"),
        lambda s: s + "$extra",
        lambda s: s.rsplit("$", 1)[0],
        lambda s: s + "A" * 200,
        lambda s: "",
        lambda s: "scrypt",
        lambda s: None,
        lambda s: 42,
    ],
)
def test_a_digest_unknown_or_malformed_matches_nothing(stored, spoil):
    assert auth.verify_password(PASSWORD, spoil(stored)) is False


def test_a_password_that_is_not_text_matches_nothing(stored):
    assert auth.verify_password(None, stored) is False
    assert auth.verify_password(PASSWORD.encode(), stored) is False


def test_a_lone_surrogate_is_hashed_rather_than_raised_on():
    odd = "abcdefghijk\ud800"
    stored = auth.hash_password(odd)
    assert auth.verify_password(odd, stored) is True


def test_an_unknown_user_still_costs_one_digest(monkeypatch):
    calls = []
    real = auth.hashlib.scrypt

    def counting(*args, **kwargs):
        calls.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(auth.hashlib, "scrypt", counting)
    assert auth.dummy_verify(PASSWORD) is False
    assert auth.dummy_verify(None) is False
    assert len(calls) == 2
    assert all((c["n"], c["r"], c["p"], c["dklen"]) == (2**14, 8, 5, 64) for c in calls)


def test_a_digest_that_is_no_digest_still_costs_one(monkeypatch):
    calls = []
    real = auth.hashlib.scrypt
    monkeypatch.setattr(auth.hashlib, "scrypt", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert auth.verify_password(PASSWORD, "scrypt$1$1$1$AA==$AA==") is False
    assert calls == [1]


# -- temporary passwords --------------------------------------------------------

NOW = datetime(2026, 12, 13, 10, 0, 0)


def test_no_expiry_is_no_temporary_password():
    assert auth.temp_password_expired(None, NOW) is False
    assert auth.temp_password_expired(None, datetime.max) is False


def test_a_temporary_password_runs_out_at_its_moment():
    expires = NOW + timedelta(hours=1)
    assert auth.temp_password_expired(expires, NOW) is False
    assert auth.temp_password_expired(expires, expires - timedelta(milliseconds=1)) is False
    assert auth.temp_password_expired(expires, expires) is True
    assert auth.temp_password_expired(expires, expires + timedelta(days=1)) is True


def test_a_temporary_password_is_good_for_72_hours():
    assert auth.temp_password_expires_at(NOW) == NOW + timedelta(hours=72)


def test_a_temporary_password_past_its_time_counts_as_wrong(stored):
    expires = auth.temp_password_expires_at(NOW)
    assert auth.password_accepted(PASSWORD, stored, None, NOW) is True
    assert auth.password_accepted(PASSWORD, stored, expires, NOW) is True
    assert auth.password_accepted(PASSWORD, stored, expires, expires) is False
    assert auth.password_accepted("wrong password!", stored, None, NOW) is False


def test_the_temporary_password_check_reads_no_clock(stored, monkeypatch):
    class NoClock(datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("read the clock")

        @classmethod
        def utcnow(cls):
            raise AssertionError("read the clock")

    monkeypatch.setattr(auth, "datetime", NoClock)
    assert auth.temp_password_expired(NOW, NOW) is True
    assert auth.password_accepted(PASSWORD, stored, NOW, NOW - timedelta(seconds=1)) is True


# -- session tokens -------------------------------------------------------------


def test_a_session_token_is_random_and_only_its_sha256_is_kept():
    first, second = auth.new_session(), auth.new_session()
    assert first.token != second.token
    assert len(first.token) >= 43
    assert re.fullmatch(r"[0-9a-f]{64}", first.token_hash)
    assert first.token_hash == hashlib.sha256(first.token.encode()).hexdigest()
    assert first.token_hash == auth.session_token_hash(first.token)
    assert first.token_hash != second.token_hash


def test_the_anti_forgery_token_follows_the_session_token():
    first, second = auth.new_session(), auth.new_session()
    assert auth.csrf_token(first.token) == auth.csrf_token(first.token)
    assert auth.csrf_token(first.token) != auth.csrf_token(second.token)
    # Not the token, and not what the database keeps of it.
    assert auth.csrf_token(first.token) not in (first.token, first.token_hash)


def test_the_anti_forgery_token_is_checked():
    session = auth.new_session()
    other = auth.new_session()
    assert auth.csrf_matches(session.token, auth.csrf_token(session.token)) is True
    assert auth.csrf_matches(session.token, auth.csrf_token(other.token)) is False
    assert auth.csrf_matches(session.token, "") is False
    assert auth.csrf_matches(session.token, "密") is False
    assert auth.csrf_matches(session.token, None) is False
    assert auth.csrf_matches(None, auth.csrf_token(session.token)) is False


# -- nothing in clear -------------------------------------------------------------


def test_the_repr_of_a_new_session_names_neither_token_nor_hash():
    session = auth.new_session()
    for text in (repr(session), str(session)):
        assert session.token not in text
        assert session.token_hash not in text


def test_the_errors_name_no_secret():
    secret = "a secret value 123"
    for call in (
        lambda: auth.hash_password(secret.encode()),
        lambda: auth.session_token_hash(secret.encode()),
        lambda: auth.csrf_token(secret.encode()),
    ):
        with pytest.raises(TypeError) as raised:
            call()
        assert secret not in str(raised.value)
        assert secret not in repr(raised.value)


def test_a_malformed_digest_raises_nothing_that_could_quote_it():
    for bad in ("scrypt$16384$8$5$密$密", "scrypt$16384$8$5$@@@$@@@", "\ud800"):
        assert auth.verify_password(PASSWORD, bad) is False


def test_the_module_uses_nothing_but_the_standard_library():
    source = Path(auth.__file__).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative import"
            imported.add(node.module.split(".")[0])
    assert imported <= {"__future__", "base64", "binascii", "hashlib", "hmac", "re", "secrets", "datetime"}
    assert "logging" not in imported
