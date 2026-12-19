"""The `messages_purged` event (CHAT-TASK-101, DESIGN_CRM_LINK L-11, 6.5 and section 14).

`enqueue_purge` queues it, or raises and queues nothing; a 422 to it keeps it
at the head. A stand-in Redis and httpx.MockTransport, as test_crm_events.py
has them; the channels are read through the real `resolve.channel_by_id`,
over stand-ins for its two database reads; the customers' records are the
shared `user_store`, in memory under pytest unless a test gives it a Redis.
Moments are built from UTC and turned into the local time of whoever runs the
tests, so the answers do not depend on the zone or the hour. Numbers and
credentials are examples.
"""
import json
import time
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from app.config import settings
from app.services import crm_events
from app.services.user_store import UserProfile, user_store
from app.tenancy import resolve
from tests.test_crm_events import SECRET, Clock, Crm, FakeRedis

PHONE = "60123456789"
BSUID = "MY.abc123"
OTHER_BSUID = "MY.xyz789"


@pytest.fixture(autouse=True)
def _fresh_module():
    crm_events.reset()
    yield
    crm_events.reset()


@pytest.fixture
def fake(monkeypatch):
    redis = FakeRedis()
    monkeypatch.setattr(crm_events, "_client_factory", lambda url: redis)
    return redis


@pytest.fixture
def clock(monkeypatch):
    now = Clock()
    monkeypatch.setattr(crm_events, "_now", now)
    return now


@pytest.fixture
def switched_on():
    with patch.object(settings, "crm_events_enabled", True), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "crm_events_secret", SECRET):
        yield


def _channel(channel_id, *, handover="workbench", crm_linked=True, status="active", tenant_status="active"):
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id=f"30000000{channel_id}",
        status=status,
        tenant_id=1,
        tenant_slug="acme",
        tenant_status=tenant_status,
        app_id="1000000001",
        business_token="demo-token-acme",
        app_secret="demo-app-secret",
        handover=handover,
        crm_linked=crm_linked,
    )


LINKED = _channel(31)
UNLINKED_PHONE_APP = _channel(32, handover="phone_app", crm_linked=False)
DISABLED = _channel(33, crm_linked=False, status="disabled", tenant_status="closed")
CHANNELS = {channel.id: channel for channel in (LINKED, UNLINKED_PHONE_APP, DISABLED)}


@pytest.fixture
def channels(monkeypatch):
    """The three channels above, as the database would answer them; what was read is kept."""
    read = []

    def read_channel_number(channel_id):
        read.append(channel_id)
        channel = CHANNELS.get(channel_id)
        return None if channel is None else channel.phone_number_id

    def read_channel(phone_number_id):
        return next((c for c in CHANNELS.values() if c.phone_number_id == phone_number_id), None)

    monkeypatch.setattr(resolve, "read_channel_number", read_channel_number)
    monkeypatch.setattr(resolve, "read_channel", read_channel)
    return read


def _on_file(channel, *, phone=None, bsuid=None, name=None):
    """A customer's record on `channel`, filed as `user_store` files it: by the number, else the BSUID."""
    with resolve.serving(channel):
        user_store.save(UserProfile(key_id=phone or bsuid, phone=phone, user_id=bsuid, username=name))


def _purge(conversation_id=501, channel_id=LINKED.id, customer_ref=PHONE, crm_pushed=True, before=None,
           reason="retention"):
    return crm_events.enqueue_purge(conversation_id, channel_id, customer_ref, crm_pushed, before, reason)


def _queued(fake) -> list[dict]:
    return [json.loads(raw) for raw in fake.queue()]


def _local(moment: datetime) -> datetime:
    """A UTC moment as the container's local time, naive, the way the deleting tasks hold it."""
    return moment.astimezone().replace(tzinfo=None)


# -- the event ---------------------------------------------------------------------------------------


