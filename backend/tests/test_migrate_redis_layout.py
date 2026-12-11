"""Moving the Demo's customer records under the industry demo channel (CHAT-TASK-014).

`python -m app.tasks.migrate_redis_layout`, against a stand-in Redis. The
industry demo channel is conftest.py's demo number in the unit tests, and the
demo seed's channel in the one marked integration, where the instance record
is checked for real.
"""
import fnmatch
import json
from unittest.mock import Mock, patch

import pytest

from app.config import settings
from app.tasks import migrate_redis_layout as migration
from app.tenancy import db, resolve
from tests import test_tenancy_resolve
from tests.test_seed_demo import PNID
from tests.test_tenancy_resolve import _row

# The demo seed's database, as the resolve tests build it.
seeded = test_tenancy_resolve.seeded

ONE = "60111222333"
TWO = "60111222444"
HIDDEN = "MY.13491208655302741918"


class FakeRedis:
    """String values with an expiry in milliseconds: what the migration reads and writes.

    `vanishing` keys expire between being found and being read.
    """

    def __init__(self):
        self.values: dict[str, str] = {}
        self.expiries: dict[str, int] = {}
        self.vanishing: set[str] = set()
        self.unreachable = False

    def put(self, key, value, px=None):
        self.values[key] = value
        if px is not None:
            self.expiries[key] = px

    def ping(self):
        if self.unreachable:
            raise ConnectionError("redis is down")
        return True

    def scan_iter(self, match="*", count=None):
        yield from [key for key in list(self.values) if fnmatch.fnmatchcase(key, match)]

    def _expire_if_vanishing(self, key):
        if key in self.vanishing:
            self.values.pop(key, None)
            self.expiries.pop(key, None)

    def pttl(self, key):
        if key not in self.values:
            return -2
        return self.expiries.get(key, -1)

    def get(self, key):
        self._expire_if_vanishing(key)
        return self.values.get(key)

    def set(self, key, value, nx=False, px=None):
        if nx and key in self.values:
            return None
        self.put(key, value, px)
        return True

    def delete(self, key):
        self.expiries.pop(key, None)
        return 1 if self.values.pop(key, None) is not None else 0

    def state(self):
        return dict(self.values), dict(self.expiries)


def _record(key_id: str, name: str = "Tan") -> str:
    return json.dumps({"key_id": key_id, "phone": key_id, "display_name": name})


@pytest.fixture
def fake():
    fake = FakeRedis()
    with patch.object(migration, "_client_factory", Mock(return_value=fake)), \
            patch.object(migration, "_check_instance", Mock()), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/0"):
        yield fake


def _run(capsys) -> tuple[int, str, str]:
    code = migration.main()
    out, err = capsys.readouterr()
    return code, out, err


def _new(key_id: str, channel_id: int | None = None) -> str:
    return f"chat:user:{channel_id or resolve.demo_channel().id}:{key_id}"


def test_old_keys_move_under_the_industry_demo_channel_with_the_time_they_had_left(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE), px=600_000)
    fake.put(f"chat:user:{HIDDEN}", _record(HIDDEN), px=120_000)

    code, out, err = _run(capsys)

    assert code == 0, err
    assert fake.values == {_new(ONE): _record(ONE), _new(HIDDEN): _record(HIDDEN)}
    assert fake.expiries == {_new(ONE): 600_000, _new(HIDDEN): 120_000}
    assert "moved 2" in out
    assert "skipped 0" in out


def test_an_old_key_without_an_expiry_moves_without_one(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE))

    assert _run(capsys)[0] == 0

    assert fake.values == {_new(ONE): _record(ONE)}
    assert fake.expiries == {}


def test_a_record_already_under_the_new_key_is_kept_and_so_is_the_old_one(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE, "before the deploy"), px=600_000)
    fake.put(_new(ONE), _record(ONE, "since the deploy"), px=900_000)
    fake.put(f"chat:user:{TWO}", _record(TWO), px=600_000)

    code, out, _ = _run(capsys)

    assert code == 0
    assert fake.values == {
        f"chat:user:{ONE}": _record(ONE, "before the deploy"),
        _new(ONE): _record(ONE, "since the deploy"),
        _new(TWO): _record(TWO),
    }
    assert fake.expiries[_new(ONE)] == 900_000
    assert "moved 1" in out
    assert "skipped 1: 1 already had a record" in out


def test_a_key_that_expires_while_being_moved_is_skipped(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE), px=5)
    fake.put(f"chat:user:{TWO}", _record(TWO), px=600_000)
    fake.vanishing.add(f"chat:user:{ONE}")

    code, out, _ = _run(capsys)

    assert code == 0
    assert fake.values == {_new(TWO): _record(TWO)}
    assert "moved 1" in out
    assert "1 expired while being moved" in out


def test_running_it_again_changes_nothing(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE, "before the deploy"), px=600_000)
    fake.put(_new(ONE), _record(ONE, "since the deploy"), px=900_000)
    fake.put(f"chat:user:{TWO}", _record(TWO), px=600_000)
    _run(capsys)
    once = fake.state()

    code, out, _ = _run(capsys)

    assert code == 0
    assert fake.state() == once
    assert "moved 0" in out


