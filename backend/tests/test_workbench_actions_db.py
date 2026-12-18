"""Claiming, transferring, assigning and handing back, against a database (CHAT-TASK-082).

DESIGN_WORKBENCH.md 0.5 section 6.3, sections 10 and 11 and D-26. Every test
here is marked `integration` and starts from an empty database migrated to
head, read and written through the app's runtime engine, with a tenant written
straight in: a WhatsApp channel that assigns, one that does not, one handed
over to the phone app; the sales group of 甲 (`jia`) and 乙 (`yi`), the
after-sales group of 丙 (`bing`), and 丁 (`ding`), a supervisor in no group.
Everyone starts away. A second tenant has a conversation of its own.
`telling.tell` and `followup.remind` are stood in for, and Meta at
`httpx.post` fails the test if reached. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pymysql
import pytest

from app.config import settings
from app.services import whatsapp
from app.tenancy import db as tenancy_db
from app.workbench import actions, followup, telling, views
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
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads and writes."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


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


def _notices(url) -> list[dict]:
    return _rows(
        url,
        "SELECT account_id, kind, customer_conversation_id, group_id FROM workbench_notice ORDER BY id",
    )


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
    channel: int
    plain: int
    phone: int
    sales: int
    after_sales: int
    jia: int
    yi: int
    bing: int
    ding: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1, status="active"))
    plain = _insert(url, "channel", channel_row(tenant, app, "333", assignment_enabled=0, status="active"))
    phone = _insert(url, "channel", channel_row(tenant, app, "222", handover="phone_app"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    after_sales = _insert(url, "agent_group", group_row(tenant, "After-sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    yi = _insert(url, "workbench_account", account_row(tenant, "yi"))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing"))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))
    for group, account in ((sales, jia), (sales, yi), (after_sales, bing)):
        _insert(url, "agent_group_member", member_row(group, account))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, "444", assignment_enabled=1))
    other_group = _insert(url, "agent_group", group_row(other_tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(other_tenant, default_group_id=other_group))
    return World(
        url, tenant, channel, plain, phone, sales, after_sales, jia, yi, bing, ding, other_tenant, other_channel
    )


@dataclass(frozen=True)
class Senders:
    tell: Mock
    remind: Mock
    meta: Mock


@pytest.fixture(autouse=True)
def senders(world):
    """The customer's line and the supervisors' WhatsApp stood in for; Meta never reached."""
    meta = Mock(side_effect=AssertionError("Meta must not be reached"))
    with patch.object(telling, "tell", Mock(return_value=True)) as tell, \
            patch.object(followup, "remind", Mock(return_value=())) as remind, \
            patch.object(whatsapp.httpx, "post", meta):
        yield Senders(tell, remind, meta)


def _online(world: World, *accounts: int) -> None:
    for account in accounts:
        _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (account,))


_refs = iter(range(60820000001, 60829999999))


def _conversation(world: World, *, tenant=None, channel=None, **values) -> int:
    tenant = world.tenant if tenant is None else tenant
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(tenant, channel, str(next(_refs)), **values))


def _customer_round(**overrides) -> dict:
    row = {
        "state": "requested",
        "via": "customer",
        "since": MORNING,
        "expires_at": MORNING + timedelta(hours=24),
        "round_no": 1,
        "round_origin": "customer",
        "updated_at": MORNING,
    }
    return {**row, **overrides}


def _grouping(world: World) -> int:
    """The customer asked for a person; the menu is out, no group yet."""
    return _conversation(
        world, **_customer_round(grouping_due_at=NOW_MS + timedelta(minutes=1), menu_options="[1, 2]")
    )


def _queued(world: World, group=None) -> int:
    group = world.sales if group is None else group
    return _conversation(world, **_customer_round(group_id=group, queued_at=MORNING))


def _held(world: World, account: int, group=None) -> int:
    """`account` has it and has replied in it."""
    group = world.sales if group is None else group
    return _conversation(
        world,
        **_customer_round(
            state="human",
            last_human_at=MORNING,
            group_id=group,
            assignee_id=account,
            assigned_at=MORNING,
            round_last_replier_id=account,
        ),
    )


def _viewer(world: World, account: int) -> views.Viewer:
    return views.Viewer(world.tenant, account, "supervisor" if account == world.ding else "agent")


def _now_seen(world: World, account: int, conversation: int) -> views.Summary:
    return views.one(_viewer(world, account), conversation, now=NOW)


# -- the five -------------------------------------------------------------------------------------


def test_each_of_the_five_is_done_and_answers_the_summary_after(world, senders):
    claimed, transferred, assigned, to_group, handed_back = (
        _queued(world), _held(world, world.jia), _held(world, world.jia), _held(world, world.jia),
        _held(world, world.jia),
    )

    results = {
        "claim": actions.claim(_viewer(world, world.yi), claimed, now=NOW),
        "transfer": actions.transfer(_viewer(world, world.jia), transferred, target_id=world.yi, now=NOW),
        "assign": actions.assign(_viewer(world, world.ding), assigned, target_id=world.bing, now=NOW),
        "transfer_to_group": actions.transfer_to_group(
            _viewer(world, world.jia), to_group, group_id=world.after_sales, now=NOW
        ),
        "handback": actions.handback(_viewer(world, world.jia), handed_back, now=NOW),
    }

    assert {name: result.refused for name, result in results.items()} == dict.fromkeys(results)
    assert results["claim"].summary.assignee == views.Named(world.yi, "yi")
    assert results["claim"].summary.queued_at is None
    assert results["transfer"].summary.assignee == views.Named(world.yi, "yi")
    assert results["assign"].summary.assignee == views.Named(world.bing, "bing")
    moved = results["transfer_to_group"].summary
    assert (moved.assignee, moved.group, moved.queued_at) == (None, views.Named(world.after_sales, "After-sales"), NOW_MS)
    assert (results["handback"].summary.state, results["handback"].summary.assignee) == ("ai", None)
    for (name, result), (account, conversation) in zip(
        results.items(),
        [(world.yi, claimed), (world.jia, transferred), (world.ding, assigned), (world.jia, to_group),
         (world.jia, handed_back)],
    ):
        assert result.summary == _now_seen(world, account, conversation), name
    assert _conversation_of(world.url, transferred)["assignee_id"] == world.yi
    assert _conversation_of(world.url, handed_back)["state"] == "ai"
    # Nothing sent before the answer.
    senders.tell.assert_not_called()
    senders.remind.assert_not_called()


@pytest.mark.parametrize("name", ["claim", "transfer", "assign", "transfer_to_group", "handback"])
def test_a_conversation_not_seen_has_nothing_done(world, senders, name):
    on_the_phone = _conversation(world, channel=world.phone, **_customer_round(group_id=world.sales, queued_at=MORNING))
    others = _conversation(world, tenant=world.other_tenant, channel=world.other_channel)
    before = _everything(world.url)
    viewer = _viewer(world, world.ding)
    do = {
        "claim": lambda conversation: actions.claim(viewer, conversation, now=NOW),
        "transfer": lambda conversation: actions.transfer(viewer, conversation, target_id=world.yi, now=NOW),
        "assign": lambda conversation: actions.assign(viewer, conversation, target_id=world.yi, now=NOW),
        "transfer_to_group": lambda conversation: actions.transfer_to_group(
            viewer, conversation, group_id=world.after_sales, now=NOW
        ),
        "handback": lambda conversation: actions.handback(viewer, conversation, now=NOW),
    }[name]

    results = [do(on_the_phone), do(others), do(999_999)]

    assert [(result.refused, result.summary) for result in results] == [("conversation_not_found", None)] * 3
    assert _everything(world.url) == before
    for result in results:
        actions.finish(result)
    senders.tell.assert_not_called()
    senders.remind.assert_not_called()


def test_a_refusal_changes_nothing_and_answers_who_has_it(world, senders):
    yis = _held(world, world.yi)
    before = _everything(world.url)

    result = actions.claim(_viewer(world, world.jia), yis, now=NOW)

    assert result.refused == "already_assigned"
    assert result.summary.assignee == views.Named(world.yi, "yi")
    assert _everything(world.url) == before
    actions.finish(result)
    senders.tell.assert_not_called()


# -- the page notices -----------------------------------------------------------------------------


def test_transferred_to_a_group_with_no_one_online_the_supervisor_has_a_notice(world):
    conversation = _held(world, world.jia)

    result = actions.transfer_to_group(_viewer(world, world.jia), conversation, group_id=world.after_sales, now=NOW)

    assert (result.done, result.queued) == (True, True)
    assert _notices(world.url) == [
        {"account_id": world.ding, "kind": "queue_waiting", "customer_conversation_id": conversation,
         "group_id": world.after_sales},
    ]


def test_from_one_groups_queue_to_anothers_the_supervisor_has_a_notice(world):
    conversation = _queued(world, world.sales)

    result = actions.transfer_to_group(_viewer(world, world.ding), conversation, group_id=world.after_sales, now=NOW)

    assert (result.done, result.queued, result.summary.group.id) == (True, True, world.after_sales)
    assert _notices(world.url) == [
        {"account_id": world.ding, "kind": "queue_waiting", "customer_conversation_id": conversation,
         "group_id": world.after_sales},
    ]


def test_straight_to_a_colleague_or_refused_writes_no_notice(world):
    _online(world, world.bing)
    to_bing = _held(world, world.jia)
    claimed = _queued(world)
    already = _queued(world, world.after_sales)

    # Refused first: jia's transfer frees a place, and filling it hands `already` to bing.
    refused = actions.transfer_to_group(_viewer(world, world.ding), already, group_id=world.after_sales, now=NOW)
    results = [
        actions.transfer_to_group(_viewer(world, world.jia), to_bing, group_id=world.after_sales, now=NOW),
        actions.claim(_viewer(world, world.yi), claimed, now=NOW),
        refused,
    ]

    assert results[0].summary.assignee == views.Named(world.bing, "bing")
    assert [(result.refused, result.queued) for result in results] == [
        (None, False), (None, False), ("already_in_group", False)
    ]
    assert _notices(world.url) == []


# -- telling the customer -------------------------------------------------------------------------


def test_claiming_one_waiting_for_its_group_tells_the_customer_it_went_to_a_colleague(world, senders):
    conversation = _grouping(world)
    ref = _conversation_of(world.url, conversation)["customer_ref"]

    result = actions.claim(_viewer(world, world.jia), conversation, now=NOW)

    assert (result.done, result.tell) == (True, "assigned")
    senders.tell.assert_not_called()
    actions.finish(result)
    senders.tell.assert_called_once_with(world.channel, ref, telling.ASSIGNED)
    senders.remind.assert_not_called()


def test_assigning_one_waiting_for_its_group_tells_the_customer_it_went_to_a_colleague(world, senders):
    conversation = _grouping(world)
    ref = _conversation_of(world.url, conversation)["customer_ref"]

    result = actions.assign(_viewer(world, world.ding), conversation, target_id=world.yi, now=NOW)
    actions.finish(result)

    assert result.tell == "assigned"
    senders.tell.assert_called_once_with(world.channel, ref, telling.ASSIGNED)


def test_one_waiting_for_its_group_put_in_a_queue_tells_the_customer_it_is_queued_then_reminds(world, senders):
    conversation = _grouping(world)
    ref = _conversation_of(world.url, conversation)["customer_ref"]
    order = Mock()
    order.attach_mock(senders.tell, "tell")
    order.attach_mock(senders.remind, "remind")

    result = actions.transfer_to_group(_viewer(world, world.ding), conversation, group_id=world.after_sales, now=NOW)
    actions.finish(result)

    assert (result.tell, result.queued) == ("queued", True)
    senders.tell.assert_called_once_with(world.channel, ref, telling.QUEUED)
    # No supervisor has a number to remind on: nothing claimed, nothing to send.
    senders.remind.assert_not_called()
    assert [entry[0] for entry in order.mock_calls] == ["tell"]


def test_one_waiting_for_its_group_put_where_a_colleague_is_online_is_told_assigned(world, senders):
    _online(world, world.bing)
    conversation = _grouping(world)

    result = actions.transfer_to_group(_viewer(world, world.ding), conversation, group_id=world.after_sales, now=NOW)
    actions.finish(result)

    assert (result.tell, result.queued, result.summary.assignee) == ("assigned", False, views.Named(world.bing, "bing"))
    senders.tell.assert_called_once()
    assert senders.tell.call_args.args[2] == telling.ASSIGNED
    assert _notices(world.url) == []


def test_the_rest_tell_the_customer_nothing(world, senders):
    results = [
        actions.claim(_viewer(world, world.jia), _queued(world), now=NOW),
        actions.transfer(_viewer(world, world.jia), _held(world, world.jia), target_id=world.yi, now=NOW),
        actions.assign(_viewer(world, world.ding), _held(world, world.jia), target_id=world.yi, now=NOW),
        actions.handback(_viewer(world, world.jia), _held(world, world.jia), now=NOW),
    ]
    for result in results:
        actions.finish(result)

    assert [(result.done, result.tell) for result in results] == [(True, "nothing")] * 4
    senders.tell.assert_not_called()


# -- where it does not assign ---------------------------------------------------------------------


def test_claiming_and_handing_back_where_it_does_not_assign_write_no_notice_and_tell_nothing(world, senders):
    conversation = _conversation(world, channel=world.plain)

    claimed = actions.claim(_viewer(world, world.jia), conversation, now=NOW)
    actions.finish(claimed)

    assert (claimed.done, claimed.queued, claimed.tell) == (True, False, "nothing")
    assert (claimed.summary.state, claimed.summary.via, claimed.summary.assigning) == ("human", "workbench", False)
    assert claimed.summary == _now_seen(world, world.jia, conversation)

    handed_back = actions.handback(_viewer(world, world.yi), conversation, now=NOW)
    actions.finish(handed_back)

    assert (handed_back.done, handed_back.queued, handed_back.tell) == (True, False, "nothing")
    assert handed_back.summary.state == "ai"
    assert _conversation_of(world.url, conversation)["state"] == "ai"
    assert _notices(world.url) == []
    senders.tell.assert_not_called()
    senders.remind.assert_not_called()


# -- what cannot be read or done ------------------------------------------------------------------


def test_done_and_the_summary_not_read_after_is_still_done(world, caplog):
    conversation = _held(world, world.jia)
    ref = _conversation_of(world.url, conversation)["customer_ref"]
    real = views.one
    reads = []

    def one(*args, **kwargs):
        reads.append(1)
        if len(reads) > 1:
            raise views.ViewsUnavailable("cannot read the conversation's summary (OperationalError, MySQL error 2013)")
        return real(*args, **kwargs)

    with patch.object(views, "one", one):
        result = actions.transfer(_viewer(world, world.jia), conversation, target_id=world.yi, now=NOW)

    assert (result.done, result.refused, result.summary) == (True, None, None)
    assert _conversation_of(world.url, conversation)["assignee_id"] == world.yi
    assert "ViewsUnavailable" in caplog.text
    assert ref not in caplog.text


def test_a_database_error_in_the_operation_is_the_fixed_error(world, caplog):
    conversation = _queued(world)
    ref = _conversation_of(world.url, conversation)["customer_ref"]
    before = _everything(world.url)

    _execute(world.url, "RENAME TABLE assignment_settings TO assignment_settings_away")
    try:
        with caplog.at_level(logging.DEBUG, logger="app"):
            with pytest.raises(actions.ActionUnavailable) as raised:
                actions.claim(_viewer(world, world.jia), conversation, now=NOW)
    finally:
        _execute(world.url, "RENAME TABLE assignment_settings_away TO assignment_settings")

    assert isinstance(raised.value, views.ViewsUnavailable)
    assert "MySQL error 1146" in str(raised.value)
    assert "assignment_settings" not in str(raised.value)
    assert ref not in str(raised.value) + repr(raised.value) + caplog.text
    assert _everything(world.url) == before


def test_the_customer_is_in_no_repr_and_no_log_line(world, senders, caplog):
    conversation = _grouping(world)
    ref = _conversation_of(world.url, conversation)["customer_ref"]
    senders.tell.side_effect = RuntimeError(f"cannot reach {ref}")

    with caplog.at_level(logging.DEBUG, logger="app"):
        result = actions.transfer_to_group(
            _viewer(world, world.ding), conversation, group_id=world.after_sales, now=NOW
        )
        actions.finish(result)

    assert result.queued
    shown = repr(result) + repr(result.later) + caplog.text + " ".join(repr(record.args) for record in caplog.records)
    assert ref not in shown
    assert "RuntimeError" in caplog.text
