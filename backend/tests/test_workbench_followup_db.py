"""The notices after an assignment is committed, against a database (CHAT-TASK-061).

DESIGN_WORKBENCH.md 0.4 section 10, D-15 and the wiring of W-10. Every test
here is marked `integration` and starts from an empty database migrated to
head, with a tenant written straight in: a WhatsApp channel that assigns,
with both reminders' templates; the sales group (the default) of 甲 (`jia`)
and 乙 (`yi`), the after-sales group of 丙 (`bing`); 丁 (`ding`), a
supervisor with a number registered, and 戊 (`wu`), a supervisor without.
A second tenant has a conversation of its own. Everyone starts away. Meta is
a stand-in sender. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
import pymysql
import pytest

from app.services import whatsapp
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import bulk, followup, notices_whatsapp, timers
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
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 16, 10, 0, 0, 123000)
MS = timedelta(milliseconds=1)
MORNING = datetime(2026, 12, 16, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
DAY = timedelta(hours=24)
REPLY_TIMEOUT = timedelta(seconds=300)
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
PHONE_NUMBER_ID = "111"
DING_NUMBER = "60120000061"
CUSTOMER = "60123450061"
LOGGER = "app.workbench.followup"


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the followup tests")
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


def _notices(url, kind=None) -> list[tuple]:
    """(account, kind, conversation, group, subject, created_at, whatsapp_sent_at) of each notice, in order."""
    rows = _rows(url, "SELECT * FROM workbench_notice ORDER BY id")
    return [
        (
            row["account_id"],
            row["kind"],
            row["customer_conversation_id"],
            row["group_id"],
            row["subject_account_id"],
            row["created_at"],
            row["whatsapp_sent_at"],
        )
        for row in rows
        if kind in (None, row["kind"])
    ]


def _queue_notices(url) -> list[tuple]:
    """(account, conversation, group, created_at) of each `queue_waiting` notice."""
    return [(row[0], row[2], row[3], row[5]) for row in _notices(url, "queue_waiting")]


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
    wu: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, PHONE_NUMBER_ID, assignment_enabled=1))
    _insert(url, "channel_template", template_row(channel, "acuven_queue", "queue_reminder"))
    _insert(url, "channel_template", template_row(channel, "acuven_timeout", "timeout_reminder"))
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
    wu = _insert(url, "workbench_account", account_row(tenant, "wu", role="supervisor", created_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "222", assignment_enabled=1))
    return World(url, tenant, channel, sales, after_sales, jia, yi, bing, ding, wu, other_tenant, other_channel)


SENDING_CHANNEL = resolve.ResolvedChannel(
    id=1,
    phone_number_id=PHONE_NUMBER_ID,
    status="active",
    tenant_id=1,
    tenant_slug="first-example",
    tenant_status="active",
    app_id="app-1",
    business_token="token",
    app_secret="secret",
)


@pytest.fixture(autouse=True)
def channels(monkeypatch):
    monkeypatch.setattr(resolve, "find_channel", lambda number: SENDING_CHANNEL if number == PHONE_NUMBER_ID else None)


class _Sender:
    """Plays Meta: records each message, or raises `failure`."""

    def __init__(self, failure=None):
        self.sent: list[dict] = []
        self.failure = failure

    def __call__(self, payload, channel):
        self.sent.append(payload)
        if self.failure is not None:
            raise self.failure

    @property
    def told(self):
        """(number, template, the group's name) of each message."""
        return [
            (
                payload["to"],
                payload["template"]["name"],
                payload["template"]["components"][0]["parameters"][0]["text"],
            )
            for payload in self.sent
        ]


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


_refs = iter(range(60610000001, 60619999999))


def _conversation(world: World, *, tenant=None, channel=None, **values) -> int:
    tenant = world.tenant if tenant is None else tenant
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(tenant, channel, str(next(_refs)), **values))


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


def _queued(world: World, group: int, queued_at=MORNING) -> int:
    return _conversation(world, **_customer_round(group_id=group, queued_at=queued_at))


def _assigned(world: World, account: int, *, group=None, **overrides) -> int:
    """`account` has it, waiting for their first reply until NOW."""
    group = world.sales if group is None else group
    row = _customer_round(group_id=group, assignee_id=account, assigned_at=NOW - REPLY_TIMEOUT, reply_due_at=NOW)
    return _conversation(world, **{**row, **overrides})


