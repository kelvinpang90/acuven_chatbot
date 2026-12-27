"""Telling a conversation's customer, from the background, where their request went (CHAT-TASK-064).

The unit tests read the channel through stand-ins for the two reads
`resolve.channel_by_id` makes, send through `whatsapp.send_raw` with Meta
stood in for at `httpx.post`, and stand in for the conversation store's
`message_at`. The integration tests do the same against the migrated
database with the demo seed in it: the channel, its credentials and the
conversation's row are the real ones.
"""
import logging
from datetime import datetime
from unittest.mock import Mock, patch

import httpx
import pymysql
import pytest

from app.config import settings
from app.conversations import store
from app.services import ai_failure, audit, whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db, resolve, seed_demo
from app.workbench import customer_texts, telling
from tests.test_migrations import at_head, raw
from tests.test_seed_demo import ACTOR, APP_ID, APP_NAME, APP_SECRET, NUMBER, PNID, TOKEN, WABA_ID, _configured

CHANNEL_ID = 7
CUSTOMER = "60100000001"
MESSAGE_ID = "wamid.telling-1"


def _channel(**overrides) -> resolve.ResolvedChannel:
    values = {
        "id": CHANNEL_ID,
        "phone_number_id": PNID,
        "status": "active",
        "tenant_id": 3,
        "tenant_slug": "acme",
        "tenant_status": "active",
        "app_id": APP_ID,
        "business_token": TOKEN,
        "app_secret": APP_SECRET,
        "handover": "workbench",
        "coexistence": True,
        "assignment_enabled": True,
    }
    return resolve.ResolvedChannel(**{**values, **overrides})


def _accepted(*args, **kwargs) -> httpx.Response:
    return httpx.Response(
        200,
        json={"messaging_product": "whatsapp", "messages": [{"id": MESSAGE_ID}]},
        request=httpx.Request("POST", args[0] if args else "https://graph.example"),
    )


def _refused(*args, **kwargs) -> httpx.Response:
    return httpx.Response(
        400,
        json={"error": {"message": f"cannot send to {CUSTOMER}"}},
        request=httpx.Request("POST", args[0] if args else "https://graph.example"),
    )


@pytest.fixture
def meta():
    """Meta, answering each send with one message id."""
    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_accepted)) as post:
        yield post


@pytest.fixture
def messaged():
    with patch.object(store, "message_at") as message_at:
        yield message_at


@pytest.fixture
def recorded():
    """`audit.record_message`, each call with the turn it was made in."""
    calls = []

    def record(*args):
        calls.append((args, audit.current()))

    with patch.object(audit, "record_message", side_effect=record):
        yield calls


def _found(channel: resolve.ResolvedChannel | None):
    """The channel as `channel_by_id` reads it: its number, then the channel itself."""
    number = None if channel is None else channel.phone_number_id
    return (
        patch.object(resolve, "read_channel_number", Mock(return_value=number)),
        patch.object(resolve, "read_channel", Mock(return_value=channel)),
    )


@pytest.fixture
def channel():
    channel = _channel()
    by_number, read = _found(channel)
    with by_number, read:
        yield channel


def _on_file(channel: resolve.ResolvedChannel, language: str | None) -> None:
    with resolve.serving(channel):
        profile = user_store.get_or_create(CUSTOMER)
        profile.bot_id = "retail"
        profile.language = language
        user_store.save(profile)


def _record(channel: resolve.ResolvedChannel):
    with resolve.serving(channel):
        return user_store.get(CUSTOMER)


def _shown(caplog) -> str:
    return caplog.text + " ".join(repr(record.args) for record in caplog.records)


# -- what is sent, and what is written after --------------------------------------------------


