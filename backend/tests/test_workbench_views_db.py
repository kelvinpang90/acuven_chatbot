"""What the workbench reads of its conversations, against a database (CHAT-TASK-076).

DESIGN_WORKBENCH.md 0.5 sections 5.8 to 5.12 and 8, D-9, D-23, D-24 and D-29 to
D-31, and R-1.3 as section 13 narrows it. Every test here is marked
`integration` and starts from an empty database migrated to head, read through
the app's runtime engine, with the tenants written straight in:

- the first tenant, whose default handover is the workbench: channel `main`
  (no handover of its own, so the tenant's; assigns), `second` (the
  workbench, its own; does not assign), `phone` (the phone app, its own) and
  `stopped` (the tenant's handover, disabled); the groups Sales, After-sales,
  Empty (no one in it) and Old (deleted); 甲 (`jia`) and 乙 (`yi`) in Sales,
  丁 (`ding`) a supervisor, and `gone`, disabled; a deleted category;
- a CRM tenant, whose default handover is the phone app: one channel that
  takes it, one handed over to the workbench of its own;
- another tenant, on the workbench, standing for everything of someone else.

Every row goes through the database's constraints (5.8). Numbers and texts are
plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import views
from tests.test_migrations import (
    account_row,
    at_head,
    bot_row,
    category_row,
    channel_row,
    conversation_row,
    event_row,
    group_row,
    insert,
    member_row,
    meta_app_row,
    outbound_row,
    raw,
    settings_row,
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
CREATED = datetime(2026, 12, 1, 9, 0, 0)
AUDIT_ID = "7b0c8a52-6f7e-4c43-9d2e-0a8f4f1b2c3d"
BOT_ID = "retail"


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


def _everything(url) -> dict:
    """Every row of every table, for telling that nothing was written."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SHOW TABLES")
            tables = sorted(row[0] for row in cursor.fetchall())
            found = {}
            for table in tables:
                cursor.execute(f"SELECT * FROM `{table}`")
                found[table] = sorted((repr(row) for row in cursor.fetchall()))
            return found
    finally:
        conn.close()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    main: int
    second: int
    phone: int
    stopped: int
    sales: int
    after_sales: int
    empty_group: int
    old_group: int
    jia: int
    yi: int
    ding: int
    gone: int
    category: int
    crm_tenant: int
    crm_phone: int
    crm_workbench: int
    crm_account: int
    other_tenant: int
    other_channel: int
    other_group: int
    other_account: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    main = _insert(url, "channel", channel_row(tenant, app, "111", display_number="60111000111", assignment_enabled=1))
    second = _insert(url, "channel", channel_row(tenant, app, "222", display_number="60111000222", handover="workbench"))
    phone = _insert(url, "channel", channel_row(tenant, app, "333", display_number="60111000333", handover="phone_app"))
    stopped = _insert(url, "channel", channel_row(tenant, app, "444", display_number="60111000444", status="disabled"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    empty_group = _insert(url, "agent_group", group_row(tenant, "Empty"))
    old_group = _insert(url, "agent_group", group_row(tenant, "Old", deleted_at=CREATED))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi", created_at=CREATED))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor", created_at=CREATED))
    gone = _insert(url, "workbench_account", account_row(tenant, "gone", created_at=CREATED, disabled_at=CREATED))
    for group, account in ((sales, jia), (sales, yi), (after_sales, gone)):
        _insert(url, "agent_group_member", member_row(group, account))
    category = _insert(url, "conversation_category", category_row(tenant, sales, "Orders", deleted_at=CREATED))

    crm_tenant = _insert(url, "tenant", tenant_row("crm-example", default_handover="phone_app"))
    crm_phone = _insert(url, "channel", channel_row(crm_tenant, app, "555", display_number="60111000555"))
    crm_workbench = _insert(
        url, "channel", channel_row(crm_tenant, app, "666", display_number="60111000666", handover="workbench")
    )
    crm_account = _insert(url, "workbench_account", account_row(crm_tenant, "jia"))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "777", assignment_enabled=1))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    other_account = _insert(url, "workbench_account", account_row(other_tenant, "jia", role="supervisor"))
    return World(
        url, tenant, main, second, phone, stopped, sales, after_sales, empty_group, old_group,
        jia, yi, ding, gone, category, crm_tenant, crm_phone, crm_workbench, crm_account,
        other_tenant, other_channel, other_group, other_account,
    )