def _notify(engine, world: World, **arguments):
    return followup.notify(engine, tenant_id=world.tenant, now=arguments.pop("now", NOW), **arguments)


# -- a queue from empty to not -------------------------------------------------------------------


def test_the_first_in_an_empty_queue_is_told_of_to_each_supervisor(engine, world):
    conversation = _queued(world, world.sales)

    claims = _notify(engine, world, queued_ids=[conversation])

    assert _notices(world.url) == [
        (world.ding, "queue_waiting", conversation, world.sales, None, NOW, NOW),
        (world.wu, "queue_waiting", conversation, world.sales, None, NOW, None),
    ]
    assert [(claimed.purpose, claimed.account_id) for claimed in claims] == [("queue_reminder", world.ding)]

    sender = _Sender()
    reminded = followup.remind(engine, claims, send=sender)

    assert [reminder.outcome for reminder in reminded] == ["sent"]
    assert sender.told == [(DING_NUMBER, "acuven_queue", "Sales")]


def test_an_earlier_one_told_of_and_still_waiting_means_no_notice(engine, world):
    first = _queued(world, world.sales)
    _notify(engine, world, queued_ids=[first])
    second = _queued(world, world.sales, NOW)

    assert _notify(engine, world, queued_ids=[second], now=NOW + MS) == ()

    assert {row[1] for row in _queue_notices(world.url)} == {first}
    assert len(_queue_notices(world.url)) == 2


def test_a_notice_missed_for_the_one_before_is_made_up_by_the_next(engine, world):
    first = _queued(world, world.sales)
    second = _queued(world, world.sales, NOW - MS)

    _notify(engine, world, queued_ids=[second])

    # Naming the earliest in the queue.
    assert _queue_notices(world.url) == [
        (world.ding, first, world.sales, NOW),
        (world.wu, first, world.sales, NOW),
    ]


def test_several_at_once_tell_once_a_group_and_each_group_once(engine, world):
    sales_first = _queued(world, world.sales, MORNING)
    sales_second = _queued(world, world.sales, MORNING)
    after_sales = _queued(world, world.after_sales, MORNING + MS)

    claims = _notify(engine, world, queued_ids=[sales_second, after_sales, sales_first])

    assert _queue_notices(world.url) == [
        (world.ding, sales_first, world.sales, NOW),
        (world.wu, sales_first, world.sales, NOW),
        (world.ding, after_sales, world.after_sales, NOW),
        (world.wu, after_sales, world.after_sales, NOW),
    ]
    # One WhatsApp: the earlier queue's; the second is held back by the limit.
    assert [(claimed.account_id, claimed.group_name) for claimed in claims] == [(world.ding, "Sales")]


def test_called_twice_tells_once(engine, world):
    conversation = _queued(world, world.sales)

    _notify(engine, world, queued_ids=[conversation])
    again = _notify(engine, world, queued_ids=[conversation], now=NOW + timedelta(minutes=10))

    assert again == ()
    assert len(_queue_notices(world.url)) == 2


def test_two_queued_almost_at_once_the_later_judged_first_tell_once(engine, world):
    earlier = _queued(world, world.sales, NOW - 2 * MS)
    later = _queued(world, world.sales, NOW - MS)

    _notify(engine, world, queued_ids=[later])
    _notify(engine, world, queued_ids=[earlier], now=NOW + MS)

    assert _queue_notices(world.url) == [
        (world.ding, earlier, world.sales, NOW),
        (world.wu, earlier, world.sales, NOW),
    ]


def test_one_queued_again_since_its_notice_is_told_of_again(engine, world):
    conversation = _queued(world, world.sales, MORNING)
    _notify(engine, world, queued_ids=[conversation], now=MORNING)
    # Taken and back in the queue since: its notice is from before it went in.
    _execute(world.url, "UPDATE customer_conversation SET queued_at = %s WHERE id = %s", (NOW, conversation))

    _notify(engine, world, queued_ids=[conversation])

    assert [row[3] for row in _queue_notices(world.url)] == [MORNING, MORNING, NOW, NOW]


