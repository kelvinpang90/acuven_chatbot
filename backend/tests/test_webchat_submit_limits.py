"""The contact form's counts (CHAT-TASK-230, DESIGN_CONTACT_FORM.md 5.3 and 12.3)."""
import hashlib
import logging
import re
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


# --- a stand-in Redis that runs the scripts' own Lua ---------------------------------
#
# No Redis and no Lua come with the tests, so the stand-in reads the scripts'
# text itself: the part of Lua they are written in, and a SyntaxError for the
# rest. Its values are strings and its errors ResponseError, as Redis's are.

_LUA_TOKEN = re.compile(r"""\s+|--[^\n]*|(?P<name>[A-Za-z_]\w*)|(?P<number>\d+)"""
                        r"""|'(?P<sq>[^'\\\n]*)'|"(?P<dq>[^"\\\n]*)"|(?P<op>>=|<=|==|~=|[=<>(){}\[\],.])""")
_LUA_WORDS = {"local", "if", "then", "elseif", "else", "end", "for", "in", "do", "return",
              "or", "and", "not", "nil", "true", "false"}
_BLOCK_END = ("end", "else", "elseif")


def _lua_tokens(text):
    tokens, pos = [], 0
    while pos < len(text):
        match = _LUA_TOKEN.match(text, pos)
        if match is None:
            raise SyntaxError(f"the stand-in cannot read {text[pos:pos + 20]!r}")
        pos = match.end()
        if match["name"] is not None:
            tokens.append(("word" if match["name"] in _LUA_WORDS else "name", match["name"]))
        elif match["number"] is not None:
            tokens.append(("const", int(match["number"])))
        elif match["sq"] is not None or match["dq"] is not None:
            tokens.append(("const", match["sq"] if match["sq"] is not None else match["dq"]))
        elif match["op"] is not None:
            tokens.append(("op", match["op"]))
    tokens.append(("eof", None))
    return tokens


class _LuaParser:
    """A script's statements: local and plain assignment, if, a for over ipairs, return, a call."""

    def __init__(self, text):
        self.tokens = _lua_tokens(text)
        self.at = 0

    def _is(self, *values):
        kind, value = self.tokens[self.at]
        return kind in ("word", "op") and value in values

    def _ended(self):
        return self.tokens[self.at][0] == "eof" or self._is(*_BLOCK_END)

    def _take(self, value=None):
        token = self.tokens[self.at]
        if value is not None and not self._is(value):
            raise SyntaxError(f"expected {value!r}, found {token[1]!r}")
        self.at += 1
        return token

    def _name(self):
        kind, value = self._take()
        if kind != "name":
            raise SyntaxError(f"expected a name, found {value!r}")
        return value

    def chunk(self):
        block = self._block()
        self._take()
        if self.tokens[self.at - 1][0] != "eof":
            raise SyntaxError("text after the script's end")
        return block

    def _block(self):
        stats = []
        while not self._ended():
            if self._is("return"):
                self._take()
                stats.append(("return", None if self._ended() else self._exp()))
                break
            stats.append(self._stat())
        return stats

    def _stat(self):
        if self._is("local") or (self.tokens[self.at][0] == "name" and self.tokens[self.at + 1] == ("op", "=")):
            if self._is("local"):
                self._take()
            name = self._name()
            self._take("=")
            return ("set", name, self._exp())
        if self._is("if"):
            self._take()
            arms, rest = [], []
            while True:
                cond = self._exp()
                self._take("then")
                arms.append((cond, self._block()))
                if not self._is("elseif"):
                    break
                self._take()
            if self._is("else"):
                self._take()
                rest = self._block()
            self._take("end")
            return ("if", arms, rest)
        if self._is("for"):
            self._take()
            first = self._name()
            self._take(",")
            second = self._name()
            self._take("in")
            pairs = self._exp()
            self._take("do")
            body = self._block()
            self._take("end")
            return ("for", first, second, pairs, body)
        exp = self._suffixed()
        if exp[0] != "call":
            raise SyntaxError("a statement that is not a call")
        return ("do", exp)

    def _exp(self):
        exp = self._and()
        while self._is("or"):
            self._take()
            exp = ("or", exp, self._and())
        return exp

    def _and(self):
        exp = self._compare()
        while self._is("and"):
            self._take()
            exp = ("and", exp, self._compare())
        return exp

    def _compare(self):
        exp = self._simple()
        if self._is(">=", "<=", ">", "<", "==", "~="):
            exp = ("compare", self._take()[1], exp, self._simple())
        return exp

    def _simple(self):
        kind, value = self.tokens[self.at]
        if kind == "const":
            self._take()
            return ("const", value)
        if self._is("nil", "true", "false"):
            self._take()
            return ("const", {"nil": None, "true": True, "false": False}[value])
        if self._is("not"):
            self._take()
            return ("not", self._simple())
        if self._is("{"):
            self._take()
            return ("table", self._list("}"))
        return self._suffixed()

    def _list(self, closing):
        items = []
        while not self._is(closing):
            items.append(self._exp())
            if not self._is(closing):
                self._take(",")
        self._take(closing)
        return items

    def _suffixed(self):
        exp = ("name", self._name())
        while True:
            if self._is("."):
                self._take()
                exp = ("index", exp, ("const", self._name()))
            elif self._is("["):
                self._take()
                key = self._exp()
                self._take("]")
                exp = ("index", exp, key)
            elif self._is("("):
                self._take()
                exp = ("call", exp, self._list(")"))
            else:
                return exp


