"""Setting a round's group, against a database (CHAT-TASK-055).

DESIGN_WORKBENCH.md sections 5.8, 5.9, 6.3 定组, 7.1 and R-9.19. Every test
here is marked `integration` and starts from an empty database migrated to
head, with a tenant written straight in: a WhatsApp channel that assigns, the
sales group of 甲 (`jia`) and 乙 (`yi`) -- the default group -- the after-sales
group of 丙 (`bing`), and 丁 (`ding`), a supervisor in no group. Everyone
starts away. The two categories of example 3, 销售 and 售后, are given by the
tests that want them. A round is begun by `inbound.request` as CHAT-TASK-051
begins it, at NOW, waiting for its group until two minutes on. The model is
always a stand-in, and the clock the tests' own: each model call takes three
seconds by it. Every row written is checked against 5.8's five constraints as
well as the database's own checks. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest
import sqlalchemy as sa

from app.tenancy import db as tenancy_db
from app.workbench import assignment, grouping, inbound, operations
from tests.test_migrations import (
    account_row,
    category_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    insert,
    member_row,
    meta_app_row,
    migrate,
    raw,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 16, 10, 0, 0, 123000)
# How long the model takes, by the tests' clock.
MODEL = timedelta(seconds=3)
# When the first judgement is written.
AT = NOW_MS + MODEL
# The round's grouping time, by the default menu wait.
DUE = NOW_MS + timedelta(seconds=120)
# When the customer answers the menu, and when an answer the model judged is written.
ANSWER = NOW_MS + timedelta(seconds=30)
ANSWER_AT = ANSWER + MODEL
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
REPLY_TIMEOUT = timedelta(seconds=300)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
# MySQL's error for a NOWAIT lock that someone holds.
ER_LOCK_NOWAIT = 3572

# The bottom half but `last_agent_id` (5.8, constraint 3).
_BOTTOM = (
    "group_id", "grouping_due_at", "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at",
    "phone_touched", "round_last_replier_id",
)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the grouping tests")
    yield engine
    engine.dispose()


@pytest.fixture
def checked_out(engine):
    """How many of the engine's connections are out of the pool at any moment, in a list of one."""
    count = [0]

    def out(*args):
        count[0] += 1

    def back(*args):
        count[0] -= 1

    sa.event.listen(engine, "checkout", out)
    sa.event.listen(engine, "checkin", back)
    return count


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _conversation_of(url, conversation) -> dict:
    [row] = _rows(url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _events(url, conversation) -> list[dict]:
    rows = _rows(url, "SELECT * FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id", (conversation,))
    return [{key: value for key, value in row.items() if key != "id"} for row in rows]


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_account", "id"),
            ("assignment_settings", "tenant_id"),
            ("channel", "id"),
            ("conversation_category", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "222", assignment_enabled=1))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    return World(url, tenant, channel, sales, after_sales, jia, yi, bing, ding, other_tenant, other_channel)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


def _category(world: World, group=None, **values) -> int:
    group = world.sales if group is None else group
    return _insert(world.url, "conversation_category", category_row(world.tenant, group, **values))


def _example_categories(world: World) -> tuple[int, int]:
    """Example 3's menu: 1 销售, 2 售后."""
    sales = _category(world, name="销售", position=1)
    after_sales = _category(world, world.after_sales, name="售后", position=2)
    return sales, after_sales


def _delete_category(world: World, category: int) -> None:
    _execute(world.url, "UPDATE conversation_category SET deleted_at = %s WHERE id = %s", (MORNING, category))


_refs = iter(range(60500000001, 60599999999))


def _ref() -> str:
    return str(next(_refs))


def _ref_of(world: World, conversation: int) -> str:
    return _conversation_of(world.url, conversation)["customer_ref"]


def _started(engine, world: World) -> int:
    """The customer asked for a person at NOW; the round waits for its group (CHAT-TASK-051)."""
    result = inbound.request(engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=_ref(), now=NOW)
    assert result.outcome == inbound.GROUPING
    return result.conversation_id


def _event(world: World, conversation: int, kind: str, actor_kind: str, created_at=NOW_MS, round_no=1, **columns):
    event = {
        "tenant_id": world.tenant,
        "customer_conversation_id": conversation,
        "round_no": round_no,
        "kind": kind,
        "from_account_id": None,
        "to_account_id": None,
        "from_group_id": None,
        "to_group_id": None,
        "actor_kind": actor_kind,
        "actor_account_id": None,
        "reason": None,
        "category_id": None,
        "created_at": created_at,
    }
    return {**event, **columns}


