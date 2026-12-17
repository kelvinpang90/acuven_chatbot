"""Whether the AI answers, read from a database (CHAT-TASK-062).

DESIGN_WORKBENCH.md 0.4 sections 6.1 and 7.4 and D-1: `answering.read` against
an empty database migrated to head, with a tenant written straight in -- a
WhatsApp channel that assigns, a second channel of the same tenant, the sales
group and 甲 (`jia`) in it. Every test here is marked `integration`. Numbers
are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest

from app.tenancy import db as tenancy_db
from app.workbench import answering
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

NOW = datetime(2026, 12, 17, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 17, 8, 0, 0)
YESTERDAY = MORNING - timedelta(days=1)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
NUMBER = "60123450001"


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    engine = tenancy_db.engine_from_url(database, feature="the answering tests")
    yield engine
    engine.dispose()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        id_ = insert(conn, table, values)
        conn.commit()
        return id_
    finally:
        conn.close()


def _count(url) -> int:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT COUNT(*) FROM customer_conversation")
            return cursor.fetchone()[0]
    finally:
        conn.close()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    other_channel: int
    sales: int
    jia: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    other_channel = _insert(
        url, "channel", channel_row(tenant, app, "222", display_number="60123456780", assignment_enabled=1)
    )
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    _insert(url, "agent_group_member", member_row(sales, jia))
    return World(url, tenant, channel, other_channel, sales, jia)


def _customer_round(since=MORNING, **overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + timedelta(hours=24),
        "round_no": 2,
        "round_origin": "customer",
        "updated_at": since,
    }
    return {**row, **overrides}


def _new(world: World, channel: int, **values) -> int:
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, NUMBER, **values))


def test_no_row_is_no_round_answered_and_no_row_is_made(world, engine):
    reading = answering.read(world.channel, NUMBER, NOW, engine=engine)

    assert reading == answering.Reading(answering.NO_ROUND)
    assert reading.answers
    assert _count(world.url) == 0


def test_the_same_customer_on_another_channel_is_not_this_channels(world, engine):
    other = _new(
        world,
        world.other_channel,
        **_customer_round(state="human", last_human_at=MORNING, group_id=world.sales, assignee_id=world.jia,
                          assigned_at=MORNING),
    )

    assert answering.read(world.channel, NUMBER, NOW, engine=engine) == answering.Reading(answering.NO_ROUND)
    assert answering.read(world.other_channel, NUMBER, NOW, engine=engine) == answering.Reading(
        answering.ASSIGNED, conversation_id=other, round_no=2, round_origin="customer"
    )


def test_a_row_is_read_with_its_id_round_and_origin(world, engine):
    conversation = _new(world, world.channel, **_customer_round(grouping_due_at=NOW, menu_options="[4, 5]"))

    reading = answering.read(world.channel, NUMBER, NOW, engine=engine)

    assert reading == answering.Reading(
        answering.MENU_OUT, conversation_id=conversation, round_no=2, round_origin="customer"
    )
    assert not reading.answers


def test_queued_past_its_expiry_is_read_as_queued(world, engine):
    _new(world, world.channel, **_customer_round(YESTERDAY, group_id=world.sales, queued_at=YESTERDAY))

    reading = answering.read(world.channel, NUMBER, NOW, engine=engine)

    assert reading.situation == answering.QUEUED
    assert reading.answers


def test_a_round_from_before_the_switch_is_held_with_no_origin(world, engine):
    conversation = _new(world, world.channel, **_customer_round(round_origin=None))

    assert answering.read(world.channel, NUMBER, NOW, engine=engine) == answering.Reading(
        answering.HELD, conversation_id=conversation, round_no=2, round_origin=None
    )


def test_the_read_takes_no_lock(world, engine):
    """A colleague's operation holding the row does not hold the message up."""
    _new(world, world.channel, **_customer_round(group_id=world.sales, queued_at=MORNING))
    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM customer_conversation WHERE channel_id = %s FOR UPDATE", (world.channel,)
            )
            assert answering.read(world.channel, NUMBER, NOW, engine=engine).situation == answering.QUEUED
        holder.rollback()
    finally:
        holder.close()


def test_a_table_that_cannot_be_read_is_unreadable_and_the_log_has_no_number(world, engine, caplog):
    caplog.set_level(logging.DEBUG)
    _new(world, world.channel, **_customer_round(group_id=world.sales, queued_at=MORNING))
    _execute(world.url, "RENAME TABLE customer_conversation TO customer_conversation_away")
    try:
        reading = answering.read(world.channel, NUMBER, NOW, engine=engine)
    finally:
        _execute(world.url, "RENAME TABLE customer_conversation_away TO customer_conversation")

    assert reading == answering.Reading(answering.UNREADABLE)
    assert not reading.answers
    assert "stays quiet" in caplog.text
    assert NUMBER not in caplog.text


def test_a_database_that_cannot_be_reached_is_unreadable(world, caplog):
    caplog.set_level(logging.DEBUG)
    unreachable = tenancy_db.engine_from_url(
        "mysql://app:pw-not-real@127.0.0.1:1/chatbot", feature="the answering tests"
    )
    try:
        reading = answering.read(world.channel, NUMBER, NOW, engine=unreachable)
    finally:
        unreachable.dispose()

    assert reading.situation == answering.UNREADABLE
    assert NUMBER not in caplog.text
    assert "pw-not-real" not in caplog.text


def test_an_empty_stored_menu_is_no_menu_out(world, engine):
    _new(world, world.channel, **_customer_round(grouping_due_at=NOW, menu_options="[]"))

    assert answering.read(world.channel, NUMBER, NOW, engine=engine).situation == answering.JUDGING
