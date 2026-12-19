"""The workbench's replies and takeovers pushed to the CRM, without a database (CHAT-TASK-099).

app.workbench.crm_copy: the event queued through `crm_events.enqueue`, stood
in for, in a turn on the conversation's channel; the visitor off the
customer's record (user_store, in memory) or the conversation's reference;
the takeover's state off the row; the replier's CRM user. Numbers and texts
are plainly examples.
"""
import logging
from datetime import datetime, timedelta
from unittest.mock import MagicMock, Mock, patch

import pytest
import sqlalchemy as sa

from app.services import crm_events
from app.services.user_store import user_store
from app.tenancy import resolve
from app.workbench import crm_copy

NOW = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CUSTOMER = "60100000099"
BSUID = "MY.1234567890abcdef"
CHANNEL_ID = 7
BODY = "Your order 4471 ships tomorrow."
MESSAGE_ID = "wamid.copy-1"


def _channel(**overrides) -> resolve.ResolvedChannel:
    values = {
        "id": CHANNEL_ID,
        "phone_number_id": "3000000099",
        "status": "active",
        "tenant_id": 3,
        "tenant_slug": "acme",
        "tenant_status": "active",
        "app_id": "1000000001",
        "business_token": "token-for-tests",
        "app_secret": "secret-for-tests",
        "handover": "workbench",
        "crm_linked": True,
    }
    return resolve.ResolvedChannel(**{**values, **overrides})


def _row(**overrides) -> dict:
    row = {
        "id": 41,
        "channel_id": CHANNEL_ID,
        "customer_ref": CUSTOMER,
        "state": "ai",
        "via": None,
        "since": None,
        "last_human_at": None,
        "expires_at": None,
        "hold": 0,
        "round_no": 0,
    }
    return {**row, **overrides}


def _in_a_round(**overrides) -> dict:
    round_ = {
        "state": "human",
        "via": "workbench",
        "since": NOW,
        "last_human_at": NOW,
        "expires_at": NOW + timedelta(hours=2),
        "round_no": 1,
    }
    return _row(**{**round_, **overrides})


@pytest.fixture
def queued():
    """`crm_events.enqueue`, with the turn's channel each event was queued in."""
    calls = []

    def enqueue(event_type, who, **kwargs):
        calls.append({"type": event_type, "who": who, "turn": resolve.turn_channel(), **kwargs})

    with patch.object(crm_events, "enqueue", Mock(side_effect=enqueue)):
        yield calls


def _on_file(channel, **values):
    with resolve.serving(channel):
        profile = user_store.get_or_create(CUSTOMER)
        for name, value in values.items():
            setattr(profile, name, value)
        user_store.save(profile)


# -- the reply ---------------------------------------------------------------------------------------


def test_a_text_is_queued_in_a_turn_on_its_channel_with_the_keys_where_the_crm_reads_them(queued):
    channel = _channel()
    _on_file(channel, user_id=BSUID, username="Aminah")

    crm_copy.workbench_reply(
        channel, CUSTOMER, at=NOW, wa_message_id=MESSAGE_ID, body=BODY, template=None, crm_user_ref="crm-jia"
    )

    [event] = queued
    assert event == {
        "type": "workbench_reply",
        "who": {"phone": CUSTOMER, "bsuid": BSUID, "profile_name": "Aminah"},
        "turn": channel,
        "occurred_at": NOW.timestamp(),
        "key_id": CUSTOMER,
        "message": {"wa_message_id": MESSAGE_ID, "body": BODY},
        "crm_user_ref": "crm-jia",
    }
    assert "template" not in event


def test_a_template_carries_its_name_and_language_beside_the_message_and_a_user_bound_to_none_is_none(queued):
    crm_copy.workbench_reply(
        _channel(), CUSTOMER, at=NOW, wa_message_id=MESSAGE_ID, body=BODY, template=("order_update", "en"),
        crm_user_ref=None,
    )

    [event] = queued
    assert event["template"] == {"name": "order_update", "language": "en"}
    assert event["crm_user_ref"] is None
    assert event["message"] == {"wa_message_id": MESSAGE_ID, "body": BODY}


@pytest.mark.parametrize("ref, who", [
    (CUSTOMER, {"phone": CUSTOMER, "bsuid": None, "profile_name": None}),
    (BSUID, {"phone": None, "bsuid": BSUID, "profile_name": None}),
])
def test_with_no_record_the_visitor_is_the_conversations_reference(queued, ref, who):
    crm_copy.workbench_reply(_channel(), ref, at=NOW, wa_message_id=MESSAGE_ID, body=BODY, template=None, crm_user_ref=None)

    [event] = queued
    assert (event["who"], event["key_id"]) == (who, ref)


def test_a_record_that_cannot_be_read_is_the_conversations_reference(queued):
    with patch.object(user_store, "get", Mock(side_effect=RuntimeError(f"cannot reach {CUSTOMER}"))):
        crm_copy.workbench_reply(
            _channel(), CUSTOMER, at=NOW, wa_message_id=MESSAGE_ID, body=BODY, template=None, crm_user_ref=None
        )

    [event] = queued
    assert event["who"]["phone"] == CUSTOMER


