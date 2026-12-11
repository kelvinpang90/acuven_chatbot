"""The customer profile store, against a stand-in Redis.

The stand-in is deliberately tiny -- get/set/delete with an expiry -- rather than
a real server or a fake library. What has to be asserted here is the contract
this module relies on (a value comes back as it went in, `ex` is reset on every
write) and, more importantly, what happens when the server is not there at all.

Since CHAT-TASK-014 a record is filed under its channel: the turn's, which in a
unit test is the demo number's (conftest.py) unless a test serves another. The
stopgap for no turn at all -- the industry demo channel -- is asserted here for
all three customer stores, and only here, so CHAT-TASK-015 deletes it in one
file.
"""
import fnmatch
import json
import time
from unittest.mock import Mock, patch

import pytest

from app.config import settings
from app.services import doc_store, phone
from app.services import user_store as us
from app.services.llm import Document
from app.services.user_store import (
    KEY_PREFIX,
    RETRY_AFTER_SECONDS,
    Message,
    UserStore,
)
from app.session_store import MAX_HISTORY_MESSAGES, SessionStore
from app.tenancy import resolve


def _channel(channel_id: int) -> resolve.ResolvedChannel:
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
    )


# Two channels that are not the demo number's.
ACME = _channel(21)
BETA = _channel(22)


def _key(filed_as: str, channel: resolve.ResolvedChannel | None = None) -> str:
    """Where a record filed as `filed_as` lives: on `channel`, else on the one being served."""
    return f"{KEY_PREFIX}{(channel or resolve.filing_channel()).id}:{filed_as}"


class FakeRedis:
    """Just enough Redis: string values with an expiry, a SCAN, and a fail switch."""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.expiries: dict[str, int] = {}
        self.fail = False
        self.calls = 0

    def _check(self):
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis is down")

    def get(self, key):
        self._check()
        return self.values.get(key)

    def set(self, key, value, ex=None):
        self._check()
        self.values[key] = value
        self.expiries[key] = ex

    def delete(self, key):
        self._check()
        self.values.pop(key, None)
        self.expiries.pop(key, None)

    def scan_iter(self, match="*", count=None):
        self._check()
        yield from [key for key in list(self.values) if fnmatch.fnmatchcase(key, match)]


@pytest.fixture
def fake():
    return FakeRedis()


@pytest.fixture
def store(fake):
    return UserStore("redis://stand-in:6379/0", client_factory=lambda url: fake)


def test_save_then_read_back_every_field(store):
    profile = store.get_or_create("+60 17-394 8123")
    profile.bot_id = "retail"
    profile.display_name = "Tan"
    profile.language = "zh"
    profile.erp_customer_id = "CUST-42"
    profile.crm_contact_id = "17"
    profile.profile["retail"] = {"address": "12 Jalan Bukit"}
    profile.add_message("user", "有没有电饭锅")
    store.save(profile)

    fetched = store.get("+60 17-394 8123")
    assert fetched.bot_id == "retail"
    assert fetched.display_name == "Tan"
    assert fetched.language == "zh"
    assert fetched.erp_customer_id == "CUST-42"
    assert fetched.crm_contact_id == "17"
    assert fetched.profile["retail"] == {"address": "12 Jalan Bukit"}
    assert fetched.history == [Message(role="user", content="有没有电饭锅")]


def test_unknown_number_reads_as_none(store):
    assert store.get("+60111222333") is None


def test_get_or_create_writes_nothing_until_save(store, fake):
    store.get_or_create("+60111222333")
    assert fake.values == {}
    assert store.get("+60111222333") is None


def test_one_number_written_four_ways_is_one_record(store, fake):
    """The web chat types what a person would; WhatsApp sends bare digits.

    The national form is the one that matters and the one that used to miss:
    "017-3948123" is how a Malaysian writes their own number, and filing it on
    its digits alone put it in a record of its own -- so the laptop found no
    conversation for the customer sitting there on their phone.
    """
    profile = store.get_or_create("60173948123")
    profile.display_name = "Tan"
    store.save(profile)

    assert store.get("+60 17-394 8123").display_name == "Tan"
    assert store.get("(60) 173-948123").display_name == "Tan"
    assert store.get("017-3948123").display_name == "Tan"
    assert store.get("0060173948123").display_name == "Tan"
    assert list(fake.values) == [_key("60173948123")]


