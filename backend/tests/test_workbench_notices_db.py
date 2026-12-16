"""Page notices, against a database (CHAT-TASK-059).

DESIGN_WORKBENCH.md 0.4 sections 5.10 and 10. Every test here is marked
`integration` and starts from an empty database migrated to head, with a
tenant written straight in: a WhatsApp channel that assigns, the sales group
(the default) of 甲 (`jia`) and the after-sales group of 丙 (`bing`); 丁
(`ding`), an enabled supervisor; 戊 (`wu`), Acuven staff's supervisor not yet
expired; 己 (`ji`), a disabled supervisor; 庚 (`geng`), Acuven staff's
supervisor past its expiry. A second tenant has a supervisor of its own, who
is never told. Everyone starts away. The notices are written in a
transaction of the test's, as the loop and the settings API will call them.
Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest
import sqlalchemy as sa

from app.tenancy import db as tenancy_db
from app.workbench import bulk, notices, timers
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

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
DAY = timedelta(hours=24)
REPLY_TIMEOUT = timedelta(seconds=300)
CUSTOMER = "60123450059"
BODY = "我的订单到哪里了"


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    engine = tenancy_db.engine_from_url(database, feature="the notice tests")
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


def _notices(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM workbench_notice ORDER BY id")
    return [{key: value for key, value in row.items() if key != "id"} for row in rows]


def _notice(tenant, account, kind, *, conversation=None, group=None, subject=None) -> dict:
    return {
        "tenant_id": tenant,
        "account_id": account,
        "kind": kind,
        "customer_conversation_id": conversation,
        "group_id": group,
        "subject_account_id": subject,
        "created_at": NOW,
        "read_at": None,
        "whatsapp_sent_at": None,
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    sales: int
    after_sales: int
    jia: int
    bing: int
    ding: int
    wu: int
    ji: int
    geng: int
    other_tenant: int
    other_supervisor: int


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
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    wu = _insert(
        url,
        "workbench_account",
        account_row(tenant, "wu", role="supervisor", platform_staff=1, expires_at=NOW + DAY, created_at=CREATED),
    )
    ji = _insert(
        url,
        "workbench_account",
        account_row(tenant, "ji", role="supervisor", disabled_at=MORNING, created_at=CREATED),
    )
    geng = _insert(
        url,
        "workbench_account",
        account_row(tenant, "geng", role="supervisor", platform_staff=1, expires_at=NOW, created_at=CREATED),
    )
    for group, account in ((sales, jia), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_supervisor = _insert(
        url, "workbench_account", account_row(other_tenant, "ding", role="supervisor", created_at=CREATED)
    )
    return World(
        url, tenant, channel, sales, after_sales, jia, bing, ding, wu, ji, geng, other_tenant, other_supervisor
    )


_refs = iter(range(60300590001, 60300599999))


def _conversation(world: World, customer=None, **values) -> int:
    customer = str(next(_refs)) if customer is None else customer
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.channel, customer, **values))


def _customer_round(**overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + DAY,
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": MORNING,
    }
    return {**row, **overrides}


def _queued(world: World, group: int) -> int:
    return _conversation(world, **_customer_round(group_id=group, queued_at=MORNING))


def _assigned(world: World, account: int, customer=None) -> int:
    """The customer's round, given to `account` and waiting for their first reply until NOW."""
    return _conversation(
        world,
        customer,
        **_customer_round(
            group_id=world.sales, assignee_id=account, assigned_at=NOW - REPLY_TIMEOUT, reply_due_at=NOW
        ),
    )


def _reclaimed(world: World, conversation: int, account: int, *, group=None, ended=False) -> timers.Reclaimed:
    return timers.Reclaimed(
        tenant_id=world.tenant,
        channel_id=world.channel,
        conversation_id=conversation,
        round_no=1,
        account_id=account,
        group_id=group,
        ended=ended,
    )


# -- queue_waiting ---------------------------------------------------------------------------


def test_queue_waiting_goes_to_enabled_supervisors_not_past_their_expiry(engine, world):
    conversation = _queued(world, world.after_sales)

    with engine.begin() as connection:
        written = notices.queue_waiting(
            connection, tenant_id=world.tenant, group_id=world.after_sales, now=NOW, conversation_id=conversation
        )

    assert written == (
        notices.Notice(world.ding, "queue_waiting"),
        notices.Notice(world.wu, "queue_waiting"),
    )
    assert _notices(world.url) == [
        _notice(world.tenant, account, "queue_waiting", conversation=conversation, group=world.after_sales)
        for account in (world.ding, world.wu)
    ]


def test_queue_waiting_with_no_supervisor_to_tell_writes_nothing(engine, world):
    _execute(
        world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id IN (%s, %s)", (MORNING, world.ding, world.wu)
    )

    with engine.begin() as connection:
        written = notices.queue_waiting(connection, tenant_id=world.tenant, group_id=world.sales, now=NOW)

    assert written == ()
    assert _notices(world.url) == []


def test_another_tenants_group_writes_nothing(engine, world):
    other_group = _insert(world.url, "agent_group", group_row(world.other_tenant, "Sales"))

    with pytest.raises(ValueError):
        with engine.begin() as connection:
            notices.queue_waiting(connection, tenant_id=world.tenant, group_id=other_group, now=NOW)

    assert _notices(world.url) == []


# -- a group deleted --------------------------------------------------------------------------


