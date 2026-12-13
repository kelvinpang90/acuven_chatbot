"""Usernames, passwords, their digests and session tokens, touching no database (CHAT-TASK-040).

DESIGN_WORKBENCH.md section 4.1 -- the values of Stock Core's ADMIN_AUTH.md
0.3 -- and the temporary password of section 4.2, for W-02's part that needs
no table. Nothing is read here: no database, no settings, no clock. The caller
gives the moment, so a test can give any.

No password, digest or token, in clear, goes into a log, an exception's
message or an object's repr: this module logs nothing, raises only messages it
spells itself, and the one object it hands out holding a token hides it.

Moments are naive datetimes in the container's local time, as
services/clock.py writes them.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta

# Lowercased first, then the whole of it must match (section 4.1).
USERNAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128

# Why a password is refused; None from `password_problem` is no reason.
TOO_SHORT = "too_short"
TOO_LONG = "too_long"
SAME_AS_USERNAME = "same_as_username"

# hashlib.scrypt as section 4.1 has it: N=2^14, r=8, p=5, a 16-byte random
# salt and a 64-byte digest. A digest with any other value is not ours.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 5
SALT_BYTES = 16
DIGEST_BYTES = 64
# 128 * r * N is 16 MiB; OpenSSL's own limit of 32 MiB is close enough to it
# that a build counting a little more would refuse, so the room is given here.
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_SCHEME = "scrypt"
# workbench_account.password_hash is VARCHAR(255); ours come to 130.
STORED_MAX_LENGTH = 255

# The 32 random bytes of a session token, and its SHA-256 as the database
# keeps it (workbench_session.token_hash, CHAR(64)).
SESSION_TOKEN_BYTES = 32
# What the anti-forgery token is keyed on, besides the session token; any
# other use of the token as a key spells its own.
_CSRF_LABEL = b"acuven-workbench-csrf-v1"

# A temporary password is good for 72 hours from when it was set (D-5).
TEMP_PASSWORD_LIFETIME = timedelta(hours=72)

# Salted the same way for every unknown user: the dummy digest only has to cost
# what a real one does, not match anything.
_DUMMY_SALT = bytes(SALT_BYTES)
_DUMMY_DIGEST = bytes(DIGEST_BYTES)


def normalize_username(raw: object) -> str | None:
    """The username as stored -- lowercased -- or None when it is no valid one.

    Never raises: a name that cannot be one is looked up as nobody, without
    touching the database (section 4.1).
    """
    if not isinstance(raw, str):
        return None
    username = raw.lower()
    if USERNAME_PATTERN.fullmatch(username) is None:
        return None
    return username


def password_problem(password: object, username: str) -> str | None:
    """Why `password` cannot be set for `username`, or None when it can.

    12 to 128 characters, no rule on what they are; lowercased, it must not be
    the username. Never raises; anything that is not text is too short.
    """
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        return TOO_SHORT
    if len(password) > PASSWORD_MAX_LENGTH:
        return TOO_LONG
    if isinstance(username, str) and password.lower() == username.lower():
        return SAME_AS_USERNAME
    return None


def _encoded(password: str) -> bytes:
    # A lone surrogate, as JSON can carry, is encoded rather than raised on:
    # UnicodeEncodeError's message would quote it.
    return password.encode("utf-8", "surrogatepass")


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        _encoded(password),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=DIGEST_BYTES,
    )


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str) -> str:
    """The digest of `password`, with a fresh salt, as one string carrying its parameters.

    `scrypt$N$r$p$salt$digest`, salt and digest in base64. Whether the password
    may be set is `password_problem`'s question, asked before this.
    """
    if not isinstance(password, str):
        raise TypeError("a password must be text")
    salt = secrets.token_bytes(SALT_BYTES)
    return "$".join(
        (_SCHEME, str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P), _b64(salt), _b64(_derive(password, salt)))
    )


def _parse(stored: object) -> tuple[bytes, bytes] | None:
    """The salt and digest of a stored digest of ours; None for anything else."""
    if not isinstance(stored, str) or len(stored) > STORED_MAX_LENGTH:
        return None
    parts = stored.split("$")
    if len(parts) != 6:
        return None
    scheme, n, r, p, salt_text, digest_text = parts
    if scheme != _SCHEME or (n, r, p) != (str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P)):
        return None
    try:
        salt = base64.b64decode(salt_text.encode("ascii"), validate=True)
        digest = base64.b64decode(digest_text.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError):
        return None
    if len(salt) != SALT_BYTES or len(digest) != DIGEST_BYTES:
        return None
    return salt, digest


def verify_password(password: object, stored: object) -> bool:
    """Whether `password` is the one `stored` is the digest of.

    Never raises. A stored digest that is malformed or carries parameters
    other than ours is no match; so is a password that is not text. Either
    way one digest is still computed, so it costs what a real check does.
    """
    parsed = _parse(stored)
    if parsed is None or not isinstance(password, str):
        dummy_verify(password if isinstance(password, str) else "")
        return False
    salt, digest = parsed
    return hmac.compare_digest(_derive(password, salt), digest)


def dummy_verify(password: object) -> bool:
    """Compute one digest for a user that does not exist, and say no.

    An unknown username, an invalid one, or a tenant that is unknown or
    closed costs the same as a wrong password (sections 4.1 and 4.2).
    """
    derived = _derive(password if isinstance(password, str) else "", _DUMMY_SALT)
    hmac.compare_digest(derived, _DUMMY_DIGEST)
    return False


def temp_password_expired(expires_at: datetime | None, now: datetime) -> bool:
    """Whether a temporary password that runs out at `expires_at` has, at `now`.

    None is no temporary password, which never runs out. From the moment
    itself on, the password counts as wrong (section 4.2,
    workbench_account.temp_password_expires_at).
    """
    if expires_at is None:
        return False
    return now >= expires_at


def temp_password_expires_at(now: datetime) -> datetime:
    """When a temporary password set at `now` runs out."""
    return now + TEMP_PASSWORD_LIFETIME


def password_accepted(password: object, stored: object, temp_expires_at: datetime | None, now: datetime) -> bool:
    """Whether a login with `password` passes: the right one, and not a temporary one past its time.

    The digest is computed whether or not the password has run out, so the
    two cost the same.
    """
    matches = verify_password(password, stored)
    return matches and not temp_password_expired(temp_expires_at, now)


class IssuedSession:
    """A new session's token, for the cookie, and its SHA-256, for the database.

    Its repr names neither.
    """

    __slots__ = ("token", "token_hash")

    def __init__(self, token: str, token_hash: str):
        self.token = token
        self.token_hash = token_hash

    def __repr__(self) -> str:
        return "IssuedSession(token=<hidden>, token_hash=<hidden>)"


def session_token_hash(token: str) -> str:
    """The SHA-256 of a session token, 64 hex characters: all the database keeps of it."""
    if not isinstance(token, str):
        raise TypeError("a session token must be text")
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def new_session() -> IssuedSession:
    """A random session token and its SHA-256."""
    token = secrets.token_urlsafe(SESSION_TOKEN_BYTES)
    return IssuedSession(token, session_token_hash(token))


def csrf_token(session_token: str) -> str:
    """The anti-forgery token of a session, worked out from its token and never stored.

    The same session token always gives the same one, different ones give
    different ones, and it is not the token's SHA-256 the database keeps.
    """
    if not isinstance(session_token, str):
        raise TypeError("a session token must be text")
    return hmac.new(session_token.encode("utf-8", "surrogatepass"), _CSRF_LABEL, hashlib.sha256).hexdigest()


def csrf_matches(session_token: object, given: object) -> bool:
    """Whether `given` is the anti-forgery token of the session. Never raises."""
    if not isinstance(session_token, str) or not isinstance(given, str):
        return False
    try:
        given_bytes = given.encode("ascii")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(csrf_token(session_token).encode("ascii"), given_bytes)