def test_a_channel_given_by_id_is_found_and_the_turn_is_on_it(queued):
    channel = _channel()
    with patch.object(resolve, "channel_by_id", Mock(return_value=channel)) as found:
        crm_copy.handover_changed(CHANNEL_ID, _row(), _in_a_round(), at=NOW)

    found.assert_called_once_with(CHANNEL_ID)
    [event] = queued
    assert event["turn"] == channel


@pytest.mark.parametrize("finding", [
    Mock(return_value=None),
    Mock(side_effect=resolve.ChannelUnavailable("cannot read the channel 7 (OperationalError)")),
], ids=["none", "unreadable"])
def test_a_channel_that_cannot_be_had_is_not_pushed_and_is_a_warning(queued, caplog, finding):
    with patch.object(resolve, "channel_by_id", finding):
        crm_copy.handover_changed(CHANNEL_ID, _row(), _in_a_round(), at=NOW)
        crm_copy.workbench_reply(
            None, CUSTOMER, at=NOW, wa_message_id=MESSAGE_ID, body=BODY, template=None, crm_user_ref=None
        )

    assert queued == []
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert CUSTOMER not in caplog.text


def test_a_queue_that_raises_is_a_line_of_log_without_the_customer_or_the_text(caplog):
    failing = Mock(side_effect=RuntimeError(f"cannot queue {CUSTOMER}: {BODY}"))
    with patch.object(crm_events, "enqueue", failing):
        crm_copy.workbench_reply(
            _channel(), CUSTOMER, at=NOW, wa_message_id=MESSAGE_ID, body=BODY, template=None, crm_user_ref=None
        )

    assert failing.call_count == 1
    assert "RuntimeError" in caplog.text
    shown = caplog.text + " ".join(repr(record.args) for record in caplog.records)
    for secret in (CUSTOMER, BODY, MESSAGE_ID):
        assert secret not in shown


# -- the takeover ------------------------------------------------------------------------------------


def test_a_round_begun_is_active_with_its_expiry(queued):
    after = _in_a_round()

    crm_copy.handover_changed(_channel(), _row(), after, at=NOW)

    [event] = queued
    assert event["type"] == "handover_changed"
    assert event["handover"] == {"active": True, "expires_at": crm_events.utc((NOW + timedelta(hours=2)).timestamp())}
    assert event["occurred_at"] == NOW.timestamp()
    assert event["key_id"] == CUSTOMER
    assert set(event) == {"type", "who", "turn", "occurred_at", "key_id", "handover"}


def test_a_round_ended_is_not_active_and_has_no_expiry(queued):
    ended = _row(via="workbench", since=MORNING, last_human_at=NOW, expires_at=NOW, round_no=1)

    crm_copy.handover_changed(_channel(), _in_a_round(), ended, at=NOW)

    [event] = queued
    assert event["handover"] == {"active": False, "expires_at": None}


def test_a_round_past_its_expiry_at_the_moment_is_not_active(queued):
    lapsed = _in_a_round(expires_at=NOW)

    crm_copy.handover_changed(_channel(), _row(), lapsed, at=NOW)

    [event] = queued
    assert event["handover"] == {"active": False, "expires_at": None}


def test_a_top_half_as_it_was_is_not_pushed_whatever_else_changed(queued):
    before = _in_a_round(last_message_at=MORNING)
    after = {**before, "last_message_at": NOW, "updated_at": NOW}

    crm_copy.handover_changed(_channel(), before, after, at=NOW)
    crm_copy.handover_changed(_channel(), None, after, at=NOW)
    crm_copy.handover_changed(_channel(), before, None, at=NOW)

    assert queued == []


@pytest.mark.parametrize("column", crm_copy.TOP_HALF)
def test_each_column_of_the_top_half_is_a_change(column):
    before = _in_a_round()
    changed = {**before, column: "something else"}

    assert crm_copy.changed(before, changed)


def test_a_row_that_will_not_read_is_a_warning_and_nothing_raised(queued, caplog):
    crm_copy.handover_changed(_channel(), {"customer_ref": CUSTOMER}, {"customer_ref": CUSTOMER}, at=NOW)

    assert queued == []
    assert "KeyError" in caplog.text
    assert CUSTOMER not in caplog.text


# -- the replier's CRM user ----------------------------------------------------------------------------


def _engine(answer):
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value = engine.connection
    engine.connection.execute.return_value.scalar.return_value = answer
    return engine


@pytest.mark.parametrize("answer, ref", [("crm-jia", "crm-jia"), (None, None), ("", None)])
def test_the_replier_is_read_by_account_and_tenant(answer, ref):
    engine = _engine(answer)

    assert crm_copy.user_ref(engine, tenant_id=3, account_id=11) == ref

    [call] = engine.connection.execute.call_args_list
    assert call.args[1] == {"id": 11, "tenant_id": 3}


def test_a_replier_that_cannot_be_read_is_none_and_a_warning(caplog):
    engine = Mock()
    engine.connect.side_effect = sa.exc.OperationalError("SELECT", {}, Exception("gone"))

    assert crm_copy.user_ref(engine, tenant_id=3, account_id=11) is None
    assert "OperationalError" in caplog.text