def test_a_pushed_conversation_queues_one_event_with_every_key(switched_on, fake, clock, channels):
    _on_file(LINKED, phone=PHONE, bsuid=BSUID, name="Aisha")
    before = _local(datetime(2025, 12, 18, 20, 15, 30, 999999, tzinfo=timezone.utc))

    assert _purge(before=before, reason="retention") == crm_events.PURGE_QUEUED

    [event] = _queued(fake)
    assert set(event) == {"event_id", "type", "occurred_at", "visitor", "conversation_ref", "before", "reason"}
    assert event["type"] == "messages_purged"
    assert event["occurred_at"] == "2025-10-09T08:53:20Z"
    assert event["conversation_ref"] == "501"
    assert event["before"] == "2025-12-18T20:15:30Z"
    assert event["reason"] == "retention"
    assert event["visitor"] == {"phone": PHONE, "bsuid": BSUID, "profile_name": "Aisha"}
    _purge(conversation_id=502)
    first, second = _queued(fake)
    assert first["event_id"] != second["event_id"] and second["conversation_ref"] == "502"


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc), "2026-01-01T00:00:00Z"),
        (datetime(2026, 6, 30, 23, 59, 59, 999000, tzinfo=timezone.utc), "2026-06-30T23:59:59Z"),
        (datetime(2026, 12, 31, 15, 59, 59, 1, tzinfo=timezone.utc), "2026-12-31T15:59:59Z"),
    ],
    ids=["on-the-second", "a-millisecond-short", "a-microsecond-past"],
)
def test_before_is_the_local_moment_in_utc_down_to_the_second(switched_on, fake, channels, moment, expected):
    _purge(before=_local(moment))
    [event] = _queued(fake)
    assert event["before"] == expected


def test_all_of_them_deleted_is_a_before_of_null_with_the_key_there(switched_on, fake, channels):
    _purge(before=None)
    [raw] = fake.queue()
    assert '"before": null' in raw
    assert json.loads(raw)["before"] is None


@pytest.mark.parametrize("reason", ["retention", "erasure", "tenant_closed"])
def test_each_of_the_three_reasons_is_queued(switched_on, fake, channels, reason):
    assert _purge(reason=reason) == crm_events.PURGE_QUEUED
    assert [event["reason"] for event in _queued(fake)] == [reason]


@pytest.mark.parametrize("reason", ["other", "Retention", "", None, 1])
def test_any_other_reason_is_refused(switched_on, fake, channels, reason):
    with pytest.raises(crm_events.PurgeNotQueued):
        _purge(reason=reason)
    assert fake.calls == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"conversation_id": 0},
        {"conversation_id": True},
        {"conversation_id": "501"},
        {"conversation_id": None},
        {"channel_id": None},
        {"channel_id": -1},
        {"customer_ref": ""},
        {"customer_ref": "   "},
        {"customer_ref": None},
        {"crm_pushed": "yes"},
        {"crm_pushed": None},
        {"crm_pushed": 2},
        {"before": datetime(2026, 1, 1, tzinfo=timezone.utc)},
        {"before": "2026-01-01T00:00:00Z"},
        {"before": 1767225600},
    ],
    ids=lambda arguments: "-".join(f"{key}={value!r}" for key, value in arguments.items()),
)
def test_an_argument_that_is_not_valid_raises_and_queues_nothing(switched_on, fake, channels, arguments):
    with pytest.raises(crm_events.PurgeNotQueued):
        _purge(**arguments)
    assert fake.calls == []


def test_it_goes_behind_the_events_already_queued(switched_on, fake, channels):
    crm_events.enqueue("customer_message", crm_events.visitor(PHONE, None, None), message={"wa_message_id": "w1"})
    _purge()
    assert [event["type"] for event in _queued(fake)] == ["customer_message", "messages_purged"]


# -- by the mark alone ---------------------------------------------------------------------------------


@pytest.mark.parametrize("crm_pushed", [False, 0])
def test_a_conversation_not_pushed_is_no_need_and_nothing_is_read_or_queued(fake, channels, crm_pushed):
    # Switched off, even: nothing is to be told.
    with patch.object(settings, "crm_events_enabled", False):
        assert _purge(crm_pushed=crm_pushed) == crm_events.PURGE_NOT_NEEDED
    with patch.object(settings, "crm_events_enabled", True), \
            patch.object(settings, "redis_url", "redis://stand-in:6379/16"), \
            patch.object(settings, "crm_events_secret", SECRET):
        assert _purge(crm_pushed=crm_pushed) == crm_events.PURGE_NOT_NEEDED
    assert fake.calls == [] and channels == []