@pytest.mark.parametrize(("language", "index"), [("zh", 0), ("en", 1), ("ms", 2)])
def test_the_line_goes_out_in_the_records_language_on_the_channels_number(
    channel, meta, messaged, recorded, language, index
):
    _on_file(channel, language)

    assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is True

    expected = customer_texts.ASSIGNED[index]
    [call] = meta.call_args_list
    assert call.args[0] == f"{whatsapp.GRAPH_API_BASE}/{PNID}/messages"
    assert call.kwargs["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert call.kwargs["json"]["type"] == "text"
    assert call.kwargs["json"]["to"] == CUSTOMER
    assert call.kwargs["json"]["text"]["body"] == expected


def test_once_sent_the_history_the_audit_log_and_the_last_message_are_written(channel, meta, messaged, recorded):
    _on_file(channel, "en")

    telling.tell(CHANNEL_ID, CUSTOMER, telling.QUEUED)

    text = customer_texts.QUEUED.en
    history = _record(channel).history
    assert [(message.role, message.content) for message in history] == [("assistant", text)]
    [(args, turn)] = recorded
    assert args == ("assistant", text, audit.TEXT)
    assert (turn.key_id, turn.channel, turn.channel_id, turn.tenant_id) == (CUSTOMER, audit.WHATSAPP, CHANNEL_ID, 3)
    assert audit.current() is None
    [call] = messaged.call_args_list
    sent_on, ref, at = call.args
    assert (sent_on.id, ref) == (CHANNEL_ID, CUSTOMER)
    assert isinstance(at, datetime) and at.tzinfo is None


def test_the_message_id_is_remembered_so_its_echo_is_not_a_reply_from_the_phone(channel, meta, messaged, recorded):
    _on_file(channel, "zh")

    telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED)

    assert session_store.was_sent(channel, MESSAGE_ID)


def test_with_the_language_unknown_all_three_are_sent(channel, meta, messaged, recorded):
    _on_file(channel, None)

    telling.tell(CHANNEL_ID, CUSTOMER, telling.QUEUED)

    assert meta.call_args.kwargs["json"]["text"]["body"] == customer_texts.QUEUED.pick(None)


def test_a_message_saved_while_sending_is_kept(channel, messaged, recorded):
    """The record is read again before the line is written to it."""
    _on_file(channel, "en")

    def customer_writes(*args, **kwargs):
        with resolve.serving(channel):
            profile = user_store.get(CUSTOMER)
            profile.add_message("user", "hello?")
            user_store.save(profile)
        return _accepted(*args, **kwargs)

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=customer_writes)):
        telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED)

    assert [message.content for message in _record(channel).history] == ["hello?", customer_texts.ASSIGNED.en]


def test_a_customer_with_no_record_is_sent_the_line_and_nothing_is_filed(channel, meta, messaged, recorded):
    assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is True

    assert meta.call_args.kwargs["json"]["text"]["body"] == customer_texts.ASSIGNED.pick(None)
    assert messaged.call_count == 1
    assert _record(channel) is None
    assert recorded == []


# -- the AI down in this conversation (DESIGN_AI_INTERFACE.md 4.3, CHAT-TASK-177) ---------------


def _marked(channel: resolve.ResolvedChannel, failed_in: str) -> None:
    with resolve.serving(channel):
        profile = user_store.get(CUSTOMER)
        profile.conversation_id = "conversation-177"
        profile.ai_failed_in = failed_in
        user_store.save(profile)


@pytest.mark.parametrize("line", [telling.ASSIGNED, telling.QUEUED])
@pytest.mark.parametrize("language", ["zh", "en", "ms"])
def test_with_the_ai_down_in_this_conversation_the_handed_line_goes_instead(
    channel, meta, messaged, recorded, line, language
):
    _on_file(channel, language)
    _marked(channel, "conversation-177")

    with patch.object(settings, "ai_hub_enabled", "true"):
        assert telling.tell(CHANNEL_ID, CUSTOMER, line) is True

    text = getattr(ai_failure.HANDED_LINE, language)
    assert meta.call_args.kwargs["json"]["text"]["body"] == text
    assert [message.content for message in _record(channel).history] == [text]