def test_the_notice_is_written_no_earlier_than_the_conversation_went_in(engine, world):
    # Queued again by another process a moment after the moment this call was given.
    conversation = _queued(world, world.sales, NOW + 5 * MS)

    _notify(engine, world, queued_ids=[conversation])
    _notify(engine, world, queued_ids=[conversation], now=NOW + 5 * MS)

    assert [row[3] for row in _queue_notices(world.url)] == [NOW + 5 * MS, NOW + 5 * MS]


def test_one_no_longer_in_the_queue_is_not_told_of(engine, world):
    conversation = _assigned(world, world.jia)

    assert _notify(engine, world, queued_ids=[conversation]) == ()
    assert _notices(world.url) == []


def test_another_tenants_conversation_is_taken_as_not_there(engine, world):
    _insert(world.url, "assignment_settings", settings_row(world.other_tenant))
    other_group = _insert(world.url, "agent_group", group_row(world.other_tenant, "Sales"))
    theirs = _conversation(
        world,
        tenant=world.other_tenant,
        channel=world.other_channel,
        **_customer_round(group_id=other_group, queued_at=MORNING),
    )

    assert _notify(engine, world, queued_ids=[theirs]) == ()
    assert _notices(world.url) == []


def test_with_no_supervisor_nothing_is_written_and_the_next_tells(engine, world):
    _execute(world.url, "UPDATE workbench_account SET role = 'agent', notify_number = NULL WHERE role = 'supervisor'")
    first = _queued(world, world.sales)
    _notify(engine, world, queued_ids=[first])
    _execute(world.url, "UPDATE workbench_account SET role = 'supervisor' WHERE id = %s", (world.wu,))
    second = _queued(world, world.sales, NOW)

    _notify(engine, world, queued_ids=[second], now=NOW + MS)

    assert _queue_notices(world.url) == [(world.wu, first, world.sales, NOW + MS)]


# -- a group deleted into the default group -----------------------------------------------------------


def _delete_after_sales(engine, world: World):
    with engine.begin() as connection:
        return bulk.delete_group(
            connection, tenant_id=world.tenant, group_id=world.after_sales, actor_id=world.ding, now=NOW
        )


def test_a_group_deleted_into_the_empty_default_queue_tells_once(engine, world):
    _queued(world, world.after_sales, MORNING + MS)
    moved_first = _queued(world, world.after_sales, MORNING)
    result = _delete_after_sales(engine, world)
    assert result.default_queue_was_empty

    claims = _notify(engine, world, default_group_id=result.default_group_id)

    # Named: the earliest in the queue, the one that went in first, not the smallest id.
    assert _queue_notices(world.url) == [
        (world.ding, moved_first, world.sales, NOW),
        (world.wu, moved_first, world.sales, NOW),
    ]
    assert [(claimed.account_id, claimed.group_name) for claimed in claims] == [(world.ding, "Sales")]


def test_a_default_queue_empty_by_now_tells_no_one(engine, world):
    assert _notify(engine, world, default_group_id=world.sales) == ()
    assert _notices(world.url) == []


def test_the_old_groups_notices_do_not_count_in_the_default_group(engine, world):
    moved = _queued(world, world.after_sales)
    _notify(engine, world, queued_ids=[moved], now=MORNING)
    _delete_after_sales(engine, world)  # its notify did not happen
    newcomer = _queued(world, world.sales, NOW)

    _notify(engine, world, queued_ids=[newcomer], now=NOW + MS)

    assert _queue_notices(world.url)[2:] == [
        (world.ding, moved, world.sales, NOW + MS),
        (world.wu, moved, world.sales, NOW + MS),
    ]


# -- a conversation taken back on time ----------------------------------------------------------------


def test_taken_back_into_an_empty_queue_tells_of_the_timeout_and_the_queue(engine, world):
    conversation = _assigned(world, world.jia)
    [reclaimed] = timers.reclaim_due(engine, now=NOW).reclaimed
    assert (reclaimed.previous_group_id, reclaimed.queued_at, reclaimed.due_at) == (world.sales, NOW, NOW)

    claims = _notify(engine, world, reclaimed=[reclaimed])

    assert _notices(world.url) == [
        (world.ding, "reply_timeout", conversation, world.sales, world.jia, NOW, NOW),
        (world.wu, "reply_timeout", conversation, world.sales, world.jia, NOW, None),
        (world.jia, "reclaimed_from_you", conversation, world.sales, None, NOW, None),
        (world.ding, "queue_waiting", conversation, world.sales, None, NOW, None),
        (world.wu, "queue_waiting", conversation, world.sales, None, NOW, None),
    ]
    # The timeout's WhatsApp first; the queue's is held back by the limit.
    sender = _Sender()
    followup.remind(engine, claims, send=sender)
    assert sender.told == [(DING_NUMBER, "acuven_timeout", "Sales")]


