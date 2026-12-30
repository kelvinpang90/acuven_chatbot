import hashlib
import logging
import threading
import time
from unittest.mock import patch

import pytest

from app.config import settings
from app.services import webchat_limits as wl
from app.services.webchat_limits import DAY, MINUTE, OK, ConversationBusy, NoSlot, WebchatLimits
from app.tenancy import resolve

VISITOR = "web-" + "a" * 40
OTHER_VISITOR = "web-" + "b" * 40
SOURCE = "198.51.100.7"


def _channel(channel_id: int = 31, daily_limit: int = 1000, site_daily_limit: int = 100_000):
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id="",
        status="active",
        tenant_id=channel_id,
        tenant_slug=f"tenant-{channel_id}",
        tenant_status="active",
        app_id="",
        business_token="",
        app_secret="",
        daily_limit=daily_limit,
        kind=resolve.WEBCHAT,
        site_key="ws_" + "0" * 24,
        site_daily_limit=site_daily_limit,
    )


def _visitor(n: int) -> str:
    return f"web-{n:040x}"


def _source(n: int) -> str:
    return f"203.0.113.{n % 250 + 1}" if n < 250 else f"192.0.2.{n % 250 + 1}"


class Clock:
    """The module's clock, at noon local time on a fixed day."""

    def __init__(self):
        self.now = time.mktime((2026, 12, 27, 12, 0, 0, 0, 0, -1))

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


class FakeRedis:
    """The three scripts, `set` with `nx` and `ex`, expiries on the same clock, and a fail switch."""

    def __init__(self, clock: Clock):
        self.clock = clock
        self.values: dict[str, object] = {}
        self.ttls: dict[str, int] = {}
        self.expires: dict[str, float] = {}
        self.fail = False
        self.calls = 0
        self.mutex = threading.Lock()

    def _check(self):
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis is down")

    def _expire_due(self, key):
        until = self.expires.get(key)
        if until is not None and until <= self.clock():
            self._drop(key)

    def _drop(self, key):
        self.values.pop(key, None)
        self.ttls.pop(key, None)
        self.expires.pop(key, None)

    def _set_expiry(self, key, seconds):
        self.ttls[key] = int(seconds)
        self.expires[key] = self.clock() + int(seconds)

    def eval(self, script, numkeys, *args):
        self._check()
        assert numkeys == 1
        key, *argv = args
        with self.mutex:
            self._expire_due(key)
            if script == wl.COUNT_SCRIPT:
                count = int(self.values.get(key, 0))
                if count >= int(argv[0]):
                    return 0
                self.values[key] = count + 1
                if key not in self.expires:
                    self._set_expiry(key, argv[1])
                return 1
            if script == wl.TAKE_SCRIPT:
                if key in self.values:
                    return self.values[key]
                self.values[key] = argv[0]
                self._set_expiry(key, argv[1])
                return ""
            if script == wl.RELEASE_SCRIPT:
                if self.values.get(key) == argv[0]:
                    self._drop(key)
                    return 1
                return 0
        raise AssertionError("an unknown script")

    def set(self, key, value, nx=False, ex=None):
        self._check()
        with self.mutex:
            self._expire_due(key)
            if nx and key in self.values:
                return None
            self.values[key] = value
            self._set_expiry(key, ex)
            return True


@pytest.fixture
def clock():
    c = Clock()
    with patch.object(wl, "_clock", c):
        yield c


@pytest.fixture
def fake(clock):
    return FakeRedis(clock)


def _on(fake: FakeRedis) -> WebchatLimits:
    with patch.object(wl, "_redis_url", "redis://stand-in:6379/0"), \
            patch.object(wl, "_client_factory", lambda url: fake):
        return WebchatLimits()


def _in_memory() -> WebchatLimits:
    with patch.object(wl, "_redis_url", ""):
        return WebchatLimits()


