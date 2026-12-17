"""Asking for a person, answering the menu, asking again in the queue, against a database (CHAT-TASK-066).

DESIGN_WORKBENCH.md 0.4 sections 6.3, 7.1, 7.4, 10, 11 and requirements
section 5's example 3. Every test here is marked `integration` and starts
from an empty database migrated to head, with a tenant written straight in: a
WhatsApp channel that assigns, with the queue reminder's template; the sales
group of 甲 (`jia`) and 乙 (`yi`) -- the default group -- the after-sales group
of 丙 (`bing`), and 丁 (`ding`), a supervisor in no group with a number
registered for reminders. Everyone starts away, and the tenant has no
category until a test gives it example 3's two, 销售 and 售后. The model is
always a stand-in, but where a message has no text: there the real
`classify.classify` is asked, and asks no model. The clock is the tests' own
and stands still unless a test moves it. Nothing is sent: the reminders are
only claimed. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest

from app.tenancy import db as tenancy_db
from app.workbench import grouping, inbound, intake, operations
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
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 16, 10, 0, 0, 123000)
# The round's grouping time, by the default menu wait.
DUE = NOW_MS + timedelta(seconds=120)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
DING_NUMBER = "60120000066"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the intake tests")
    yield engine
    engine.dispose()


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


def _kinds(url, conversation) -> list[tuple]:
    """(kind, reason) of each of the conversation's records, in order."""
    rows = _rows(url, "SELECT * FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id", (conversation,))
    return [(row["kind"], row["reason"]) for row in rows]


def _queue_notices(url) -> list[tuple]:
    """(account, conversation, group) of each `queue_waiting` notice."""
    rows = _rows(url, "SELECT * FROM workbench_notice WHERE kind = 'queue_waiting' ORDER BY id")
    return [(row["account_id"], row["customer_conversation_id"], row["group_id"]) for row in rows]


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_notice", "id"),
            ("assignment_settings", "tenant_id"),
            ("channel", "id"),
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


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    _insert(url, "channel_template", template_row(channel, "acuven_queue", "queue_reminder"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(
        url,
        "workbench_account",
        account_row(tenant, "ding", role="supervisor", notify_number=DING_NUMBER, created_at=CREATED),
    )
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))
    return World(url, tenant, channel, sales, after_sales, jia, yi, bing, ding)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


def _example_categories(world: World) -> tuple[int, int]:
    """Example 3's menu: 1 销售, 2 售后."""
    sales = _insert(world.url, "conversation_category", category_row(world.tenant, world.sales, name="销售", position=1))
    after_sales = _insert(
        world.url, "conversation_category", category_row(world.tenant, world.after_sales, name="售后", position=2)
    )
    return sales, after_sales


def _no_default_group(world: World) -> None:
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = NULL WHERE tenant_id = %s", (world.tenant,))


_refs = iter(range(60660000001, 60669999999))


def _ref() -> str:
    return str(next(_refs))


def _new(world: World, **values) -> str:
    """A conversation written straight in; its customer's reference."""
    ref = _ref()
    _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.channel, ref, **values))
    return ref


def _customer_round(**overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": MORNING,
    }
    return {**row, **overrides}


class _Clock:
    """The tests' clock: it stands at `at` until a test moves it."""

    def __init__(self, at=NOW):
        self.at = at

    def __call__(self):
        return self.at


class _Judge:
    """The model's stand-in: what it was given, what it did meanwhile, and its answer."""

    def __init__(self, answer=None, during=None):
        self.answer = answer
        self.during = during
        self.seen = []

    def __call__(self, categories, messages, reason):
        self.seen.append(([category.name for category in categories], list(messages), reason))
        if self.during is not None:
            self.during()
        return self.answer


def _never(*args):
    raise AssertionError("the model is not to be asked")


def _ask(engine, world, ref, via="customer", clock=None):
    clock = _Clock() if clock is None else clock
    return intake.ask(
        engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, clock=clock, via=via
    )


def _after(engine, asked, judge=_never, messages=("找人",), reason=None, clock=None):
    clock = _Clock() if clock is None else clock
    return intake.after_asking(engine, asked, messages=list(messages), reason=reason, clock=clock, judge=judge)


