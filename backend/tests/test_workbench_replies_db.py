"""A colleague's reply in two steps against a database (CHAT-TASK-050).

DESIGN_WORKBENCH.md sections 5.8, 5.11, 5.12, 6.3, 6.4 and 8, D-18, D-23 and
D-28, and R-9.11. Every test here is marked `integration` and starts from an
empty database migrated to head, with the examples' tenant written straight
in: a WhatsApp channel that assigns and one that does not ("quiet"), the
sales group of 甲 (`jia`) and 乙 (`yi`), 丙 (`bing`) in after-sales, and 丁
(`ding`), a supervisor in no group. Everyone starts away. A second tenant
stands for everything of another tenant. What a test leaves alone it
compares row for row with how it was. Every row written goes through the
database's constraints (5.8), so a written row is one that meets them.
Numbers and texts are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.tenancy import service as tenancy_service
from app.workbench import assignment, operations, outgoing, replies
from tests.test_migrations import (
    account_row,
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

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
# When the reply was sent and reported.
LATER = NOW_MS + timedelta(seconds=4)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
REPLY_TIMEOUT = timedelta(seconds=300)
BODY = "Your order 4471 ships tomorrow."
OTHER_BODY = "Sorry, your order 4471 ships on Friday."
AUDIT_ID = "7b0c8a52-6f7e-4c43-9d2e-0a8f4f1b2c3d"
BOT_ID = "retail"
QUIET_NUMBER_ID = "333"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


def _idle() -> timedelta:
    return timedelta(seconds=settings.handover_idle_seconds)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the replies tests")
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


def _events(url, conversation) -> list[dict]:
    rows = _rows(url, "SELECT * FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id", (conversation,))
    return [{key: value for key, value in row.items() if key != "id"} for row in rows]


def _replies(url, conversation) -> list[dict]:
    return _rows(url, "SELECT * FROM agent_outbound WHERE customer_conversation_id = %s ORDER BY id", (conversation,))


def _messages(url, conversation=None) -> list[dict]:
    if conversation is None:
        return _rows(url, "SELECT * FROM chat_messages ORDER BY id")
    row = _conversation_of(url, conversation)
    return _rows(
        url,
        "SELECT * FROM chat_messages WHERE channel_id = %s AND customer_ref = %s ORDER BY id",
        (row["channel_id"], row["customer_ref"]),
    )


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("agent_outbound", "id"),
            ("chat_messages", "id"),
            ("workbench_account", "id"),
            ("channel", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    quiet: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    other_tenant: int
    other_channel: int
    other_account: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    quiet = _insert(url, "channel", channel_row(tenant, app, QUIET_NUMBER_ID))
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
    other_account = _insert(url, "workbench_account", account_row(other_tenant, "jia", role="supervisor"))
    return World(
        url, tenant, channel, quiet, sales, after_sales, jia, yi, bing, ding,
        other_tenant, other_channel, other_account,
    )


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


_refs = iter(range(60300000001, 60399999999))


def _conversation(world: World, *, tenant=None, channel=None, **values) -> int:
    tenant = world.tenant if tenant is None else tenant
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(tenant, channel, str(next(_refs)), **values))


def _customer_round(since=MORNING, **overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": since,
    }
    return {**row, **overrides}


def _grouping(world: World, **overrides) -> int:
    """The customer asked for a person; the menu is out, no group yet."""
    return _conversation(
        world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1, 2]", **overrides)
    )


def _queued(world: World, since=MORNING, **overrides) -> int:
    return _conversation(world, **_customer_round(since, group_id=world.sales, queued_at=since, **overrides))


def _held(world: World, account: int, *, since=MORNING, **overrides) -> int:
    """`account` has it and has replied in it."""
    row = _customer_round(
        since,
        state="human",
        last_human_at=since,
        group_id=world.sales,
        assignee_id=account,
        assigned_at=since,
        round_last_replier_id=account,
    )
    return _conversation(world, **{**row, **overrides})


def _handed(world: World, *, channel=None, since=MORNING, expires_at=None, **overrides) -> int:
    """A round with no assignment: on the quiet channel, or begun before the channel assigned (D-23)."""
    channel = world.quiet if channel is None else channel
    expires_at = NOW_MS + timedelta(hours=1) if expires_at is None else expires_at
    row = {
        "state": "human",
        "via": "workbench",
        "since": since,
        "last_human_at": since,
        "expires_at": expires_at,
        "round_no": 1,
        "updated_at": since,
    }
    return _conversation(world, channel=channel, **{**row, **overrides})


def _event(world: World, conversation: int, kind: str, actor_kind: str, **columns) -> dict:
    event = {
        "tenant_id": world.tenant,
        "customer_conversation_id": conversation,
        "round_no": 1,
        "kind": kind,
        "from_account_id": None,
        "to_account_id": None,
        "from_group_id": None,
        "to_group_id": None,
        "actor_kind": actor_kind,
        "actor_account_id": None,
        "reason": None,
        "category_id": None,
        "created_at": NOW_MS,
    }
    return {**event, **columns}


def _record(engine, world, conversation, actor, key="k-1", body=BODY, now=NOW, tenant=None):
    return replies.record(
        engine,
        tenant_id=world.tenant if tenant is None else tenant,
        conversation_id=conversation,
        account_id=actor,
        idempotency_key=key,
        body=body,
        now=now,
    )


def _report(engine, world, recorded, outcome=replies.SENT, now=LATER, created_at=None, tenant=None):
    return replies.report(
        engine,
        tenant_id=world.tenant if tenant is None else tenant,
        outbound_id=recorded.outbound_id,
        created_at=recorded.created_at if created_at is None else created_at,
        assignee_id=recorded.assignee_id,
        assigned_at=recorded.assigned_at,
        outcome=outcome,
        now=now,
        audit_conversation_id=AUDIT_ID,
        bot_id=BOT_ID,
    )


def _waiting_on(lock_sql, params, change, work, world):
    """`work` run in a thread while another connection holds `lock_sql` and makes `change`; its result."""
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute(lock_sql, params)
            change(cursor)
        thread = threading.Thread(target=lambda: results.append(work()))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        holder.commit()
        thread.join(30)
    finally:
        holder.close()
    assert not thread.is_alive()
    [result] = results
    return result


# -- the first step: the precondition (R-9.11) ---------------------------------------------------


def test_a_reply_to_ones_own_conversation_is_kept_pending_and_changes_nothing_else(world, engine):
    conversation = _held(world, world.jia)
    before = _conversation_of(world.url, conversation)

    result = _record(engine, world, conversation, world.jia)

    assert result.done and result.to_send and result.status == "pending" and not result.claimed
    assert (result.round_no, result.assignee_id, result.assigned_at, result.created_at) == (
        1, world.jia, MORNING, NOW_MS,
    )
    assert result.before == before and result.after == before
    assert _conversation_of(world.url, conversation) == before
    assert _events(world.url, conversation) == []
    [reply] = _replies(world.url, conversation)
    assert reply == {
        "id": result.outbound_id,
        "tenant_id": world.tenant,
        "customer_conversation_id": conversation,
        "account_id": world.jia,
        "idempotency_key": "k-1",
        "body": BODY,
        "status": "pending",
        "round_no": 1,
        "created_at": NOW_MS,
        "sent_at": None,
    }


@pytest.mark.parametrize("who, role", [("jia", "agent"), ("ding", "supervisor")])
def test_a_reply_to_one_no_one_has_claims_it_first_and_tells_the_customer_nothing(world, engine, who, role):
    actor = getattr(world, who)
    conversation = _grouping(world)
    before = _conversation_of(world.url, conversation)

    result = _record(engine, world, conversation, actor)

    assert result.done and result.claimed and result.freed_account_id is None
    after = _conversation_of(world.url, conversation)
    assert after == {
        **before,
        "grouping_due_at": None,
        "menu_options": None,
        "assignee_id": actor,
        "assigned_at": NOW_MS,
        "reply_due_at": NOW_MS + REPLY_TIMEOUT,
        "updated_at": NOW_MS,
    }
    assert (result.assignee_id, result.assigned_at, result.after) == (actor, NOW_MS, after)
    assert _events(world.url, conversation) == [
        _event(world, conversation, "assigned", role, actor_account_id=actor, to_account_id=actor, reason="claim")
    ]
    assert [reply["status"] for reply in _replies(world.url, conversation)] == ["pending"]


def test_a_reply_to_one_with_the_ai_starts_a_staff_round_and_keeps_its_number(world, engine):
    conversation = _conversation(world)

    result = _record(engine, world, conversation, world.jia)

    assert result.done and result.claimed and result.round_no == 1
    after = _conversation_of(world.url, conversation)
    assert (after["state"], after["via"], after["round_no"], after["round_origin"], after["assignee_id"]) == (
        "human", "workbench", 1, "staff", world.jia,
    )
    assert [event["kind"] for event in _events(world.url, conversation)] == ["round_started", "assigned"]
    assert _replies(world.url, conversation)[0]["round_no"] == 1


def test_someone_elses_conversation_only_a_supervisor_replies_to_and_it_stays_theirs(world, engine):
    conversation = _held(world, world.yi)
    before = _everything(world.url)

    refused = _record(engine, world, conversation, world.jia)

    assert (refused.refused, refused.assignee_id, refused.outbound_id) == ("not_holder", world.yi, None)
    assert _everything(world.url) == before

    result = _record(engine, world, conversation, world.ding, key="k-2")

    assert result.done and not result.claimed and result.assignee_id == world.yi
    assert _conversation_of(world.url, conversation) == before["customer_conversation"][0]
    assert [(reply["account_id"], reply["status"]) for reply in _replies(world.url, conversation)] == [
        (world.ding, "pending")
    ]


def test_a_disabled_or_expired_colleague_replies_to_nothing(world, engine):
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.jia))
    _execute(
        world.url, "UPDATE workbench_account SET platform_staff = 1, expires_at = %s WHERE id = %s", (NOW_MS, world.ding)
    )
    queued = _queued(world)
    quiet = _conversation(world, channel=world.quiet)
    before = _everything(world.url)
    for conversation in (queued, quiet):
        assert _record(engine, world, conversation, world.jia).refused == "actor_disabled"
        assert _record(engine, world, conversation, world.ding).refused == "actor_expired"
        assert _record(engine, world, conversation, world.other_account).refused == "actor_not_found"
    assert _everything(world.url) == before


@pytest.mark.parametrize("channel", ["channel", "quiet"])
def test_a_colleague_not_there_is_refused_as_such_and_a_key_taken_first(world, engine, channel):
    conversation = _held(world, world.jia) if channel == "channel" else _conversation(world, channel=world.quiet)
    before = _everything(world.url)
    for actor in (world.other_account, 999999):
        assert _record(engine, world, conversation, actor, key="k-9").refused == "actor_not_found"
    assert _everything(world.url) == before

    assert _record(engine, world, conversation, world.jia).done
    before = _everything(world.url)
    for actor in (world.other_account, 999999):
        assert _record(engine, world, conversation, actor).refused == "key_taken"
    assert _everything(world.url) == before


def test_another_tenants_conversation_or_reply_is_not_there(world, engine):
    theirs = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    before = _everything(world.url)
    assert _record(engine, world, theirs, world.jia).refused == "conversation_not_found"
    assert _record(engine, world, 999999, world.jia).refused == "conversation_not_found"
    assert _everything(world.url) == before

    mine = _held(world, world.jia)
    recorded = _record(engine, world, mine, world.jia)
    before = _everything(world.url)
    assert _report(engine, world, recorded, tenant=world.other_tenant).refused == "reply_not_found"
    missing = replies.Recorded(mine, outbound_id=999999, created_at=NOW_MS)
    assert _report(engine, world, missing).refused == "reply_not_found"
    assert _everything(world.url) == before


def test_a_reply_that_claims_a_lapsed_round_of_someone_else_frees_their_room(world, engine):
    _online(world, world.yi)
    waiting = _queued(world, since=MORNING + timedelta(minutes=5))
    yesterday = MORNING - timedelta(days=2)
    lapsed = _held(world, world.yi, since=yesterday, expires_at=yesterday + timedelta(hours=24))

    result = _record(engine, world, lapsed, world.jia)

    assert result.done and result.claimed and result.freed_account_id == world.yi
    assert result.round_no == 2 and _replies(world.url, lapsed)[0]["round_no"] == 2
    after = _conversation_of(world.url, lapsed)
    assert (after["round_no"], after["round_origin"], after["assignee_id"], after["last_agent_id"]) == (
        2, "staff", world.jia, world.yi,
    )
    assert [event["kind"] for event in _events(world.url, lapsed)] == ["round_ended", "round_started", "assigned"]
    assert result.openings == (assignment.Selection(waiting, assignment.ASSIGNED, world.yi, "round_robin"),)


def test_two_colleagues_replying_at_once_to_one_no_one_has_only_one_is_kept(world, engine):
    conversation = _queued(world)
    holder = raw(world.url)
    results = {}
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        threads = [
            threading.Thread(
                target=lambda who=who: results.__setitem__(
                    who, _record(engine, world, conversation, who, key=f"k-{who}")
                )
            )
            for who in (world.jia, world.yi)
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
    [winner] = [who for who, result in results.items() if result.done]
    [loser] = [result for result in results.values() if not result.done]
    assert (loser.refused, loser.assignee_id) == ("not_holder", winner)
    assert _conversation_of(world.url, conversation)["assignee_id"] == winner
    assert [(reply["account_id"], reply["status"]) for reply in _replies(world.url, conversation)] == [
        (winner, "pending")
    ]


# -- the first step: the same key again (5.11) -----------------------------------------------------


def test_the_same_key_sent_before_is_answered_as_sent_whoever_has_it_now(world, engine):
    conversation = _held(world, world.jia)
    first = _record(engine, world, conversation, world.jia)
    assert _report(engine, world, first).status == "sent"
    # Taken back and given to 乙 since: jia could not reply now, but this one was sent.
    _execute(
        world.url,
        "UPDATE customer_conversation SET assignee_id = %s, assigned_at = %s WHERE id = %s",
        (world.yi, LATER, conversation),
    )
    before = _everything(world.url)

    again = _record(engine, world, conversation, world.jia, body=OTHER_BODY, now=LATER)

    assert again.done and again.already_sent and not again.to_send
    assert (again.outbound_id, again.created_at, again.round_no) == (first.outbound_id, NOW_MS, 1)
    assert _everything(world.url) == before
    assert len(_messages(world.url, conversation)) == 1


def test_the_same_key_being_sent_is_refused(world, engine):
    conversation = _held(world, world.jia)
    _record(engine, world, conversation, world.jia)
    before = _everything(world.url)

    again = _record(engine, world, conversation, world.jia, body=OTHER_BODY)

    assert (again.refused, again.outbound_id) == ("reply_pending", None)
    assert _everything(world.url) == before


def test_the_same_key_not_known_to_be_sent_is_refused(world, engine):
    conversation = _held(world, world.jia)
    first = _record(engine, world, conversation, world.jia)
    assert _report(engine, world, first, outcome=replies.NO_ANSWER).status == "unknown"
    before = _everything(world.url)

    assert _record(engine, world, conversation, world.jia).refused == "reply_unknown"
    assert _everything(world.url) == before


def test_the_same_key_that_failed_is_sent_again_as_of_this_time(world, engine):
    conversation = _held(world, world.jia)
    first = _record(engine, world, conversation, world.jia)
    assert _report(engine, world, first, outcome=replies.REJECTED).status == "failed"
    # The round ends; the reply again claims a round of its own.
    assert operations.handback(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW
    ).done

    again = _record(engine, world, conversation, world.jia, body=OTHER_BODY, now=NOW)

    assert again.done and again.to_send and again.claimed
    assert again.outbound_id == first.outbound_id
    # As late as the time before: kept a millisecond after it.
    assert (again.created_at, again.round_no) == (NOW_MS + timedelta(milliseconds=1), 2)
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"], reply["round_no"], reply["created_at"], reply["sent_at"]) == (
        "pending", OTHER_BODY, 2, NOW_MS + timedelta(milliseconds=1), None,
    )


def test_the_same_key_that_failed_is_checked_again_and_left_when_refused(world, engine):
    conversation = _held(world, world.jia)
    first = _record(engine, world, conversation, world.jia)
    _report(engine, world, first, outcome=replies.REJECTED)
    assert operations.assign(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.ding, target_id=world.yi, now=NOW
    ).done
    before = _everything(world.url)

    again = _record(engine, world, conversation, world.jia, body=OTHER_BODY, now=LATER)

    assert (again.refused, again.assignee_id) == ("not_holder", world.yi)
    assert _everything(world.url) == before
    assert _replies(world.url, conversation)[0]["body"] == BODY


@pytest.mark.parametrize("sent", [False, True])
def test_a_key_another_colleague_used_is_refused_before_anything_else(world, engine, sent):
    conversation = _held(world, world.jia)
    first = _record(engine, world, conversation, world.jia)
    if sent:
        _report(engine, world, first)
    before = _everything(world.url)

    # 丁 is a supervisor and could reply; the key is 甲's.
    result = _record(engine, world, conversation, world.ding)

    assert result.refused == "key_taken" and result.outbound_id is None
    assert _everything(world.url) == before


def test_the_same_key_twice_at_once_is_kept_once(world, engine):
    conversation = _queued(world)
    holder = raw(world.url)
    results = []
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        threads = [
            threading.Thread(target=lambda: results.append(_record(engine, world, conversation, world.jia)))
            for _ in range(2)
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
    assert sorted(str(result.refused) for result in results) == ["None", "reply_pending"]
    assert len(_replies(world.url, conversation)) == 1


@pytest.mark.parametrize("channel", ["channel", "quiet"])
def test_first_replies_to_two_conversations_at_once_do_not_deadlock(world, engine, channel):
    pairs = [
        (_conversation(world, channel=getattr(world, channel)), _conversation(world, channel=getattr(world, channel)))
        for _ in range(6)
    ]
    errors = []
    results = []

    def replying(conversations, actor):
        try:
            for conversation in conversations:
                recorded = _record(engine, world, conversation, actor)
                results.append(recorded)
                results.append(_report(engine, world, recorded))
        except Exception as error:  # the test fails on it below
            errors.append(error)

    threads = [
        threading.Thread(target=replying, args=([first for first, _ in pairs], world.jia)),
        threading.Thread(target=replying, args=([second for _, second in pairs], world.ding)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not errors and not any(thread.is_alive() for thread in threads)
    assert len(results) == 24 and all(result.done for result in results)
    assert len(_messages(world.url)) == 12


# -- the first step: what is sent, prepared (CHAT-TASK-080) ----------------------------------------


class _Spy:
    """A `prepare` that counts its calls and answers as `inner` does."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = 0

    def __call__(self, connection, conversation):
        self.calls += 1
        return self.inner(connection, conversation)


