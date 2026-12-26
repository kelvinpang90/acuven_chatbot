"""A channel found by its phone_number_id (CHAT-TASK-012): `app.tenancy.resolve`.

The object, the cache and the refusals that need no database are unit tests;
a database that cannot be built or reached is `database_check`, which runs the
real read in the unit job. Reading, decrypting and caching against the
migrated database are marked integration, the channel written by the demo seed
with test_seed_demo.py's settings and constants.

The channel is compared field by field, never as a whole: later tasks add
fields at its end.
"""
import base64
import dataclasses
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymysql
import pytest

from app.config import settings
from app.tenancy import db, resolve, seed_demo, vault
from tests.test_migrations import at_head, raw
from tests.test_seed_demo import (
    ACTOR,
    APP_ID,
    APP_NAME,
    APP_SECRET,
    DAILY_LIMIT,
    NUMBER,
    PNID,
    TOKEN,
    VERIFY_TOKEN,
    WABA_ID,
    _configured,
)

OTHER_PNID = "3000000009"
# Two customers a listed channel answers (CHAT-TASK-018).
LISTED_NUMBER = "60123450001"
OTHER_LISTED_NUMBER = "6591234567"
# A colleague's number that sends management commands (CHAT-TASK-019).
ADMIN_NUMBER = "60100000099"
# Not the key the seed encrypted with.
WRONG_KEY = base64.b64encode(bytes([6]) * 32).decode()
# A web chat channel's (CHAT-TASK-164).
SITE_KEY = "ws_0123456789abcdef01234567"
OTHER_SITE_KEY = "ws_fedcba9876543210fedcba98"
ORIGIN = "https://www.example.com"
OTHER_ORIGIN = "https://shop.example.com"
CONTACT_NUMBER = "60123456789"
PRIVACY_URL = "https://www.example.com/privacy"


def _channel(**overrides) -> resolve.ResolvedChannel:
    values = {
        "id": 7,
        "phone_number_id": PNID,
        "status": "active",
        "tenant_id": 3,
        "tenant_slug": "acme",
        "tenant_status": "active",
        "app_id": APP_ID,
        "business_token": TOKEN,
        "app_secret": APP_SECRET,
    }
    return resolve.ResolvedChannel(**{**values, **overrides})


def _web_channel(**overrides) -> resolve.ResolvedChannel:
    values = {
        "id": 9,
        "phone_number_id": "",
        "status": "active",
        "tenant_id": 3,
        "tenant_slug": "acme",
        "tenant_status": "active",
        "app_id": "",
        "business_token": "",
        "app_secret": "",
        "kind": "webchat",
        "site_key": SITE_KEY,
        "allowed_origins": (ORIGIN,),
        "contact_number": CONTACT_NUMBER,
        "privacy_url": PRIVACY_URL,
        "site_daily_limit": 1000,
    }
    return resolve.ResolvedChannel(**{**values, **overrides})


def _shown(error: BaseException) -> str:
    """Everything a log line or a traceback would print of `error` and its causes."""
    parts = []
    while error is not None:
        parts += [type(error).__name__, str(error), repr(error)]
        error = error.__cause__ or error.__context__
    return " ".join(parts)


# --- the object


def test_the_channel_does_not_show_its_credentials():
    channel = _channel()

    for shown in (repr(channel), str(channel), f"{channel}", f"{channel!r}"):
        assert TOKEN not in shown
        assert APP_SECRET not in shown
        assert PNID in shown


def test_the_channel_cannot_be_changed():
    channel = _channel()

    with pytest.raises(dataclasses.FrozenInstanceError):
        channel.business_token = "demo-other-token"


def test_a_channel_built_without_a_reply_scope_has_none_and_no_numbers():
    channel = _channel()

    assert channel.reply_scope is None
    assert channel.reply_numbers == ()


def test_the_channel_does_not_show_its_reply_numbers():
    """CHAT-TASK-018: a customer's number is personal data, and a channel is printed into logs."""
    channel = _channel(reply_scope="listed", reply_numbers=(LISTED_NUMBER, OTHER_LISTED_NUMBER))

    for shown in (repr(channel), str(channel), f"{channel}", f"{channel!r}"):
        assert LISTED_NUMBER not in shown
        assert OTHER_LISTED_NUMBER not in shown
        assert "listed" in shown


def test_the_reply_fields_come_after_the_daily_limit():
    names = [field.name for field in dataclasses.fields(resolve.ResolvedChannel)]

    start = names.index("daily_limit") + 1
    assert names[start:start + 2] == ["reply_scope", "reply_numbers"]


def test_coexistence_comes_after_the_reply_fields_and_is_false_unless_given():
    """CHAT-TASK-023: only a coexistence channel's sync is written down."""
    names = [field.name for field in dataclasses.fields(resolve.ResolvedChannel)]

    assert names[names.index("reply_numbers") + 1] == "coexistence"
    assert _channel().coexistence is False
    assert _channel(coexistence=True).coexistence is True


