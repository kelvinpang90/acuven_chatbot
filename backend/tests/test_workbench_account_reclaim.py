"""A disabled or expired account's conversations taken back, and the last supervisor (CHAT-TASK-052).

DESIGN_WORKBENCH.md 0.4 sections 4.3, 5.8, 6.3 (账号停用或到期) and 7.3,
REQUIREMENTS_ASSIGNMENT.md R-9.5 and R-9.25, W-07's account part. Every test
here is marked `integration` and starts from an empty database migrated to
head, with a tenant written straight in: a WhatsApp channel that assigns and
one that does not, the sales group of 甲 (`jia`) and 乙 (`yi`), the
after-sales group of 丙 (`bing`), 丁 (`ding`), the one supervisor R-9.5
counts, and an Acuven staff supervisor, who does not count. Everyone starts
away. A second tenant stands for everything of another tenant. Operations
side by side run in threads, one held at a known point while the other is
watched to wait. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import accounts, auth, operations, replies, rounds, sessions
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
    session_row,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 16, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 16, 10, 0, 0, 123000)
LATER = NOW_MS + timedelta(minutes=1)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
REPLY_TIMEOUT = timedelta(seconds=300)
SLUG = "first-example"
ACTOR = "kelvin"
REASON = "Ticket 52: left the company"
PASSWORD = "correct horse battery"
SOURCE = "203.0.113.7"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture(scope="module")
def digest():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads (for logins)."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the account reclaim tests")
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


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    quiet_channel: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    staff: int
    other_tenant: int
    other_channel: int
    other_account: int


@pytest.fixture
def world(database, digest) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    quiet_channel = _insert(url, "channel", channel_row(tenant, app, "333"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", password_hash=digest, created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED + timedelta(days=1)))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    staff = _insert(
        url,
        "workbench_account",
        account_row(tenant, "acuven.ops", role="supervisor", platform_staff=1, expires_at=NOW_MS + timedelta(days=9)),
    )
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "222", assignment_enabled=1))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_account = _insert(url, "workbench_account", account_row(other_tenant, "jia", role="supervisor"))
    _insert(url, "agent_group_member", member_row(other_group, other_account))
    return World(
        url, tenant, channel, quiet_channel, sales, after_sales, jia, yi, bing, ding, staff,
        other_tenant, other_channel, other_account,
    )


def _online(world: World, *accounts_: int) -> None:
    for account in accounts_:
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


def _queued(world: World, group=None, since=MORNING) -> int:
    group = world.sales if group is None else group
    return _conversation(world, **_customer_round(since, group_id=group, queued_at=since))


def _held(world: World, account: int, *, group="sales", origin="customer", since=MORNING, **overrides) -> int:
    """`account` has it and has replied in it."""
    group = world.sales if group == "sales" else group
    row = _customer_round(
        since,
        state="human",
        via="customer" if origin == "customer" else "workbench",
        last_human_at=since,
        round_origin=origin,
        group_id=group,
        assignee_id=account,
        assigned_at=since,
        round_last_replier_id=account,
    )
    return _conversation(world, **{**row, **overrides})


def _conversation_of(url, conversation) -> dict:
    [row] = _rows(url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _in_hands(world: World, account: int) -> list[int]:
    return [row["id"] for row in _rows(world.url, "SELECT id FROM customer_conversation WHERE assignee_id = %s", (account,))]


def _events(url, conversation) -> list[dict]:
    rows = _rows(url, "SELECT * FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id", (conversation,))
    return [{key: value for key, value in row.items() if key != "id"} for row in rows]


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


def _reclaimed(world, conversation, account) -> dict:
    return _event(world, conversation, "reclaimed", "system", from_account_id=account, reason="account_disabled")


def _account_of(url, account) -> dict:
    [row] = _rows(url, "SELECT * FROM workbench_account WHERE id = %s", (account,))
    return row


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("workbench_account", "id"),
            ("workbench_session", "id"),
            ("workbench_notice", "id"),
            ("config_change", "id"),
            ("assignment_settings", "tenant_id"),
        )
    }


def _live_sessions(url, account) -> int:
    [row] = _rows(
        url, "SELECT COUNT(*) AS n FROM workbench_session WHERE account_id = %s AND revoked_at IS NULL", (account,)
    )
    return row["n"]


def _disable(engine, username="jia", now=NOW):
    return accounts.disable_account(engine, actor=ACTOR, reason=REASON, slug=SLUG, username=username, now=now)


def _set_role(engine, username, role, now=NOW):
    return accounts.set_role(engine, actor=ACTOR, reason=REASON, slug=SLUG, username=username, role=role, now=now)


def _refused(kind, call, *args, **kwargs) -> accounts.AccountRefused:
    with pytest.raises(accounts.AccountRefused) as refused:
        call(*args, **kwargs)
    assert refused.value.kind == kind
    return refused.value


def _constraints_hold(row: dict) -> bool:
    """Section 5.8's constraints on a customer_conversation row, both halves."""
    def given(column):
        return row[column] is not None

    waiting = given("grouping_due_at") + given("queued_at") + given("assignee_id")
    bottom = (
        "group_id", "grouping_due_at", "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at",
        "round_last_replier_id",
    )
    if row["state"] == "ai":
        top = not any(given(column) for column in ("via", "since", "last_human_at", "expires_at")) and not row["hold"]
    else:
        top = given("since") and given("expires_at")
    return (
        top
        and waiting <= 1
        and (row["menu_options"] is None or given("grouping_due_at"))
        and given("assigned_at") == given("assignee_id")
        and (row["reply_due_at"] is None or given("assignee_id"))
        and (given("round_origin") or (not any(given(column) for column in bottom) and not row["phone_touched"]))
        and (row["state"] != "ai" or row["round_origin"] is None)
        and (not row["phone_touched"] or not (given("queued_at") or given("grouping_due_at") or given("reply_due_at")))
        and (row["round_origin"] != "customer" or row["phone_touched"] or waiting == 1)
    )


