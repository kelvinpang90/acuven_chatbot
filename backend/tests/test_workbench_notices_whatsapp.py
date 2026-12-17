"""WhatsApp reminders to supervisors and their five-minute limit, without a database (CHAT-TASK-060).

DESIGN_WORKBENCH.md 0.4 section 10, D-15 and D-16: who gets `queue_reminder`
and `timeout_reminder`, that the one parameter is the group's name, that a
supervisor gets at most one in five minutes, that a missing template or
number is a line in the log, and that a failed send is neither tried again
nor raised. A stand-in engine keeps the rows the module reads and writes;
a stand-in sender plays Meta. Numbers are plainly examples.
"""
import json
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa

from app.services import whatsapp
from app.tenancy import resolve
from app.workbench import notices_whatsapp as reminders
from app.workbench.timers import Reclaimed

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
TENANT = 1
OTHER_TENANT = 2
CHANNEL = 3
PHONE_NUMBER_ID = "100200300"
GROUP = 7
GROUP_NAME = "售后"
CONVERSATION = 70
CUSTOMER = "60123450060"
CUSTOMER_TEXT = "我的订单到哪里了"

AGENT = 11
SUPERVISOR = 21
STAFF = 22
NO_NUMBER = 23
DISABLED = 24
SUPERVISOR_NUMBER = "60120000021"
STAFF_NUMBER = "60120000022"
LOGGER = "app.workbench.notices_whatsapp"


def _account(id_, role="supervisor", number=None, *, tenant_id=TENANT, disabled_at=None, expires_at=None):
    return {
        "id": id_,
        "tenant_id": tenant_id,
        "role": role,
        "expires_at": expires_at,
        "disabled_at": disabled_at,
        "notify_number": number,
    }


def _accounts():
    return {
        AGENT: _account(AGENT, "agent", "60120000011"),
        SUPERVISOR: _account(SUPERVISOR, number=SUPERVISOR_NUMBER),
        STAFF: _account(STAFF, number=STAFF_NUMBER, expires_at=NOW + timedelta(days=1)),
        NO_NUMBER: _account(NO_NUMBER),
        DISABLED: _account(DISABLED, number="60120000024", disabled_at=NOW - timedelta(minutes=1)),
    }


def _template(purpose, *, status="active", slot_count=1, channel_id=CHANNEL, id_=None):
    return {
        "id": id_ or {"queue_reminder": 501, "timeout_reminder": 502}.get(purpose, 503),
        "channel_id": channel_id,
        "purpose": purpose,
        "name": f"acuven_{purpose}",
        "language": "zh_CN",
        "slot_count": slot_count,
        "status": status,
    }


# -- the stand-in database --------------------------------------------------------------------


class _Result:
    def __init__(self, rows=(), scalar=None, rowcount=0):
        self._rows, self._scalar, self.rowcount = list(rows), scalar, rowcount

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return self._rows

    def scalar(self):
        return self._scalar

    def mappings(self):
        return self