def test_the_admin_numbers_come_last_are_none_unless_given_and_are_not_shown():
    """CHAT-TASK-019: a colleague's number is personal data too."""
    names = [field.name for field in dataclasses.fields(resolve.ResolvedChannel)]
    assert names[names.index("coexistence") + 1] == "admin_numbers"
    assert _channel().admin_numbers == ()

    channel = _channel(admin_numbers=(ADMIN_NUMBER,))

    assert channel.admin_numbers == (ADMIN_NUMBER,)
    for shown in (repr(channel), str(channel), f"{channel}", f"{channel!r}"):
        assert ADMIN_NUMBER not in shown


def test_assignment_enabled_comes_after_the_admin_numbers_and_is_false_unless_given():
    """CHAT-TASK-062: a channel built without it does not assign."""
    names = [field.name for field in dataclasses.fields(resolve.ResolvedChannel)]

    assert names[names.index("admin_numbers") + 1] == "assignment_enabled"
    assert _channel().assignment_enabled is False
    assert _channel(assignment_enabled=True).assignment_enabled is True


def test_a_channel_built_without_a_bot_selection_has_no_bot():
    assert (_channel().bot_selection, _channel().bot_key) == (None, None)


def test_crm_linked_comes_after_assignment_enabled_and_is_false_unless_given():
    """CHAT-TASK-098: a channel built without it is not linked to the CRM."""
    names = [field.name for field in dataclasses.fields(resolve.ResolvedChannel)]

    assert names[names.index("assignment_enabled") + 1] == "crm_linked"
    assert _channel().crm_linked is False
    assert _channel(crm_linked=True).crm_linked is True


def test_the_fields_come_first_in_this_order_and_later_ones_go_after():
    assert [field.name for field in dataclasses.fields(resolve.ResolvedChannel)][:9] == [
        "id",
        "phone_number_id",
        "status",
        "tenant_id",
        "tenant_slug",
        "tenant_status",
        "app_id",
        "business_token",
        "app_secret",
    ]


def test_the_web_chat_fields_come_after_the_bot_and_a_channel_built_without_them_is_whatsapps():
    """CHAT-TASK-164: kind first, then a web chat channel's own five."""
    names = [field.name for field in dataclasses.fields(resolve.ResolvedChannel)]

    start = names.index("bot_key") + 1
    assert names[start:] == ["kind", "site_key", "allowed_origins", "contact_number", "privacy_url", "site_daily_limit"]
    channel = _channel()
    assert channel.kind == "whatsapp"
    assert (channel.site_key, channel.allowed_origins, channel.contact_number) == (None, (), None)
    assert (channel.privacy_url, channel.site_daily_limit) == (None, None)


def test_a_web_chat_channel_does_not_show_its_contact_number():
    channel = _web_channel()

    for shown in (repr(channel), str(channel), f"{channel}", f"{channel!r}"):
        assert CONTACT_NUMBER not in shown
        assert SITE_KEY in shown


# --- the cache, without a database


@pytest.fixture
def clock():
    clock = SimpleNamespace(now=1000.0)
    with patch.object(resolve, "time", SimpleNamespace(monotonic=lambda: clock.now)):
        yield clock


def test_a_channel_is_read_again_after_five_seconds(clock):
    with patch.object(resolve, "read_channel", Mock(return_value=_channel())) as read:
        assert resolve.find_channel(PNID).business_token == TOKEN
        clock.now += resolve.CACHE_SECONDS - 0.1
        resolve.find_channel(PNID)
        assert read.call_count == 1
        clock.now += 0.1
        resolve.find_channel(PNID)
        assert read.call_count == 2

    read.assert_called_with(PNID)


def test_no_such_number_is_remembered_too(clock):
    with patch.object(resolve, "read_channel", Mock(return_value=None)) as read:
        assert resolve.find_channel(OTHER_PNID) is None
        assert resolve.find_channel(OTHER_PNID) is None
        assert read.call_count == 1
        clock.now += resolve.CACHE_SECONDS
        assert resolve.find_channel(OTHER_PNID) is None
        assert read.call_count == 2


def test_each_number_is_remembered_on_its_own(clock):
    with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: _channel(phone_number_id=number))) as read:
        assert resolve.find_channel(PNID).phone_number_id == PNID
        assert resolve.find_channel(OTHER_PNID).phone_number_id == OTHER_PNID
        assert read.call_count == 2


def test_clearing_the_cache_reads_again(clock):
    with patch.object(resolve, "read_channel", Mock(return_value=_channel())) as read:
        resolve.find_channel(PNID)
        resolve.clear_cache()
        resolve.find_channel(PNID)

    assert read.call_count == 2


def test_a_failed_read_is_raised_and_not_remembered(clock):
    failing = Mock(side_effect=resolve.ChannelUnavailable("cannot read"))
    with patch.object(resolve, "read_channel", failing):
        with pytest.raises(resolve.ChannelUnavailable):
            resolve.find_channel(PNID)

    assert resolve._cache == {}
    with patch.object(resolve, "read_channel", Mock(return_value=_channel())):
        assert resolve.find_channel(PNID).id == 7


