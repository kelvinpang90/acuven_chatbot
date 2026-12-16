"""A channel switched off and a group deleted, without a database (CHAT-TASK-053).

DESIGN_WORKBENCH.md 0.4 section 6.3's 「渠道关掉分配」 and 「删除组」, R-9.7: what
each conversation comes to, the order the locks are taken in, and that
neither function commits or updates by channel or group. The operations
against a database, at the same time as others, are in
test_workbench_bulk_db.py.
"""
import inspect
import re
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.workbench import bulk, rounds
from app.workbench.rounds import Conversation, Event

NOW = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
DAY = timedelta(hours=24)


def _customer(**values) -> Conversation:
    row = dict(
        state="requested",
        via="customer",
        since=MORNING,
        expires_at=MORNING + DAY,
        round_no=3,
        round_origin="customer",
        group_id=7,
    )
    return Conversation(**{**row, **values})


GROUPING = _customer(group_id=None, grouping_due_at=NOW + timedelta(minutes=1), menu_options=(1, 2))
QUEUED = _customer(queued_at=MORNING)
ASSIGNED = _customer(
    state="human", last_human_at=MORNING, assignee_id=11, assigned_at=MORNING, reply_due_at=NOW + timedelta(minutes=5),
    round_last_replier_id=11, last_agent_id=12,
)
PHONE = _customer(state="human", last_human_at=MORNING, phone_touched=True, round_last_replier_id=13)
UNASSIGNED_ROUND = Conversation(
    state="human", via="workbench", since=MORNING, last_human_at=MORNING, expires_at=NOW + timedelta(hours=1),
    round_no=2, last_agent_id=12,
)


# -- a channel switched off ------------------------------------------------------------------


@pytest.mark.parametrize(
    "row, last_agent, account, group",
    [
        (GROUPING, None, None, None),
        (QUEUED, None, None, 7),
        (ASSIGNED, 11, 11, 7),
        (PHONE, 13, None, 7),
        (UNASSIGNED_ROUND, 12, None, None),
    ],
    ids=["grouping", "queued", "assigned", "phone", "no_origin"],
)
def test_a_round_going_on_is_left_with_the_colleagues(row, last_agent, account, group):
    outcome = bulk.switched_off(row, NOW)

    assert outcome.refused is None and not outcome.choose
    assert outcome.row == Conversation(
        state=row.state,
        via=row.via,
        since=row.since,
        last_human_at=row.last_human_at,
        expires_at=NOW + DAY,
        round_no=row.round_no,
        last_agent_id=last_agent,
    )
    assert outcome.events == (
        Event("unassigned", row.round_no, "system", from_account_id=account, from_group_id=group, reason="switch_off"),
    )


def test_the_expiry_is_now_plus_a_day_even_when_it_was_later():
    row = _customer(queued_at=MORNING, expires_at=NOW + timedelta(days=3))
    assert bulk.switched_off(row, NOW).row.expires_at == NOW + DAY


def test_a_held_round_keeps_its_expiry():
    held = replace(PHONE, hold=True, expires_at=NOW + timedelta(days=30))
    outcome = bulk.switched_off(held, NOW)
    assert outcome.row.hold and outcome.row.expires_at == held.expires_at
    assert outcome.events[0].kind == "unassigned"


def test_a_lapsed_round_is_ended_not_given_more_time():
    lapsed = _customer(state="human", last_human_at=MORNING, expires_at=NOW, phone_touched=True, round_last_replier_id=13)
    outcome = bulk.switched_off(lapsed, NOW)
    assert outcome.row == Conversation(round_no=3, last_agent_id=13)
    assert outcome.events == (Event("round_ended", 3, "system", reason="idle_expired"),)


def test_a_day_in_the_queue_is_ended():
    old = _customer(queued_at=NOW - DAY, expires_at=NOW - timedelta(hours=1))
    outcome = bulk.switched_off(old, NOW)
    assert outcome.row == Conversation(round_no=3)
    assert outcome.events == (Event("round_ended", 3, "system", reason="queue_expired"),)
    # A millisecond short of the day: still waiting, and left with the colleagues.
    young = _customer(queued_at=NOW - DAY + timedelta(milliseconds=1))
    assert bulk.switched_off(young, NOW).events[0].kind == "unassigned"


def test_one_past_its_first_reply_is_still_going_on():
    due = _customer(
        state="requested", assignee_id=11, assigned_at=MORNING, reply_due_at=NOW - timedelta(minutes=1),
        expires_at=NOW - timedelta(minutes=1),
    )
    outcome = bulk.switched_off(due, NOW)
    assert outcome.events[0].kind == "unassigned" and outcome.row.expires_at == NOW + DAY


def test_a_conversation_with_the_ai_is_no_round():
    outcome = bulk.switched_off(Conversation(round_no=4, last_agent_id=12), NOW)
    assert outcome.refused == rounds.NO_ROUND and outcome.events == ()


# -- a group deleted ---------------------------------------------------------------------------