@pytest.mark.parametrize(
    "channel",
    [LINKED, UNLINKED_PHONE_APP, DISABLED],
    ids=["linked", "unlinked-handing-over-to-the-phone-app", "disabled-on-a-closed-tenant"],
)
def test_a_pushed_conversation_is_queued_whatever_its_channel_is_now(switched_on, fake, channels, channel):
    assert _purge(channel_id=channel.id, crm_pushed=1) == crm_events.PURGE_QUEUED
    assert [event["conversation_ref"] for event in _queued(fake)] == ["501"]
    assert channels == [channel.id]


def test_outside_any_turn_or_in_a_turn_on_another_channel_it_is_queued_and_the_turn_is_left_as_it_was(
    switched_on, fake, channels
):
    with resolve.serving(None):
        assert _purge(conversation_id=601) == crm_events.PURGE_QUEUED
        assert resolve.turn_channel() is None
    with resolve.serving(UNLINKED_PHONE_APP):
        assert _purge(conversation_id=602, channel_id=LINKED.id) == crm_events.PURGE_QUEUED
        assert resolve.turn_channel() is UNLINKED_PHONE_APP
    assert [event["conversation_ref"] for event in _queued(fake)] == ["601", "602"]


def test_the_record_is_the_one_on_the_rows_channel(switched_on, fake, channels):
    _on_file(LINKED, phone=PHONE, bsuid=BSUID, name="Aisha")
    _on_file(UNLINKED_PHONE_APP, phone=PHONE, bsuid=OTHER_BSUID, name="Someone else")

    with resolve.serving(LINKED):
        _purge(conversation_id=701, channel_id=UNLINKED_PHONE_APP.id)
    with resolve.serving(None):
        _purge(conversation_id=702, channel_id=DISABLED.id)

    first, second = _queued(fake)
    assert first["visitor"] == {"phone": PHONE, "bsuid": OTHER_BSUID, "profile_name": "Someone else"}
    # Nothing on file on that channel: from the row's customer alone.
    assert second["visitor"] == {"phone": PHONE, "bsuid": None, "profile_name": None}


# -- who the visitor is ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("on_file", "customer_ref", "expected"),
    [
        ({"phone": PHONE, "bsuid": BSUID, "name": "Aisha"}, PHONE, {"phone": PHONE, "bsuid": BSUID, "profile_name": "Aisha"}),
        ({"phone": PHONE}, PHONE, {"phone": PHONE, "bsuid": None, "profile_name": None}),
        ({"bsuid": BSUID, "name": "Aisha"}, BSUID, {"phone": None, "bsuid": BSUID, "profile_name": "Aisha"}),
        (None, PHONE, {"phone": PHONE, "bsuid": None, "profile_name": None}),
        (None, BSUID, {"phone": None, "bsuid": BSUID, "profile_name": None}),
    ],
    ids=["both-on-file", "only-the-number", "only-the-bsuid", "no-record-a-number", "no-record-a-bsuid"],
)
def test_the_visitor_carries_what_there_is_of_the_number_and_the_bsuid(
    switched_on, fake, channels, on_file, customer_ref, expected
):
    if on_file is not None:
        _on_file(LINKED, **on_file)
    _purge(customer_ref=customer_ref)
    [event] = _queued(fake)
    assert event["visitor"] == expected


# -- what raises ------------------------------------------------------------------------------------------


def _says_no_customer(error, caplog) -> None:
    for text in (str(error), caplog.text):
        assert PHONE not in text and BSUID not in text


def test_switched_off_it_raises_and_nothing_is_read_or_queued(fake, channels, caplog):
    with patch.object(settings, "crm_events_enabled", False), \
            pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    assert "CRM_EVENTS_ENABLED" in str(raised.value)
    assert fake.calls == [] and channels == []
    _says_no_customer(raised.value, caplog)


