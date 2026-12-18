"""Switching a channel's assignment on and off, against a database (CHAT-TASK-071).

DESIGN_WORKBENCH.md 0.4 section 9, D-17, D-23, R-9.1, R-9.5 and R-9.32. Every
test here is marked `integration` and starts from an empty database migrated
to head, with a tenant written straight in: its default handover the
workbench, a WhatsApp channel that does not assign yet and a second one, the
sales group of 甲 (`jia`), and 丁 (`ding`), the one supervisor, in no group;
the settings row has no default group. A second tenant stands for everything
of another tenant. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

import pymysql
import pytest

from app.tenancy import db as tenancy_db
from app.tenancy import service
from app.workbench import accounts, inbound, operations, switch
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
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
DAY = timedelta(hours=24)
ACTOR = "kelvin"
REASON = "the tenant asked for it"
NUMBER_ID = "111"
SECOND_ID = "112"
OTHER_ID = "222"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the switch tests")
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


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY {key}")
        for table, key in (
            ("tenant", "id"),
            ("channel", "id"),
            ("assignment_settings", "tenant_id"),
            ("agent_group", "id"),
            ("workbench_account", "id"),
            ("customer_conversation", "id"),
            ("assignment_event", "id"),
            ("config_change", "id"),
        )
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    second: int
    sales: int
    jia: int
    ding: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, NUMBER_ID))
    second = _insert(url, "channel", channel_row(tenant, app, SECOND_ID))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))
    _insert(url, "agent_group_member", member_row(sales, jia))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="workbench"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, OTHER_ID))
    _insert(url, "assignment_settings", settings_row(other_tenant))
    return World(url, tenant, channel, second, sales, jia, ding, other_tenant, other_channel)


def _enable(engine, phone_number_id=NUMBER_ID, now=NOW, actor=ACTOR):
    return switch.enable(engine, actor=actor, reason=REASON, phone_number_id=phone_number_id, now=now)


def _disable(engine, phone_number_id=NUMBER_ID, now=NOW, actor=ACTOR):
    return switch.disable(engine, actor=actor, reason=REASON, phone_number_id=phone_number_id, now=now)


def _channel(world: World, channel=None) -> dict:
    [row] = _rows(world.url, "SELECT * FROM channel WHERE id = %s", (world.channel if channel is None else channel,))
    return row


def _default_group(world: World, tenant=None) -> int | None:
    [row] = _rows(
        world.url,
        "SELECT default_group_id FROM assignment_settings WHERE tenant_id = %s",
        (world.tenant if tenant is None else tenant,),
    )
    return row["default_group_id"]


def _what(record: dict) -> dict:
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


_refs = iter(range(60400000001, 60499999999))


def _conversation(world: World, channel=None, **values) -> int:
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, str(next(_refs)), **values))


def _conversation_of(world: World, conversation: int) -> dict:
    [row] = _rows(world.url, "SELECT * FROM customer_conversation WHERE id = %s", (conversation,))
    return row


def _from_before(world: World) -> int:
    """A round a colleague began on the workbench before the channel assigned (D-23): no origin."""
    return _conversation(
        world,
        state="human",
        via="workbench",
        since=MORNING,
        last_human_at=MORNING,
        expires_at=MORNING + DAY,
        round_no=1,
        updated_at=MORNING,
    )


# -- switching on --------------------------------------------------------------------------


def test_switched_on_without_a_default_group_makes_one_and_records_it_once(world, engine):
    result = _enable(engine)

    [made] = _rows(world.url, "SELECT * FROM agent_group WHERE name = %s", ("默认组",))
    assert result == switch.Enabled(world.channel, world.tenant, True, False, made["id"], True)
    assert (made["tenant_id"], made["created_at"], made["deleted_at"]) == (world.tenant, NOW_MS, None)
    assert _rows(world.url, "SELECT * FROM agent_group_member WHERE group_id = %s", (made["id"],)) == []
    assert _default_group(world) == made["id"]
    [settings] = _rows(world.url, "SELECT updated_at FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    assert settings["updated_at"] == NOW_MS
    channel = _channel(world)
    assert (channel["assignment_enabled"], channel["updated_at"]) == (1, NOW_MS)
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": ACTOR,
        "action": "channel.assignment_enable",
        "target_type": "channel",
        "target_id": world.channel,
        "changes": {
            "assignment_enabled": {"from": False, "to": True},
            "default_group_id": {"from": None, "to": made["id"]},
            "default_group_created": True,
            "reason": REASON,
        },
    }
    assert record["created_at"] == NOW_MS
    # The other channel and the other tenant are as they were.
    assert _channel(world, world.second)["assignment_enabled"] == 0
    assert _channel(world, world.other_channel)["assignment_enabled"] == 0
    assert _default_group(world, world.other_tenant) is None


def test_a_default_group_there_is_kept(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = %s WHERE tenant_id = %s", (world.sales, world.tenant))
    groups = _rows(world.url, "SELECT * FROM agent_group ORDER BY id")

    result = _enable(engine)

    assert (result.changed, result.default_group_id, result.default_group_created) == (True, world.sales, False)
    assert _rows(world.url, "SELECT * FROM agent_group ORDER BY id") == groups
    assert _default_group(world) == world.sales
    [record] = _records(world.url)
    assert record["changes"] == {"assignment_enabled": {"from": False, "to": True}, "reason": REASON}


def test_a_second_channel_switched_on_uses_the_group_the_first_made(world, engine):
    first = _enable(engine)
    second = _enable(engine, SECOND_ID)

    assert first.default_group_created and not second.default_group_created
    assert second.default_group_id == first.default_group_id
    assert len(_rows(world.url, "SELECT * FROM agent_group WHERE name = %s", ("默认组",))) == 1
    assert _records(world.url)[1]["changes"] == {"assignment_enabled": {"from": False, "to": True}, "reason": REASON}


def test_a_deleted_default_group_is_replaced_by_the_one_named_default_group(world, engine):
    _execute(world.url, "UPDATE agent_group SET deleted_at = %s WHERE id = %s", (MORNING, world.sales))
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = %s WHERE tenant_id = %s", (world.sales, world.tenant))
    # A deleted one of the same name, and another tenant's, are not it.
    _insert(world.url, "agent_group", group_row(world.tenant, "默认组", deleted_at=MORNING))
    _insert(world.url, "agent_group", group_row(world.other_tenant, "默认组"))
    named = _insert(world.url, "agent_group", group_row(world.tenant, "默认组"))
    groups = _rows(world.url, "SELECT * FROM agent_group ORDER BY id")

    result = _enable(engine)

    assert (result.default_group_id, result.default_group_created) == (named, False)
    assert _rows(world.url, "SELECT * FROM agent_group ORDER BY id") == groups
    assert _default_group(world) == named
    [record] = _records(world.url)
    assert record["changes"] == {
        "assignment_enabled": {"from": False, "to": True},
        "default_group_id": {"from": world.sales, "to": named},
        "default_group_created": False,
        "reason": REASON,
    }


def test_a_deleted_default_group_and_none_named_so_a_new_one_is_made(world, engine):
    _execute(world.url, "UPDATE agent_group SET deleted_at = %s WHERE id = %s", (MORNING, world.sales))
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = %s WHERE tenant_id = %s", (world.sales, world.tenant))

    result = _enable(engine)

    [made] = _rows(world.url, "SELECT * FROM agent_group WHERE name = %s", ("默认组",))
    assert (result.default_group_id, result.default_group_created) == (made["id"], True)
    assert _records(world.url)[0]["changes"]["default_group_id"] == {"from": world.sales, "to": made["id"]}


def test_a_disabled_channel_a_suspended_tenant_and_a_coexistence_number_are_switched_on(world, engine):
    _execute(world.url, "UPDATE channel SET status = 'disabled', coexistence = 1 WHERE id = %s", (world.channel,))
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.tenant,))

    result = _enable(engine)

    assert result.changed and result.coexistence
    assert _channel(world)["assignment_enabled"] == 1


def test_a_channel_handed_over_to_the_workbench_by_its_own_setting_is_switched_on(world, engine):
    _execute(world.url, "UPDATE tenant SET default_handover = 'crm_inbox' WHERE id = %s", (world.tenant,))
    _execute(world.url, "UPDATE channel SET handover = 'workbench' WHERE id = %s", (world.channel,))

    assert _enable(engine).changed


def test_switched_on_again_changes_and_records_nothing(world, engine):
    first = _enable(engine)
    before = _everything(world.url)

    again = _enable(engine, now=NOW + timedelta(minutes=1))

    assert again == switch.Enabled(world.channel, world.tenant, False, False, first.default_group_id, False)
    assert _everything(world.url) == before


# -- refused, with nothing changed ---------------------------------------------------------


@pytest.mark.parametrize(
    ("channel_handover", "tenant_default"),
    [("phone_app", "workbench"), ("crm_inbox", "workbench"), (None, "crm_inbox"), (None, "phone_app")],
)
def test_a_channel_not_handed_over_to_the_workbench_is_refused(world, engine, channel_handover, tenant_default):
    _execute(world.url, "UPDATE tenant SET default_handover = %s WHERE id = %s", (tenant_default, world.tenant))
    _execute(world.url, "UPDATE channel SET handover = %s WHERE id = %s", (channel_handover, world.channel))
    before = _everything(world.url)

    with pytest.raises(switch.SwitchRefused, match=channel_handover or tenant_default) as refused:
        _enable(engine)

    assert refused.value.kind == switch.NOT_WORKBENCH
    assert _everything(world.url) == before


def _staff(world: World, username: str, **overrides) -> int:
    row = account_row(world.tenant, username, role="supervisor", platform_staff=1, expires_at=NOW_MS + DAY)
    return _insert(world.url, "workbench_account", {**row, **overrides})


@pytest.mark.parametrize(
    "case",
    ["only_acuven_staff", "disabled", "acuven_staff_expired", "agents_only", "no_account", "no_settings_row"],
)
def test_without_a_supervisor_who_counts_it_is_refused(world, engine, case):
    if case == "no_settings_row":
        _execute(world.url, "DELETE FROM agent_group_member")
        _execute(world.url, "DELETE FROM workbench_account WHERE tenant_id = %s", (world.tenant,))
        _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    elif case == "no_account":
        _execute(world.url, "DELETE FROM agent_group_member")
        _execute(world.url, "DELETE FROM workbench_account WHERE tenant_id = %s", (world.tenant,))
    elif case == "agents_only":
        _execute(world.url, "UPDATE workbench_account SET role = 'agent' WHERE id = %s", (world.ding,))
    else:
        _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.ding))
        if case == "only_acuven_staff":
            _staff(world, "acuven-ops")
        elif case == "acuven_staff_expired":
            _staff(world, "acuven-ops", expires_at=NOW_MS)
    # The other tenant's supervisor is not this tenant's.
    _insert(world.url, "workbench_account", account_row(world.other_tenant, "ding", role="supervisor"))
    before = _everything(world.url)

    with pytest.raises(switch.SwitchRefused, match="supervisor") as refused:
        _enable(engine)

    assert refused.value.kind == switch.NO_SUPERVISOR
    assert _everything(world.url) == before


@pytest.mark.parametrize("operation", [_enable, _disable])
def test_a_channel_that_is_not_there_is_refused(world, engine, operation):
    before = _everything(world.url)

    with pytest.raises(switch.SwitchRefused, match="3000000009") as refused:
        operation(engine, "3000000009")

    assert refused.value.kind == switch.CHANNEL_NOT_FOUND
    assert _everything(world.url) == before


@pytest.mark.parametrize("operation", [switch.enable, switch.disable])
def test_an_empty_reason_is_refused_with_nothing_changed(world, engine, operation):
    _execute(world.url, "UPDATE channel SET assignment_enabled = 1 WHERE id = %s", (world.second,))
    before = _everything(world.url)

    for phone_number_id in (NUMBER_ID, SECOND_ID):
        with pytest.raises(switch.SwitchRefused) as refused:
            operation(engine, actor=ACTOR, reason="  ", phone_number_id=phone_number_id, now=NOW)
        assert refused.value.kind == switch.INVALID_REASON

    assert _everything(world.url) == before


# -- the rounds, before and after (D-23) ---------------------------------------------------


def test_after_it_a_new_round_is_assigned_and_one_from_before_is_not(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = %s WHERE tenant_id = %s", (world.sales, world.tenant))
    _execute(world.url, "UPDATE workbench_account SET presence = 'online' WHERE id = %s", (world.jia,))
    before = _from_before(world)
    ref = _conversation_of(world, before)["customer_ref"]

    # Not yet switched on: the existing handover service's.
    assert inbound.request(engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref="60111111111", now=NOW).outcome == (
        inbound.NOT_ASSIGNING
    )

    assert _enable(engine).changed
    later = NOW + timedelta(minutes=1)

    new = inbound.request(engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref="60122222222", now=later)
    assert (new.outcome, new.assignee_id) == (inbound.ASSIGNED, world.jia)

    # The round from before is not assigned: claimed as on a channel that does not assign, the top half alone.
    again = inbound.request(engine, tenant_id=world.tenant, channel_id=world.channel, customer_ref=ref, now=later)
    assert again.outcome == inbound.ROUND_IN_PROGRESS
    claimed = operations.claim(engine, tenant_id=world.tenant, conversation_id=before, actor_id=world.jia, now=later)
    assert claimed.done and claimed.after["state"] == "human"
    row = _conversation_of(world, before)
    assert (row["round_origin"], row["assignee_id"], row["group_id"]) == (None, None, None)
    assert _rows(world.url, "SELECT * FROM assignment_event WHERE customer_conversation_id = %s", (before,)) == []


# -- switching off -------------------------------------------------------------------------


def _queued(world: World) -> int:
    return _conversation(
        world,
        state="requested",
        via="customer",
        since=MORNING,
        expires_at=MORNING + DAY,
        round_no=1,
        round_origin="customer",
        group_id=world.sales,
        queued_at=MORNING,
        updated_at=MORNING,
    )


def _held(world: World) -> int:
    return _conversation(
        world,
        state="human",
        via="customer",
        since=MORNING,
        last_human_at=MORNING,
        expires_at=MORNING + DAY,
        round_no=1,
        round_origin="customer",
        group_id=world.sales,
        assignee_id=world.jia,
        assigned_at=MORNING,
        round_last_replier_id=world.jia,
        updated_at=MORNING,
    )


def test_switched_off_the_conversations_are_left_with_the_colleagues_and_it_is_recorded_once(world, engine):
    _execute(world.url, "UPDATE assignment_settings SET default_group_id = %s WHERE tenant_id = %s", (world.sales, world.tenant))
    _execute(world.url, "UPDATE channel SET assignment_enabled = 1 WHERE id IN (%s, %s)", (world.channel, world.second))
    queued, held = _queued(world), _held(world)
    elsewhere = _queued(world)
    _execute(world.url, "UPDATE customer_conversation SET channel_id = %s WHERE id = %s", (world.second, elsewhere))
    with_ai = _conversation(world)

    result = _disable(engine)

    assert result == switch.Disabled(world.channel, world.tenant, True, (queued, held), (), (world.jia,))
    assert result.handled == 2
    assert _channel(world)["assignment_enabled"] == 0
    assert _channel(world, world.second)["assignment_enabled"] == 1
    for conversation in (queued, held):
        row = _conversation_of(world, conversation)
        assert (row["round_origin"], row["assignee_id"], row["queued_at"], row["expires_at"]) == (
            None, None, None, NOW_MS + DAY
        )
    assert _conversation_of(world, elsewhere)["queued_at"] == MORNING
    assert _conversation_of(world, with_ai)["state"] == "ai"
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": ACTOR,
        "action": "channel.assignment_disable",
        "target_type": "channel",
        "target_id": world.channel,
        "changes": {"assignment_enabled": {"from": True, "to": False}, "reason": REASON},
    }
    assert record["created_at"] == NOW_MS
    # The default group stays: the other channel still assigns, and it is the tenant's setting.
    assert _default_group(world) == world.sales


def test_switched_off_again_changes_and_records_nothing(world, engine):
    _from_before(world)
    before = _everything(world.url)

    result = _disable(engine)

    assert result == switch.Disabled(world.channel, world.tenant, False)
    assert _everything(world.url) == before


def test_on_and_off_each_write_one_record_and_off_lets_the_handover_change(world, engine):
    _enable(engine)

    with pytest.raises(service.Refused, match="assignment disable"):
        with engine.begin() as connection:
            service.set_channel_handover(connection, actor=ACTOR, phone_number_id=NUMBER_ID, handover="phone_app")

    _disable(engine, now=NOW + timedelta(minutes=1))
    with engine.begin() as connection:
        assert service.set_channel_handover(connection, actor=ACTOR, phone_number_id=NUMBER_ID, handover="phone_app").changed

    assert [(record["action"], record["changes"]["reason"]) for record in _records(world.url)[:2]] == [
        ("channel.assignment_enable", REASON),
        ("channel.assignment_disable", REASON),
    ]
    assert len(_records(world.url)) == 3


# -- at the same time ----------------------------------------------------------------------


def _blocked_on_the_settings_row(world: World, engine, work: dict) -> dict:
    """Each of `work` started in a thread while the tenant's settings row is held; all let go at once."""
    results, errors = {}, {}

    def run(name, call):
        try:
            results[name] = call()
        except Exception as error:  # judged by the test
            errors[name] = error

    with engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql(f"SELECT * FROM assignment_settings WHERE tenant_id = {world.tenant} FOR UPDATE")
        threads = [threading.Thread(target=run, args=(name, call)) for name, call in work.items()]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert all(thread.is_alive() for thread in threads) and not results and not errors
        transaction.commit()
        for thread in threads:
            thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    return {**results, **errors}


