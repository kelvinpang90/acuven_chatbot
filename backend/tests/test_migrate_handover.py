"""Moving the handovers in progress from Redis into the conversation table (CHAT-TASK-033).

`python -m app.tasks.migrate_handover`, against a stand-in Redis. In the unit
tests the conversation table is conftest.py's stand-in and the channels are
given; in the ones marked integration both are a real MySQL migrated to head,
and the instance record is checked for real. Numbers are plainly examples.
"""
import json
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

from app.config import settings
from app.conversations import store
from app.conversations.rules import Handover
from app.tasks import migrate_handover as migration
from app.tenancy import db
from tests.test_audit_tenant_migration import _select, _tenant_with_channels
from tests.test_migrate_redis_layout import FakeRedis
from tests.test_migrations import empty, migrate

ONE = "60100000001"
TWO = "60100000002"
THREE = "60100000003"
HIDDEN = "MY.10000000000000000001"
CHANNEL = 7
TENANT = 3
MISSING_CHANNEL = 99
HOUR = 3600.0
IDLE = 2 * HOUR
# Unix seconds of the run.
NOW = datetime(2026, 12, 13, 10, 0, 0).timestamp()
UPPER = "state, via, since, last_human_at, expires_at, hold, round_no"


def _at(offset: float) -> datetime:
    """NOW plus `offset` seconds, as the table keeps a moment."""
    return datetime.fromtimestamp(NOW + offset)


def _record(key_id: str, since: float | None = 0.0, active_at: float | None = 0.0) -> str:
    return json.dumps(
        {
            "key_id": key_id,
            "phone": key_id,
            "display_name": "Tan",
            "handover_since": since,
            "handover_active_at": active_at,
            "history": [],
        }
    )


def _key(key_id: str, channel_id: int = CHANNEL) -> str:
    return f"chat:user:{channel_id}:{key_id}"


def _requested(since: float, expires: float) -> Handover:
    return Handover(state="requested", since=_at(since), expires_at=_at(expires), round_no=1)


def _human(since: float, active_at: float, expires: float) -> Handover:
    return Handover(
        state="human", since=_at(since), last_human_at=_at(active_at), expires_at=_at(expires), round_no=1
    )


def _run(capsys) -> tuple[int, str, str]:
    code = migration.main()
    out, err = capsys.readouterr()
    return code, out, err


def _counts(out: str) -> dict[str, int]:
    """The five counts the report prints, by name."""
    counts = {}
    for line in out.splitlines():
        name, _, rest = line.partition(": ")
        counts[name] = int(rest.split()[0])
    return counts


def _report(unreadable=0, no_handover=0, expired=0, skipped=0, moved=0) -> dict[str, int]:
    return {
        "unreadable": unreadable,
        "no handover": no_handover,
        "expired": expired,
        "skipped": skipped,
        "moved": moved,
    }


@pytest.fixture
def redis():
    """The stand-in Redis, with the run's moment and idle time fixed."""
    fake = FakeRedis()
    with patch.object(migration, "_client_factory", Mock(return_value=fake)), \
            patch.object(migration, "_now", Mock(return_value=NOW)), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/0"), \
            patch.object(settings, "handover_idle_seconds", IDLE):
        yield fake


@pytest.fixture
def fake(redis):
    """The stand-in Redis, with one channel of one tenant in the database."""
    with patch.object(migration, "_channels", Mock(return_value={CHANNEL: TENANT})):
        yield redis


# --- what is moved, and how


def test_a_colleague_who_acted_after_it_began_is_moved_as_human(fake, conversations, capsys):
    fake.put(_key(ONE), _record(ONE, since=NOW - 3 * HOUR, active_at=NOW - HOUR))

    code, out, err = _run(capsys)

    assert code == 0, err
    assert conversations.row(CHANNEL, ONE) == _human(-3 * HOUR, -HOUR, -HOUR + IDLE)
    assert _counts(out) == _report(moved=1)


@pytest.mark.parametrize(
    "active_at, expires",
    [
        (0.0, -HOUR + IDLE),
        (None, -HOUR + IDLE),
        (NOW - HOUR, -HOUR + IDLE),
        (NOW - 1.5 * HOUR, -1.5 * HOUR + IDLE),
    ],
    ids=["action 0", "action empty", "action at the start", "action before the start"],
)
def test_no_colleague_action_after_it_began_is_moved_as_requested(fake, conversations, capsys, active_at, expires):
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR, active_at=active_at))

    code, out, err = _run(capsys)

    assert code == 0, err
    assert conversations.row(CHANNEL, ONE) == _requested(-HOUR, expires)
    assert _counts(out) == _report(moved=1)