@pytest.mark.parametrize(("setting", "named"), [("crm_events_secret", "CRM_EVENTS_SECRET"), ("redis_url", "REDIS_URL")])
def test_switched_on_without_what_it_needs_it_raises(switched_on, fake, channels, setting, named):
    with patch.object(settings, setting, ""), pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    assert named in str(raised.value)
    assert fake.calls == [] and channels == []


def test_a_channel_that_cannot_be_read_raises(switched_on, fake, channels, monkeypatch, caplog):
    def unreadable(channel_id):
        raise resolve.ChannelUnavailable(f"cannot read the channel {channel_id} from the database (OperationalError)")

    monkeypatch.setattr(resolve, "read_channel_number", unreadable)
    with pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    assert "ChannelUnavailable" in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert fake.calls == []
    _says_no_customer(raised.value, caplog)


def test_a_channel_that_is_not_there_raises(switched_on, fake, channels):
    with pytest.raises(crm_events.PurgeNotQueued):
        _purge(channel_id=99)
    assert fake.calls == []


def test_a_redis_that_fails_raises_and_leaves_the_breaker_as_it_was(switched_on, fake, channels, caplog):
    fake.fail = True
    with pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    assert "ConnectionError" in str(raised.value)
    assert fake.queue() == [] and fake.calls == ["rpush"]
    assert crm_events._offline_until == 0.0
    _says_no_customer(raised.value, caplog)


def test_a_redis_that_cannot_be_created_raises(switched_on, channels, monkeypatch):
    def broken(url):
        raise ConnectionError("no route to host")

    monkeypatch.setattr(crm_events, "_client_factory", broken)
    with pytest.raises(crm_events.PurgeNotQueued):
        _purge()


def test_redis_is_tried_although_another_event_was_dropped_a_moment_ago(switched_on, fake, clock, channels, caplog):
    fake.fail = True
    with caplog.at_level("ERROR"):
        crm_events.enqueue("customer_message", crm_events.visitor(PHONE, None, None), message={"wa_message_id": "w1"})
    breaker = crm_events._offline_until
    assert breaker > clock.at
    fake.fail = False

    assert _purge() == crm_events.PURGE_QUEUED

    assert [event["type"] for event in _queued(fake)] == ["messages_purged"]
    assert crm_events._offline_until == breaker
    # It fails within the window too, raised, rather than dropped.
    fake.fail = True
    with pytest.raises(crm_events.PurgeNotQueued):
        _purge(conversation_id=502)


class _Records:
    """A Redis for the customers' records whose reads fail, so the store falls back to memory."""

    def get(self, key):
        raise ConnectionError("redis is down")

    def set(self, key, value, ex=None):
        raise ConnectionError("redis is down")


@pytest.fixture
def records_in_redis(monkeypatch):
    """`user_store` as in production: a Redis configured, here one whose reads fail."""
    monkeypatch.setattr(user_store, "_url", "redis://stand-in:6379/15")
    monkeypatch.setattr(user_store, "_client_factory", lambda url: _Records())
    user_store.reset()
    yield
    user_store.reset()


def test_records_already_kept_from_redis_raise_before_anything_is_read(
    switched_on, fake, channels, records_in_redis, monkeypatch, caplog
):
    monkeypatch.setattr(user_store, "_offline_until", time.time() + 3600)
    with patch.object(user_store, "get") as read, pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    read.assert_not_called()
    assert fake.calls == []
    _says_no_customer(raised.value, caplog)


def test_a_read_of_the_record_that_fails_raises(switched_on, fake, channels, records_in_redis, caplog):
    # The read answers "nothing on file", from memory, and says so only by going offline.
    with pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    assert user_store.offline()
    assert fake.calls == []
    _says_no_customer(raised.value, caplog)


def test_a_read_that_raises_raises(switched_on, fake, channels, monkeypatch, caplog):
    def broken(identifier):
        raise RuntimeError(f"no record for {identifier}")

    monkeypatch.setattr(user_store, "get", broken)
    with pytest.raises(crm_events.PurgeNotQueued) as raised:
        _purge()
    assert "RuntimeError" in str(raised.value)
    assert fake.calls == []
    _says_no_customer(raised.value, caplog)