def _every_row_holds(url) -> None:
    for row in _rows(url, "SELECT * FROM customer_conversation"):
        assert _constraints_hold(row), row["id"]


class _Background(threading.Thread):
    """`work` in a thread of its own; what it returned or raised kept for the test."""

    def __init__(self, work):
        super().__init__(daemon=True)
        self._work = work
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self._work()
        except BaseException as error:  # noqa: BLE001 - handed to the test to assert on
            self.error = error


def _finished(*threads):
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()
        assert thread.error is None, repr(thread.error)


class _Pause:
    """The first call of `owner.name`, held: `reached` set, then waiting for `go`; every later call goes through."""

    def __init__(self, monkeypatch, owner, name):
        self.reached, self.go = threading.Event(), threading.Event()
        real = getattr(owner, name)
        first = [True]
        guard = threading.Lock()

        def held(*args, **kwargs):
            with guard:
                mine, first[0] = first[0], False
            if mine:
                self.reached.set()
                self.go.wait(30)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, held)


@pytest.fixture
def pause(monkeypatch):
    made = []

    def make(owner, name) -> _Pause:
        made.append(_Pause(monkeypatch, owner, name))
        return made[-1]

    yield make
    for paused in made:
        paused.go.set()


# -- disabling: each conversation in their hands ------------------------------------------