def _meets_5_8(row: dict) -> None:
    """5.8's five constraints, and its top half: with the AI nothing of a round, else `since` and `expires_at`."""
    waiting = [row["grouping_due_at"], row["queued_at"], row["assignee_id"]]
    assert sum(value is not None for value in waiting) <= 1
    assert row["menu_options"] is None or row["grouping_due_at"] is not None
    assert (row["assigned_at"] is None) == (row["assignee_id"] is None)
    assert row["reply_due_at"] is None or row["assignee_id"] is not None
    if row["round_origin"] is None:
        assert not any(row[column] for column in _BOTTOM)
    if row["phone_touched"]:
        assert (row["queued_at"], row["grouping_due_at"], row["reply_due_at"]) == (None, None, None)
    if row["round_origin"] == "customer" and not row["phone_touched"]:
        assert sum(value is not None for value in waiting) == 1
    if row["state"] == "ai":
        assert row["round_origin"] is None
    else:
        assert row["since"] is not None and row["expires_at"] is not None


def _check(world: World, result: grouping.Result) -> dict:
    """The row as committed, as the result has it, meeting 5.8."""
    after = _conversation_of(world.url, result.conversation_id)
    assert result.after == after
    assert result.round_no == after["round_no"]
    _meets_5_8(after)
    return after


class _Clock:
    """The tests' clock: every reading three seconds on from the one before."""

    def __init__(self):
        self.seconds = 1000.0

    def __call__(self):
        reading = self.seconds
        self.seconds += MODEL.total_seconds()
        return reading


class _Judge:
    """The model's stand-in: what it was given, what it did meanwhile, and its answer."""

    def __init__(self, answer=None, during=None):
        self.answer = answer
        self.during = during
        self.seen = []
        self.failures = []

    def __call__(self, categories, messages, reason):
        self.seen.append(([(category.id, category.name) for category in categories], list(messages), reason))
        if self.during is not None:
            try:
                self.during()
            except Exception as error:  # kept for the test: the module takes any failure as cannot tell
                self.failures.append(error)
                raise
        return self.answer


def _never(*args):
    raise AssertionError("the model is not to be asked")


def _first(engine, world, conversation, judge, round_no=1, messages=("找人",), reason=None):
    return grouping.judge_first(
        engine, tenant_id=world.tenant, conversation_id=conversation, round_no=round_no, messages=messages,
        reason=reason, now=NOW, clock=_Clock(), judge=judge,
    )


def _answer(engine, world, conversation, judge=_never, round_no=1, now=ANSWER, **message):
    return grouping.answer_menu(
        engine, tenant_id=world.tenant, conversation_id=conversation, round_no=round_no, now=now, clock=_Clock(),
        judge=judge, **message,
    )


def _due(engine, world, conversation, now=DUE):
    return grouping.group_when_due(engine, tenant_id=world.tenant, conversation_id=conversation, now=now)


def _menu_out(engine, world) -> int:
    """A round whose first judgement could not tell: the menu is out."""
    conversation = _started(engine, world)
    assert _first(engine, world, conversation, _Judge(None)).outcome == grouping.MENU
    return conversation


def _locked_by_anyone(world: World, conversation: int) -> bool:
    """Whether the settings row or the conversation's is locked by someone, asked without waiting."""
    conn = raw(world.url)
    try:
        conn.begin()
        with conn.cursor() as cursor:
            for sql, key in (
                ("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE NOWAIT", world.tenant),
                ("SELECT id FROM customer_conversation WHERE id = %s FOR UPDATE NOWAIT", conversation),
            ):
                try:
                    cursor.execute(sql, (key,))
                except pymysql.err.OperationalError as error:
                    if error.args[0] == ER_LOCK_NOWAIT:
                        return True
                    raise
        return False
    finally:
        conn.rollback()
        conn.close()


# -- the first judgement ----------------------------------------------------------------------------