class _Database:
    """The rows the module reads and writes, and every statement it ran."""

    def __init__(self, *, accounts=None, templates=None):
        self.accounts = _accounts() if accounts is None else accounts
        self.groups = {GROUP: {"tenant_id": TENANT, "name": GROUP_NAME}}
        self.channels = {CHANNEL: {"tenant_id": TENANT, "phone_number_id": PHONE_NUMBER_ID}}
        self.templates = (
            [_template("queue_reminder"), _template("timeout_reminder")] if templates is None else templates
        )
        self.notices: list[dict] = []
        self.statements: list[str] = []
        self.fail_on: str | None = None
        self.begun = 0

    def notice(self, account_id, kind, *, at=NOW, group_id=GROUP, conversation_id=CONVERSATION, sent_at=None):
        row = {
            "id": 1000 + len(self.notices),
            "tenant_id": TENANT,
            "account_id": account_id,
            "kind": kind,
            "group_id": group_id,
            "customer_conversation_id": conversation_id,
            "created_at": at,
            "whatsapp_sent_at": sent_at,
        }
        self.notices.append(row)
        return row

    def queue_waiting(self, at=NOW, *, conversation_id=CONVERSATION):
        """As notices.queue_waiting writes them: one to each enabled supervisor."""
        for account_id in (SUPERVISOR, STAFF, NO_NUMBER):
            self.notice(account_id, "queue_waiting", at=at, conversation_id=conversation_id)

    def reclaimed(self, at=NOW):
        """As notices.reclaimed writes them, the conversation taken back from the agent."""
        for account_id in (SUPERVISOR, STAFF, NO_NUMBER):
            self.notice(account_id, "reply_timeout", at=at)
        self.notice(AGENT, "reclaimed_from_you", at=at)

    def sent_at(self, account_id, kind):
        return [row["whatsapp_sent_at"] for row in self.notices if (row["account_id"], row["kind"]) == (account_id, kind)]

    def execute(self, statement, params=None):
        text = " ".join(str(statement).split())
        self.statements.append(text)
        params = params or {}
        if self.fail_on is not None and self.fail_on in text:
            raise sa.exc.OperationalError(text, {}, Exception("the server has gone away"))
        if text.startswith("SELECT tenant_id, name FROM agent_group"):
            group = self.groups.get(params["id"])
            return _Result([SimpleNamespace(**group)] if group else [])
        if text.startswith("SELECT tenant_id, phone_number_id FROM channel"):
            channel = self.channels.get(params["id"])
            return _Result([SimpleNamespace(**channel)] if channel else [])
        if "FROM channel_template" in text:
            found = [
                SimpleNamespace(**row)
                for row in sorted(self.templates, key=lambda row: row["id"])
                if row["channel_id"] == params["channel_id"]
                and row["purpose"] == params["purpose"]
                and row["status"] == "active"
            ]
            return _Result(found[:1])
        if text.startswith("SELECT id, account_id FROM workbench_notice"):
            found = [
                SimpleNamespace(id=row["id"], account_id=row["account_id"])
                for row in sorted(self.notices, key=lambda row: (row["account_id"], row["id"]))
                if row["tenant_id"] == params["tenant_id"]
                and row["kind"] == params["kind"]
                and row["created_at"] == params["now"]
                and row["group_id"] == params["group_id"]
                and row["customer_conversation_id"] == params["conversation_id"]
                and row["whatsapp_sent_at"] is None
            ]
            return _Result(found)
        if "FROM workbench_account" in text:
            assert text.endswith("FOR UPDATE")
            account = self.accounts.get(params["id"])
            return _Result([account] if account else [])
        if text.startswith("SELECT MAX(whatsapp_sent_at)"):
            sent = [
                row["whatsapp_sent_at"]
                for row in self.notices
                if row["account_id"] == params["account_id"] and row["whatsapp_sent_at"] is not None
            ]
            return _Result(scalar=max(sent, default=None))
        if text.startswith("UPDATE workbench_notice SET whatsapp_sent_at = :now"):
            hit = [row for row in self.notices if row["id"] == params["id"] and row["whatsapp_sent_at"] is None]
            for row in hit:
                row["whatsapp_sent_at"] = params["now"]
            return _Result(rowcount=len(hit))
        if text.startswith("UPDATE workbench_notice SET whatsapp_sent_at = NULL"):
            hit = [
                row for row in self.notices if row["id"] == params["id"] and row["whatsapp_sent_at"] == params["now"]
            ]
            for row in hit:
                row["whatsapp_sent_at"] = None
            return _Result(rowcount=len(hit))
        raise AssertionError(f"unexpected statement: {text}")


class _Engine:
    def __init__(self, database):
        self.database = database

    def begin(self):
        database = self.database

        class _Begun:
            def __enter__(self):
                database.begun += 1
                return database

            def __exit__(self, *exc):
                return False

        return _Begun()


class _Sender:
    """Plays Meta: records each message, or raises `failure` once for every send."""

    def __init__(self, failure=None):
        self.sent: list[tuple[dict, resolve.ResolvedChannel]] = []
        self.failure = failure

    def __call__(self, payload, channel):
        self.sent.append((payload, channel))
        if self.failure is not None:
            raise self.failure
        return SimpleNamespace(status_code=200)

    @property
    def numbers(self):
        return [payload["to"] for payload, _ in self.sent]


SENDING_CHANNEL = resolve.ResolvedChannel(
    id=CHANNEL,
    phone_number_id=PHONE_NUMBER_ID,
    status="active",
    tenant_id=TENANT,
    tenant_slug="example",
    tenant_status="active",
    app_id="app-1",
    business_token="token",
    app_secret="secret",
)


@pytest.fixture(autouse=True)
def channels(monkeypatch):
    """The channel found by its number; anything else is no channel."""
    found = {PHONE_NUMBER_ID: SENDING_CHANNEL}
    monkeypatch.setattr(resolve, "find_channel", lambda number: found.get(number))
    return found