def _reply(engine, world, ref, judge=_never, clock=None, **message):
    clock = _Clock(NOW + timedelta(seconds=30)) if clock is None else clock
    return intake.answer_menu(
        engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, clock=clock, judge=judge, **message
    )


def _row(world: World, ref: str) -> dict:
    [row] = _rows(
        world.url, "SELECT * FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s", (world.channel, ref)
    )
    return row


def _menu_out(engine, world) -> str:
    """Example 3: the customer only said 找人, and the model could not tell: the menu is out."""
    ref = _ref()
    asked = _ask(engine, world, ref)
    assert asked.outcome == intake.STARTED and asked.asked.outcome == inbound.GROUPING
    answer = _after(engine, asked, _Judge(None))
    assert answer.outcome == intake.MENU
    return ref


def _said(answer) -> tuple:
    return answer.outcome, answer.say, answer.answers


# -- asking for a person, with no category --------------------------------------------------------


def test_with_no_category_a_colleague_online_is_told_after_the_first_step(world, engine):
    _online(world, world.jia)
    ref = _ref()

    asked = _ask(engine, world, ref)

    assert (_said(asked), asked.claims, asked.menu) == ((intake.STARTED, None, False), (), ())
    assert asked.asked.outcome == inbound.ASSIGNED
    row = _row(world, ref)
    assert (row["assignee_id"], row["group_id"], row["round_origin"]) == (world.jia, world.sales, "customer")

    answer = _after(engine, asked)

    assert _said(answer) == (intake.ASSIGNED, intake.SAY_ASSIGNED, False)
    assert answer.claims == () and _queue_notices(world.url) == []
    assert _row(world, ref) == row


def test_with_no_category_and_no_one_online_the_queue_is_told_of_at_once_and_sent_by_the_caller(world, engine):
    ref = _ref()

    asked = _ask(engine, world, ref, via="tool")

    assert _said(asked) == (intake.STARTED, None, False)
    assert asked.asked.outcome == inbound.QUEUED
    conversation = asked.conversation_id
    assert _queue_notices(world.url) == [(world.ding, conversation, world.sales)]
    assert [(claim.purpose, claim.account_id, claim.notice_id > 0) for claim in asked.claims] == [
        ("queue_reminder", world.ding, True),
    ]
    sent = _rows(world.url, "SELECT whatsapp_sent_at FROM workbench_notice")
    assert sent == [{"whatsapp_sent_at": NOW_MS}]  # claimed, for the caller to send after the line

    answer = _after(engine, asked)

    assert _said(answer) == (intake.QUEUED, intake.SAY_QUEUED, False)
    assert answer.claims == ()  # the first step's, already handed back
    assert len(_queue_notices(world.url)) == 1


def test_a_second_into_a_queue_not_empty_writes_no_notice(world, engine):
    first = _ask(engine, world, _ref())
    second = _ask(engine, world, _ref())
    assert (first.asked.outcome, second.asked.outcome) == (inbound.QUEUED, inbound.QUEUED)
    assert len(first.claims) == 1 and second.claims == ()
    assert _queue_notices(world.url) == [(world.ding, first.conversation_id, world.sales)]


# -- asking for a person, with categories -------------------------------------------------------


def test_a_category_judged_goes_to_its_group_and_is_told_so(world, engine):
    _online(world, world.bing)
    _, after_sales = _example_categories(world)
    ref = _ref()

    asked = _ask(engine, world, ref, via="tool")
    assert (_said(asked), asked.asked.outcome) == ((intake.STARTED, None, False), inbound.GROUPING)
    judge = _Judge(after_sales)
    answer = _after(engine, asked, judge, messages=("找人", "我要退货"), reason="refund")

    assert judge.seen == [(["销售", "售后"], ["找人", "我要退货"], "refund")]
    assert _said(answer) == (intake.ASSIGNED, intake.SAY_ASSIGNED, False)
    row = _row(world, ref)
    assert (row["group_id"], row["assignee_id"], row["grouping_due_at"]) == (world.after_sales, world.bing, None)


