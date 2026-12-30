"""A web chat visitor and their conversation's record (CHAT-TASK-164): `app.services.webchat_visitor`.

DESIGN_WEB_CHAT.md 4.2. The record is the user store's, against the stand-in
Redis of test_user_store.py, on a web chat channel served as the turn's.
"""
import base64
import dataclasses
import hashlib
import json
import logging
import time
from unittest.mock import patch

import pytest

from app.services import user_store as us
from app.services import webchat_visitor as visitor
from app.services.user_store import UserStore
from app.tenancy import resolve
from tests.test_user_store import FakeRedis

WEB = resolve.ResolvedChannel(
    id=41,
    phone_number_id="",
    status="active",
    tenant_id=4,
    tenant_slug="acme",
    tenant_status="active",
    app_id="",
    business_token="",
    app_secret="",
    bot_selection="single",
    bot_key="acme-support",
    kind="webchat",
    site_key="ws_0123456789abcdef01234567",
)
DAY = 24 * 60 * 60


@pytest.fixture
def fake():
    return FakeRedis()


@pytest.fixture
def store(fake):
    """The store the module uses: one with the stand-in Redis, on the web chat channel."""
    store = UserStore("redis://stand-in:6379/0", client_factory=lambda url: fake)
    with patch.object(visitor, "user_store", store), resolve.serving(WEB):
        yield store


@pytest.fixture
def memory_only():
    store = UserStore("")
    with patch.object(visitor, "user_store", store), resolve.serving(WEB):
        yield store


def _key(visitor_id: str) -> str:
    return f"{us.KEY_PREFIX}{WEB.id}:{visitor_id}"


def _shown(error: BaseException) -> str:
    """Everything a log line or a traceback would print of `error` and its causes."""
    parts = []
    while error is not None:
        parts += [type(error).__name__, str(error), repr(error)]
        error = error.__cause__ or error.__context__
    return " ".join(parts)


def _later() -> float:
    """A moment past the store's pause after a failure."""
    return time.time() + us.RETRY_AFTER_SECONDS + 1


# --- the credential and the visitor's id


def test_a_credential_is_32_random_bytes_as_url_safe_text():
    credentials = {visitor.new_credential() for _ in range(20)}

    assert len(credentials) == 20
    for credential in credentials:
        assert visitor.is_credential(credential)
        assert len(base64.urlsafe_b64decode(credential + "=")) == 32


@pytest.mark.parametrize(
    "value",
    [None, 42, b"x" * 43, "", "A" * 42, "A" * 44, "A" * 42 + "+", "A" * 42 + "/", "A" * 42 + "=", " " + "A" * 42],
    ids=["none", "a number", "bytes", "empty", "short", "long", "plus", "slash", "padding", "space"],
)
def test_another_form_is_no_credential(value):
    assert not visitor.is_credential(value)


def test_one_credential_is_always_one_visitor_and_two_are_two():
    credential, other = visitor.new_credential(), visitor.new_credential()

    assert visitor.visitor_id(credential) == visitor.visitor_id(credential)
    assert visitor.visitor_id(credential) != visitor.visitor_id(other)


def test_the_visitors_id_is_web_and_the_first_40_digits_of_the_credentials_sha256():
    credential = visitor.new_credential()

    filed_as = visitor.visitor_id(credential)

    assert filed_as == "web-" + hashlib.sha256(credential.encode()).hexdigest()[:40]
    assert us.is_web_visitor(filed_as)
    assert us.identity(filed_as) == filed_as
    assert credential not in filed_as


def test_no_visitors_id_for_another_form_and_it_is_not_quoted():
    with pytest.raises(ValueError) as refused:
        visitor.visitor_id("not-a-credential-at-all")

    assert "not-a-credential-at-all" not in _shown(refused.value)


# --- a new conversation


def test_a_new_conversation_is_on_file_with_the_language_the_bot_and_a_conversation_id(store, fake):
    credential = visitor.start(language="zh", bot_id=WEB.bot_key)

    filed_as = visitor.visitor_id(credential)
    assert list(fake.values) == [_key(filed_as)]
    assert fake.expiries[_key(filed_as)] == DAY
    profile = visitor.find(credential)
    assert (profile.key_id, profile.phone, profile.user_id) == (filed_as, None, None)
    assert (profile.language, profile.bot_id) == ("zh", WEB.bot_key)
    assert profile.conversation_id
    assert profile.history == []


def test_each_new_conversation_has_its_own_conversation_id(store):
    first = visitor.find(visitor.start(language="en", bot_id=WEB.bot_key))
    second = visitor.find(visitor.start(language="en", bot_id=WEB.bot_key))

    assert first.key_id != second.key_id
    assert first.conversation_id != second.conversation_id


def test_a_new_conversation_redis_cannot_take_is_unavailable_and_not_found_once_redis_is_back(store, fake, caplog):
    caplog.set_level(logging.DEBUG)
    credential = visitor.new_credential()
    fake.fail = True
    with patch.object(visitor, "new_credential", return_value=credential):
        with pytest.raises(visitor.VisitorUnavailable) as refused:
            visitor.start(language="en", bot_id=WEB.bot_key)

    assert store._memory == {}
    assert fake.values == {}
    # While the store pauses it is still not readable, and says so.
    with pytest.raises(visitor.VisitorUnavailable):
        visitor.find(credential)
    fake.fail = False
    with patch.object(us.time, "time", return_value=_later()):
        assert visitor.find(credential) is None
    assert credential not in _shown(refused.value)
    assert credential not in caplog.text


def test_without_redis_a_new_conversation_is_kept_in_memory(memory_only):
    credential = visitor.start(language="ms", bot_id=WEB.bot_key)

    assert visitor.find(credential).language == "ms"
    assert list(memory_only._memory) == [_key(visitor.visitor_id(credential))]