def test_disabling_takes_back_each_conversation_as_its_round_has_it(world, engine):
    _online(world, world.yi)
    phoned = _held(world, world.jia, phone_touched=1)
    sales = _held(world, world.jia)
    after_sales = _held(world, world.jia, group=world.after_sales)
    no_group = _held(world, world.jia, group=None)
    staff = _held(world, world.jia, origin="staff")
    lapsed_since = NOW_MS - timedelta(days=2)
    lapsed = _held(world, world.jia, since=lapsed_since)
    theirs = (phoned, sales, after_sales, no_group, staff, lapsed)
    before = {conversation: _conversation_of(world.url, conversation) for conversation in theirs}
    _insert(world.url, "workbench_session", session_row(world.tenant, world.jia, expires_at=NOW_MS + timedelta(hours=1)))

    result = _disable(engine)

    # One session revoked; 丁 and the Acuven staff supervisor notified.
    assert result == accounts.AccountChange(world.jia, True, 1, 2, theirs)
    assert _in_hands(world, world.jia) == []

    # A phone replied this round: no one's, and left so.
    assert _conversation_of(world.url, phoned) == {
        **before[phoned], "assignee_id": None, "assigned_at": None, "updated_at": NOW_MS,
    }
    assert _events(world.url, phoned) == [_reclaimed(world, phoned, world.jia)]

    # The customer's, in the sales group: chosen for again there, and 乙 is online.
    assert _conversation_of(world.url, sales) == {
        **before[sales],
        "assignee_id": world.yi,
        "assigned_at": NOW_MS,
        "reply_due_at": NOW_MS + REPLY_TIMEOUT,
        "updated_at": NOW_MS,
    }
    assert _events(world.url, sales) == [
        _reclaimed(world, sales, world.jia),
        _event(world, sales, "assigned", "auto", to_account_id=world.yi, reason="round_robin"),
    ]

    # The customer's, in the after-sales group: 丙 is away, so its queue.
    assert _conversation_of(world.url, after_sales) == {
        **before[after_sales], "assignee_id": None, "assigned_at": None, "queued_at": NOW_MS, "updated_at": NOW_MS,
    }
    assert _events(world.url, after_sales) == [
        _reclaimed(world, after_sales, world.jia),
        _event(world, after_sales, "queued", "auto", to_group_id=world.after_sales),
    ]

    # The customer's with no group: the default group first.
    assert _conversation_of(world.url, no_group)["group_id"] == world.sales
    assert _conversation_of(world.url, no_group)["assignee_id"] == world.yi
    assert _events(world.url, no_group) == [
        _reclaimed(world, no_group, world.jia),
        _event(world, no_group, "group_set", "auto", to_group_id=world.sales, reason="default_group"),
        _event(world, no_group, "assigned", "auto", to_account_id=world.yi, reason="round_robin"),
    ]

    # Not the customer's: the round ends, 甲 kept as the colleague before.
    ended = {
        **before[staff],
        "state": "ai", "via": None, "since": None, "last_human_at": None, "expires_at": None,
        "round_origin": None, "group_id": None, "assignee_id": None, "assigned_at": None,
        "round_last_replier_id": None, "last_agent_id": world.jia, "updated_at": NOW_MS,
    }
    assert _conversation_of(world.url, staff) == ended
    assert _events(world.url, staff) == [
        _reclaimed(world, staff, world.jia),
        _event(world, staff, "round_ended", "system", from_account_id=world.jia, reason="account_disabled"),
    ]

    # Over already, and the loop had not ended it: ended as idle, given to no one.
    assert _conversation_of(world.url, lapsed) == {**ended, "id": lapsed, "customer_ref": before[lapsed]["customer_ref"]}
    assert _events(world.url, lapsed) == [
        _event(world, lapsed, "round_ended", "system", from_account_id=world.jia, reason="idle_expired"),
    ]

    _every_row_holds(world.url)
    account = _account_of(world.url, world.jia)
    assert (account["disabled_at"], account["presence"]) == (NOW_MS, "away")
    assert _live_sessions(world.url, world.jia) == 0
    # The record, the notices and the conversations in one transaction: all of them are there.
    [record] = _rows(world.url, "SELECT action FROM config_change")
    assert record["action"] == "workbench_account.disable"
    assert len(_rows(world.url, "SELECT id FROM workbench_notice WHERE subject_account_id = %s", (world.jia,))) == 2