def _viewer(world: World, account: int, role: str = "agent", tenant: int | None = None) -> views.Viewer:
    return views.Viewer(world.tenant if tenant is None else tenant, account, role)


_refs = iter(range(60300760001, 60399999999))


def _ref() -> str:
    return str(next(_refs))


def _row(world: World, *, tenant=None, channel=None, ref=None, **values) -> dict:
    tenant = world.tenant if tenant is None else tenant
    channel = world.main if channel is None else channel
    return conversation_row(tenant, channel, _ref() if ref is None else ref, **values)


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


def _queued_row(world: World, group: int, since=MORNING, **overrides) -> dict:
    return _row(world, **_customer_round(since, group_id=group, queued_at=since, **overrides))


def _held_row(world: World, account: int, since=MORNING, **overrides) -> dict:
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
    return _row(world, **{**row, **overrides})


def _handed_row(world: World, *, channel=None, since=MORNING, expires_at=None, **overrides) -> dict:
    """A round with no assignment: on a channel that does not assign, or begun before it did (D-23)."""
    row = {
        "state": "human",
        "via": "workbench",
        "since": since,
        "last_human_at": since,
        "expires_at": NOW_MS + timedelta(hours=1) if expires_at is None else expires_at,
        "round_no": 1,
        "updated_at": since,
    }
    return _row(world, channel=world.second if channel is None else channel, **{**row, **overrides})


def _new(world: World, row: dict) -> int:
    return _insert(world.url, "customer_conversation", row)


def _ids(listed: views.ConversationList) -> list[int]:
    return [summary.id for summary in listed.conversations]


def _all_pages(viewer: views.Viewer, **kwargs) -> list[list[int]]:
    pages = []
    page = None
    while True:
        listed = views.conversations(viewer, now=NOW, page=page, **kwargs)
        pages.append(_ids(listed))
        page = listed.next_page
        if page is None:
            return pages


def _message_row(world: World, ref: str, *, channel=None, kind="whatsapp", role="user", content="Hello",
                 source="text", at=MORNING, account=None, tenant=None) -> dict:
    return {
        "conversation_id": AUDIT_ID,
        "key_id": ref,
        "channel": kind,
        "bot_id": BOT_ID,
        "role": role,
        "content": content,
        "source": source,
        "created_at": at,
        "tenant_id": world.tenant if tenant is None else tenant,
        "channel_id": world.main if channel is None else channel,
        "customer_ref": ref,
        "agent_account_id": account,
    }


# -- who sees what ---------------------------------------------------------------------


def test_only_the_tenants_workbench_channels_are_seen_in_all_three(world):
    jia = _viewer(world, world.jia)
    main = _conversation(world)
    second = _conversation(world, channel=world.second)
    stopped = _conversation(world, channel=world.stopped)
    phone = _conversation(world, channel=world.phone)
    others = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    crm_phone = _conversation(world, tenant=world.crm_tenant, channel=world.crm_phone)
    crm_workbench = _conversation(world, tenant=world.crm_tenant, channel=world.crm_workbench)

    assert sorted(_ids(views.conversations(jia, now=NOW))) == sorted([main, second, stopped])
    for seen in (main, second, stopped):
        detail = views.conversation(jia, seen, now=NOW)
        assert detail is not None and detail.summary.id == seen
        assert views.templates(jia, seen, now=NOW) == ()
    for hidden in (phone, others, crm_phone, crm_workbench, 999_999):
        assert views.conversation(jia, hidden, now=NOW) is None
        assert views.templates(jia, hidden, now=NOW) is None
    for channel in (world.phone, world.other_channel, world.crm_workbench):
        assert views.conversations(jia, now=NOW, channel_id=channel).conversations == ()

    # The CRM tenant's default is the phone app: only the channel handed over of its own is seen.
    crm = _viewer(world, world.crm_account, tenant=world.crm_tenant)
    assert _ids(views.conversations(crm, now=NOW)) == [crm_workbench]
    assert views.conversation(crm, crm_phone, now=NOW) is None
    assert views.templates(crm, crm_phone, now=NOW) is None
    assert views.conversation(crm, crm_workbench, now=NOW).summary.id == crm_workbench
    assert views.conversation(crm, main, now=NOW) is None
    assert [channel.id for channel in views.conversations(crm, now=NOW).channels] == [world.crm_workbench]

    # Another tenant's viewer sees nothing of this one, given its ids or not.
    other = _viewer(world, world.other_account, "supervisor", tenant=world.other_tenant)
    assert _ids(views.conversations(other, now=NOW)) == [others]
    assert views.conversation(other, main, now=NOW) is None
    assert views.templates(other, main, now=NOW) is None