class _LuaReturn(Exception):
    def __init__(self, value):
        self.value = value


def _lua_error(text):
    return redis.exceptions.ResponseError(f"Error running script: {text}")


def _truthy(value):
    return value is not None and value is not False


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _tonumber(value):
    if _is_number(value):
        return value
    if isinstance(value, str):
        for kind in (int, float):
            try:
                return kind(value)
            except ValueError:
                pass
    return None


def _ipairs(table):
    if not isinstance(table, dict):
        raise _lua_error("bad argument to 'ipairs'")
    pairs, n = [], 1
    while table.get(n) is not None:
        pairs.append((n, table[n]))
        n += 1
    return pairs


def _evaluate(exp, env):
    kind = exp[0]
    if kind == "const":
        return exp[1]
    if kind == "name":
        return env.get(exp[1])
    if kind == "index":
        table = _evaluate(exp[1], env)
        if not isinstance(table, dict):
            raise _lua_error("attempt to index a non-table value")
        return table.get(_evaluate(exp[2], env))
    if kind == "call":
        function = _evaluate(exp[1], env)
        if not callable(function):
            raise _lua_error("attempt to call a non-function value")
        return function(*[_evaluate(arg, env) for arg in exp[2]])
    if kind == "table":
        return {n: _evaluate(item, env) for n, item in enumerate(exp[1], 1)}
    if kind == "or":
        left = _evaluate(exp[1], env)
        return left if _truthy(left) else _evaluate(exp[2], env)
    if kind == "and":
        left = _evaluate(exp[1], env)
        return _evaluate(exp[2], env) if _truthy(left) else left
    if kind == "not":
        return not _truthy(_evaluate(exp[1], env))
    op, left, right = exp[1], _evaluate(exp[2], env), _evaluate(exp[3], env)
    if op in ("==", "~="):
        same = (left == right if _is_number(left) and _is_number(right)
                else type(left) is type(right) and (left is right if isinstance(left, dict) else left == right))
        return same if op == "==" else not same
    if not (_is_number(left) and _is_number(right)) and not (isinstance(left, str) and isinstance(right, str)):
        raise _lua_error(f"attempt to compare {type(left).__name__} with {type(right).__name__}")
    return {">=": left >= right, "<=": left <= right, ">": left > right, "<": left < right}[op]


def _execute(block, env):
    for stat in block:
        kind = stat[0]
        if kind == "set":
            env[stat[1]] = _evaluate(stat[2], env)
        elif kind == "do":
            _evaluate(stat[1], env)
        elif kind == "return":
            raise _LuaReturn(None if stat[1] is None else _evaluate(stat[1], env))
        elif kind == "if":
            for cond, body in stat[1]:
                if _truthy(_evaluate(cond, env)):
                    _execute(body, env)
                    break
            else:
                _execute(stat[2], env)
        else:
            for first, second in _evaluate(stat[3], env):
                env[stat[1]], env[stat[2]] = first, second
                _execute(stat[4], env)


def _reply(value):
    """A script's value as Redis answers it: a number truncated, a table to its first nil."""
    if not _truthy(value):
        return None
    if value is True:
        return 1
    if _is_number(value):
        return int(value)
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        items, n = [], 1
        while _truthy(value.get(n)):
            items.append(_reply(value[n]))
            n += 1
        return items
    raise _lua_error("a value Redis cannot answer")


