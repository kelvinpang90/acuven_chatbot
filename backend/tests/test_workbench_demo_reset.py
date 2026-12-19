"""The Demo's reset of the workbench's assignment, against a database (CHAT-TASK-089).

DESIGN_WORKBENCH.md 0.5 D-20, sections 5.8, 5.9 and 12, and W-16's second
half. Every test here is marked `integration` and starts from an empty
database migrated to head as the Demo's, with three tenants written straight
in: the industry demo tenant (its slug from bots/registry.py's
`demo_tenant`), with two WhatsApp channels that assign and one that does not,
the sales group (the default) of 甲 (`jia`) and 乙 (`yi`), the after-sales
group, and 丁 (`ding`), a supervisor; another tenant of the demo kind, and a
customer's, each with a channel that assigns, a colleague online and a round
in its queue, for everything that must not change. Every row written passes
the database's own checks (5.8), or the write would fail. Numbers are plainly
examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.bots import registry
from app.config import settings
from app.tasks import cleanup
from app.tenancy import db as tenancy_db
from app.workbench import demo_reset, operations
from tests.test_migrations import (
    account_row,
    at_head,
    category_row,
    channel_row,
    conversation_row,
    event_row,
    group_row,
    insert,
    member_row,
    meta_app_row,
    notice_row,
    outbound_row,
    raw,
    settings_row,
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 19, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 19, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 19, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
DAY = timedelta(hours=24)
REPLY_TIMEOUT = timedelta(seconds=300)
AUDIT_ID = "00000000-0000-4000-8000-000000000089"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head as the Demo's."""
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the demo reset tests")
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


# Each table of a tenant's, and its order.
_BY_TENANT = (
    ("customer_conversation", "id"),
    ("assignment_event", "id"),
    ("workbench_notice", "id"),
    ("workbench_account", "id"),
    ("assignment_settings", "tenant_id"),
    ("channel", "id"),
    ("agent_group", "id"),
    ("conversation_category", "id"),
    ("agent_outbound", "id"),
    ("config_change", "id"),
    ("chat_messages", "id"),
)
# What the reset changes; the rest of a tenant's is kept to the row.
_RESET = ("customer_conversation", "assignment_event", "workbench_notice", "workbench_account")


def _of_tenant(url, tenant) -> dict:
    rows = {
        table: _rows(url, f"SELECT * FROM {table} WHERE tenant_id = %s ORDER BY {key}", (tenant,))
        for table, key in _BY_TENANT
    }
    rows["agent_group_member"] = _rows(
        url,
        "SELECT m.* FROM agent_group_member m JOIN agent_group g ON g.id = m.group_id"
        " WHERE g.tenant_id = %s ORDER BY m.group_id, m.account_id",
        (tenant,),
    )
    rows["channel_template"] = _rows(
        url,
        "SELECT t.* FROM channel_template t JOIN channel c ON c.id = t.channel_id WHERE c.tenant_id = %s ORDER BY t.id",
        (tenant,),
    )
    rows["tenant"] = _rows(url, "SELECT * FROM tenant WHERE id = %s", (tenant,))
    return rows


def _kept(rows: dict) -> dict:
    return {table: value for table, value in rows.items() if table not in _RESET}


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    second: int
    off: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    ding: int
    other_demo: int
    customer: int


_refs = iter(range(60300000001, 60399999999))
_numbers = iter(range(300, 999))


def _a_tenant_with_a_queue(url, app, slug, kind) -> int:
    """Another tenant: a channel that assigns, a colleague online, a round queued, its records and a notice."""
    tenant = _insert(url, "tenant", tenant_row(slug, kind=kind, default_handover="workbench"))
    channel = _insert(url, "channel", channel_row(tenant, app, str(next(_numbers)), assignment_enabled=1))
    group = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=group))
    account = _insert(url, "workbench_account", account_row(tenant, "jia", presence="online", created_at=CREATED))
    _insert(url, "agent_group_member", member_row(group, account))
    conversation = _insert(
        url,
        "customer_conversation",
        conversation_row(tenant, channel, str(next(_refs)), **_customer_round(group_id=group, queued_at=MORNING)),
    )
    _insert(url, "assignment_event", event_row(tenant, conversation, created_at=MORNING))
    _insert(url, "workbench_notice", notice_row(
        tenant, account, kind="queue_waiting", customer_conversation_id=conversation, group_id=group
    ))
    return tenant