def _template(world: World, *, channel=None, status="active") -> int:
    channel = world.channel if channel is None else channel
    return _insert(
        world.url,
        "channel_template",
        {
            "channel_id": channel,
            "purpose": "agent_reply",
            "name": f"follow_up_{status}",
            "language": "en",
            "body": "Hello {{1}}, about your order.",
            "slot_count": 1,
            "status": status,
        },
    )


def _prepared(engine, world, conversation, actor, prepare, key="k-1", now=NOW):
    return replies.record(
        engine,
        tenant_id=world.tenant,
        conversation_id=conversation,
        account_id=actor,
        idempotency_key=key,
        prepare=prepare,
        now=now,
    )


@pytest.mark.parametrize("status", ["sent", "pending", "unknown", "taken"])
@pytest.mark.parametrize("what", ["text", "template"])
def test_a_key_already_there_is_answered_first_with_the_window_closed_or_the_template_disabled(
    world, engine, status, what
):
    # The window is closed (no message from the customer yet), the template disabled.
    conversation = _held(world, world.jia)
    disabled = _template(world, status="disabled")
    first = _record(engine, world, conversation, world.jia)
    if status == "sent":
        _report(engine, world, first)
    elif status == "unknown":
        _report(engine, world, first, outcome=replies.NO_ANSWER)
    actor = world.ding if status == "taken" else world.jia
    before = _everything(world.url)
    spy = _Spy(outgoing.text(OTHER_BODY, now=NOW) if what == "text" else outgoing.template(disabled, ["Aminah"]))

    result = _prepared(engine, world, conversation, actor, spy, now=LATER)

    assert spy.calls == 0
    expected = {"sent": None, "pending": "reply_pending", "unknown": "reply_unknown", "taken": "key_taken"}[status]
    assert result.refused == expected
    if status == "sent":
        assert result.already_sent and result.outbound_id == first.outbound_id and result.send is None
    assert _everything(world.url) == before


