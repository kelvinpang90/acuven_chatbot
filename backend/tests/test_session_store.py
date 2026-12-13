import dataclasses
import time
from datetime import date
from unittest.mock import patch

import pytest

from app import session_store as ss
from app.config import settings
from app.session_store import SessionStore
from app.tenancy import resolve


def test_daily_rate_limit_blocks_after_threshold():
    store = SessionStore(daily_msg_limit=3)
    phone = "+60123456789"

    assert store.check_and_increment_daily_count(phone) is True
    assert store.check_and_increment_daily_count(phone) is True
    assert store.check_and_increment_daily_count(phone) is True
    assert store.check_and_increment_daily_count(phone) is False


def test_daily_rate_limit_is_per_phone_number():
    store = SessionStore(daily_msg_limit=1)
    assert store.check_and_increment_daily_count("+60111") is True
    assert store.check_and_increment_daily_count("+60222") is True
    assert store.check_and_increment_daily_count("+60111") is False


def test_message_id_dedup_detects_repeat():
    store = SessionStore(daily_msg_limit=100)
    assert store.is_duplicate_message("wamid.ABC123") is False
    assert store.is_duplicate_message("wamid.ABC123") is True
    assert store.is_duplicate_message("wamid.DEF456") is False


# --- per channel, and in Redis (CHAT-TASK-014) ----------------------------------


def _channel(channel_id: int, daily_limit: int | None = None) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id=f"30000000{channel_id}",
        status="active",
        tenant_id=channel_id,
        tenant_slug=f"tenant-{channel_id}",
        tenant_status="active",
        app_id=f"10000000{channel_id}",
        business_token="demo-token",
        app_secret="demo-secret",
        daily_limit=daily_limit,
    )


ACME = _channel(21)
BETA = _channel(22)


class FakeRedis:
    """`set` with `nx` and `ex`, `get`, `incr`, `expire`, and a fail switch: what the session store uses."""

    def __init__(self):
        self.values: dict[str, object] = {}
        self.expiries: dict[str, int] = {}
        self.fail = False
        self.calls = 0

    def _check(self):
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis is down")

    def set(self, key, value, nx=False, ex=None):
        self._check()
        if nx and key in self.values:
            return None
        self.values[key] = value
        self.expiries[key] = ex
        return True

    def get(self, key):
        self._check()
        return self.values.get(key)

    def delete(self, key):
        self._check()
        self.expiries.pop(key, None)
        return 1 if self.values.pop(key, None) is not None else 0

    def incr(self, key):
        self._check()
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    def expire(self, key, seconds):
        self._check()
        self.expiries[key] = seconds
        return True


@pytest.fixture
def fake():
    return FakeRedis()


def _on(fake: FakeRedis, daily_msg_limit: int = 100) -> SessionStore:
    """A SessionStore on `fake`, as the module's would be with REDIS_URL set."""
    with patch.object(ss, "_redis_url", "redis://stand-in:6379/0"), \
            patch.object(ss, "_client_factory", lambda url: fake):
        return SessionStore(daily_msg_limit=daily_msg_limit)


def test_a_second_process_recognises_a_message_the_first_one_handled(fake):
    first, second = _on(fake), _on(fake)

    assert first.is_duplicate_message("wamid.ABC123") is False
    assert second.is_duplicate_message("wamid.ABC123") is True
    assert first._seen_message_ids == {} and second._seen_message_ids == {}


def test_two_processes_count_against_one_ceiling(fake):
    first, second = _on(fake, daily_msg_limit=2), _on(fake, daily_msg_limit=2)

    assert first.check_and_increment_daily_count("60111222333") is True
    assert second.check_and_increment_daily_count("60111222333") is True
    assert first.check_and_increment_daily_count("60111222333") is False
    assert second.check_and_increment_daily_count("60111222333") is False


def test_the_keys_carry_the_instance_and_the_channel(fake):
    store = _on(fake)
    with resolve.serving(ACME):
        store.is_duplicate_message("wamid.ABC123")
        store.check_and_increment_daily_count("60111222333")

    today = date.today().isoformat()
    env = settings.chatbot_env
    assert sorted(fake.values) == [
        f"chat:daily:{env}:21:60111222333:{today}",
        f"chat:seen:{env}:21:wamid.ABC123",
    ]
    assert set(fake.expiries.values()) == {2 * 24 * 60 * 60}


def test_the_customer_is_counted_under_the_key_the_caller_gives(fake):
    store = _on(fake)
    with resolve.serving(ACME):
        store.check_and_increment_daily_count("MY.13491208655302741918")

    assert f"chat:daily:{settings.chatbot_env}:21:MY.13491208655302741918:{date.today().isoformat()}" in fake.values


