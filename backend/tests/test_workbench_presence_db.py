"""Presence, accounts expiring and replies of unknown outcome, against a database (CHAT-TASK-057).

DESIGN_WORKBENCH.md 0.4 sections 5.1, 5.11, 6.3 账号停用或到期 and 7.3's last
four rows. Every test here is marked `integration` and starts from an empty
database migrated to head, with a tenant written straight in: a WhatsApp
channel that assigns, the sales group of 甲 (`jia`) and 乙 (`yi`) -- the
default group -- 丙 (`bing`) in no group, 丁 (`ding`), a supervisor, and 吴
(`wu_staff`), Acuven staff's account in the sales group, expiring at the moment of
the tests. Everyone starts away. Conversations and replies are written
straight in as each test wants them. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import accounts, auth, presence, replies, sessions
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
    outbound_row,
    raw,
    session_row,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
MS = timedelta(milliseconds=1)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
REPLY_TIMEOUT = timedelta(seconds=300)
DAY = timedelta(hours=24)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
SLUG = "first-example"
ACTOR = "kelvin"
REASON = "Ticket 57: left the company"
PASSWORD = "correct horse battery"
SOURCE = "203.0.113.7"
AUDIT_ID = "00000000-0000-4000-8000-000000000057"
BOT_ID = "retail"
BODY = "稍等，我帮您查一下订单"


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the presence tests")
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


def _by_id(url, table) -> dict[int, dict]:
    return {row["id"]: row for row in _rows(url, f"SELECT * FROM {table}")}


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in (
            "workbench_account",
            "workbench_session",
            "customer_conversation",
            "assignment_event",
            "agent_outbound",
            "chat_messages",
            "workbench_notice",
            "config_change",
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    wu: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    wu = _insert(
        url, "workbench_account", account_row(tenant, "wu_staff", platform_staff=1, expires_at=NOW, created_at=CREATED)
    )
    for account in (jia, yi, wu):
        _insert(url, "agent_group_member", member_row(sales, account))
    return World(url, tenant, channel, sales, jia, yi, bing, ding, wu)


def _set(world: World, account: int, **columns) -> None:
    assignments = ", ".join(f"{column} = %s" for column in columns)
    _execute(world.url, f"UPDATE workbench_account SET {assignments} WHERE id = %s", (*columns.values(), account))


def _account(world: World, account: int) -> dict:
    return _by_id(world.url, "workbench_account")[account]


_refs = iter(range(60570000001, 60579999999))


def _assigned(world: World, account: int, **overrides) -> int:
    """The customer's round, given to `account`, waiting for their first reply until well after the moment."""
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + DAY,
        "round_no": 1,
        "round_origin": "customer",
        "group_id": world.sales,
        "assignee_id": account,
        "assigned_at": NOW - timedelta(minutes=2),
        "reply_due_at": NOW - timedelta(minutes=2) + REPLY_TIMEOUT,
        "updated_at": MORNING,
    }
    values = conversation_row(world.tenant, world.channel, str(next(_refs)), **{**row, **overrides})
    return _insert(world.url, "customer_conversation", values)


def _reply(world: World, conversation: int, key: str, *, status="pending", created_at, **overrides) -> int:
    columns = {"body": BODY, "status": status, "created_at": created_at, **overrides}
    return _insert(world.url, "agent_outbound", outbound_row(world.tenant, conversation, world.jia, key, **columns))


def _at_once(url: str, lock: str, params, *works, change: str | None = None, change_params=None) -> list:
    """`lock` held by a connection of its own while each of `works` starts and waits; then `change`, if any, and the
    lock let go. The results, in the order of `works`; any thread that raised or never finished fails the test."""
    holder = raw(url)
    results, errors = {}, []

    def run(index, work):
        try:
            results[index] = work()
        except Exception as error:  # reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(index, work)) for index, work in enumerate(works)]
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute(lock, params)
            for thread in threads:
                thread.start()
                thread.join(WAIT)
            assert not results, "nothing finishes while the lock is held"
            if change is not None:
                cursor.execute(change, change_params)
        holder.commit()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()
    assert not errors and not any(thread.is_alive() for thread in threads)
    return [results[index] for index in range(len(works))]