def test_disabling_with_nothing_in_their_hands_is_as_before(world, engine):
    queued = _queued(world)
    held = _held(world, world.yi)
    before = _rows(world.url, "SELECT * FROM customer_conversation ORDER BY id")

    result = _disable(engine)

    # 丁 and the Acuven staff supervisor are notified; nothing was taken back.
    assert result == accounts.AccountChange(world.jia, True, 0, 2)
    assert _rows(world.url, "SELECT * FROM customer_conversation ORDER BY id") == before
    assert _rows(world.url, "SELECT * FROM assignment_event") == []
    [record] = _rows(world.url, "SELECT * FROM config_change")
    assert record["action"] == "workbench_account.disable" and queued and held


def test_the_disabled_colleague_is_never_chosen_again(world, engine):
    _online(world, world.jia)
    solo = _insert(world.url, "agent_group", group_row(world.tenant, "Solo"))
    _insert(world.url, "agent_group_member", member_row(solo, world.jia))
    conversation = _held(world, world.jia, group=solo, last_agent_id=world.jia)

    _disable(engine)

    after = _conversation_of(world.url, conversation)
    assert (after["assignee_id"], after["queued_at"], after["group_id"]) == (None, NOW_MS, solo)
    assert _account_of(world.url, world.jia)["last_auto_assigned_at"] is None


def test_what_is_not_in_their_hands_is_left_alone(world, engine):
    _online(world, world.yi)
    mine = _held(world, world.jia)
    # On the channel that does not assign: no one's, whoever replied.
    quiet = _conversation(
        world, channel=world.quiet_channel, state="human", via="workbench", since=MORNING, last_human_at=MORNING,
        expires_at=MORNING + timedelta(hours=24), round_no=1, updated_at=MORNING,
    )
    others = _held(world, world.yi)
    queued = _queued(world, world.after_sales)
    elsewhere = _conversation(
        world, tenant=world.other_tenant, channel=world.other_channel,
        **_customer_round(state="human", group_id=None, assignee_id=world.other_account, assigned_at=MORNING),
    )
    untouched = [quiet, others, queued, elsewhere]
    before = [_conversation_of(world.url, conversation) for conversation in untouched]

    result = _disable(engine)

    assert result.reclaimed == (mine,)
    assert [_conversation_of(world.url, conversation) for conversation in untouched] == before
    for conversation in untouched:
        assert _events(world.url, conversation) == []


def test_presence_is_away_after_disabling_and_stays_away_once_enabled(world, engine):
    _online(world, world.jia)

    _disable(engine)
    accounts.enable_account(engine, actor=ACTOR, reason=REASON, slug=SLUG, username="jia", now=LATER)

    account = _account_of(world.url, world.jia)
    assert (account["disabled_at"], account["presence"]) == (None, "away")
    # The change recorded is the one asked for.
    records = _rows(world.url, "SELECT changes FROM config_change ORDER BY id")
    assert all("presence" not in record["changes"] for record in records)


def test_the_conversations_go_back_with_the_rest_when_anything_fails(world, engine, monkeypatch):
    _online(world, world.yi)
    _held(world, world.jia)
    _held(world, world.jia, origin="staff")
    _insert(world.url, "workbench_session", session_row(world.tenant, world.jia, expires_at=NOW_MS + timedelta(hours=1)))
    before = _everything(world.url)

    def failing(*args, **kwargs):
        raise RuntimeError("the record could not be written")

    monkeypatch.setattr(accounts, "_record", failing)
    with pytest.raises(RuntimeError):
        _disable(engine)

    assert _everything(world.url) == before


def test_no_customer_number_in_a_result_a_refusal_or_the_log(world, engine, caplog):
    caplog.set_level(logging.DEBUG)
    _online(world, world.yi)
    for _ in range(3):
        _held(world, world.jia)

    result = _disable(engine)
    refused = _refused(accounts.LAST_SUPERVISOR, _disable, engine, "ding")

    refs = [row["customer_ref"] for row in _rows(world.url, "SELECT customer_ref FROM customer_conversation")]
    for text in (repr(result), str(refused), repr(refused), caplog.text):
        for ref in refs:
            assert ref not in text


# -- an account past its expiry -----------------------------------------------------------