def test_a_category_judged_goes_to_its_group_and_a_colleague_with_no_transaction_open(world, engine, checked_out):
    """R-9.19: judged at once."""
    _online(world, world.bing)
    sales, after_sales = _example_categories(world)
    conversation = _started(engine, world)
    open_while_asked = []
    judge = _Judge(
        after_sales,
        during=lambda: open_while_asked.append((checked_out[0], _locked_by_anyone(world, conversation))),
    )

    result = _first(engine, world, conversation, judge, messages=("找人", "我要退货"), reason="refund")

    assert open_while_asked == [(0, False)] and not judge.failures
    assert judge.seen == [([(sales, "销售"), (after_sales, "售后")], ["找人", "我要退货"], "refund")]
    assert (result.outcome, result.situation) == (grouping.ASSIGNED, grouping.WITH_COLLEAGUE)
    assert (result.group_id, result.category_id, result.reason) == (world.after_sales, after_sales, "category")
    assert result.selection == assignment.Selection(conversation, assignment.ASSIGNED, world.bing, "round_robin")
    assert (result.assignee_id, result.queued_group_id, result.menu) == (world.bing, None, ())
    after = _check(world, result)
    assert after == {
        **result.before,
        "group_id": world.after_sales,
        "grouping_due_at": None,
        "menu_options": None,
        "assignee_id": world.bing,
        "assigned_at": AT,
        "reply_due_at": AT + REPLY_TIMEOUT,
        "updated_at": AT,
    }
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "system"),
        _event(
            world, conversation, "group_set", "auto", AT,
            to_group_id=world.after_sales, reason="category", category_id=after_sales,
        ),
        _event(world, conversation, "assigned", "auto", AT, to_account_id=world.bing, reason="round_robin"),
    ]


def test_cannot_tell_sends_the_menu_in_order_waiting_again_by_the_wait_set_now(world, engine):
    sales, after_sales = _example_categories(world)
    billing = _category(world, name="账单", position=1)
    asking = _category(world, world.after_sales, name="咨询", position=0)
    _category(world, name="旧的", position=0, deleted_at=MORNING)
    conversation = _started(engine, world)
    _execute(world.url, "UPDATE assignment_settings SET menu_wait_seconds = 90 WHERE tenant_id = %s", (world.tenant,))

    result = _first(engine, world, conversation, _Judge(None))

    order = [(asking, "咨询"), (sales, "销售"), (billing, "账单"), (after_sales, "售后")]
    assert (result.outcome, result.situation, result.reason, result.selection) == (
        grouping.MENU, grouping.MENU_OUT, None, None,
    )
    assert result.menu == tuple(grouping.MenuRow(grouping.menu_row_id(id_), name, id_) for id_, name in order)
    assert all(row.id.startswith(grouping.MENU_ROW_PREFIX) for row in result.menu)
    after = _check(world, result)
    assert json.loads(after["menu_options"]) == [id_ for id_, _ in order]
    assert after == {
        **result.before,
        "grouping_due_at": AT + timedelta(seconds=90),
        "menu_options": after["menu_options"],
        "updated_at": AT,
    }
    assert (after["group_id"], after["queued_at"], after["assignee_id"]) == (None, None, None)
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "system"),
        _event(world, conversation, "menu_sent", "auto", AT),
    ]


def test_a_category_judged_and_deleted_meanwhile_is_cannot_tell(world, engine):
    sales, after_sales = _example_categories(world)
    conversation = _started(engine, world)
    judge = _Judge(after_sales, during=lambda: _delete_category(world, after_sales))

    result = _first(engine, world, conversation, judge)

    assert not judge.failures
    assert result.outcome == grouping.MENU
    assert result.menu == (grouping.MenuRow(grouping.menu_row_id(sales), "销售", sales),)
    assert json.loads(_check(world, result)["menu_options"]) == [sales]


def test_every_category_deleted_meanwhile_is_the_default_group(world, engine):
    """R-9.19: no category, here deleted while the model was asked."""
    sales, after_sales = _example_categories(world)
    conversation = _started(engine, world)

    def delete_both():
        _delete_category(world, sales)
        _delete_category(world, after_sales)

    judge = _Judge(sales, during=delete_both)
    result = _first(engine, world, conversation, judge)

    assert not judge.failures
    assert (result.outcome, result.group_id, result.reason, result.category_id) == (
        grouping.QUEUED, world.sales, "default_group", None,
    )
    assert (result.queued_group_id, result.menu) == (world.sales, ())
    after = _check(world, result)
    assert (after["group_id"], after["queued_at"], after["grouping_due_at"], after["menu_options"]) == (
        world.sales, AT, None, None,
    )
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "system"),
        _event(world, conversation, "group_set", "auto", AT, to_group_id=world.sales, reason="default_group"),
        _event(world, conversation, "queued", "auto", AT, to_group_id=world.sales),
    ]