_LOCK_SETTINGS = "SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE"
_LOCK_ACCOUNT = "SELECT id FROM workbench_account WHERE id = %s FOR UPDATE"
_LOCK_REPLY = "SELECT id FROM agent_outbound WHERE id = %s FOR UPDATE"


# -- no operation ----------------------------------------------------------------------------------


def test_no_operation_writes_away_only_those_due_and_once(world, engine):
    _set(world, world.jia, presence="online", idle_due_at=NOW)
    _set(world, world.yi, presence="online", idle_due_at=NOW + MS)
    # Already away, and online with no idle time written: neither is due.
    _set(world, world.bing, presence="away", idle_due_at=NOW - timedelta(hours=1))
    _set(world, world.ding, presence="online")
    conversation = _assigned(world, world.jia)
    before = _everything(world.url)

    assert presence.away_when_inactive(engine, now=NOW - MS) == presence.Swept(presence.INACTIVE)
    assert _everything(world.url) == before

    swept = presence.away_when_inactive(engine, now=NOW)

    assert (swept.timer, swept.found, swept.done, swept.failed) == (presence.INACTIVE, 1, (world.jia,), ())
    after = _everything(world.url)
    jia_before = next(row for row in before["workbench_account"] if row["id"] == world.jia)
    assert _account(world, world.jia) == {**jia_before, "presence": "away"}
    assert {**after, "workbench_account": None} == {**before, "workbench_account": None}
    assert [row for row in after["workbench_account"] if row["id"] != world.jia] == [
        row for row in before["workbench_account"] if row["id"] != world.jia
    ]
    # R-9.25: going away moves nothing in their hands.
    [held] = [row for row in after["customer_conversation"] if row["id"] == conversation]
    assert held["assignee_id"] == world.jia

    again = presence.away_when_inactive(engine, now=NOW)
    assert (again.found, again.done) == (0, ())
    assert _everything(world.url) == after


# -- the page gone ---------------------------------------------------------------------------------


def test_the_page_gone_70_seconds_writes_away_and_less_than_70_seconds_does_not(world, engine):
    _set(world, world.jia, presence="online", last_seen_at=NOW - timedelta(seconds=70))
    _set(world, world.yi, presence="online", last_seen_at=NOW - timedelta(seconds=70) + MS)
    _set(world, world.bing, presence="online", last_seen_at=NOW - timedelta(seconds=60))
    # Online, the page never asked: only no operation could make it away.
    _set(world, world.ding, presence="online")
    before = _everything(world.url)

    swept = presence.away_when_page_gone(engine, now=NOW)

    assert (swept.timer, swept.found, swept.done, swept.failed) == (presence.PAGE_GONE, 1, (world.jia,), ())
    presences = {row["id"]: row["presence"] for row in _rows(world.url, "SELECT id, presence FROM workbench_account")}
    assert presences == {
        world.jia: "away", world.yi: "online", world.bing: "online", world.ding: "online", world.wu: "away",
    }
    jia_before = next(row for row in before["workbench_account"] if row["id"] == world.jia)
    assert _account(world, world.jia) == {**jia_before, "presence": "away"}

    settled = _everything(world.url)
    again = presence.away_when_page_gone(engine, now=NOW)
    assert (again.found, again.done) == (0, ())
    assert _everything(world.url) == settled
    # A millisecond on, 乙's page is 70 seconds gone too; 丙's still is not.
    later = presence.away_when_page_gone(engine, now=NOW + MS)
    assert later.done == (world.yi,)
    assert _account(world, world.bing)["presence"] == "online"


# -- accounts expiring -----------------------------------------------------------------------------