@pytest.fixture(params=["redis", "memory"])
def backend(request, fake):
    if request.param == "redis":
        return _on(fake), fake
    return _in_memory(), None


def _counted(limits: WebchatLimits, fake: FakeRedis | None, prefix: str) -> int:
    pairs = fake.values.items() if fake is not None else ((k, v[0]) for k, v in limits._counts.items())
    return sum(int(v) for k, v in pairs if k.startswith(prefix))


# --- each step, at its limit ----------------------------------------------------


def test_a_conversation_is_let_through_up_to_its_daily_limit(backend, clock):
    limits, _ = backend
    channel = _channel(daily_limit=3)

    assert [limits.count_message(channel, VISITOR, _source(n)) for n in range(4)] == [OK, OK, OK, DAY]
    assert limits.count_message(channel, OTHER_VISITOR, SOURCE) == OK
    clock.advance(24 * 60 * 60)
    assert limits.count_message(channel, VISITOR, SOURCE) == OK


def test_a_source_is_let_through_ten_a_minute_counted_from_its_first(backend, clock):
    limits, _ = backend
    channel = _channel()
    clock.advance(50)  # 12:00:50: the clock's minute turns ten seconds in

    assert limits.count_message(channel, _visitor(0), SOURCE) == OK
    clock.advance(30)
    assert [limits.count_message(channel, _visitor(n), SOURCE) for n in range(1, 10)] == [OK] * 9
    assert limits.count_message(channel, _visitor(10), SOURCE) == MINUTE
    clock.advance(29)  # 59 seconds after the first
    assert limits.count_message(channel, _visitor(11), SOURCE) == MINUTE
    clock.advance(1)
    assert limits.count_message(channel, _visitor(12), SOURCE) == OK


def test_a_source_is_let_through_a_hundred_a_day(backend, clock):
    limits, _ = backend
    channel = _channel()

    for n in range(100):
        if n % 10 == 0:
            clock.advance(60)
        assert limits.count_message(channel, _visitor(n), SOURCE) == OK
    clock.advance(60)
    assert limits.count_message(channel, _visitor(100), SOURCE) == DAY
    assert limits.count_message(channel, _visitor(101), "198.51.100.8") == OK
    clock.advance(24 * 60 * 60)
    assert limits.count_message(channel, _visitor(102), SOURCE) == OK


def test_the_site_is_let_through_up_to_its_daily_limit(backend, clock):
    limits, _ = backend
    channel = _channel(site_daily_limit=3)

    assert [limits.count_message(channel, _visitor(n), _source(n)) for n in range(4)] == [OK, OK, OK, DAY]
    assert limits.count_message(_channel(channel_id=32, site_daily_limit=3), VISITOR, SOURCE) == OK
    clock.advance(24 * 60 * 60)
    assert limits.count_message(channel, _visitor(9), _source(9)) == OK


def test_a_site_without_a_limit_of_its_own_has_a_thousand(backend):
    limits, _ = backend
    channel = _channel(site_daily_limit=None)

    assert all(limits.count_message(channel, _visitor(n), _source(n)) == OK for n in range(1000))
    assert limits.count_message(channel, _visitor(1000), _source(1000)) == DAY


def test_check_again_counts_the_sources_minute_alone_shared_with_sentences(backend, clock):
    """CHAT-TASK-197: ten a minute in all, sentences and "check again" together; no day is counted."""
    limits, fake = backend
    channel = _channel()

    assert [limits.count_message(channel, _visitor(n), SOURCE) for n in range(6)] == [OK] * 6
    assert [limits.count_minute(channel, SOURCE) for _ in range(5)] == [OK] * 4 + [MINUTE]
    assert limits.count_message(channel, _visitor(6), SOURCE) == MINUTE
    assert limits.count_minute(channel, "198.51.100.8") == OK

    assert _counted(limits, fake, wl.SOURCE_MINUTE_PREFIX) == 11
    assert _counted(limits, fake, wl.SOURCE_DAY_PREFIX) == 6
    assert _counted(limits, fake, wl.CONVERSATION_PREFIX) == 7
    clock.advance(60)
    assert limits.count_minute(channel, SOURCE) == OK


