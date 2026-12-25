"""Linking a channel to the CRM and unlinking it, against a database (CHAT-TASK-094).

DESIGN_CRM_LINK.md 0.3 section 5, L-1, L-2, L-5 and section 15 rule 8; and
the refusals while a channel is linked, in app.tenancy.service, switch.py and
accounts.py. Every test here is marked `integration` and starts from an empty
database migrated to head as the demo instance, with a tenant written straight
in: its default handover the CRM inbox, a WhatsApp channel following it and a
second one, 甲 (`jia`) an agent and 丁 (`ding`) the one supervisor, and its
settings row. A second tenant, with a channel and a supervisor of its own,
stands for everything of another tenant. Numbers are plainly examples.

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
from app.workbench import accounts, crm_link, switch
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    raw,
    settings_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 19, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 19, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 19, 8, 0, 0)
DAY = timedelta(hours=24)
# A CRM moment, in UTC as the CRM gives it.
OWNER_SET_AT = datetime(2026, 12, 1, 8, 0, 0, 500000)
ACTOR = "kelvin"
REASON = "the demo number goes to the workbench"
SLUG = "first-example"
NUMBER_ID = "111"
SECOND_ID = "112"
OTHER_ID = "222"
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, as the demo instance's."""
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the CRM link tests")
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
            ("chatbot_instance", "singleton"),
            ("tenant", "id"),
            ("channel", "id"),
            ("assignment_settings", "tenant_id"),
            ("agent_group", "id"),
            ("workbench_account", "id"),
            ("workbench_notice", "id"),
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
    jia: int
    ding: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="crm_inbox"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, NUMBER_ID))
    second = _insert(url, "channel", channel_row(tenant, app, SECOND_ID))
    _insert(url, "assignment_settings", settings_row(tenant))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="crm_inbox"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, OTHER_ID))
    _insert(url, "assignment_settings", settings_row(other_tenant))
    _insert(url, "workbench_account", account_row(other_tenant, "wang", role="supervisor"))
    return World(url, tenant, channel, second, jia, ding, other_tenant, other_channel)


def _link(engine, phone_number_id=NUMBER_ID, now=NOW, actor=ACTOR):
    return crm_link.link(engine, actor=actor, reason=REASON, phone_number_id=phone_number_id, now=now)


def _unlink(engine, handover="phone_app", phone_number_id=NUMBER_ID, now=NOW, actor=ACTOR):
    return crm_link.unlink(
        engine, actor=actor, reason=REASON, phone_number_id=phone_number_id, handover=handover, now=now
    )


def _channel(world: World, channel=None) -> dict:
    [row] = _rows(world.url, "SELECT * FROM channel WHERE id = %s", (world.channel if channel is None else channel,))
    return row


def _what(record: dict) -> dict:
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


def _conversations(world: World) -> dict[int, dict]:
    return {row["id"]: row for row in _rows(world.url, "SELECT * FROM customer_conversation ORDER BY id")}


_refs = iter(range(60500000001, 60599999999))


def _conversation(world: World, channel=None, tenant=None, **values) -> int:
    row = conversation_row(
        world.tenant if tenant is None else tenant,
        world.channel if channel is None else channel,
        str(next(_refs)),
        **values,
    )
    return _insert(world.url, "customer_conversation", row)


def _owned(world: World, channel=None, tenant=None, owner="crm-user-1", **values) -> int:
    return _conversation(world, channel, tenant, crm_owner_ref=owner, crm_owner_set_at=OWNER_SET_AT, **values)


def _in_a_round(world: World, owner="crm-user-2") -> int:
    """A round a colleague has going on the workbench, with a CRM owner and pushed to the CRM."""
    return _owned(
        world,
        owner=owner,
        state="human",
        via="workbench",
        since=MORNING,
        last_human_at=MORNING,
        expires_at=MORNING + DAY,
        round_no=1,
        updated_at=MORNING,
        crm_pushed=1,
    )


def _linked_directly(world: World, channel: int) -> None:
    _execute(world.url, "UPDATE channel SET handover = 'workbench', crm_linked = 1 WHERE id = %s", (channel,))


# -- linking -------------------------------------------------------------------------------