def _staff_agent(world: World, digest, *, expires_at, **overrides) -> int:
    account = _insert(
        world.url,
        "workbench_account",
        account_row(world.tenant, "kelvin.acuven", password_hash=digest, platform_staff=1, expires_at=expires_at, **overrides),
    )
    _insert(world.url, "agent_group_member", member_row(world.sales, account))
    return account


def test_an_expired_account_is_disabled_with_its_conversations_and_nothing_recorded(world, engine, digest):
    _online(world, world.yi)
    kelvin = _staff_agent(world, digest, expires_at=NOW_MS - timedelta(hours=1), presence="online")
    conversation = _held(world, kelvin)
    _insert(world.url, "workbench_session", session_row(world.tenant, kelvin, expires_at=NOW_MS + timedelta(hours=1)))

    result = accounts.expire_account(engine, account_id=kelvin, now=NOW)

    assert result == accounts.AccountChange(kelvin, True, 1, 0, (conversation,))
    account = _account_of(world.url, kelvin)
    assert (account["disabled_at"], account["presence"]) == (NOW_MS, "away")
    assert _live_sessions(world.url, kelvin) == 0
    assert _in_hands(world, kelvin) == []
    assert _conversation_of(world.url, conversation)["assignee_id"] == world.yi
    assert _events(world.url, conversation)[0] == _reclaimed(world, conversation, kelvin)
    assert _rows(world.url, "SELECT * FROM config_change") == []
    assert _rows(world.url, "SELECT * FROM workbench_notice") == []
    _every_row_holds(world.url)

    # Twice: nothing more.
    before = _everything(world.url)
    assert accounts.expire_account(engine, account_id=kelvin, now=LATER) == accounts.AccountChange(kelvin, False)
    assert _everything(world.url) == before


@pytest.mark.parametrize(
    "overrides, now",
    [
        pytest.param({"expires_at": NOW_MS + timedelta(hours=1)}, NOW, id="not-yet"),
        pytest.param({"expires_at": NOW_MS - timedelta(hours=1), "disabled_at": MORNING}, NOW, id="disabled-already"),
    ],
)
def test_only_an_account_past_its_expiry_and_enabled_is_expired(world, engine, digest, overrides, now):
    kelvin = _staff_agent(world, digest, **overrides)
    _held(world, kelvin)
    before = _everything(world.url)

    assert accounts.expire_account(engine, account_id=kelvin, now=now) == accounts.AccountChange(kelvin, False)
    assert _everything(world.url) == before


def test_an_account_expiring_this_very_moment_is_expired(world, engine, digest):
    kelvin = _staff_agent(world, digest, expires_at=NOW_MS)
    assert accounts.expire_account(engine, account_id=kelvin, now=NOW).changed


def test_an_account_with_no_expiry_or_not_there_is_left_alone(world, engine):
    _held(world, world.jia)
    before = _everything(world.url)

    assert accounts.expire_account(engine, account_id=world.jia, now=NOW) == accounts.AccountChange(world.jia, False)
    assert accounts.expire_account(engine, account_id=999999, now=NOW) == accounts.AccountChange(999999, False)
    assert _everything(world.url) == before


def test_an_expired_account_comes_back_with_a_new_expiry_then_enabled(world, engine, digest):
    kelvin = _staff_agent(world, digest, expires_at=NOW_MS - timedelta(hours=1))
    accounts.expire_account(engine, account_id=kelvin, now=NOW)
    login = dict(slug=SLUG, username="kelvin.acuven", password=PASSWORD, source=SOURCE)
    assert sessions.login(**login, now=LATER).outcome == sessions.FAILED

    common = dict(actor=ACTOR, reason=REASON, slug=SLUG, username="kelvin.acuven", now=LATER)
    _refused(accounts.ACCOUNT_EXPIRED, accounts.enable_account, engine, **common)
    assert accounts.set_expiry(engine, **common, expires_in_days=7).changed
    assert accounts.enable_account(engine, **common).changed

    assert sessions.login(**login, now=LATER).outcome == sessions.LOGGED_IN


