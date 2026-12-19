"""The background loop's whole round, against a database (CHAT-TASK-065).

DESIGN_WORKBENCH.md 0.4 sections 7.3, the end of 7.2, D-10 and W-09, and the
requirement's section 5 examples 4, 5, 9 and 11. Every test here is marked
`integration` and starts from an empty database migrated to head, with a
tenant written straight in, as the requirement's examples set it: a WhatsApp
channel that assigns, with both reminders' templates, and a quiet one that
does not; the sales group of 甲 (`jia`) and 乙 (`yi`) -- the default group --
the after-sales group of 丙 (`bing`), and 丁 (`ding`), a supervisor in no
group with a number for the reminders. Everyone starts away.

A round is services/handover.py's own (`run_expiry_forever`, stopped at its
first sleep), at a moment the test sets on its clock: the lapsed takeovers,
the workbench's part, then the daily cleanup (CHAT-TASK-088) -- a stand-in
that writes down its moment, but in the test that asks for `real_cleanup`.
Telling the customer and Meta are stand-ins that write down what they were
given. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest

from app.config import settings
from app.services import handover, whatsapp
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import bulk, loop, operations, telling
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    group_row,
    insert,
    login_attempt_row,
    member_row,
    meta_app_row,
    raw,
    settings_row,
    template_row,
    tenant_row,
)
from tests.test_workbench_timers_db import _meets_5_8

pytestmark = pytest.mark.integration

# Whole seconds: the clock hands the loop Unix seconds, and these come back exactly.
T0 = datetime(2026, 12, 17, 9, 0, 0)
MINUTE = timedelta(minutes=1)
REPLY_TIMEOUT = timedelta(seconds=300)
DAY = timedelta(hours=24)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
PHONE_NUMBER_ID = "111"
DING_NUMBER = "60120000065"


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, and the app's runtime engine on it."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    monkeypatch.setattr(settings, "mysql_url", mysql_url)
    yield mysql_url
    tenancy_db.drop_runtime_engine()


@pytest.fixture
def engine(database):
    """An engine of the test's own, for the operations a test makes and the two loops at once."""
    engine = tenancy_db.engine_from_url(database, feature="the loop tests")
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
    quiet: int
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
    channel = _insert(url, "channel", channel_row(tenant, app, PHONE_NUMBER_ID, assignment_enabled=1))
    quiet = _insert(url, "channel", channel_row(tenant, app, "112", assignment_enabled=0))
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
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))
    return World(url, tenant, channel, quiet, sales, after_sales, jia, yi, bing, ding)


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


class Meta:
    """Plays Meta for the reminders, and `telling.tell` for the customers; writes down both.

    `free`: on telling, check that the loop holds no lock on the tenant's
    settings row or the conversation's -- no transaction of its is open.
    What it found wrong is in `problems`: the loop logs what `tell` raises,
    so an assertion there would go unseen.
    """

    def __init__(self, world: World, *, free: bool = True):
        self.world = world
        self.free = free
        self.sent: list[dict] = []
        self.told: list[tuple[str, str]] = []
        self.at_telling: list[dict] = []
        self.problems: list[str] = []
        self.lock = threading.Lock()

    def send(self, payload, channel):
        with self.lock:
            self.sent.append(payload)

    def tell(self, channel_id, customer_ref, line):
        if self.free:
            try:
                _execute(
                    self.world.url,
                    "SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE NOWAIT",
                    (self.world.tenant,),
                )
                _execute(
                    self.world.url,
                    "SELECT id FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s"
                    " FOR UPDATE NOWAIT",
                    (channel_id, customer_ref),
                )
            except Exception as error:  # reported by the test
                self.problems.append(f"a lock was held while telling ({type(error).__name__})")
        with self.lock:
            self.at_telling.append({"notices": _notices(self.world), "sent": len(self.sent)})
            self.told.append((customer_ref, line))
        return True

    @property
    def reminded(self) -> list[tuple[str, str, str]]:
        """(number, template, the group's name) of each reminder."""
        return [
            (
                payload["to"],
                payload["template"]["name"],
                payload["template"]["components"][0]["parameters"][0]["text"],
            )
            for payload in self.sent
        ]