def test_a_web_chat_channel_is_in_neither_the_channel_filter_nor_the_list(world):
    """DESIGN_WEB_CHAT.md section 13, rule 2: not WhatsApp's, and handed over only to the WhatsApp link.

    In the first tenant, whose default handover is the workbench, with a
    conversation on it all the same, as a supervisor sees them.
    """
    bot = _insert(world.url, "bot", bot_row(world.tenant))
    web = _insert(world.url, "channel", {
        "tenant_id": world.tenant,
        "kind": "webchat",
        "site_key": "ws_" + "0" * 24,
        "allowed_origins": json.dumps(["https://www.example.com"]),
        "contact_number": "60111000999",
        "privacy_url": "https://www.example.com/privacy",
        "site_daily_limit": 1000,
        "handover": "whatsapp_link",
        "bot_selection": "single",
        "bot_id": bot,
        "created_at": CREATED,
        "updated_at": CREATED,
    })
    main = _conversation(world)
    on_web = _conversation(world, channel=web)
    ding = _viewer(world, world.ding, "supervisor")

    listed = views.conversations(ding, now=NOW)
    assert [channel.id for channel in listed.channels] == [world.main, world.second, world.stopped]
    assert _ids(listed) == [main]
    for show in views.FILTERS:
        assert on_web not in _ids(views.conversations(ding, now=NOW, show=show))
    assert views.conversations(ding, now=NOW, channel_id=web).conversations == ()
    assert views.conversation(ding, on_web, now=NOW) is None


def test_one_conversations_summary_is_seen_as_the_list_sees_it(world):
    """CHAT-TASK-081's `one`: the same condition, and not seen and not there answered alike."""
    jia = _viewer(world, world.jia)
    held = _new(world, _held_row(world, world.jia, last_message_at=MORNING))
    stopped = _conversation(world, channel=world.stopped)
    phone = _conversation(world, channel=world.phone)
    others = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    crm_phone = _conversation(world, tenant=world.crm_tenant, channel=world.crm_phone)

    [listed] = views.conversations(jia, now=NOW, show=views.MINE).conversations
    assert views.one(jia, held, now=NOW) == listed
    assert views.one(jia, stopped, now=NOW).id == stopped
    for hidden in (phone, others, crm_phone, 999_999):
        assert views.one(jia, hidden, now=NOW) is None
    assert views.one(_viewer(world, world.other_account, "supervisor", tenant=world.other_tenant), held, now=NOW) is None
    with pytest.raises(TypeError):
        views.one(jia, str(held), now=NOW)


def test_two_workbench_channels_of_a_tenant_are_in_one_list(world):
    """R-1.3 as narrowed: the tenant's conversations on two workbench channels, found in one place."""
    first = _conversation(world, last_message_at=MORNING)
    second = _conversation(world, channel=world.second, last_message_at=MORNING + timedelta(minutes=1))
    listed = views.conversations(_viewer(world, world.ding, "supervisor"), now=NOW)
    assert _ids(listed) == [second, first]
    assert {summary.channel_id for summary in listed.conversations} == {world.main, world.second}