def test_a_group_deleted_into_the_empty_default_queue_tells_the_supervisors(engine, world):
    conversation = _queued(world, world.after_sales)

    with engine.begin() as connection:
        result = bulk.delete_group(
            connection, tenant_id=world.tenant, group_id=world.after_sales, actor_id=world.ding, now=NOW
        )
        written = notices.group_deleted(connection, result, tenant_id=world.tenant, now=NOW)

    assert result.moved == (conversation,) and result.default_queue_was_empty
    assert [notice.account_id for notice in written] == [world.ding, world.wu]
    assert _notices(world.url) == [
        _notice(world.tenant, account, "queue_waiting", group=world.sales) for account in (world.ding, world.wu)
    ]


def test_a_group_deleted_into_a_default_queue_with_conversations_tells_no_one(engine, world):
    _queued(world, world.sales)
    _queued(world, world.after_sales)

    with engine.begin() as connection:
        result = bulk.delete_group(
            connection, tenant_id=world.tenant, group_id=world.after_sales, actor_id=world.ding, now=NOW
        )
        written = notices.group_deleted(connection, result, tenant_id=world.tenant, now=NOW)

    assert not result.default_queue_was_empty
    assert written == ()
    assert _notices(world.url) == []


# -- a conversation taken back on time --------------------------------------------------------


def test_a_reclaim_tells_the_supervisors_and_the_colleague(engine, world):
    conversation = _assigned(world, world.jia)
    [reclaimed] = timers.reclaim_due(engine, now=NOW).reclaimed
    assert (reclaimed.account_id, reclaimed.group_id, reclaimed.ended) == (world.jia, world.sales, False)

    with engine.begin() as connection:
        written = notices.reclaimed(connection, reclaimed, now=NOW)

    assert written == (
        notices.Notice(world.ding, "reply_timeout"),
        notices.Notice(world.wu, "reply_timeout"),
        notices.Notice(world.jia, "reclaimed_from_you"),
    )
    about = {"conversation": conversation, "group": world.sales}
    assert _notices(world.url) == [
        _notice(world.tenant, world.ding, "reply_timeout", subject=world.jia, **about),
        _notice(world.tenant, world.wu, "reply_timeout", subject=world.jia, **about),
        _notice(world.tenant, world.jia, "reclaimed_from_you", **about),
    ]


def test_a_supervisor_taken_back_from_gets_reclaimed_from_you_alone(engine, world):
    conversation = _assigned(world, world.ding)

    with engine.begin() as connection:
        notices.reclaimed(connection, _reclaimed(world, conversation, world.ding, group=world.sales), now=NOW)

    assert [(row["account_id"], row["kind"]) for row in _notices(world.url)] == [
        (world.wu, "reply_timeout"),
        (world.ding, "reclaimed_from_you"),
    ]


def test_a_round_ended_without_a_group_names_the_conversation_alone(engine, world):
    conversation = _conversation(world)

    with engine.begin() as connection:
        notices.reclaimed(connection, _reclaimed(world, conversation, world.jia, ended=True), now=NOW)

    assert {(row["customer_conversation_id"], row["group_id"]) for row in _notices(world.url)} == {
        (conversation, None)
    }


def test_a_reclaim_with_no_supervisor_still_tells_the_colleague(engine, world):
    _execute(world.url, "UPDATE workbench_account SET role = 'agent', platform_staff = 0, expires_at = NULL")
    conversation = _assigned(world, world.jia)

    with engine.begin() as connection:
        written = notices.reclaimed(
            connection, _reclaimed(world, conversation, world.jia, group=world.sales), now=NOW
        )

    assert written == (notices.Notice(world.jia, "reclaimed_from_you"),)


# -- in the caller's transaction ---------------------------------------------------------------


def test_a_rollback_leaves_no_notice(engine, world):
    conversation = _assigned(world, world.jia)

    with engine.connect() as connection:
        transaction = connection.begin()
        notices.queue_waiting(
            connection, tenant_id=world.tenant, group_id=world.sales, now=NOW, conversation_id=conversation
        )
        notices.reclaimed(connection, _reclaimed(world, conversation, world.jia, group=world.sales), now=NOW)
        # The caller's own transaction sees them, uncommitted.
        assert len(connection.execute(sa.text("SELECT id FROM workbench_notice")).all()) == 5
        transaction.rollback()

    assert _notices(world.url) == []


def test_nothing_is_committed_before_the_caller_commits(engine, world):
    with engine.connect() as connection:
        transaction = connection.begin()
        notices.queue_waiting(connection, tenant_id=world.tenant, group_id=world.sales, now=NOW)
        # Another connection sees nothing yet.
        assert _notices(world.url) == []
        transaction.commit()

    assert len(_notices(world.url)) == 2


def test_no_notice_holds_a_customers_number_or_words(engine, world):
    conversation = _assigned(world, world.jia, CUSTOMER)

    with engine.begin() as connection:
        notices.queue_waiting(
            connection, tenant_id=world.tenant, group_id=world.sales, now=NOW, conversation_id=conversation
        )
        notices.reclaimed(connection, _reclaimed(world, conversation, world.jia, group=world.sales), now=NOW)

    rows = _notices(world.url)
    assert rows
    for row in rows:
        assert set(row) == {
            "tenant_id", "account_id", "kind", "customer_conversation_id", "group_id", "subject_account_id",
            "created_at", "read_at", "whatsapp_sent_at",
        }
        for value in row.values():
            assert CUSTOMER not in str(value) and BODY not in str(value)
    assert world.other_supervisor not in {row["account_id"] for row in rows}