@pytest.fixture
def meta(world, monkeypatch) -> Meta:
    meta = Meta(world)
    monkeypatch.setattr(telling, "tell", meta.tell)
    monkeypatch.setattr(whatsapp, "send_raw", meta.send)
    monkeypatch.setattr(resolve, "find_channel", lambda number: SENDING_CHANNEL if number == PHONE_NUMBER_ID else None)
    return meta


class _Stop(Exception):
    """Raised by the loop's sleep: one round, and no more."""


def _stop(seconds):
    raise _Stop


class Clock:
    """The moment the loop reads, set by the test."""

    def __init__(self):
        self.at = T0

    def __call__(self) -> float:
        return self.at.timestamp()


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(handover, "_now", clock)
    return clock


@pytest.fixture
def real_cleanup():
    """Asked for by a test whose rounds run the real daily cleanup; see `cleanups`."""


@pytest.fixture(autouse=True)
def cleanups(request, monkeypatch) -> list[datetime]:
    """The moment each round's daily cleanup was given, run as a stand-in, so it reads nothing.

    Not in a test that asks for `real_cleanup`: there the real one runs, and
    this list stays empty.
    """
    given: list[datetime] = []
    if "real_cleanup" not in request.fixturenames:
        monkeypatch.setattr(handover.retention, "run_daily", lambda *, now: given.append(now))
    return given


def _round(clock: Clock, at: datetime) -> None:
    """One whole round of the background loop at `at`: the lapsed takeovers, the workbench's part, the cleanup."""
    clock.at = at
    with pytest.raises(_Stop):
        handover.run_expiry_forever(sleep=_stop)


_refs = iter(range(60650000001, 60659999999))


def _conversation(world: World, *, channel=None, **values) -> tuple[int, str]:
    """A conversation written straight in; its id and its customer."""
    ref = str(next(_refs))
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, ref, **values)), ref


def _customer_round(since, **overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": since,
        "expires_at": since + DAY,
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": since,
    }
    return {**row, **overrides}