# -- the CRM's 422 ------------------------------------------------------------------------------------------


def _visitor():
    return crm_events.visitor(PHONE, BSUID, "Aisha")


def test_a_422_to_it_keeps_it_at_the_head_alarms_and_holds_up_the_rest_until_a_200(
    switched_on, fake, clock, channels, caplog
):
    _purge()
    crm_events.enqueue("customer_message", _visitor(), message={"wa_message_id": "w2", "body": "next"})
    purge, behind = fake.queue()
    crm = Crm(422, 422, 200, 200)
    http = crm.client()

    def errors():
        return [r for r in caplog.records if r.name == crm_events.__name__ and r.levelname == "ERROR"]

    with caplog.at_level("INFO"):
        assert crm_events.deliver_one(fake, http) == crm_events.RETRY
        assert crm_events.deliver_one(fake, http) == crm_events.RETRY
        assert fake.queue() == [purge, behind] and fake.dead() == []
        assert [r.content.decode() for r in crm.requests] == [purge, purge]
        # Said at once, then not again within ten minutes.
        [alarm] = errors()
        assert "messages_purged" in alarm.getMessage() and "waits" in alarm.getMessage()

        assert crm_events.deliver_one(fake, http) == crm_events.DELIVERED
        assert crm_events.deliver_one(fake, http) == crm_events.DELIVERED

    assert [r.content.decode() for r in crm.requests] == [purge, purge, purge, behind]
    assert fake.queue() == [] and fake.dead() == []
    assert "delivering again after 2 failed attempts" in caplog.text
    assert PHONE not in caplog.text and BSUID not in caplog.text


def test_a_422_to_it_is_retried_with_the_backoff(switched_on, fake, channels):
    _purge()
    crm_events.enqueue("customer_message", _visitor(), message={"wa_message_id": "w2"})
    crm = Crm(422, 422, 422, 200, 200)
    slept = []

    class Stop(BaseException):
        pass

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) >= 4:
            raise Stop

    with pytest.raises(Stop):
        crm_events.run_forever(fake, crm.client(), sleep)

    assert slept == [2, 4, 8, crm_events.IDLE_POLL_SECONDS]
    assert [json.loads(r.content)["type"] for r in crm.requests] == ["messages_purged"] * 4 + ["customer_message"]
    assert fake.queue() == [] and fake.dead() == []


def test_a_422_to_another_event_is_still_a_dead_letter(switched_on, fake, channels, caplog):
    crm_events.enqueue("customer_message", _visitor(), message={"wa_message_id": "w1"})
    _purge()
    bad, purge = fake.queue()
    crm = Crm(422, 200)
    http = crm.client()

    with caplog.at_level("ERROR"):
        assert crm_events.deliver_one(fake, http) == crm_events.DEAD
    assert crm_events.deliver_one(fake, http) == crm_events.DELIVERED

    assert [json.loads(raw)["event"] for raw in fake.dead()] == [bad]
    assert [r.content.decode() for r in crm.requests] == [bad, purge]
    assert fake.queue() == []


@pytest.mark.parametrize(
    "head",
    ["not json at all", '["messages_purged"]', '{"type": ["messages_purged"]}', '{"kind": "messages_purged"}'],
    ids=["not-json", "a-list", "a-type-that-is-not-a-string", "no-type"],
)
def test_a_head_whose_type_cannot_be_read_is_a_dead_letter_on_a_422(switched_on, fake, head):
    fake.lists[crm_events.QUEUE_KEY] = [head]
    assert crm_events.deliver_one(fake, Crm(422).client()) == crm_events.DEAD
    assert fake.queue() == [] and [json.loads(raw)["event"] for raw in fake.dead()] == [head]


@pytest.mark.parametrize("answer", [401, 503, 500, 404])
def test_its_other_answers_are_as_any_events(switched_on, fake, channels, answer):
    _purge()
    before = list(fake.queue())
    assert crm_events.deliver_one(fake, Crm(answer).client()) == crm_events.RETRY
    assert fake.queue() == before and fake.dead() == []