def test_an_empty_number_is_no_channel_and_reads_nothing():
    with patch.object(resolve, "read_channel") as read:
        assert resolve.find_channel("") is None

    read.assert_not_called()


def test_writing_an_answer_drops_the_expired_ones(clock):
    with patch.object(resolve, "read_channel", Mock(return_value=None)):
        resolve.find_channel(PNID)
        clock.now += resolve.CACHE_SECONDS
        resolve.find_channel(OTHER_PNID)

    assert list(resolve._cache) == [OTHER_PNID]


# --- the verify tokens and the turn's channel (CHAT-TASK-013), without a database


def test_the_verify_tokens_are_read_again_after_five_seconds(clock):
    with patch.object(resolve, "read_verify_tokens", Mock(return_value=("demo-verify",))) as read:
        assert resolve.verify_tokens() == ("demo-verify",)
        clock.now += resolve.CACHE_SECONDS - 0.1
        resolve.verify_tokens()
        assert read.call_count == 1
        clock.now += 0.1
        resolve.verify_tokens()
        assert read.call_count == 2


def test_clearing_the_cache_forgets_the_verify_tokens(clock):
    with patch.object(resolve, "read_verify_tokens", Mock(return_value=("demo-verify",))) as read:
        resolve.verify_tokens()
        resolve.clear_cache()
        resolve.verify_tokens()

    assert read.call_count == 2


def test_verify_tokens_that_cannot_be_read_are_raised_and_not_remembered(clock):
    with patch.object(resolve, "read_verify_tokens", Mock(side_effect=resolve.ChannelUnavailable("cannot read"))):
        with pytest.raises(resolve.ChannelUnavailable):
            resolve.verify_tokens()

    with patch.object(resolve, "read_verify_tokens", Mock(return_value=("demo-verify",))):
        assert resolve.verify_tokens() == ("demo-verify",)


def test_the_turn_channel_is_the_one_served_and_none_again_after():
    with resolve.serving(None):
        assert resolve.turn_channel() is None
        with resolve.serving(_channel()) as served:
            assert resolve.turn_channel() is served
        assert resolve.turn_channel() is None


# --- a channel by its id (CHAT-TASK-064), without a database


def test_a_channel_by_its_id_is_its_number_read_then_found(clock):
    with patch.object(resolve, "read_channel_number", Mock(return_value=PNID)) as number, \
            patch.object(resolve, "read_channel", Mock(return_value=_channel())) as read:
        assert resolve.channel_by_id(7).business_token == TOKEN
        assert resolve.channel_by_id(7).id == 7

    number.assert_called_with(7)
    assert number.call_count == 2
    # The credentials are opened once, by `find_channel`, and its cache answers the second.
    read.assert_called_once_with(PNID)


def test_no_channel_with_the_id_is_none_and_nothing_is_found():
    with patch.object(resolve, "read_channel_number", Mock(return_value=None)), \
            patch.object(resolve, "read_channel") as read:
        assert resolve.channel_by_id(7) is None

    read.assert_not_called()


def test_a_number_found_on_another_channel_is_none(clock):
    with patch.object(resolve, "read_channel_number", Mock(return_value=PNID)), \
            patch.object(resolve, "read_channel", Mock(return_value=_channel(id=8))):
        assert resolve.channel_by_id(7) is None


def test_a_channel_by_its_id_that_cannot_be_read_is_raised():
    failing = Mock(side_effect=resolve.ChannelUnavailable("cannot read"))
    with patch.object(resolve, "read_channel_number", failing):
        with pytest.raises(resolve.ChannelUnavailable):
            resolve.channel_by_id(7)


@pytest.mark.database_check
def test_no_database_url_is_unavailable_for_a_channel_by_its_id():
    with patch.object(settings, "mysql_url", ""):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.channel_by_id(7)

    assert isinstance(refused.value.__cause__, db.InstanceError)


# --- a web chat channel by its site_key (CHAT-TASK-164), without a database


def test_a_web_chat_channel_is_read_again_after_five_seconds(clock):
    with patch.object(resolve, "read_web_channel", Mock(return_value=_web_channel())) as read:
        assert resolve.find_web_channel(SITE_KEY).id == 9
        clock.now += resolve.CACHE_SECONDS - 0.1
        resolve.find_web_channel(SITE_KEY)
        assert read.call_count == 1
        clock.now += 0.1
        resolve.find_web_channel(SITE_KEY)
        assert read.call_count == 2

    read.assert_called_with(SITE_KEY)


def test_no_such_site_key_is_remembered_too(clock):
    with patch.object(resolve, "read_web_channel", Mock(return_value=None)) as read:
        assert resolve.find_web_channel(OTHER_SITE_KEY) is None
        assert resolve.find_web_channel(OTHER_SITE_KEY) is None
        assert read.call_count == 1
        clock.now += resolve.CACHE_SECONDS
        assert resolve.find_web_channel(OTHER_SITE_KEY) is None
        assert read.call_count == 2