def test_switching_on_and_disabling_the_last_supervisor_at_once_never_leave_it_on_without_one(world, engine):
    done = _blocked_on_the_settings_row(
        world,
        engine,
        {
            "enable": lambda: _enable(engine),
            "disable": lambda: accounts.disable_account(
                engine, actor=ACTOR, reason=REASON, slug="first-example", username="ding", now=NOW
            ),
        },
    )

    [ding] = _rows(world.url, "SELECT disabled_at FROM workbench_account WHERE id = %s", (world.ding,))
    on = _channel(world)["assignment_enabled"] == 1
    if on:
        # Switched on first: the last supervisor then could not be disabled.
        assert done["enable"].changed
        assert isinstance(done["disable"], accounts.AccountRefused)
        assert done["disable"].kind == accounts.LAST_SUPERVISOR
        assert ding["disabled_at"] is None
    else:
        # Disabled first: there was no supervisor left to switch on with.
        assert done["disable"].changed
        assert isinstance(done["enable"], switch.SwitchRefused) and done["enable"].kind == switch.NO_SUPERVISOR
        assert ding["disabled_at"] == NOW_MS
    assert len(_records(world.url)) == 1


def test_switching_on_waits_for_a_handover_change_and_judges_what_it_committed(world, engine):
    done = {}

    with engine.connect() as connection:
        transaction = connection.begin()
        service.set_tenant_default_handover(connection, actor=ACTOR, slug="first-example", default_handover="phone_app")
        thread = threading.Thread(target=lambda: done.update(result=_capture(lambda: _enable(engine))))
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not done
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive()
    assert isinstance(done["result"], switch.SwitchRefused) and done["result"].kind == switch.NOT_WORKBENCH
    assert _channel(world)["assignment_enabled"] == 0