def _reclaimed(*, group_id=GROUP, ended=False) -> Reclaimed:
    return Reclaimed(
        tenant_id=TENANT,
        channel_id=CHANNEL,
        conversation_id=CONVERSATION,
        round_no=2,
        account_id=AGENT,
        group_id=group_id,
        ended=ended,
    )


def _queue(database, sender, *, now=NOW, conversation_id=CONVERSATION):
    return reminders.queue_reminder(
        _Engine(database),
        tenant_id=TENANT,
        channel_id=CHANNEL,
        group_id=GROUP,
        conversation_id=conversation_id,
        now=now,
        send=sender,
    )


def _timeout(database, sender, *, now=NOW, result=None):
    return reminders.timeout_reminder(_Engine(database), result or _reclaimed(), now=now, send=sender)


def _outcomes(result):
    return {reminder.account_id: reminder.outcome for reminder in result}


# -- who gets which template, and with what ----------------------------------------------------


def test_queue_reminder_goes_to_enabled_supervisors_with_a_number_with_the_group_name_alone():
    database, sender = _Database(), _Sender()
    database.queue_waiting()

    result = _queue(database, sender)

    assert _outcomes(result) == {SUPERVISOR: "sent", STAFF: "sent", NO_NUMBER: "no_number"}
    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]
    for payload, channel in sender.sent:
        assert channel is SENDING_CHANNEL
        assert payload["type"] == "template"
        assert payload["template"] == {
            "name": "acuven_queue_reminder",
            "language": {"code": "zh_CN"},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": GROUP_NAME}]}],
        }
    assert database.sent_at(SUPERVISOR, "queue_waiting") == [NOW]
    assert database.sent_at(STAFF, "queue_waiting") == [NOW]
    assert database.sent_at(NO_NUMBER, "queue_waiting") == [None]


def test_timeout_reminder_goes_to_supervisors_alone_with_the_group_name_alone():
    database, sender = _Database(), _Sender()
    database.reclaimed()

    result = _timeout(database, sender)

    assert _outcomes(result) == {SUPERVISOR: "sent", STAFF: "sent", NO_NUMBER: "no_number"}
    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]
    for payload, _ in sender.sent:
        assert payload["template"]["name"] == "acuven_timeout_reminder"
        assert payload["template"]["components"] == [
            {"type": "body", "parameters": [{"type": "text", "text": GROUP_NAME}]}
        ]
    # The colleague taken back from gets the page notice only.
    assert database.sent_at(AGENT, "reclaimed_from_you") == [None]


@pytest.mark.parametrize("which", ["queue", "timeout"])
def test_a_reminder_carries_no_customer_number_name_or_text(which, caplog):
    database, sender = _Database(), _Sender()
    if which == "queue":
        database.queue_waiting()
    else:
        database.reclaimed()

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        if which == "queue":
            _queue(database, sender)
        else:
            _timeout(database, sender)

    assert sender.sent
    for payload, _ in sender.sent:
        [component] = payload["template"]["components"]
        assert [parameter["text"] for parameter in component["parameters"]] == [GROUP_NAME]
        written = json.dumps(payload, ensure_ascii=False)
        assert CUSTOMER not in written and CUSTOMER_TEXT not in written
    for number in (SUPERVISOR_NUMBER, STAFF_NUMBER):
        assert number not in caplog.text


def test_a_supervisor_disabled_since_the_notice_gets_none():
    database, sender = _Database(), _Sender()
    database.notice(DISABLED, "queue_waiting")
    database.notice(SUPERVISOR, "queue_waiting")

    result = _queue(database, sender)

    assert _outcomes(result) == {DISABLED: "not_notified", SUPERVISOR: "sent"}
    assert sender.numbers == [SUPERVISOR_NUMBER]


def test_an_agent_or_another_tenants_account_gets_none_even_with_a_number():
    accounts = _accounts()
    accounts[SUPERVISOR] = _account(SUPERVISOR, number=SUPERVISOR_NUMBER, tenant_id=OTHER_TENANT)
    database, sender = _Database(accounts=accounts), _Sender()
    database.notice(AGENT, "queue_waiting")
    database.notice(SUPERVISOR, "queue_waiting")

    result = _queue(database, sender)

    assert _outcomes(result) == {AGENT: "not_notified", SUPERVISOR: "not_notified"}
    assert sender.sent == []


