"""The workbench's desk against a database (CHAT-TASK-077).

DESIGN_WORKBENCH.md 0.5 sections 5.1, 5.8, 5.10, 7.2's end, 7.3 and 8, D-11
and R-9.24, R-9.25. Every test here is marked `integration` and starts from an
empty database migrated to head, read and written through the app's runtime
engine, with the tenants written straight in:

- the tenant, whose default handover is the workbench, its idle time 600
  seconds: channel `main` (the tenant's handover; assigns) and `phone` (the
  phone app, its own); the groups Sales, After-sales and Old (deleted); 甲
  (`jia`) in Sales, After-sales and Old, 乙 (`yi`) in Sales, 丁 (`ding`) a
  supervisor and Acuven staff's, `gone`, disabled, and `lapsed`, Acuven
  staff's past its expiry. Everyone starts away;
- another tenant, on the workbench, standing for everything of someone else.

Every row goes through the database's constraints (5.8). Numbers are plainly
examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import assignment, desk, operations, presence, views
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    group_row,
    insert,
    member_row,
    meta_app_row,
    notice_row,
    raw,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
IDLE = timedelta(seconds=600)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    return _insert_all(url, table, [values])[0]


def _insert_all(url, table, rows) -> list[int]:
    conn = raw(url)
    try:
        ids = [insert(conn, table, values) for values in rows]
        conn.commit()
        return ids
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


def _account(url, account) -> dict:
    [row] = _rows(url, "SELECT * FROM workbench_account WHERE id = %s", (account,))
    return row


def _conversation_of(url, conversation) -> dict:
    [row] = _rows(url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_account", "id"),
            ("workbench_notice", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    main: int
    phone: int
    sales: int
    after_sales: int
    old_group: int
    jia: int
    yi: int
    ding: int
    gone: int
    lapsed: int
    other_tenant: int
    other_channel: int
    other_account: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    main = _insert(url, "channel", channel_row(tenant, app, "111", display_number="60111000111", assignment_enabled=1))
    phone = _insert(url, "channel", channel_row(tenant, app, "333", display_number="60111000333", handover="phone_app"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    old_group = _insert(url, "agent_group", group_row(tenant, "Old", deleted_at=CREATED))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales, idle_away_seconds=600))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED))
    ding = _insert(
        url,
        "workbench_account",
        account_row(
            tenant, "ding", role="supervisor", platform_staff=1, expires_at=NOW_MS + timedelta(days=10),
            created_at=CREATED,
        ),
    )
    gone = _insert(url, "workbench_account", account_row(tenant, "gone", created_at=CREATED, disabled_at=CREATED))
    lapsed = _insert(
        url, "workbench_account", account_row(tenant, "lapsed", platform_staff=1, expires_at=NOW_MS, created_at=CREATED)
    )
    for group, account in ((sales, jia), (after_sales, jia), (old_group, jia), (sales, yi), (sales, gone)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "777", assignment_enabled=1))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_account = _insert(url, "workbench_account", account_row(other_tenant, "jia", role="supervisor"))
    return World(
        url, tenant, main, phone, sales, after_sales, old_group, jia, yi, ding, gone, lapsed,
        other_tenant, other_channel, other_account,
    )


def _viewer(world: World, account: int, role: str = "agent", tenant: int | None = None) -> views.Viewer:
    return views.Viewer(world.tenant if tenant is None else tenant, account, role)


_refs = iter(range(60300770001, 60399999999))


def _ref() -> str:
    return str(next(_refs))


def _row(world: World, *, tenant=None, channel=None, **values) -> dict:
    tenant = world.tenant if tenant is None else tenant
    channel = world.main if channel is None else channel
    return conversation_row(tenant, channel, _ref(), **values)


def _conversation(world: World, **values) -> int:
    return _insert(world.url, "customer_conversation", _row(world, **values))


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


def _queued(world: World, since=MORNING) -> int:
    return _conversation(world, **_customer_round(since, group_id=world.sales, queued_at=since))


def _held(world: World, account: int, since=MORNING, **values) -> int:
    row = _customer_round(
        since,
        state="human",
        last_human_at=since,
        group_id=world.sales,
        assignee_id=account,
        assigned_at=since,
        round_last_replier_id=account,
    )
    return _conversation(world, **{**row, **values})


def _set_account(world: World, account: int, **values) -> None:
    columns = ", ".join(f"{column} = %s" for column in values)
    _execute(world.url, f"UPDATE workbench_account SET {columns} WHERE id = %s", (*values.values(), account))


def _ids(found: desk.Changes) -> list[int]:
    return [summary.id for summary in found.conversations]


def _database_error() -> sa.exc.OperationalError:
    return sa.exc.OperationalError(
        "UPDATE", None, pymysql.err.OperationalError(2013, "Lost connection at '60300770001'")
    )


def _warnings(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == desk.__name__ and record.levelno >= logging.WARNING]


# -- the changes ------------------------------------------------------------------------------


def test_the_changes_give_the_overlap_and_nothing_earlier_or_unseen(world):
    since = NOW_MS - timedelta(hours=1)
    lower = since - desk.OVERLAP
    first = _conversation(world, updated_at=lower)
    _conversation(world, updated_at=lower - timedelta(milliseconds=1))
    later = _conversation(world, updated_at=NOW_MS - timedelta(minutes=30))
    tie = _conversation(world, updated_at=NOW_MS - timedelta(minutes=30))
    _conversation(world, channel=world.phone, updated_at=NOW_MS - timedelta(minutes=10))
    _conversation(world, tenant=world.other_tenant, channel=world.other_channel, updated_at=NOW_MS)

    found = desk.changes(_viewer(world, world.jia), since=since, now=NOW)

    assert found.read_at == NOW_MS
    assert not found.too_many
    assert _ids(found) == [first, later, tie]
    assert found.conversations[1].assigning and found.conversations[1].updated_at == NOW_MS - timedelta(minutes=30)
    refs = [row["customer_ref"] for row in _rows(world.url, "SELECT customer_ref FROM customer_conversation")]
    assert not any(ref in repr(found) for ref in refs)


def test_a_change_with_an_earlier_moment_committed_after_is_given_next_time(world):
    conversation = _conversation(world, updated_at=MORNING)
    jia = _viewer(world, world.jia)
    first = desk.changes(jia, since=NOW - timedelta(seconds=3), now=NOW)
    assert _ids(first) == []

    # Its moment was taken before the lock was waited for, 40 seconds before the first answer was read.
    _execute(
        world.url,
        "UPDATE customer_conversation SET updated_at = %s WHERE id = %s",
        (NOW_MS - timedelta(seconds=40), conversation),
    )
    second = desk.changes(jia, since=first.read_at, now=NOW + timedelta(seconds=3))
    assert _ids(second) == [conversation]
    # Given again while it is within the overlap; the page tells by id and moment it did not change.
    third = desk.changes(jia, since=second.read_at, now=NOW + timedelta(seconds=6))
    assert _ids(third) == [conversation]


def test_a_moment_later_than_now_is_now_and_one_too_early_is_everything(world):
    recent = _conversation(world, updated_at=NOW_MS - timedelta(minutes=4))
    older = _conversation(world, updated_at=NOW_MS - timedelta(minutes=6))
    oldest = _conversation(world, updated_at=datetime(1000, 1, 1))
    jia = _viewer(world, world.jia)

    assert _ids(desk.changes(jia, since=NOW + timedelta(days=1), now=NOW)) == [recent]
    assert _ids(desk.changes(jia, since=datetime.min, now=NOW)) == [oldest, older, recent]
    assert _ids(desk.changes(jia, since=datetime(1000, 1, 1, 0, 1), now=NOW)) == [oldest, older, recent]


def test_more_than_two_hundred_changes_only_say_too_many(world):
    rows = [_row(world, updated_at=NOW_MS - timedelta(seconds=index)) for index in range(desk.CHANGES_LIMIT)]
    _insert_all(world.url, "customer_conversation", rows)
    jia = _viewer(world, world.jia)

    found = desk.changes(jia, since=NOW - timedelta(minutes=1), now=NOW)
    assert len(found.conversations) == desk.CHANGES_LIMIT and not found.too_many

    _conversation(world, updated_at=NOW_MS)
    found = desk.changes(jia, since=NOW - timedelta(minutes=1), now=NOW)
    assert found.too_many and found.conversations == ()
    assert found.read_at == NOW_MS and [colleague.username for colleague in found.colleagues] == ["ding", "jia", "yi"]


def test_the_changes_count_the_unread_and_give_each_colleagues_state(world):
    _set_account(world, world.jia, presence="online", idle_due_at=NOW_MS + IDLE)
    _held(world, world.jia)
    _held(world, world.jia, channel=world.phone)
    _held(world, world.ding)
    _insert_all(
        world.url,
        "workbench_notice",
        [
            notice_row(world.tenant, world.jia, kind="reclaimed_from_you"),
            notice_row(world.tenant, world.jia, kind="queue_waiting"),
            notice_row(world.tenant, world.jia, read_at=MORNING),
            notice_row(world.tenant, world.yi),
            notice_row(world.other_tenant, world.other_account),
        ],
    )

    found = desk.changes(_viewer(world, world.jia), since=NOW, now=NOW)

    assert found.unread_notices == 2
    assert found.colleagues == (
        desk.Colleague(world.ding, "ding", "away", 1),
        desk.Colleague(world.jia, "jia", "online", 2),
        desk.Colleague(world.yi, "yi", "away", 0),
    )
    assert desk.changes(_viewer(world, world.yi), since=NOW, now=NOW).unread_notices == 1


def test_the_page_is_marked_seen_when_empty_or_ten_seconds_on_and_not_sooner(world):
    jia = _viewer(world, world.jia)
    assert _account(world.url, world.jia)["last_seen_at"] is None

    assert desk.changes(jia, since=NOW, now=NOW).marked_seen
    assert _account(world.url, world.jia)["last_seen_at"] == NOW_MS

    assert not desk.changes(jia, since=NOW, now=NOW + timedelta(seconds=9, milliseconds=999)).marked_seen
    assert _account(world.url, world.jia)["last_seen_at"] == NOW_MS

    assert desk.changes(jia, since=NOW, now=NOW + timedelta(seconds=10)).marked_seen
    assert _account(world.url, world.jia)["last_seen_at"] == NOW_MS + timedelta(seconds=10)
    # Nothing else of the row, and no one else's.
    assert _account(world.url, world.jia)["presence"] == "away"
    assert _account(world.url, world.yi)["last_seen_at"] is None


def test_marking_the_page_seen_failing_is_logged_and_the_changes_still_given(world, caplog):
    caplog.set_level(logging.WARNING, logger=desk.__name__)
    conversation = _conversation(world, updated_at=NOW_MS)
    with patch.object(operations, "transaction", side_effect=_database_error()):
        found = desk.changes(_viewer(world, world.jia), since=NOW, now=NOW)
    assert _ids(found) == [conversation] and not found.marked_seen
    assert _account(world.url, world.jia)["last_seen_at"] is None
    [record] = _warnings(caplog)
    message = record.getMessage()
    assert f"account {world.jia} of tenant {world.tenant}" in message and "OperationalError" in message
    assert _conversation_of(world.url, conversation)["customer_ref"] not in caplog.text


# -- held and gone (DESIGN_CRM_LINK.md 6.3, CHAT-TASK-097) -------------------------------------


JIA_REF = "crm-jia"
YI_REF = "crm-yi"


def _linked(world: World) -> int:
    """A channel of the tenant linked to the CRM, and 甲 and 乙 bound to CRM users."""
    [app] = _rows(world.url, "SELECT id FROM meta_app")
    channel = _insert(world.url, "channel", channel_row(world.tenant, app["id"], "444", crm_linked=1))
    _set_account(world, world.jia, crm_user_ref=JIA_REF, password_hash=None)
    _set_account(world, world.yi, crm_user_ref=YI_REF, password_hash=None)
    return channel


# How the statement that reads which of the ids held are seen tells itself apart.
HELD_READ = "c.id IN ("


def test_the_ids_held_not_seen_now_are_gone_whatever_the_reason_or_the_moment(world):
    linked = _linked(world)
    since = NOW - timedelta(seconds=3)
    owned = _conversation(world, channel=linked, crm_owner_ref=JIA_REF, updated_at=NOW_MS)
    # Its owner changed long before `since`: gone all the same.
    moved = _conversation(
        world, channel=linked, crm_owner_ref=YI_REF, crm_owner_set_at=MORNING, updated_at=datetime(1000, 1, 1)
    )
    unowned = _conversation(world, channel=linked, updated_at=MORNING)
    plain = _conversation(world, updated_at=MORNING)
    on_the_phone = _conversation(world, channel=world.phone, updated_at=MORNING)
    elsewhere = _conversation(world, tenant=world.other_tenant, channel=world.other_channel, updated_at=NOW_MS)
    missing = 2**63 - 1
    held = (missing, owned, moved, unowned, plain, on_the_phone, elsewhere, moved)

    found = desk.changes(_viewer(world, world.jia), since=since, now=NOW, held=held)

    assert found.gone == tuple(sorted({moved, unowned, on_the_phone, elsewhere, missing}))
    assert _ids(found) == [owned]
    # A supervisor sees the whole linked channel; the rest is gone for them too.
    supervisor = desk.changes(_viewer(world, world.ding, "supervisor"), since=since, now=NOW, held=held)
    assert supervisor.gone == tuple(sorted({on_the_phone, elsewhere, missing}))


def test_gone_is_only_ever_of_the_ids_held(world):
    linked = _linked(world)
    held = _conversation(world, channel=linked, crm_owner_ref=YI_REF, updated_at=NOW_MS)
    _conversation(world, channel=linked, crm_owner_ref=YI_REF, updated_at=NOW_MS)
    _conversation(world, tenant=world.other_tenant, channel=world.other_channel, updated_at=NOW_MS)

    jia = _viewer(world, world.jia)
    assert desk.changes(jia, since=NOW, now=NOW, held=[held]).gone == (held,)
    assert desk.changes(jia, since=NOW, now=NOW, held=()).gone == ()


def test_more_than_two_hundred_changes_still_give_gone(world):
    linked = _linked(world)
    rows = [_row(world, updated_at=NOW_MS - timedelta(seconds=index)) for index in range(desk.CHANGES_LIMIT + 1)]
    _insert_all(world.url, "customer_conversation", rows)
    moved = _conversation(world, channel=linked, crm_owner_ref=YI_REF, updated_at=MORNING)
    kept = _conversation(world, channel=linked, crm_owner_ref=JIA_REF, updated_at=MORNING)
    held = tuple([moved] * (desk.CHANGES_LIMIT - 1) + [kept])

    found = desk.changes(_viewer(world, world.jia), since=NOW - timedelta(minutes=1), now=NOW, held=held)

    assert found.too_many and found.conversations == ()
    assert found.gone == (moved,)


def test_without_ids_held_nothing_more_is_read(world):
    linked = _linked(world)
    moved = _conversation(world, channel=linked, crm_owner_ref=YI_REF, updated_at=MORNING)
    jia = _viewer(world, world.jia)
    engine = tenancy_db.runtime_engine()
    statements: list[str] = []

    def note(conn, cursor, statement, *rest):
        statements.append(statement)

    sa.event.listen(engine, "before_cursor_execute", note)
    try:
        plain = desk.changes(jia, since=NOW, now=NOW)
        without = len(statements)
        held = desk.changes(jia, since=NOW, now=NOW, held=(moved,))
    finally:
        sa.event.remove(engine, "before_cursor_execute", note)

    assert plain.gone == () and held.gone == (moved,)
    assert without > 0
    assert sum(HELD_READ in statement for statement in statements[:without]) == 0
    assert sum(HELD_READ in statement for statement in statements[without:]) == 1


def test_a_database_error_reading_the_held_fails_the_whole_read(world):
    linked = _linked(world)
    moved = _conversation(world, channel=linked, crm_owner_ref=YI_REF, updated_at=MORNING)
    engine = tenancy_db.runtime_engine()

    def refuse_the_held(conn, cursor, statement, *rest):
        if HELD_READ in statement:
            raise _database_error()

    sa.event.listen(engine, "before_cursor_execute", refuse_the_held)
    try:
        with pytest.raises(desk.DeskUnavailable) as raised:
            desk.changes(_viewer(world, world.jia), since=NOW, now=NOW, held=(moved,))
    finally:
        sa.event.remove(engine, "before_cursor_execute", refuse_the_held)
    assert str(raised.value).startswith("cannot read the changes")


# -- the team ---------------------------------------------------------------------------------


def test_the_team_is_the_tenants_enabled_unexpired_accounts_with_groups_and_hands(world):
    _set_account(world, world.yi, presence="online")
    _held(world, world.yi)
    _held(world, world.yi)
    _held(world, world.gone)

    found = desk.team(_viewer(world, world.jia), now=NOW)

    assert found == (
        desk.Member(world.ding, "ding", "supervisor", True, "away", 0, ()),
        desk.Member(
            world.jia, "jia", "agent", False, "away", 0,
            (views.Named(world.after_sales, "After-sales"), views.Named(world.sales, "Sales")),
        ),
        desk.Member(world.yi, "yi", "agent", False, "online", 2, (views.Named(world.sales, "Sales"),)),
    )
    # Before its expiry, the account past it is one of them.
    earlier = desk.team(_viewer(world, world.jia), now=NOW_MS - timedelta(milliseconds=1))
    assert [member.username for member in earlier] == ["ding", "jia", "lapsed", "yi"]
    # Another tenant's sees only its own.
    other = desk.team(_viewer(world, world.other_account, "supervisor", tenant=world.other_tenant), now=NOW)
    assert [member.id for member in other] == [world.other_account]


# -- one's own notices --------------------------------------------------------------------------


def test_the_notices_are_ones_own_fifty_a_page_largest_first(world):
    conversation = _queued(world)
    rows = []
    for index in range(53):
        values = {"created_at": MORNING + timedelta(minutes=index)}
        if index % 2:
            values["read_at"] = MORNING + timedelta(minutes=index, seconds=30)
        if index == 52:
            values.update(
                kind="reply_timeout", customer_conversation_id=conversation, group_id=world.old_group,
                subject_account_id=world.yi,
            )
        rows.append(notice_row(world.tenant, world.jia, **values))
    mine = _insert_all(world.url, "workbench_notice", rows)
    _insert(world.url, "workbench_notice", notice_row(world.tenant, world.yi))
    _insert(world.url, "workbench_notice", notice_row(world.other_tenant, world.other_account))
    jia = _viewer(world, world.jia)

    first = desk.notices(jia, now=NOW)
    assert [notice.id for notice in first.notices] == list(reversed(mine))[:50]
    assert first.next_before == mine[3]
    second = desk.notices(jia, now=NOW, before=first.next_before)
    assert [notice.id for notice in second.notices] == [mine[2], mine[1], mine[0]]
    assert second.next_before is None

    assert first.notices[0] == desk.Notice(
        id=mine[52],
        kind="reply_timeout",
        conversation_id=conversation,
        group=views.Named(world.old_group, "Old"),
        subject=views.Named(world.yi, "yi"),
        created_at=MORNING + timedelta(minutes=52),
        read_at=None,
    )
    assert first.notices[1].read_at == MORNING + timedelta(minutes=51, seconds=30)
    assert first.notices[1].group is None and first.notices[1].subject is None
    assert _conversation_of(world.url, conversation)["customer_ref"] not in repr(first)
    # Another tenant's account with the same ids sees none of them.
    other = desk.notices(_viewer(world, world.jia, tenant=world.other_tenant), now=NOW)
    assert other.notices == ()


def test_only_ones_own_notice_is_marked_read_and_once(world):
    mine = _insert(world.url, "workbench_notice", notice_row(world.tenant, world.jia))
    yis = _insert(world.url, "workbench_notice", notice_row(world.tenant, world.yi))
    others = _insert(world.url, "workbench_notice", notice_row(world.other_tenant, world.other_account))
    jia = _viewer(world, world.jia)

    assert desk.mark_notice_read(jia, mine, now=NOW) == NOW_MS
    # Read again: done all the same, its moment as it was.
    assert desk.mark_notice_read(jia, mine, now=NOW + timedelta(minutes=5)) == NOW_MS
    before = _everything(world.url)
    for notice in (yis, others, 999_999):
        assert desk.mark_notice_read(jia, notice, now=NOW) is None
    assert _everything(world.url) == before
    assert _rows(world.url, "SELECT read_at FROM workbench_notice WHERE id = %s", (mine,)) == [{"read_at": NOW_MS}]


# -- online and away --------------------------------------------------------------------------


def test_just_online_the_loops_two_timers_do_not_make_them_away(world):
    _set_account(world, world.jia, idle_due_at=MORNING, last_seen_at=MORNING)

    change = desk.go_online(_viewer(world, world.jia), now=NOW)

    assert change.done and change.was == "away" and change.presence == "online"
    row = _account(world.url, world.jia)
    assert (row["presence"], row["last_seen_at"], row["idle_due_at"]) == ("online", NOW_MS, NOW_MS + IDLE)
    engine = tenancy_db.runtime_engine()
    for moment in (NOW, NOW + timedelta(seconds=5)):
        assert presence.away_when_inactive(engine, now=moment).done == ()
        assert presence.away_when_page_gone(engine, now=moment).done == ()
    assert _account(world.url, world.jia)["presence"] == "online"


def test_online_from_away_takes_the_queue_and_tells_no_one(world):
    first = _queued(world, since=MORNING)
    second = _queued(world, since=MORNING + timedelta(minutes=1))
    _set_account(world, world.yi, presence="online", idle_due_at=MORNING)
    # 乙 is online but at the limit of none left: only 甲 takes the queue.
    _execute(world.url, "UPDATE assignment_settings SET max_auto_assigned = 2 WHERE tenant_id = %s", (world.tenant,))
    _held(world, world.yi)
    _held(world, world.yi)
    notices_before = _everything(world.url)["workbench_notice"]

    change = desk.go_online(_viewer(world, world.jia), now=NOW)

    assert change.done and change.was == "away"
    assert [(selection.conversation_id, selection.outcome, selection.account_id) for selection in change.openings] == [
        (first, assignment.ASSIGNED, world.jia),
        (second, assignment.ASSIGNED, world.jia),
    ]
    for conversation in (first, second):
        row = _conversation_of(world.url, conversation)
        assert row["assignee_id"] == world.jia and row["queued_at"] is None
    assert _everything(world.url)["workbench_notice"] == notices_before
    assert _rows(world.url, "SELECT COUNT(*) AS n FROM agent_outbound") == [{"n": 0}]


def test_online_already_is_written_again_and_takes_nothing_more(world):
    _set_account(world, world.jia, presence="online", idle_due_at=MORNING, last_seen_at=MORNING)
    queued = _queued(world)
    before = _conversation_of(world.url, queued)

    change = desk.go_online(_viewer(world, world.jia), now=NOW)

    assert change.done and change.was == "online" and change.openings is None
    row = _account(world.url, world.jia)
    assert (row["presence"], row["last_seen_at"], row["idle_due_at"]) == ("online", NOW_MS, NOW_MS + IDLE)
    assert _conversation_of(world.url, queued) == before


def test_away_leaves_the_conversations_in_hand(world):
    _set_account(world, world.jia, presence="online", idle_due_at=NOW_MS + IDLE, last_seen_at=NOW_MS)
    held = _held(world, world.jia)
    before = _everything(world.url)

    change = desk.go_away(_viewer(world, world.jia), now=NOW)

    assert change.done and change.was == "online" and change.presence == "away"
    after = _everything(world.url)
    account = _account(world.url, world.jia)
    assert account["presence"] == "away"
    assert (account["idle_due_at"], account["last_seen_at"]) == (NOW_MS + IDLE, NOW_MS)
    assert after["customer_conversation"] == before["customer_conversation"]
    assert after["assignment_event"] == before["assignment_event"] == []
    assert _conversation_of(world.url, held)["assignee_id"] == world.jia


@pytest.mark.parametrize("go", [desk.go_online, desk.go_away])
def test_a_disabled_expired_or_unknown_account_is_not_changed(world, go):
    _set_account(world, world.lapsed, presence="online")
    _queued(world)
    before = _everything(world.url)
    for account, refused in (
        (world.gone, desk.ACCOUNT_DISABLED),
        (world.lapsed, desk.ACCOUNT_EXPIRED),
        (world.other_account, desk.ACCOUNT_NOT_FOUND),
        (999_999, desk.ACCOUNT_NOT_FOUND),
    ):
        change = go(_viewer(world, account), now=NOW)
        assert change.refused == refused and not change.done
    assert _everything(world.url) == before


def test_choosing_for_the_queue_failing_still_has_them_online(world, caplog):
    caplog.set_level(logging.WARNING, logger=desk.__name__)
    queued = _queued(world)
    before = _conversation_of(world.url, queued)

    with patch.object(assignment, "fill_openings", side_effect=_database_error()):
        change = desk.go_online(_viewer(world, world.jia), now=NOW)

    assert change.done and change.presence == "online" and change.openings is None
    assert _account(world.url, world.jia)["presence"] == "online"
    assert _conversation_of(world.url, queued) == before
    [record] = _warnings(caplog)
    message = record.getMessage()
    assert f"tenant {world.tenant}" in message and f"account {world.jia}" in message
    assert "OperationalError" in message and before["customer_ref"] not in caplog.text


# -- one operation ------------------------------------------------------------------------------


def test_an_operation_moves_only_the_idle_time_by_the_setting_as_it_is(world):
    _set_account(world, world.jia, last_seen_at=MORNING)
    jia = _viewer(world, world.jia)

    assert desk.touch(jia, now=NOW)
    row = _account(world.url, world.jia)
    assert (row["presence"], row["idle_due_at"], row["last_seen_at"]) == ("away", NOW_MS + IDLE, MORNING)

    _execute(world.url, "UPDATE assignment_settings SET idle_away_seconds = 300 WHERE tenant_id = %s", (world.tenant,))
    later = NOW + timedelta(minutes=1)
    assert desk.touch(jia, now=later)
    assert _account(world.url, world.jia)["idle_due_at"] == NOW_MS + timedelta(minutes=1, seconds=300)
    assert _account(world.url, world.yi)["idle_due_at"] is None


def test_an_operation_rolled_back_as_a_deadlock_with_a_choice_is_run_again_and_done(world):
    """The operation waits for a choice holding the row, is rolled back as a deadlock's victim, and is done again whole.

    The wait is real, the deadlock raised here: since 8.0.29 MySQL lets the
    holder of a shared lock take the exclusive one past those waiting for it
    (bug 21356), so these two alone no longer deadlock.
    """
    jia = _viewer(world, world.jia)
    # What each attempt found the idle time to be: nothing of a rolled back one is left.
    attempts = []
    real = operations.transaction

    def counted(engine, work):
        def attempt(connection):
            found = connection.execute(
                sa.text("SELECT idle_due_at FROM workbench_account WHERE id = :id"), {"id": world.jia}
            ).scalar()
            attempts.append(found)
            done = work(connection)
            if len(attempts) == 1:
                raise sa.exc.OperationalError("UPDATE", None, pymysql.err.OperationalError(1213, "Deadlock found"))
            return done

        return real(engine, attempt)

    results = []
    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            # As `assignment.assign`: the settings row, every account shared, then the chosen one exclusive.
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            cursor.execute("UPDATE assignment_settings SET updated_at = %s WHERE tenant_id = %s", (NOW_MS, world.tenant))
            # Not `id` alone: the index on tenant_id covers that, and FOR SHARE would then lock the index, not the rows.
            cursor.execute(
                "SELECT id, presence FROM workbench_account WHERE tenant_id = %s ORDER BY id FOR SHARE", (world.tenant,)
            )
            with patch.object(operations, "transaction", counted):
                thread = threading.Thread(target=lambda: results.append(desk.touch(jia, now=NOW)))
                thread.start()
                thread.join(WAIT)
                assert thread.is_alive() and attempts == [None]
                cursor.execute("SELECT id FROM workbench_account WHERE id = %s FOR UPDATE", (world.jia,))
                cursor.execute(
                    "UPDATE workbench_account SET last_auto_assigned_at = %s WHERE id = %s", (NOW_MS, world.jia)
                )
                holder.commit()
                thread.join(30)
    finally:
        holder.close()

    assert not thread.is_alive()
    assert results == [True] and attempts == [None, None]
    row = _account(world.url, world.jia)
    assert (row["idle_due_at"], row["last_auto_assigned_at"]) == (NOW_MS + IDLE, NOW_MS)
