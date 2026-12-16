"""Page notices, without a database (CHAT-TASK-059).

DESIGN_WORKBENCH.md 0.4 sections 5.10 and 10: who gets `queue_waiting`,
`reply_timeout` and `reclaimed_from_you`, the columns each is written with,
and that nothing is written, committed or rolled back here. A stand-in
connection plays the caller's; the notices against a database are in
test_workbench_notices_db.py. Numbers are plainly examples.
"""
from datetime import datetime, timedelta

import pytest

from app.workbench import notices
from app.workbench.bulk import GroupDeleted
from app.workbench.notices import Account, Notice
from app.workbench.timers import Reclaimed

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
TENANT = 1
GROUP = 7
CONVERSATION = 70
COLUMNS = {
    "tenant_id", "account_id", "kind", "customer_conversation_id", "group_id", "subject_account_id", "created_at",
}

AGENT = Account(11, "agent")
SUPERVISOR = Account(21, "supervisor")
STAFF = Account(22, "supervisor", expires_at=NOW + timedelta(days=1))
DISABLED = Account(23, "supervisor", disabled_at=NOW - timedelta(days=1))
EXPIRED = Account(24, "supervisor", expires_at=NOW)
ACCOUNTS = (EXPIRED, STAFF, AGENT, DISABLED, SUPERVISOR)


def _reclaimed(account_id=AGENT.id, *, group_id=GROUP, ended=False) -> Reclaimed:
    return Reclaimed(
        tenant_id=TENANT,
        channel_id=3,
        conversation_id=CONVERSATION,
        round_no=2,
        account_id=account_id,
        group_id=group_id,
        ended=ended,
    )


def _deleted(**values) -> GroupDeleted:
    row = dict(default_group_id=GROUP, moved=(CONVERSATION,), queued_moved=1, default_queue_was_empty=True)
    return GroupDeleted(8, **{**row, **values})


# -- who is told -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "account, told",
    [
        (SUPERVISOR, True),
        (STAFF, True),
        (AGENT, False),
        (DISABLED, False),
        (EXPIRED, False),
        (Account(25, "supervisor", expires_at=NOW + timedelta(milliseconds=1)), True),
    ],
    ids=["supervisor", "staff_not_yet_expired", "agent", "disabled", "expired_at_the_moment", "a_moment_left"],
)
def test_only_enabled_supervisors_not_past_their_expiry_are_told(account, told):
    assert notices.notified(account, NOW) is told


def test_supervisors_are_listed_smallest_id_first_and_one_can_be_left_out():
    assert notices.supervisors(ACCOUNTS, NOW) == (SUPERVISOR.id, STAFF.id)
    assert notices.supervisors(ACCOUNTS, NOW, excluding=SUPERVISOR.id) == (STAFF.id,)
    assert notices.supervisors((AGENT, DISABLED, EXPIRED), NOW) == ()


# -- queue_waiting ---------------------------------------------------------------------------


def test_queue_waiting_goes_to_each_supervisor_about_the_group_and_the_conversation():
    rows = notices.queue_waiting_rows(
        ACCOUNTS, tenant_id=TENANT, group_id=GROUP, now=NOW + timedelta(microseconds=456), conversation_id=CONVERSATION
    )

    assert rows == [
        {
            "tenant_id": TENANT,
            "account_id": account,
            "kind": "queue_waiting",
            "customer_conversation_id": CONVERSATION,
            "group_id": GROUP,
            "subject_account_id": None,
            "created_at": NOW,
        }
        for account in (SUPERVISOR.id, STAFF.id)
    ]


def test_queue_waiting_without_a_conversation_names_the_group_alone():
    [row, _] = notices.queue_waiting_rows(ACCOUNTS, tenant_id=TENANT, group_id=GROUP, now=NOW)

    assert (row["customer_conversation_id"], row["group_id"]) == (None, GROUP)