@pytest.mark.parametrize(
    ("switch", "failed_in"), [("true", "an earlier conversation"), ("true", None), ("", "conversation-177")],
    ids=["another conversation", "no mark", "switched off"],
)
def test_without_the_mark_on_this_conversation_the_line_is_as_ever(
    channel, meta, messaged, recorded, switch, failed_in
):
    _on_file(channel, "en")
    _marked(channel, failed_in)

    with patch.object(settings, "ai_hub_enabled", switch):
        telling.tell(CHANNEL_ID, CUSTOMER, telling.QUEUED)

    assert meta.call_args.kwargs["json"]["text"]["body"] == customer_texts.QUEUED.en


# -- nothing raised, nothing filed that did not go out ------------------------------------------


def test_a_send_meta_refuses_is_logged_by_its_type_and_not_filed(channel, messaged, recorded, caplog):
    caplog.set_level(logging.DEBUG)
    _on_file(channel, "ms")

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_refused)) as post:
        assert telling.tell(CHANNEL_ID, CUSTOMER, telling.QUEUED) is False

    assert post.call_count == 1
    assert _record(channel).history == []
    assert recorded == []
    messaged.assert_not_called()
    assert "WhatsAppSendError" in caplog.text
    assert CUSTOMER not in _shown(caplog)
    assert customer_texts.QUEUED.ms not in _shown(caplog)


def test_a_send_that_never_reaches_meta_is_not_tried_again(channel, messaged, recorded, caplog):
    _on_file(channel, "en")

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=httpx.ConnectError("refused"))) as post:
        assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is False

    assert post.call_count == 1
    assert _record(channel).history == []
    assert CUSTOMER not in _shown(caplog)


def test_a_channel_that_cannot_be_read_sends_nothing(meta, messaged, recorded, caplog):
    caplog.set_level(logging.DEBUG)
    failing = Mock(side_effect=resolve.ChannelUnavailable("cannot read the channel 7 (OperationalError)"))

    with patch.object(resolve, "read_channel_number", failing):
        assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is False

    meta.assert_not_called()
    messaged.assert_not_called()
    assert recorded == []
    assert "ChannelUnavailable" in caplog.text
    assert CUSTOMER not in _shown(caplog)


def test_no_such_channel_sends_nothing(meta, messaged, recorded, caplog):
    by_number, read = _found(None)
    with by_number, read:
        assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is False

    meta.assert_not_called()
    messaged.assert_not_called()
    assert CUSTOMER not in _shown(caplog)


@pytest.mark.parametrize(
    "stopped", [{"status": "disabled"}, {"tenant_status": "suspended"}], ids=["channel", "tenant"]
)
def test_a_channel_or_tenant_not_active_sends_nothing(meta, messaged, recorded, caplog, stopped):
    stopped_channel = _channel(**stopped)
    _on_file(stopped_channel, "zh")
    by_number, read = _found(stopped_channel)

    with by_number, read:
        assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is False

    meta.assert_not_called()
    messaged.assert_not_called()
    assert recorded == []
    assert _record(stopped_channel).history == []
    assert CUSTOMER not in _shown(caplog)


def test_a_failure_filing_the_line_is_logged_and_not_raised(channel, meta, messaged, caplog):
    _on_file(channel, "en")

    with patch.object(audit, "record_message", side_effect=RuntimeError(f"cannot write {CUSTOMER}")):
        assert telling.tell(CHANNEL_ID, CUSTOMER, telling.ASSIGNED) is True

    assert "RuntimeError" in caplog.text
    assert CUSTOMER not in _shown(caplog)
    assert audit.current() is None


@pytest.mark.parametrize(
    ("channel_id", "customer_ref", "line"),
    [
        (CHANNEL_ID, CUSTOMER, "still_queued"),
        (CHANNEL_ID, CUSTOMER, "menu"),
        (0, CUSTOMER, telling.ASSIGNED),
        (True, CUSTOMER, telling.ASSIGNED),
        (CHANNEL_ID, "  ", telling.ASSIGNED),
        (CHANNEL_ID, None, telling.ASSIGNED),
    ],
)
def test_only_the_two_lines_are_taken(meta, channel_id, customer_ref, line):
    with pytest.raises(ValueError):
        telling.tell(channel_id, customer_ref, line)

    meta.assert_not_called()