def test_linked_the_channel_is_handed_over_to_the_workbench_by_its_own_setting_and_recorded_once(world, engine):
    result = _link(engine)

    assert result == crm_link.CrmLinkChange(world.channel, world.tenant, True, None, "workbench", 1)
    channel = _channel(world)
    assert (channel["handover"], channel["crm_linked"], channel["updated_at"]) == ("workbench", 1, NOW_MS)
    [record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": ACTOR,
        "action": "channel.crm_link_enable",
        "target_type": "channel",
        "target_id": world.channel,
        "changes": {
            "handover": {"from": None, "to": "workbench"},
            "crm_linked": {"from": False, "to": True},
            "reason": REASON,
        },
    }
    assert record["created_at"] == NOW_MS
    # The tenant's default, the other channel and the other tenant are as they were.
    [tenant] = _rows(world.url, "SELECT default_handover FROM tenant WHERE id = %s", (world.tenant,))
    assert tenant["default_handover"] == "crm_inbox"
    assert (_channel(world, world.second)["crm_linked"], _channel(world, world.second)["handover"]) == (0, None)
    assert _channel(world, world.other_channel)["crm_linked"] == 0


def test_a_channel_on_the_workbench_already_records_only_the_link(world, engine):
    _execute(world.url, "UPDATE channel SET handover = 'workbench' WHERE id = %s", (world.channel,))

    result = _link(engine)

    assert (result.changed, result.handover_before, result.handover_after) == (True, "workbench", "workbench")
    [record] = _records(world.url)
    assert record["changes"] == {"crm_linked": {"from": False, "to": True}, "reason": REASON}


def test_linked_again_changes_and_records_nothing(world, engine):
    _link(engine)
    before = _everything(world.url)

    again = _link(engine, now=NOW + timedelta(minutes=1))

    assert again == crm_link.CrmLinkChange(world.channel, world.tenant, False, "workbench", "workbench", 1)
    assert _everything(world.url) == before


def test_a_second_channel_of_the_same_tenant_is_linked(world, engine):
    _link(engine)

    second = _link(engine, SECOND_ID)

    assert second == crm_link.CrmLinkChange(world.second, world.tenant, True, None, "workbench", 2)
    assert _channel(world, world.second)["crm_linked"] == 1
    assert len(_records(world.url)) == 2


def test_a_disabled_channel_and_a_suspended_tenant_are_linked(world, engine):
    _execute(world.url, "UPDATE channel SET status = 'disabled' WHERE id = %s", (world.channel,))
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.tenant,))

    assert _link(engine).changed
    assert _channel(world)["crm_linked"] == 1


# -- the conversations' owners (section 15 rule 8) -----------------------------------------


def test_linked_the_channels_owners_are_cleared_and_nothing_else_of_any_conversation_changes(world, engine):
    owned, round_going_on, ownerless = _owned(world), _in_a_round(world), _conversation(world)
    elsewhere = _owned(world, world.second)
    other_tenants = _owned(world, world.other_channel, world.other_tenant)
    before = _conversations(world)

    _link(engine)

    after = _conversations(world)
    for conversation in (owned, round_going_on):
        assert after[conversation]["crm_owner_ref"] is None
        # The moment, the round, crm_pushed and updated_at: every other column as it was.
        assert after[conversation] == {**before[conversation], "crm_owner_ref": None}
    assert after[round_going_on]["crm_owner_set_at"] == OWNER_SET_AT
    for conversation in (ownerless, elsewhere, other_tenants):
        assert after[conversation] == before[conversation]
    # The record is the channel's alone.
    [record] = _records(world.url)
    assert set(record["changes"]) == {"handover", "crm_linked", "reason"}


def test_unlinked_and_linked_again_no_conversation_changes_until_the_link(world, engine):
    _link(engine)
    _owned(world)
    _in_a_round(world)
    before = _conversations(world)

    assert _unlink(engine).changed
    assert _conversations(world) == before

    # Linked again: the owners the CRM gave while it was not linked are cleared once more.
    assert _link(engine, now=NOW + timedelta(minutes=1)).changed
    assert {row["crm_owner_ref"] for row in _conversations(world).values()} == {None}


# -- refused, with nothing changed ---------------------------------------------------------


@pytest.mark.parametrize("instance", ["production", None])
def test_outside_the_demo_instance_it_is_refused(world, engine, instance):
    if instance is None:
        _execute(world.url, "DELETE FROM chatbot_instance")
    else:
        _execute(world.url, "UPDATE chatbot_instance SET env = %s", (instance,))
    _owned(world)
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused, match="demo") as refused:
        _link(engine)

    assert refused.value.kind == crm_link.NOT_DEMO
    assert _everything(world.url) == before


def test_a_channel_not_whatsapps_is_refused(world, engine, monkeypatch):
    # Every channel is WhatsApp's until another kind comes (D-24): one is stood for by the rule saying no.
    monkeypatch.setattr(service, "workbench_allowed", lambda kind: False)
    _owned(world)
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused, match="whatsapp") as refused:
        _link(engine)

    assert refused.value.kind == crm_link.NOT_WHATSAPP
    assert _everything(world.url) == before