def test_a_web_chat_channel_is_cached_apart_from_the_numbers(clock):
    with patch.object(resolve, "read_web_channel", Mock(return_value=_web_channel())), \
            patch.object(resolve, "read_channel", Mock(return_value=_channel())):
        resolve.find_web_channel(SITE_KEY)
        resolve.find_channel(PNID)

    assert list(resolve._web_cache) == [SITE_KEY]
    assert list(resolve._cache) == [PNID]


def test_clearing_the_cache_forgets_the_web_chat_channels(clock):
    with patch.object(resolve, "read_web_channel", Mock(return_value=_web_channel())) as read:
        resolve.find_web_channel(SITE_KEY)
        resolve.clear_cache()
        resolve.find_web_channel(SITE_KEY)

    assert read.call_count == 2
    assert list(resolve._web_cache) == [SITE_KEY]


def test_a_web_chat_channel_that_cannot_be_read_is_raised_and_not_remembered(clock):
    with patch.object(resolve, "read_web_channel", Mock(side_effect=resolve.ChannelUnavailable("cannot read"))):
        with pytest.raises(resolve.ChannelUnavailable):
            resolve.find_web_channel(SITE_KEY)

    assert resolve._web_cache == {}
    with patch.object(resolve, "read_web_channel", Mock(return_value=_web_channel())):
        assert resolve.find_web_channel(SITE_KEY).id == 9


def test_writing_a_web_chat_answer_drops_the_expired_ones(clock):
    with patch.object(resolve, "read_web_channel", Mock(return_value=None)):
        resolve.find_web_channel(SITE_KEY)
        clock.now += resolve.CACHE_SECONDS
        resolve.find_web_channel(OTHER_SITE_KEY)

    assert list(resolve._web_cache) == [OTHER_SITE_KEY]


@pytest.mark.parametrize(
    "site_key",
    [
        "",
        None,
        42,
        "ws_",
        "ws_0123456789abcdef0123456",
        "ws_0123456789abcdef012345678",
        "ws_0123456789ABCDEF01234567",
        "WS_0123456789abcdef01234567",
        " ws_0123456789abcdef01234567",
        "ws_0123456789abcdef01234567\n",
        "ws_0123456789abcdef0123456g",
        "' OR 1=1 --",
    ],
    ids=[
        "empty", "none", "a number", "prefix only", "one digit short", "one digit long", "upper case",
        "upper case prefix", "leading space", "trailing newline", "not hexadecimal", "sql",
    ],
)
def test_a_site_key_in_another_form_is_no_channel_and_reads_nothing(site_key):
    with patch.object(resolve, "read_web_channel") as read:
        assert resolve.find_web_channel(site_key) is None

    read.assert_not_called()
    assert resolve._web_cache == {}


@pytest.mark.database_check
def test_no_database_url_is_unavailable_for_a_web_chat_channel_and_not_remembered():
    with patch.object(settings, "mysql_url", ""):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.find_web_channel(SITE_KEY)
        # A site_key in another form never reaches the database that is not there.
        assert resolve.find_web_channel("ws_not-a-site-key") is None

    assert isinstance(refused.value.__cause__, db.InstanceError)
    assert resolve._web_cache == {}


@pytest.mark.database_check
def test_a_database_that_cannot_be_reached_is_unavailable_for_a_web_chat_channel_and_its_url_is_not_shown():
    url = "mysql://app:pw-not-real@127.0.0.1:1/chatbot"
    with patch.object(settings, "mysql_url", url):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.find_web_channel(SITE_KEY)

    assert refused.value.__cause__ is not None
    assert url not in str(refused.value)
    assert "pw-not-real" not in str(refused.value)
    assert resolve._web_cache == {}


# --- the industry demo channel (CHAT-TASK-014), without a database


def test_a_channel_built_without_a_daily_limit_has_none():
    assert _channel().daily_limit is None
    assert _channel(daily_limit=40).daily_limit == 40


def test_the_industry_demo_channel_is_read_again_after_five_seconds(clock):
    with patch.object(resolve, "read_demo_channel", Mock(return_value=_channel())) as read:
        assert resolve.demo_channel().id == 7
        clock.now += resolve.CACHE_SECONDS - 0.1
        resolve.demo_channel()
        assert read.call_count == 1
        clock.now += 0.1
        resolve.demo_channel()
        assert read.call_count == 2


@pytest.mark.parametrize(
    "refusal",
    ["the tenant 'industry-demo' has no active WhatsApp channel", "cannot read the industry demo channel"],
    ids=["none or more than one", "cannot be read"],
)
def test_no_industry_demo_channel_is_raised_and_not_remembered(clock, refusal):
    with patch.object(resolve, "read_demo_channel", Mock(side_effect=resolve.ChannelUnavailable(refusal))) as read:
        for _ in range(2):
            with pytest.raises(resolve.ChannelUnavailable):
                resolve.demo_channel()
    assert read.call_count == 2

    with patch.object(resolve, "read_demo_channel", Mock(return_value=_channel())):
        assert resolve.demo_channel().id == 7


def test_clearing_the_cache_forgets_the_industry_demo_channel(clock):
    with patch.object(resolve, "read_demo_channel", Mock(return_value=_channel())) as read:
        resolve.demo_channel()
        resolve.clear_cache()
        resolve.demo_channel()

    assert read.call_count == 2