def test_a_count_gets_its_expiry_when_it_is_first_written_only(fake):
    store = _on(fake)
    with resolve.serving(ACME):
        store.check_and_increment_daily_count("60111222333")
        [key] = fake.values
        fake.expiries[key] = 30  # as if most of the two days had gone
        store.check_and_increment_daily_count("60111222333")

    assert fake.expiries[key] == 30


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_each_channel_counts_against_its_own_limit(fake, backend):
    store = _on(fake, daily_msg_limit=5) if backend == "redis" else SessionStore(daily_msg_limit=5)
    one = dataclasses.replace(ACME, daily_limit=1)
    two = dataclasses.replace(BETA, daily_limit=2)

    with resolve.serving(one):
        assert store.check_and_increment_daily_count("60111222333") is True
        assert store.check_and_increment_daily_count("60111222333") is False
    with resolve.serving(two):
        assert store.check_and_increment_daily_count("60111222333") is True
        assert store.check_and_increment_daily_count("60111222333") is True
        assert store.check_and_increment_daily_count("60111222333") is False


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_a_channel_without_a_limit_of_its_own_uses_the_constructors(fake, backend):
    store = _on(fake, daily_msg_limit=1) if backend == "redis" else SessionStore(daily_msg_limit=1)

    with resolve.serving(ACME):
        assert store.check_and_increment_daily_count("60111222333") is True
        assert store.check_and_increment_daily_count("60111222333") is False


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_a_message_id_is_seen_per_channel(fake, backend):
    store = _on(fake) if backend == "redis" else SessionStore(daily_msg_limit=100)

    with resolve.serving(ACME):
        assert store.is_duplicate_message("wamid.ABC123") is False
    with resolve.serving(BETA):
        assert store.is_duplicate_message("wamid.ABC123") is False
        assert store.is_duplicate_message("wamid.ABC123") is True


def test_a_redis_that_fails_falls_back_to_memory_and_is_not_retried_at_once(fake):
    store = _on(fake, daily_msg_limit=1)
    fake.fail = True

    assert store.is_duplicate_message("wamid.ABC123") is False
    calls = fake.calls
    assert store.is_duplicate_message("wamid.ABC123") is True
    assert store.check_and_increment_daily_count("60111222333") is True
    assert store.check_and_increment_daily_count("60111222333") is False
    assert fake.calls == calls

    fake.fail = False
    with patch.object(ss.time, "time", return_value=time.time() + ss.RETRY_AFTER_SECONDS + 1):
        assert store.is_duplicate_message("wamid.DEF456") is False
    assert fake.calls > calls


def test_a_redis_that_cannot_be_reached_falls_back_to_memory():
    def explode(url):
        raise ConnectionError("no route to host")

    with patch.object(ss, "_redis_url", "redis://gone:6379/0"), patch.object(ss, "_client_factory", explode):
        store = SessionStore(daily_msg_limit=1)

    assert store.is_duplicate_message("wamid.ABC123") is False
    assert store.is_duplicate_message("wamid.ABC123") is True


# --- taking a seen id back (CHAT-TASK-038) ---------------------------------------


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_a_forgotten_id_is_handled_again(fake, backend):
    store = _on(fake) if backend == "redis" else SessionStore(daily_msg_limit=100)

    with resolve.serving(ACME):
        assert store.is_duplicate_message("wamid.EXAMPLE-SEEN-1") is False
        store.forget_message("wamid.EXAMPLE-SEEN-1")
        assert store.is_duplicate_message("wamid.EXAMPLE-SEEN-1") is False
        assert store.is_duplicate_message("wamid.EXAMPLE-SEEN-1") is True


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_forgetting_an_id_on_one_channel_leaves_the_other_channels(fake, backend):
    store = _on(fake) if backend == "redis" else SessionStore(daily_msg_limit=100)

    with resolve.serving(ACME):
        store.is_duplicate_message("wamid.EXAMPLE-SEEN-1")
    with resolve.serving(BETA):
        store.is_duplicate_message("wamid.EXAMPLE-SEEN-1")
        store.forget_message("wamid.EXAMPLE-SEEN-1")
    with resolve.serving(ACME):
        assert store.is_duplicate_message("wamid.EXAMPLE-SEEN-1") is True


def test_forgetting_an_id_drops_it_from_memory_and_from_redis(fake):
    store = _on(fake)
    with resolve.serving(ACME):
        fake.fail = True
        store.is_duplicate_message("wamid.EXAMPLE-SEEN-1")  # into memory
        fake.fail = False
        with patch.object(ss.time, "time", return_value=time.time() + ss.RETRY_AFTER_SECONDS + 1):
            assert store.is_duplicate_message("wamid.EXAMPLE-SEEN-2") is False  # into Redis
            fake.values[f"chat:seen:{settings.chatbot_env}:21:wamid.EXAMPLE-SEEN-1"] = "1"

            store.forget_message("wamid.EXAMPLE-SEEN-1")
            store.forget_message("wamid.EXAMPLE-SEEN-2")

    assert store._seen_message_ids == {}
    assert fake.values == {}