def test_check_again_is_let_through_with_the_day_used_up(backend, clock):
    limits, _ = backend
    channel = _channel(site_daily_limit=1)
    assert limits.count_message(channel, VISITOR, SOURCE) == OK
    assert limits.count_message(channel, OTHER_VISITOR, "198.51.100.8") == DAY

    assert limits.count_minute(channel, "198.51.100.8") == OK


def test_a_source_opens_fifty_conversations_a_day(backend, clock):
    limits, _ = backend
    channel = _channel()

    assert [limits.count_new_conversation(channel, SOURCE) for _ in range(51)] == [OK] * 50 + [DAY]
    assert limits.count_new_conversation(channel, "198.51.100.8") == OK
    clock.advance(24 * 60 * 60)
    assert limits.count_new_conversation(channel, SOURCE) == OK


# --- in order, and a refusal counts nothing after it ------------------------------


def test_a_refused_conversation_counts_neither_the_source_nor_the_site(backend):
    limits, fake = backend
    channel = _channel(daily_limit=1)

    assert limits.count_message(channel, VISITOR, SOURCE) == OK
    assert limits.count_message(channel, VISITOR, SOURCE) == DAY

    assert _counted(limits, fake, wl.CONVERSATION_PREFIX) == 1
    assert _counted(limits, fake, wl.SOURCE_MINUTE_PREFIX) == 1
    assert _counted(limits, fake, wl.SOURCE_DAY_PREFIX) == 1
    assert _counted(limits, fake, wl.SITE_PREFIX) == 1


def test_a_source_refused_for_the_minute_is_counted_in_the_conversation_only(backend):
    limits, fake = backend
    channel = _channel()

    assert [limits.count_message(channel, VISITOR, SOURCE) for _ in range(12)] == [OK] * 10 + [MINUTE] * 2

    assert _counted(limits, fake, wl.CONVERSATION_PREFIX) == 12
    assert _counted(limits, fake, wl.SOURCE_MINUTE_PREFIX) == 10
    assert _counted(limits, fake, wl.SOURCE_DAY_PREFIX) == 10
    assert _counted(limits, fake, wl.SITE_PREFIX) == 10


def test_a_source_refused_for_the_day_does_not_count_the_site(backend, clock):
    limits, fake = backend
    channel = _channel()
    for n in range(101):
        if n % 10 == 0:
            clock.advance(60)
        limits.count_message(channel, _visitor(n), SOURCE)

    assert _counted(limits, fake, wl.SOURCE_DAY_PREFIX) == 100
    assert _counted(limits, fake, wl.SITE_PREFIX) == 100


# --- the source: normalised, digested, never shown -------------------------------


def test_one_ipv6_64_is_one_source_and_two_ipv4_addresses_are_two(backend):
    limits, _ = backend
    channel = _channel()

    answers = [limits.count_message(channel, _visitor(n), "2001:db8:1:2::1" if n % 2 else "2001:db8:1:2:ffff::9")
               for n in range(11)]
    assert answers == [OK] * 10 + [MINUTE]
    assert limits.count_message(channel, _visitor(20), "2001:db8:1:3::1") == OK

    assert all(limits.count_message(channel, _visitor(30 + n), "192.0.2.1") == OK for n in range(10))
    assert all(limits.count_message(channel, _visitor(40 + n), "192.0.2.2") == OK for n in range(10))


