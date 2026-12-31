"""The customer profile store, against a stand-in Redis.

The stand-in is deliberately tiny -- get/set/delete with an expiry -- rather than
a real server or a fake library. What has to be asserted here is the contract
this module relies on (a value comes back as it went in, `ex` is reset on every
write) and, more importantly, what happens when the server is not there at all.

Since CHAT-TASK-014 a record is filed under its channel: the turn's, which in a
unit test is the demo number's (conftest.py) unless a test serves another.
Outside a turn there is no channel, and since CHAT-TASK-015 all three customer
stores refuse rather than borrow the industry demo channel's.
"""
import dataclasses
import fnmatch
import json
import time
from unittest.mock import patch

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
    WebLast,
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

    def set(self, key, value, ex=None, xx=False):
        """As Redis answers: True when written, None when `xx` found no key to write over."""
        self._check()
        if xx and key not in self.values:
            return None
        self.values[key] = value
        self.expiries[key] = ex
        return True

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


# --- outside a turn: no channel, so nothing is filed (CHAT-TASK-015) -----------


def test_outside_a_turn_there_is_no_filing_channel_and_the_demo_one_is_not_looked_for():
    with resolve.serving(None), patch.object(resolve, "read_demo_channel") as read:
        with pytest.raises(resolve.ChannelUnavailable, match="not in a turn on any channel"):
            resolve.filing_channel()

    read.assert_not_called()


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
def test_outside_a_turn_the_user_store_raises(store, fake, call):
    with resolve.serving(None):
        with pytest.raises(resolve.ChannelUnavailable):
            call(store)

    assert fake.values == {}
    assert store._memory == {}


def test_outside_a_turn_the_session_store_raises():
    store = SessionStore(daily_msg_limit=1)
    with resolve.serving(None):
        with pytest.raises(resolve.ChannelUnavailable):
            store.check_and_increment_daily_count("60111222333")
        with pytest.raises(resolve.ChannelUnavailable):
            store.is_duplicate_message("wamid.demo.1")

    assert store._daily_counts == {}
    assert store._seen_message_ids == {}


def test_outside_a_turn_the_doc_store_raises():
    menu = Document(data=b"%PDF-menu", filename="menu.pdf", marker="[document] menu.pdf")
    with resolve.serving(None):
        for call in (
            lambda: doc_store.remember("60111222333", menu),
            lambda: doc_store.get("60111222333"),
            lambda: doc_store.forget("60111222333"),
        ):
            with pytest.raises(resolve.ChannelUnavailable):
                call()

    assert doc_store._documents == {}


# --- a web chat visitor (CHAT-TASK-164) ------------------------------------------
#
# DESIGN_WEB_CHAT.md D-6, D-7: filed as `web-` and 40 hexadecimal digits, with
# no phone number, for 24 hours from the last write.

VISITOR = "web-" + "0123456789abcdef" * 2 + "01234567"
DAY = 24 * 60 * 60


def test_a_web_visitors_id_is_their_identity_as_it_is():
    assert us.identity(VISITOR) == VISITOR


@pytest.mark.parametrize(
    "near_miss",
    [
        VISITOR.upper(),
        VISITOR[:-1],
        VISITOR + "0",
        " " + VISITOR,
        VISITOR + "\n",
        "web-" + "g" * 40,
        "web_" + VISITOR[4:],
    ],
    ids=["upper case", "one digit short", "one digit long", "leading space", "trailing newline", "not hex", "underscore"],
)
def test_only_the_whole_form_is_a_web_visitors_id(near_miss):
    assert us.is_web_visitor(VISITOR)
    assert not us.is_web_visitor(near_miss)


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_a_web_visitors_record_is_filed_under_the_whole_id_with_no_phone_number(backend):
    store = _two_stores()[backend]
    profile = store.get_or_create(VISITOR)
    assert (profile.key_id, profile.phone, profile.user_id) == (VISITOR, None, None)
    store.save(profile)

    fetched = store.get(VISITOR)
    assert (fetched.key_id, fetched.phone, fetched.user_id) == (VISITOR, None, None)
    keys = store._client.values if backend == "redis" else store._memory
    assert list(keys) == [_key(VISITOR)]