def test_taken_back_and_given_to_another_has_no_queue_notice(engine, world):
    _online(world, world.yi)
    _assigned(world, world.jia)
    [reclaimed] = timers.reclaim_due(engine, now=NOW).reclaimed
    assert (reclaimed.assignee_id, reclaimed.queued_at) == (world.yi, None)

    _notify(engine, world, reclaimed=[reclaimed])

    assert {row[1] for row in _notices(world.url)} == {"reply_timeout", "reclaimed_from_you"}


def test_a_supervisor_taken_back_from_gets_no_timeout_whatsapp_but_the_queues(engine, world):
    conversation = _assigned(world, world.ding)
    [reclaimed] = timers.reclaim_due(engine, now=NOW).reclaimed

    claims = _notify(engine, world, reclaimed=[reclaimed])

    assert [(row[0], row[1]) for row in _notices(world.url)] == [
        (world.wu, "reply_timeout"),
        (world.ding, "reclaimed_from_you"),
        (world.ding, "queue_waiting"),
        (world.wu, "queue_waiting"),
    ]
    assert [(claimed.purpose, claimed.account_id) for claimed in claims] == [("queue_reminder", world.ding)]
    assert conversation


def test_a_timeout_of_a_round_with_no_group_names_the_default_group_on_whatsapp(engine, world):
    conversation = _conversation(
        world,
        state="human",
        via="workbench",
        since=MORNING,
        last_human_at=MORNING,
        expires_at=MORNING + DAY,
        round_no=1,
        round_origin="staff",
        assignee_id=world.jia,
        assigned_at=NOW - REPLY_TIMEOUT,
        reply_due_at=NOW,
        updated_at=MORNING,
    )
    [reclaimed] = timers.reclaim_due(engine, now=NOW).reclaimed
    assert (reclaimed.ended, reclaimed.group_id, reclaimed.previous_group_id) == (True, None, None)

    sender = _Sender()
    followup.remind(engine, _notify(engine, world, reclaimed=[reclaimed]), send=sender)

    # The page notice's group is left empty; the WhatsApp names the default group.
    assert {(row[2], row[3]) for row in _notices(world.url)} == {(conversation, None)}
    assert sender.told == [(DING_NUMBER, "acuven_timeout", "Sales")]


def test_timeouts_are_reminded_by_when_they_were_due(engine, world):
    _assigned(world, world.bing, group=world.after_sales, reply_due_at=NOW - MS)
    _assigned(world, world.jia)
    reclaimed = timers.reclaim_due(engine, now=NOW).reclaimed

    claims = _notify(engine, world, reclaimed=list(reversed(reclaimed)))

    assert [claimed.group_name for claimed in claims] == ["After-sales"]


# -- WhatsApp: at most one in five minutes ---------------------------------------------------------


def test_a_supervisor_gets_one_whatsapp_in_five_minutes_across_calls(engine, world):
    first = _queued(world, world.sales)
    second = _queued(world, world.after_sales)

    assert len(_notify(engine, world, queued_ids=[first])) == 1
    assert _notify(engine, world, queued_ids=[second], now=NOW + timedelta(minutes=5) - MS) == ()
    # The page notice is there all the same.
    assert len(_queue_notices(world.url)) == 4


def test_a_send_that_failed_takes_no_place(engine, world):
    first = _queued(world, world.sales)
    second = _queued(world, world.after_sales)
    response = httpx.Response(400, request=httpx.Request("POST", "https://graph.facebook.com/v20.0/x/messages"))
    refused = whatsapp.WhatsAppSendError("refused", status_code=400, response=response)

    reminded = followup.remind(engine, _notify(engine, world, queued_ids=[first]), send=_Sender(refused))
    assert [reminder.outcome for reminder in reminded] == ["failed"]

    assert len(_notify(engine, world, queued_ids=[second], now=NOW + MS)) == 1
    assert [row[6] for row in _notices(world.url) if row[0] == world.ding] == [None, NOW + MS]


