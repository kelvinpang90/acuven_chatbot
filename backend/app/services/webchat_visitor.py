"""Who a web chat visitor is, and their conversation's record (CHAT-TASK-164).

DESIGN_WEB_CHAT.md 4.2. A visitor is given a random credential when they send
their first sentence (D-5); the browser keeps it and sends it back. What is
filed is not the credential but `web-` and the first 40 hexadecimal digits of
its SHA-256 (D-6), so whoever reads the database or Redis cannot speak as the
visitor. The conversation is the visitor's record in app.services.user_store,
which lives 24 hours from its last write there (D-7); once it is gone the
credential is worth nothing, and a credential the server did not make finds no
record.

A record is found, not there, or cannot be read: Redis answered and has none
is the second, which the window answers by starting again; Redis not reached
(`user_store.offline()`) is the third, and the window keeps its credential and
retries. A new conversation, and an ended one, must reach Redis: one only in
this process's memory would be forgotten by the next restart, or come back
once Redis does.

Every call files under the turn's channel, as the user store does: the caller
is in `resolve.serving(...)` the web chat channel. The credential is never
logged, raised or shown in a repr here; the visitor's id may be.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time

from app.services import audit
from app.services.user_store import UserProfile, is_web_member, user_store

# The credential's randomness, and its form: 32 bytes as URL-safe base64 without padding.
CREDENTIAL_BYTES = 32
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{43}")
VISITOR_PREFIX = "web-"
VISITOR_HEX_DIGITS = 40


class VisitorUnavailable(RuntimeError):
    """The visitor's record could not be read or written where the next read looks; try again.

    The message names neither the credential nor anything the visitor said.
    """


def new_credential() -> str:
    """A new visitor's credential: 32 random bytes, as text safe in a header or a URL."""
    return secrets.token_urlsafe(CREDENTIAL_BYTES)


def is_credential(value: object) -> bool:
    """Whether `value` has the form `new_credential` gives; whether it was given is the record's to say."""
    return isinstance(value, str) and CREDENTIAL.fullmatch(value) is not None


def visitor_id(credential: str) -> str:
    """The id a credential's visitor is filed under: `web-` and 40 hexadecimal digits of its SHA-256.

    A value not in the credential's form is a ValueError that does not quote it.
    """
    if not is_credential(credential):
        raise ValueError("not a web chat credential")
    digest = hashlib.sha256(credential.encode("ascii")).hexdigest()
    return VISITOR_PREFIX + digest[:VISITOR_HEX_DIGITS]


def start(*, language: str, bot_id: str | None, member: str | None = None) -> str:
    """Open a new conversation and return its credential.

    The record holds the window's language, the bot that answers and a new
    conversation id. Not written to Redis, where one is configured, is
    VisitorUnavailable, and the copy the store kept in memory instead is
    dropped: the conversation does not exist anywhere, now or once Redis is
    back. Without a Redis memory is the whole store, as it is for everyone.

    `member` is whose the conversation is, None for an anonymous one
    (DESIGN_INTEGRATION.md 15.12): written here once and never again. One
    not in the member's form is a ValueError that does not quote it.
    """
    if member is not None and not is_web_member(member):
        raise ValueError("not a web chat member")
    credential = new_credential()
    key_id = visitor_id(credential)
    now = time.time()
    profile = UserProfile(
        key_id=key_id,
        bot_id=bot_id,
        conversation_id=audit.new_conversation_id(),
        language=language,
        first_seen=now,
        last_seen=now,
        web_member=member,
    )
    if not user_store.save(profile):
        user_store.delete(key_id)
        raise VisitorUnavailable("could not open a web chat conversation: the user store is not reachable")
    return credential


def find(credential: object) -> UserProfile | None:
    """The record of the credential's visitor; None when there is none.

    None is said only when the store was read and has none: a credential in
    another form (not looked up), one that was never given, or a conversation
    that has expired or ended. A store being skipped after a failure has not
    been read, and is VisitorUnavailable, whatever memory holds.
    """
    if not is_credential(credential):
        return None
    profile = user_store.get(visitor_id(credential))
    if user_store.offline():
        raise VisitorUnavailable("could not read the web chat conversation: the user store is not reachable")
    return profile


def end(credential: object) -> None:
    """End the credential's conversation: its record is deleted.

    A conversation not there any more is ended already. A delete that did not
    reach Redis is VisitorUnavailable: the record may still be there, and it
    is not said to be gone.
    """
    if not is_credential(credential):
        return
    if not user_store.delete(visitor_id(credential)):
        raise VisitorUnavailable("could not end the web chat conversation: the user store is not reachable")