def test_a_web_visitors_record_lives_24_hours_in_redis_and_every_write_starts_them_again(fake):
    # A store whose own lifetime is another: the visitor's is 24 hours anyway.
    store = UserStore("redis://stand-in", ttl_seconds=600, client_factory=lambda url: fake)
    profile = store.get_or_create(VISITOR)
    store.save(profile)
    assert fake.expiries[_key(VISITOR)] == DAY

    fake.expiries[_key(VISITOR)] = 30
    store.save(profile)
    assert fake.expiries[_key(VISITOR)] == DAY


def test_a_whatsapp_customers_record_still_lives_seven_days_beside_a_visitors(store, fake):
    store.save(store.get_or_create(VISITOR))
    store.save(store.get_or_create("+60111222333"))

    assert fake.expiries[_key("60111222333")] == 7 * DAY
    assert fake.expiries[_key(VISITOR)] == DAY
    assert store.get("+60111222333").phone == "60111222333"


@pytest.mark.parametrize("url", ["", "redis://gone:6379/0"], ids=["no redis", "redis down"])
def test_a_web_visitors_record_lives_24_hours_in_memory_too(url):
    def explode(url):
        raise ConnectionError("no route to host")

    store = UserStore(url, ttl_seconds=30 * DAY, client_factory=explode)
    store.save(store.get_or_create(VISITOR))
    store.save(store.get_or_create("+60111222333"))

    with patch.object(us.time, "time", return_value=time.time() + DAY - 60):
        assert store.get(VISITOR) is not None
    with patch.object(us.time, "time", return_value=time.time() + DAY + 1):
        assert store.get(VISITOR) is None
        assert store.get("+60111222333") is not None


# --- written only while it is there (DESIGN_WEB_CHAT.md section 13, rule 5) -------


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_only_if_present_writes_over_a_record_that_is_there(backend):
    store = _two_stores()[backend]
    profile = store.get_or_create(VISITOR)
    store.save(profile)

    profile.language = "ms"
    assert store.save(profile, only_if_present=True) is True
    assert store.get(VISITOR).language == "ms"


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_only_if_present_does_not_write_a_deleted_record_back(backend):
    store = _two_stores()[backend]
    profile = store.get_or_create(VISITOR)
    store.save(profile)
    store.delete(VISITOR)

    profile.add_message("assistant", "the answer that came back after the end")
    assert store.save(profile, only_if_present=True) is False
    assert store.get(VISITOR) is None
    assert store._memory == {}


def test_only_if_present_writes_over_in_one_step_and_keeps_the_24_hours(store, fake):
    profile = store.get_or_create(VISITOR)
    store.save(profile)
    with patch.object(fake, "set", wraps=fake.set) as written:
        store.save(profile, only_if_present=True)

    written.assert_called_once()
    assert written.call_args.kwargs == {"ex": DAY, "xx": True}


def test_only_if_present_while_redis_is_down_does_not_put_the_record_in_memory(store, fake):
    profile = store.get_or_create(VISITOR)
    store.save(profile)
    fake.fail = True

    assert store.save(profile, only_if_present=True) is False
    assert store._memory == {}
    fake.fail = False
    with patch.object(us.time, "time", return_value=time.time() + RETRY_AFTER_SECONDS + 1):
        assert store.get(VISITOR) is not None


def test_a_plain_save_still_writes_a_record_that_is_not_there(store, fake):
    profile = store.get_or_create(VISITOR)
    with patch.object(fake, "set", wraps=fake.set) as written:
        assert store.save(profile) is True

    assert written.call_args.kwargs == {"ex": DAY}


# --- what delete() answers (CHAT-TASK-164) ---------------------------------------


def test_a_delete_that_reaches_redis_says_so(store):
    store.save(store.get_or_create(VISITOR))
    assert store.delete(VISITOR) is True
    # And one of a record not there is gone too.
    assert store.delete(VISITOR) is True


def test_a_delete_that_does_not_reach_redis_says_so_and_still_forgets_memory(store, fake):
    fake.fail = True
    store.save(store.get_or_create(VISITOR))
    assert _key(VISITOR) in store._memory

    assert store.delete(VISITOR) is False
    assert store._memory == {}
    # Still skipped: not reached either.
    fake.fail = False
    assert store.delete(VISITOR) is False