def test_with_no_category_left_the_model_is_not_asked(world, engine):
    sales, after_sales = _example_categories(world)
    conversation = _started(engine, world)
    _delete_category(world, sales)
    _delete_category(world, after_sales)
    result = _first(engine, world, conversation, _never)
    assert (result.outcome, result.reason) == (grouping.QUEUED, "default_group")


@pytest.mark.parametrize("judged", [True, False])
def test_past_its_grouping_time_a_category_judged_is_taken_and_else_the_default_no_menu(world, engine, judged):
    _, after_sales = _example_categories(world)
    _execute(world.url, "UPDATE assignment_settings SET menu_wait_seconds = 1 WHERE tenant_id = %s", (world.tenant,))
    conversation = _started(engine, world)

    result = _first(engine, world, conversation, _Judge(after_sales if judged else None))

    group = world.after_sales if judged else world.sales
    reason = "category" if judged else "default_group"
    assert (result.outcome, result.group_id, result.reason, result.menu) == (grouping.QUEUED, group, reason, ())
    _check(world, result)
    assert [(event["kind"], event["reason"]) for event in _events(world.url, conversation)] == [
        ("round_started", None), ("group_set", reason), ("queued", None),
    ]


def test_the_menu_is_sent_once_a_round(world, engine):
    _example_categories(world)
    conversation = _menu_out(engine, world)
    before = _everything(world.url)
    result = _first(engine, world, conversation, _Judge(None))
    assert (result.outcome, result.situation) == (grouping.VOID, grouping.MENU_OUT)
    assert result.before == result.after == _conversation_of(world.url, conversation)
    assert _everything(world.url) == before


# -- what came of the first judgement is void --------------------------------------------------------


def _claimed(engine, world, conversation):
    result = operations.claim(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW + timedelta(seconds=1)
    )
    assert result.done


def _timed_out(engine, world, conversation):
    assert _due(engine, world, conversation).outcome == grouping.QUEUED


def _ended_and_begun_again(engine, world, conversation):
    ref = _ref_of(world, conversation)
    key = {"tenant_id": world.tenant, "channel_id": world.channel, "customer_ref": ref}
    moment = NOW + timedelta(seconds=1)
    assert inbound.end_round(engine, **key, now=moment, actor_kind="admin_number", reason="bot_command").changed
    assert inbound.request(engine, **key, now=moment).outcome == inbound.GROUPING


def _switched_off(engine, world, conversation):
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))


@pytest.mark.parametrize("judged", [True, False])
@pytest.mark.parametrize(
    "meanwhile, situation",
    [
        (_claimed, grouping.WITH_COLLEAGUE),
        (_timed_out, grouping.IN_QUEUE),
        (_ended_and_begun_again, grouping.JUDGING),
        (_switched_off, grouping.NOT_ASSIGNING),
    ],
)
def test_what_changed_while_the_model_was_asked_makes_the_first_judgement_void(
    world, engine, meanwhile, situation, judged
):
    _online(world, world.bing)
    _, after_sales = _example_categories(world)
    conversation = _started(engine, world)
    snapshot = {}

    def during():
        meanwhile(engine, world, conversation)
        snapshot.update(_everything(world.url))

    judge = _Judge(after_sales if judged else None, during=during)
    result = _first(engine, world, conversation, judge)

    assert not judge.failures and snapshot
    assert (result.outcome, result.situation) == (grouping.VOID, situation)
    assert not result.changed and result.menu == ()
    assert (result.group_id, result.reason, result.selection) == (None, None, None)
    assert result.before == result.after == _conversation_of(world.url, conversation)
    assert _everything(world.url) == snapshot


def test_a_conversation_not_the_tenants_is_void(world, engine):
    other = _insert(
        world.url, "customer_conversation", conversation_row(world.other_tenant, world.other_channel, _ref())
    )
    before = _everything(world.url)
    result = grouping.judge_first(
        engine, tenant_id=world.tenant, conversation_id=other, round_no=1, messages=["找人"], now=NOW,
        clock=_Clock(), judge=_Judge(None),
    )
    assert (result.outcome, result.situation, result.before, result.after) == (
        grouping.VOID, grouping.NOT_FOUND, None, None,
    )
    assert _due(engine, world, other).outcome == grouping.NOT_DUE
    assert _everything(world.url) == before