def test_a_queue_with_no_conversation_named_finds_the_notices_that_name_none():
    database, sender = _Database(), _Sender()
    database.queue_waiting(conversation_id=None)

    result = _queue(database, sender, conversation_id=None)

    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]
    assert len(result) == 3


def test_notices_of_another_moment_get_no_reminder():
    database, sender = _Database(), _Sender()
    database.queue_waiting(at=NOW - timedelta(seconds=1))

    assert _queue(database, sender) == ()
    assert sender.sent == []


# -- at most one in five minutes (D-15) ----------------------------------------------------------


@pytest.mark.parametrize(
    "since, outcome",
    [
        (timedelta(minutes=5) - timedelta(milliseconds=1), "limited"),
        (timedelta(minutes=1), "limited"),
        (timedelta(0), "limited"),
        (timedelta(minutes=5), "sent"),
        (timedelta(minutes=30), "sent"),
    ],
    ids=["a_moment_short", "a_minute", "the_same_moment", "five_minutes_exactly", "half_an_hour"],
)
def test_a_supervisor_gets_at_most_one_in_five_minutes(since, outcome):
    database, sender = _Database(), _Sender()
    database.notice(SUPERVISOR, "reply_timeout", at=NOW - since, sent_at=NOW - since)
    database.notice(SUPERVISOR, "queue_waiting")

    result = _queue(database, sender)

    assert _outcomes(result) == {SUPERVISOR: outcome}
    assert sender.numbers == ([SUPERVISOR_NUMBER] if outcome == "sent" else [])
    assert database.sent_at(SUPERVISOR, "queue_waiting") == [NOW if outcome == "sent" else None]


def test_the_limit_spans_both_reminders_and_each_supervisor_on_their_own():
    database, sender = _Database(), _Sender()
    database.notice(SUPERVISOR, "queue_waiting")
    assert _outcomes(_queue(database, sender)) == {SUPERVISOR: "sent"}
    # STAFF had nothing sent before: the limit is one supervisor's, not everyone's.
    database.notice(SUPERVISOR, "reply_timeout", at=NOW + timedelta(minutes=2))
    database.notice(STAFF, "reply_timeout", at=NOW + timedelta(minutes=2))

    later = _timeout(database, sender, now=NOW + timedelta(minutes=2))

    assert _outcomes(later) == {SUPERVISOR: "limited", STAFF: "sent"}
    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]


def test_held_back_reminders_leave_their_page_notices_and_five_minutes_on_one_goes_again():
    database, sender = _Database(), _Sender()
    for minute in (0, 1, 2, 3, 4, 5):
        database.reclaimed(at=NOW + timedelta(minutes=minute))

    told = [_outcomes(_timeout(database, sender, now=NOW + timedelta(minutes=minute)))[SUPERVISOR] for minute in range(6)]

    assert told == ["sent", "limited", "limited", "limited", "limited", "sent"]
    assert sender.numbers.count(SUPERVISOR_NUMBER) == 2
    # Every page notice is there all the same, the held-back ones unmarked.
    assert len(database.sent_at(SUPERVISOR, "reply_timeout")) == 6
    assert database.sent_at(SUPERVISOR, "reply_timeout").count(None) == 4


def test_a_notice_reminded_already_is_not_reminded_again():
    database, sender = _Database(), _Sender()
    database.queue_waiting()
    _queue(database, sender)

    assert _queue(database, sender, now=NOW) == (
        reminders.Reminder(NO_NUMBER, database.notices[2]["id"], "no_number"),
    )
    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]


@pytest.mark.parametrize(
    "last, now, held",
    [
        (None, NOW, False),
        (NOW, NOW, True),
        (NOW, NOW + timedelta(minutes=5) - timedelta(milliseconds=1), True),
        (NOW, NOW + timedelta(minutes=5), False),
    ],
)
def test_limited(last, now, held):
    assert reminders.limited(last, now) is held


# -- no template, no number, no channel: a line in the log -----------------------------------------