def test_a_blank_number_is_refused_rather_than_shared(store):
    """Everyone filing into one key would show a stranger someone's chat."""
    with pytest.raises(ValueError):
        store.get("")
    with pytest.raises(ValueError):
        store.get_or_create("   ")


def test_history_keeps_the_same_window_as_the_session(store):
    profile = store.get_or_create("+60111222333")
    for i in range(MAX_HISTORY_MESSAGES + 5):
        profile.add_message("user", f"msg-{i}")
    store.save(profile)

    history = store.get("+60111222333").history
    assert len(history) == MAX_HISTORY_MESSAGES
    assert history[0].content == "msg-5"
    assert history[-1].content == f"msg-{MAX_HISTORY_MESSAGES + 4}"


def test_a_mutation_without_save_is_not_kept(store):
    profile = store.get_or_create("+60111222333")
    store.save(profile)

    profile.display_name = "never saved"
    assert store.get("+60111222333").display_name is None


# --- the seven-day rolling window ---------------------------------------------


def test_save_sets_a_seven_day_expiry(store, fake):
    store.save(store.get_or_create("+60111222333"))
    assert fake.expiries[_key("60111222333")] == 7 * 24 * 60 * 60


def test_every_write_pushes_the_expiry_back_out(fake):
    store = UserStore("redis://stand-in", ttl_seconds=600, client_factory=lambda url: fake)
    key = _key("60111222333")

    profile = store.get_or_create("+60111222333")
    store.save(profile)
    fake.expiries[key] = 30  # as if most of the window had already elapsed

    store.save(profile)
    assert fake.expiries[key] == 600


def test_last_seen_moves_on_every_save(store):
    profile = store.get_or_create("+60111222333")
    profile.last_seen = 0.0
    store.save(profile)
    assert store.get("+60111222333").last_seen > 0.0


def test_first_seen_survives_later_saves(store):
    store.save(store.get_or_create("+60111222333"))
    first = store.get("+60111222333").first_seen

    later = store.get("+60111222333")
    store.save(later)
    assert store.get("+60111222333").first_seen == first


# --- degradation: none of the above may stop working when Redis does ----------


def test_profiles_still_work_with_no_redis_configured():
    store = UserStore("")
    profile = store.get_or_create("+60111222333")
    profile.display_name = "Tan"
    store.save(profile)

    assert store.get("+60111222333").display_name == "Tan"


def test_a_redis_that_refuses_connections_falls_back_to_memory():
    def explode(url):
        raise ConnectionError("no route to host")

    store = UserStore("redis://gone:6379/0", client_factory=explode)
    profile = store.get_or_create("+60111222333")
    profile.display_name = "Tan"
    store.save(profile)

    assert store.get("+60111222333").display_name == "Tan"


def test_a_redis_that_dies_mid_demo_falls_back_to_memory(store, fake):
    profile = store.get_or_create("+60111222333")
    profile.display_name = "Tan"
    store.save(profile)

    fake.fail = True
    profile.display_name = "Tan Ah Kow"
    store.save(profile)

    assert store.get("+60111222333").display_name == "Tan Ah Kow"


def test_a_dead_redis_is_not_retried_on_every_message(store, fake):
    """Otherwise every turn of the demo waits out the connect timeout."""
    fake.fail = True
    store.get("+60111222333")
    calls_after_first_failure = fake.calls

    for _ in range(5):
        store.get("+60111222333")
    assert fake.calls == calls_after_first_failure