def test_a_send_with_no_answer_keeps_its_place(engine, world):
    first = _queued(world, world.sales)
    second = _queued(world, world.after_sales)

    followup.remind(engine, _notify(engine, world, queued_ids=[first]), send=_Sender(httpx.ReadTimeout("no answer")))

    assert _notify(engine, world, queued_ids=[second], now=NOW + MS) == ()


def _held_up(world: World, *works):
    """Each of `works` in a thread of its own, all waiting on the tenant's settings row until it is let go."""
    results, errors = {}, []

    def run(name, work):
        try:
            results[name] = work()
        except Exception as error:  # reported below
            errors.append(error)

    threads = [threading.Thread(target=run, args=(index, work)) for index, work in enumerate(works)]
    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
        for thread in threads:
            thread.start()
            thread.join(WAIT)
        assert not results
        holder.rollback()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()
    assert not errors and not any(thread.is_alive() for thread in threads)
    return [results[index] for index in range(len(works))]


def test_two_processes_at_once_tell_once(engine, world):
    conversation = _queued(world, world.sales)

    results = _held_up(world, *[lambda: _notify(engine, world, queued_ids=[conversation])] * 2)

    assert len(_queue_notices(world.url)) == 2
    assert sorted(len(claims) for claims in results) == [0, 1]


def test_two_processes_at_once_send_one_whatsapp(engine, world):
    first = _queued(world, world.sales)
    second = _queued(world, world.after_sales)

    results = _held_up(
        world,
        lambda: _notify(engine, world, queued_ids=[first]),
        lambda: _notify(engine, world, queued_ids=[second]),
    )

    assert len(_queue_notices(world.url)) == 4
    assert sorted(len(claims) for claims in results) == [0, 1]


# -- a failure is never the caller's ---------------------------------------------------------------


def test_notices_not_written_send_nothing_and_raise_nothing(engine, world, monkeypatch, caplog):
    conversation = _queued(world, world.sales)

    def broken(connection, **arguments):
        raise RuntimeError(f"cannot claim for {CUSTOMER}")

    monkeypatch.setattr(notices_whatsapp, "claim", broken)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        claims = _notify(engine, world, queued_ids=[conversation])

    assert claims == ()
    # Rolled back with the claim: no page notice, and the next call tells.
    assert _notices(world.url) == []
    assert CUSTOMER not in caplog.text
    assert [record.getMessage() for record in caplog.records if record.name == LOGGER] == [
        f"followup: the notices of tenant {world.tenant} were not written (RuntimeError); no reminder sent"
    ]


def test_a_tenant_with_no_settings_is_told_nothing(engine, world):
    theirs = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)

    assert followup.notify(engine, tenant_id=world.other_tenant, now=NOW, queued_ids=[theirs]) == ()
    assert _notices(world.url) == []


def test_notices_hold_no_customer_number(engine, world):
    conversation = _conversation(world, **_customer_round(group_id=world.sales, queued_at=MORNING))
    _execute(world.url, "UPDATE customer_conversation SET customer_ref = %s WHERE id = %s", (CUSTOMER, conversation))

    claims = _notify(engine, world, queued_ids=[conversation])

    for row in _rows(world.url, "SELECT * FROM workbench_notice"):
        assert CUSTOMER not in str(row)
    for claimed in claims:
        assert CUSTOMER not in repr(claimed) and claimed.number == DING_NUMBER


# -- grouping on time: what the loop passes on ------------------------------------------------------


def test_grouping_on_time_says_which_conversation_and_whether_it_was_queued(engine, world):
    conversation = _conversation(world, **_customer_round(grouping_due_at=NOW - MS))

    [grouped] = timers.group_due(engine, now=NOW).grouped

    assert (grouped.conversation_id, grouped.outcome, grouped.assignee_id, grouped.queued_group_id) == (
        conversation, "queued", None, world.sales,
    )
    _notify(engine, world, queued_ids=[grouped.conversation_id])
    assert _queue_notices(world.url)[0][1:3] == (conversation, world.sales)