@pytest.mark.parametrize(
    "templates",
    [
        [],
        [_template("timeout_reminder")],
        [_template("queue_reminder", status="disabled")],
        [_template("queue_reminder", channel_id=CHANNEL + 1)],
        [_template("agent_reply")],
    ],
    ids=["none", "the_other_reminder", "disabled", "another_channel", "agent_reply"],
)
def test_no_template_for_the_purpose_is_a_line_in_the_log_and_nothing_sent(templates, caplog):
    database, sender = _Database(templates=templates), _Sender()
    database.queue_waiting()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _queue(database, sender)

    assert result == ()
    assert sender.sent == []
    assert {row["whatsapp_sent_at"] for row in database.notices} == {None}
    lines = [record for record in caplog.records if record.name == LOGGER]
    assert len(lines) == 1
    assert "no active template" in lines[0].getMessage()


def test_a_timeout_with_no_template_is_a_line_in_the_log_too(caplog):
    database, sender = _Database(templates=[_template("queue_reminder")]), _Sender()
    database.reclaimed()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _timeout(database, sender) == ()

    assert sender.sent == []
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == [
        f"timeout_reminder: the channel {CHANNEL} has no active template for it; the page notices alone"
    ]


def test_a_template_without_exactly_one_parameter_is_not_used(caplog):
    database, sender = _Database(templates=[_template("queue_reminder", slot_count=2)]), _Sender()
    database.queue_waiting()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _queue(database, sender) == ()

    assert sender.sent == []
    assert "parameters" in caplog.text


def test_no_number_is_a_line_in_the_log_and_nothing_sent(caplog):
    database, sender = _Database(), _Sender()
    database.notice(NO_NUMBER, "queue_waiting")

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _queue(database, sender)

    assert _outcomes(result) == {NO_NUMBER: "no_number"}
    assert sender.sent == []
    assert database.sent_at(NO_NUMBER, "queue_waiting") == [None]
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert lines == [f"queue_reminder: supervisor {NO_NUMBER} has no number registered; the page notice alone"]


def test_a_channel_not_found_sends_nothing(channels, caplog):
    channels.clear()
    database, sender = _Database(), _Sender()
    database.queue_waiting()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _queue(database, sender) == ()

    assert sender.sent == []
    assert {row["whatsapp_sent_at"] for row in database.notices} == {None}
    assert "not found" in caplog.text


def test_a_channel_that_cannot_be_read_sends_nothing(monkeypatch):
    def unreadable(number):
        raise resolve.ChannelUnavailable("cannot read")

    monkeypatch.setattr(resolve, "find_channel", unreadable)
    database, sender = _Database(), _Sender()
    database.queue_waiting()

    assert _queue(database, sender) == ()
    assert sender.sent == []


def test_another_tenants_group_or_channel_sends_nothing():
    database, sender = _Database(), _Sender()
    database.groups[GROUP]["tenant_id"] = OTHER_TENANT
    database.queue_waiting()

    assert _queue(database, sender) == ()

    database.groups[GROUP]["tenant_id"] = TENANT
    database.channels[CHANNEL]["tenant_id"] = OTHER_TENANT
    assert _queue(database, sender) == ()
    assert sender.sent == []


def test_a_round_ended_without_a_group_has_no_name_to_send(caplog):
    database, sender = _Database(), _Sender()
    database.reclaimed()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _timeout(database, sender, result=_reclaimed(group_id=None, ended=True)) == ()

    assert sender.sent == []
    assert database.statements == []
    assert "no group" in caplog.text


# -- a failed send: not tried again, not raised, assignment untouched --------------------------------


def _refused(status):
    response = httpx.Response(status, request=httpx.Request("POST", "https://graph.facebook.com/v20.0/x/messages"))
    return whatsapp.WhatsAppSendError("WhatsApp refused a template message", status_code=status, response=response)


@pytest.mark.parametrize(
    "failure, outcome, marked",
    [
        (_refused(400), "failed", False),
        (whatsapp.ChannelUnavailable("no channel"), "failed", False),
        (_refused(500), "unknown", True),
        (httpx.ReadTimeout("timed out"), "unknown", True),
        (RuntimeError("anything else"), "unknown", True),
    ],
    ids=["refused", "channel_unavailable", "meta_failed", "timeout", "anything_else"],
)
def test_a_failed_send_is_not_tried_again_nor_raised(failure, outcome, marked, caplog):
    database, sender = _Database(), _Sender(failure)
    database.notice(SUPERVISOR, "queue_waiting")

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _queue(database, sender)

    assert _outcomes(result) == {SUPERVISOR: outcome}
    assert len(sender.sent) == 1
    # Not sent at all: the mark is taken off; maybe sent: it stays.
    assert database.sent_at(SUPERVISOR, "queue_waiting") == [NOW if marked else None]
    assert SUPERVISOR_NUMBER not in caplog.text
    assert "not tried again" in caplog.text or "was not sent" in caplog.text