# --- a database that cannot be read (the real read, in the unit job)


@pytest.mark.database_check
def test_no_database_url_is_unavailable_not_no_channel():
    with patch.object(settings, "mysql_url", ""):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.find_channel(PNID)

    assert isinstance(refused.value.__cause__, db.InstanceError)
    assert resolve._cache == {}


@pytest.mark.database_check
def test_a_database_that_cannot_be_reached_is_unavailable_and_its_url_is_not_shown():
    url = "mysql://app:pw-not-real@127.0.0.1:1/chatbot"
    with patch.object(settings, "mysql_url", url):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.find_channel(PNID)

    assert refused.value.__cause__ is not None
    assert url not in str(refused.value)
    assert "pw-not-real" not in str(refused.value)
    assert resolve._cache == {}


# --- against the migrated database


@pytest.fixture
def seeded(mysql_url, monkeypatch):
    """The demo instance's database with the demo seed run in it; settings.mysql_url names it."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    engine = db.engine_from_url(mysql_url, feature="the resolve tests")
    try:
        with _configured(), patch.object(settings, "mysql_url", mysql_url):
            with engine.begin() as connection:
                seed_demo.seed(
                    connection,
                    actor=ACTOR,
                    app_id=APP_ID,
                    app_name=APP_NAME,
                    waba_id=WABA_ID,
                    display_number=NUMBER,
                )
            yield mysql_url
    finally:
        engine.dispose()


def _row(url, sql, params=()) -> dict:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone()
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


@pytest.mark.integration
def test_the_seeded_channel_is_read_with_its_credentials_opened(seeded, caplog):
    caplog.set_level(logging.DEBUG)
    row = _row(seeded, "SELECT id, tenant_id FROM channel WHERE phone_number_id = %s", (PNID,))

    channel = resolve.find_channel(PNID)

    assert channel.id == row["id"]
    assert channel.phone_number_id == PNID
    assert channel.status == "active"
    assert channel.tenant_id == row["tenant_id"]
    assert channel.tenant_slug == seed_demo.SLUG
    assert channel.tenant_status == "active"
    assert channel.app_id == APP_ID
    assert channel.business_token == TOKEN
    assert channel.app_secret == APP_SECRET
    for credential in (TOKEN, APP_SECRET):
        assert credential not in repr(channel)
        assert credential not in caplog.text


@pytest.mark.integration
def test_a_number_no_channel_has_is_none(seeded):
    assert resolve.find_channel(OTHER_PNID) is None


@pytest.mark.integration
def test_the_statuses_are_carried_as_they_are(seeded):
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (PNID,))
    _execute(seeded, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (seed_demo.SLUG,))

    channel = resolve.find_channel(PNID)

    assert channel.status == "disabled"
    assert channel.tenant_status == "suspended"
    assert channel.business_token == TOKEN


@pytest.mark.integration
def test_a_change_is_seen_once_the_cache_has_expired(seeded, clock):
    assert resolve.find_channel(PNID).tenant_status == "active"
    _execute(seeded, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (seed_demo.SLUG,))

    assert resolve.find_channel(PNID).tenant_status == "active"
    clock.now += resolve.CACHE_SECONDS
    assert resolve.find_channel(PNID).tenant_status == "suspended"


@pytest.mark.integration
def test_the_reply_scope_and_numbers_are_read_and_a_change_seen_once_the_cache_has_expired(seeded, clock):
    """CHAT-TASK-018: the demo seed's channel answers everyone; a listed one carries its numbers."""
    channel = resolve.find_channel(PNID)
    assert (channel.reply_scope, channel.reply_numbers) == ("everyone", ())

    _execute(
        seeded,
        "UPDATE channel SET reply_scope = 'listed', reply_numbers = JSON_ARRAY(%s, %s) WHERE phone_number_id = %s",
        (LISTED_NUMBER, OTHER_LISTED_NUMBER, PNID),
    )
    assert resolve.find_channel(PNID).reply_scope == "everyone"
    clock.now += resolve.CACHE_SECONDS

    channel = resolve.find_channel(PNID)
    assert channel.reply_scope == "listed"
    assert channel.reply_numbers == (LISTED_NUMBER, OTHER_LISTED_NUMBER)
    for number in (LISTED_NUMBER, OTHER_LISTED_NUMBER):
        assert number not in repr(channel)


@pytest.mark.integration
def test_the_coexistence_flag_is_read_and_a_change_seen_once_the_cache_has_expired(seeded, clock):
    """CHAT-TASK-023: the demo seed's channel is not in coexistence; one set so is read as true."""
    assert resolve.find_channel(PNID).coexistence is False

    _execute(seeded, "UPDATE channel SET coexistence = 1 WHERE phone_number_id = %s", (PNID,))
    assert resolve.find_channel(PNID).coexistence is False
    clock.now += resolve.CACHE_SECONDS

    assert resolve.find_channel(PNID).coexistence is True