@pytest.mark.parametrize("kind", ["queued", "with_the_ai", "quiet", "lapsed"])
def test_a_new_key_prepared_and_refused_claims_begins_and_keeps_nothing(world, engine, kind):
    _online(world, world.yi)
    _queued(world, since=MORNING + timedelta(minutes=5))
    yesterday = MORNING - timedelta(days=2)
    conversation = {
        "queued": lambda: _queued(world),
        "with_the_ai": lambda: _conversation(world),
        "quiet": lambda: _conversation(world, channel=world.quiet),
        "lapsed": lambda: _held(world, world.yi, since=yesterday, expires_at=yesterday + timedelta(hours=24)),
    }[kind]()
    before = _everything(world.url)
    spy = _Spy(outgoing.text(OTHER_BODY, now=NOW))

    result = _prepared(engine, world, conversation, world.jia, spy)

    assert spy.calls == 1
    assert (result.refused, result.outbound_id, result.claimed, result.freed_account_id) == (
        "window_closed", None, False, None,
    )
    assert (result.assignee_id, result.assigned_at) == (
        before["customer_conversation"][-1]["assignee_id"], before["customer_conversation"][-1]["assigned_at"],
    )
    assert result.openings is None
    assert _everything(world.url) == before


def test_a_failed_key_prepared_and_refused_is_left_as_it_was(world, engine):
    conversation = _held(world, world.jia)
    first = _record(engine, world, conversation, world.jia)
    _report(engine, world, first, outcome=replies.REJECTED)
    # The round ends: sent again, the reply would claim a round of its own.
    assert operations.handback(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW
    ).done
    before = _everything(world.url)
    spy = _Spy(outgoing.text(OTHER_BODY, now=LATER))

    result = _prepared(engine, world, conversation, world.jia, spy, now=LATER)

    assert spy.calls == 1
    assert (result.refused, result.outbound_id, result.assignee_id) == ("window_closed", None, None)
    assert _everything(world.url) == before
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"], reply["created_at"], reply["round_no"]) == ("failed", BODY, NOW_MS, 1)