def test_the_list_carries_the_moment_read_and_what_it_can_be_filtered_by(world):
    listed = views.conversations(_viewer(world, world.jia), now=NOW)
    assert listed.read_at == NOW_MS
    assert listed.conversations == ()
    assert listed.next_page is None
    assert listed.channels == (
        views.ChannelChoice(world.main, "60111000111", True),
        views.ChannelChoice(world.second, "60111000222", False),
        views.ChannelChoice(world.stopped, "60111000444", False),
    )
    # Not deleted, the one no one is in included, the tenant's only; by name.
    assert listed.groups == (
        views.Named(world.after_sales, "After-sales"),
        views.Named(world.empty_group, "Empty"),
        views.Named(world.sales, "Sales"),
    )


# -- the filters ------------------------------------------------------------------------


def test_the_five_filters_and_the_group_and_channel(world):
    jia, yi = _viewer(world, world.jia), _viewer(world, world.yi)
    ai = _conversation(world)
    jias = _new(world, _held_row(world, world.jia))
    yis = _new(world, _held_row(world, world.yi))
    queued_sales = _new(world, _queued_row(world, world.sales))
    queued_after = _new(world, _queued_row(world, world.after_sales))
    waiting = _new(world, _row(world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1))))
    handed = _new(world, _handed_row(world))
    _conversation(world, tenant=world.other_tenant, channel=world.other_channel, **_customer_round(
        group_id=world.other_group, queued_at=MORNING))

    def ids(viewer=jia, **kwargs):
        return set(_ids(views.conversations(viewer, now=NOW, **kwargs)))

    assert ids(show=views.MINE) == {jias}
    assert ids(yi, show=views.MINE) == {yis}
    assert ids(_viewer(world, world.ding, "supervisor"), show=views.MINE) == set()
    assert ids(show=views.QUEUE) == {queued_sales, queued_after}
    assert ids(show=views.QUEUE, group_id=world.sales) == {queued_sales}
    assert ids(show=views.QUEUE, group_id=world.after_sales) == {queued_after}
    for nothing in (world.empty_group, world.other_group, 999_999):
        assert ids(show=views.QUEUE, group_id=nothing) == set()
    assert ids(show=views.REQUESTED) == {queued_sales, queued_after, waiting}
    assert ids(show=views.HUMAN) == {jias, yis, handed}
    assert ids(show=views.ALL) == {ai, jias, yis, queued_sales, queued_after, waiting, handed}
    assert ids() == ids(show=views.ALL)

    assert ids(channel_id=world.second) == {handed}
    assert ids(show=views.HUMAN, channel_id=world.second) == {handed}
    assert ids(show=views.HUMAN, channel_id=world.main) == {jias, yis}
    assert ids(show=views.QUEUE, channel_id=world.second) == set()
    assert ids(show=views.QUEUE, group_id=world.sales, channel_id=world.main) == {queued_sales}
    for nothing in (world.other_channel, world.phone, 999_999):
        assert ids(channel_id=nothing) == set()


# -- the order and the pages ----------------------------------------------------------------


def test_the_queue_runs_from_the_earliest_round_then_by_id_over_pages(world):
    earlier = MORNING - timedelta(minutes=1)
    rows = [
        _queued_row(world, world.sales, since=MORNING if index % 2 else earlier)
        for index in range(views.PAGE_SIZE + 3)
    ]
    ids = _insert_all(world.url, "customer_conversation", rows)
    expected = [id_ for _, id_ in sorted((row["since"], id_) for row, id_ in zip(rows, ids))]

    pages = _all_pages(_viewer(world, world.jia), show=views.QUEUE)
    assert [len(page) for page in pages] == [views.PAGE_SIZE, 3]
    assert [id_ for page in pages for id_ in page] == expected
    # The page ends in the middle of conversations begun at the same moment.
    assert rows[ids.index(expected[views.PAGE_SIZE - 1])]["since"] == rows[ids.index(expected[views.PAGE_SIZE])]["since"]