# -- the last supervisor ------------------------------------------------------------------


def _assigning(world: World, enabled: bool) -> None:
    _execute(world.url, "UPDATE channel SET assignment_enabled = %s WHERE id = %s", (int(enabled), world.channel))


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda engine: _disable(engine, "ding"), id="disable"),
        pytest.param(lambda engine: _set_role(engine, "ding", "agent"), id="set-role-agent"),
    ],
)
def test_the_last_supervisor_is_neither_disabled_nor_made_an_agent(world, engine, call):
    # sam, a supervisor disabled already, and the Acuven staff supervisor do not count.
    _insert(world.url, "workbench_account", account_row(world.tenant, "sam", role="supervisor", disabled_at=MORNING))
    before = _everything(world.url)

    refused = _refused(accounts.LAST_SUPERVISOR, call, engine)

    assert "'ding'" in str(refused)
    assert _everything(world.url) == before


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda engine: _disable(engine, "ding"), id="disable"),
        pytest.param(lambda engine: _set_role(engine, "ding", "agent"), id="set-role-agent"),
    ],
)
def test_with_no_channel_assigning_the_last_supervisor_goes(world, engine, call):
    _assigning(world, False)
    assert call(engine).changed


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda engine: _disable(engine, "ding"), id="disable"),
        pytest.param(lambda engine: _set_role(engine, "ding", "agent"), id="set-role-agent"),
    ],
)
def test_with_another_enabled_supervisor_the_supervisor_goes(world, engine, call):
    _insert(world.url, "workbench_account", account_row(world.tenant, "eve", role="supervisor"))
    assert call(engine).changed


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda engine: _disable(engine, "acuven.ops"), id="disable-acuven-staff"),
        pytest.param(lambda engine: _set_role(engine, "acuven.ops", "agent"), id="acuven-staff-made-an-agent"),
        pytest.param(lambda engine: _disable(engine, "jia"), id="disable-an-agent"),
        pytest.param(lambda engine: _set_role(engine, "jia", "supervisor"), id="an-agent-made-a-supervisor"),
    ],
)
def test_only_a_supervisor_who_counts_is_held_by_the_rule(world, engine, call):
    assert call(engine).changed


def test_a_call_that_changes_nothing_is_answered_before_the_rule(world, engine):
    before = _everything(world.url)
    assert _set_role(engine, "ding", "supervisor") == accounts.AccountChange(world.ding, False)
    assert _everything(world.url) == before


def test_two_supervisors_disabled_one_after_the_other_the_second_is_refused(world, engine, pause):
    _insert(world.url, "workbench_account", account_row(world.tenant, "eve", role="supervisor"))
    held = pause(accounts, "_record")
    first = _Background(lambda: _disable(engine, "ding"))
    first.start()
    assert held.reached.wait(30)

    second = _Background(lambda: _disable(engine, "eve"))
    second.start()
    second.join(WAIT)
    assert second.is_alive(), "the second should wait for the first's lock on the settings row"
    held.go.set()
    _finished(first)
    second.join(30)

    assert first.result.changed
    assert isinstance(second.error, accounts.AccountRefused), repr(second.error)
    assert second.error.kind == accounts.LAST_SUPERVISOR
    supervisors = _rows(
        world.url,
        "SELECT username FROM workbench_account WHERE tenant_id = %s AND role = 'supervisor' AND disabled_at IS NULL"
        " AND platform_staff = 0",
        (world.tenant,),
    )
    assert supervisors == [{"username": "eve"}]


def test_two_supervisors_disabled_at_the_same_moment_one_goes(world, engine):
    _insert(world.url, "workbench_account", account_row(world.tenant, "eve", role="supervisor"))
    start = threading.Barrier(2)

    def disable(username):
        start.wait(30)
        return _disable(engine, username)

    both = [_Background(lambda: disable("ding")), _Background(lambda: disable("eve"))]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join(30)
        assert not thread.is_alive()

    done = [thread for thread in both if thread.error is None]
    refused = [thread for thread in both if thread.error is not None]
    assert len(done) == len(refused) == 1
    assert done[0].result.changed
    assert isinstance(refused[0].error, accounts.AccountRefused), repr(refused[0].error)
    assert refused[0].error.kind == accounts.LAST_SUPERVISOR