def test_the_replier_and_the_assignment_are_checked_before_preparing(world, engine):
    conversation = _held(world, world.yi, last_customer_message_at=NOW_MS)
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.bing))
    before = _everything(world.url)
    spy = _Spy(outgoing.text(OTHER_BODY, now=NOW))

    assert _prepared(engine, world, conversation, world.jia, spy).refused == "not_holder"
    assert _prepared(engine, world, conversation, world.bing, spy).refused == "actor_disabled"
    assert _prepared(engine, world, conversation, world.other_account, spy).refused == "actor_not_found"

    assert spy.calls == 0
    assert _everything(world.url) == before


def test_a_new_key_prepared_keeps_the_text_and_hands_back_what_sending_takes(world, engine):
    yesterday = MORNING - timedelta(days=2)
    conversation = _held(
        world, world.yi, since=yesterday, expires_at=yesterday + timedelta(hours=24), last_customer_message_at=MORNING
    )
    template = _template(world)
    spy = _Spy(outgoing.template(template, ["  Puan Aminah "]))

    result = _prepared(engine, world, conversation, world.jia, spy)

    assert spy.calls == 1
    assert result.done and result.to_send and result.claimed and result.round_no == 2
    assert result.send == outgoing.TemplateSend("follow_up_active", "en", ("Puan Aminah",))
    assert "Aminah" not in repr(result)
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"], reply["round_no"], reply["created_at"]) == (
        "pending", "Hello Puan Aminah, about your order.", 2, NOW_MS,
    )

    assert _report(engine, world, result).status == "sent"
    [message] = _messages(world.url, conversation)
    assert message["content"] == "Hello Puan Aminah, about your order."