def test_one_supervisors_failure_does_not_stop_the_next():
    database = _Database()
    database.queue_waiting()
    calls = []

    def flaky(payload, channel):
        calls.append(payload["to"])
        if len(calls) == 1:
            raise _refused(400)

    result = _queue(database, flaky)

    assert _outcomes(result) == {SUPERVISOR: "failed", STAFF: "sent", NO_NUMBER: "no_number"}
    assert calls == [SUPERVISOR_NUMBER, STAFF_NUMBER]


@pytest.mark.parametrize(
    "fail_on",
    ["FROM agent_group", "FROM workbench_account", "SELECT MAX(whatsapp_sent_at)", "SET whatsapp_sent_at = :now"],
)
def test_a_database_error_is_logged_not_raised(fail_on, caplog):
    database, sender = _Database(), _Sender()
    database.queue_waiting()
    database.fail_on = fail_on

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _queue(database, sender)

    assert sender.sent == []
    if fail_on == "FROM agent_group":
        assert result == ()
    elif fail_on == "FROM workbench_account":
        assert all(reminder.outcome == "unavailable" for reminder in result)
    else:
        # The one with no number is turned away before the statement that fails.
        assert _outcomes(result) == {SUPERVISOR: "unavailable", STAFF: "unavailable", NO_NUMBER: "no_number"}
    assert "cannot" in caplog.text


def test_an_error_taking_the_mark_off_is_logged_not_raised(caplog):
    database = _Database()
    database.notice(SUPERVISOR, "queue_waiting")

    def refuse_then_break(payload, channel):
        database.fail_on = "SET whatsapp_sent_at = NULL"
        raise _refused(400)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _queue(database, refuse_then_break)

    assert _outcomes(result) == {SUPERVISOR: "failed"}
    assert "stays marked" in caplog.text


def test_reminding_touches_no_assignment_and_sends_in_no_transaction():
    database = _Database()
    database.queue_waiting()
    open_at_send = []
    begun = []

    class _Watched(_Engine):
        def begin(self):
            inner = super().begin()

            class _Tracked:
                def __enter__(self):
                    begun.append(True)
                    return inner.__enter__()

                def __exit__(self, *exc):
                    begun.pop()
                    return inner.__exit__(*exc)

            return _Tracked()

    def send(payload, channel):
        open_at_send.append(bool(begun))

    reminders.queue_reminder(
        _Watched(database), tenant_id=TENANT, channel_id=CHANNEL, group_id=GROUP,
        conversation_id=CONVERSATION, now=NOW, send=send,
    )

    assert open_at_send == [False, False]
    for statement in database.statements:
        assert statement.startswith("SELECT") or statement.startswith("UPDATE workbench_notice")
        assert "customer_conversation SET" not in statement and "assignment" not in statement


# -- the arguments ----------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [True, "7", None])
def test_ids_must_be_ints(bad):
    with pytest.raises(TypeError):
        reminders.queue_reminder(
            _Engine(_Database()), tenant_id=TENANT, channel_id=CHANNEL, group_id=bad, now=NOW, send=_Sender()
        )


def test_the_moment_is_a_naive_datetime():
    with pytest.raises(TypeError):
        reminders.queue_reminder(
            _Engine(_Database()), tenant_id=TENANT, channel_id=CHANNEL, group_id=GROUP, now="2026-12-16"
        )


def test_the_moment_is_cut_to_the_millisecond_to_find_the_notices():
    database, sender = _Database(), _Sender()
    database.queue_waiting()

    _queue(database, sender, now=NOW + timedelta(microseconds=456))

    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]


def test_the_default_sender_is_whatsapps(monkeypatch):
    sent = []
    monkeypatch.setattr(whatsapp, "send_raw", lambda payload, channel=None: sent.append((payload, channel)))
    database = _Database()
    database.notice(SUPERVISOR, "queue_waiting")

    reminders.queue_reminder(
        _Engine(database), tenant_id=TENANT, channel_id=CHANNEL, group_id=GROUP, conversation_id=CONVERSATION, now=NOW
    )

    assert [(payload["to"], channel) for payload, channel in sent] == [(SUPERVISOR_NUMBER, SENDING_CHANNEL)]