def test_a_redis_that_fails_to_forget_is_raised_with_the_memory_cleared(fake):
    store = _on(fake)
    with resolve.serving(ACME):
        store.is_duplicate_message("wamid.EXAMPLE-SEEN-1")
        store._seen_message_ids[f"chat:seen:{settings.chatbot_env}:21:wamid.EXAMPLE-SEEN-1"] = time.time()
        fake.fail = True

        with pytest.raises(ConnectionError):
            store.forget_message("wamid.EXAMPLE-SEEN-1")

    assert store._seen_message_ids == {}
    assert f"chat:seen:{settings.chatbot_env}:21:wamid.EXAMPLE-SEEN-1" in fake.values


def test_forgetting_an_id_never_seen_is_nothing(fake):
    store = _on(fake)

    with resolve.serving(ACME):
        store.forget_message("wamid.EXAMPLE-SEEN-1")
        assert store.is_duplicate_message("wamid.EXAMPLE-SEEN-1") is False


# --- the ids of what we sent ourselves (CHAT-TASK-037) ---------------------------
#
# The channel is given, not the turn's: these run outside any `resolve.serving`
# of ACME or BETA on purpose.


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_a_marked_id_was_sent_and_another_was_not(fake, backend):
    store = _on(fake) if backend == "redis" else SessionStore(daily_msg_limit=100)

    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")

    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is True
    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-2") is False


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_a_sent_id_is_kept_per_channel(fake, backend):
    store = _on(fake) if backend == "redis" else SessionStore(daily_msg_limit=100)

    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")

    assert store.was_sent(BETA, "wamid.EXAMPLE-SENT-1") is False
    store.mark_sent(BETA, "wamid.EXAMPLE-SENT-1")
    assert store.was_sent(BETA, "wamid.EXAMPLE-SENT-1") is True


def test_a_sent_id_is_kept_under_its_own_key_for_two_days(fake):
    store = _on(fake)

    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")

    key = f"chat:sent:{settings.chatbot_env}:21:wamid.EXAMPLE-SENT-1"
    assert list(fake.values) == [key]
    assert fake.expiries == {key: 2 * 24 * 60 * 60}
    assert store._sent_message_ids == {}


def test_the_sent_key_is_the_given_channels_not_the_turns(fake):
    store = _on(fake)

    with resolve.serving(BETA):
        store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")

    assert list(fake.values) == [f"chat:sent:{settings.chatbot_env}:21:wamid.EXAMPLE-SENT-1"]


def test_asking_whether_an_id_was_sent_writes_nothing(fake):
    store = _on(fake)

    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is False

    assert fake.values == {} and store._sent_message_ids == {}


def test_a_sent_id_falls_back_to_memory_and_is_still_known_once_redis_is_back(fake):
    store = _on(fake)
    fake.fail = True

    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")
    calls = fake.calls
    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is True
    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-2")
    assert fake.calls == calls

    fake.fail = False
    with patch.object(ss.time, "time", return_value=time.time() + ss.RETRY_AFTER_SECONDS + 1):
        assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is True
        assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-3") is False
    assert fake.calls > calls
    assert fake.values == {}


def test_a_sent_id_is_read_from_redis_before_memory(fake):
    store = _on(fake)
    _on(fake).mark_sent(ACME, "wamid.EXAMPLE-SENT-1")

    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is True
    assert store._sent_message_ids == {}


def test_a_redis_that_fails_while_asked_answers_from_memory(fake):
    store = _on(fake)
    fake.fail = True

    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is False
    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")
    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is True


def test_reset_forgets_the_sent_ids_in_memory():
    store = SessionStore(daily_msg_limit=100)
    store.mark_sent(ACME, "wamid.EXAMPLE-SENT-1")

    store.reset()

    assert store.was_sent(ACME, "wamid.EXAMPLE-SENT-1") is False


def test_the_module_level_store_reads_its_url_and_limit_from_settings():
    assert ss.session_store._url == settings.redis_url
    assert ss.session_store._daily_msg_limit == settings.whatsapp_daily_msg_limit


def test_the_redis_client_times_out_within_a_second():
    assert ss.CONNECT_TIMEOUT_SECONDS <= 1.0
    assert ss.OPERATION_TIMEOUT_SECONDS <= 1.0
    assert ss.RETRY_AFTER_SECONDS == 30.0
