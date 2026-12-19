"""The workbench's replies and takeovers pushed to the CRM, against a database (CHAT-TASK-099).

DESIGN_CRM_LINK.md 0.3 L-10, section 6.4's new events and section 14: on a
channel linked to the CRM, claiming, handing back, a reply that begins a round
and the report that renews it are each one `handover_changed`, a reply Meta
took is one `workbench_reply`, in the order they happen; on a channel not
linked nothing is pushed and nothing read for it.

Every test here is marked `integration` and starts from an empty database
migrated to head as the demo instance, read and written through the app's
runtime engine, with a tenant written straight in: `linked`, a WhatsApp
channel handed over to the workbench and linked to the CRM (it does not
assign, L-5); `plain`, one handed over to the workbench and not linked; a
template on each; 甲 (`jia.tan`, bound to a CRM user), a colleague, and 丁
(`ding.lee`, bound to none), a supervisor. The channels' credentials are
stand-ins, so `resolve.channel_by_id` is stood in for with the channels as
they would be read; Meta is stood in for at `httpx.post`, and never reached;
`crm_events.enqueue` is stood in for, so nothing goes to a CRM. The
customer's records are user_store's, in memory. Numbers and texts are plainly
examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pytest

from app.config import settings
from app.services import crm_events, whatsapp
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import actions, crm_copy, sending, views
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    group_row,
    meta_app_row,
    settings_row,
    template_row,
    tenant_row,
)
from tests.test_workbench_replies_db import _conversation_of, _insert, _messages

pytestmark = pytest.mark.integration

# Claimed, handed back, replied to; reported a moment after.
CLAIMED_AT = datetime(2026, 12, 19, 10, 0, 0, 123000)
HANDED_BACK_AT = CLAIMED_AT + timedelta(seconds=1)
REPLIED_AT = CLAIMED_AT + timedelta(seconds=2)
REPORTED_AT = CLAIMED_AT + timedelta(seconds=5)
MORNING = datetime(2026, 12, 19, 8, 0, 0)
CRM_JIA = "6f1e2d3c-4b5a-4968-8776-5a4b3c2d1e0f"
MESSAGE_ID = "wamid.copy-db-1"
BODY = "Your order 4471 ships tomorrow."
TEMPLATE_BODY = "Hello {{1}}, your order {{2}} ships soon."
FILLED = "Hello Puan Aminah, your order 4471 ships soon."


def _idle() -> timedelta:
    return timedelta(seconds=settings.handover_idle_seconds)


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads and writes."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    linked: resolve.ResolvedChannel
    plain: resolve.ResolvedChannel
    linked_template: int
    plain_template: int
    jia: int
    ding: int


def _found(channel_id: int, tenant: int, number: str, linked: bool) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=channel_id,
        phone_number_id=number,
        status="active",
        tenant_id=tenant,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="token-for-tests",
        app_secret="secret-for-tests",
        handover="workbench",
        crm_linked=linked,
    )


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    linked = _insert(url, "channel", channel_row(tenant, app, "111", handover="workbench", crm_linked=1, status="active"))
    plain = _insert(url, "channel", channel_row(tenant, app, "222", handover="workbench", status="active"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    templates = [
        _insert(url, "channel_template", template_row(channel, "order_update", body=TEMPLATE_BODY, slot_count=2))
        for channel in (linked, plain)
    ]
    jia = _insert(url, "workbench_account", account_row(tenant, "jia.tan", crm_user_ref=CRM_JIA, password_hash=None))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding.lee", role="supervisor"))
    return World(
        url, tenant, _found(linked, tenant, "111", True), _found(plain, tenant, "222", False), *templates, jia, ding
    )


@pytest.fixture
def crm(world):
    """What is queued for the CRM, in order with Meta's answers; the channel lookups and the CRM user reads, spied on."""
    order = []
    events = []
    channels = {world.linked.id: world.linked, world.plain.id: world.plain}

    def enqueue(event_type, who, **kwargs):
        order.append(event_type)
        events.append({"type": event_type, "who": who, "turn": resolve.turn_channel(), **kwargs})

    def meta_answers(*args, **kwargs):
        order.append("meta")
        content = {"messaging_product": "whatsapp", "messages": [{"id": MESSAGE_ID}]}
        return httpx.Response(200, json=content, request=httpx.Request("POST", args[0]))

    with patch.object(crm_events, "enqueue", Mock(side_effect=enqueue)) as queued, \
            patch.object(whatsapp.httpx, "post", Mock(side_effect=meta_answers)) as meta, \
            patch.object(resolve, "channel_by_id", Mock(side_effect=channels.get)) as found, \
            patch.object(crm_copy, "user_ref", Mock(wraps=crm_copy.user_ref)) as user_ref, \
            patch.object(sending, "_now", Mock(return_value=REPORTED_AT)):
        yield {"order": order, "events": events, "enqueue": queued, "meta": meta, "found": found, "user_ref": user_ref}


