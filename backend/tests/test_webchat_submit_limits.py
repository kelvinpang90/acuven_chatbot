"""The contact form's counts (CHAT-TASK-230, DESIGN_CONTACT_FORM.md 5.3 and 12.3)."""
import hashlib
import logging
import threading
import time
from unittest.mock import patch

import pytest
import redis

from app.config import settings
from app.services import webchat_limits as wl
from app.services.webchat_limits import DAY, MINUTE, OK, UNAVAILABLE, WebchatLimits
from app.tenancy import resolve

SOURCE = "198.51.100.7"
OTHER_SOURCE = "198.51.100.8"
MEMBER = "member-subject-0001"
INTEGRATION = 71
DAY_SECONDS = 24 * 60 * 60
_RIGHT = object()


def _channel(channel_id: int = 31):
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
        daily_limit=1000,
        kind=resolve.WEBCHAT,
        site_key="ws_" + "0" * 24,
        site_daily_limit=100_000,
    )


def _member(n: int) -> str:
    return f"member-{n:06d}"


def _visitor(n: int) -> str:
    return f"web-{n:040x}"


class Clock:
    """The module's clock, at noon local time on a fixed day."""

    def __init__(self):
        self.now = time.mktime((2027, 1, 2, 12, 0, 0, 0, 0, -1))

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


class FakeRedis:
    """The count and submission scripts and `set`, expiries on the same clock, a failure and a wrong answer."""

    def __init__(self, clock: Clock):
        self.clock = clock
        self.values: dict[str, object] = {}
        self.ttls: dict[str, int] = {}
        self.expires: dict[str, float] = {}
        self.fail: Exception | None = None
        self.answer = _RIGHT
        self.calls = 0
        self.mutex = threading.Lock()

    def _check(self):
        self.calls += 1
        if self.fail is not None:
            raise self.fail

    def _expire_due(self, key):
        until = self.expires.get(key)
        if until is not None and until <= self.clock():
            self.values.pop(key, None)
            self.ttls.pop(key, None)
            self.expires.pop(key, None)

    def _set_expiry(self, key, seconds):
        self.ttls[key] = int(seconds)
        self.expires[key] = self.clock() + int(seconds)

    def eval(self, script, numkeys, *args):
        self._check()
        if self.answer is not _RIGHT:
            return self.answer
        keys, argv = args[:numkeys], args[numkeys:]
        with self.mutex:
            for key in keys:
                self._expire_due(key)
            counts = [int(self.values.get(key, 0)) for key in keys]
            if script == wl.COUNT_SCRIPT:
                if counts[0] >= int(argv[0]):
                    return 0
                self.values[keys[0]] = counts[0] + 1
                if keys[0] not in self.expires:
                    self._set_expiry(keys[0], argv[1])
                return 1
            full = numkeys == 2 and (counts[0] >= int(argv[0]) or counts[1] >= int(argv[1]))
            if script == wl.SUBMIT_LOOK_SCRIPT:
                return 0 if full else 1
            if script == wl.SUBMIT_SCRIPT:
                if full:
                    return [0, counts[1]]
                for key, count in zip(keys, counts):
                    self.values[key] = count + 1
                    if key not in self.expires:
                        self._set_expiry(key, argv[2])
                return [1, counts[1] + 1]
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


def _submit(limits, subject=None, source=SOURCE, integration=INTEGRATION, limit=None, channel=None):
    return limits.count_submit(channel or _channel(), integration, subject, source, limit)


def _full(limits, subject=None, source=SOURCE, integration=INTEGRATION, limit=None):
    return limits.submit_full(_channel(), integration, subject, source, limit)


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and r.name == wl.__name__]


# --- each limit, at its last ----------------------------------------------------


def test_a_member_submits_ten_a_day(backend, clock):
    limits, _ = backend

    assert [_submit(limits, MEMBER) for _ in range(11)] == [OK] * 10 + [DAY]
    assert _submit(limits, _member(2)) == OK
    assert _submit(limits, None) == OK
    assert _submit(limits, MEMBER, channel=_channel(32)) == OK
    clock.advance(DAY_SECONDS)
    assert _submit(limits, MEMBER) == OK