def test_a_customer_filed_under_a_bsuid_is_moved_under_it(fake, conversations, capsys):
    fake.put(_key(HIDDEN), _record(HIDDEN, since=NOW - HOUR))

    assert _run(capsys)[0] == 0

    assert conversations.row(CHANNEL, HIDDEN) == _requested(-HOUR, -HOUR + IDLE)


@pytest.mark.parametrize(
    "since, active_at",
    [
        (NOW - 3 * HOUR, 0.0),
        (NOW - 2 * HOUR, 0.0),
        (NOW - 4 * HOUR, NOW - 2 * HOUR),
        (NOW - 3 * HOUR, NOW - 2.5 * HOUR),
    ],
    ids=["long ago", "exactly now", "acted long ago", "acted, then expired"],
)
def test_a_handover_that_has_expired_is_not_moved(fake, conversations, capsys, since, active_at):
    fake.put(_key(ONE), _record(ONE, since=since, active_at=active_at))

    code, out, _ = _run(capsys)

    assert code == 0
    assert conversations.rows == {}
    assert _counts(out) == _report(expired=1)


def test_a_record_without_a_handover_is_not_moved(fake, conversations, capsys):
    fake.put(_key(ONE), _record(ONE))
    fake.put(_key(TWO), _record(TWO, since=None, active_at=None))
    # A colleague's action left over, with no handover: still none.
    fake.put(_key(THREE), _record(THREE, since=0.0, active_at=NOW - 60))

    code, out, _ = _run(capsys)

    assert code == 0
    assert conversations.rows == {}
    assert _counts(out) == _report(no_handover=3)


def test_a_channel_not_in_the_database_is_skipped(fake, conversations, capsys):
    fake.put(_key(ONE, MISSING_CHANNEL), _record(ONE, since=NOW - HOUR))
    fake.put(_key(TWO), _record(TWO, since=NOW - HOUR))

    code, out, _ = _run(capsys)

    assert code == 0
    assert set(conversations.rows) == {(CHANNEL, TWO)}
    assert _counts(out) == _report(skipped=1, moved=1)


@pytest.mark.parametrize(
    "there",
    [
        Handover(state="ai", round_no=1),
        Handover(state="human", via="console", since=_at(-10), last_human_at=_at(-10),
                 expires_at=_at(-10 + IDLE), round_no=1),
    ],
    ids=["handed back since the deploy", "taken over since the deploy"],
)
def test_a_conversation_with_a_row_already_is_left_as_it_is(fake, conversations, capsys, there):
    conversations.rows[(CHANNEL, ONE)] = there
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR, active_at=NOW - 60))

    code, out, _ = _run(capsys)

    assert code == 0
    assert conversations.rows == {(CHANNEL, ONE): there}
    assert _counts(out) == _report(skipped=1)


def test_running_it_again_moves_nothing_again(fake, conversations, capsys):
    fake.put(_key(ONE), _record(ONE, since=NOW - 3 * HOUR, active_at=NOW - HOUR))
    fake.put(_key(TWO), _record(TWO, since=NOW - HOUR))
    assert _counts(_run(capsys)[1]) == _report(moved=2)
    once = dict(conversations.rows)

    code, out, _ = _run(capsys)

    assert code == 0
    assert conversations.rows == once
    assert _counts(out) == _report(skipped=2)


def test_the_records_in_redis_are_not_changed(fake, capsys):
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR), px=600_000)
    fake.put(_key(TWO), _record(TWO, since=NOW - 3 * HOUR))
    before = fake.state()

    assert _run(capsys)[0] == 0

    assert fake.state() == before


@pytest.mark.parametrize(
    "key, value",
    [
        (f"chat:user:{ONE}", _record(ONE, since=NOW - HOUR)),
        (f"chat:user:x{CHANNEL}:{ONE}", _record(ONE, since=NOW - HOUR)),
        (f"chat:user:{CHANNEL}:", _record(ONE, since=NOW - HOUR)),
        (f"chat:user:{CHANNEL}:{ONE}:extra", _record(ONE, since=NOW - HOUR)),
        (_key(ONE), "not json"),
        (_key(ONE), json.dumps(["a", "list"])),
        (_key(ONE), json.dumps({"display_name": "Tan", "handover_since": NOW - HOUR})),
        (_key(ONE), json.dumps({"key_id": ONE, "handover_since": "yesterday"})),
        (_key(ONE), json.dumps({"key_id": ONE, "handover_since": True})),
        (_key(ONE), json.dumps({"key_id": ONE, "handover_since": NOW - HOUR, "handover_active_at": -1})),
        (_key(ONE), json.dumps({"key_id": ONE, "handover_since": 1e300})),
    ],
    ids=[
        "before the channel layout", "channel not a number", "no identity", "one part too many",
        "not json", "not a record", "nothing to file it under", "since not a number", "since a boolean",
        "action before 1970", "since out of range",
    ],
)
def test_what_cannot_be_read_is_counted_and_left(fake, conversations, capsys, key, value):
    fake.put(key, value)

    code, out, _ = _run(capsys)

    assert code == 0
    assert conversations.rows == {}
    assert _counts(out) == _report(unreadable=1)