def test_a_failed_key_prepared_is_sent_again_with_the_text_of_this_time(world, engine):
    conversation = _held(world, world.jia, last_customer_message_at=NOW_MS)
    first = _record(engine, world, conversation, world.jia)
    _report(engine, world, first, outcome=replies.REJECTED)
    spy = _Spy(outgoing.text(OTHER_BODY, now=NOW))

    again = _prepared(engine, world, conversation, world.jia, spy)

    assert spy.calls == 1 and again.to_send and again.outbound_id == first.outbound_id and again.send is None
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"], reply["created_at"]) == (
        "pending", OTHER_BODY, NOW_MS + timedelta(milliseconds=1),
    )


# -- the second step: sent -----------------------------------------------------------------------


def test_a_reply_sent_writes_the_message_and_the_round_in_one_go(world, engine):
    conversation = _queued(world)
    recorded = _record(engine, world, conversation, world.jia)
    before = _conversation_of(world.url, conversation)

    result = _report(engine, world, recorded)

    assert result.done and result.changed and result.renewed and not result.stale and result.status == "sent"
    after = _conversation_of(world.url, conversation)
    assert after == {
        **before,
        "state": "human",
        "last_human_at": LATER,
        "expires_at": LATER + _idle(),
        "reply_due_at": None,
        "round_last_replier_id": world.jia,
        "last_message_at": LATER,
        "updated_at": LATER,
    }
    assert (result.before, result.after) == (before, after)
    [message] = _messages(world.url, conversation)
    assert message == {
        "id": result.message_id,
        "conversation_id": AUDIT_ID,
        "key_id": before["customer_ref"],
        "channel": "whatsapp",
        "bot_id": BOT_ID,
        "role": "assistant",
        "content": BODY,
        "source": "workbench",
        "created_at": LATER,
        "tenant_id": world.tenant,
        "channel_id": world.channel,
        "customer_ref": before["customer_ref"],
        "agent_account_id": world.jia,
    }
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["sent_at"], reply["body"], reply["created_at"]) == ("sent", LATER, None, NOW_MS)
    # The claim's record, and none for the reply.
    assert [event["kind"] for event in _events(world.url, conversation)] == ["assigned"]