def test_queue_waiting_with_no_supervisor_to_tell_is_nothing():
    assert notices.queue_waiting_rows((AGENT, DISABLED, EXPIRED), tenant_id=TENANT, group_id=GROUP, now=NOW) == []


@pytest.mark.parametrize(
    "values, waiting",
    [
        ({}, True),
        ({"default_queue_was_empty": False}, False),
        ({"queued_moved": 0}, False),
        ({"refused": "default_group", "moved": (), "queued_moved": 0}, False),
        ({"default_group_id": None, "moved": (), "queued_moved": 0}, False),
    ],
    ids=["was_empty", "had_some_already", "none_queued", "refused", "nothing_to_move"],
)
def test_a_deleted_group_tells_only_when_the_default_queue_was_empty_and_now_is_not(values, waiting):
    assert notices.queue_became_waiting(_deleted(**values)) is waiting


# -- a conversation taken back on time --------------------------------------------------------


def test_a_reclaim_tells_each_supervisor_and_the_colleague():
    rows = notices.reclaimed_rows(ACCOUNTS, _reclaimed(), NOW)

    about = {"tenant_id": TENANT, "customer_conversation_id": CONVERSATION, "group_id": GROUP, "created_at": NOW}
    assert rows == [
        {**about, "account_id": SUPERVISOR.id, "kind": "reply_timeout", "subject_account_id": AGENT.id},
        {**about, "account_id": STAFF.id, "kind": "reply_timeout", "subject_account_id": AGENT.id},
        {**about, "account_id": AGENT.id, "kind": "reclaimed_from_you", "subject_account_id": None},
    ]


def test_a_supervisor_taken_back_from_gets_reclaimed_from_you_alone():
    rows = notices.reclaimed_rows(ACCOUNTS, _reclaimed(SUPERVISOR.id), NOW)

    assert [(row["account_id"], row["kind"]) for row in rows] == [
        (STAFF.id, "reply_timeout"),
        (SUPERVISOR.id, "reclaimed_from_you"),
    ]


def test_a_round_that_ended_without_a_group_names_no_group():
    rows = notices.reclaimed_rows(ACCOUNTS, _reclaimed(group_id=None, ended=True), NOW)

    assert {row["group_id"] for row in rows} == {None}
    assert {row["customer_conversation_id"] for row in rows} == {CONVERSATION}


def test_a_reclaim_with_no_one_to_tell_is_nothing():
    assert notices.reclaimed_rows((DISABLED, EXPIRED), _reclaimed(), NOW) == []


def test_a_colleague_not_among_the_tenants_accounts_is_not_told():
    rows = notices.reclaimed_rows((SUPERVISOR,), _reclaimed(), NOW)

    assert [(row["account_id"], row["kind"]) for row in rows] == [(SUPERVISOR.id, "reply_timeout")]


def test_a_notice_holds_ids_and_a_moment_only():
    rows = [
        *notices.queue_waiting_rows(ACCOUNTS, tenant_id=TENANT, group_id=GROUP, now=NOW, conversation_id=CONVERSATION),
        *notices.reclaimed_rows(ACCOUNTS, _reclaimed(), NOW),
    ]

    for row in rows:
        assert set(row) == COLUMNS
        assert row["kind"] in notices.KINDS
        for column, value in row.items():
            if column == "kind":
                continue
            assert value is None or isinstance(value, (int, datetime)), column


# -- in the caller's transaction ---------------------------------------------------------------


class _Result:
    def __init__(self, rows=(), scalar=None):
        self._rows, self._scalar = list(rows), scalar

    def all(self):
        return self._rows

    def scalar(self):
        return self._scalar