@pytest.fixture
def world(database) -> World:
    url = database
    app = _insert(url, "meta_app", meta_app_row())
    tenant = _insert(url, "tenant", tenant_row(registry.demo_tenant(), kind="demo", default_handover="workbench"))
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    second = _insert(url, "channel", channel_row(tenant, app, "112", assignment_enabled=1))
    off = _insert(url, "channel", channel_row(tenant, app, "113"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, ding)):
        _insert(url, "agent_group_member", member_row(group, account))
    _insert(url, "conversation_category", category_row(tenant, after_sales))
    _insert(url, "channel_template", template_row(channel))

    other_demo = _a_tenant_with_a_queue(url, app, "other-demo", "demo")
    customer = _a_tenant_with_a_queue(url, app, "customer-example", "customer")
    return World(url, tenant, channel, second, off, sales, after_sales, jia, yi, ding, other_demo, customer)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


def _conversation(world: World, *, channel=None, **values) -> int:
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, str(next(_refs)), **values))


def _customer_round(since=MORNING, **overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + DAY,
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": since,
        "last_message_at": since,
    }
    return {**row, **overrides}


def _grouping(world: World, **overrides) -> int:
    """The customer asked for a person; the menu is out, no group yet."""
    return _conversation(
        world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1]", **overrides)
    )


def _queued(world: World, channel=None, **overrides) -> int:
    return _conversation(world, channel=channel, **_customer_round(group_id=world.sales, queued_at=MORNING, **overrides))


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


def _phone(world: World, **overrides) -> int:
    """A phone replied in the customer's round; no one has it: left as it is (R-9.29)."""
    return _conversation(
        world, **_customer_round(state="human", last_human_at=MORNING, phone_touched=1, group_id=world.sales, **overrides)
    )


def _from_before(world: World, **overrides) -> int:
    """A round that began before the channel assigned (D-23): no origin."""
    row = {
        "state": "human",
        "via": "workbench",
        "since": MORNING,
        "last_human_at": MORNING,
        "expires_at": NOW_MS + timedelta(hours=1),
        "round_no": 1,
        "updated_at": MORNING,
    }
    return _conversation(world, **{**row, **overrides})


def _on_hold(world: World) -> int:
    """`#hold` from a management number: kept 30 days."""
    return _conversation(
        world,
        **_customer_round(
            state="human", via="admin", last_human_at=MORNING, hold=1, expires_at=NOW_MS + timedelta(days=30),
            round_origin="staff", phone_touched=1,
        ),
    )


def _lapsed(world: World, account: int) -> int:
    """`account`'s round from two days ago, long past its expiry and not yet ended by the loop."""
    since = MORNING - timedelta(days=2)
    return _held(world, account, since=since, expires_at=since + DAY)


_BOTTOM = {
    "round_origin": None,
    "group_id": None,
    "grouping_due_at": None,
    "menu_options": None,
    "queued_at": None,
    "assignee_id": None,
    "assigned_at": None,
    "reply_due_at": None,
    "phone_touched": 0,
    "round_last_replier_id": None,
}


def _ended(before: dict, last_agent) -> dict:
    """The row with its round ended."""
    top = {"state": "ai", "via": None, "since": None, "last_human_at": None, "expires_at": None, "hold": 0}
    return {**before, **top, **_BOTTOM, "last_agent_id": last_agent, "updated_at": NOW_MS}


def _reset(engine, now=NOW, slug=None):
    return demo_reset.reset(engine, slug=registry.demo_tenant() if slug is None else slug, now=now)


def _records(world: World) -> dict:
    """The records of the tenant's, beside the rounds, that the reset must keep."""
    url, tenant = world.url, world.tenant
    conversation = _conversation(world, channel=world.off)
    customer_ref = _conversation_of(url, conversation)["customer_ref"]
    _insert(url, "chat_messages", {
        "conversation_id": AUDIT_ID,
        "key_id": customer_ref,
        "channel": "whatsapp",
        "bot_id": "retail",
        "role": "user",
        "content": "Hello",
        "source": "text",
        "created_at": MORNING,
        "tenant_id": tenant,
        "channel_id": world.off,
        "customer_ref": customer_ref,
        "agent_account_id": None,
    })
    _insert(url, "agent_outbound", outbound_row(tenant, conversation, world.jia, status="sent", body=None))
    _insert(url, "agent_outbound", outbound_row(tenant, conversation, world.yi, key="k-2", status="failed"))
    _insert(url, "config_change", {
        "tenant_id": tenant,
        "actor": "workbench:ding",
        "action": "assignment_settings.update",
        "target_type": "tenant",
        "target_id": tenant,
        "changes": json.dumps({"max_auto_assigned": {"from": 5, "to": 3}}),
        "created_at": MORNING,
    })
    return {"conversation": conversation, "customer_ref": customer_ref}


# -- the rounds ----------------------------------------------------------------------------------