def test_the_keys_hold_the_digest_and_expire_within_a_day(fake, clock, caplog):
    limits = _on(fake)
    channel = _channel(site_daily_limit=1)
    caplog.set_level(logging.DEBUG)
    sources = ["2001:db8:1:2::1", "192.0.2.1"]

    for source in sources:
        limits.count_message(channel, VISITOR, source)
        limits.count_new_conversation(channel, source)
    limits.take_conversation(channel, VISITOR, "m-1")
    fake.fail = True
    limits.count_message(channel, OTHER_VISITOR, sources[0])

    digests = [hashlib.sha256(text.encode()).hexdigest() for text in ("2001:db8:1:2::/64", "192.0.2.1")]
    env = settings.chatbot_env
    assert f"{wl.SOURCE_MINUTE_PREFIX}{env}:31:{digests[0]}" in fake.values
    assert f"{wl.SOURCE_MINUTE_PREFIX}{env}:31:{digests[1]}" in fake.values
    assert all(key.startswith("chat:web-") and f":{env}:31:" in key for key in fake.values)
    assert set(fake.ttls) == set(fake.values)
    assert all(0 < ttl <= 24 * 60 * 60 for ttl in fake.ttls.values())
    shown = sources + ["2001:db8:1:2::/64"]
    for key in fake.values:
        assert not any(text in key for text in shown)
    logged = caplog.text
    assert "web chat limits falling back to memory" in logged
    assert "is over its site daily limit" in logged
    for text in shown + digests:
        assert text not in logged


def test_the_memory_drops_what_has_expired(clock):
    limits = _in_memory()
    channel = _channel()
    for n in range(5):
        limits.count_message(channel, _visitor(n), _source(n))
        limits.count_new_conversation(channel, _source(n))
    lock = limits.take_conversation(channel, VISITOR, "m-1")
    assert limits._counts and limits._locks

    clock.advance(24 * 60 * 60 + wl.SWEEP_SECONDS)
    limits.count_message(channel, VISITOR, SOURCE)

    assert len(limits._counts) == 4  # this sentence's four, nothing of yesterday's
    assert limits._locks == {}
    limits.release_conversation(lock)


# --- the site's error, once a day --------------------------------------------------


def test_the_site_over_its_limit_is_logged_once_a_day(backend, clock, caplog):
    limits, _ = backend
    channel = _channel(site_daily_limit=2)
    caplog.set_level(logging.ERROR, logger=wl.__name__)

    def errors():
        return [r for r in caplog.records if r.levelno == logging.ERROR and r.name == wl.__name__]

    for n in range(2):
        assert limits.count_message(channel, _visitor(n), _source(n)) == OK
    assert errors() == []
    for n in range(2, 6):
        assert limits.count_message(channel, _visitor(n), _source(n)) == DAY
    [record] = errors()
    assert record.getMessage() == "web chat channel 31 is over its site daily limit of 2"

    clock.advance(24 * 60 * 60)
    assert limits.count_message(channel, _visitor(10), _source(10)) == OK
    assert limits.count_message(channel, _visitor(11), _source(11)) == OK
    assert len(errors()) == 1
    assert limits.count_message(channel, _visitor(12), _source(12)) == DAY
    assert limits.count_message(channel, _visitor(13), _source(13)) == DAY
    assert len(errors()) == 2


def test_a_second_process_does_not_log_the_same_day_again(fake, caplog):
    channel = _channel(site_daily_limit=1)
    caplog.set_level(logging.ERROR, logger=wl.__name__)
    first, second = _on(fake), _on(fake)

    first.count_message(channel, _visitor(0), _source(0))
    first.count_message(channel, _visitor(1), _source(1))
    second.count_message(channel, _visitor(2), _source(2))

    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 1


# --- the conversation's lock -----------------------------------------------------