class _Connection:
    """The caller's connection: answers the reads, records the writes, and refuses to end the transaction."""

    def __init__(self, accounts=ACCOUNTS, tenant_of=None):
        self.accounts = list(accounts)
        self.tenant_of = {GROUP: TENANT, CONVERSATION: TENANT} if tenant_of is None else tenant_of
        self.reads: list[str] = []
        self.inserted: list[dict] = []

    def execute(self, statement, params=None):
        text = str(statement)
        if text.startswith("INSERT INTO workbench_notice"):
            self.inserted.extend(params)
            return _Result()
        self.reads.append(text)
        if "FROM workbench_account" in text:
            assert params == {"tenant_id": TENANT}
            return _Result(rows=self.accounts)
        return _Result(scalar=self.tenant_of.get(params["id"]))

    def commit(self):  # pragma: no cover - failing is the point
        raise AssertionError("the caller's transaction is the caller's to commit")

    def rollback(self):  # pragma: no cover - failing is the point
        raise AssertionError("the caller's transaction is the caller's to roll back")


def test_queue_waiting_writes_in_the_callers_transaction():
    connection = _Connection()

    written = notices.queue_waiting(
        connection, tenant_id=TENANT, group_id=GROUP, now=NOW, conversation_id=CONVERSATION
    )

    assert written == (Notice(SUPERVISOR.id, "queue_waiting"), Notice(STAFF.id, "queue_waiting"))
    assert [row["account_id"] for row in connection.inserted] == [SUPERVISOR.id, STAFF.id]
    assert any("FOR SHARE" in read for read in connection.reads if "workbench_account" in read)


def test_reclaimed_writes_in_the_callers_transaction():
    connection = _Connection()

    written = notices.reclaimed(connection, _reclaimed(), now=NOW)

    assert written == (
        Notice(SUPERVISOR.id, "reply_timeout"),
        Notice(STAFF.id, "reply_timeout"),
        Notice(AGENT.id, "reclaimed_from_you"),
    )
    assert len(connection.inserted) == 3


def test_no_one_to_tell_writes_nothing():
    connection = _Connection(accounts=(AGENT, DISABLED))

    assert notices.queue_waiting(connection, tenant_id=TENANT, group_id=GROUP, now=NOW) == ()
    assert notices.reclaimed(_Connection(accounts=(DISABLED,)), _reclaimed(), now=NOW) == ()
    assert connection.inserted == []


def test_a_group_deleted_without_its_queue_becoming_waiting_reads_and_writes_nothing():
    connection = _Connection()

    assert notices.group_deleted(connection, _deleted(default_queue_was_empty=False), tenant_id=TENANT, now=NOW) == ()
    assert (connection.reads, connection.inserted) == ([], [])


def test_a_group_deleted_into_an_empty_queue_tells_about_the_default_group():
    connection = _Connection()

    written = notices.group_deleted(connection, _deleted(), tenant_id=TENANT, now=NOW)

    assert [notice.kind for notice in written] == ["queue_waiting", "queue_waiting"]
    assert {(row["group_id"], row["customer_conversation_id"]) for row in connection.inserted} == {(GROUP, None)}


@pytest.mark.parametrize("which", ["group", "conversation"])
def test_another_tenants_group_or_conversation_is_refused_before_anything_is_written(which):
    tenant_of = {GROUP: TENANT, CONVERSATION: TENANT}
    tenant_of[GROUP if which == "group" else CONVERSATION] = TENANT + 1
    connection = _Connection(tenant_of=tenant_of)

    with pytest.raises(ValueError):
        notices.queue_waiting(connection, tenant_id=TENANT, group_id=GROUP, now=NOW, conversation_id=CONVERSATION)
    with pytest.raises(ValueError):
        notices.reclaimed(connection, _reclaimed(), now=NOW)
    assert connection.inserted == []


@pytest.mark.parametrize("bad", [True, "7", None])
def test_ids_must_be_ints(bad):
    with pytest.raises(TypeError):
        notices.queue_waiting(_Connection(), tenant_id=TENANT, group_id=bad, now=NOW)


def test_the_moment_is_a_naive_datetime():
    with pytest.raises(TypeError):
        notices.queue_waiting(_Connection(), tenant_id=TENANT, group_id=GROUP, now="2026-12-16")