def test_an_account_past_its_expiry_is_disabled_by_expire_account_once(world, engine, monkeypatch):
    """6.3 账号停用或到期 through CHAT-TASK-052's function: disabled, away, its session revoked, its conversation back."""
    _set(world, world.wu, presence="online", idle_due_at=NOW + timedelta(minutes=30))
    conversation = _assigned(world, world.wu)
    session = _insert(
        world.url,
        "workbench_session",
        session_row(world.tenant, world.wu, "b" * 64, created_at=MORNING, expires_at=NOW + timedelta(hours=4)),
    )
    later = _insert(
        world.url, "workbench_account", account_row(world.tenant, "xuan", platform_staff=1, expires_at=NOW + MS)
    )
    gone = _insert(
        world.url,
        "workbench_account",
        account_row(world.tenant, "zhao", platform_staff=1, expires_at=NOW - DAY, disabled_at=NOW - DAY),
    )
    calls = []
    real = accounts.expire_account

    def expire_account(engine_, *, account_id, now):
        calls.append((account_id, now))
        return real(engine_, account_id=account_id, now=now)

    monkeypatch.setattr(accounts, "expire_account", expire_account)
    before = _everything(world.url)

    swept = presence.expire_accounts(engine, now=NOW)

    assert calls == [(world.wu, NOW)]
    assert (swept.timer, swept.found, swept.done, swept.failed) == (presence.ACCOUNT_EXPIRY, 1, (world.wu,), ())
    assert swept.expired == (accounts.AccountChange(world.wu, True, 1, 0, (conversation,)),)
    # With the tenant, for the loop's notices (CHAT-TASK-065).
    assert swept.taken_back == (presence.TakenBack(world.tenant, world.wu, (conversation,)),)
    wu = _account(world, world.wu)
    assert (wu["disabled_at"], wu["presence"]) == (NOW, "away")
    [revoked] = _rows(world.url, "SELECT revoked_at FROM workbench_session WHERE id = %s", (session,))
    assert revoked["revoked_at"] == NOW
    [after] = _rows(world.url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    assert (after["assignee_id"], after["queued_at"], after["group_id"]) == (None, NOW, world.sales)
    events = _rows(
        world.url, "SELECT kind, reason FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id",
        (conversation,),
    )
    assert events[0] == {"kind": "reclaimed", "reason": "account_disabled"}
    accounts_before = {row["id"]: row for row in before["workbench_account"]}
    for other in (world.jia, world.yi, world.bing, world.ding, later, gone):
        assert _account(world, other) == accounts_before[other]
    # No one's operation: no record, no notice.
    assert _rows(world.url, "SELECT id FROM config_change") == []
    assert _rows(world.url, "SELECT id FROM workbench_notice") == []

    settled = _everything(world.url)
    again = presence.expire_accounts(engine, now=NOW)
    assert (again.found, again.done, again.expired, again.taken_back) == (0, (), (), ())
    assert calls == [(world.wu, NOW)]
    assert _everything(world.url) == settled


# -- replies of unknown outcome --------------------------------------------------------------------


def test_only_replies_pending_more_than_60_seconds_are_marked_unknown(world, engine):
    conversation = _assigned(world, world.jia)
    cut_off = _reply(world, conversation, "k-1", created_at=NOW - timedelta(seconds=60) - MS)
    sixty = _reply(world, conversation, "k-2", created_at=NOW - timedelta(seconds=60))
    sending = _reply(world, conversation, "k-3", created_at=NOW - timedelta(seconds=1))
    sent = _reply(
        world, conversation, "k-4", status="sent", created_at=NOW - timedelta(hours=1), body=None,
        sent_at=NOW - timedelta(hours=1) + timedelta(seconds=1),
    )
    failed = _reply(world, conversation, "k-5", status="failed", created_at=NOW - timedelta(hours=1))
    unknown = _reply(world, conversation, "k-6", status="unknown", created_at=NOW - timedelta(hours=1))
    before = _everything(world.url)

    swept = presence.mark_replies_unknown(engine, now=NOW)

    assert (swept.timer, swept.found, swept.done, swept.failed) == (presence.REPLY_OUTCOME, 1, (cut_off,), ())
    replies_before = {row["id"]: row for row in before["agent_outbound"]}
    replies_after = _by_id(world.url, "agent_outbound")
    # The text kept, for the colleague to check against (D-28).
    assert replies_after[cut_off] == {**replies_before[cut_off], "status": "unknown"}
    for other in (sixty, sending, sent, failed, unknown):
        assert replies_after[other] == replies_before[other]
    # The conversation, its record and the messages are not touched.
    after = _everything(world.url)
    assert {**after, "agent_outbound": None} == {**before, "agent_outbound": None}

    again = presence.mark_replies_unknown(engine, now=NOW)
    assert (again.found, again.done) == (0, ())
    assert _everything(world.url) == after
    # A millisecond on, the one kept 60 seconds before is past it; the one being sent is not.
    later = presence.mark_replies_unknown(engine, now=NOW + MS)
    assert later.done == (sixty,)
    assert _by_id(world.url, "agent_outbound")[sending]["status"] == "pending"


def test_a_reply_cut_off_on_the_way_is_unknown_and_its_key_is_then_refused(world, engine):
    """6.3: kept by `record`, never reported -- the process stopped -- then the loop; 5.11's 409 on the same key."""
    _set(world, world.jia, presence="online")
    conversation = _assigned(world, world.jia)
    kept_at = NOW - timedelta(seconds=61)
    recorded = replies.record(
        engine, tenant_id=world.tenant, conversation_id=conversation, account_id=world.jia, idempotency_key="k-1",
        body=BODY, now=kept_at,
    )
    assert recorded.to_send and recorded.created_at == kept_at

    swept = presence.mark_replies_unknown(engine, now=NOW)

    assert swept.done == (recorded.outbound_id,)
    again = replies.record(
        engine, tenant_id=world.tenant, conversation_id=conversation, account_id=world.jia, idempotency_key="k-1",
        body=BODY, now=NOW,
    )
    assert again.refused == replies.REPLY_UNKNOWN
    assert _rows(world.url, "SELECT id FROM chat_messages") == []


# -- the row changed while the lock was waited for ---------------------------------------------------


def _due_inactive(world):
    _set(world, world.jia, presence="online", idle_due_at=NOW)
    return world.jia


def _due_page_gone(world):
    _set(world, world.jia, presence="online", last_seen_at=NOW - timedelta(seconds=70))
    return world.jia


def _due_expiry(world):
    return world.wu


def _due_reply(world):
    return _reply(world, _assigned(world, world.jia), "k-1", created_at=NOW - timedelta(seconds=61))


_OPERATED = "UPDATE workbench_account SET idle_due_at = %(later)s WHERE id = %(id)s"
_PAGE_ASKED = "UPDATE workbench_account SET last_seen_at = %(now)s WHERE id = %(id)s"
_EXPIRY_SET = "UPDATE workbench_account SET expires_at = %(later)s WHERE id = %(id)s"
_REPORTED = "UPDATE agent_outbound SET status = 'sent', sent_at = %(now)s, body = NULL WHERE id = %(id)s"


@pytest.mark.parametrize(
    "sweep, make, lock, change, column, kept",
    [
        (presence.away_when_inactive, _due_inactive, "settings", _OPERATED, "presence", "online"),
        (presence.away_when_page_gone, _due_page_gone, "settings", _PAGE_ASKED, "presence", "online"),
        (presence.expire_accounts, _due_expiry, "settings", _EXPIRY_SET, "disabled_at", None),
        (presence.mark_replies_unknown, _due_reply, "reply", _REPORTED, "status", "sent"),
    ],
)
def test_found_due_but_changed_before_the_lock_nothing_is_written(world, engine, sweep, make, lock, change, column, kept):
    """An operation, the page asking, the expiry set again, the report: committed while the timer waits."""
    row = make(world)
    if lock == "settings":
        held, table = (_LOCK_SETTINGS, (world.tenant,)), "workbench_account"
    else:
        held, table = (_LOCK_REPLY, (row,)), "agent_outbound"

    [swept] = _at_once(
        world.url, *held, lambda: sweep(engine, now=NOW),
        change=change, change_params={"id": row, "now": NOW - MS, "later": NOW + timedelta(minutes=30)},
    )

    assert (swept.found, swept.done, swept.failed, swept.expired) == (1, (), (), ())
    assert _by_id(world.url, table)[row][column] == kept


# -- at once with a login, a disabling, a reply ---------------------------------------------------------


@pytest.fixture
def runtime(database):
    """The runtime engine reads the test database, as a login does."""
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", database):
        yield
    tenancy_db.drop_runtime_engine()


def test_away_at_once_with_a_login(world, engine, runtime):
    """A login locks the account's row and then shares the tenant's; going away waits on that row too."""
    _set(world, world.jia, presence="online", idle_due_at=NOW, password_hash=auth.hash_password(PASSWORD))

    swept, logged_in = _at_once(
        world.url, _LOCK_ACCOUNT, (world.jia,),
        lambda: presence.away_when_inactive(engine, now=NOW),
        lambda: sessions.login(slug=SLUG, username="jia", password=PASSWORD, source=SOURCE, now=NOW),
    )

    assert swept.done == (world.jia,)
    assert logged_in.outcome == sessions.LOGGED_IN
    assert _account(world, world.jia)["presence"] == "away"
    assert len(_rows(world.url, "SELECT id FROM workbench_session WHERE account_id = %s", (world.jia,))) == 1


def test_away_and_expiry_at_once_with_disabling(world, engine):
    """Disabling 甲 while 甲 goes away, and 吴 while 吴 expires: each done once, in whichever order."""
    _set(world, world.jia, presence="online", idle_due_at=NOW)
    _set(world, world.yi, presence="online")
    held = _assigned(world, world.jia)

    def disable(username):
        return accounts.disable_account(engine, actor=ACTOR, reason=REASON, slug=SLUG, username=username, now=NOW)

    swept_away, disabled_jia, swept_expiry, disabled_wu = _at_once(
        world.url, _LOCK_SETTINGS, (world.tenant,),
        lambda: presence.away_when_inactive(engine, now=NOW),
        lambda: disable("jia"),
        lambda: presence.expire_accounts(engine, now=NOW),
        lambda: disable("wu_staff"),
    )

    jia = _account(world, world.jia)
    assert (jia["presence"], jia["disabled_at"]) == ("away", NOW)
    assert disabled_jia.changed and disabled_jia.reclaimed == (held,)
    assert swept_away.done in ((), (world.jia,))
    [after] = _rows(world.url, "SELECT assignee_id FROM customer_conversation WHERE id = %s", (held,))
    assert after["assignee_id"] == world.yi
    wu = _account(world, world.wu)
    assert (wu["presence"], wu["disabled_at"]) == ("away", NOW)
    # Exactly one of the two disabled 吴; only the operator's leaves a record.
    assert (swept_expiry.done == (world.wu,)) != disabled_wu.changed
    changes = sorted(row["target_id"] for row in _rows(world.url, "SELECT target_id FROM config_change"))
    assert changes == sorted([world.jia] + ([world.wu] if disabled_wu.changed else []))


def test_unknown_and_away_at_once_with_a_reply_and_its_report(world, engine):
    """The loop marks 甲's old reply while its report comes in, and 甲 goes away while writing a new one."""
    _set(world, world.jia, presence="online", idle_due_at=NOW)
    conversation = _assigned(world, world.jia)
    recorded = replies.record(
        engine, tenant_id=world.tenant, conversation_id=conversation, account_id=world.jia, idempotency_key="k-1",
        body=BODY, now=NOW - timedelta(seconds=61),
    )

    marked, reported, kept, swept = _at_once(
        world.url, _LOCK_REPLY, (recorded.outbound_id,),
        lambda: presence.mark_replies_unknown(engine, now=NOW),
        lambda: replies.report(
            engine, tenant_id=world.tenant, outbound_id=recorded.outbound_id, created_at=recorded.created_at,
            assignee_id=recorded.assignee_id, assigned_at=recorded.assigned_at, outcome=replies.SENT, now=NOW,
            audit_conversation_id=AUDIT_ID, bot_id=BOT_ID,
        ),
        lambda: replies.record(
            engine, tenant_id=world.tenant, conversation_id=conversation, account_id=world.jia,
            idempotency_key="k-2", body=BODY, now=NOW,
        ),
        lambda: presence.away_when_inactive(engine, now=NOW),
    )

    # Marked first, the report still makes it sent (5.11); reported first, it is not pending to be marked.
    assert marked.done in ((), (recorded.outbound_id,))
    assert reported.status == replies.SENT
    statuses = {row["idempotency_key"]: row["status"] for row in _rows(world.url, "SELECT * FROM agent_outbound")}
    assert statuses == {"k-1": "sent", "k-2": "pending"}
    assert kept.to_send
    [message] = _rows(world.url, "SELECT agent_account_id FROM chat_messages")
    assert message["agent_account_id"] == world.jia
    assert swept.done == (world.jia,) and _account(world, world.jia)["presence"] == "away"