@pytest.mark.integration
def test_the_admin_numbers_are_read_and_not_shown(seeded, clock):
    """CHAT-TASK-019: the demo seed's channel has none; ones set are read as digit strings."""
    assert resolve.find_channel(PNID).admin_numbers == ()

    _execute(
        seeded,
        "UPDATE channel SET admin_numbers = JSON_ARRAY(%s, %s) WHERE phone_number_id = %s",
        (ADMIN_NUMBER, OTHER_LISTED_NUMBER, PNID),
    )
    clock.now += resolve.CACHE_SECONDS

    channel = resolve.find_channel(PNID)
    assert channel.admin_numbers == (ADMIN_NUMBER, OTHER_LISTED_NUMBER)
    assert ADMIN_NUMBER not in repr(channel)


@pytest.mark.integration
def test_assignment_enabled_is_read_both_ways_and_a_change_seen_once_the_cache_has_expired(seeded, clock):
    """CHAT-TASK-062: the demo seed's channel does not assign; one switched on is read as true, and off again."""
    assert resolve.find_channel(PNID).assignment_enabled is False

    _execute(seeded, "UPDATE channel SET assignment_enabled = 1 WHERE phone_number_id = %s", (PNID,))
    assert resolve.find_channel(PNID).assignment_enabled is False
    clock.now += resolve.CACHE_SECONDS
    assert resolve.find_channel(PNID).assignment_enabled is True

    _execute(seeded, "UPDATE channel SET assignment_enabled = 0 WHERE phone_number_id = %s", (PNID,))
    clock.now += resolve.CACHE_SECONDS
    assert resolve.find_channel(PNID).assignment_enabled is False


@pytest.mark.integration
def test_crm_linked_is_read_both_ways_and_a_change_seen_once_the_cache_has_expired(seeded, clock):
    """CHAT-TASK-098: the demo seed's channel is not linked; one linked, with its handover, is read so, and back."""
    # The seed's default is the workbench (CHAT-TASK-152): another one stored is read as it is.
    _execute(seeded, "UPDATE tenant SET default_handover = 'phone_app' WHERE slug = %s", (seed_demo.SLUG,))
    channel = resolve.find_channel(PNID)
    assert (channel.crm_linked, channel.handover) == (False, "phone_app")

    _execute(seeded, "UPDATE channel SET handover = 'workbench', crm_linked = 1 WHERE phone_number_id = %s", (PNID,))
    assert resolve.find_channel(PNID).crm_linked is False
    clock.now += resolve.CACHE_SECONDS
    channel = resolve.find_channel(PNID)
    assert (channel.crm_linked, channel.handover) == (True, "workbench")

    _execute(seeded, "UPDATE channel SET handover = NULL, crm_linked = 0 WHERE phone_number_id = %s", (PNID,))
    clock.now += resolve.CACHE_SECONDS
    channel = resolve.find_channel(PNID)
    assert (channel.crm_linked, channel.handover) == (False, "phone_app")


@pytest.mark.integration
def test_the_bot_of_a_channel_is_read_and_a_change_seen_once_the_cache_has_expired(seeded, clock):
    """The demo seed's channel is the menu's and has no bot; one given a bot carries its key."""
    channel = resolve.find_channel(PNID)
    assert (channel.bot_selection, channel.bot_key) == ("menu", None)

    _execute(
        seeded,
        "UPDATE channel c JOIN bot b ON b.tenant_id = c.tenant_id AND b.bot_key = 'food'"
        " SET c.bot_selection = 'single', c.bot_id = b.id WHERE c.phone_number_id = %s",
        (PNID,),
    )
    clock.now += resolve.CACHE_SECONDS

    channel = resolve.find_channel(PNID)
    assert (channel.bot_selection, channel.bot_key) == ("single", "food")


@pytest.mark.integration
def test_no_such_number_is_remembered_until_the_cache_expires(seeded, clock):
    assert resolve.find_channel(OTHER_PNID) is None
    _execute(seeded, "UPDATE channel SET phone_number_id = %s WHERE phone_number_id = %s", (OTHER_PNID, PNID))

    assert resolve.find_channel(OTHER_PNID) is None
    clock.now += resolve.CACHE_SECONDS
    assert resolve.find_channel(OTHER_PNID).business_token == TOKEN


@pytest.mark.integration
@pytest.mark.parametrize(
    ("key", "cause"),
    [("", vault.KeyConfigError), (WRONG_KEY, vault.CannotDecrypt)],
    ids=["no key", "another key"],
)
def test_credentials_that_cannot_be_opened_are_unavailable_and_not_shown(seeded, caplog, key, cause):
    caplog.set_level(logging.DEBUG)
    with patch.object(settings, "chatbot_secrets_key", key):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.find_channel(PNID)

    assert isinstance(refused.value.__cause__, cause)
    shown = _shown(refused.value) + caplog.text
    for credential in (TOKEN, APP_SECRET, seeded):
        assert credential not in shown
    # Not remembered: with the key back, the channel is there.
    assert resolve.find_channel(PNID).business_token == TOKEN