def test_a_reply_sent_is_all_or_nothing(world, engine, monkeypatch):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    before = _everything(world.url)
    # The last statement but one fails, after the message was written.
    monkeypatch.setattr(replies, "_SENT", sa.text("UPDATE agent_outbound SET no_such_column = 1 WHERE id = :id"))

    with pytest.raises(replies.ReplyUnavailable) as raised:
        _report(engine, world, recorded)

    assert BODY not in str(raised.value)
    assert _everything(world.url) == before


def test_moments_written_while_it_waited_are_not_moved_back(world, engine):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    later_still = LATER + timedelta(seconds=10)
    _execute(
        world.url,
        "UPDATE customer_conversation SET last_message_at = %s, updated_at = %s WHERE id = %s",
        (later_still, later_still, conversation),
    )

    assert _report(engine, world, recorded).status == "sent"

    after = _conversation_of(world.url, conversation)
    assert (after["last_message_at"], after["updated_at"], after["last_human_at"]) == (
        later_still, later_still, LATER,
    )


def test_a_reply_sent_after_its_round_ended_changes_only_the_moments(world, engine):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    assert operations.handback(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW
    ).done
    before = _conversation_of(world.url, conversation)

    result = _report(engine, world, recorded)

    assert result.status == "sent" and not result.renewed
    assert _conversation_of(world.url, conversation) == {**before, "last_message_at": LATER, "updated_at": LATER}
    assert len(_messages(world.url, conversation)) == 1


def test_a_reply_sent_after_another_round_began_leaves_that_round(world, engine):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    assert operations.handback(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW
    ).done
    assert operations.claim(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.yi, now=NOW
    ).done
    before = _conversation_of(world.url, conversation)
    assert (before["round_no"], before["reply_due_at"]) == (2, NOW_MS + REPLY_TIMEOUT)

    result = _report(engine, world, recorded)

    assert result.status == "sent" and not result.renewed
    assert _conversation_of(world.url, conversation) == {**before, "last_message_at": LATER, "updated_at": LATER}


@pytest.mark.parametrize("who", ["jia", "ding"])
def test_a_reply_sent_after_it_was_taken_back_and_given_away_leaves_the_new_ones_timer(world, engine, who):
    replier = getattr(world, who)
    conversation = _held(world, world.jia, reply_due_at=NOW_MS + REPLY_TIMEOUT)
    recorded = _record(engine, world, conversation, replier)
    # Taken back and given to 乙 in the meantime.
    given = NOW_MS + timedelta(seconds=1)
    _execute(
        world.url,
        "UPDATE customer_conversation SET assignee_id = %s, assigned_at = %s, reply_due_at = %s WHERE id = %s",
        (world.yi, given, given + REPLY_TIMEOUT, conversation),
    )

    result = _report(engine, world, recorded)

    assert result.renewed
    after = _conversation_of(world.url, conversation)
    assert (after["assignee_id"], after["reply_due_at"]) == (world.yi, given + REPLY_TIMEOUT)
    assert (after["round_last_replier_id"], after["last_human_at"]) == (replier, LATER)


def test_a_supervisors_reply_with_the_assignment_as_it_was_ends_the_wait(world, engine):
    conversation = _held(world, world.jia, reply_due_at=NOW_MS + REPLY_TIMEOUT)
    recorded = _record(engine, world, conversation, world.ding)
    assert _report(engine, world, recorded).renewed
    after = _conversation_of(world.url, conversation)
    assert (after["assignee_id"], after["reply_due_at"], after["round_last_replier_id"]) == (world.jia, None, world.ding)


# -- the second step: refused, no answer, and reports again ---------------------------------------