@pytest.mark.parametrize("row", [QUEUED, ASSIGNED, PHONE], ids=["queued", "assigned", "phone"])
def test_a_conversation_goes_to_the_default_group_as_it_was(row):
    outcome = bulk.regrouped(row, NOW, group_id=7, default_group_id=5, actor_id=21)
    assert outcome.row == replace(row, group_id=5)
    assert outcome.events == (
        Event("group_set", 3, "supervisor", 21, from_group_id=7, to_group_id=5, reason="group_deleted"),
    )
    assert not outcome.choose


@pytest.mark.parametrize(
    "row, reason",
    [
        (_customer(queued_at=NOW - DAY), "queue_expired"),
        (_customer(state="human", last_human_at=MORNING, expires_at=NOW, phone_touched=True), "idle_expired"),
    ],
)
def test_a_round_over_is_ended_not_moved(row, reason):
    outcome = bulk.regrouped(row, NOW, group_id=7, default_group_id=5, actor_id=21)
    assert outcome.row.state == "ai" and outcome.row.group_id is None
    assert [(event.kind, event.reason) for event in outcome.events] == [("round_ended", reason)]


# -- the order of the locks, on a connection that records ---------------------------------------


class _Result:
    def __init__(self, rows):
        self.rows = rows

    def scalar(self):
        return next(iter(self.rows[0].values())) if self.rows else None

    def scalar_one(self):
        return self.scalar()

    def first(self):
        return _Row(self.rows[0]) if self.rows else None

    def all(self):
        return [_Row(row) for row in self.rows]

    def mappings(self):
        return self

    def __iter__(self):
        return iter(self.rows)


class _Row(dict):
    def __getattr__(self, name):
        return self[name]


class _Connection:
    """Answers each statement by the first pattern it matches; records every one."""

    def __init__(self, answers):
        self.answers = answers
        self.sent = []

    def execute(self, statement, params=None):
        text = " ".join(str(statement).split())
        self.sent.append(text)
        for pattern, rows in self.answers:
            if re.search(pattern, text):
                return _Result(rows)
        return _Result([])

    def commit(self):  # pragma: no cover - the test fails if it is called
        raise AssertionError("committed")

    def rollback(self):  # pragma: no cover
        raise AssertionError("rolled back")


def _conversation_row(**values) -> dict:
    row = {column: None for column in (
        "via", "since", "last_human_at", "expires_at", "round_origin", "group_id", "grouping_due_at",
        "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at", "round_last_replier_id",
        "last_agent_id",
    )}
    return {**row, "id": 40, "state": "ai", "hold": 0, "round_no": 0, "phone_touched": 0, **values}


def _index(sent, pattern) -> int:
    return next(index for index, text in enumerate(sent) if re.search(pattern, text))


def test_switching_off_locks_in_the_order_and_clears_the_switch_first():
    queued = _conversation_row(
        state="requested", via="customer", since=MORNING, expires_at=MORNING + DAY, round_no=1,
        round_origin="customer", group_id=7, queued_at=MORNING,
    )
    connection = _Connection([
        (r"^SELECT tenant_id FROM channel", [{"tenant_id": 1}]),
        (r"COUNT\(\*\) FROM assignment_settings", [{"count": 1}]),
        (r"FROM assignment_settings .* FOR UPDATE", [{"tenant_id": 1, "default_group_id": 7}]),
        (r"FROM channel WHERE id = .* FOR UPDATE", [{"id": 3, "tenant_id": 1, "assignment_enabled": 1}]),
        (r"FROM customer_conversation FORCE INDEX", [queued]),
    ])

    result = bulk.switch_off(connection, tenant_id=1, channel_id=3, now=NOW)

    assert result.done and result.changed and result.unassigned == (40,)
    sent = connection.sent
    order = [
        _index(sent, r"FROM assignment_settings .* FOR UPDATE$"),
        _index(sent, r"FROM tenant WHERE id = .* FOR SHARE$"),
        _index(sent, r"FROM channel WHERE id = .* FOR UPDATE$"),
        _index(sent, r"^UPDATE channel SET assignment_enabled = 0"),
        _index(sent, r"FROM customer_conversation FORCE INDEX \(uq_customer_conversation_channel_id_customer_ref\)"),
        _index(sent, r"^UPDATE customer_conversation .* WHERE id = "),
    ]
    assert order == sorted(order)
    assert not any(re.search(r"FROM tenant\b.*FOR UPDATE", text) for text in sent)


def test_switching_off_a_channel_off_already_changes_nothing():
    connection = _Connection([
        (r"^SELECT tenant_id FROM channel", [{"tenant_id": 1}]),
        (r"COUNT\(\*\) FROM assignment_settings", [{"count": 1}]),
        (r"FROM channel WHERE id = .* FOR UPDATE", [{"id": 3, "tenant_id": 1, "assignment_enabled": 0}]),
    ])
    result = bulk.switch_off(connection, tenant_id=1, channel_id=3, now=NOW)
    assert result.done and not result.changed
    assert not any(text.startswith(("UPDATE", "INSERT")) for text in connection.sent)