# --- finding a conversation: there, not there, or not readable


def test_a_credential_never_given_is_no_conversation(store):
    assert visitor.find(visitor.new_credential()) is None


@pytest.mark.parametrize("value", [None, "", "short", "A" * 42 + "="], ids=["none", "empty", "short", "padding"])
def test_a_credential_in_another_form_is_no_conversation_and_is_not_looked_up(store, fake, value):
    assert visitor.find(value) is None

    assert fake.calls == 0


def test_a_conversation_redis_cannot_read_is_unavailable_not_none(store, fake, caplog):
    caplog.set_level(logging.DEBUG)
    credential = visitor.start(language="en", bot_id=WEB.bot_key)
    fake.fail = True

    with pytest.raises(visitor.VisitorUnavailable) as refused:
        visitor.find(credential)

    assert credential not in _shown(refused.value)
    assert credential not in caplog.text
    # Back, it is the same conversation (DESIGN_WEB_CHAT.md section 8, example 11a).
    fake.fail = False
    with patch.object(us.time, "time", return_value=_later()):
        assert visitor.find(credential).key_id == visitor.visitor_id(credential)


def test_a_conversation_expired_is_none(memory_only):
    credential = visitor.start(language="en", bot_id=WEB.bot_key)

    with patch.object(us.time, "time", return_value=time.time() + DAY + 1):
        assert visitor.find(credential) is None


def test_a_conversation_is_found_only_on_its_own_channel(store):
    credential = visitor.start(language="en", bot_id=WEB.bot_key)
    other = dataclasses.replace(WEB, id=42, site_key="ws_fedcba9876543210fedcba98")

    with resolve.serving(other):
        assert visitor.find(credential) is None
    assert visitor.find(credential) is not None


# --- ending a conversation


def test_ending_a_conversation_deletes_its_record(store, fake):
    credential = visitor.start(language="en", bot_id=WEB.bot_key)

    visitor.end(credential)

    assert fake.values == {}
    assert visitor.find(credential) is None
    # Ended again: already ended.
    visitor.end(credential)


def test_an_answer_coming_back_after_the_end_is_not_written_back(store, fake):
    """DESIGN_WEB_CHAT.md D-8 and section 13, rule 5."""
    credential = visitor.start(language="en", bot_id=WEB.bot_key)
    profile = visitor.find(credential)
    visitor.end(credential)

    profile.add_message("assistant", "an answer")
    assert store.save(profile, only_if_present=True) is False

    assert fake.values == {}
    assert store._memory == {}
    assert visitor.find(credential) is None


def test_an_end_redis_did_not_take_is_unavailable_and_not_said_to_be_done(store, fake, caplog):
    caplog.set_level(logging.DEBUG)
    credential = visitor.start(language="en", bot_id=WEB.bot_key)
    fake.fail = True

    with pytest.raises(visitor.VisitorUnavailable) as refused:
        visitor.end(credential)

    assert credential not in _shown(refused.value)
    assert credential not in caplog.text
    fake.fail = False
    with patch.object(us.time, "time", return_value=_later()):
        assert visitor.find(credential) is not None


def test_ending_a_credential_in_another_form_does_nothing(store, fake):
    visitor.end("not-a-credential")

    assert fake.calls == 0


def test_without_redis_ending_a_conversation_is_done(memory_only):
    credential = visitor.start(language="en", bot_id=WEB.bot_key)

    visitor.end(credential)

    assert memory_only._memory == {}
    assert visitor.find(credential) is None


# --- whose the conversation is (DESIGN_INTEGRATION.md 15.12, CHAT-TASK-193)


MEMBER = "member-0b6a3f7e-2c1d-4e5f-fake"


def test_a_new_conversation_is_anonymous_unless_a_member_is_given(store):
    assert visitor.find(visitor.start(language="en", bot_id=WEB.bot_key)).web_member is None

    profile = visitor.find(visitor.start(language="en", bot_id=WEB.bot_key, member=MEMBER))
    assert profile.web_member == MEMBER
    assert profile.history == []


@pytest.mark.parametrize(
    "member", ["", "has space", "x" * 129, "café", 42, b"member"],
    ids=["empty", "a space", "129 characters", "not ascii", "a number", "bytes"],
)
def test_a_member_in_another_form_opens_nothing_and_is_not_quoted(store, fake, member):
    with pytest.raises(ValueError) as refused:
        visitor.start(language="en", bot_id=WEB.bot_key, member=member)

    assert fake.values == {} and store._memory == {}
    if isinstance(member, str) and member:
        assert member not in _shown(refused.value)


def test_the_member_is_written_on_the_record_but_not_in_its_repr(store, fake):
    credential = visitor.start(language="en", bot_id=WEB.bot_key, member=MEMBER)

    [raw] = fake.values.values()
    assert json.loads(raw)["web_member"] == MEMBER
    assert MEMBER not in repr(visitor.find(credential))


def test_the_member_stays_as_it_was_opened_when_the_record_is_written_back(store):
    credential = visitor.start(language="en", bot_id=WEB.bot_key, member=MEMBER)

    profile = visitor.find(credential)
    profile.language = "zh"
    profile.add_message("user", "我的订单到哪了")
    assert store.save(profile, only_if_present=True) is True

    again = visitor.find(credential)
    assert (again.language, again.web_member) == ("zh", MEMBER)


# --- the credential is not shown


def test_the_credential_is_in_no_record_and_no_repr(store, fake):
    credential = visitor.start(language="en", bot_id=WEB.bot_key)
    profile = visitor.find(credential)

    assert credential not in repr(profile)
    for key, raw in fake.values.items():
        assert credential not in key
        assert credential not in raw