_refs = iter(range(60990000001, 60999999999))


def _conversation(world: World, channel: resolve.ResolvedChannel, *, owner=None) -> int:
    row = conversation_row(
        world.tenant, channel.id, str(next(_refs)), crm_owner_ref=owner, last_customer_message_at=MORNING,
        updated_at=MORNING,
    )
    return _insert(world.url, "customer_conversation", row)


def _viewer(world: World, account: int) -> views.Viewer:
    return views.Viewer(world.tenant, account, "supervisor" if account == world.ding else "agent")


def _state(row: dict, at: datetime) -> dict:
    """The row's takeover as the CRM should be told it at `at`."""
    if row["state"] != "ai" and row["expires_at"] > at:
        return {"active": True, "expires_at": crm_events.utc(row["expires_at"].timestamp())}
    return {"active": False, "expires_at": None}


def test_claiming_handing_back_and_replying_push_each_change_in_order(world, crm):
    conversation = _conversation(world, world.linked)
    supervisor = _viewer(world, world.ding)
    ref = _conversation_of(world.url, conversation)["customer_ref"]

    assert actions.claim(supervisor, conversation, now=CLAIMED_AT).done
    claimed = _conversation_of(world.url, conversation)
    assert actions.handback(supervisor, conversation, now=HANDED_BACK_AT).done
    handed_back = _conversation_of(world.url, conversation)
    assert sending.reply_text(supervisor, conversation, idempotency_key="k-1", text=BODY, now=REPLIED_AT).status == "sent"
    replied = _conversation_of(world.url, conversation)

    assert crm["order"] == [
        "handover_changed", "handover_changed", "handover_changed", "meta", "workbench_reply", "handover_changed"
    ]
    claim, hand_back, begun, reply, renewed = crm["events"]
    assert (claim["occurred_at"], claim["handover"]) == (CLAIMED_AT.timestamp(), _state(claimed, CLAIMED_AT))
    assert claim["handover"]["active"] is True
    assert claim["handover"]["expires_at"] == crm_events.utc((CLAIMED_AT + _idle()).timestamp())
    assert (hand_back["occurred_at"], hand_back["handover"]) == (
        HANDED_BACK_AT.timestamp(), {"active": False, "expires_at": None}
    )
    assert _state(handed_back, HANDED_BACK_AT) == hand_back["handover"]
    assert (begun["occurred_at"], begun["handover"]) == (
        REPLIED_AT.timestamp(), {"active": True, "expires_at": crm_events.utc((REPLIED_AT + _idle()).timestamp())}
    )
    assert (renewed["occurred_at"], renewed["handover"]) == (REPORTED_AT.timestamp(), _state(replied, REPORTED_AT))
    assert replied["expires_at"] == REPORTED_AT + _idle()

    [message] = _messages(world.url, conversation)
    assert reply["message"] == {"wa_message_id": MESSAGE_ID, "body": message["content"]}
    assert message["content"] == BODY
    # A supervisor bound to no CRM user.
    assert reply["crm_user_ref"] is None
    assert "template" not in reply
    assert reply["occurred_at"] == REPORTED_AT.timestamp()
    for event in crm["events"]:
        assert event["turn"] == world.linked
        assert event["key_id"] == ref
        assert "ding" not in repr({key: value for key, value in event.items() if key != "turn"})