def test_a_channel_that_assigns_is_refused(world, engine):
    _execute(world.url, "UPDATE channel SET handover = 'workbench', assignment_enabled = 1 WHERE id = %s", (world.channel,))
    _owned(world)
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused, match="assignment off") as refused:
        _link(engine)

    assert refused.value.kind == crm_link.ASSIGNING
    assert _everything(world.url) == before


def test_while_another_tenants_channel_is_linked_it_is_refused(world, engine):
    _linked_directly(world, world.other_channel)
    _owned(world)
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused, match="another tenant") as refused:
        _link(engine)

    assert refused.value.kind == crm_link.OTHER_TENANT_LINKED
    assert _everything(world.url) == before


def _staff(world: World, username: str, **overrides) -> int:
    row = account_row(world.tenant, username, role="supervisor", platform_staff=1, expires_at=NOW_MS + DAY)
    return _insert(world.url, "workbench_account", {**row, **overrides})


@pytest.mark.parametrize(
    "case",
    ["only_acuven_staff", "disabled", "acuven_staff_expired", "agents_only", "no_account", "no_settings_row"],
)
def test_without_a_supervisor_who_counts_it_is_refused_and_the_owners_are_kept(world, engine, case):
    if case in ("no_account", "no_settings_row"):
        _execute(world.url, "DELETE FROM workbench_account WHERE tenant_id = %s", (world.tenant,))
        if case == "no_settings_row":
            _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))
    elif case == "agents_only":
        _execute(world.url, "UPDATE workbench_account SET role = 'agent' WHERE id = %s", (world.ding,))
    else:
        _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.ding))
        if case == "only_acuven_staff":
            _staff(world, "acuven-ops")
        elif case == "acuven_staff_expired":
            _staff(world, "acuven-ops", expires_at=NOW_MS)
    # Cleared before the supervisors are read, and rolled back with the refusal.
    _owned(world)
    _in_a_round(world)
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused, match="supervisor") as refused:
        _link(engine)

    assert refused.value.kind == crm_link.NO_SUPERVISOR
    assert _everything(world.url) == before


@pytest.mark.parametrize("operation", [_link, _unlink])
def test_a_channel_that_is_not_there_is_refused(world, engine, operation):
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused, match="3000000009") as refused:
        operation(engine, phone_number_id="3000000009")

    assert refused.value.kind == crm_link.CHANNEL_NOT_FOUND
    assert _everything(world.url) == before


# -- unlinking -----------------------------------------------------------------------------


@pytest.mark.parametrize("handover", ["phone_app", "workbench"])
def test_unlinked_the_channel_has_the_handover_given_and_it_is_recorded_once(world, engine, handover):
    _link(engine)
    later = NOW + timedelta(minutes=5)

    result = _unlink(engine, handover, now=later)

    assert result == crm_link.CrmLinkChange(world.channel, world.tenant, True, "workbench", handover, 0)
    channel = _channel(world)
    assert (channel["handover"], channel["crm_linked"], channel["updated_at"]) == (
        handover, 0, later.replace(microsecond=123000)
    )
    changes = {"crm_linked": {"from": True, "to": False}, "reason": REASON}
    if handover != "workbench":
        changes["handover"] = {"from": "workbench", "to": handover}
    [_, record] = _records(world.url)
    assert _what(record) == {
        "tenant_id": world.tenant,
        "actor": ACTOR,
        "action": "channel.crm_link_disable",
        "target_type": "channel",
        "target_id": world.channel,
        "changes": changes,
    }


def test_unlinking_to_the_crm_inbox_is_refused_and_the_channel_stays_linked(world, engine):
    # DESIGN_CRM_LINK.md section 15 rule 15: the CRM has no reply box to answer the channel from.
    _link(engine)
    before = _everything(world.url)

    with pytest.raises(crm_link.CrmLinkRefused) as refused:
        _unlink(engine, "crm_inbox")

    assert refused.value.kind == crm_link.INVALID_HANDOVER
    assert "one of phone_app, workbench; got 'crm_inbox'" in str(refused.value)
    assert _everything(world.url) == before
    channel = _channel(world)
    assert (channel["crm_linked"], channel["handover"]) == (1, "workbench")


def test_unlinking_one_not_linked_changes_nothing_its_handover_included(world, engine):
    _execute(world.url, "UPDATE channel SET handover = 'phone_app' WHERE id = %s", (world.channel,))
    _linked_directly(world, world.second)
    before = _everything(world.url)

    result = _unlink(engine, "workbench")

    assert result == crm_link.CrmLinkChange(world.channel, world.tenant, False, "phone_app", "phone_app", 1)
    assert _everything(world.url) == before