def test_redis_is_picked_back_up_once_the_pause_is_over(store, fake):
    fake.fail = True
    store.get("+60111222333")
    fake.fail = False

    with patch.object(us.time, "time", return_value=time.time() + RETRY_AFTER_SECONDS + 1):
        store.get("+60111222333")
    assert fake.calls > 1


def test_memory_fallback_expires_on_the_same_window():
    store = UserStore("", ttl_seconds=60)
    store.save(store.get_or_create("+60111222333"))

    with patch.object(us.time, "time", return_value=time.time() + 61):
        assert store.get("+60111222333") is None


# --- records written by another build -----------------------------------------


def test_a_record_with_an_unknown_field_still_loads(store, fake):
    """A rollback should cost a field, not crash the demo mid-conversation."""
    fake.values[_key("60111222333")] = json.dumps(
        {"phone": "60111222333", "display_name": "Tan", "invented_by_a_later_build": 1}
    )

    fetched = store.get("+60111222333")
    assert fetched.phone == "60111222333"
    assert fetched.display_name == "Tan"


def test_an_unreadable_record_reads_as_no_record(store, fake):
    fake.values[_key("60111222333")] = "{not json"
    assert store.get("+60111222333") is None


def test_delete_removes_the_record(store):
    store.save(store.get_or_create("+60111222333"))
    store.delete("+60111222333")
    assert store.get("+60111222333") is None


def test_the_module_level_store_reads_its_url_from_settings():
    assert isinstance(us.user_store, UserStore)
    assert us.user_store._url == settings.redis_url


def test_profile_slots_are_per_bot(store):
    profile = store.get_or_create("+60111222333")
    profile.profile["retail"] = {"address": "12 Jalan Bukit"}
    profile.profile["food"] = {"spice": "extra"}
    store.save(profile)

    fetched = store.get("+60111222333")
    assert fetched.profile == {
        "retail": {"address": "12 Jalan Bukit"},
        "food": {"spice": "extra"},
    }


def test_a_record_holding_an_empty_turn_heals_itself_on_read(store, fake):
    """The trap this store could set for the whole demo.

    The Messages API refuses an empty text block, so a single empty turn on file
    made every later message from that number fail -- for the seven days the
    record lives, with nothing to do about it but delete the key by hand. Dropping
    such turns as the record loads means the numbers already spoiled come back on
    their own, rather than only new ones being safe.
    """
    fake.values[_key("60111222333")] = json.dumps(
        {
            "phone": "60111222333",
            "history": [
                {"role": "user", "content": "do you have earbuds"},
                {"role": "assistant", "content": "We have three."},
                {"role": "user", "content": "Update me after it ships"},
                {"role": "assistant", "content": ""},
            ],
        }
    )

    healed = store.get("+60111222333")

    assert [m.content for m in healed.history] == [
        "do you have earbuds",
        "We have three.",
        "Update me after it ships",
    ]
    assert all(m.content.strip() for m in healed.history)


# -- filed under a user id, for a customer with no phone number ----------------


def test_a_record_written_before_the_key_became_a_field_still_loads(store, fake):
    """These live in Redis for seven days at a time, so a deploy always lands on
    records written by the build before it. Failing to read one is forgetting a
    customer in the middle of their conversation."""
    fake.values[_key("60111222333")] = json.dumps(
        {"phone": "60111222333", "display_name": "Tan", "history": []}
    )

    fetched = store.get("+60111222333")

    assert fetched is not None
    assert fetched.key_id == "60111222333"
    assert fetched.phone == "60111222333"
    assert fetched.display_name == "Tan"


def test_a_customer_with_no_phone_number_is_filed_under_their_user_id(store, fake):
    bsuid = "MY.13491208655302741918"

    profile = store.get_or_create(bsuid)
    profile.username = "kelvin.p"
    store.save(profile)

    assert profile.key_id == bsuid
    assert profile.user_id == bsuid
    assert profile.phone is None
    # Kept whole rather than reduced to digits: the country prefix is part of
    # what makes a BSUID unique, and there is no second spelling to reconcile.
    assert _key(bsuid) in fake.values
    assert store.get(bsuid).username == "kelvin.p"


