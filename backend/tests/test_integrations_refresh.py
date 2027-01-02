"""The business systems' switch, the checks it brings, and the thread fetching manifests (CHAT-TASK-191, 195, 237).

DESIGN_INTEGRATION.md 3.2 (I-4, I-10), 15.11 and 15.13's cleaning, and the
thread running with the web chat on and the switch off
(DESIGN_CONTACT_FORM.md 12.9), without a database: what is due, the cards to clear, and the keys that do not open, are
read from a real one in test_integrations_refresh_db.py. The lifespan's part
is in test_instance.py and the switch check's in test_switch_check.py.
"""
import base64
import logging
import threading
import time
from datetime import datetime
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import Settings, settings
from app.integrations import actions, refresh
from app.integrations import service as integrations
from app.tenancy import db as tenancy_db
from app.tenancy import vault

KEY = base64.b64encode(bytes([2]) * 32).decode()
# Not base64, and base64 of the wrong length: neither is ever printed.
NOT_BASE64 = "plain-words-not-base64!"
SHORT = base64.b64encode(b"sixteen-bytes-ok").decode()
REDIS = "redis://cache-words.example:6379/0"
NOW = datetime(2026, 12, 30, 12, 0, 0)


@pytest.fixture
def switched_on(monkeypatch):
    """On, with all three settings it needs fit."""
    monkeypatch.setattr(settings, "business_systems_enabled", True)
    monkeypatch.setattr(settings, "web_chat_enabled", True)
    monkeypatch.setattr(settings, "chatbot_secrets_key", KEY)
    monkeypatch.setattr(settings, "chatbot_secrets_key_previous", "")
    monkeypatch.setattr(settings, "redis_url", REDIS)


@pytest.fixture(autouse=True)
def no_thread_left():
    yield
    refresh.stop()


# --- the switch


def test_the_switch_is_off_by_default():
    assert Settings.model_fields["business_systems_enabled"].default is False


def test_switched_off_nothing_is_checked_nor_read(monkeypatch):
    monkeypatch.setattr(settings, "web_chat_enabled", False)
    monkeypatch.setattr(settings, "chatbot_secrets_key", "")
    monkeypatch.setattr(settings, "redis_url", "")
    with patch.object(vault, "load_keys", side_effect=AssertionError("read a key")), \
            patch.object(tenancy_db, "engine_from_url", side_effect=AssertionError("opened the database")):
        refresh.check_configuration()
        refresh.check_keys()


def test_switched_off_with_the_web_chat_off_no_thread_starts(monkeypatch):
    """CHAT-TASK-237: the thread comes with the web chat window; with both off there is none."""
    monkeypatch.setattr(settings, "web_chat_enabled", False)
    assert refresh.start() is None
    assert refresh._thread is None
    assert "business-systems" not in [thread.name for thread in threading.enumerate()]
    refresh.stop()


def test_switched_on_and_fit_the_check_passes(switched_on):
    refresh.check_configuration()


def _web_chat_off(monkeypatch):
    monkeypatch.setattr(settings, "web_chat_enabled", False)