def test_the_rest_run_from_the_latest_message_then_by_id_from_the_largest_over_pages(world):
    latest = MORNING + timedelta(hours=1)
    rows = []
    for index in range(views.PAGE_SIZE + 3):
        if index % 3 == 0:
            rows.append(_row(world, last_message_at=latest, updated_at=latest + timedelta(minutes=5)))
        elif index % 3 == 1:
            # No message yet: the moment it was updated stands in, the same as the latest message.
            rows.append(_row(world, last_message_at=None, updated_at=latest))
        else:
            rows.append(_row(world, last_message_at=MORNING, updated_at=latest + timedelta(minutes=5)))
    ids = _insert_all(world.url, "customer_conversation", rows)
    keys = {id_: row["last_message_at"] or row["updated_at"] for row, id_ in zip(rows, ids)}
    expected = sorted(ids, key=lambda id_: (keys[id_], id_), reverse=True)

    pages = _all_pages(_viewer(world, world.jia))
    assert [len(page) for page in pages] == [views.PAGE_SIZE, 3]
    assert [id_ for page in pages for id_ in page] == expected
    assert keys[expected[views.PAGE_SIZE - 1]] == keys[expected[views.PAGE_SIZE]]


def test_without_a_latest_message_the_moment_updated_stands_in(world):
    at_noon = _conversation(world, last_message_at=None, updated_at=datetime(2026, 12, 15, 12, 0))
    wrote_at_eleven = _conversation(
        world, last_message_at=datetime(2026, 12, 15, 11, 0), updated_at=datetime(2026, 12, 15, 12, 30)
    )
    wrote_at_one = _conversation(
        world, last_message_at=datetime(2026, 12, 15, 13, 0), updated_at=datetime(2026, 12, 15, 13, 0)
    )
    assert _ids(views.conversations(_viewer(world, world.jia), now=NOW)) == [wrote_at_one, at_noon, wrote_at_eleven]


def test_a_marker_of_another_filter_or_a_broken_one_is_a_value_error(world):
    _insert_all(world.url, "customer_conversation", [_row(world) for _ in range(views.PAGE_SIZE + 1)])
    jia = _viewer(world, world.jia)
    marker = views.conversations(jia, now=NOW).next_page
    assert marker is not None
    assert len(views.conversations(jia, now=NOW, page=marker).conversations) == 1
    with pytest.raises(ValueError, match="page marker"):
        views.conversations(jia, now=NOW, show=views.QUEUE, page=marker)
    with pytest.raises(ValueError, match="page marker"):
        views.conversations(jia, now=NOW, page=marker[:-3])
    with pytest.raises(ValueError, match="page marker"):
        views.conversations(jia, now=NOW, page="written by hand")


# -- the summary ---------------------------------------------------------------------------


def test_the_summary_says_who_has_it_its_group_and_its_times(world):
    held = _new(
        world,
        _held_row(world, world.jia, reply_due_at=NOW_MS + timedelta(minutes=5), last_message_at=MORNING,
                  hold=0, updated_at=MORNING + timedelta(minutes=1)),
    )
    [summary] = views.conversations(_viewer(world, world.yi), now=NOW, show=views.HUMAN).conversations
    assert summary.id == held
    assert summary.channel_id == world.main
    assert summary.state == "human"
    assert summary.via == "customer"
    assert summary.since == MORNING
    assert summary.hold is False
    assert summary.last_message_at == MORNING
    assert summary.updated_at == MORNING + timedelta(minutes=1)
    assert summary.assignee == views.Named(world.jia, "jia")
    assert summary.assigned_at == MORNING
    assert summary.group == views.Named(world.sales, "Sales")
    assert summary.waiting_for_group is False
    assert summary.queued_at is None
    assert summary.reply_due_at == NOW_MS + timedelta(minutes=5)
    assert summary.phone_touched is False
    assert summary.assigning is True
    assert views.conversation(_viewer(world, world.yi), held, now=NOW).summary == summary

    waiting = _new(world, _row(world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1))))
    detail = views.conversation(_viewer(world, world.jia), waiting, now=NOW)
    assert detail.summary.waiting_for_group is True
    assert detail.summary.assignee is None and detail.summary.group is None

    touched = _new(world, _row(world, **_customer_round(state="human", phone_touched=1, hold=1, via="phone_app")))
    summary = views.conversation(_viewer(world, world.jia), touched, now=NOW).summary
    assert summary.phone_touched is True and summary.hold is True