def test_without_redis_a_delete_from_memory_is_the_whole_truth():
    memory_only = UserStore("")
    memory_only.save(memory_only.get_or_create(VISITOR))
    assert memory_only.delete(VISITOR) is True
    assert memory_only.get(VISITOR) is None


# --- the web chat's last answer, on the record (DESIGN_WEB_CHAT.md section 13, rule 3)


def test_web_last_is_the_last_field_and_none_unless_given():
    names = [field.name for field in dataclasses.fields(us.UserProfile)]

    assert names[-1] == "web_last"
    assert us.UserProfile(key_id=VISITOR).web_last is None


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_web_last_is_saved_and_read_back(backend):
    store = _two_stores()[backend]
    profile = store.get_or_create(VISITOR)
    profile.web_last = WebLast(message_id="5b0c0b6e-0d0a-4d8e-9a43-2f3c7f0f6a11", reply="Please tap WhatsApp.", person=True)
    store.save(profile)

    assert store.get(VISITOR).web_last == WebLast(
        message_id="5b0c0b6e-0d0a-4d8e-9a43-2f3c7f0f6a11", reply="Please tap WhatsApp.", person=True
    )


def test_a_record_written_before_web_last_existed_still_loads(store, fake):
    fake.values[_key("60111222333")] = json.dumps(
        {"key_id": "60111222333", "phone": "60111222333", "display_name": "Tan", "history": []}
    )

    fetched = store.get("+60111222333")
    assert fetched.display_name == "Tan"
    assert fetched.web_last is None


@pytest.mark.parametrize(
    "written",
    [None, "an answer", {"reply": "no id"}, {"message_id": 7, "reply": "x"}, {"message_id": "m1"}],
    ids=["null", "a string", "no message id", "a number for an id", "no reply"],
)
def test_a_web_last_that_cannot_be_read_costs_the_field_not_the_record(store, fake, written):
    fake.values[_key(VISITOR)] = json.dumps({"key_id": VISITOR, "language": "en", "web_last": written})

    fetched = store.get(VISITOR)
    assert fetched.language == "en"
    assert fetched.web_last is None


def test_a_web_last_person_flag_is_true_only_when_written_true(store, fake):
    fake.values[_key(VISITOR)] = json.dumps(
        {"key_id": VISITOR, "web_last": {"message_id": "m1", "reply": "r", "person": "yes"}}
    )

    assert store.get(VISITOR).web_last == WebLast(message_id="m1", reply="r", person=False)


# --- the card a last answer made, and whether one was held back (DESIGN_INTEGRATION.md 15.17, CHAT-TASK-216)

CARD_ID = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"


@pytest.mark.parametrize("backend", ["redis", "memory"])
@pytest.mark.parametrize(("action", "held"), [(CARD_ID, False), (None, True)], ids=["a card", "held back"])
def test_a_last_answers_card_and_held_are_saved_and_read_back(backend, action, held):
    store = _two_stores()[backend]
    profile = store.get_or_create(VISITOR)
    profile.web_last = WebLast(message_id="m1", reply="Please check below.", action=action, held=held)
    store.save(profile)

    assert store.get(VISITOR).web_last == WebLast(
        message_id="m1", reply="Please check below.", person=False, action=action, held=held
    )


def test_a_last_answer_written_without_the_two_is_no_card_and_not_held(store, fake):
    fake.values[_key(VISITOR)] = json.dumps(
        {"key_id": VISITOR, "web_last": {"message_id": "m1", "reply": "r", "person": True}}
    )

    last = store.get(VISITOR).web_last
    assert last == WebLast(message_id="m1", reply="r", person=True)
    assert (last.action, last.held) == (None, False)


@pytest.mark.parametrize(
    ("action", "held"), [(7, "yes"), ("", 1), ({"id": CARD_ID}, None), ([CARD_ID], "true")],
)
def test_a_last_answers_card_or_held_in_another_form_is_none_and_the_answer_kept(store, fake, action, held):
    fake.values[_key(VISITOR)] = json.dumps(
        {"key_id": VISITOR, "web_last": {"message_id": "m1", "reply": "r", "action": action, "held": held}}
    )

    assert store.get(VISITOR).web_last == WebLast(message_id="m1", reply="r")