# -- against the migrated database ---------------------------------------------------------------


@pytest.fixture
def seeded(mysql_url, monkeypatch):
    """The demo seed's channel, handing over to the workbench in coexistence; settings.mysql_url names it."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    engine = db.engine_from_url(mysql_url, feature="the telling tests")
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
            _execute(
                mysql_url,
                "UPDATE channel SET handover = 'workbench', coexistence = 1, assignment_enabled = 1"
                " WHERE phone_number_id = %s",
                (PNID,),
            )
            yield mysql_url
    finally:
        engine.dispose()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _row(url, sql, params=()) -> dict | None:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return cursor.fetchone()
    finally:
        conn.close()


def _channel_id(url) -> int:
    return _row(url, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))["id"]


def _conversation(url, channel_id: int) -> dict | None:
    return _row(
        url,
        "SELECT last_message_at FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
        (channel_id, CUSTOMER),
    )


@pytest.mark.integration
def test_from_the_database_the_line_goes_out_and_everything_after_is_written(seeded, meta, recorded):
    channel_id = _channel_id(seeded)
    found = resolve.find_channel(PNID)
    _on_file(found, "zh")

    assert telling.tell(channel_id, CUSTOMER, telling.ASSIGNED) is True

    [call] = meta.call_args_list
    assert call.args[0] == f"{whatsapp.GRAPH_API_BASE}/{PNID}/messages"
    assert call.kwargs["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert call.kwargs["json"]["text"]["body"] == customer_texts.ASSIGNED.zh
    assert [message.content for message in _record(found).history] == [customer_texts.ASSIGNED.zh]
    [(args, turn)] = recorded
    assert args == ("assistant", customer_texts.ASSIGNED.zh, audit.TEXT)
    assert turn.channel_id == channel_id
    assert _conversation(seeded, channel_id)["last_message_at"] is not None
    assert session_store.was_sent(found, MESSAGE_ID)


@pytest.mark.integration
def test_from_the_database_a_customer_with_no_record_gets_the_line_and_the_last_message_only(seeded, meta, recorded):
    channel_id = _channel_id(seeded)

    assert telling.tell(channel_id, CUSTOMER, telling.QUEUED) is True

    assert meta.call_args.kwargs["json"]["text"]["body"] == customer_texts.QUEUED.pick(None)
    assert _conversation(seeded, channel_id)["last_message_at"] is not None
    assert _record(resolve.find_channel(PNID)) is None
    assert recorded == []


@pytest.mark.integration
def test_from_the_database_a_disabled_channel_sends_nothing(seeded, meta, recorded):
    channel_id = _channel_id(seeded)
    _execute(seeded, "UPDATE channel SET status = 'disabled' WHERE id = %s", (channel_id,))

    assert telling.tell(channel_id, CUSTOMER, telling.ASSIGNED) is False

    meta.assert_not_called()
    assert _conversation(seeded, channel_id) is None


@pytest.mark.integration
def test_from_the_database_a_suspended_tenant_sends_nothing(seeded, meta, recorded):
    channel_id = _channel_id(seeded)
    _execute(seeded, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (seed_demo.SLUG,))

    assert telling.tell(channel_id, CUSTOMER, telling.ASSIGNED) is False

    meta.assert_not_called()


@pytest.mark.integration
def test_from_the_database_no_such_channel_sends_nothing(seeded, meta, recorded):
    assert telling.tell(_channel_id(seeded) + 1000, CUSTOMER, telling.ASSIGNED) is False

    meta.assert_not_called()


@pytest.mark.integration
def test_from_the_database_a_refused_send_writes_nothing(seeded, recorded, caplog):
    channel_id = _channel_id(seeded)
    found = resolve.find_channel(PNID)
    _on_file(found, "en")

    with patch.object(whatsapp.httpx, "post", Mock(side_effect=_refused)):
        assert telling.tell(channel_id, CUSTOMER, telling.ASSIGNED) is False

    assert _record(found).history == []
    assert recorded == []
    assert _conversation(seeded, channel_id) is None
    assert CUSTOMER not in _shown(caplog)