@pytest.mark.integration
def test_the_seeded_channel_is_found_by_its_id_with_its_credentials_opened(seeded, caplog):
    caplog.set_level(logging.DEBUG)
    row = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))

    channel = resolve.channel_by_id(row["id"])

    assert channel.id == row["id"]
    assert channel.phone_number_id == PNID
    assert channel.business_token == TOKEN
    assert channel.app_secret == APP_SECRET
    assert TOKEN not in caplog.text
    assert resolve.channel_by_id(row["id"] + 1000) is None


@pytest.mark.integration
def test_a_channel_found_by_its_id_carries_its_statuses_as_they_are(seeded):
    row = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE id = %s", (row["id"],))

    assert resolve.channel_by_id(row["id"]).status == "disabled"


@pytest.mark.integration
def test_a_number_cached_as_another_channels_is_none_by_id(seeded, clock):
    row = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))
    _copy_channel(seeded, OTHER_PNID)
    other = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (OTHER_PNID,))
    assert resolve.find_channel(PNID).id == row["id"]
    # The two numbers swapped, within the cache's five seconds.
    _execute(seeded, "UPDATE channel SET phone_number_id = 'swapping' WHERE id = %s", (row["id"],))
    _execute(seeded, "UPDATE channel SET phone_number_id = %s WHERE id = %s", (PNID, other["id"]))
    _execute(seeded, "UPDATE channel SET phone_number_id = %s WHERE id = %s", (OTHER_PNID, row["id"]))

    assert resolve.channel_by_id(other["id"]) is None
    clock.now += resolve.CACHE_SECONDS
    assert resolve.channel_by_id(other["id"]).id == other["id"]


@pytest.mark.integration
def test_every_meta_apps_verify_token_is_read_and_opened(seeded, caplog):
    caplog.set_level(logging.DEBUG)

    assert resolve.verify_tokens() == (VERIFY_TOKEN,)
    assert VERIFY_TOKEN not in caplog.text


@pytest.mark.integration
def test_verify_tokens_that_cannot_be_opened_are_unavailable_and_not_shown(seeded, caplog):
    caplog.set_level(logging.DEBUG)
    with patch.object(settings, "chatbot_secrets_key", WRONG_KEY):
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            resolve.verify_tokens()

    assert isinstance(refused.value.__cause__, vault.CannotDecrypt)
    shown = _shown(refused.value) + caplog.text
    for credential in (VERIFY_TOKEN, seeded):
        assert credential not in shown
    assert resolve.verify_tokens() == (VERIFY_TOKEN,)


# --- the industry demo channel, against the migrated database (CHAT-TASK-014)


def _copy_channel(url: str, phone_number_id: str) -> None:
    """A second channel like the seeded one, of the same tenant and Meta App, on `phone_number_id`."""
    columns = (
        "tenant_id, kind, meta_app_id, waba_id, business_token_enc, coexistence, reply_scope, "
        "reply_numbers, admin_numbers, daily_limit, handover, verification, bot_selection, bot_id, "
        "status, created_at, updated_at"
    )
    _execute(
        url,
        f"INSERT INTO channel (phone_number_id, display_number, {columns})"
        f" SELECT %s, %s, {columns} FROM channel WHERE phone_number_id = %s",
        (phone_number_id, "60100000009", PNID),
    )


@pytest.mark.integration
def test_the_seeded_channel_is_the_industry_demo_channel_with_its_daily_limit(seeded):
    row = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))

    channel = resolve.demo_channel()

    assert channel.id == row["id"]
    assert channel.phone_number_id == PNID
    assert channel.tenant_slug == seed_demo.SLUG
    assert channel.business_token == TOKEN
    assert channel.daily_limit == DAILY_LIMIT
    assert resolve.find_channel(PNID).daily_limit == DAILY_LIMIT


@pytest.mark.integration
def test_a_disabled_industry_demo_channel_is_unavailable(seeded):
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (PNID,))

    with pytest.raises(resolve.ChannelUnavailable):
        resolve.demo_channel()


@pytest.mark.integration
def test_a_suspended_industry_demo_tenant_has_no_channel(seeded):
    _execute(seeded, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (seed_demo.SLUG,))

    with pytest.raises(resolve.ChannelUnavailable):
        resolve.demo_channel()


@pytest.mark.integration
def test_two_industry_demo_channels_are_refused_naming_both(seeded):
    _copy_channel(seeded, OTHER_PNID)

    with pytest.raises(resolve.ChannelUnavailable) as refused:
        resolve.demo_channel()

    assert PNID in str(refused.value)
    assert OTHER_PNID in str(refused.value)
    assert TOKEN not in str(refused.value)

    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (OTHER_PNID,))
    assert resolve.demo_channel().phone_number_id == PNID


# --- web chat channels, against the migrated database (CHAT-TASK-164)