def test_a_record_with_the_two_is_read_by_a_build_that_knows_only_the_three():
    """What an older build keeps of a last answer: its three fields, the two after them dropped."""
    written = dataclasses.asdict(WebLast(message_id="m1", reply="r", person=True, action=CARD_ID, held=True))
    older = {name: written[name] for name in ("message_id", "reply", "person")}

    assert set(written) - set(older) == {"action", "held"}
    assert us._web_last(older) == WebLast(message_id="m1", reply="r", person=True)


# --- the conversation the model last failed in (DESIGN_AI_INTERFACE.md 4.3, CHAT-TASK-177)


def test_ai_failed_in_is_none_unless_given_and_before_web_last():
    names = [field.name for field in dataclasses.fields(us.UserProfile)]

    assert names[-2:] == ["ai_failed_in", "web_last"]
    assert us.UserProfile(key_id="60111222333").ai_failed_in is None


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_ai_failed_in_is_saved_and_read_back(backend):
    store = _two_stores()[backend]
    profile = store.get_or_create("60111222333")
    profile.ai_failed_in = "conversation-177"
    store.save(profile)

    assert store.get("60111222333").ai_failed_in == "conversation-177"


def test_a_record_written_before_ai_failed_in_existed_still_loads(store, fake):
    fake.values[_key("60111222333")] = json.dumps(
        {"key_id": "60111222333", "phone": "60111222333", "conversation_id": "c-1", "history": []}
    )

    fetched = store.get("+60111222333")
    assert fetched.conversation_id == "c-1"
    assert fetched.ai_failed_in is None


# --- the member a web chat conversation belongs to (DESIGN_INTEGRATION.md 15.12, CHAT-TASK-193)


MEMBER = "member-0b6a3f7e-2c1d-4e5f-fake"


def test_web_member_is_none_unless_given_and_before_ai_failed_in():
    names = [field.name for field in dataclasses.fields(us.UserProfile)]

    assert names[-3:] == ["web_member", "ai_failed_in", "web_last"]
    assert us.UserProfile(key_id=VISITOR).web_member is None


@pytest.mark.parametrize("backend", ["redis", "memory"])
def test_web_member_is_saved_and_read_back(backend):
    store = _two_stores()[backend]
    store.save(us.UserProfile(key_id=VISITOR, language="en", web_member=MEMBER))

    assert store.get(VISITOR).web_member == MEMBER


def test_a_record_written_before_web_member_existed_is_anonymous(store, fake):
    fake.values[_key(VISITOR)] = json.dumps({"key_id": VISITOR, "language": "en", "history": []})

    fetched = store.get(VISITOR)
    assert fetched.language == "en"
    assert fetched.web_member is None


@pytest.mark.parametrize(
    "written",
    [42, True, "", "has space", "x" * 129, "café", ["member"], {"sub": MEMBER}],
    ids=["a number", "a bool", "empty", "a space", "129 characters", "not ascii", "a list", "an object"],
)
def test_a_web_member_that_cannot_be_read_costs_the_whole_record(store, fake, caplog, written):
    caplog.set_level("DEBUG")
    fake.values[_key(VISITOR)] = json.dumps({"key_id": VISITOR, "language": "en", "web_member": written})

    assert store.get(VISITOR) is None
    assert store.everyone() == []
    if isinstance(written, str) and written:
        assert written not in caplog.text


@pytest.mark.parametrize("written", ["!", "~" * 128, MEMBER], ids=["one", "128", "a member"])
def test_a_web_member_of_1_to_128_visible_characters_is_read(store, fake, written):
    fake.values[_key(VISITOR)] = json.dumps({"key_id": VISITOR, "web_member": written})

    assert store.get(VISITOR).web_member == written


def test_web_member_is_not_in_the_repr():
    profile = us.UserProfile(key_id=VISITOR, web_member=MEMBER)

    assert MEMBER not in repr(profile)
    assert MEMBER not in str(profile)