def test_a_category_judged_into_an_empty_queue_is_told_so_and_told_of(world, engine):
    _, after_sales = _example_categories(world)
    asked = _ask(engine, world, _ref())
    assert asked.claims == ()

    answer = _after(engine, asked, _Judge(after_sales))

    assert _said(answer) == (intake.QUEUED, intake.SAY_QUEUED, False)
    assert [(claim.purpose, claim.account_id) for claim in answer.claims] == [("queue_reminder", world.ding)]
    assert _queue_notices(world.url) == [(world.ding, asked.conversation_id, world.after_sales)]


def test_cannot_tell_is_the_menu_in_order(world, engine):
    sales, after_sales = _example_categories(world)
    ref = _ref()
    asked = _ask(engine, world, ref)

    answer = _after(engine, asked, _Judge(None))

    assert _said(answer) == (intake.MENU, intake.SAY_MENU, False)
    assert [(row.title, row.category_id) for row in answer.menu] == [("销售", sales), ("售后", after_sales)]
    assert json.loads(_row(world, ref)["menu_options"]) == [sales, after_sales]


def _claimed(engine, world, ref):
    conversation = _row(world, ref)["id"]
    result = operations.claim(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW + timedelta(seconds=1)
    )
    assert result.done


def _timed_out(engine, world, ref):
    conversation = _row(world, ref)["id"]
    assert grouping.group_when_due(engine, tenant_id=world.tenant, conversation_id=conversation, now=DUE).outcome == (
        grouping.QUEUED
    )


def _ended_by_menu(engine, world, ref):
    result = inbound.end_round(
        engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, now=NOW + timedelta(seconds=1),
        actor_kind="system", reason="menu_keyword",
    )
    assert result.changed


def _ended_and_begun_again(engine, world, ref):
    _ended_by_menu(engine, world, ref)
    key = {"tenant_id": world.tenant, "channel_id": world.channel, "customer_ref": ref}
    assert inbound.request(engine, **key, now=NOW + timedelta(seconds=2)).outcome == inbound.GROUPING


@pytest.mark.parametrize(
    "meanwhile, answers, state, round_no",
    [
        (_claimed, False, "requested", 1),  # a colleague has it: recorded only
        (_timed_out, True, "requested", 1),  # in the default group's queue: the bot answers
        (_ended_by_menu, False, "ai", 1),  # ended: recorded only, and no round begun again
        (_ended_and_begun_again, False, "requested", 2),  # as the new round stands: waiting for its group
    ],
)
def test_a_judgement_made_void_meanwhile_says_nothing(world, engine, meanwhile, answers, state, round_no):
    _online(world, world.bing)
    _, after_sales = _example_categories(world)
    ref = _ref()
    asked = _ask(engine, world, ref)

    answer = _after(engine, asked, _Judge(after_sales, during=lambda: meanwhile(engine, world, ref)))

    assert _said(answer) == (intake.VOID, None, answers)
    assert (answer.menu, answer.claims) == ((), ())
    row = _row(world, ref)
    assert (row["state"], row["round_no"]) == (state, round_no)
    assert row["assignee_id"] != world.bing


def test_no_default_group_starts_nothing_with_categories_or_without(world, engine, caplog):
    _no_default_group(world)
    refs = [_ref(), _new(world, round_no=2)]
    before = _everything(world.url)

    with caplog.at_level(logging.DEBUG, logger="app.workbench.intake"):
        answers = [_ask(engine, world, ref) for ref in refs]
        _example_categories(world)
        answers += [_ask(engine, world, ref) for ref in refs]

    assert all(answer == intake.Answer(intake.FAILED) for answer in answers)
    after = _everything(world.url)
    for table in ("customer_conversation", "assignment_event", "workbench_notice"):
        assert after[table] == before[table], table
    assert caplog.records and "DefaultGroupMissing" in caplog.text
    assert not any(ref in caplog.text for ref in refs)


# -- asking with a round going on -----------------------------------------------------------------


def test_in_the_queue_asking_again_is_still_queued_and_changes_nothing(world, engine):
    ref = _new(world, **_customer_round(group_id=world.sales, queued_at=MORNING))
    before = _everything(world.url)

    answer = _ask(engine, world, ref)

    assert _said(answer) == (intake.GOING_ON, intake.SAY_STILL_QUEUED, False)
    assert answer.claims == ()
    assert _everything(world.url) == before
    assert _said(_after(engine, answer)) == (intake.NOTHING, None, False)