# -- side by side with the operations and logins ------------------------------------------

OTHERS = {
    "claim": lambda engine, world, conversation: operations.claim(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=NOW
    ),
    "transfer": lambda engine, world, conversation: operations.transfer(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.ding, target_id=world.jia, now=NOW
    ),
    "reply": lambda engine, world, conversation: replies.record(
        engine, tenant_id=world.tenant, conversation_id=conversation, account_id=world.jia,
        idempotency_key="k-1", body="On its way.", now=NOW,
    ),
}
REFUSED = {"claim": operations.ACTOR_DISABLED, "transfer": rounds.TARGET_DISABLED, "reply": replies.ACTOR_DISABLED}


@pytest.mark.parametrize("name", OTHERS)
def test_disabling_first_then_the_operation_on_them_is_refused(world, engine, pause, name):
    conversation = _queued(world)
    _held(world, world.jia)
    held = pause(accounts, "_record")
    disable = _Background(lambda: _disable(engine))
    disable.start()
    assert held.reached.wait(30)

    other = _Background(lambda: OTHERS[name](engine, world, conversation))
    other.start()
    other.join(WAIT)
    assert other.is_alive(), "the operation should wait for the settings row's lock"
    held.go.set()
    _finished(disable, other)

    assert other.result.refused == REFUSED[name]
    assert _in_hands(world, world.jia) == []
    _every_row_holds(world.url)


@pytest.mark.parametrize("name", OTHERS)
def test_the_operation_first_then_disabling_takes_it_back(world, engine, pause, name):
    conversation = _queued(world)
    held = pause(operations, "write")
    other = _Background(lambda: OTHERS[name](engine, world, conversation))
    other.start()
    assert held.reached.wait(30)

    disable = _Background(lambda: _disable(engine))
    disable.start()
    disable.join(WAIT)
    assert disable.is_alive(), "disabling should wait for the settings row's lock"
    held.go.set()
    _finished(other, disable)

    assert other.result.done
    assert disable.result.reclaimed == (conversation,)
    assert _in_hands(world, world.jia) == []
    after = _conversation_of(world.url, conversation)
    # The customer's round, and no one online: back in the queue.
    assert (after["assignee_id"], after["queued_at"]) == (None, NOW_MS)
    _every_row_holds(world.url)


def _login(now=NOW):
    return sessions.login(slug=SLUG, username="jia", password=PASSWORD, source=SOURCE, now=now)


def test_a_login_holding_the_account_then_disabling(world, engine, pause):
    conversation = _held(world, world.jia)
    held = pause(auth, "password_accepted")
    login = _Background(_login)
    login.start()
    assert held.reached.wait(30)

    disable = _Background(lambda: _disable(engine))
    disable.start()
    disable.join(WAIT)
    assert disable.is_alive(), "disabling should wait for the login's lock on the account"
    held.go.set()
    _finished(login, disable)

    assert login.result.outcome == sessions.LOGGED_IN
    assert disable.result.sessions_revoked == 1 and disable.result.reclaimed == (conversation,)
    assert sessions.current_session(login.result.token, NOW) is None
    assert _in_hands(world, world.jia) == []


def test_disabling_holding_the_account_then_a_login(world, engine, pause):
    conversation = _held(world, world.jia)
    held = pause(accounts, "_record")
    disable = _Background(lambda: _disable(engine))
    disable.start()
    assert held.reached.wait(30)

    login = _Background(_login)
    login.start()
    login.join(WAIT)
    assert login.is_alive(), "the login should wait for the lock on the account"
    held.go.set()
    _finished(disable, login)

    assert login.result.outcome == sessions.FAILED
    assert disable.result.reclaimed == (conversation,)
    assert _in_hands(world, world.jia) == []
