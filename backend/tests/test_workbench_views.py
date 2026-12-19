"""What the workbench reads of its conversations, without a database (CHAT-TASK-076).

The arguments checked before anything is read, the list's page marker, the
fixed error a database error becomes, and the reprs that leave out a
customer's number, a text and a key. Reading against a database is
tests/test_workbench_views_db.py's.
"""
import base64
import json
import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import views

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NUMBER = "60123450076"
BODY = "My order 4471 has not arrived."
KEY = "reply-key-0076"
VIEWER = views.Viewer(tenant_id=1, account_id=2, role="agent")


def _marker(parts) -> str:
    return base64.urlsafe_b64encode(json.dumps(parts).encode()).decode().rstrip("=")


# -- the page marker ------------------------------------------------------------------


def test_a_marker_reads_back_as_the_moment_and_id_it_was_made_of():
    at = datetime(2026, 12, 15, 9, 30, 1, 250000)
    marker = views._marker(views.QUEUE, at, 41)
    assert views._read_marker(marker, views.QUEUE) == (at, 41)


@pytest.mark.parametrize(
    "marker",
    [
        "",
        "not a marker",
        "!!!!",
        "x" * 201,
        _marker(["queue", "2026-12-15T09:30:01.250", 41]),  # another filter's
        _marker(["all", "2026-12-15T09:30:01.250"]),
        _marker(["all", "2026-12-15T09:30:01.250", 41, 1]),
        _marker(["all", "yesterday", 41]),
        _marker(["all", 20261215, 41]),
        _marker(["all", "2026-12-15T09:30:01.250+08:00", 41]),
        _marker(["all", "2026-12-15T09:30:01.250", "41"]),
        _marker(["all", "2026-12-15T09:30:01.250", True]),
        _marker(["all", "2026-12-15T09:30:01.250", 4.5]),
        _marker({"a": 1, "b": 2, "c": 3}),
        _marker("abc"),
        _marker(7),
        "_w_w",  # base64 of bytes that are no UTF-8
    ],
)
def test_a_marker_the_list_did_not_give_is_a_value_error(marker):
    with pytest.raises(ValueError, match="page marker"):
        views._read_marker(marker, views.ALL)


def test_a_marker_that_is_not_text_is_a_value_error():
    with pytest.raises(ValueError, match="page marker"):
        views._read_marker(41, views.ALL)


def test_a_bad_marker_is_refused_before_the_database_is_asked():
    with patch.object(tenancy_db, "runtime_engine") as runtime_engine:
        with pytest.raises(ValueError, match="page marker"):
            views.conversations(VIEWER, now=NOW, page="not a marker")
    runtime_engine.assert_not_called()


# -- the arguments ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"show": "everything"},
        {"show": views.ALL, "group_id": 3},
        {"show": views.MINE, "group_id": 3},
    ],
)
def test_a_filter_unknown_or_a_group_outside_the_queue_is_a_value_error(kwargs):
    with patch.object(tenancy_db, "runtime_engine") as runtime_engine:
        with pytest.raises(ValueError):
            views.conversations(VIEWER, now=NOW, **kwargs)
    runtime_engine.assert_not_called()


def test_a_moment_with_a_timezone_is_refused():
    with pytest.raises(ValueError, match="local time"):
        views.conversations(VIEWER, now=NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="local time"):
        views.conversation(VIEWER, 1, now=NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="local time"):
        views.templates(VIEWER, 1, now=NOW.replace(tzinfo=timezone.utc))


def test_a_role_unknown_is_refused():
    with pytest.raises(ValueError, match="role"):
        views.conversations(views.Viewer(1, 2, "owner"), now=NOW)


@pytest.mark.parametrize("value", ["7", True, 7.0, None])
def test_an_id_that_is_not_an_int_is_a_type_error(value):
    with pytest.raises(TypeError):
        views.conversation(VIEWER, value, now=NOW)
    with pytest.raises(TypeError):
        views.templates(VIEWER, value, now=NOW)
    if value is not None:
        with pytest.raises(TypeError):
            views.conversation(VIEWER, 1, now=NOW, before=value)
        with pytest.raises(TypeError):
            views.conversations(VIEWER, now=NOW, channel_id=value)


# -- who sees what -----------------------------------------------------------------------