def test_in_a_colleagues_round_the_customer_asking_makes_it_theirs_and_says_nothing(world, engine):
    ref = _new(
        world, **_customer_round(
            state="human", via="workbench", last_human_at=MORNING, round_origin="staff", group_id=world.sales,
            assignee_id=world.jia, assigned_at=MORNING, round_last_replier_id=world.jia,
        )
    )
    before = _row(world, ref)

    answer = _ask(engine, world, ref)

    assert _said(answer) == (intake.GOING_ON, None, False)
    after = _row(world, ref)
    assert after == {**before, "round_origin": "customer", "updated_at": NOW_MS}
    assert _kinds(world.url, after["id"]) == [("origin_changed", None)]


def _grouping(world):
    return _new(world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1)))


def _menu_sent(world):
    return _new(world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1, 2]"))


def _assigned(world):
    return _new(
        world, **_customer_round(
            state="human", last_human_at=MORNING, group_id=world.sales, assignee_id=world.jia, assigned_at=MORNING,
        )
    )


def _held(world):
    return _new(
        world, state="human", via="phone_app", since=MORNING, last_human_at=MORNING,
        expires_at=NOW_MS + timedelta(hours=1), round_no=1, round_origin="staff", phone_touched=1,
    )


@pytest.mark.parametrize("start", [_grouping, _menu_sent, _assigned, _held])
def test_any_other_round_going_on_says_nothing_and_changes_nothing(world, engine, start):
    _online(world, world.jia)
    ref = start(world)
    before = _everything(world.url)

    answer = _ask(engine, world, ref)

    assert _said(answer) == (intake.GOING_ON, None, False)
    assert _everything(world.url) == before


def test_on_in_the_cache_and_off_in_the_database_is_the_handover_services_with_nothing_changed(world, engine):
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
    fresh = _ref()
    queued = _new(world, **_customer_round(group_id=world.sales, queued_at=MORNING))
    before = _everything(world.url)

    for ref in (fresh, queued):
        assert _said(_ask(engine, world, ref)) == (intake.HANDOVER, None, False)

    assert _everything(world.url) == before


# -- told once a round (R-9.10) -------------------------------------------------------------------


def test_the_customer_is_told_once_a_round_that_it_was_passed_on(world, engine):
    _example_categories(world)
    ref = _ref()
    asked = _ask(engine, world, ref)
    menu = _after(engine, asked, _Judge(None))
    assert menu.say == intake.SAY_MENU

    # The second step again, and the first again with the menu out: nothing more said.
    assert _said(_after(engine, asked, _Judge(None))) == (intake.VOID, None, False)
    again = _ask(engine, world, ref)
    assert _said(again) == (intake.GOING_ON, None, False)
    assert _said(_after(engine, again)) == (intake.NOTHING, None, False)

    told = _reply(engine, world, ref, _Judge(None), text="你好")
    assert told.say == intake.SAY_QUEUED

    # Asked again in the queue: the queue's own line, never passed on again.
    for _ in range(2):
        still = _ask(engine, world, ref)
        assert still.say == intake.SAY_STILL_QUEUED
        assert _after(engine, still).say is None
    assert _reply(engine, world, ref, _never, text="2").outcome == intake.NOTHING


def test_a_process_stopped_between_the_two_steps_goes_to_the_default_group_on_time(world, engine):
    _example_categories(world)
    ref = _ref()
    asked = _ask(engine, world, ref)
    assert asked.asked.outcome == inbound.GROUPING
    # No second step: the process stopped while the model was asked.

    result = grouping.group_when_due(engine, tenant_id=world.tenant, conversation_id=asked.conversation_id, now=DUE)

    assert (result.outcome, result.group_id, result.reason) == (grouping.QUEUED, world.sales, "default_group")
    row = _row(world, ref)
    assert (row["group_id"], row["queued_at"], row["grouping_due_at"]) == (world.sales, DUE, None)


# -- the menu answered (example 3) ------------------------------------------------------------------


def _example_3_two(world, categories):
    return {"text": "2"}, _never


def _example_3_return(world, categories):
    return {"text": "我要退货"}, _Judge(categories[1])


def _example_3_hello(world, categories):
    return {"text": "你好"}, _Judge(None)