# -- the answer to the menu: example 3 ----------------------------------------------------------------


@pytest.mark.parametrize("case", ["answers_2", "wants_a_return", "says_hello", "does_not_answer"])
def test_example_3(world, engine, case):
    """Requirements section 5, example 3; with the first judgement, R-9.19's other four."""
    _online(world, world.bing)
    sales, after_sales = _example_categories(world)
    conversation = _started(engine, world)
    menu = _first(engine, world, conversation, _Judge(None), messages=("找人",))
    assert [row.title for row in menu.menu] == ["销售", "售后"]

    judge = _Judge(after_sales if case == "wants_a_return" else None)
    if case == "answers_2":
        result = _answer(engine, world, conversation, text="2")
        moment, actor, group, reason, category = ANSWER, "auto", world.after_sales, "menu_choice", after_sales
    elif case == "wants_a_return":
        result = _answer(engine, world, conversation, judge, text="我要退货")
        moment, actor, group, reason, category = ANSWER_AT, "auto", world.after_sales, "category", after_sales
        assert judge.seen == [([(sales, "销售"), (after_sales, "售后")], ["我要退货"], None)]
    elif case == "says_hello":
        result = _answer(engine, world, conversation, judge, text="你好")
        moment, actor, group, reason, category = ANSWER_AT, "auto", world.sales, "default_group", None
        assert judge.seen == [([(sales, "销售"), (after_sales, "售后")], ["你好"], None)]
    else:
        assert _due(engine, world, conversation, now=AT + timedelta(seconds=119)).outcome == grouping.NOT_DUE
        result = _due(engine, world, conversation, now=AT + timedelta(seconds=120))
        moment, actor, group, reason, category = AT + timedelta(seconds=120), "timeout", world.sales, "menu_timeout", None

    after = _check(world, result)
    assert (result.group_id, result.reason, result.category_id) == (group, reason, category)
    assert (after["group_id"], after["grouping_due_at"], after["menu_options"], after["updated_at"]) == (
        group, None, None, moment,
    )
    chosen = []
    if group == world.after_sales:
        # 丙 is online: 售后 goes to them, and the customer's message is only recorded.
        assert (result.outcome, result.situation, result.assignee_id) == (
            grouping.ASSIGNED, grouping.WITH_COLLEAGUE, world.bing,
        )
        chosen = [_event(world, conversation, "assigned", "auto", moment, to_account_id=world.bing, reason="round_robin")]
    else:
        # No one of 销售 is online: the queue, and the bot answers the message.
        assert (result.outcome, result.situation, result.queued_group_id) == (
            grouping.QUEUED, grouping.IN_QUEUE, world.sales,
        )
        chosen = [_event(world, conversation, "queued", "auto", moment, to_group_id=world.sales)]
    assert _events(world.url, conversation) == [
        _event(world, conversation, "round_started", "system"),
        _event(world, conversation, "menu_sent", "auto", AT),
        _event(world, conversation, "group_set", actor, moment, to_group_id=group, reason=reason, category_id=category),
        *chosen,
    ]


# -- the answer to the menu: what is recognised ---------------------------------------------------------


@pytest.mark.parametrize("message", ["2", " ２ ", "售后", "  售后 "])
def test_a_number_or_a_name_needs_no_model(world, engine, message):
    _, after_sales = _example_categories(world)
    conversation = _menu_out(engine, world)
    result = _answer(engine, world, conversation, text=message)
    assert (result.outcome, result.group_id, result.reason, result.category_id) == (
        grouping.QUEUED, world.after_sales, "menu_choice", after_sales,
    )
    _check(world, result)


def test_a_row_tapped_sets_its_group(world, engine):
    _, after_sales = _example_categories(world)
    conversation = _menu_out(engine, world)
    result = _answer(engine, world, conversation, row_id=grouping.menu_row_id(after_sales), row_title="售后")
    assert (result.outcome, result.group_id, result.reason, result.category_id) == (
        grouping.QUEUED, world.after_sales, "menu_choice", after_sales,
    )
    _check(world, result)