def test_a_held_conversation_says_whether_it_is_the_same_sentence(backend, clock):
    limits, _ = backend
    channel = _channel()
    lock = limits.take_conversation(channel, VISITOR, "m-1")

    with pytest.raises(ConversationBusy) as same:
        limits.take_conversation(channel, VISITOR, "m-1")
    with pytest.raises(ConversationBusy) as other:
        limits.take_conversation(channel, VISITOR, "m-2")
    assert same.value.same_message is True
    assert other.value.same_message is False
    limits.take_conversation(channel, OTHER_VISITOR, "m-1")
    limits.take_conversation(_channel(channel_id=32), VISITOR, "m-1")

    limits.release_conversation(lock)
    limits.take_conversation(channel, VISITOR, "m-2")


def test_a_lock_runs_out_after_90_seconds_and_its_old_taker_cannot_release_the_new_one(backend, clock):
    limits, _ = backend
    channel = _channel()
    old = limits.take_conversation(channel, VISITOR, "m-1")

    clock.advance(89)
    with pytest.raises(ConversationBusy):
        limits.take_conversation(channel, VISITOR, "m-2")
    clock.advance(1)
    new = limits.take_conversation(channel, VISITOR, "m-2")

    limits.release_conversation(old)
    with pytest.raises(ConversationBusy) as held:
        limits.take_conversation(channel, VISITOR, "m-2")
    assert held.value.same_message is True
    limits.release_conversation(new)
    limits.take_conversation(channel, VISITOR, "m-3")


def test_a_lock_holds_the_message_id_and_a_random_value(fake):
    limits = _on(fake)
    lock = limits.take_conversation(_channel(), VISITOR, "m-1")

    assert fake.values[lock.key] == lock.value
    assert lock.value.endswith(":m-1") and len(lock.value.partition(":")[0]) == 32
    assert fake.ttls[lock.key] == 90
    assert lock.value not in repr(lock)