def test_a_user_id_is_never_mistaken_for_a_phone_number():
    assert phone.is_bsuid("MY.13491208655302741918")
    assert not phone.is_bsuid("+60 17-394 8123")
    assert not phone.is_bsuid("60173948123")
    assert not phone.is_bsuid("")


# --- offline() (task 42.1) ------------------------------------------------------


def test_a_store_that_reads_fine_is_not_offline(store):
    store.get("+60111222333")
    assert store.offline() is False


def test_a_failed_read_makes_the_store_offline_for_the_retry_window(store, fake):
    """A None read in this state means "not in memory", not "not on file"."""
    fake.fail = True
    assert store.get("+60111222333") is None
    assert store.offline() is True
    with patch("app.services.user_store.time.time", return_value=time.time() + us.RETRY_AFTER_SECONDS + 1):
        assert store.offline() is False


def test_a_store_without_redis_is_never_offline():
    """Memory is the whole truth there; a None really is "not on file"."""
    memory_only = UserStore("")
    memory_only.get("+60111222333")
    assert memory_only.offline() is False


# --- what save() answers (task 42.1, round 3) -----------------------------------


def test_a_save_that_reaches_redis_says_so(store):
    assert store.save(store.get_or_create("+60111222333")) is True


def test_a_save_that_falls_back_to_memory_says_so(store, fake):
    """Redis still has whatever it had; that is what everyone reads next."""
    fake.fail = True
    assert store.save(store.get_or_create("+60111222333")) is False


def test_a_save_while_redis_is_being_skipped_says_so(store, fake):
    fake.fail = True
    store.get("+60111222333")  # trips the retry window
    fake.fail = False
    assert store.save(store.get_or_create("+60111222333")) is False, "skipped Redis, so memory only"


def test_without_redis_a_save_to_memory_is_the_whole_truth():
    memory_only = UserStore("")
    assert memory_only.save(memory_only.get_or_create("+60111222333")) is True


# --- one number on two channels is two customers (CHAT-TASK-014) ----------------


def _file_on(store: UserStore, channel: resolve.ResolvedChannel, name: str) -> None:
    with resolve.serving(channel):
        profile = store.get_or_create("+60111222333")
        profile.display_name = name
        store.save(profile)


def _two_stores():
    return {"redis": UserStore("redis://stand-in:6379/0", client_factory=lambda url: FakeRedis()), "memory": UserStore("")}


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_one_number_on_two_channels_is_two_records_neither_sees_the_other(backend):
    store = _two_stores()[backend]
    _file_on(store, ACME, "Tan on Acme")

    with resolve.serving(BETA):
        assert store.get("+60111222333") is None
        assert store.everyone() == []
    _file_on(store, BETA, "Tan on Beta")

    with resolve.serving(ACME):
        assert store.get("+60111222333").display_name == "Tan on Acme"
        assert [profile.display_name for profile in store.everyone()] == ["Tan on Acme"]
    with resolve.serving(BETA):
        assert store.get("+60111222333").display_name == "Tan on Beta"
        assert [profile.display_name for profile in store.everyone()] == ["Tan on Beta"]


def test_each_channels_record_has_its_own_key(store, fake):
    _file_on(store, ACME, "Tan on Acme")
    _file_on(store, BETA, "Tan on Beta")

    assert sorted(fake.values) == ["chat:user:21:60111222333", "chat:user:22:60111222333"]


def test_the_memory_fallback_keeps_the_full_keys_of_each_channel():
    store = UserStore("")
    _file_on(store, ACME, "Tan on Acme")
    _file_on(store, BETA, "Tan on Beta")

    assert sorted(store._memory) == ["chat:user:21:60111222333", "chat:user:22:60111222333"]