def test_the_condition_is_the_tenant_whatsapp_and_the_workbench_by_the_channel_or_the_tenant():
    where, params = views.visible(views.Viewer(tenant_id=9, account_id=4, role="supervisor"))
    assert "c.tenant_id = :visible_tenant_id" in where
    assert "ch.tenant_id = :visible_tenant_id" in where
    assert "COALESCE(ch.handover, t.default_handover) = :visible_handover" in where
    assert "status" not in where
    assert params == {
        "visible_tenant_id": 9,
        "visible_kind": "whatsapp",
        "visible_handover": "workbench",
        "visible_account_id": 4,
        "visible_supervisor": "supervisor",
    }


def test_on_a_linked_channel_the_account_row_says_who_sees_it():
    where, params = views.visible(views.Viewer(tenant_id=9, account_id=4, role="agent"))
    assert "NOT ch.crm_linked" in where
    assert "va.id = :visible_account_id AND va.tenant_id = :visible_tenant_id" in where
    assert "va.role = :visible_supervisor OR va.crm_user_ref = c.crm_owner_ref" in where
    # The viewer's own role is not what it goes by: the account's row as it is now.
    assert params["visible_supervisor"] == "supervisor" and "agent" not in params.values()


# -- a database error ---------------------------------------------------------------------


def _three_reads():
    return (
        lambda: views.conversations(VIEWER, now=NOW),
        lambda: views.conversation(VIEWER, 5, now=NOW),
        lambda: views.templates(VIEWER, 5, now=NOW),
    )


@pytest.mark.parametrize("read", range(3))
def test_no_database_configured_is_the_fixed_error(read):
    with patch.object(settings, "mysql_url", ""):
        with pytest.raises(views.ViewsUnavailable) as raised:
            _three_reads()[read]()
    message = str(raised.value)
    assert message.startswith("cannot ")
    assert message.endswith("(InstanceError, MySQL error None)")


@pytest.mark.parametrize("read", range(3))
def test_a_database_error_is_the_fixed_error_with_nothing_of_the_customer(read, caplog):
    cause = pymysql.err.OperationalError(2013, f"Lost connection while reading {NUMBER} {BODY} {KEY}")
    error = sa.exc.OperationalError(f"SELECT '{NUMBER}'", {"customer_ref": NUMBER, "key": KEY}, cause)
    engine = MagicMock()
    engine.connect.side_effect = error
    with patch.object(tenancy_db, "runtime_engine", return_value=engine), caplog.at_level(logging.DEBUG):
        with pytest.raises(views.ViewsUnavailable) as raised:
            _three_reads()[read]()
    message = str(raised.value)
    assert message.endswith("(OperationalError, MySQL error 2013)")
    assert raised.value.__suppress_context__
    for secret in (NUMBER, BODY, KEY):
        assert secret not in message
        assert secret not in repr(raised.value)
        assert secret not in caplog.text


def test_messages_name_what_was_being_done():
    engine = MagicMock()
    engine.connect.side_effect = sa.exc.OperationalError("SELECT 1", {}, pymysql.err.OperationalError(2003, "x"))
    with patch.object(tenancy_db, "runtime_engine", return_value=engine):
        messages = []
        for read in _three_reads():
            with pytest.raises(views.ViewsUnavailable) as raised:
                read()
            messages.append(str(raised.value))
    assert messages == [
        "cannot list the conversations (OperationalError, MySQL error 2003)",
        "cannot read the conversation (OperationalError, MySQL error 2003)",
        "cannot read the templates (OperationalError, MySQL error 2003)",
    ]


# -- the reprs ----------------------------------------------------------------------------


def test_no_repr_names_the_customer_a_text_or_a_key():
    summary = views.Summary(
        id=1,
        channel_id=2,
        customer_ref=NUMBER,
        state="human",
        via="customer",
        since=NOW,
        hold=False,
        last_message_at=NOW,
        updated_at=NOW,
        assignee=views.Named(3, "jia"),
        assigned_at=NOW,
        group=views.Named(4, "Sales"),
        waiting_for_group=False,
        queued_at=None,
        reply_due_at=None,
        phone_touched=False,
        assigning=True,
    )
    message = views.Message(5, "user", BODY, "text", NOW, None)
    reply = views.UnsentReply(6, KEY, BODY, "failed", NOW)
    template = views.Template(7, "agent_followup", "en", BODY, 1)
    detail = views.ConversationDetail(summary, (message,), False, (), NOW + timedelta(hours=24), (reply,))
    listed = views.ConversationList(NOW, (summary,), None, (), ())
    for value in (summary, message, reply, template, detail, listed):
        text = repr(value)
        for secret in (NUMBER, BODY, KEY):
            assert secret not in text
    assert summary.customer_ref == NUMBER
    assert reply.idempotency_key == KEY