def test_whether_it_is_handled_as_assigned(world):
    """D-23: the channel assigns and the round is not one from before it did, as the operations test it."""
    jia = _viewer(world, world.jia)
    cases = {
        # A channel that assigns: with the AI, and in a round the customer asked for.
        _conversation(world): True,
        _new(world, _queued_row(world, world.sales)): True,
        # A channel that does not.
        _new(world, _handed_row(world)): False,
        _conversation(world, channel=world.second): False,
        # A round going on that began before the switch was turned on.
        _new(world, _handed_row(world, channel=world.main)): False,
        # One that has lapsed is no longer going on (operations.unassigned_round).
        _new(world, _handed_row(world, channel=world.main, expires_at=NOW_MS - timedelta(seconds=1))): True,
    }
    listed = {summary.id: summary.assigning for summary in views.conversations(jia, now=NOW).conversations}
    assert listed == cases
    for conversation_id, assigning in cases.items():
        assert views.conversation(jia, conversation_id, now=NOW).summary.assigning is assigning


# -- one conversation ----------------------------------------------------------------------


def test_the_messages_page_back_by_id_and_the_web_demo_stays_out(world):
    ref = _ref()
    conversation_id = _conversation(world, ref=ref)
    rows = []
    for index in range(views.MESSAGE_PAGE_SIZE + 5):
        at = MORNING + timedelta(seconds=index)
        rows.append(_message_row(world, ref, content=f"customer line {index}", at=at))
        if index % 20 == 0:
            # The web demo, filed under the same number on the same channel; another customer; another channel.
            rows.append(_message_row(world, ref, kind="web", content="web demo line", at=at))
            rows.append(_message_row(world, _ref(), content="someone else", at=at))
            rows.append(_message_row(world, ref, channel=world.second, content="other channel", at=at))
    rows.append(
        _message_row(world, ref, role="assistant", source="workbench", content="Your order ships tomorrow.",
                     at=MORNING + timedelta(minutes=5), account=world.jia)
    )
    ids = _insert_all(world.url, "chat_messages", rows)
    mine = [id_ for row, id_ in zip(rows, ids)
            if row["channel"] == "whatsapp" and row["customer_ref"] == ref and row["channel_id"] == world.main]
    assert len(mine) == views.MESSAGE_PAGE_SIZE + 6

    jia = _viewer(world, world.jia)
    first = views.conversation(jia, conversation_id, now=NOW)
    assert first.first_page is True
    assert [message.id for message in first.messages] == mine[-views.MESSAGE_PAGE_SIZE:]
    assert first.has_older is True
    reply = first.messages[-1]
    assert (reply.role, reply.source, reply.body, reply.created_at) == (
        "assistant", "workbench", "Your order ships tomorrow.", MORNING + timedelta(minutes=5)
    )
    assert reply.agent == views.Named(world.jia, "jia")
    assert all(message.agent is None for message in first.messages[:-1])
    assert first.messages[0].role == "user" and first.messages[0].source == "text"

    older = views.conversation(jia, conversation_id, now=NOW, before=first.messages[0].id)
    assert [message.id for message in older.messages] == mine[:6]
    assert older.has_older is False
    assert older.first_page is False
    assert older.events is None and older.window_closes_at is None and older.unsent is None
    assert older.summary == first.summary
    texts = {message.body for message in first.messages + older.messages}
    assert not texts & {"web demo line", "someone else", "other channel"}

    assert views.conversation(jia, conversation_id, now=NOW, before=mine[0]).messages == ()