def test_keys_of_other_shapes_are_left_alone(fake, capsys):
    others = {
        _new(ONE): _record(ONE),
        f"chat:user:99:{TWO}": _record(TWO),
        f"chat:seen:demo:1:wamid.{ONE}": "1",
        f"chat:daily:demo:1:{ONE}:2026-12-11": "3",
        "chat:crm_send:6a1f0c2e": "{}",
    }
    for key, value in others.items():
        fake.put(key, value, px=600_000)

    code, out, _ = _run(capsys)

    assert code == 0
    assert fake.values == others
    assert "moved 0" in out


def test_the_report_names_no_customer(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE, "before the deploy"))
    fake.put(_new(ONE), _record(ONE, "since the deploy"))
    fake.put(f"chat:user:{HIDDEN}", _record(HIDDEN))

    _, out, err = _run(capsys)

    for number in (ONE, HIDDEN):
        assert number not in out + err


# --- refusals: nothing is changed


def _untouched(fake, capsys, *, factory_called: bool):
    fake.put(f"chat:user:{ONE}", _record(ONE), px=600_000)
    before = fake.state()

    code, out, err = _run(capsys)

    assert code != 0
    assert fake.state() == before
    assert out == ""
    assert "nothing was changed" in err
    assert migration._client_factory.called is factory_called
    return err


def test_without_a_redis_url_nothing_is_done(fake, capsys):
    with patch.object(settings, "redis_url", ""):
        err = _untouched(fake, capsys, factory_called=False)

    assert "REDIS_URL" in err


def test_a_redis_that_cannot_be_reached_changes_nothing(fake, capsys):
    fake.unreachable = True

    err = _untouched(fake, capsys, factory_called=True)

    assert "cannot reach Redis" in err


def test_a_redis_client_that_cannot_be_built_changes_nothing(fake, capsys):
    migration._client_factory.side_effect = ConnectionError("no route to host")

    _untouched(fake, capsys, factory_called=True)


@pytest.mark.parametrize(
    "missing",
    [
        resolve.ChannelUnavailable("the tenant 'industry-demo' has no active WhatsApp channel, or is not active"),
        resolve.ChannelUnavailable("cannot read the industry demo channel from the database (OperationalError)"),
    ],
    ids=["none or more than one", "cannot be read"],
)
def test_without_the_industry_demo_channel_nothing_is_done(fake, capsys, missing):
    with patch.object(resolve, "read_demo_channel", Mock(side_effect=missing)):
        err = _untouched(fake, capsys, factory_called=False)

    assert "industry demo channel" in err


def test_production_is_refused_before_anything_is_read(fake, capsys):
    with patch.object(settings, "chatbot_env", "production"), \
            patch.object(resolve, "read_demo_channel") as read:
        err = _untouched(fake, capsys, factory_called=False)

    migration._check_instance.assert_not_called()
    read.assert_not_called()
    assert "demo" in err


@pytest.mark.parametrize("env", ["", "staging"])
def test_an_instance_that_is_not_named_is_refused(fake, capsys, env):
    with patch.object(settings, "chatbot_env", env):
        err = _untouched(fake, capsys, factory_called=False)

    assert db.ENV_VAR in err


def test_a_database_recorded_as_another_instance_is_refused(fake, capsys):
    migration._check_instance.side_effect = db.InstanceError(
        f"this database belongs to the production instance but {db.ENV_VAR}=demo; refusing to use it"
    )
    with patch.object(resolve, "read_demo_channel") as read:
        err = _untouched(fake, capsys, factory_called=False)

    read.assert_not_called()
    assert "production instance" in err


def test_the_instance_record_is_checked_on_the_settings_database(fake, capsys):
    with patch.object(settings, "mysql_url", "mysql://app:pw@db:3306/chatbot"):
        assert _run(capsys)[0] == 0

    migration._check_instance.assert_called_once_with("mysql://app:pw@db:3306/chatbot", "demo")


def test_a_failure_part_way_is_reported_by_its_type_and_a_second_run_finishes(fake, capsys):
    fake.put(f"chat:user:{ONE}", _record(ONE), px=600_000)
    fake.put(f"chat:user:{TWO}", _record(TWO), px=600_000)
    real_get = fake.get

    def fail_on_the_second(key):
        if key == f"chat:user:{TWO}":
            raise ConnectionError(f"lost the connection while reading {key}")
        return real_get(key)

    fake.get = fail_on_the_second
    code, out, err = _run(capsys)

    assert code != 0
    assert "ConnectionError" in err
    assert ONE not in err and TWO not in err
    assert fake.values == {_new(ONE): _record(ONE), f"chat:user:{TWO}": _record(TWO)}

    fake.get = real_get
    assert _run(capsys)[0] == 0
    assert fake.values == {_new(ONE): _record(ONE), _new(TWO): _record(TWO)}


# --- against the migrated database


@pytest.mark.integration
def test_on_the_seeded_demo_database_the_records_move_under_its_channel(seeded, capsys):
    channel_id = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))["id"]
    fake = FakeRedis()
    fake.put(f"chat:user:{ONE}", _record(ONE), px=600_000)

    with patch.object(migration, "_client_factory", Mock(return_value=fake)), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/0"):
        code, out, err = _run(capsys)

    assert code == 0, err
    assert fake.values == {f"chat:user:{channel_id}:{ONE}": _record(ONE)}
    assert fake.expiries == {f"chat:user:{channel_id}:{ONE}": 600_000}
