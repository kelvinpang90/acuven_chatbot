"""What a colleague's reply sends, checked, against a database (CHAT-TASK-080).

DESIGN_WORKBENCH.md 0.5 section 8 (「可用的模板」「24 小时窗口」) and D-30,
through `replies.record`. Every test here is marked `integration` and starts
from an empty database migrated to head, with a tenant written straight in: a
WhatsApp channel that assigns and one that does not ("quiet"), 甲 (`jia`) in
sales and 丁 (`ding`), a supervisor, and templates. A refusal is checked to
leave every row as it was. Numbers and texts are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest

from app.tenancy import db as tenancy_db
from app.workbench import outgoing, replies, views
from tests.test_migrations import (
    account_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    member_row,
    meta_app_row,
    migrate,
    settings_row,
    tenant_row,
)
from tests.test_workbench_replies_db import _everything, _execute, _insert, _replies, _rows, _waiting_on

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 15, 8, 0, 0)
MS = timedelta(milliseconds=1)
BODY = "Your order 4471 ships tomorrow."
TEMPLATE_BODY = "Hello {{1}}, your order {{2}} ships {{1}}-wise."
PARAMS = [" Puan Aminah ", "4471"]
FILLED = "Hello Puan Aminah, your order 4471 ships Puan Aminah-wise."


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the outgoing tests")
    yield engine
    engine.dispose()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    quiet: int
    jia: int
    ding: int
    template: int
    quiet_template: int
    reminder: int
    disabled: int


def _template_row(channel, name, *, purpose="agent_reply", body=TEMPLATE_BODY, slot_count=2, status="active"):
    return {
        "channel_id": channel,
        "purpose": purpose,
        "name": name,
        "language": "en",
        "body": body,
        "slot_count": slot_count,
        "status": status,
    }


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, "111", assignment_enabled=1))
    quiet = _insert(url, "channel", channel_row(tenant, app, "333"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))
    _insert(url, "agent_group_member", member_row(sales, jia))
    return World(
        url,
        tenant,
        channel,
        quiet,
        jia,
        ding,
        template=_insert(url, "channel_template", _template_row(channel, "order_update")),
        quiet_template=_insert(url, "channel_template", _template_row(quiet, "order_update")),
        reminder=_insert(
            url,
            "channel_template",
            _template_row(channel, "queue_wait", purpose="queue_reminder", body="Waiting for {{1}}", slot_count=1),
        ),
        disabled=_insert(url, "channel_template", _template_row(channel, "order_old", status="disabled")),
    )


_refs = iter(range(60400000001, 60499999999))


def _conversation(world: World, *, channel=None, **values) -> int:
    channel = world.channel if channel is None else channel
    return _insert(world.url, "customer_conversation", conversation_row(world.tenant, channel, str(next(_refs)), **values))


def _held(world: World, *, last=None, channel=None) -> int:
    """甲 has it, in a round going on; the customer last wrote at `last`."""
    if channel == world.quiet:
        return _conversation(
            world, channel=channel, state="human", via="workbench", since=MORNING, last_human_at=MORNING,
            expires_at=NOW_MS + timedelta(hours=1), round_no=1, updated_at=MORNING, last_customer_message_at=last,
        )
    return _conversation(
        world, state="human", via="customer", since=MORNING, last_human_at=MORNING,
        expires_at=MORNING + timedelta(hours=24), round_no=1, round_origin="customer", updated_at=MORNING,
        assignee_id=world.jia, assigned_at=MORNING, round_last_replier_id=world.jia, last_customer_message_at=last,
    )


def _record(engine, world, conversation, prepare, key="k-1", actor=None):
    return replies.record(
        engine,
        tenant_id=world.tenant,
        conversation_id=conversation,
        account_id=world.jia if actor is None else actor,
        idempotency_key=key,
        prepare=prepare,
        now=NOW,
    )


def _text():
    return outgoing.text(BODY, now=NOW)


# -- the 24-hour window --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "last, refused",
    [
        (NOW_MS - views.WINDOW + MS, None),  # a millisecond before it closes
        (NOW_MS - views.WINDOW, "window_closed"),  # closing now
        (NOW_MS - views.WINDOW - timedelta(hours=1), "window_closed"),
        (None, "window_closed"),
    ],
)
def test_a_text_is_kept_only_while_the_window_is_open(world, engine, last, refused):
    conversation = _held(world, last=last)
    before = _everything(world.url)

    result = _record(engine, world, conversation, _text())

    assert result.refused == refused
    if refused is None:
        assert result.to_send
        [reply] = _replies(world.url, conversation)
        assert (reply["status"], reply["body"]) == ("pending", BODY)
    else:
        assert result.assignee_id == world.jia
        assert _everything(world.url) == before


def test_the_window_is_judged_on_the_row_as_locked_not_as_first_read(world, engine):
    conversation = _held(world)

    result = _waiting_on(
        "SELECT id FROM customer_conversation WHERE id = %s FOR UPDATE",
        (conversation,),
        # The customer writes while the reply waits for the row.
        lambda cursor: cursor.execute(
            "UPDATE customer_conversation SET last_customer_message_at = %s WHERE id = %s", (NOW_MS, conversation)
        ),
        lambda: _record(engine, world, conversation, _text()),
        world,
    )

    assert result.done and result.to_send


# -- the channel and the tenant ------------------------------------------------------------------


@pytest.mark.parametrize("what", ["text", "template"])
@pytest.mark.parametrize(
    "table, status, refused",
    [
        ("channel", "disabled", "channel_not_active"),
        ("tenant", "closed", "channel_not_active"),
        ("tenant", "suspended", None),  # 4.2, D-21: the colleagues still reply
    ],
)
def test_only_an_active_channel_of_a_tenant_not_closed_is_sent_on(world, engine, what, table, status, refused):
    conversation = _held(world, last=NOW_MS)
    row = world.channel if table == "channel" else world.tenant
    _execute(world.url, f"UPDATE {table} SET status = %s WHERE id = %s", (status, row))
    before = _everything(world.url)
    prepare = _text() if what == "text" else outgoing.template(world.template, PARAMS)

    result = _record(engine, world, conversation, prepare)

    assert result.refused == refused
    if refused is None:
        assert result.to_send and len(_replies(world.url, conversation)) == 1
    else:
        assert _everything(world.url) == before


@pytest.mark.parametrize("table, status", [("channel", "disabled"), ("tenant", "closed")])
def test_a_channel_or_tenant_stopped_while_it_waited_is_seen(world, engine, table, status):
    conversation = _held(world, last=NOW_MS)
    row = world.channel if table == "channel" else world.tenant

    result = _waiting_on(
        f"SELECT id FROM {table} WHERE id = %s FOR UPDATE",
        (row,),
        lambda cursor: cursor.execute(f"UPDATE {table} SET status = %s WHERE id = %s", (status, row)),
        lambda: _record(engine, world, conversation, _text()),
        world,
    )

    assert result.refused == "channel_not_active"
    assert _replies(world.url, conversation) == []


# -- templates -----------------------------------------------------------------------------------


@pytest.mark.parametrize("channel", ["channel", "quiet"])
def test_a_template_is_sent_with_the_window_closed_filled_with_the_parameters_trimmed(world, engine, channel):
    channel_id = getattr(world, channel)
    conversation = _held(world, channel=channel_id)
    template = world.template if channel == "channel" else world.quiet_template

    result = _record(engine, world, conversation, outgoing.template(template, PARAMS))

    assert result.to_send
    assert result.send == outgoing.TemplateSend("order_update", "en", ("Puan Aminah", "4471"))
    [reply] = _replies(world.url, conversation)
    assert (reply["status"], reply["body"]) == ("pending", FILLED)


@pytest.mark.parametrize("which", ["quiet_template", "reminder", "disabled", "missing"])
def test_a_template_not_this_channels_agent_reply_or_disabled_or_missing_is_one_refusal(world, engine, which):
    conversation = _held(world, last=NOW_MS)
    template = 999999 if which == "missing" else getattr(world, which)
    params = ["Puan Aminah"] if which == "reminder" else PARAMS
    before = _everything(world.url)

    result = _record(engine, world, conversation, outgoing.template(template, params))

    assert (result.refused, result.assignee_id) == ("template_not_available", world.jia)
    assert _everything(world.url) == before


@pytest.mark.parametrize(
    "params",
    [
        ["Puan Aminah"],
        ["Puan Aminah", "4471", "more"],
        ["Puan Aminah", "  "],
        ["Puan\nAminah", "4471"],
        ["Puan\tAminah", "4471"],
        ["Puan    Aminah", "4471"],
        ["x" * 1025, "4471"],
    ],
)
def test_parameters_meta_would_refuse_keep_nothing(world, engine, params):
    conversation = _conversation(world)  # with the AI: a reply would claim it
    before = _everything(world.url)

    result = _record(engine, world, conversation, outgoing.template(world.template, params))

    assert (result.refused, result.claimed) == ("template_params_invalid", False)
    assert _everything(world.url) == before


def test_a_template_disabled_after_it_was_sent_is_answered_as_sent(world, engine):
    conversation = _held(world)
    first = _record(engine, world, conversation, outgoing.template(world.template, PARAMS))
    assert first.to_send
    _execute(world.url, "UPDATE agent_outbound SET status = 'sent' WHERE id = %s", (first.outbound_id,))
    _execute(world.url, "UPDATE channel_template SET status = 'disabled' WHERE id = %s", (world.template,))

    again = _record(engine, world, conversation, outgoing.template(world.template, PARAMS))

    assert again.already_sent and again.outbound_id == first.outbound_id


# -- what is shown -------------------------------------------------------------------------------


def test_neither_a_parameter_the_body_nor_the_customer_is_logged_or_in_a_repr(world, engine, caplog):
    conversation = _held(world)
    [row] = _rows(world.url, "SELECT customer_ref FROM customer_conversation WHERE id = %s", (conversation,))

    # The app's loggers; SQLAlchemy's own would echo every statement's parameters at this level.
    with caplog.at_level(logging.DEBUG, logger="app"):
        results = [
            _record(engine, world, conversation, outgoing.template(world.template, ["Puan\tAminah", "4471"])),
            _record(engine, world, conversation, outgoing.text(BODY, now=NOW), key="k-2"),
            _record(engine, world, conversation, outgoing.template(world.template, PARAMS), key="k-3"),
        ]

    assert [result.refused for result in results] == ["template_params_invalid", "window_closed", None]
    shown = caplog.text + "".join(repr(result) for result in results)
    for secret in ("Aminah", "4471", BODY, row["customer_ref"]):
        assert secret not in shown