def test_unlinking_is_judged_on_neither_the_instance_nor_the_supervisors(world, engine):
    _link(engine)
    _execute(world.url, "UPDATE chatbot_instance SET env = 'production'")
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (MORNING, world.ding))

    assert _unlink(engine, "phone_app").changed
    assert _channel(world)["crm_linked"] == 0


def test_the_count_left_linked_after_each_unlink(world, engine):
    _link(engine)
    _link(engine, SECOND_ID)

    assert _unlink(engine).linked_channels == 1
    assert _unlink(engine, phone_number_id=SECOND_ID).linked_channels == 0


# -- while a channel is linked: the handover, the switch, the last supervisor --------------


def _handover(engine, handover, phone_number_id=NUMBER_ID):
    with engine.begin() as connection:
        return service.set_channel_handover(connection, actor=ACTOR, phone_number_id=phone_number_id, handover=handover)


def _default_handover(engine, default_handover):
    with engine.begin() as connection:
        return service.set_tenant_default_handover(connection, actor=ACTOR, slug=SLUG, default_handover=default_handover)


@pytest.mark.parametrize("handover", ["phone_app", None], ids=["phone_app", "default"])
def test_a_linked_channels_handover_off_the_workbench_is_refused(world, engine, handover):
    # Its tenant's default, as stored, is the CRM inbox: following it is off the workbench too.
    _link(engine)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="linked to the CRM"):
        _handover(engine, handover)

    assert _everything(world.url) == before


def test_a_linked_channel_following_a_default_on_the_workbench_is_not_refused(world, engine):
    _execute(world.url, "UPDATE tenant SET default_handover = 'workbench' WHERE id = %s", (world.tenant,))
    _link(engine)

    assert not _handover(engine, "workbench").changed
    assert _handover(engine, None).changed
    assert _channel(world)["handover"] is None


def test_the_default_a_linked_channel_follows_cannot_go_off_the_workbench(world, engine):
    _execute(world.url, "UPDATE tenant SET default_handover = 'workbench' WHERE id = %s", (world.tenant,))
    _link(engine)
    _handover(engine, None)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match=f"{NUMBER_ID!r}.*linked to the CRM"):
        _default_handover(engine, "phone_app")

    assert _everything(world.url) == before


def test_the_default_a_linked_channel_does_not_follow_can_change(world, engine):
    _link(engine)

    assert _default_handover(engine, "phone_app").changed
    # The channels not linked are as they always were.
    assert _handover(engine, "phone_app", SECOND_ID).changed
    assert _handover(engine, "workbench", SECOND_ID).changed


def test_switching_a_linked_channels_assignment_on_is_refused(world, engine):
    _link(engine)
    before = _everything(world.url)

    with pytest.raises(switch.SwitchRefused, match="linked to the CRM") as refused:
        switch.enable(engine, actor=ACTOR, reason=REASON, phone_number_id=NUMBER_ID, now=NOW)

    assert refused.value.kind == switch.CRM_LINKED
    assert _everything(world.url) == before


def _disable(engine, username="ding"):
    return accounts.disable_account(engine, actor=ACTOR, reason=REASON, slug=SLUG, username=username, now=NOW)


def _make_agent(engine, username="ding"):
    return accounts.set_role(engine, actor=ACTOR, reason=REASON, slug=SLUG, username=username, role="agent", now=NOW)


@pytest.mark.parametrize("call", [_disable, _make_agent], ids=["disable", "make-agent"])
@pytest.mark.parametrize("staff", [False, True], ids=["alone", "beside-acuven-staff"])
def test_while_linked_the_last_supervisor_is_kept(world, engine, call, staff):
    _link(engine)
    if staff:
        # Acuven staff's supervisor does not count.
        _staff(world, "acuven-ops")
    before = _everything(world.url)

    with pytest.raises(accounts.AccountRefused, match="linked to the CRM") as refused:
        call(engine)

    assert refused.value.kind == accounts.LAST_SUPERVISOR
    assert _everything(world.url) == before


@pytest.mark.parametrize("call", [_disable, _make_agent], ids=["disable", "make-agent"])
def test_while_linked_a_supervisor_with_another_beside_them_goes(world, engine, call):
    _link(engine)
    _insert(world.url, "workbench_account", account_row(world.tenant, "deputy", role="supervisor"))

    assert call(engine).changed