def _row(world: World, conversation: int) -> dict:
    [row] = _rows(world.url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _kinds(world: World, conversation: int) -> list[tuple[str, str | None]]:
    rows = _rows(
        world.url,
        "SELECT kind, reason FROM assignment_event WHERE customer_conversation_id = %s ORDER BY id",
        (conversation,),
    )
    return [(row["kind"], row["reason"]) for row in rows]


def _notices(world: World) -> list[tuple[int, str, int]]:
    """(account, kind, conversation) of each notice, in order."""
    rows = _rows(world.url, "SELECT account_id, kind, customer_conversation_id FROM workbench_notice ORDER BY id")
    return [(row["account_id"], row["kind"], row["customer_conversation_id"]) for row in rows]


def _presence(world: World, account: int) -> str:
    [row] = _rows(world.url, "SELECT presence FROM workbench_account WHERE id = %s", (account,))
    return row["presence"]


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


def _all_meet_5_8(world: World) -> None:
    for row in _rows(world.url, "SELECT * FROM customer_conversation"):
        _meets_5_8(row)


# -- the grouping time up: told once, after the notices, before the reminders ----------------------------


def test_the_grouping_time_up_tells_the_customer_once_with_no_lock_held_and_the_reminder_last(world, meta, clock):
    _online(world, world.jia)
    first, first_ref = _conversation(world, **_customer_round(T0 - 2 * MINUTE, grouping_due_at=T0))
    second, second_ref = _conversation(world, **_customer_round(T0 - MINUTE, grouping_due_at=T0 + MINUTE))

    _round(clock, T0)

    assert meta.told == [(first_ref, telling.ASSIGNED)]
    assert (_row(world, first)["assignee_id"], _row(world, first)["grouping_due_at"]) == (world.jia, None)
    assert _row(world, second)["grouping_due_at"] == T0 + MINUTE
    # A second round at the same moment finds nothing to do, and tells no one again.
    _round(clock, T0)
    assert meta.told == [(first_ref, telling.ASSIGNED)]

    # 甲 away: the next one waits in the queue.
    _execute(world.url, "UPDATE workbench_account SET presence = 'away' WHERE id = %s", (world.jia,))
    _round(clock, T0 + MINUTE)

    assert meta.told == [(first_ref, telling.ASSIGNED), (second_ref, telling.QUEUED)]
    after = _row(world, second)
    assert (after["group_id"], after["queued_at"], after["assignee_id"]) == (world.sales, T0 + MINUTE, None)
    # The page notice was written before the customer was told, and the WhatsApp sent after.
    assert meta.at_telling[1] == {"notices": [(world.ding, "queue_waiting", second)], "sent": 0}
    assert meta.reminded == [(DING_NUMBER, "acuven_queue", "Sales")]
    assert meta.problems == []
    _all_meet_5_8(world)


# -- example 4: no one online -----------------------------------------------------------------------------


def _after_sales_queued(world: World) -> int:
    """Judged after-sales at T0 with 丙 away: in the after-sales queue (the judging is W-08's and W-11's)."""
    conversation, _ = _conversation(world, **_customer_round(T0, group_id=world.after_sales, queued_at=T0))
    return conversation


def test_example_4_bing_online_three_hours_later_is_given_it_by_the_loop_with_no_one_asking(world, meta, clock):
    conversation = _after_sales_queued(world)

    _round(clock, T0 + timedelta(hours=1))
    assert _row(world, conversation)["queued_at"] == T0

    # 丙 comes online: nothing else happens, the loop's next round gives it to him.
    later = T0 + timedelta(hours=3)
    _execute(
        world.url,
        "UPDATE workbench_account SET presence = 'online', last_seen_at = %s, idle_due_at = %s WHERE id = %s",
        (later - timedelta(seconds=5), later + timedelta(minutes=30), world.bing),
    )
    _round(clock, later)

    after = _row(world, conversation)
    assert (after["assignee_id"], after["queued_at"], after["reply_due_at"]) == (
        world.bing, None, later + REPLY_TIMEOUT,
    )
    assert _kinds(world, conversation) == [("assigned", "round_robin")]
    # The AI stops answering: it is assigned. The customer was told at the start, not by the loop.
    assert meta.told == [] and meta.sent == []
    _all_meet_5_8(world)


def test_example_4_no_one_for_24_hours_ends_the_round_and_tells_no_one(world, meta, clock):
    """R-9.27, P-30: out of the queue, the round over, the AI answers; its `expires_at` falls at the same moment."""
    conversation = _after_sales_queued(world)

    _round(clock, T0 + DAY - timedelta(seconds=1))
    assert _row(world, conversation)["queued_at"] == T0

    _round(clock, T0 + DAY)

    after = _row(world, conversation)
    assert (after["state"], after["round_origin"], after["queued_at"], after["group_id"]) == ("ai", None, None, None)
    assert _kinds(world, conversation) == [("round_ended", "queue_expired")]
    assert meta.told == [] and meta.sent == [] and _notices(world) == []
    _all_meet_5_8(world)


# -- example 5: taken back twice ---------------------------------------------------------------------------


def test_example_5_taken_back_from_jia_then_from_yi_and_back_in_the_queue(world, meta, clock):
    _online(world, world.jia, world.yi)
    conversation, ref = _conversation(world, **_customer_round(T0 - 2 * MINUTE, grouping_due_at=T0))

    _round(clock, T0)
    assert _row(world, conversation)["assignee_id"] == world.jia
    assert meta.told == [(ref, telling.ASSIGNED)]

    # 5 minutes and 甲 has not replied: taken back, 甲 away, 乙 given it; 丁 and 甲 told.
    _round(clock, T0 + REPLY_TIMEOUT)
    after = _row(world, conversation)
    assert (after["assignee_id"], after["reply_due_at"]) == (world.yi, T0 + 2 * REPLY_TIMEOUT)
    assert (_presence(world, world.jia), _presence(world, world.yi)) == ("away", "online")
    assert _notices(world) == [
        (world.ding, "reply_timeout", conversation),
        (world.jia, "reclaimed_from_you", conversation),
    ]
    assert meta.reminded == [(DING_NUMBER, "acuven_timeout", "Sales")]

    # 乙 has not either: taken back, 乙 away, no one left, back in the sales queue; the AI answers again.
    _round(clock, T0 + 2 * REPLY_TIMEOUT)
    after = _row(world, conversation)
    assert (after["assignee_id"], after["group_id"], after["queued_at"]) == (None, world.sales, T0 + 2 * REPLY_TIMEOUT)
    assert _presence(world, world.yi) == "away"
    assert _notices(world)[2:] == [
        (world.ding, "reply_timeout", conversation),
        (world.yi, "reclaimed_from_you", conversation),
        (world.ding, "queue_waiting", conversation),
    ]
    # Five minutes since the first: the timeout's WhatsApp goes; the queue's is held back (D-15).
    assert meta.reminded == [(DING_NUMBER, "acuven_timeout", "Sales")] * 2

    # Back online, neither is given it again this round.
    _online(world, world.jia, world.yi)
    _round(clock, T0 + 2 * REPLY_TIMEOUT + MINUTE)
    assert _row(world, conversation)["queued_at"] == T0 + 2 * REPLY_TIMEOUT
    assert [kind for kind, _ in _kinds(world, conversation)].count("reclaimed") == 2
    # The customer was told once, when the group was set; never of the taking back.
    assert meta.told == [(ref, telling.ASSIGNED)]
    assert meta.problems == []
    _all_meet_5_8(world)


# -- example 9: a supervisor's assignment times out too -----------------------------------------------------


def test_example_9_assigned_by_ding_to_jia_and_not_replied_goes_back_to_yi(world, meta, clock, engine):
    _online(world, world.jia, world.yi)
    since = T0 - timedelta(hours=1)
    conversation, _ = _conversation(
        world,
        **_customer_round(
            since,
            state="human",
            last_human_at=T0 - 30 * MINUTE,
            expires_at=T0 - 30 * MINUTE + DAY,
            group_id=world.sales,
            assignee_id=world.yi,
            assigned_at=since,
            round_last_replier_id=world.yi,
        ),
    )
    assigned = operations.assign(
        engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.ding, target_id=world.jia, now=T0
    )
    assert assigned.done

    _round(clock, T0 + REPLY_TIMEOUT)

    after = _row(world, conversation)
    assert (after["assignee_id"], after["reply_due_at"]) == (world.yi, T0 + 2 * REPLY_TIMEOUT)
    assert (_presence(world, world.jia), _presence(world, world.yi)) == ("away", "online")
    assert _notices(world) == [
        (world.ding, "reply_timeout", conversation),
        (world.jia, "reclaimed_from_you", conversation),
    ]
    assert meta.reminded == [(DING_NUMBER, "acuven_timeout", "Sales")]
    assert meta.told == []
    _all_meet_5_8(world)


# -- example 11: taken over and not replied ------------------------------------------------------------------


def test_example_11_a_takeover_not_replied_to_ends_and_goes_to_no_one(world, meta, clock, engine):
    _online(world, world.jia, world.yi)
    conversation, _ = _conversation(world)
    claimed = operations.claim(engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, now=T0)
    assert claimed.done and _row(world, conversation)["round_origin"] == "staff"

    _round(clock, T0 + REPLY_TIMEOUT)

    after = _row(world, conversation)
    assert (after["state"], after["assignee_id"], after["queued_at"], after["round_origin"]) == ("ai", None, None, None)
    assert _kinds(world, conversation)[-2:] == [("reclaimed", "reply_timeout"), ("round_ended", "reply_timeout")]
    assert (_presence(world, world.jia), _presence(world, world.yi)) == ("away", "online")
    assert _notices(world) == [
        (world.ding, "reply_timeout", conversation),
        (world.jia, "reclaimed_from_you", conversation),
    ]
    assert meta.reminded == [(DING_NUMBER, "acuven_timeout", "Sales")]
    assert meta.told == []
    _all_meet_5_8(world)


# -- the idle expiry, and the rounds the assignment has no part in ---------------------------------------------


def test_replied_yesterday_and_queued_today_is_not_ended_while_the_rest_lapse_as_before(world, meta, clock):
    """7.3: yesterday's reply does not end today's queue; the quiet channel and the round from before the switch do."""
    yesterday = T0 - timedelta(hours=20)
    queued, _ = _conversation(
        world,
        **_customer_round(
            yesterday - timedelta(hours=1),
            state="human",
            last_human_at=yesterday,
            expires_at=yesterday + DAY,
            group_id=world.after_sales,
            queued_at=T0,
        ),
    )
    held = {"state": "human", "via": "workbench", "since": T0 - DAY, "last_human_at": T0 - DAY, "expires_at": T0,
            "round_no": 1, "updated_at": T0 - DAY}
    quiet, _ = _conversation(world, channel=world.quiet, **held)
    before_the_switch, _ = _conversation(world, **held)
    untouched = _row(world, queued)

    _round(clock, yesterday + DAY + MINUTE)

    assert _row(world, queued) == untouched
    for ended in (quiet, before_the_switch):
        row = _row(world, ended)
        assert (row["state"], row["round_no"], row["expires_at"]) == ("ai", 1, None)
    # Given back as they always were: no record of the assignment's.
    assert _rows(world.url, "SELECT id FROM assignment_event") == []
    assert meta.told == [] and meta.sent == []
    _all_meet_5_8(world)


def test_rounds_left_by_switching_assignment_off_go_back_to_the_ai_after_24_hours(world, meta, clock, engine):
    """6.3 渠道关掉分配: a round the assignment had a part in, left with no `round_origin`, ended by the old expiry."""
    _online(world, world.jia)
    assigned, _ = _conversation(
        world,
        **_customer_round(
            T0 - timedelta(hours=1),
            state="human",
            last_human_at=T0 - 30 * MINUTE,
            expires_at=T0 - 30 * MINUTE + DAY,
            group_id=world.sales,
            assignee_id=world.jia,
            assigned_at=T0 - timedelta(hours=1),
            round_last_replier_id=world.jia,
        ),
    )
    queued, _ = _conversation(world, **_customer_round(T0 - MINUTE, group_id=world.sales, queued_at=T0 - MINUTE))
    claimed, _ = _conversation(world)
    taken = operations.claim(
        engine, tenant_id=world.tenant, conversation_id=claimed, actor_id=world.jia, now=T0 - MINUTE
    )
    assert taken.done and _row(world, claimed)["round_origin"] == "staff"

    switched = operations.transaction(
        engine, lambda connection: bulk.switch_off(connection, tenant_id=world.tenant, channel_id=world.channel, now=T0)
    )
    assert switched.changed and set(switched.unassigned) == {assigned, queued, claimed}
    left = (assigned, queued, claimed)
    for conversation in left:
        row = _row(world, conversation)
        assert (row["round_origin"], row["assignee_id"], row["queued_at"], row["expires_at"]) == (
            None, None, None, T0 + DAY,
        )

    _round(clock, T0 + DAY - timedelta(seconds=1))
    assert all(_row(world, conversation)["state"] != "ai" for conversation in left)

    _round(clock, T0 + DAY)

    for conversation in left:
        row = _row(world, conversation)
        assert (row["state"], row["round_origin"], row["expires_at"]) == ("ai", None, None)
        # Ended as a channel that does not assign ends it: no record of the assignment's after the switch.
        assert _kinds(world, conversation)[-1] == ("unassigned", "switch_off")
    assert meta.told == [] and meta.sent == []
    _all_meet_5_8(world)


# -- the daily cleanup, the round's third part (CHAT-TASK-088) -----------------------------------------------------

DAWN = datetime(2026, 12, 18, 4, 0, 0)


def _logins(world: World) -> list[int]:
    return [row["id"] for row in _rows(world.url, "SELECT id FROM workbench_login_attempt ORDER BY id")]


def _done_on(world: World):
    [row] = _rows(world.url, "SELECT daily_cleanup_on FROM chatbot_instance")
    return row["daily_cleanup_on"]


def test_the_daily_cleanup_comes_after_the_workbench_part_with_the_rounds_moment(world, meta, clock, monkeypatch):
    _online(world, world.jia)
    conversation, _ = _conversation(world, **_customer_round(T0 - 2 * MINUTE, grouping_due_at=T0))
    seen = []

    def run_daily(*, now):
        seen.append((now, _row(world, conversation)["assignee_id"]))

    monkeypatch.setattr(handover.retention, "run_daily", run_daily)
    _round(clock, T0)

    # Given the round's moment, once the workbench's part had set the group and chosen 甲.
    assert seen == [(T0, world.jia)]


def test_the_round_cleans_once_a_day_from_four(world, meta, clock, cleanups, real_cleanup):
    old = _insert(world.url, "workbench_login_attempt", login_attempt_row(occurred_at=DAWN - timedelta(days=91)))

    _round(clock, DAWN - MINUTE)
    assert _logins(world) == [old] and _done_on(world) is None

    _round(clock, DAWN)
    assert _logins(world) == [] and _done_on(world) == DAWN.date()

    # Later the same day: not again.
    again = _insert(world.url, "workbench_login_attempt", login_attempt_row(occurred_at=DAWN - timedelta(days=91)))
    _round(clock, DAWN + timedelta(hours=1))
    assert _logins(world) == [again]

    # The next day from four: again.
    _round(clock, DAWN + DAY - MINUTE)
    assert _logins(world) == [again]
    _round(clock, DAWN + DAY)
    assert _logins(world) == [] and _done_on(world) == (DAWN + DAY).date()
    assert cleanups == []
    assert meta.told == [] and meta.sent == []


# -- two loops at once -------------------------------------------------------------------------------------------


def test_two_loops_at_once_do_each_row_once_and_tell_and_remind_once(world, engine, monkeypatch):
    meta = Meta(world, free=False)
    monkeypatch.setattr(resolve, "find_channel", lambda number: SENDING_CHANNEL if number == PHONE_NUMBER_ID else None)
    _online(world, world.jia, world.yi)
    wu = _insert(
        world.url,
        "workbench_account",
        account_row(world.tenant, "wu_staff", platform_staff=1, expires_at=T0, created_at=CREATED),
    )
    _insert(world.url, "agent_group_member", member_row(world.sales, wu))
    grouped, grouped_ref = _conversation(world, **_customer_round(T0 - 2 * MINUTE, grouping_due_at=T0))
    overdue, _ = _conversation(
        world,
        **_customer_round(
            T0 - timedelta(hours=1), group_id=world.sales, assignee_id=world.yi, assigned_at=T0 - REPLY_TIMEOUT,
            reply_due_at=T0,
        ),
    )
    day_queued, _ = _conversation(world, **_customer_round(T0 - DAY, group_id=world.sales, queued_at=T0 - DAY))
    lapsed, _ = _conversation(
        world,
        **_customer_round(
            T0 - DAY, state="human", last_human_at=T0 - DAY, expires_at=T0, group_id=world.sales,
            assignee_id=world.jia, assigned_at=T0 - DAY, round_last_replier_id=world.jia,
        ),
    )
    expiring, _ = _conversation(
        world,
        **_customer_round(
            T0 - timedelta(hours=1), group_id=world.sales, assignee_id=wu, assigned_at=T0 - MINUTE,
            reply_due_at=T0 + REPLY_TIMEOUT,
        ),
    )
    barrier = threading.Barrier(2)
    passes, errors = [], []

    def run():
        try:
            barrier.wait(timeout=10)
            passes.append(loop.run_round(engine, now=T0, tell=meta.tell, send=meta.send))
        except Exception as error:  # reported below
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    assert errors == [] and not any(thread.is_alive() for thread in threads)
    assert all(done.failed == [] for done in passes)
    # The customer told once, by the one loop that set the group.
    assert meta.told == [(grouped_ref, telling.ASSIGNED)]
    assert sum(len(done.told) for done in passes) == 1
    # Each row done once.
    assert [kind for kind, _ in _kinds(world, grouped)].count("group_set") == 1
    assert [kind for kind, _ in _kinds(world, overdue)].count("reclaimed") == 1
    assert _kinds(world, day_queued) == [("round_ended", "queue_expired")]
    assert _kinds(world, lapsed) == [("round_ended", "idle_expired")]
    assert [kind for kind, _ in _kinds(world, expiring)].count("reclaimed") == 1
    # 乙 away and 吴 disabled; all three in 甲's hands.
    for conversation in (grouped, overdue, expiring):
        assert _row(world, conversation)["assignee_id"] == world.jia
    # The notices and the reminder once.
    assert _notices(world) == [
        (world.ding, "reply_timeout", overdue),
        (world.yi, "reclaimed_from_you", overdue),
    ]
    assert meta.reminded == [(DING_NUMBER, "acuven_timeout", "Sales")]
    _all_meet_5_8(world)