def test_a_source_submits_thirty_a_day_shared_by_its_visitors_but_not_its_members(backend, clock):
    limits, fake = backend
    assert [_submit(limits, _member(n)) for n in range(10)] == [OK] * 10  # members from the source

    # Two anonymous visitors behind one address: their thirty are one count.
    answers = [_submit(limits, None, SOURCE) for _ in range(31)]
    assert answers == [OK] * 30 + [DAY]
    assert _submit(limits, _member(99), SOURCE) == OK
    assert _submit(limits, None, OTHER_SOURCE) == OK
    assert _counted(limits, fake, wl.SUBMIT_SOURCE_PREFIX) == 31
    clock.advance(DAY_SECONDS)
    assert _submit(limits, None, SOURCE) == OK


def test_an_integration_takes_two_hundred_a_day_or_the_callers_number(backend, clock):
    limits, _ = backend

    assert all(_submit(limits, _member(n)) == OK for n in range(200))
    assert _submit(limits, _member(200)) == DAY
    assert _submit(limits, _member(201), channel=_channel(32)) == DAY  # by the integration, not the channel
    assert _submit(limits, _member(202), integration=INTEGRATION + 1) == OK

    assert [_submit(limits, _member(n), integration=80, limit=3) for n in range(4)] == [OK] * 3 + [DAY]
    clock.advance(DAY_SECONDS)
    assert _submit(limits, _member(300)) == OK
    assert _submit(limits, _member(301), integration=80, limit=3) == OK


# --- both or neither; looking counts nothing ------------------------------------


def test_a_full_person_does_not_count_the_integration(backend):
    limits, fake = backend

    assert [_submit(limits, MEMBER) for _ in range(12)] == [OK] * 10 + [DAY] * 2

    assert _counted(limits, fake, wl.SUBMIT_MEMBER_PREFIX) == 10
    assert _counted(limits, fake, wl.SUBMIT_INTEGRATION_PREFIX) == 10


def test_a_full_integration_does_not_count_the_person(backend):
    limits, fake = backend

    assert [_submit(limits, _member(n), limit=2) for n in range(3)] == [OK, OK, DAY]
    assert _submit(limits, None, limit=2) == DAY

    assert _counted(limits, fake, wl.SUBMIT_MEMBER_PREFIX) == 2
    assert _counted(limits, fake, wl.SUBMIT_SOURCE_PREFIX) == 0
    assert _counted(limits, fake, wl.SUBMIT_INTEGRATION_PREFIX) == 2


def test_looking_counts_nothing_and_says_when_either_is_full(backend):
    limits, fake = backend

    assert all(_full(limits, MEMBER) == OK for _ in range(50))
    assert all(_full(limits, None) == OK for _ in range(50))
    assert (fake.values if fake is not None else limits._counts) == {}

    for _ in range(10):
        _submit(limits, MEMBER)
    assert _full(limits, MEMBER) == DAY
    assert _full(limits, _member(2)) == OK
    assert _full(limits, _member(2), limit=10) == DAY
    assert _full(limits, None, limit=10) == DAY
    assert _counted(limits, fake, wl.SUBMIT_INTEGRATION_PREFIX) == 10