def _capture(call):
    try:
        return call()
    except Exception as error:  # judged by the test
        return error


def test_switching_and_changing_handovers_at_once_neither_deadlocks_nor_breaks_the_rule(world, engine):
    rounds_each = 6
    errors = []

    def handover(call):
        return operations.transaction(engine, call)

    steps = {
        "switch": [
            step
            for minute in range(rounds_each)
            for step in (
                lambda minute=minute: _enable(engine, now=NOW + timedelta(minutes=minute)),
                lambda minute=minute: _disable(engine, now=NOW + timedelta(minutes=minute, seconds=30)),
            )
        ],
        "channel": [
            step
            for _ in range(rounds_each)
            for step in (
                lambda: handover(lambda c: service.set_channel_handover(
                    c, actor=ACTOR, phone_number_id=NUMBER_ID, handover="phone_app"
                )),
                lambda: handover(lambda c: service.set_channel_handover(
                    c, actor=ACTOR, phone_number_id=NUMBER_ID, handover=None
                )),
            )
        ],
        "tenant": [
            step
            for _ in range(rounds_each)
            for step in (
                lambda: handover(lambda c: service.set_tenant_default_handover(
                    c, actor=ACTOR, slug="first-example", default_handover="crm_inbox"
                )),
                lambda: handover(lambda c: service.set_tenant_default_handover(
                    c, actor=ACTOR, slug="first-example", default_handover="workbench"
                )),
            )
        ],
    }

    def run(name, calls):
        for call in calls:
            try:
                call()
            except service.Refused:
                pass  # what the rules refuse, as they should
            except Exception as error:  # the test fails on it below
                errors.append((name, error))

    threads = [threading.Thread(target=run, args=item) for item in steps.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)

    assert not errors and not any(thread.is_alive() for thread in threads)
    channel = _channel(world)
    [tenant] = _rows(world.url, "SELECT default_handover FROM tenant WHERE id = %s", (world.tenant,))
    if channel["assignment_enabled"]:
        assert service.effective_handover(channel["handover"], tenant["default_handover"]) == "workbench"
    # Each switch that changed something wrote exactly one record.
    switches = [r for r in _records(world.url) if r["action"].startswith("channel.assignment_")]
    for earlier, later in zip(switches, switches[1:]):
        assert earlier["action"] != later["action"]