@pytest.mark.parametrize("outcome, status", [(replies.REJECTED, "failed"), (replies.NO_ANSWER, "unknown")])
def test_refused_or_unanswered_only_the_replys_status_changes(world, engine, outcome, status):
    conversation = _queued(world)
    recorded = _record(engine, world, conversation, world.jia)
    before = _everything(world.url)

    result = _report(engine, world, recorded, outcome=outcome)

    assert (result.status, result.changed, result.renewed, result.message_id) == (status, True, False, None)
    after = _everything(world.url)
    [reply] = after["agent_outbound"]
    assert reply == {**before["agent_outbound"][0], "status": status}
    assert reply["body"] == BODY
    # The claim stays, and its timer runs on.
    assert {**after, "agent_outbound": None} == {**before, "agent_outbound": None}
    assert after["customer_conversation"][-1]["reply_due_at"] == NOW_MS + REPLY_TIMEOUT


def test_one_marked_unknown_and_then_known_sent_is_sent(world, engine):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    # As the loop marks it after 60 seconds (W-09).
    _execute(world.url, "UPDATE agent_outbound SET status = 'unknown' WHERE id = %s", (recorded.outbound_id,))

    result = _report(engine, world, recorded)

    assert result.status == "sent" and result.renewed
    assert len(_messages(world.url, conversation)) == 1
    assert _replies(world.url, conversation)[0]["body"] is None


@pytest.mark.parametrize(
    "outcome, status, changed", [(replies.REJECTED, "failed", True), (replies.NO_ANSWER, "unknown", False)]
)
def test_one_marked_unknown_and_then_refused_or_still_unanswered(world, engine, outcome, status, changed):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    _execute(world.url, "UPDATE agent_outbound SET status = 'unknown' WHERE id = %s", (recorded.outbound_id,))

    result = _report(engine, world, recorded, outcome=outcome)

    assert (result.status, result.changed) == (status, changed)
    assert _replies(world.url, conversation)[0]["status"] == status
    assert _messages(world.url, conversation) == []


@pytest.mark.parametrize("first, status", [(replies.SENT, "sent"), (replies.REJECTED, "failed")])
def test_one_settled_stays_whatever_is_reported_again(world, engine, first, status):
    conversation = _held(world, world.jia)
    recorded = _record(engine, world, conversation, world.jia)
    _report(engine, world, recorded, outcome=first)
    before = _everything(world.url)

    for outcome in replies.OUTCOMES:
        result = _report(engine, world, recorded, outcome=outcome, now=LATER + timedelta(seconds=1))
        assert (result.status, result.changed, result.stale) == (status, False, False), outcome

    assert _everything(world.url) == before
    assert len(_messages(world.url, conversation)) == (1 if first == replies.SENT else 0)


def test_a_report_on_the_time_before_is_ignored_after_the_key_is_sent_again(world, engine, caplog):
    conversation = _held(world, world.jia)
    customer_ref = _conversation_of(world.url, conversation)["customer_ref"]
    first = _record(engine, world, conversation, world.jia)
    _report(engine, world, first, outcome=replies.REJECTED)
    again = _record(engine, world, conversation, world.jia, body=OTHER_BODY)
    before = _everything(world.url)

    with caplog.at_level(logging.INFO, logger=replies.logger.name):
        stale = _report(engine, world, first)

    assert (stale.stale, stale.changed, stale.status) == (True, False, "pending")
    assert _everything(world.url) == before
    assert caplog.records and BODY not in caplog.text and OTHER_BODY not in caplog.text
    assert customer_ref not in caplog.text

    result = _report(engine, world, again)

    assert result.status == "sent"
    [message] = _messages(world.url, conversation)
    assert message["content"] == OTHER_BODY


# -- not assigned: the quiet channel, a tenant without settings, a round from before (D-23) -------


def test_on_a_channel_that_does_not_assign_a_reply_begins_a_round_and_renews_it(world, engine):
    conversation = _conversation(world, channel=world.quiet)
    before = _conversation_of(world.url, conversation)

    recorded = _record(engine, world, conversation, world.jia)

    assert recorded.done and not recorded.claimed
    assert (recorded.round_no, recorded.assignee_id, recorded.assigned_at) == (1, None, None)
    started = {
        **before,
        "state": "human",
        "via": "workbench",
        "since": NOW_MS,
        "last_human_at": NOW_MS,
        "expires_at": NOW_MS + _idle(),
        "round_no": 1,
        "updated_at": NOW_MS,
    }
    assert _conversation_of(world.url, conversation) == started
    assert _replies(world.url, conversation)[0]["round_no"] == 1

    result = _report(engine, world, recorded)

    assert result.status == "sent" and result.renewed
    assert _conversation_of(world.url, conversation) == {
        **started,
        "last_human_at": LATER,
        "expires_at": LATER + _idle(),
        "last_message_at": LATER,
        "updated_at": LATER,
    }
    assert _events(world.url, conversation) == []


def test_on_a_channel_that_does_not_assign_anyone_replies_to_a_round_going_on(world, engine):
    conversation = _handed(world)
    before = _conversation_of(world.url, conversation)

    results = [_record(engine, world, conversation, who, key=f"k-{who}") for who in (world.yi, world.bing)]

    assert all(result.done and result.round_no == 1 for result in results)
    assert _conversation_of(world.url, conversation) == before
    _report(engine, world, results[1])
    after = _conversation_of(world.url, conversation)
    assert (after["round_last_replier_id"], after["assignee_id"], after["round_origin"]) == (None, None, None)
    assert _events(world.url, conversation) == []