def test_the_records_are_the_latest_hundred_with_names_of_the_disabled_and_deleted(world):
    conversation_id = _new(world, _queued_row(world, world.sales))
    rows = [event_row(world.tenant, conversation_id, created_at=MORNING) for _ in range(views.EVENT_LIMIT + 4)]
    rows.append(
        event_row(
            world.tenant,
            conversation_id,
            kind="transferred",
            from_account_id=world.gone,
            to_account_id=world.jia,
            from_group_id=world.old_group,
            to_group_id=world.sales,
            actor_kind="supervisor",
            actor_account_id=world.ding,
            reason="category",
            category_id=world.category,
            created_at=MORNING + timedelta(minutes=1),
        )
    )
    ids = _insert_all(world.url, "assignment_event", rows)
    other = _new(world, _queued_row(world, world.sales))
    _insert(world.url, "assignment_event", event_row(world.tenant, other))

    events = views.conversation(_viewer(world, world.yi), conversation_id, now=NOW).events
    assert [event.id for event in events] == ids[-views.EVENT_LIMIT:]
    last = events[-1]
    assert last == views.Event(
        id=ids[-1],
        round_no=1,
        kind="transferred",
        from_account=views.Named(world.gone, "gone"),
        to_account=views.Named(world.jia, "jia"),
        from_group=views.Named(world.old_group, "Old"),
        to_group=views.Named(world.sales, "Sales"),
        actor_kind="supervisor",
        actor_account=views.Named(world.ding, "ding"),
        reason="category",
        category=views.Named(world.category, "Orders"),
        created_at=MORNING + timedelta(minutes=1),
    )
    first = events[0]
    assert (first.kind, first.actor_kind, first.from_account, first.category) == ("round_started", "system", None, None)


def test_the_window_closes_24_hours_after_the_customer_last_wrote(world):
    jia = _viewer(world, world.jia)
    wrote = _conversation(world, last_customer_message_at=MORNING)
    never = _conversation(world)
    long_ago = _conversation(world, last_customer_message_at=MORNING - timedelta(days=3))
    assert views.conversation(jia, wrote, now=NOW).window_closes_at == MORNING + timedelta(hours=24)
    assert views.conversation(jia, never, now=NOW).window_closes_at is None
    # Closed already: whether it has is the caller's to judge.
    assert views.conversation(jia, long_ago, now=NOW).window_closes_at == MORNING - timedelta(days=2)


def test_ones_own_replies_not_sent_of_the_last_24_hours_only(world):
    conversation_id = _new(world, _held_row(world, world.jia))
    elsewhere = _new(world, _held_row(world, world.yi))
    day = timedelta(hours=24)

    def reply(account, key, status, at, conversation=conversation_id, body="Your order ships tomorrow."):
        return outbound_row(world.tenant, conversation, account, key, status=status, created_at=at,
                            body=None if status == "sent" else body)

    rows = [
        reply(world.jia, "k-pending", "pending", NOW_MS - timedelta(hours=1)),
        reply(world.jia, "k-failed", "failed", NOW_MS - timedelta(hours=2), body="Sorry, it ships on Friday."),
        reply(world.jia, "k-unknown", "unknown", NOW_MS - day + timedelta(milliseconds=1)),
        reply(world.jia, "k-sent", "sent", NOW_MS - timedelta(minutes=30)),
        reply(world.jia, "k-exactly-a-day", "pending", NOW_MS - day),
        reply(world.jia, "k-older", "failed", NOW_MS - day - timedelta(hours=1)),
        reply(world.yi, "k-yis", "failed", NOW_MS - timedelta(hours=1)),
        reply(world.jia, "k-elsewhere", "failed", NOW_MS - timedelta(hours=1), conversation=elsewhere),
    ]
    ids = dict(zip((row["idempotency_key"] for row in rows), _insert_all(world.url, "agent_outbound", rows)))

    unsent = views.conversation(_viewer(world, world.jia), conversation_id, now=NOW).unsent
    assert [reply.idempotency_key for reply in unsent] == ["k-unknown", "k-failed", "k-pending"]
    assert unsent[1] == views.UnsentReply(
        ids["k-failed"], "k-failed", "Sorry, it ships on Friday.", "failed", NOW_MS - timedelta(hours=2)
    )
    assert [reply.idempotency_key for reply in views.conversation(
        _viewer(world, world.yi), conversation_id, now=NOW).unsent] == ["k-yis"]
    # A supervisor sees no one else's either.
    assert views.conversation(_viewer(world, world.ding, "supervisor"), conversation_id, now=NOW).unsent == ()