def test_only_one_of_many_threads_takes_a_conversation(backend):
    limits, _ = backend
    channel = _channel()
    taken, busy = [], []
    start = threading.Barrier(16)

    def take(n):
        start.wait()
        try:
            taken.append(limits.take_conversation(channel, VISITOR, f"m-{n}"))
        except ConversationBusy:
            busy.append(n)

    threads = [threading.Thread(target=take, args=(n,)) for n in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(taken) == 1 and len(busy) == 15


# --- the processing slots ------------------------------------------------------------


def test_the_ninth_slot_is_refused_at_once_and_one_released_is_taken_again():
    limits = _in_memory()
    held = threading.Semaphore(0)
    gates = [threading.Event() for _ in range(8)]

    def work(gate):
        with limits.processing_slot():
            held.release()
            gate.wait(10)

    threads = [threading.Thread(target=work, args=(gate,)) for gate in gates]
    for t in threads:
        t.start()
    for _ in threads:
        assert held.acquire(timeout=10)

    refused = []

    def ninth():
        started = time.monotonic()
        try:
            with limits.processing_slot():
                pass
        except NoSlot:
            refused.append(time.monotonic() - started)

    t = threading.Thread(target=ninth)
    t.start()
    t.join(10)
    assert len(refused) == 1 and refused[0] < 1.0

    gates[0].set()
    threads[0].join(10)
    assert limits.take_slot() is True
    assert limits.take_slot() is False
    limits.release_slot()

    for gate in gates:
        gate.set()
    for t in threads:
        t.join(10)
    assert all(limits.take_slot() for _ in range(8))
    assert limits.take_slot() is False


def test_a_failure_while_answering_releases_the_lock_and_the_slot(backend):
    limits, _ = backend
    channel = _channel()
    failed = []

    def answer(n):
        try:
            with limits.conversation(channel, _visitor(n), f"m-{n}"), limits.processing_slot():
                raise RuntimeError("the model failed")
        except RuntimeError:
            failed.append(n)

    threads = [threading.Thread(target=answer, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert sorted(failed) == list(range(8))
    for n in range(8):
        limits.take_conversation(channel, _visitor(n), f"m-{n}")
    assert all(limits.take_slot() for _ in range(8))


def test_a_busy_conversation_takes_no_slot_and_releases_nothing(backend):
    limits, _ = backend
    channel = _channel()
    lock = limits.take_conversation(channel, VISITOR, "m-1")

    with pytest.raises(ConversationBusy):
        with limits.conversation(channel, VISITOR, "m-2"):
            pass
    with pytest.raises(ConversationBusy):
        limits.take_conversation(channel, VISITOR, "m-2")
    limits.release_conversation(lock)


# --- Redis failing and coming back ----------------------------------------------------


def test_a_redis_that_fails_midway_still_limits_from_memory_and_comes_back(fake, clock):
    limits = _on(fake)
    channel = _channel()
    assert [limits.count_message(channel, _visitor(n), SOURCE) for n in range(5)] == [OK] * 5

    fake.fail = True
    assert [limits.count_message(channel, _visitor(n), SOURCE) for n in range(5, 16)] == [OK] * 10 + [MINUTE]
    calls = fake.calls
    lock = limits.take_conversation(channel, VISITOR, "m-1")
    with pytest.raises(ConversationBusy):
        limits.take_conversation(channel, VISITOR, "m-2")
    limits.release_conversation(lock)
    limits.take_conversation(channel, OTHER_VISITOR, "m-1")
    assert fake.calls == calls  # not tried again within the thirty seconds

    fake.fail = False
    clock.advance(wl.RETRY_AFTER_SECONDS + 1)
    before = _counted(limits, fake, wl.SOURCE_DAY_PREFIX)
    assert limits.count_message(channel, _visitor(20), "198.51.100.8") == OK
    assert fake.calls > calls
    assert _counted(limits, fake, wl.SOURCE_DAY_PREFIX) == before + 1
    limits.take_conversation(channel, _visitor(21), "m-1")
    assert any(key.startswith(wl.LOCK_PREFIX) and key.endswith(_visitor(21)) for key in fake.values)


def test_a_redis_that_fails_while_taking_or_releasing_raises_nothing(fake, clock):
    limits = _on(fake)
    channel = _channel()
    taken_in_redis = limits.take_conversation(channel, VISITOR, "m-1")

    fake.fail = True
    limits.release_conversation(taken_in_redis)
    taken_in_memory = limits.take_conversation(channel, OTHER_VISITOR, "m-1")

    fake.fail = False
    clock.advance(wl.RETRY_AFTER_SECONDS + 1)
    limits.release_conversation(taken_in_memory)  # taken in memory, released with Redis back
    assert limits._locks == {}
    limits.take_conversation(channel, OTHER_VISITOR, "m-2")


def test_a_redis_that_cannot_be_reached_falls_back_to_memory(clock):
    def explode(url):
        raise ConnectionError("no route to host")

    with patch.object(wl, "_redis_url", "redis://gone:6379/0"), patch.object(wl, "_client_factory", explode):
        limits = WebchatLimits()

    channel = _channel(daily_limit=1)
    assert limits.count_message(channel, VISITOR, SOURCE) == OK
    assert limits.count_message(channel, VISITOR, SOURCE) == DAY
    assert limits.count_new_conversation(channel, SOURCE) == OK
    lock = limits.take_conversation(channel, VISITOR, "m-1")
    limits.release_conversation(lock)


def test_reset_forgets_the_memory():
    limits = _in_memory()
    channel = _channel(daily_limit=1)
    limits.count_message(channel, VISITOR, SOURCE)
    limits.take_conversation(channel, VISITOR, "m-1")

    limits.reset()

    assert limits.count_message(channel, VISITOR, SOURCE) == OK
    limits.take_conversation(channel, VISITOR, "m-2")


def test_the_redis_client_times_out_within_a_second():
    assert wl.CONNECT_TIMEOUT_SECONDS <= 1.0
    assert wl.OPERATION_TIMEOUT_SECONDS <= 1.0
    assert wl.RETRY_AFTER_SECONDS == 30.0
    assert wl.webchat_limits._url == settings.redis_url