def _no_text(world, categories):
    return {}, None  # the real classify.classify: no message, no model


def _tapped(world, categories):
    return {"row_id": grouping.menu_row_id(categories[1]), "row_title": "售后"}, _never


@pytest.mark.parametrize(
    "message, outcome, group",
    [
        (_example_3_two, intake.ASSIGNED, "after_sales"),
        (_tapped, intake.ASSIGNED, "after_sales"),
        (_example_3_return, intake.ASSIGNED, "after_sales"),
        (_example_3_hello, intake.QUEUED, "sales"),
        (_no_text, intake.QUEUED, "sales"),
    ],
)
def test_example_3_the_menu_answered(world, engine, message, outcome, group):
    _online(world, world.bing)
    categories = _example_categories(world)
    ref = _menu_out(engine, world)
    arguments, judge = message(world, categories)

    answer = _reply(engine, world, ref, judge, **arguments)

    row = _row(world, ref)
    assert row["group_id"] == getattr(world, group)
    assert (row["grouping_due_at"], row["menu_options"]) == (None, None)
    if outcome == intake.ASSIGNED:
        # Passed to 丙: told so, and the message only recorded.
        assert _said(answer) == (intake.ASSIGNED, intake.SAY_ASSIGNED, False)
        assert row["assignee_id"] == world.bing and answer.claims == ()
    else:
        # The sales group has no one online: the queue's line first, then the bot answers.
        assert _said(answer) == (intake.QUEUED, intake.SAY_QUEUED, True)
        assert row["queued_at"] is not None
        assert [(claim.purpose, claim.account_id) for claim in answer.claims] == [("queue_reminder", world.ding)]


def test_example_3_no_answer_in_two_minutes_is_the_default_group_and_the_next_message_not_the_menus(world, engine):
    _online(world, world.bing)
    _example_categories(world)
    ref = _menu_out(engine, world)
    conversation = _row(world, ref)["id"]
    due = _row(world, ref)["grouping_due_at"]

    result = grouping.group_when_due(engine, tenant_id=world.tenant, conversation_id=conversation, now=due)
    assert (result.outcome, result.group_id, result.reason) == (grouping.QUEUED, world.sales, "menu_timeout")
    before = _everything(world.url)

    answer = _reply(engine, world, ref, _never, clock=_Clock(due + timedelta(seconds=5)), text="2")

    assert _said(answer) == (intake.NOTHING, None, True)
    assert _everything(world.url) == before


def test_with_the_menu_not_out_the_reply_is_not_the_menus(world, engine):
    _online(world, world.jia)
    for ref, answers in ((_ref(), True), (_grouping(world), False), (_assigned(world), False)):
        before = _everything(world.url)
        assert _said(_reply(engine, world, ref, _never, text="2")) == (intake.NOTHING, None, answers)
        assert _everything(world.url) == before


def test_two_answers_to_the_menu_at_once_set_one_group(world, engine):
    _online(world, world.bing)
    _example_categories(world)
    ref = _menu_out(engine, world)
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        threads = [
            threading.Thread(target=lambda text=text: results.append(_reply(engine, world, ref, _never, text=text)))
            for text in ("2", "售后")
        ]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert not results
        holder.rollback()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()

    assert not any(thread.is_alive() for thread in threads)
    assert sorted(_said(answer) for answer in results) == sorted(
        [(intake.ASSIGNED, intake.SAY_ASSIGNED, False), (intake.VOID, None, False)]
    )
    row = _row(world, ref)
    assert row["assignee_id"] == world.bing
    assert [kind for kind, _ in _kinds(world.url, row["id"])].count("group_set") == 1


def test_a_menu_answered_with_no_default_group_says_nothing_and_does_not_answer(world, engine, caplog):
    _example_categories(world)
    ref = _menu_out(engine, world)
    _no_default_group(world)
    before = _everything(world.url)

    with caplog.at_level(logging.DEBUG, logger="app.workbench.intake"):
        answer = _reply(engine, world, ref, _Judge(None), text="随便问问")

    assert answer == intake.Answer(intake.FAILED)
    assert _everything(world.url) == before
    assert caplog.records and ref not in caplog.text and "随便问问" not in caplog.text