def test_a_template_from_a_bound_colleague_carries_their_crm_user_and_the_filled_text(world, crm):
    conversation = _conversation(world, world.linked, owner=CRM_JIA)

    delivery = sending.send_template(
        _viewer(world, world.jia), conversation, idempotency_key="k-1", template_id=world.linked_template,
        params=[" Puan Aminah ", "4471"], now=REPLIED_AT,
    )

    assert delivery.status == "sent"
    [reply] = [event for event in crm["events"] if event["type"] == "workbench_reply"]
    [message] = _messages(world.url, conversation)
    assert reply["message"] == {"wa_message_id": MESSAGE_ID, "body": FILLED}
    assert message["content"] == FILLED
    assert reply["template"] == {"name": "order_update", "language": "en"}
    assert reply["crm_user_ref"] == CRM_JIA
    assert "jia" not in repr({key: value for key, value in reply.items() if key not in ("turn", "crm_user_ref")})


def test_what_is_refused_or_changes_no_takeover_is_not_pushed(world, crm):
    conversation = _conversation(world, world.linked)
    not_theirs = _conversation(world, world.linked, owner="crm-someone-else")
    supervisor = _viewer(world, world.ding)

    # Nothing to hand back; one the colleague does not see.
    assert actions.handback(supervisor, conversation, now=CLAIMED_AT).refused == "no_round"
    assert actions.claim(_viewer(world, world.jia), not_theirs, now=CLAIMED_AT).refused == "conversation_not_found"
    assert crm["events"] == []

    # The same key again, once it was sent: nothing sent, nothing pushed.
    first = sending.reply_text(supervisor, conversation, idempotency_key="k-1", text=BODY, now=REPLIED_AT)
    pushed = len(crm["events"])
    again = sending.reply_text(supervisor, conversation, idempotency_key="k-1", text=BODY, now=REPLIED_AT)

    assert (first.status, again.sent_before) == ("sent", True)
    assert len(crm["events"]) == pushed
    assert crm["meta"].call_count == 1


def test_a_channel_not_linked_pushes_nothing_and_reads_nothing_for_it(world, crm):
    conversation = _conversation(world, world.plain)
    supervisor = _viewer(world, world.ding)

    assert actions.claim(supervisor, conversation, now=CLAIMED_AT).done
    assert actions.handback(supervisor, conversation, now=HANDED_BACK_AT).done
    assert sending.reply_text(supervisor, conversation, idempotency_key="k-1", text=BODY, now=REPLIED_AT).status == "sent"
    assert sending.send_template(
        supervisor, conversation, idempotency_key="k-2", template_id=world.plain_template, params=["Aminah", "4471"],
        now=REPLIED_AT,
    ).status == "sent"

    crm["enqueue"].assert_not_called()
    crm["user_ref"].assert_not_called()
    # The channel was looked up to send on, once per message, and for nothing else.
    assert crm["found"].call_count == 2
    assert _conversation_of(world.url, conversation)["crm_pushed"] == 0


def test_a_queue_that_raises_changes_nothing_of_the_operations_or_the_reply(world, crm):
    conversation = _conversation(world, world.linked)
    supervisor = _viewer(world, world.ding)
    crm["enqueue"].side_effect = RuntimeError("the queue is gone")

    assert actions.claim(supervisor, conversation, now=CLAIMED_AT).done
    delivery = sending.reply_text(supervisor, conversation, idempotency_key="k-1", text=BODY, now=REPLIED_AT)

    assert delivery.status == "sent"
    assert [message["content"] for message in _messages(world.url, conversation)] == [BODY]
    assert _conversation_of(world.url, conversation)["state"] == "human"