def test_deleting_on_one_channel_leaves_the_other(store):
    _file_on(store, ACME, "Tan on Acme")
    _file_on(store, BETA, "Tan on Beta")

    with resolve.serving(ACME):
        store.delete("+60111222333")
        assert store.get("+60111222333") is None
    with resolve.serving(BETA):
        assert store.get("+60111222333").display_name == "Tan on Beta"


def test_everyone_scans_only_this_channels_keys(store, fake):
    with patch.object(fake, "scan_iter", wraps=fake.scan_iter) as scan:
        with resolve.serving(ACME):
            store.everyone()

    assert scan.call_args.kwargs["match"] == "chat:user:21:*"


# --- outside a turn: the industry demo channel, until CHAT-TASK-015 ------------


def test_outside_a_turn_the_customer_is_filed_on_the_industry_demo_channel(store, fake):
    demo = resolve.demo_channel()
    with resolve.serving(None):
        profile = store.get_or_create("+60111222333")
        profile.display_name = "Tan"
        store.save(profile)

    assert list(fake.values) == [f"{KEY_PREFIX}{demo.id}:60111222333"]
    with resolve.serving(demo):
        assert store.get("+60111222333").display_name == "Tan"


def test_outside_a_turn_the_count_and_the_dedup_are_the_industry_demo_channels():
    store = SessionStore(daily_msg_limit=1)
    with resolve.serving(None):
        assert store.check_and_increment_daily_count("60111222333") is True
        assert store.is_duplicate_message("wamid.demo.1") is False
    with resolve.serving(resolve.demo_channel()):
        assert store.check_and_increment_daily_count("60111222333") is False
        assert store.is_duplicate_message("wamid.demo.1") is True
    with resolve.serving(ACME):
        assert store.check_and_increment_daily_count("60111222333") is True
        assert store.is_duplicate_message("wamid.demo.1") is False


def test_outside_a_turn_a_file_is_filed_on_the_industry_demo_channel():
    menu = Document(data=b"%PDF-menu", filename="menu.pdf", marker="[document] menu.pdf")
    with resolve.serving(None):
        doc_store.remember("60111222333", menu)

    with resolve.serving(resolve.demo_channel()):
        assert doc_store.get("60111222333") is menu
    with resolve.serving(ACME):
        assert doc_store.get("60111222333") is None


def _no_demo_channel():
    return patch.object(
        resolve, "read_demo_channel", Mock(side_effect=resolve.ChannelUnavailable("no industry demo channel"))
    )


@pytest.mark.parametrize(
    "call",
    [
        lambda store: store.get("+60111222333"),
        lambda store: store.get_or_create("+60111222333"),
        lambda store: store.save(us.UserProfile(key_id="60111222333")),
        lambda store: store.delete("+60111222333"),
        lambda store: store.everyone(),
    ],
    ids=["get", "get_or_create", "save", "delete", "everyone"],
)
def test_outside_a_turn_without_an_industry_demo_channel_the_user_store_raises(store, fake, call):
    with resolve.serving(None), _no_demo_channel():
        with pytest.raises(resolve.ChannelUnavailable):
            call(store)

    assert fake.values == {}


def test_outside_a_turn_without_an_industry_demo_channel_the_session_store_raises():
    store = SessionStore(daily_msg_limit=1)
    with resolve.serving(None), _no_demo_channel():
        with pytest.raises(resolve.ChannelUnavailable):
            store.check_and_increment_daily_count("60111222333")
        with pytest.raises(resolve.ChannelUnavailable):
            store.is_duplicate_message("wamid.demo.1")

    assert store._daily_counts == {}
    assert store._seen_message_ids == {}


def test_outside_a_turn_without_an_industry_demo_channel_the_doc_store_raises():
    menu = Document(data=b"%PDF-menu", filename="menu.pdf", marker="[document] menu.pdf")
    with resolve.serving(None), _no_demo_channel():
        for call in (
            lambda: doc_store.remember("60111222333", menu),
            lambda: doc_store.get("60111222333"),
            lambda: doc_store.forget("60111222333"),
        ):
            with pytest.raises(resolve.ChannelUnavailable):
                call()