def test_a_row_tapped_of_a_category_not_in_the_menu_but_not_deleted_counts(world, engine):
    _example_categories(world)
    conversation = _menu_out(engine, world)
    added = _category(world, world.after_sales, name="维修", position=3)
    result = _answer(engine, world, conversation, row_id=grouping.menu_row_id(added), row_title="维修")
    assert (result.group_id, result.reason, result.category_id) == (world.after_sales, "menu_choice", added)


def test_a_row_tapped_whose_category_was_deleted_is_judged_by_its_title(world, engine):
    sales, after_sales = _example_categories(world)
    conversation = _menu_out(engine, world)
    _delete_category(world, after_sales)
    judge = _Judge(None)

    result = _answer(engine, world, conversation, judge, row_id=grouping.menu_row_id(after_sales), row_title="售后")

    assert judge.seen == [([(sales, "销售")], ["售后"], None)]
    assert (result.outcome, result.group_id, result.reason, result.category_id) == (
        grouping.QUEUED, world.sales, "default_group", None,
    )
    _check(world, result)


def test_a_number_pointing_at_a_deleted_category_is_judged_from_the_message(world, engine):
    sales, after_sales = _example_categories(world)
    conversation = _menu_out(engine, world)
    _delete_category(world, after_sales)
    judge = _Judge(sales)

    result = _answer(engine, world, conversation, judge, text="2")

    assert judge.seen == [([(sales, "销售")], ["2"], None)]
    assert (result.group_id, result.reason, result.category_id) == (world.sales, "category", sales)
    after = _check(world, result)
    assert after["updated_at"] == ANSWER_AT


def test_a_category_judged_from_the_answer_and_deleted_meanwhile_is_the_default_group(world, engine):
    _, after_sales = _example_categories(world)
    conversation = _menu_out(engine, world)
    judge = _Judge(after_sales, during=lambda: _delete_category(world, after_sales))

    result = _answer(engine, world, conversation, judge, text="我要退货")

    assert not judge.failures
    assert (result.group_id, result.reason, result.category_id) == (world.sales, "default_group", None)
    _check(world, result)


def test_a_message_with_no_text_is_judged_from_nothing_and_goes_to_the_default_group(world, engine):
    _example_categories(world)
    conversation = _menu_out(engine, world)
    judge = _Judge(None)
    result = _answer(engine, world, conversation, judge, text=None)
    assert judge.seen[0][1] == []
    assert (result.group_id, result.reason) == (world.sales, "default_group")


def test_an_answer_before_the_menu_is_out_or_of_another_round_is_void(world, engine):
    _example_categories(world)
    judging = _started(engine, world)
    menu_out = _menu_out(engine, world)
    before = _everything(world.url)

    result = _answer(engine, world, judging, text="2")
    assert (result.outcome, result.situation) == (grouping.VOID, grouping.JUDGING)
    result = _answer(engine, world, menu_out, round_no=2, text="2")
    assert (result.outcome, result.situation) == (grouping.VOID, grouping.MENU_OUT)
    assert result.before == result.after == _conversation_of(world.url, menu_out)
    assert _everything(world.url) == before


def test_claimed_while_the_answer_was_judged_the_answer_is_void(world, engine):
    _example_categories(world)
    conversation = _menu_out(engine, world)
    snapshot = {}

    def during():
        _claimed(engine, world, conversation)
        snapshot.update(_everything(world.url))

    judge = _Judge(None, during=during)
    result = _answer(engine, world, conversation, judge, text="你好")

    assert not judge.failures
    assert (result.outcome, result.situation, result.assignee_id) == (
        grouping.VOID, grouping.WITH_COLLEAGUE, world.jia,
    )
    assert _everything(world.url) == snapshot


def test_two_answers_at_once_set_the_group_once(world, engine):
    _example_categories(world)
    conversation = _menu_out(engine, world)
    holder = raw(world.url)
    results, errors = [], []

    def answer(text):
        try:
            results.append(_answer(engine, world, conversation, text=text))
        except Exception as error:  # reported below
            errors.append(error)

    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        threads = [threading.Thread(target=answer, args=(text,)) for text in ("1", "2")]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert not results
        holder.rollback()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()

    assert not errors and not any(thread.is_alive() for thread in threads)
    assert sorted(result.outcome for result in results) == sorted([grouping.QUEUED, grouping.VOID])
    [done] = [result for result in results if result.outcome == grouping.QUEUED]
    [void] = [result for result in results if result.outcome == grouping.VOID]
    assert void.situation == grouping.IN_QUEUE
    after = _check(world, done)
    assert after["group_id"] == done.group_id
    assert [event["kind"] for event in _events(world.url, conversation)] == [
        "round_started", "menu_sent", "group_set", "queued",
    ]