def test_a_tenant_without_settings_is_one_whose_channel_does_not_assign(world, engine):
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    conversation = _conversation(world)

    recorded = _record(engine, world, conversation, world.jia)

    assert recorded.done and not recorded.claimed
    after = _conversation_of(world.url, conversation)
    assert (after["state"], after["round_origin"], after["assignee_id"]) == ("human", None, None)
    assert _rows(world.url, "SELECT * FROM assignment_settings WHERE tenant_id = %s", (world.tenant,)) == []


def test_a_round_from_before_the_channel_assigned_is_replied_to_as_one_not_assigned(world, engine):
    conversation = _handed(world, channel=world.channel)
    before = _conversation_of(world.url, conversation)

    recorded = _record(engine, world, conversation, world.yi)

    assert recorded.done and not recorded.claimed and recorded.assignee_id is None
    assert _conversation_of(world.url, conversation) == before

    assert _report(engine, world, recorded).renewed
    after = _conversation_of(world.url, conversation)
    assert after == {
        **before,
        "last_human_at": LATER,
        "expires_at": LATER + _idle(),
        "last_message_at": LATER,
        "updated_at": LATER,
    }
    assert _events(world.url, conversation) == []


def test_a_round_from_before_the_channel_assigned_and_now_over_is_claimed(world, engine):
    conversation = _handed(world, channel=world.channel, expires_at=MORNING + timedelta(hours=1))

    recorded = _record(engine, world, conversation, world.yi)

    assert recorded.done and recorded.claimed and recorded.round_no == 2
    after = _conversation_of(world.url, conversation)
    assert (after["round_origin"], after["assignee_id"]) == ("staff", world.yi)
    assert [event["kind"] for event in _events(world.url, conversation)] == ["round_ended", "round_started", "assigned"]


def test_on_a_channel_that_does_not_assign_a_reply_sent_after_its_round_renews_nothing(world, engine):
    conversation = _handed(world, expires_at=NOW_MS + timedelta(seconds=1))
    recorded = _record(engine, world, conversation, world.jia)
    before = _conversation_of(world.url, conversation)

    result = _report(engine, world, recorded)

    assert result.status == "sent" and not result.renewed
    assert _conversation_of(world.url, conversation) == {**before, "last_message_at": LATER, "updated_at": LATER}


# -- the switch turned while it waited, and the commands that change a channel --------------------


def test_a_channel_switched_on_while_it_waited_is_replied_to_as_one_that_assigns(world, engine):
    conversation = _conversation(world, channel=world.quiet)

    result = _waiting_on(
        "SELECT id FROM tenant WHERE id = %s FOR UPDATE",
        (world.tenant,),
        lambda cursor: cursor.execute("UPDATE channel SET assignment_enabled = 1 WHERE id = %s", (world.quiet,)),
        lambda: _record(engine, world, conversation, world.jia),
        world,
    )

    assert result.done and result.claimed and result.assignee_id == world.jia
    after = _conversation_of(world.url, conversation)
    assert (after["round_origin"], after["assignee_id"]) == ("staff", world.jia)


def test_a_channel_switched_off_while_it_waited_is_replied_to_as_one_that_does_not(world, engine):
    conversation = _queued(world)

    def switch_off(cursor):
        # As CHAT-TASK-053 would: the switch off, the conversation's assignment cleared.
        cursor.execute("UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel,))
        cursor.execute(
            "UPDATE customer_conversation SET round_origin = NULL, group_id = NULL, queued_at = NULL WHERE id = %s",
            (conversation,),
        )

    result = _waiting_on(
        "SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE",
        (world.tenant,),
        switch_off,
        lambda: _record(engine, world, conversation, world.jia),
        world,
    )

    assert result.done and not result.claimed and result.assignee_id is None
    after = _conversation_of(world.url, conversation)
    assert (after["state"], after["round_origin"], after["assignee_id"]) == ("requested", None, None)
    assert _events(world.url, conversation) == []


def test_replies_and_the_commands_that_change_a_channel_do_not_deadlock(world, engine):
    conversations = [_conversation(world, channel=world.quiet) for _ in range(8)]
    errors = []
    done = []

    def commands():
        try:
            for limit in range(101, 117):
                with engine.begin() as connection:
                    tenancy_service.set_channel_daily_limit(
                        connection, actor="ops@example", phone_number_id=QUIET_NUMBER_ID, daily_limit=limit
                    )
        except Exception as error:  # the test fails on it below
            errors.append(error)

    def replying():
        try:
            for conversation in conversations:
                recorded = _record(engine, world, conversation, world.jia)
                done.append(_report(engine, world, recorded))
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=commands), threading.Thread(target=replying)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert not errors and not any(thread.is_alive() for thread in threads)
    assert [result.status for result in done] == ["sent"] * len(conversations)
    assert _rows(world.url, "SELECT daily_limit FROM channel WHERE id = %s", (world.quiet,)) == [{"daily_limit": 116}]