def test_each_record_is_counted_once_in_the_first_class_that_fits(fake, conversations, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE, since=NOW - HOUR))  # unreadable
    fake.put(_key(ONE), _record(ONE))  # no handover
    fake.put(_key(TWO, MISSING_CHANNEL), _record(TWO, since=NOW - 3 * HOUR))  # expired, on no channel
    fake.put(_key(TWO), _record(TWO, since=NOW - HOUR))  # moved
    fake.put(_key(THREE, MISSING_CHANNEL), _record(THREE, since=NOW - HOUR))  # skipped
    fake.put(_key(HIDDEN), _record(HIDDEN, since=NOW - HOUR, active_at=NOW - 60))  # moved

    code, out, _ = _run(capsys)

    assert code == 0
    assert _counts(out) == _report(unreadable=1, no_handover=1, expired=1, skipped=1, moved=2)


def test_the_report_names_no_customer(fake, conversations, capsys):
    conversations.rows[(CHANNEL, THREE)] = Handover(state="ai", round_no=1)
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR))
    fake.put(_key(TWO), _record(TWO, since=NOW - 3 * HOUR))
    fake.put(_key(THREE), _record(THREE, since=NOW - HOUR))
    fake.put(_key(HIDDEN, MISSING_CHANNEL), _record(HIDDEN, since=NOW - HOUR))
    fake.put(f"chat:user:{ONE}", "not json")

    code, out, err = _run(capsys)

    assert code == 0
    assert len(out.splitlines()) == 5
    for number in (ONE, TWO, THREE, HIDDEN):
        assert number not in out + err


def test_the_production_instance_may_run_it_too(fake, conversations, capsys):
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR))
    with patch.object(settings, "chatbot_env", "production"), \
            patch.object(settings, "mysql_url", "mysql://app:pw@db:3306/chatbot"):
        code, out, err = _run(capsys)

    assert code == 0, err
    migration._channels.assert_called_once_with("mysql://app:pw@db:3306/chatbot", "production")
    assert _counts(out) == _report(moved=1)


# --- refusals: nothing is changed


def _untouched(fake, conversations, capsys, *, factory_called: bool) -> str:
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR), px=600_000)
    before = fake.state()

    code, out, err = _run(capsys)

    assert code == 1
    assert fake.state() == before
    assert conversations.rows == {}
    assert out == ""
    assert migration._client_factory.called is factory_called
    assert ONE not in err
    return err


def test_without_a_redis_url_nothing_is_done(fake, conversations, capsys):
    with patch.object(settings, "redis_url", ""):
        err = _untouched(fake, conversations, capsys, factory_called=False)

    assert "REDIS_URL" in err
    assert "nothing was changed" in err


def test_a_redis_that_cannot_be_reached_changes_nothing(fake, conversations, capsys):
    fake.unreachable = True

    err = _untouched(fake, conversations, capsys, factory_called=True)

    assert "cannot reach Redis" in err
    assert "nothing was changed" in err


def test_a_redis_client_that_cannot_be_built_changes_nothing(fake, conversations, capsys):
    migration._client_factory.side_effect = ConnectionError("no route to host")

    err = _untouched(fake, conversations, capsys, factory_called=True)

    assert "nothing was changed" in err


@pytest.mark.parametrize("env", ["", "staging"])
def test_an_instance_that_is_not_named_is_refused(fake, conversations, capsys, env):
    with patch.object(settings, "chatbot_env", env):
        err = _untouched(fake, conversations, capsys, factory_called=False)

    migration._channels.assert_not_called()
    assert db.ENV_VAR in err


def test_a_database_that_cannot_be_used_changes_nothing(fake, conversations, capsys):
    migration._channels.side_effect = db.InstanceError(
        f"this database belongs to the production instance but {db.ENV_VAR}=demo; refusing to use it"
    )

    err = _untouched(fake, conversations, capsys, factory_called=False)

    assert "production instance" in err
    assert "nothing was changed" in err


def test_a_conversation_table_that_cannot_be_written_changes_nothing(fake, conversations, capsys):
    conversations.fail_writes = True

    err = _untouched(fake, conversations, capsys, factory_called=True)

    assert "cannot insert the conversation" in err