class FakeRedis:
    """Runs a script's own text, one at a time as Redis does, on string values with expiries on the
    module's clock; and `set`, a failure and a wrong answer."""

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
        block = _LuaParser(script).chunk()
        keys, argv = args[:numkeys], args[numkeys:]
        env = {
            "KEYS": {n: str(key) for n, key in enumerate(keys, 1)},
            "ARGV": {n: str(arg) for n, arg in enumerate(argv, 1)},
            "redis": {"call": self._call},
            "tonumber": _tonumber,
            "ipairs": _ipairs,
        }
        with self.mutex:  # nothing else runs while a script does
            try:
                _execute(block, env)
            except _LuaReturn as done:
                return _reply(done.value)
        return None

    def _call(self, command=None, *args):
        """redis.call: GET, INCR, TTL and EXPIRE, as Redis answers them to a script."""
        if not isinstance(command, str) or not all(isinstance(a, str) or _is_number(a) for a in args):
            raise _lua_error("Lua redis() command arguments must be strings or integers")
        args = [a if isinstance(a, str) else str(int(a)) for a in args]
        name = command.upper()
        if args:
            key = args[0]
            self._expire_due(key)
        if name == "GET" and len(args) == 1:
            return self.values.get(key, False)  # a missing key is false to a script
        if name == "INCR" and len(args) == 1:
            value = _tonumber(self.values.get(key, "0"))
            if not isinstance(value, int):
                raise _lua_error("value is not an integer or out of range")
            self.values[key] = str(value + 1)
            return value + 1
        if name == "TTL" and len(args) == 1:
            if key not in self.values:
                return -2
            return round(self.expires[key] - self.clock()) if key in self.expires else -1
        if name == "EXPIRE" and len(args) == 2 and isinstance(_tonumber(args[1]), int):
            if key not in self.values:
                return 0
            self._set_expiry(key, int(args[1]))
            return 1
        raise _lua_error(f"the stand-in has no {name} with {len(args)} arguments")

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


# --- the scripts themselves, in the stand-in ---------------------------------------


def _scenario(fake):
    limits = _on(fake)
    answers = [_submit(limits, MEMBER, limit=12) for _ in range(11)]
    answers.append(_full(limits, _member(2), limit=10))
    answers += [limits.count_contact_step(_channel(), SOURCE) for _ in range(11)]
    return answers, dict(fake.values), dict(fake.ttls)


@pytest.mark.parametrize(("name", "old", "new"), [
    ("SUBMIT_SCRIPT", "person >= ", "person > "),
    ("SUBMIT_SCRIPT", "person >= tonumber(ARGV[1])", "person >= ARGV[1]"),
    ("SUBMIT_SCRIPT", "return {1, used}", "return {1}"),
    ("SUBMIT_SCRIPT", "key, ARGV[3]", "key, ARGV[2]"),
    ("SUBMIT_LOOK_SCRIPT", "KEYS[2]", "KEYS[1]"),
    ("COUNT_SCRIPT", "count >= ", "count > "),
])
def test_a_script_written_wrong_shows(clock, name, old, new):
    answers, _, ttls = right = _scenario(FakeRedis(clock))
    assert answers == [OK] * 10 + [DAY] + [DAY] + [OK] * 10 + [MINUTE]
    assert sorted(set(ttls.values())) == [wl.MINUTE_SECONDS, DAY_SECONDS]

    assert old in getattr(wl, name)
    with patch.object(wl, name, getattr(wl, name).replace(old, new)):
        assert _scenario(FakeRedis(clock)) != right


def test_a_count_found_without_an_expiry_gets_one(fake):
    limits = _on(fake)
    key = f"{wl.SUBMIT_INTEGRATION_PREFIX}{settings.chatbot_env}:{INTEGRATION}:2027-01-02"
    fake.values[key] = "5"

    assert _submit(limits, MEMBER) == OK
    assert fake.values[key] == "6" and fake.ttls[key] == DAY_SECONDS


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
    for key, ttl in fake.ttls.items():
        assert ttl == (wl.MINUTE_SECONDS if key.startswith(wl.SOURCE_MINUTE_PREFIX) else DAY_SECONDS)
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