def _no_key(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_secrets_key", "")


def _key_not_base64(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_secrets_key", NOT_BASE64)


def _key_too_short(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_secrets_key", SHORT)


def _no_redis(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", " ")


WRONG = [
    (_web_chat_off, "WEB_CHAT_ENABLED"),
    (_no_key, "CHATBOT_SECRETS_KEY must be set"),
    (_key_not_base64, "CHATBOT_SECRETS_KEY must be 32 random bytes"),
    (_key_too_short, "CHATBOT_SECRETS_KEY must be 32 random bytes"),
    (_no_redis, "REDIS_URL"),
]


@pytest.mark.parametrize("wrong, named", WRONG)
def test_switched_on_without_what_it_needs_is_refused_naming_it(switched_on, monkeypatch, wrong, named):
    wrong(monkeypatch)

    with pytest.raises(tenancy_db.InstanceError, match="BUSINESS_SYSTEMS_ENABLED is on") as refused:
        refresh.check_configuration()

    said = str(refused.value)
    assert named in said
    for value in (KEY, NOT_BASE64, SHORT, REDIS):
        assert value not in said


def test_each_thing_missing_is_named_at_once(switched_on, monkeypatch):
    for wrong in (_web_chat_off, _no_key, _no_redis):
        wrong(monkeypatch)

    with pytest.raises(tenancy_db.InstanceError) as refused:
        refresh.check_configuration()

    for named in ("WEB_CHAT_ENABLED", "CHATBOT_SECRETS_KEY", "REDIS_URL"):
        assert named in str(refused.value)


# --- fetching what is due


def test_a_manifest_is_due_an_hour_after_its_check_and_looked_for_every_five_minutes():
    assert refresh.DUE_AFTER.total_seconds() == 60 * 60
    assert refresh.INTERVAL_SECONDS == 5 * 60
    assert refresh.STOP_SECONDS == 5.0


class _Engine:
    """Stands in for an Engine: what reads or writes is replaced, so its connections are opened and never used."""

    def connect(self):
        return self

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_each_due_is_fetched_one_after_another_and_one_raising_does_not_stop_the_next(caplog):
    fetched = []

    def fetch(engine, integration_id):
        fetched.append(integration_id)
        if integration_id == 2:
            raise RuntimeError("words of the error's own, not logged")

    engine = _Engine()
    with patch.object(refresh, "due", return_value=[1, 2, 3]) as due, \
            patch.object(integrations, "fetch_manifest", fetch), \
            caplog.at_level(logging.ERROR, logger=refresh.logger.name):
        assert refresh.refresh_due(engine, NOW) == [1, 2, 3]

    assert fetched == [1, 2, 3]
    assert due.call_args.args[1] == NOW
    assert [record.getMessage() for record in caplog.records if record.name == refresh.logger.name] == [
        "integration 2: fetching its manifest failed (RuntimeError)"
    ]


def test_a_refusal_from_the_fetch_does_not_stop_the_next():
    fetched = []

    def fetch(engine, integration_id):
        fetched.append(integration_id)
        if integration_id == 1:
            raise integrations.service.Refused("no current outbound key")

    with patch.object(refresh, "due", return_value=[1, 2]), patch.object(integrations, "fetch_manifest", fetch):
        refresh.refresh_due(_Engine(), NOW)

    assert fetched == [1, 2]


def test_stopping_ends_the_round_between_two():
    stopping = threading.Event()
    fetched = []

    def fetch(engine, integration_id):
        fetched.append(integration_id)
        stopping.set()

    with patch.object(refresh, "due", return_value=[1, 2, 3]), patch.object(integrations, "fetch_manifest", fetch):
        assert refresh.refresh_due(_Engine(), NOW, stopping) == [1]

    assert fetched == [1]


# --- clearing the cards no one looks at


def _deadlock() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("UPDATE business_action", {}, pymysql.err.OperationalError(1213, "Deadlock found"))


def test_each_card_found_is_cleared_in_its_own_transaction_and_one_raising_does_not_stop_the_next(caplog):
    tried = []

    def clear(connection, action_id, now):
        tried.append((action_id, now))
        if action_id == 2:
            raise RuntimeError("words of the error's own, not logged")
        # The card pressed meanwhile is no longer what was found: left, and not counted.
        return action_id != 3

    with patch.object(actions, "cards_to_clear", return_value=[1, 2, 3, 4]) as found, \
            patch.object(actions, "clear_card", clear), \
            caplog.at_level(logging.ERROR, logger=refresh.logger.name):
        assert refresh.clean_cards(_Engine(), NOW) == [1, 4]

    assert found.call_args.args[1] == NOW
    assert tried == [(1, NOW), (2, NOW), (3, NOW), (4, NOW)]
    assert [record.getMessage() for record in caplog.records if record.name == refresh.logger.name] == [
        "business action 2: clearing it failed (RuntimeError)"
    ]


def test_a_card_whose_clearing_deadlocks_is_cleared_once_more_and_a_second_deadlock_is_logged(caplog):
    failures = {1: [_deadlock()], 2: [_deadlock(), _deadlock()]}
    tried = []

    def clear(connection, action_id, now):
        tried.append(action_id)
        if failures[action_id]:
            raise failures[action_id].pop(0)
        return True

    with patch.object(actions, "cards_to_clear", return_value=[1, 2]), patch.object(actions, "clear_card", clear), \
            caplog.at_level(logging.ERROR, logger=refresh.logger.name):
        assert refresh.clean_cards(_Engine(), NOW) == [1]

    assert tried == [1, 1, 2, 2]
    assert [record.getMessage() for record in caplog.records if record.name == refresh.logger.name] == [
        "business action 2: clearing it failed (OperationalError)"
    ]


def test_stopping_ends_the_clearing_between_two():
    stopping = threading.Event()
    tried = []

    def clear(connection, action_id, now):
        tried.append(action_id)
        stopping.set()
        return True

    with patch.object(actions, "cards_to_clear", return_value=[1, 2]), patch.object(actions, "clear_card", clear):
        assert refresh.clean_cards(_Engine(), NOW, stopping) == [1]

    assert tried == [1]


# --- the thread


@pytest.fixture
def rounds(switched_on, monkeypatch):
    """Each round of the thread, recorded as what it did and when; no database."""
    seen = []
    went = threading.Event()

    def clean(engine, now, stopping=None):
        seen.append(("clean", now))
        return []

    def round_(engine, now, stopping=None):
        seen.append(("fetch", now))
        went.set()
        return []

    monkeypatch.setattr(refresh, "clean_cards", clean)
    monkeypatch.setattr(refresh, "refresh_due", round_)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: _Engine())
    monkeypatch.setattr(refresh, "clock", lambda: NOW)
    return seen, went


@pytest.fixture
def no_cleaning(monkeypatch):
    monkeypatch.setattr(refresh, "clean_cards", lambda engine, now, stopping=None: [])


def test_switched_on_the_thread_looks_at_once_and_starting_again_is_the_same_thread(rounds):
    seen, went = rounds

    first = refresh.start()
    second = refresh.start()

    assert first is second and first.is_alive() and first.daemon
    assert [thread.name for thread in threading.enumerate()].count("business-systems") == 1
    assert went.wait(5)
    # The cards are cleared first, at the same moment.
    assert seen == [("clean", NOW), ("fetch", NOW)]


def test_cleaning_that_raises_is_logged_and_the_manifests_are_fetched_all_the_same(switched_on, monkeypatch, caplog):
    fetched = threading.Event()

    def raises(engine, now, stopping=None):
        raise RuntimeError("the database's own words")

    def round_(engine, now, stopping=None):
        fetched.set()
        return []

    monkeypatch.setattr(refresh, "clean_cards", raises)
    monkeypatch.setattr(refresh, "refresh_due", round_)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: _Engine())
    with caplog.at_level(logging.ERROR, logger=refresh.logger.name):
        refresh.start()
        assert fetched.wait(5)
        refresh.stop()

    said = [record.getMessage() for record in caplog.records if record.name == refresh.logger.name]
    assert said == ["Clearing the cards no one looks at failed (RuntimeError)"]


def test_stopping_ends_the_wait_at_once(rounds):
    _seen, went = rounds
    thread = refresh.start()
    assert went.wait(5)

    began = time.monotonic()
    refresh.stop()

    assert time.monotonic() - began < refresh.STOP_SECONDS
    assert not thread.is_alive()
    assert refresh._thread is None


def test_stopping_waits_no_longer_than_its_limit_for_a_fetch_that_hangs(switched_on, no_cleaning, monkeypatch):
    held = threading.Event()
    inside = threading.Event()

    def hangs(engine, now, stopping=None):
        inside.set()
        held.wait(30)
        return []

    monkeypatch.setattr(refresh, "refresh_due", hangs)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: _Engine())
    monkeypatch.setattr(refresh, "STOP_SECONDS", 0.2)
    thread = refresh.start()
    assert inside.wait(5)

    began = time.monotonic()
    refresh.stop()
    waited = time.monotonic() - began

    assert 0.15 <= waited < 2
    assert thread.is_alive()
    held.set()
    thread.join(5)
    assert not thread.is_alive()


def test_a_round_that_raises_is_logged_and_the_thread_goes_on(switched_on, no_cleaning, monkeypatch, caplog):
    calls = []
    twice = threading.Event()

    def raises(engine, now, stopping=None):
        calls.append(now)
        if len(calls) >= 2:
            twice.set()
        raise RuntimeError("the database's own words")

    monkeypatch.setattr(refresh, "refresh_due", raises)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: _Engine())
    monkeypatch.setattr(refresh, "INTERVAL_SECONDS", 0.01)
    with caplog.at_level(logging.ERROR, logger=refresh.logger.name):
        thread = refresh.start()
        assert twice.wait(5)
        refresh.stop()

    assert not thread.is_alive()
    said = [record.getMessage() for record in caplog.records if record.name == refresh.logger.name]
    assert said and set(said) == {"Looking for the manifests due failed (RuntimeError)"}