@pytest.mark.parametrize("call", [_disable, _make_agent], ids=["disable", "make-agent"])
def test_neither_linked_nor_assigning_the_last_supervisor_goes_as_before(world, engine, call):
    # The other tenant's linked channel is not this tenant's.
    _linked_directly(world, world.other_channel)

    assert call(engine).changed


def test_unlinked_the_last_supervisor_goes(world, engine):
    _link(engine)
    _unlink(engine)

    assert _disable(engine).changed


# -- at the same time ----------------------------------------------------------------------


def _capture(call):
    try:
        return call()
    except Exception as error:  # judged by the test
        return error


def _blocked_on(engine, lock: str, work: dict) -> dict:
    """Each of `work` started in a thread while `lock` is held; all let go at once."""
    results = {}

    def run(name, call):
        results[name] = _capture(call)

    with engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql(lock)
        threads = [threading.Thread(target=run, args=item) for item in work.items()]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert all(thread.is_alive() for thread in threads) and not results
        transaction.commit()
        for thread in threads:
            thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    return results


def _settings_lock(world: World) -> str:
    return f"SELECT * FROM assignment_settings WHERE tenant_id = {world.tenant} FOR UPDATE"


INSTANCE_LOCK = "SELECT * FROM chatbot_instance FOR UPDATE"


def test_two_tenants_linking_at_once_only_one_is_linked(world, engine):
    done = _blocked_on(
        engine,
        INSTANCE_LOCK,
        {"first": lambda: _link(engine), "other": lambda: _link(engine, OTHER_ID)},
    )

    linked = [name for name, result in done.items() if isinstance(result, crm_link.CrmLinkChange)]
    [refused] = [result for result in done.values() if isinstance(result, crm_link.CrmLinkRefused)]
    assert len(linked) == 1 and done[linked[0]].changed
    assert refused.kind == crm_link.OTHER_TENANT_LINKED
    assert sorted(row["crm_linked"] for row in (_channel(world), _channel(world, world.other_channel))) == [0, 1]
    assert len(_records(world.url)) == 1


def test_two_unlinks_at_once_count_what_is_left(world, engine):
    _link(engine)
    _link(engine, SECOND_ID)

    done = _blocked_on(
        engine,
        INSTANCE_LOCK,
        {"first": lambda: _unlink(engine), "second": lambda: _unlink(engine, phone_number_id=SECOND_ID)},
    )

    assert sorted(result.linked_channels for result in done.values()) == [0, 1]


def test_linking_and_switching_assignment_on_at_once_never_both_happen(world, engine):
    # Handed over to the workbench, so either could be done alone.
    _execute(world.url, "UPDATE channel SET handover = 'workbench' WHERE id = %s", (world.channel,))

    done = _blocked_on(
        engine,
        _settings_lock(world),
        {
            "link": lambda: _link(engine),
            "enable": lambda: switch.enable(engine, actor=ACTOR, reason=REASON, phone_number_id=NUMBER_ID, now=NOW),
        },
    )

    channel = _channel(world)
    assert not (channel["crm_linked"] and channel["assignment_enabled"])
    if channel["crm_linked"]:
        assert done["link"].changed
        assert isinstance(done["enable"], switch.SwitchRefused) and done["enable"].kind == switch.CRM_LINKED
    else:
        assert done["enable"].changed and channel["assignment_enabled"] == 1
        assert isinstance(done["link"], crm_link.CrmLinkRefused) and done["link"].kind == crm_link.ASSIGNING
    assert len(_records(world.url)) == 1


def test_linking_and_disabling_the_last_supervisor_at_once_never_both_happen(world, engine):
    owned = _owned(world)

    done = _blocked_on(
        engine,
        _settings_lock(world),
        {"link": lambda: _link(engine), "disable": lambda: _disable(engine)},
    )

    [ding] = _rows(world.url, "SELECT disabled_at FROM workbench_account WHERE id = %s", (world.ding,))
    owner = _conversations(world)[owned]["crm_owner_ref"]
    if _channel(world)["crm_linked"]:
        # Linked first: the last supervisor then could not be disabled.
        assert done["link"].changed and owner is None
        assert isinstance(done["disable"], accounts.AccountRefused)
        assert done["disable"].kind == accounts.LAST_SUPERVISOR
        assert ding["disabled_at"] is None
    else:
        # Disabled first: there was no supervisor left to link with, and the owner stays.
        assert done["disable"].changed and ding["disabled_at"] == NOW_MS
        assert isinstance(done["link"], crm_link.CrmLinkRefused) and done["link"].kind == crm_link.NO_SUPERVISOR
        assert owner == "crm-user-1"
    assert len(_records(world.url)) == 1
