"""The phone's echo, the management commands and the timed push on a channel that assigns, against a database (CHAT-TASK-070).

DESIGN_WORKBENCH.md 0.4 sections 5.8, 5.9, 6.3 (手机回音、#hold, 结束一轮), 7.4,
R-9.29 and requirement section 5's example 7. Every test here is marked
`integration` and starts from an empty database migrated to head, read and
written through the app's runtime engine, with a tenant written straight in: a
workbench channel that assigns, the sales group -- the default -- and 甲
(`jia`) in it. The channel is handed to the code as the cache would have it;
the customer records are in memory. The moment is the clock's own, so every
row is written relative to it. Numbers are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest

from app.channels import admin_commands, echo
from app.config import settings
from app.services import crm_events, handover, notify, whatsapp, whatsapp_media
from app.services.user_store import user_store
from app.tenancy import resolve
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

NUMBER = "60123450071"
ADMIN = "60100000771"
BUSINESS = "60100000000"
CREATED = datetime(2026, 12, 1, 9, 0, 0)
HOLD = timedelta(days=30)

_seq = iter(range(1, 1_000_000))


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
    sales: int
    jia: int
    channel: resolve.ResolvedChannel


@pytest.fixture
def world(mysql_url, monkeypatch) -> World:
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    url = mysql_url
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel_id = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia", created_at=CREATED))
    _insert(url, "agent_group_member", member_row(sales, jia))
    channel = resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id="111",
        status="active",
        tenant_id=tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
        handover="workbench",
        reply_scope="everyone",
        coexistence=True,
        admin_numbers=(ADMIN,),
        assignment_enabled=True,
    )
    with patch.object(settings, "mysql_url", url), patch.object(crm_events, "enqueue"):
        yield World(url, tenant, sales, jia, channel)


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def _new(world: World, **values) -> int:
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, world.channel.id, NUMBER, **values))


def _row(world: World) -> dict | None:
    found = _rows(
        world.url,
        "SELECT * FROM customer_conversation WHERE channel_id = %s AND customer_ref = %s",
        (world.channel.id, NUMBER),
    )
    return found[0] if found else None


def _events(world: World) -> list[dict]:
    return _rows(
        world.url,
        "SELECT e.* FROM assignment_event e JOIN customer_conversation c ON c.id = e.customer_conversation_id"
        " WHERE c.channel_id = %s AND c.customer_ref = %s ORDER BY e.id",
        (world.channel.id, NUMBER),
    )


def _customer_round(since: datetime, **overrides) -> dict:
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


def _assigned(world: World) -> int:
    since = _now() - timedelta(minutes=10)
    return _new(
        world,
        **_customer_round(
            since, group_id=world.sales, assignee_id=world.jia, assigned_at=since,
            reply_due_at=_now() + timedelta(minutes=5),
        ),
    )


def _queued(world: World) -> int:
    since = _now() - timedelta(minutes=10)
    return _new(world, **_customer_round(since, group_id=world.sales, queued_at=since))


def _grouping(world: World) -> int:
    since = _now() - timedelta(minutes=1)
    return _new(world, **_customer_round(since, grouping_due_at=_now() + timedelta(minutes=5), menu_options="[1, 2]"))


def _lapsed(world: World) -> int:
    since = _now() - timedelta(days=2)
    return _new(
        world,
        **_customer_round(
            since, state="human", last_human_at=since, expires_at=since + timedelta(hours=24),
            round_origin="staff", via="workbench", group_id=world.sales, assignee_id=world.jia, assigned_at=since,
        ),
    )


def _echo(world: World, body: str | None = "Mei here", message_id: str | None = None) -> None:
    message = {
        "from": BUSINESS,
        "to": NUMBER,
        "id": message_id or f"wamid.echo.{next(_seq)}",
        "timestamp": "1760000200",
    }
    if body is None:
        message.update(type="image", image={"id": "1000000000000001", "mime_type": "image/jpeg"})
    else:
        message.update(type="text", text={"body": body})
    echo.handle(message, world.channel)


def _command(world: World, text: str) -> str:
    with resolve.serving(world.channel), patch.object(whatsapp, "send_raw") as sent:
        admin_commands.handle({"id": f"wamid.admin.{next(_seq)}", "from": ADMIN, "type": "text", "text": {"body": text}})
    return sent.call_args.args[0]["text"]["body"]


# --- requirement section 5, example 7: a reply from the phone


def test_assigned_then_a_phone_reply_keeps_the_colleague_stops_the_clock_and_the_bot(world):
    _assigned(world)

    _echo(world)

    row = _row(world)
    assert row["assignee_id"] == world.jia
    assert row["reply_due_at"] is None
    assert row["phone_touched"] == 1
    assert row["state"] == "human"
    assert [event["kind"] for event in _events(world)][-1] == "phone_reply"
    assert _events(world)[-1]["actor_kind"] == "system"
    with resolve.serving(world.channel):
        assert answering.silent(NUMBER)


def test_queued_then_a_phone_reply_leaves_the_queue_and_is_held(world):
    _queued(world)

    _echo(world)

    row = _row(world)
    assert row["queued_at"] is None
    assert row["assignee_id"] is None
    assert row["phone_touched"] == 1
    with resolve.serving(world.channel):
        assert answering.silent(NUMBER)


def test_waiting_for_its_group_then_a_phone_reply_waits_no_more_and_is_held(world):
    _grouping(world)

    _echo(world)

    row = _row(world)
    assert row["grouping_due_at"] is None
    assert row["menu_options"] is None
    assert row["phone_touched"] == 1


def test_no_round_then_a_phone_reply_starts_one_a_colleague_began(world):
    _echo(world)

    row = _row(world)
    assert row["state"] == "human"
    assert row["via"] == "phone_app"
    assert row["round_origin"] == "staff"
    assert row["round_no"] == 1
    assert [event["kind"] for event in _events(world)] == ["round_started", "phone_reply"]


def test_the_echo_moves_the_last_message_on_and_a_failed_one_does_not(world):
    with patch.object(user_store, "save", return_value=False), pytest.raises(echo.EchoNotHandled):
        _echo(world, "one moment", message_id="wamid.echo.retried")
    assert _row(world)["last_message_at"] is None

    before = _now()
    _echo(world, "one moment", message_id="wamid.echo.retried")

    assert _row(world)["last_message_at"] >= before


def test_media_moves_the_last_message_on_and_bot_does_not(world):
    _echo(world, None)
    moved = _row(world)["last_message_at"]
    assert moved is not None

    _execute(world.url, "UPDATE customer_conversation SET last_message_at = %s", (moved - timedelta(hours=1),))
    _echo(world, "#bot")

    assert _row(world)["last_message_at"] == moved - timedelta(hours=1)


# --- #bot in the conversation


def test_bot_in_the_conversation_ends_the_round_as_the_system_for_a_bot_command(world):
    _assigned(world)

    _echo(world, "#bot")

    row = _row(world)
    assert row["state"] == "ai"
    assert row["assignee_id"] is None
    assert row["round_origin"] is None
    [ended] = _events(world)
    assert (ended["kind"], ended["actor_kind"], ended["reason"]) == ("round_ended", "system", "bot_command")


# --- the management commands


def test_hold_keeps_it_at_least_thirty_days_as_the_admin_number(world):
    _queued(world)
    before = _now()

    answer = _command(world, f"#hold {NUMBER}")

    assert answer == admin_commands.HELD.format(tail=NUMBER[-4:])
    row = _row(world)
    assert row["hold"] == 1
    assert row["expires_at"] >= before + HOLD
    assert row["queued_at"] is None
    assert row["phone_touched"] == 1
    assert (_events(world)[-1]["kind"], _events(world)[-1]["actor_kind"]) == ("phone_reply", "admin_number")


def test_bot_from_the_admin_number_ends_the_round_and_is_answered_given_back(world):
    _assigned(world)

    answer = _command(world, f"#bot {NUMBER}")

    assert answer == admin_commands.GIVEN_BACK.format(tail=NUMBER[-4:])
    assert _row(world)["state"] == "ai"
    [ended] = _events(world)
    assert (ended["kind"], ended["actor_kind"], ended["reason"]) == ("round_ended", "admin_number", "bot_command")


def test_bot_with_no_round_is_answered_already_the_ais(world):
    answer = _command(world, f"#bot {NUMBER}")

    assert answer == admin_commands.ALREADY_AI.format(tail=NUMBER[-4:])
    assert _events(world) == []


def test_bot_on_a_round_over_that_nothing_ended_ends_it_and_is_answered_given_back(world):
    _lapsed(world)

    answer = _command(world, f"#bot {NUMBER}")

    assert answer == admin_commands.GIVEN_BACK.format(tail=NUMBER[-4:])
    assert (_row(world)["state"], _row(world)["assignee_id"]) == ("ai", None)
    [ended] = _events(world)
    assert (ended["kind"], ended["actor_kind"], ended["reason"]) == ("round_ended", "admin_number", "bot_command")


# --- switched off since the cache read the channel


def test_a_channel_switched_off_since_it_was_read_goes_to_the_handover_service(world):
    _execute(world.url, "UPDATE channel SET assignment_enabled = 0 WHERE id = %s", (world.channel.id,))

    _echo(world)
    row = _row(world)
    assert (row["state"], row["via"], row["round_origin"], row["phone_touched"]) == ("human", "phone_app", None, 0)

    assert _command(world, f"#hold {NUMBER}") == admin_commands.HELD.format(tail=NUMBER[-4:])
    assert _row(world)["hold"] == 1

    assert _command(world, f"#bot {NUMBER}") == admin_commands.GIVEN_BACK.format(tail=NUMBER[-4:])
    assert _row(world)["state"] == "ai"
    assert _events(world) == []


def test_just_switched_on_the_cached_channel_sends_the_echo_to_the_handover_service(world):
    cached = dataclasses.replace(world.channel, assignment_enabled=False)
    echo.handle(
        {"from": BUSINESS, "to": NUMBER, "id": "wamid.echo.cached", "type": "text", "text": {"body": "hi"}}, cached
    )

    row = _row(world)
    assert (row["state"], row["round_origin"]) == ("human", None)
    assert _events(world) == []


# --- the timed push


@pytest.fixture
def sent():
    with patch.object(whatsapp_media, "send_message", return_value={"messages": [{"id": "wamid.push"}]}) as send, \
            patch.object(crm_events, "outbound"):
        yield send


def _push(world: World) -> None:
    with resolve.serving(world.channel):
        notify._send(NUMBER, notify.Push(delay_seconds=30, text="Your order is on its way."), window_opened_at=time.time())


def _phoned(world: World) -> int:
    """A phone replied in a round a colleague started, and no one has it: held."""
    return _new(
        world, state="human", via="phone_app", since=_now(), last_human_at=_now(),
        expires_at=_now() + timedelta(hours=1), round_no=1, round_origin="staff", phone_touched=1,
    )


def test_a_timed_push_goes_out_in_the_queue_and_moves_the_last_message_on(world, sent):
    _queued(world)

    _push(world)

    sent.assert_called_once()
    assert _row(world)["last_message_at"] is not None


@pytest.mark.parametrize("made", [_assigned, _grouping, _phoned], ids=["assigned", "grouping", "held"])
def test_a_timed_push_is_dropped_where_the_bot_does_not_answer(world, sent, made):
    made(world)

    _push(world)

    sent.assert_not_called()
    assert _row(world)["last_message_at"] is None


def test_a_push_somebody_pressed_goes_out_while_a_colleague_has_it(world, sent):
    _assigned(world)

    with resolve.serving(world.channel):
        notify.send_now(NUMBER, "Thanks for trying the demo.")

    sent.assert_called_once()
    assert _row(world)["last_message_at"] is not None


def test_the_handover_service_is_not_asked_on_a_channel_that_assigns(world, sent):
    _queued(world)

    with patch.object(handover, "active", return_value=True) as active:
        _push(world)

    active.assert_not_called()
    sent.assert_called_once()