def test_a_failure_part_way_is_reported_by_its_type_and_a_second_run_finishes(fake, conversations, capsys):
    fake.put(_key(ONE), _record(ONE, since=NOW - HOUR))
    fake.put(_key(TWO), _record(TWO, since=NOW - HOUR))
    real_get = fake.get

    def fail_on_the_second(key):
        if key == _key(TWO):
            raise ConnectionError(f"lost the connection while reading {key}")
        return real_get(key)

    fake.get = fail_on_the_second
    code, out, err = _run(capsys)

    assert code == 1
    assert "ConnectionError" in err
    assert ONE not in err and TWO not in err
    assert set(conversations.rows) == {(CHANNEL, ONE)}

    fake.get = real_get
    code, out, _ = _run(capsys)
    assert code == 0
    assert set(conversations.rows) == {(CHANNEL, ONE), (CHANNEL, TWO)}
    assert _counts(out) == _report(skipped=1, moved=1)


# --- against a real MySQL


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url, a tenant and its channel, in a database migrated to head as the demo instance's."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    tenant, [channel] = _tenant_with_channels(mysql_url, "first-example", "100000000000001")
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url, tenant, channel


def _rows(url) -> dict[tuple[int, str], tuple]:
    return {
        (channel_id, customer_ref): (tenant_id, Handover(state, via, since, last_human_at, expires_at,
                                                         bool(hold), round_no))
        for channel_id, customer_ref, tenant_id, state, via, since, last_human_at, expires_at, hold, round_no
        in _select(url, f"SELECT channel_id, customer_ref, tenant_id, {UPPER} FROM customer_conversation")
    }


@pytest.mark.integration
def test_on_a_real_database_the_handovers_in_progress_are_moved_once(database, redis, capsys):
    url, tenant, channel = database
    handed_back = Handover(state="ai", round_no=1)
    assert store.insert_if_absent(tenant, channel, "60100000009", handed_back, _at(-60))
    redis.put(_key(ONE, channel), _record(ONE, since=NOW - 3 * HOUR, active_at=NOW - HOUR))
    redis.put(_key(TWO, channel), _record(TWO, since=NOW - HOUR, active_at=NOW - HOUR))
    redis.put(_key(THREE, channel), _record(THREE, since=NOW - 3 * HOUR))
    redis.put(_key(HIDDEN, channel + 1000), _record(HIDDEN, since=NOW - HOUR))
    redis.put(_key("60100000009", channel), _record("60100000009", since=NOW - HOUR))
    redis.put(_key("60100000008", channel), _record("60100000008"))
    redis.put(f"chat:user:{ONE}", _record(ONE, since=NOW - HOUR))
    records = redis.state()

    code, out, err = _run(capsys)

    assert code == 0, err
    assert _counts(out) == _report(unreadable=1, no_handover=1, expired=1, skipped=2, moved=2)
    moved = {
        (channel, ONE): (tenant, _human(-3 * HOUR, -HOUR, -HOUR + IDLE)),
        (channel, TWO): (tenant, _requested(-HOUR, -HOUR + IDLE)),
        (channel, "60100000009"): (tenant, handed_back),
    }
    assert _rows(url) == moved
    assert redis.state() == records
    for number in (ONE, TWO, THREE, HIDDEN, "60100000009", "60100000008"):
        assert number not in out + err

    code, out, _ = _run(capsys)

    assert code == 0
    assert _counts(out) == _report(unreadable=1, no_handover=1, expired=1, skipped=4)
    assert _rows(url) == moved


@pytest.mark.integration
def test_a_database_recorded_as_another_instance_changes_nothing(database, redis, capsys):
    url, _, channel = database
    redis.put(_key(ONE, channel), _record(ONE, since=NOW - HOUR))

    with patch.object(settings, "chatbot_env", "production"):
        code, out, err = _run(capsys)

    assert code == 1
    assert out == ""
    assert "demo instance" in err and "nothing was changed" in err
    assert not migration._client_factory.called
    assert _rows(url) == {}


@pytest.mark.integration
def test_a_database_that_cannot_be_reached_changes_nothing(redis, capsys):
    redis.put(_key(ONE), _record(ONE, since=NOW - HOUR))
    before = redis.state()

    with patch.object(settings, "mysql_url", "mysql://app:pw@127.0.0.1:1/chatbot"):
        code, out, err = _run(capsys)

    assert code == 1
    assert out == ""
    assert "nothing was changed" in err
    assert "pw" not in err and ONE not in err
    assert not migration._client_factory.called
    assert redis.state() == before