@pytest.fixture
def web_chat_only(monkeypatch):
    """The switch off and the web chat on, with no key, no Redis, and no key ever read (CHAT-TASK-237)."""
    monkeypatch.setattr(settings, "business_systems_enabled", False)
    monkeypatch.setattr(settings, "web_chat_enabled", True)
    monkeypatch.setattr(settings, "chatbot_secrets_key", "")
    monkeypatch.setattr(settings, "chatbot_secrets_key_previous", "")
    monkeypatch.setattr(settings, "redis_url", "")
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: _Engine())
    monkeypatch.setattr(refresh, "clock", lambda: NOW)
    monkeypatch.setattr(vault, "load_keys", _no_key_read)


def _no_key_read():
    raise AssertionError("read a key")


def test_switched_off_with_the_web_chat_on_the_thread_cleans_and_fetches_nothing(web_chat_only, monkeypatch, caplog):
    cleaned = threading.Event()
    seen = []

    def clean(engine, now, stopping=None):
        seen.append(("clean", now))
        cleaned.set()
        return []

    def fetch(engine, now, stopping=None):
        seen.append(("fetch", now))
        return []

    monkeypatch.setattr(refresh, "clean_cards", clean)
    monkeypatch.setattr(refresh, "refresh_due", fetch)
    monkeypatch.setattr(refresh, "due", lambda connection, now: seen.append(("due", now)) or [])
    monkeypatch.setattr(refresh, "check_configuration", lambda: seen.append(("check", None)))
    with caplog.at_level(logging.DEBUG, logger=refresh.logger.name):
        thread = refresh.start()
        assert thread is not None and thread.is_alive() and thread.daemon
        assert cleaned.wait(5)
        refresh.stop()

    assert not thread.is_alive()
    assert seen == [("clean", NOW)]
    assert [record for record in caplog.records if record.name == refresh.logger.name] == []


def test_switched_off_cleaning_that_raises_is_logged_and_the_next_round_cleans_again(web_chat_only, monkeypatch, caplog):
    calls = []
    twice = threading.Event()

    def raises(engine, now, stopping=None):
        calls.append(now)
        if len(calls) >= 2:
            twice.set()
        raise RuntimeError("the database's own words")

    monkeypatch.setattr(refresh, "clean_cards", raises)
    monkeypatch.setattr(refresh, "refresh_due", lambda engine, now, stopping=None: calls.append("fetched"))
    monkeypatch.setattr(refresh, "INTERVAL_SECONDS", 0.01)
    with caplog.at_level(logging.ERROR, logger=refresh.logger.name):
        thread = refresh.start()
        assert twice.wait(5)
        refresh.stop()

    assert not thread.is_alive()
    assert "fetched" not in calls and len(calls) >= 2
    said = [record.getMessage() for record in caplog.records if record.name == refresh.logger.name]
    assert said and set(said) == {"Clearing the cards no one looks at failed (RuntimeError)"}


def test_started_again_after_stopping_is_a_new_thread(rounds):
    first = refresh.start()
    refresh.stop()
    second = refresh.start()

    assert second is not first and second.is_alive()
    assert not first.is_alive()