@pytest.mark.parametrize("same_member", [True, False])
def test_many_at_once_never_pass_the_limit(backend, same_member):
    limits, fake = backend
    start = threading.Barrier(40)
    answers = []

    def submit(n):
        start.wait()
        answers.append(_submit(limits, MEMBER if same_member else _member(n), limit=7 if not same_member else None))

    threads = [threading.Thread(target=submit, args=(n,)) for n in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    allowed = 10 if same_member else 7
    assert answers.count(OK) == allowed and answers.count(DAY) == 40 - allowed
    assert _counted(limits, fake, wl.SUBMIT_INTEGRATION_PREFIX) == allowed


# --- the keys and the log ---------------------------------------------------------


def test_the_keys_hold_digests_and_expire_within_a_day(fake, caplog):
    limits = _on(fake)
    caplog.set_level(logging.DEBUG)
    sources = ["2001:db8:1:2::1", "192.0.2.1"]

    for source in sources:
        _submit(limits, None, source, limit=1)
        _submit(limits, MEMBER, source, integration=72, limit=1)
        _full(limits, MEMBER, source)
        limits.count_contact_step(_channel(), source)

    env = settings.chatbot_env
    member = hashlib.sha256(MEMBER.encode()).hexdigest()
    digest = hashlib.sha256(b"2001:db8:1:2::/64").hexdigest()
    assert f"{wl.SUBMIT_MEMBER_PREFIX}{env}:31:{member}:2027-01-02" in fake.values
    assert f"{wl.SUBMIT_SOURCE_PREFIX}{env}:31:{digest}:2027-01-02" in fake.values
    assert f"{wl.SUBMIT_INTEGRATION_PREFIX}{env}:{INTEGRATION}:2027-01-02" in fake.values
    assert f"{wl.STEP_DAY_PREFIX}{env}:31:{digest}:2027-01-02" in fake.values
    assert set(fake.ttls) == set(fake.values)
    assert all(0 < ttl <= DAY_SECONDS for ttl in fake.ttls.values())
    shown = sources + ["2001:db8:1:2::/64", MEMBER]
    for key in fake.values:
        assert not any(text in key for text in shown)
    for text in shown + [member, digest]:
        assert text not in caplog.text


@pytest.mark.parametrize(("limit", "logged"), [
    (10, {8: "has used 8 of its 10", 10: "has used all 10"}),
    (5, {4: "has used 4 of its 5", 5: "has used all 5"}),
    (3, {3: "has used all 3"}),
    (1, {1: "has used all 1"}),
])
def test_an_integration_at_eighty_percent_and_full_is_logged_once_a_day(backend, clock, caplog, limit, logged):
    limits, _ = backend
    caplog.set_level(logging.WARNING, logger=wl.__name__)

    for day in range(2):
        for n in range(1, limit + 6):
            before = len(_warnings(caplog))
            assert _submit(limits, _member(day * 100 + n), limit=limit) == (OK if n <= limit else DAY)
            new = _warnings(caplog)[before:]
            if n in logged:
                [message] = new
                assert message.startswith(f"web chat integration {INTEGRATION} ") and logged[n] in message
            else:
                assert new == []
        clock.advance(DAY_SECONDS)


def test_a_second_process_does_not_log_the_same_mark_again(fake, caplog):
    caplog.set_level(logging.WARNING, logger=wl.__name__)
    first, second = _on(fake), _on(fake)

    for n in range(8):
        _submit(first, _member(n), limit=10)
    for n in range(8, 14):
        _submit(second, _member(n), limit=10)
    for n in range(14, 16):
        _submit(first, _member(n), limit=10)

    assert len(_warnings(caplog)) == 2


# --- Redis that fails: unavailable, never memory ----------------------------------


def _all_three(limits, source=SOURCE):
    return [_submit(limits, MEMBER, source), _full(limits, None, source),
            limits.count_contact_step(_channel(), source)]


@pytest.mark.parametrize("error", [redis.exceptions.ConnectionError("down"),
                                   redis.exceptions.TimeoutError("slow")])
def test_a_redis_that_fails_answers_unavailable_and_then_counts_again(fake, clock, caplog, error):
    limits = _on(fake)
    caplog.set_level(logging.WARNING, logger=wl.__name__)

    fake.fail = error
    assert _all_three(limits) == [UNAVAILABLE] * 3
    assert limits._counts == {}
    assert limits._offline_until == 0.0  # the other counts stay in Redis
    assert all(m.startswith("web chat contact limits unavailable") for m in _warnings(caplog))
    assert len(_warnings(caplog)) == 3
    assert str(error) not in caplog.text

    fake.fail = None
    assert limits.count_message(_channel(), _visitor(1), OTHER_SOURCE) == OK
    assert any(key.startswith(wl.SOURCE_DAY_PREFIX) for key in fake.values)
    assert _all_three(limits) == [OK] * 3
    assert _counted(limits, fake, wl.SUBMIT_MEMBER_PREFIX) == 1
    assert _counted(limits, fake, wl.STEP_DAY_PREFIX) == 1


@pytest.mark.parametrize("answer", ["OK", None, 7, -1, [1], ["1", "x"], True])
def test_a_redis_that_answers_wrong_answers_unavailable(fake, answer):
    limits = _on(fake)

    fake.answer = answer
    assert _all_three(limits) == [UNAVAILABLE] * 3
    assert limits._offline_until == 0.0

    fake.answer = _RIGHT
    assert _all_three(limits) == [OK] * 3


def test_a_redis_that_cannot_be_reached_answers_unavailable(clock):
    up = {"now": False}
    stand_in = FakeRedis(clock)

    def factory(url):
        if not up["now"]:
            raise redis.exceptions.ConnectionError("no route to host")
        return stand_in

    with patch.object(wl, "_redis_url", "redis://gone:6379/0"), patch.object(wl, "_client_factory", factory):
        limits = WebchatLimits()

    assert _all_three(limits) == [UNAVAILABLE] * 3
    assert limits._offline_until == 0.0 and limits._counts == {}
    up["now"] = True
    assert _all_three(limits) == [OK] * 3


def test_while_the_other_counts_are_in_memory_these_are_unavailable(fake, clock):
    limits = _on(fake)
    fake.fail = redis.exceptions.ConnectionError("down")
    assert limits.count_message(_channel(), _visitor(1), SOURCE) == OK  # falls back to memory
    fake.fail = None
    calls = fake.calls

    assert _all_three(limits, OTHER_SOURCE) == [UNAVAILABLE] * 3
    assert fake.calls == calls

    clock.advance(wl.RETRY_AFTER_SECONDS + 1)
    assert _all_three(limits, OTHER_SOURCE) == [OK] * 3


# --- "next": the sentence's minute, then sixty a day --------------------------------


def test_a_step_shares_the_minute_with_sentences_and_check_again(backend, clock):
    limits, fake = backend
    channel = _channel()

    assert [limits.count_message(channel, _visitor(n), SOURCE) for n in range(6)] == [OK] * 6
    assert limits.count_minute(channel, SOURCE) == OK
    assert [limits.count_contact_step(channel, SOURCE) for _ in range(4)] == [OK] * 3 + [MINUTE]
    assert limits.count_message(channel, _visitor(6), SOURCE) == MINUTE
    assert limits.count_contact_step(channel, OTHER_SOURCE) == OK

    assert _counted(limits, fake, wl.STEP_DAY_PREFIX) == 4  # 3 and the other source's; a refused minute, none
    assert _counted(limits, fake, wl.SOURCE_DAY_PREFIX) == 6
    assert _counted(limits, fake, wl.SUBMIT_SOURCE_PREFIX) == 0
    clock.advance(60)
    assert limits.count_contact_step(channel, SOURCE) == OK


def test_a_source_steps_sixty_a_day_told_apart_from_the_minute(backend, clock):
    limits, _ = backend
    channel = _channel()

    for n in range(60):
        if n % 10 == 0:
            clock.advance(60)
        assert limits.count_contact_step(channel, SOURCE) == OK
    clock.advance(60)
    assert [limits.count_contact_step(channel, SOURCE) for _ in range(11)] == [DAY] * 10 + [MINUTE]
    assert limits.count_contact_step(channel, OTHER_SOURCE) == OK
    assert limits.count_contact_step(_channel(32), SOURCE) == OK
    assert _submit(limits, None, SOURCE) == OK  # the steps are not submissions

    clock.advance(DAY_SECONDS)
    assert limits.count_contact_step(channel, SOURCE) == OK
