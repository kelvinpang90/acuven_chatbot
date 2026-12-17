"""WhatsApp reminders to supervisors and their five-minute limit, without a database (CHAT-TASK-060, CHAT-TASK-061).

DESIGN_WORKBENCH.md 0.4 section 10, D-15 and D-16: which notices are claimed
in the transaction that writes them, that the one parameter is the group's
name, that a supervisor gets at most one in five minutes and that one that
cannot be sent takes no place, that a missing template or number is a line
in the log, and that a failed send is neither tried again nor raised, its
mark taken off when nothing was sent. A stand-in connection keeps the rows
the module reads and writes; a stand-in sender plays Meta. Numbers are
plainly examples.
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

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
TENANT = 1
OTHER_TENANT = 2
CHANNEL = 3
OTHER_CHANNEL = 4
PHONE_NUMBER_ID = "100200300"
GROUP_NAME = "售后"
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

    def __iter__(self):
        return iter(self._rows)


class _Database:
    """The rows the module reads and writes, and every statement it ran; also the connection."""

    def __init__(self, *, accounts=None, templates=None):
        self.accounts = _accounts() if accounts is None else accounts
        self.channels = {CHANNEL: {"tenant_id": TENANT, "phone_number_id": PHONE_NUMBER_ID}}
        self.templates = (
            [_template("queue_reminder"), _template("timeout_reminder")] if templates is None else templates
        )
        self.notices: list[dict] = []
        self.statements: list[str] = []
        self.fail_on: str | None = None

    def notice(self, account_id, kind="queue_waiting", *, sent_at=None):
        row = {"id": 1000 + len(self.notices), "account_id": account_id, "kind": kind, "whatsapp_sent_at": sent_at}
        self.notices.append(row)
        return row["id"]

    def event(self, purpose="queue_reminder", accounts=(SUPERVISOR, STAFF, NO_NUMBER), *, at=NOW, **more):
        """A page notice to each of `accounts`, as followup writes them, and its event."""
        kind = reminders.NOTICE_OF[purpose]
        written = tuple((self.notice(account_id, kind), account_id) for account_id in accounts)
        values = {"channel_id": CHANNEL, "group_name": GROUP_NAME, **more}
        return reminders.Event(purpose, values["channel_id"], values["group_name"], at, written)

    def sent_at(self, account_id, kind=None):
        return [
            row["whatsapp_sent_at"]
            for row in self.notices
            if row["account_id"] == account_id and kind in (None, row["kind"])
        ]

    def execute(self, statement, params=None):
        text = " ".join(str(statement).split())
        self.statements.append(text)
        params = params or {}
        if self.fail_on is not None and self.fail_on in text:
            raise sa.exc.OperationalError(text, {}, Exception("the server has gone away"))
        if "FROM workbench_account" in text:
            assert text.endswith("FOR SHARE")
            rows = [row for _, row in sorted(self.accounts.items()) if row["tenant_id"] == params["tenant_id"]]
            return _Result(rows)
        if text.startswith("SELECT whatsapp_sent_at FROM workbench_notice"):
            assert text.endswith("FOR SHARE")
            sent = [
                row["whatsapp_sent_at"]
                for row in self.notices
                if row["account_id"] == params["account_id"] and row["whatsapp_sent_at"] is not None
            ]
            return _Result(scalar=max(sent, default=None))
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
        if text.startswith("UPDATE workbench_notice SET whatsapp_sent_at = :at"):
            hit = [row for row in self.notices if row["id"] == params["id"] and row["whatsapp_sent_at"] is None]
            for row in hit:
                row["whatsapp_sent_at"] = params["at"]
            return _Result(rowcount=len(hit))
        if text.startswith("UPDATE workbench_notice SET whatsapp_sent_at = NULL"):
            hit = [
                row for row in self.notices if row["id"] == params["id"] and row["whatsapp_sent_at"] == params["at"]
            ]
            for row in hit:
                row["whatsapp_sent_at"] = None
            return _Result(rowcount=len(hit))
        raise AssertionError(f"unexpected statement: {text}")


class _Engine:
    """Opens a transaction on the stand-in database, and counts those open."""

    def __init__(self, database):
        self.database = database
        self.open = 0
        self.begun = 0

    def begin(self):
        engine = self

        class _Begun:
            def __enter__(self):
                engine.open += 1
                engine.begun += 1
                return engine.database

            def __exit__(self, *exc):
                engine.open -= 1
                return False

        return _Begun()


class _Sender:
    """Plays Meta: records each message, or raises `failure` once for every send."""

    def __init__(self, failure=None, engine=None):
        self.sent: list[tuple[dict, resolve.ResolvedChannel]] = []
        self.failure = failure
        self.engine = engine
        self.open_at_send: list[int] = []

    def __call__(self, payload, channel):
        self.sent.append((payload, channel))
        if self.engine is not None:
            self.open_at_send.append(self.engine.open)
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


def _claim(database, *events):
    return reminders.claim(database, tenant_id=TENANT, events=events)


def _send(database, claims, sender, engine=None):
    return reminders.send_claimed(engine or _Engine(database), claims, send=sender)


def _claimed(claims):
    return [(claimed.purpose, claimed.account_id) for claimed in claims]


def _outcomes(result):
    return {reminder.account_id: reminder.outcome for reminder in result}


# -- who gets which template, and with what ----------------------------------------------------


def test_queue_reminder_goes_to_enabled_supervisors_with_a_number_with_the_group_name_alone():
    database, sender = _Database(), _Sender()

    claims = _claim(database, database.event())
    result = _send(database, claims, sender)

    assert _claimed(claims) == [("queue_reminder", SUPERVISOR), ("queue_reminder", STAFF)]
    assert _outcomes(result) == {SUPERVISOR: "sent", STAFF: "sent"}
    assert sender.numbers == [SUPERVISOR_NUMBER, STAFF_NUMBER]
    for payload, channel in sender.sent:
        assert channel is SENDING_CHANNEL
        assert payload["type"] == "template"
        assert payload["template"] == {
            "name": "acuven_queue_reminder",
            "language": {"code": "zh_CN"},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": GROUP_NAME}]}],
        }
    assert database.sent_at(SUPERVISOR) == [NOW]
    assert database.sent_at(STAFF) == [NOW]
    assert database.sent_at(NO_NUMBER) == [None]


def test_timeout_reminder_goes_with_its_template():
    database, sender = _Database(), _Sender()

    claims = _claim(database, database.event("timeout_reminder"))
    _send(database, claims, sender)

    assert _claimed(claims) == [("timeout_reminder", SUPERVISOR), ("timeout_reminder", STAFF)]
    for payload, _ in sender.sent:
        assert payload["template"]["name"] == "acuven_timeout_reminder"
        assert payload["template"]["components"] == [
            {"type": "body", "parameters": [{"type": "text", "text": GROUP_NAME}]}
        ]


def test_the_claim_is_written_with_the_notices_moment():
    database = _Database()
    later = NOW + timedelta(seconds=3)

    _claim(database, database.event(accounts=(SUPERVISOR,), at=later))

    assert database.sent_at(SUPERVISOR) == [later]


@pytest.mark.parametrize("purpose", ["queue_reminder", "timeout_reminder"])
def test_a_reminder_carries_no_customer_number_name_or_text(purpose, caplog):
    database, sender = _Database(), _Sender()

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        claims = _claim(database, database.event(purpose))
        _send(database, claims, sender)

    assert sender.sent
    for payload, _ in sender.sent:
        [component] = payload["template"]["components"]
        assert [parameter["text"] for parameter in component["parameters"]] == [GROUP_NAME]
        written = json.dumps(payload, ensure_ascii=False)
        assert CUSTOMER not in written and CUSTOMER_TEXT not in written
    for number in (SUPERVISOR_NUMBER, STAFF_NUMBER):
        assert number not in caplog.text
    for claimed in claims:
        assert claimed.number not in repr(claimed)


def test_a_disabled_supervisor_an_agent_or_another_tenants_account_gets_none():
    accounts = _accounts()
    accounts[STAFF] = _account(STAFF, number=STAFF_NUMBER, tenant_id=OTHER_TENANT)
    database = _Database(accounts=accounts)

    claims = _claim(database, database.event(accounts=(DISABLED, AGENT, STAFF, SUPERVISOR)))

    assert _claimed(claims) == [("queue_reminder", SUPERVISOR)]


def test_a_supervisor_past_their_expiry_at_the_notices_moment_gets_none():
    accounts = _accounts()
    accounts[STAFF] = _account(STAFF, number=STAFF_NUMBER, expires_at=NOW)
    database = _Database(accounts=accounts)

    assert _claimed(_claim(database, database.event(accounts=(STAFF,)))) == []


def test_events_with_no_notices_read_nothing():
    database = _Database()

    assert _claim(database, reminders.Event("queue_reminder", CHANNEL, GROUP_NAME, NOW, ())) == ()
    assert database.statements == []


# -- at most one in five minutes (D-15) ----------------------------------------------------------


@pytest.mark.parametrize(
    "since, claimed",
    [
        (timedelta(minutes=5) - timedelta(milliseconds=1), False),
        (timedelta(minutes=1), False),
        (timedelta(0), False),
        (timedelta(minutes=5), True),
        (timedelta(minutes=30), True),
    ],
    ids=["a_moment_short", "a_minute", "the_same_moment", "five_minutes_exactly", "half_an_hour"],
)
def test_a_supervisor_gets_at_most_one_in_five_minutes(since, claimed):
    database = _Database()
    database.notice(SUPERVISOR, "reply_timeout", sent_at=NOW - since)

    claims = _claim(database, database.event(accounts=(SUPERVISOR,)))

    assert _claimed(claims) == ([("queue_reminder", SUPERVISOR)] if claimed else [])
    assert database.sent_at(SUPERVISOR, "queue_waiting") == [NOW if claimed else None]


def test_one_claim_holds_back_the_supervisors_next_in_the_same_call_and_each_supervisor_is_on_their_own():
    database = _Database()
    database.notice(STAFF, "reply_timeout", sent_at=NOW - timedelta(minutes=1))

    claims = _claim(
        database,
        database.event("timeout_reminder", accounts=(SUPERVISOR, STAFF)),
        database.event("queue_reminder", accounts=(SUPERVISOR, STAFF)),
    )

    # The timeout first; the queue's is held back. STAFF had one a minute ago.
    assert _claimed(claims) == [("timeout_reminder", SUPERVISOR)]
    assert database.sent_at(SUPERVISOR, "queue_waiting") == [None]


def test_a_reminder_that_cannot_be_sent_takes_no_place():
    database = _Database(templates=[_template("queue_reminder")])

    claims = _claim(
        database,
        # No timeout template on the channel: the queue's goes in its place.
        database.event("timeout_reminder", accounts=(SUPERVISOR,)),
        database.event("queue_reminder", accounts=(SUPERVISOR,)),
    )

    assert _claimed(claims) == [("queue_reminder", SUPERVISOR)]


def test_a_group_with_no_name_takes_no_place():
    database = _Database()

    claims = _claim(
        database,
        database.event("timeout_reminder", accounts=(SUPERVISOR,), group_name=None),
        database.event("queue_reminder", accounts=(SUPERVISOR,)),
    )

    assert _claimed(claims) == [("queue_reminder", SUPERVISOR)]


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
        [_template("queue_reminder", channel_id=OTHER_CHANNEL)],
        [_template("agent_reply")],
    ],
    ids=["none", "the_other_reminder", "disabled", "another_channel", "agent_reply"],
)
def test_no_template_for_the_purpose_is_a_line_in_the_log_and_nothing_claimed(templates, caplog):
    database = _Database(templates=templates)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        claims = _claim(database, database.event())

    assert claims == ()
    assert {row["whatsapp_sent_at"] for row in database.notices} == {None}
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert lines == [f"queue_reminder: the channel {CHANNEL} has no active template for it; the page notices alone"]


def test_a_template_without_exactly_one_parameter_is_not_used(caplog):
    database = _Database(templates=[_template("queue_reminder", slot_count=2)])

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _claim(database, database.event()) == ()

    assert "parameters" in caplog.text


def test_no_number_is_a_line_in_the_log(caplog):
    database = _Database()

    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _claim(database, database.event(accounts=(NO_NUMBER,))) == ()

    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert lines == [f"queue_reminder: supervisor {NO_NUMBER} has no number registered; the page notice alone"]


def test_another_tenants_channel_is_not_used():
    database = _Database()
    database.channels[CHANNEL]["tenant_id"] = OTHER_TENANT

    assert _claim(database, database.event()) == ()


def test_a_database_error_while_claiming_is_raised_for_the_caller_to_roll_back():
    database = _Database()
    database.fail_on = "SET whatsapp_sent_at = :at"

    with pytest.raises(sa.exc.OperationalError):
        _claim(database, database.event())


# -- sending, after the commit ---------------------------------------------------------------------


def test_sending_is_in_no_transaction():
    database = _Database()
    engine = _Engine(database)
    sender = _Sender(engine=engine)
    claims = _claim(database, database.event())

    _send(database, claims, sender, engine)

    assert sender.open_at_send == [0, 0]
    assert engine.begun == 0


def _refused(status):
    response = httpx.Response(status, request=httpx.Request("POST", "https://graph.facebook.com/v20.0/x/messages"))
    return whatsapp.WhatsAppSendError("WhatsApp refused a template message", status_code=status, response=response)


@pytest.mark.parametrize(
    "failure, outcome, marked",
    [
        (_refused(400), "failed", False),
        (whatsapp.ChannelUnavailable("no channel"), "failed", False),
        (httpx.ConnectError("cannot connect"), "failed", False),
        (_refused(500), "unknown", True),
        (httpx.ReadTimeout("timed out"), "unknown", True),
        (RuntimeError("anything else"), "unknown", True),
    ],
    ids=["refused", "channel_unavailable", "not_connected", "meta_failed", "timeout", "anything_else"],
)
def test_a_failed_send_is_not_tried_again_nor_raised(failure, outcome, marked, caplog):
    database, sender = _Database(), _Sender(failure)
    claims = _claim(database, database.event(accounts=(SUPERVISOR,)))

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _send(database, claims, sender)

    assert _outcomes(result) == {SUPERVISOR: outcome}
    assert len(sender.sent) == 1
    # Not sent at all: the mark is taken off, and the next one may go; maybe sent: it stays.
    assert database.sent_at(SUPERVISOR) == [NOW if marked else None]
    assert SUPERVISOR_NUMBER not in caplog.text
    assert "not tried again" in caplog.text


@pytest.mark.parametrize("found", ["none", "unreadable"])
def test_a_channel_not_to_be_had_sends_nothing_and_takes_the_mark_off(found, monkeypatch, caplog):
    def unreadable(number):
        raise resolve.ChannelUnavailable("cannot read")

    monkeypatch.setattr(resolve, "find_channel", (lambda number: None) if found == "none" else unreadable)
    database, sender = _Database(), _Sender()
    claims = _claim(database, database.event())

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _send(database, claims, sender)

    assert _outcomes(result) == {SUPERVISOR: "failed", STAFF: "failed"}
    assert sender.sent == []
    assert {row["whatsapp_sent_at"] for row in database.notices} == {None}
    assert "nothing sent" in caplog.text


def test_one_supervisors_failure_does_not_stop_the_next():
    database = _Database()
    calls = []

    def flaky(payload, channel):
        calls.append(payload["to"])
        if len(calls) == 1:
            raise _refused(400)

    result = _send(database, _claim(database, database.event()), flaky)

    assert _outcomes(result) == {SUPERVISOR: "failed", STAFF: "sent"}
    assert calls == [SUPERVISOR_NUMBER, STAFF_NUMBER]


def test_an_error_taking_the_mark_off_is_logged_not_raised(caplog):
    database = _Database()
    claims = _claim(database, database.event(accounts=(SUPERVISOR,)))

    def refuse_then_break(payload, channel):
        database.fail_on = "SET whatsapp_sent_at = NULL"
        raise _refused(400)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        result = _send(database, claims, refuse_then_break)

    assert _outcomes(result) == {SUPERVISOR: "failed"}
    assert "stays marked" in caplog.text


def test_sending_touches_nothing_but_the_marks_it_takes_off():
    database = _Database()
    claims = _claim(database, database.event())
    database.statements.clear()

    _send(database, claims, _Sender(_refused(400)))

    assert database.statements
    for statement in database.statements:
        assert statement.startswith("UPDATE workbench_notice SET whatsapp_sent_at = NULL")


def test_the_default_sender_is_whatsapps(monkeypatch):
    sent = []
    monkeypatch.setattr(whatsapp, "send_raw", lambda payload, channel=None: sent.append((payload, channel)))
    database = _Database()
    claims = _claim(database, database.event(accounts=(SUPERVISOR,)))

    reminders.send_claimed(_Engine(database), claims)

    assert [(payload["to"], channel) for payload, channel in sent] == [(SUPERVISOR_NUMBER, SENDING_CHANNEL)]