def _add_web_channel(url: str, site_key: str = SITE_KEY, status: str = "active") -> dict:
    """A web chat channel of the seeded tenant answered by its `food` bot; its row as stored."""
    _execute(
        url,
        "INSERT INTO channel (tenant_id, kind, site_key, allowed_origins, contact_number, privacy_url,"
        " site_daily_limit, daily_limit, handover, bot_selection, bot_id, status, created_at, updated_at)"
        " SELECT t.id, 'webchat', %s, JSON_ARRAY(%s, %s), %s, %s, 1000, 100, 'whatsapp_link', 'single', b.id,"
        " %s, NOW(3), NOW(3)"
        " FROM tenant t JOIN bot b ON b.tenant_id = t.id AND b.bot_key = 'food' WHERE t.slug = %s",
        (site_key, ORIGIN, OTHER_ORIGIN, CONTACT_NUMBER, PRIVACY_URL, status, seed_demo.SLUG),
    )
    return _row(
        url,
        "SELECT c.*, t.slug, t.status AS tenant_status, b.bot_key FROM channel c"
        " JOIN tenant t ON t.id = c.tenant_id JOIN bot b ON b.id = c.bot_id WHERE c.site_key = %s",
        (site_key,),
    )


@pytest.mark.integration
def test_a_web_chat_channel_is_read_as_stored_with_its_meta_fields_empty(seeded, caplog):
    caplog.set_level(logging.DEBUG)
    row = _add_web_channel(seeded)

    channel = resolve.find_web_channel(SITE_KEY)

    assert channel.id == row["id"]
    assert channel.kind == "webchat"
    assert channel.status == "active"
    assert (channel.tenant_id, channel.tenant_slug, channel.tenant_status) == (
        row["tenant_id"], seed_demo.SLUG, row["tenant_status"]
    )
    assert channel.site_key == SITE_KEY
    assert channel.allowed_origins == (ORIGIN, OTHER_ORIGIN)
    assert channel.contact_number == CONTACT_NUMBER
    assert channel.privacy_url == PRIVACY_URL
    assert channel.site_daily_limit == 1000
    assert channel.daily_limit == 100
    assert channel.handover == "whatsapp_link"
    assert (channel.bot_selection, channel.bot_key) == ("single", row["bot_key"])
    assert (channel.coexistence, channel.assignment_enabled, channel.crm_linked) == (False, False, False)
    assert (channel.phone_number_id, channel.app_id, channel.business_token, channel.app_secret) == ("", "", "", "")
    assert CONTACT_NUMBER not in repr(channel)
    assert CONTACT_NUMBER not in caplog.text


@pytest.mark.integration
def test_a_web_chat_channel_is_read_without_the_vault(seeded):
    """Nothing of it is decrypted: with no key at all it is read the same."""
    _add_web_channel(seeded)

    with patch.object(settings, "chatbot_secrets_key", ""), patch.object(resolve.vault, "decrypt") as decrypt:
        assert resolve.find_web_channel(SITE_KEY).site_key == SITE_KEY

    decrypt.assert_not_called()


@pytest.mark.integration
def test_a_site_key_no_channel_has_is_none(seeded):
    _add_web_channel(seeded)

    assert resolve.find_web_channel(OTHER_SITE_KEY) is None


@pytest.mark.integration
def test_a_web_chat_channels_statuses_are_carried_as_they_are(seeded):
    _add_web_channel(seeded, status="disabled")
    _execute(seeded, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (seed_demo.SLUG,))

    channel = resolve.find_web_channel(SITE_KEY)

    assert (channel.status, channel.tenant_status) == ("disabled", "suspended")


@pytest.mark.integration
def test_a_web_chat_channel_disabled_is_seen_once_the_cache_has_expired(seeded, clock):
    """DESIGN_WEB_CHAT.md section 13, rule 7: up to five seconds, as a WhatsApp channel."""
    _add_web_channel(seeded)
    assert resolve.find_web_channel(SITE_KEY).status == "active"
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE site_key = %s", (SITE_KEY,))

    assert resolve.find_web_channel(SITE_KEY).status == "active"
    clock.now += resolve.CACHE_SECONDS
    assert resolve.find_web_channel(SITE_KEY).status == "disabled"


@pytest.mark.integration
def test_a_whatsapp_channel_is_no_web_chat_channel(seeded):
    assert resolve.find_web_channel(SITE_KEY) is None


@pytest.mark.integration
def test_the_whatsapp_lookups_answer_the_same_with_a_web_chat_channel_in_the_table(seeded):
    whatsapp = _row(seeded, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))
    before = (
        resolve.find_channel(PNID),
        resolve.channel_by_id(whatsapp["id"]),
        resolve.demo_channel(),
        resolve.verify_tokens(),
        resolve.find_channel(OTHER_PNID),
    )
    resolve.clear_cache()

    web = _add_web_channel(seeded)

    after = (
        resolve.find_channel(PNID),
        resolve.channel_by_id(whatsapp["id"]),
        resolve.demo_channel(),
        resolve.verify_tokens(),
        resolve.find_channel(OTHER_PNID),
    )
    assert after == before
    assert after[0].kind == "whatsapp"
    assert after[0].site_key is None
    assert after[3] == (VERIFY_TOKEN,)
    # Found by its id it has no number, and so is no channel there.
    assert resolve.channel_by_id(web["id"]) is None
    assert resolve.find_channel("") is None