# -- the grouping time up ----------------------------------------------------------------------------


@pytest.mark.parametrize("menu", [True, False])
def test_on_time_the_default_group_once_and_only_when_due(world, engine, menu):
    """R-9.19: no answer. Without the menu out, the process stopped while the model was asked."""
    _online(world, world.jia)
    _example_categories(world)
    if menu:
        conversation = _menu_out(engine, world)
        due, reason = AT + timedelta(seconds=120), "menu_timeout"
    else:
        conversation = _started(engine, world)
        due, reason = DUE, "default_group"
    before = _everything(world.url)

    result = _due(engine, world, conversation, now=due - timedelta(milliseconds=1))
    assert (result.outcome, result.situation) == (grouping.NOT_DUE, grouping.MENU_OUT if menu else grouping.JUDGING)
    assert _everything(world.url) == before

    result = _due(engine, world, conversation, now=due)
    assert (result.outcome, result.assignee_id, result.group_id, result.reason) == (
        grouping.ASSIGNED, world.jia, world.sales, reason,
    )
    after = _check(world, result)
    assert (after["grouping_due_at"], after["menu_options"], after["assigned_at"]) == (None, None, due)
    events = _events(world.url, conversation)
    assert events[-2:] == [
        _event(world, conversation, "group_set", "timeout", due, to_group_id=world.sales, reason=reason),
        _event(world, conversation, "assigned", "auto", due, to_account_id=world.jia, reason="round_robin"),
    ]

    settled = _everything(world.url)
    again = _due(engine, world, conversation, now=due + timedelta(minutes=5))
    assert (again.outcome, again.situation) == (grouping.NOT_DUE, grouping.WITH_COLLEAGUE)
    assert _everything(world.url) == settled


def test_on_time_a_row_not_waiting_for_its_group_is_left_alone(world, engine):
    queued = _insert(
        world.url, "customer_conversation",
        conversation_row(
            world.tenant, world.channel, _ref(), state="requested", via="customer", since=MORNING,
            expires_at=MORNING + timedelta(hours=24), round_no=1, round_origin="customer", group_id=world.sales,
            queued_at=MORNING, updated_at=MORNING,
        ),
    )
    before = _everything(world.url)
    assert _due(engine, world, queued).outcome == grouping.NOT_DUE
    assert _everything(world.url) == before


# -- the default group missing, and what is never quoted --------------------------------------------------


def test_the_default_group_wanted_and_missing_is_refused_with_nothing_written(world, engine):
    sales, after_sales = _example_categories(world)
    waiting = _started(engine, world)
    menu_out = _menu_out(engine, world)
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))
    before = _everything(world.url)

    with pytest.raises(grouping.DefaultGroupMissing):
        _due(engine, world, menu_out, now=AT + timedelta(seconds=120))
    with pytest.raises(inbound.DefaultGroupMissing):
        _answer(engine, world, menu_out, _Judge(None), text="你好")
    _delete_category(world, sales)
    _delete_category(world, after_sales)
    with pytest.raises(grouping.DefaultGroupMissing) as raised:
        _first(engine, world, waiting, _never)
    assert str(world.tenant) in str(raised.value)

    after = _everything(world.url)
    assert after["customer_conversation"] == before["customer_conversation"]
    assert after["assignment_event"] == before["assignment_event"]


def test_neither_errors_nor_log_lines_quote_the_customer(world, engine, caplog):
    _example_categories(world)
    conversation = _started(engine, world)
    ref = _ref_of(world, conversation)
    words = "我要退货，订单 778899"

    def judge(categories, messages, reason):
        raise RuntimeError(f"the model choked on {messages} from {ref}")

    with caplog.at_level(logging.DEBUG, logger="app.workbench.grouping"):
        result = _first(engine, world, conversation, judge, messages=(words,), reason=words)
        assert result.outcome == grouping.MENU
        answered = _answer(engine, world, conversation, judge, text=words)
        assert answered.reason == "default_group"

    assert caplog.records
    assert words not in caplog.text and ref not in caplog.text
    assert ref not in repr(result) and words not in repr(answered)