def test_the_templates_are_the_channels_for_replies_and_active(world):
    rows = [
        template_row(world.main, "b_followup", language="en", body="We are following up on {{1}}.", slot_count=1),
        template_row(world.main, "a_hello", language="ms", body="Hai {{1}}, {{2}}.", slot_count=2),
        template_row(world.main, "a_hello", language="en", body="Hello {{1}}, {{2}}.", slot_count=2),
        template_row(world.main, "c_retired", status="disabled"),
        template_row(world.main, "queue_nudge", purpose="queue_reminder"),
        template_row(world.second, "a_first", body="Hello again.", slot_count=0),
    ]
    ids = _insert_all(world.url, "channel_template", rows)
    jia = _viewer(world, world.jia)
    main = _conversation(world)
    second = _conversation(world, channel=world.second)

    assert views.templates(jia, main, now=NOW) == (
        views.Template(ids[2], "a_hello", "en", "Hello {{1}}, {{2}}.", 2),
        views.Template(ids[1], "a_hello", "ms", "Hai {{1}}, {{2}}.", 2),
        views.Template(ids[0], "b_followup", "en", "We are following up on {{1}}.", 1),
    )
    assert views.templates(jia, second, now=NOW) == (views.Template(ids[5], "a_first", "en", "Hello again.", 0),)


# -- reading only, and failing loudly -----------------------------------------------------------


def test_nothing_is_written(world):
    ref = _ref()
    conversation_id = _new(world, _held_row(world, world.jia, ref=ref, last_customer_message_at=MORNING))
    _insert(world.url, "chat_messages", _message_row(world, ref))
    _insert(world.url, "assignment_event", event_row(world.tenant, conversation_id))
    _insert(world.url, "agent_outbound", outbound_row(world.tenant, conversation_id, world.jia, status="failed",
                                                      created_at=NOW_MS - timedelta(hours=1)))
    _insert(world.url, "channel_template", template_row(world.main))
    _new(world, _queued_row(world, world.sales))
    before = _everything(world.url)

    jia = _viewer(world, world.jia)
    for show in views.FILTERS:
        views.conversations(jia, now=NOW, show=show)
    detail = views.conversation(jia, conversation_id, now=NOW)
    assert detail.messages and detail.events and detail.unsent
    views.conversation(jia, conversation_id, now=NOW, before=detail.messages[-1].id)
    assert views.templates(jia, conversation_id, now=NOW)

    assert _everything(world.url) == before


def test_a_database_error_is_the_fixed_error_not_an_empty_answer(world, caplog):
    ref = _ref()
    body = "My order 4471 has not arrived."
    conversation_id = _conversation(world, ref=ref)
    _insert(world.url, "chat_messages", _message_row(world, ref, content=body))
    _execute(world.url, "RENAME TABLE chat_messages TO chat_messages_away")

    jia = _viewer(world, world.jia)
    with caplog.at_level(logging.DEBUG), pytest.raises(views.ViewsUnavailable) as raised:
        views.conversation(jia, conversation_id, now=NOW)
    assert str(raised.value) == "cannot read the conversation (ProgrammingError, MySQL error 1146)"
    for secret in (ref, body):
        assert secret not in str(raised.value)
        assert secret not in caplog.text

    _execute(world.url, "RENAME TABLE channel_template TO channel_template_away")
    with pytest.raises(views.ViewsUnavailable, match=r"^cannot read the templates \(ProgrammingError, MySQL error 1146\)$"):
        views.templates(jia, conversation_id, now=NOW)

    _execute(world.url, "RENAME TABLE agent_group TO agent_group_away")
    with pytest.raises(views.ViewsUnavailable, match=r"^cannot list the conversations \(ProgrammingError, MySQL error 1146\)$"):
        views.conversations(jia, now=NOW)
    with pytest.raises(
        views.ViewsUnavailable, match=r"^cannot read the conversation's summary \(ProgrammingError, MySQL error 1146\)$"
    ):
        views.one(jia, conversation_id, now=NOW)