def test_another_tenants_channel_is_not_found_and_nothing_is_locked():
    connection = _Connection([(r"^SELECT tenant_id FROM channel", [{"tenant_id": 2}])])
    assert bulk.switch_off(connection, tenant_id=1, channel_id=3, now=NOW).refused == bulk.CHANNEL_NOT_FOUND
    assert connection.sent == ["SELECT tenant_id FROM channel WHERE id = :id"]


def test_deleting_a_group_locks_in_the_order_and_never_the_channel():
    queued = _conversation_row(
        state="requested", via="customer", since=MORNING, expires_at=MORNING + DAY, round_no=1,
        round_origin="customer", group_id=8, queued_at=MORNING,
    )
    connection = _Connection([
        (r"^SELECT tenant_id FROM agent_group", [{"tenant_id": 1}]),
        (r"COUNT\(\*\) FROM assignment_settings", [{"count": 1}]),
        (r"FROM assignment_settings .* FOR UPDATE", [{"tenant_id": 1, "default_group_id": 7}]),
        (r"group_id = :group_id ORDER BY id FOR UPDATE", [queued]),
        (r"FROM agent_group WHERE id = .* FOR UPDATE", [{"id": 8, "tenant_id": 1, "deleted_at": None}]),
    ])

    result = bulk.delete_group(connection, tenant_id=1, group_id=8, actor_id=21, now=NOW)

    assert result.done and result.moved == (40,) and result.queued_moved == 1 and result.default_queue_was_empty
    sent = connection.sent
    order = [
        _index(sent, r"FROM assignment_settings .* FOR UPDATE$"),
        _index(sent, r"FROM tenant WHERE id = .* FOR SHARE$"),
        _index(sent, r"FORCE INDEX \(idx_customer_conversation_group_id\) .* FOR UPDATE$"),
        _index(sent, r"FROM agent_group WHERE id = .* FOR UPDATE$"),
        _index(sent, r"FROM conversation_category .* FOR SHARE$"),
        _index(sent, r"^UPDATE customer_conversation .* WHERE id = "),
        _index(sent, r"^UPDATE agent_group SET deleted_at"),
    ]
    assert order == sorted(order)
    assert not any(re.search(r"\bchannel\b", text) for text in sent)


@pytest.mark.parametrize(
    "group, default, categories, conversations, refused",
    [
        ({"id": 8, "tenant_id": 1, "deleted_at": MORNING}, 7, [], [], bulk.GROUP_NOT_FOUND),
        ({"id": 8, "tenant_id": 1, "deleted_at": None}, 8, [], [], bulk.DEFAULT_GROUP),
        ({"id": 8, "tenant_id": 1, "deleted_at": None}, 7, [{"id": 2}], [], bulk.GROUP_HAS_CATEGORIES),
        ({"id": 8, "tenant_id": 1, "deleted_at": None}, None, [], [_conversation_row(group_id=8)], bulk.NO_DEFAULT_GROUP),
    ],
    ids=["deleted", "default", "categories", "no_default"],
)
def test_a_refused_deletion_writes_nothing(group, default, categories, conversations, refused):
    connection = _Connection([
        (r"^SELECT tenant_id FROM agent_group", [{"tenant_id": 1}]),
        (r"COUNT\(\*\) FROM assignment_settings", [{"count": 1}]),
        (r"FROM assignment_settings .* FOR UPDATE", [{"tenant_id": 1, "default_group_id": default}]),
        (r"group_id = :group_id ORDER BY id FOR UPDATE", conversations),
        (r"FROM agent_group WHERE id = .* FOR UPDATE", [group]),
        (r"FROM conversation_category", categories),
    ])
    result = bulk.delete_group(connection, tenant_id=1, group_id=8, actor_id=21, now=NOW)
    assert result.refused == refused and not result.done
    assert not any(text.startswith(("UPDATE", "INSERT")) for text in connection.sent)


def test_another_tenants_group_is_not_found_and_nothing_is_locked():
    connection = _Connection([(r"^SELECT tenant_id FROM agent_group", [{"tenant_id": 2}])])
    result = bulk.delete_group(connection, tenant_id=1, group_id=8, actor_id=21, now=NOW)
    assert result.refused == bulk.GROUP_NOT_FOUND
    assert len(connection.sent) == 1


def test_ids_must_be_ints_and_moments_naive():
    with pytest.raises(TypeError):
        bulk.switch_off(_Connection([]), tenant_id=True, channel_id=3, now=NOW)
    with pytest.raises(TypeError):
        bulk.delete_group(_Connection([]), tenant_id=1, group_id="8", actor_id=21, now=NOW)
    with pytest.raises(TypeError):
        bulk.switch_off(_Connection([]), tenant_id=1, channel_id=3, now="now")


# -- the source --------------------------------------------------------------------------------


def test_nothing_is_committed_and_no_update_goes_by_channel_or_group():
    source = inspect.getsource(bulk)
    assert not re.search(r"\.(commit|rollback|begin)\(", source)
    updates = re.findall(r'"UPDATE customer_conversation[^"]*"', source)
    assert updates == []
    assert not re.search(r"UPDATE customer_conversation[^\n]*WHERE (channel_id|group_id)", source)