def test_every_round_going_on_on_a_channel_that_assigns_is_ended(world, engine):
    grouping = _grouping(world)
    queued = _queued(world)
    replied = _held(world, world.jia, reply_due_at=NOW_MS + REPLY_TIMEOUT)
    # 乙 has it and has not replied this round; 甲 is the colleague before.
    waiting = _held(world, world.yi, round_last_replier_id=None, last_agent_id=world.jia, reply_due_at=NOW_MS)
    phone = _phone(world, round_last_replier_id=world.yi)
    from_before = _from_before(world, last_agent_id=world.yi)
    on_hold = _on_hold(world)
    lapsed = _lapsed(world, world.ding)
    elsewhere = _queued(world, channel=world.second)
    expected = {
        grouping: None,
        queued: None,
        replied: world.jia,
        waiting: world.jia,
        phone: world.yi,
        from_before: world.yi,
        on_hold: None,
        lapsed: world.ding,
        elsewhere: None,
    }
    before = {conversation: _conversation_of(world.url, conversation) for conversation in expected}
    for conversation in expected:
        _insert(world.url, "assignment_event", event_row(world.tenant, conversation, created_at=MORNING))

    result = _reset(engine)

    assert result.found and result.rounds_ended == len(expected)
    # The records there were, and the round_ended just written for each.
    assert result.events_deleted == 2 * len(expected)
    for conversation, last_agent in expected.items():
        assert _conversation_of(world.url, conversation) == _ended(before[conversation], last_agent), conversation
    assert _rows(world.url, "SELECT * FROM assignment_event WHERE tenant_id = %s", (world.tenant,)) == []


def test_with_the_ai_already_a_conversation_is_left_as_it_is(world, engine):
    with_ai = _conversation(world, last_agent_id=world.jia, round_no=4, last_message_at=MORNING)
    before = _conversation_of(world.url, with_ai)

    result = _reset(engine)

    assert result.rounds_ended == 0
    assert _conversation_of(world.url, with_ai) == before


# -- the records, the notices, the colleagues, and what is kept -------------------------------------


def test_the_records_and_notices_go_everyone_is_away_and_the_rest_is_kept_to_the_row(world, engine):
    queued = _queued(world)
    _records(world)
    _insert(world.url, "assignment_event", event_row(world.tenant, queued, created_at=MORNING))
    for notice in (
        notice_row(world.tenant, world.ding, kind="queue_waiting", customer_conversation_id=queued, group_id=world.sales),
        notice_row(world.tenant, world.ding, kind="reply_timeout", customer_conversation_id=queued, read_at=MORNING),
        notice_row(world.tenant, world.jia, kind="reclaimed_from_you", customer_conversation_id=queued),
        notice_row(world.tenant, world.ding, subject_account_id=world.yi, whatsapp_sent_at=MORNING),
    ):
        _insert(world.url, "workbench_notice", notice)
    _online(world, world.jia, world.ding)
    before = _of_tenant(world.url, world.tenant)

    result = _reset(engine)

    assert (result.rounds_ended, result.events_deleted, result.notices_deleted, result.went_away) == (1, 2, 4, 2)
    after = _of_tenant(world.url, world.tenant)
    assert after["assignment_event"] == [] and after["workbench_notice"] == []
    assert after["workbench_account"] == [{**row, "presence": "away"} for row in before["workbench_account"]]
    assert _kept(after) == _kept(before)
    assert len(before["chat_messages"]) == 1 and len(before["agent_outbound"]) == 2
    assert len(before["config_change"]) == 1 and len(before["channel_template"]) == 1
    assert len(before["conversation_category"]) == 1 and len(before["agent_group_member"]) == 3
    # The conversations' rows themselves stay: only the round's columns changed.
    assert [row["id"] for row in after["customer_conversation"]] == [row["id"] for row in before["customer_conversation"]]


def test_a_channel_that_does_not_assign_and_the_other_tenants_are_not_touched(world, engine):
    # On the channel that does not assign: a round as R-4.5 has it, no origin, and its record.
    off_round = _conversation(
        world, channel=world.off, state="human", via="workbench", since=MORNING, last_human_at=MORNING,
        expires_at=MORNING + DAY, round_no=1, updated_at=MORNING,
    )
    _queued(world)
    before_off = _conversation_of(world.url, off_round)
    others = {tenant: _of_tenant(world.url, tenant) for tenant in (world.other_demo, world.customer)}

    result = _reset(engine)

    assert result.rounds_ended == 1
    assert _conversation_of(world.url, off_round) == before_off
    for tenant, rows in others.items():
        assert _of_tenant(world.url, tenant) == rows, tenant
        assert rows["customer_conversation"][0]["queued_at"] == MORNING
        assert rows["assignment_event"] and rows["workbench_notice"]
        assert rows["workbench_account"][0]["presence"] == "online"


def test_a_second_run_finds_nothing_to_do(world, engine):
    _queued(world)
    _held(world, world.jia)
    _insert(world.url, "workbench_notice", notice_row(world.tenant, world.ding))
    _online(world, world.yi)
    first = _reset(engine)
    assert (first.rounds_ended, first.notices_deleted, first.went_away) == (2, 1, 1)
    after_first = _of_tenant(world.url, world.tenant)

    second = _reset(engine, now=NOW + timedelta(minutes=5))

    assert second == demo_reset.Reset()
    assert _of_tenant(world.url, world.tenant) == after_first


def test_a_tenant_without_settings_has_its_notices_deleted_and_its_colleagues_away_only(world, engine):
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    # The switch is on, but with no settings row the channel does not assign (5.4).
    queued = _queued(world)
    before_row = _conversation_of(world.url, queued)
    _insert(world.url, "workbench_notice", notice_row(world.tenant, world.ding))
    _online(world, world.jia)

    result = _reset(engine)

    assert result == demo_reset.Reset(notices_deleted=1, went_away=1)
    assert _conversation_of(world.url, queued) == before_row
    after = _of_tenant(world.url, world.tenant)
    assert after["workbench_notice"] == []
    assert {row["presence"] for row in after["workbench_account"]} == {"away"}


def test_no_tenant_with_the_slug_is_found_false_and_nothing_changes(world, engine):
    _queued(world)
    before = _of_tenant(world.url, world.tenant)

    result = _reset(engine, slug="no-such-demo")

    assert result == demo_reset.Reset(found=False)
    assert _of_tenant(world.url, world.tenant) == before


def test_a_round_started_while_it_waits_for_the_settings_row_is_ended_too(world, engine):
    with_ai = _conversation(world)
    results = []

    with engine.connect() as connection:
        transaction = connection.begin()
        assert operations.lock(connection, tenant_id=world.tenant, conversation_ids=(with_ai,)) is not None
        connection.execute(
            sa.text(
                "UPDATE customer_conversation SET state = 'requested', via = 'customer', since = :at,"
                " expires_at = :expires, round_no = 1, round_origin = 'customer', group_id = :group,"
                " queued_at = :at WHERE id = :id"
            ),
            {"at": MORNING, "expires": MORNING + DAY, "group": world.sales, "id": with_ai},
        )
        thread = threading.Thread(target=lambda: results.append(_reset(engine)))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive()
    [result] = results
    assert result.rounds_ended == 1
    assert _conversation_of(world.url, with_ai)["state"] == "ai"


def test_a_channel_switched_on_while_it_waits_for_the_settings_row_is_reset_too(world, engine):
    queued = _queued(world, channel=world.off)
    results = []

    with engine.connect() as connection:
        transaction = connection.begin()
        assert operations.lock(connection, tenant_id=world.tenant) is not None
        connection.execute(sa.text("UPDATE channel SET assignment_enabled = 1 WHERE id = :id"), {"id": world.off})
        thread = threading.Thread(target=lambda: results.append(_reset(engine)))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive()
    [result] = results
    assert result.rounds_ended == 1
    assert _conversation_of(world.url, queued)["state"] == "ai"


# -- as the cleanup's last step -----------------------------------------------------------------------


def test_the_cleanup_resets_it_on_the_demo_instance_and_its_line_names_no_customer(world):
    queued = _queued(world)
    customer_ref = _conversation_of(world.url, queued)["customer_ref"]
    _online(world, world.jia)
    report = cleanup.Report()

    with patch.object(settings, "chatbot_env", "demo"), patch.object(settings, "mysql_url", world.url):
        cleanup._reset_workbench(report)

    assert report.ok
    assert report.workbench == (
        "1 round(s) ended, 1 record(s) and 0 notice(s) deleted, 1 online colleague(s) set away"
    )
    assert customer_ref not in "\n".join(report.lines())
    assert _conversation_of(world.url, queued)["state"] == "ai"


def test_the_cleanup_does_not_touch_a_database_recorded_as_another_instance(world):
    queued = _queued(world)
    _online(world, world.jia)
    _execute(world.url, "UPDATE chatbot_instance SET env = 'production'")
    before = _of_tenant(world.url, world.tenant)
    report = cleanup.Report()

    with patch.object(settings, "chatbot_env", "demo"), patch.object(settings, "mysql_url", world.url):
        cleanup._reset_workbench(report)

    [problem] = report.problems
    assert "production" in problem and report.workbench == "not reset"
    assert _of_tenant(world.url, world.tenant) == before
    assert _conversation_of(world.url, queued)["queued_at"] == MORNING


def test_the_cleanup_reports_no_demo_tenant(world):
    _execute(world.url, "UPDATE tenant SET slug = 'renamed-demo' WHERE id = %s", (world.tenant,))
    report = cleanup.Report()

    with patch.object(settings, "chatbot_env", "demo"), patch.object(settings, "mysql_url", world.url):
        cleanup._reset_workbench(report)

    [problem] = report.problems
    assert registry.demo_tenant() in problem and report.workbench == "not reset"
