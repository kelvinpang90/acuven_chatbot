"""Who sees and acts on a conversation of a channel linked to the CRM, against a database (CHAT-TASK-095).

DESIGN_CRM_LINK.md 0.3 L-4 and section 6.3: on a linked channel a supervisor
sees and acts on every conversation, a colleague only on those whose
`crm_owner_ref` is their own `crm_user_ref`; one not seen is not there. The
reads (`views.visible`, the list, the detail, the templates and the changes)
and the operations (`operations.in_reach` under the locks: claiming,
transferring, assigning, transferring to a group, handing back, and
`replies.record`) go by the same rule, the operations by the owner at the
moment they lock.

Every test here is marked `integration` and starts from an empty database
migrated to head as the demo instance, with the tenants written straight in:

- the first tenant, its default handover the CRM inbox, with its settings
  row: `linked`, a WhatsApp channel handed over to the workbench and linked to
  the CRM (it does not assign, L-5); `plain`, one handed over to the workbench
  and not linked (nor assigning); the group Sales; 甲 (`jia`, bound to
  `crm-jia`) and 乙 (`yi`, bound to `crm-yi`), colleagues; 丙 (`bing`), a
  colleague bound to nothing; 丁 (`ding`), a supervisor bound to nothing;
- another tenant with a linked channel of its own and 王 (`wang`), a
  colleague bound to `crm-jia` too.

Numbers and texts are plainly examples. The integration tests run in CI's
integration job (see conftest's `mysql_url`).
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import desk, operations, outgoing, replies, views
from tests.test_migrations import (
    account_row,
    at_head,
    channel_row,
    conversation_row,
    group_row,
    insert,
    meta_app_row,
    raw,
    settings_row,
    template_row,
    tenant_row,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 19, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 19, 10, 0, 0, 123000)
MORNING = datetime(2026, 12, 19, 8, 0, 0)
LATER = NOW + timedelta(seconds=5)
# Far enough back that the changes give everything.
LONG_AGO = datetime(1000, 1, 2)
AUDIT_ID = "7b0c8a52-6f7e-4c43-9d2e-0a8f4f1b2c3d"
BOT_ID = "retail"
JIA_REF = "crm-jia"
YI_REF = "crm-yi"
STRAY_REF = "crm-nobody"
BODY = "Your order 4471 ships tomorrow."


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head, which the runtime engine reads."""
    at_head(monkeypatch, mysql_url, "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@pytest.fixture
def engine(database):
    engine = tenancy_db.engine_from_url(database, feature="the CRM scope tests")
    yield engine
    engine.dispose()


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


def _written(url) -> dict:
    """What an operation or a reply could write: the conversations, the replies, the records, the messages."""
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in ("customer_conversation", "agent_outbound", "assignment_event", "chat_messages")
    }


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    linked: int
    plain: int
    sales: int
    template: int
    jia: int
    yi: int
    bing: int
    ding: int
    other_tenant: int
    other_linked: int
    wang: int


def _bound(tenant: int, username: str, ref: str, **values) -> dict:
    return account_row(tenant, username, crm_user_ref=ref, password_hash=None, **values)


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("first-example", default_handover="crm_inbox"))
    app = _insert(url, "meta_app", meta_app_row())
    linked = _insert(
        url, "channel", channel_row(tenant, app, "111", display_number="60111000111", handover="workbench", crm_linked=1)
    )
    plain = _insert(url, "channel", channel_row(tenant, app, "222", display_number="60111000222", handover="workbench"))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant, default_group_id=sales))
    template = _insert(url, "channel_template", template_row(linked))
    jia = _insert(url, "workbench_account", _bound(tenant, "jia", JIA_REF))
    yi = _insert(url, "workbench_account", _bound(tenant, "yi", YI_REF))
    bing = _insert(url, "workbench_account", account_row(tenant, "bing"))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))

    other_tenant = _insert(url, "tenant", tenant_row("other-example", default_handover="crm_inbox"))
    other_linked = _insert(url, "channel", channel_row(other_tenant, app, "333", handover="workbench", crm_linked=1))
    _insert(url, "assignment_settings", settings_row(other_tenant))
    wang = _insert(url, "workbench_account", _bound(other_tenant, "wang", JIA_REF))
    return World(url, tenant, linked, plain, sales, template, jia, yi, bing, ding, other_tenant, other_linked, wang)


_refs = iter(range(60950000001, 60959999999))


def _conversation(world: World, *, channel=None, tenant=None, owner=None, **values) -> int:
    row = conversation_row(
        world.tenant if tenant is None else tenant,
        world.linked if channel is None else channel,
        str(next(_refs)),
        crm_owner_ref=owner,
        last_customer_message_at=MORNING,
        updated_at=MORNING,
        **values,
    )
    return _insert(world.url, "customer_conversation", row)


def _in_a_round(world: World, **values) -> int:
    """A round going on, begun on the workbench, with no assignment: the channel does not assign."""
    round_ = {
        "state": "human",
        "via": "workbench",
        "since": MORNING,
        "last_human_at": MORNING,
        "expires_at": NOW_MS + timedelta(hours=1),
        "round_no": 1,
    }
    return _conversation(world, **{**round_, **values})


def _set_owner(world: World, conversation: int, owner: str | None) -> None:
    _execute(world.url, "UPDATE customer_conversation SET crm_owner_ref = %s WHERE id = %s", (owner, conversation))


def _set_role(world: World, account: int, role: str) -> None:
    _execute(world.url, "UPDATE workbench_account SET role = %s WHERE id = %s", (role, account))


def _viewer(world: World, account: int, role: str = "agent", tenant: int | None = None) -> views.Viewer:
    return views.Viewer(world.tenant if tenant is None else tenant, account, role)


def _listed(viewer: views.Viewer) -> set[int]:
    return {summary.id for summary in views.conversations(viewer, now=NOW).conversations}


def _changed(viewer: views.Viewer) -> set[int]:
    return {summary.id for summary in desk.changes(viewer, since=LONG_AGO, now=NOW).conversations}


def _sees(viewer: views.Viewer, conversation: int) -> bool:
    """Whether every read sees it alike; a read that disagrees fails the test."""
    detail = views.conversation(viewer, conversation, now=NOW)
    summary = views.one(viewer, conversation, now=NOW)
    found = views.templates(viewer, conversation, now=NOW)
    answers = {
        detail is not None,
        summary is not None,
        found is not None,
        conversation in _listed(viewer),
        conversation in _changed(viewer),
    }
    assert len(answers) == 1, "the reads disagree on whether it is seen"
    return answers.pop()


def _claim(engine, world: World, conversation: int, actor: int, tenant=None):
    tenant = world.tenant if tenant is None else tenant
    return operations.claim(engine, tenant_id=tenant, conversation_id=conversation, actor_id=actor, now=NOW)


def _handback(engine, world: World, conversation: int, actor: int):
    return operations.handback(engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=actor, now=NOW)


def _record(engine, world: World, conversation: int, account: int, key="k-1", **values):
    arguments = {"body": BODY, **values}
    return replies.record(
        engine,
        tenant_id=world.tenant,
        conversation_id=conversation,
        account_id=account,
        idempotency_key=key,
        now=NOW,
        **arguments,
    )


def _report(engine, world: World, recorded: replies.Recorded, outcome=replies.SENT):
    return replies.report(
        engine,
        tenant_id=world.tenant,
        outbound_id=recorded.outbound_id,
        created_at=recorded.created_at,
        assignee_id=recorded.assignee_id,
        assigned_at=recorded.assigned_at,
        outcome=outcome,
        now=LATER,
        audit_conversation_id=AUDIT_ID,
        bot_id=BOT_ID,
    )


def _not_found(result) -> None:
    """Refused as not there: and nothing in it says who has the conversation."""
    assert result.refused == operations.CONVERSATION_NOT_FOUND
    assert result.before is None and result.after is None
    assert result.assignee_id is None


# -- the reads ---------------------------------------------------------------------------------


def test_on_a_linked_channel_each_sees_as_the_owner_says(world):
    mine = _conversation(world, owner=JIA_REF)
    theirs = _conversation(world, owner=YI_REF)
    unknown = _conversation(world)
    stray = _conversation(world, owner=STRAY_REF)
    cased = _conversation(world, owner=JIA_REF.upper())
    every = {mine, theirs, unknown, stray, cased}

    jia, yi = _viewer(world, world.jia), _viewer(world, world.yi)
    bing, ding = _viewer(world, world.bing), _viewer(world, world.ding, "supervisor")
    seen = {
        jia: {mine},
        yi: {theirs},
        bing: set(),
        ding: every,
    }
    for viewer, expected in seen.items():
        assert {conversation for conversation in every if _sees(viewer, conversation)} == expected
        assert _listed(viewer) == expected
    # What one sees has the channel's templates.
    assert [template.id for template in views.templates(jia, mine, now=NOW)] == [world.template]


def test_the_channels_to_filter_by_are_not_narrowed(world):
    theirs = _conversation(world, owner=YI_REF)
    for viewer, expected in (
        (_viewer(world, world.jia), set()),
        (_viewer(world, world.bing), set()),
        (_viewer(world, world.ding, "supervisor"), {theirs}),
    ):
        listed = views.conversations(viewer, now=NOW)
        assert {summary.id for summary in listed.conversations} == expected
        assert [channel.id for channel in listed.channels] == [world.linked, world.plain]
        assert [group.id for group in listed.groups] == [world.sales]


def test_a_channel_not_linked_is_seen_by_everyone_as_before(world):
    owned = _conversation(world, channel=world.plain, owner=YI_REF)
    unowned = _conversation(world, channel=world.plain)
    for account, role in ((world.jia, "agent"), (world.bing, "agent"), (world.ding, "supervisor")):
        viewer = _viewer(world, account, role)
        assert _sees(viewer, owned) and _sees(viewer, unowned)


def test_another_tenants_colleague_bound_to_the_same_crm_user_sees_none_of_this_tenants(world):
    here = _conversation(world, owner=JIA_REF)
    there = _conversation(world, tenant=world.other_tenant, channel=world.other_linked, owner=JIA_REF)
    wang = _viewer(world, world.wang, tenant=world.other_tenant)
    jia = _viewer(world, world.jia)

    assert not _sees(wang, here)
    assert _sees(wang, there)
    assert _listed(wang) == {there}
    assert not _sees(jia, there)
    assert _listed(jia) == {here}


def test_a_viewer_whose_account_is_made_a_supervisor_sees_all_at_once_and_is_narrowed_again_at_once(world):
    mine = _conversation(world, owner=JIA_REF)
    theirs = _conversation(world, owner=YI_REF)
    unknown = _conversation(world)
    # The same Viewer throughout, as the session gives it: no new login.
    jia = _viewer(world, world.jia)
    assert _listed(jia) == {mine}

    _set_role(world, world.jia, "supervisor")
    assert _listed(jia) == {mine, theirs, unknown}
    assert _sees(jia, theirs) and _sees(jia, unknown)

    _set_role(world, world.jia, "agent")
    assert _listed(jia) == {mine}
    assert not _sees(jia, theirs) and not _sees(jia, unknown)


def test_a_new_owner_is_seen_at_the_next_read(world):
    conversation = _conversation(world, owner=JIA_REF)
    jia, yi = _viewer(world, world.jia), _viewer(world, world.yi)
    assert _sees(jia, conversation) and not _sees(yi, conversation)

    _set_owner(world, conversation, YI_REF)
    assert not _sees(jia, conversation) and _sees(yi, conversation)


# -- the operations ----------------------------------------------------------------------------


def test_an_owner_who_changed_after_the_read_is_not_there_to_claim_hand_back_or_reply_to(engine, world):
    waiting = _conversation(world, owner=JIA_REF)
    going = _in_a_round(world, owner=JIA_REF)
    jia = _viewer(world, world.jia)
    for conversation in (waiting, going):
        assert views.one(jia, conversation, now=NOW) is not None
        _set_owner(world, conversation, YI_REF)
    before = _written(world.url)

    _not_found(_claim(engine, world, waiting, world.jia))
    _not_found(_handback(engine, world, going, world.jia))
    for conversation in (waiting, going):
        recorded = _record(engine, world, conversation, world.jia)
        assert recorded.refused == replies.CONVERSATION_NOT_FOUND and recorded.outbound_id is None
        assert recorded.assignee_id is None and recorded.before is None
        template = outgoing.template(world.template, ["Aminah"])
        sent = _record(engine, world, conversation, world.jia, key="k-template", body=None, prepare=template)
        assert sent.refused == replies.CONVERSATION_NOT_FOUND and sent.send is None

    assert _written(world.url) == before


def test_on_a_linked_channel_a_colleague_with_no_crm_user_or_no_owner_cannot_act(engine, world):
    unknown = _in_a_round(world)
    stray = _in_a_round(world, owner=STRAY_REF)
    owned = _in_a_round(world, owner=JIA_REF)
    before = _written(world.url)

    for conversation in (unknown, stray, owned):
        _not_found(_claim(engine, world, conversation, world.bing))
        assert _record(engine, world, conversation, world.bing).refused == replies.CONVERSATION_NOT_FOUND
    for conversation in (unknown, stray):
        _not_found(_claim(engine, world, conversation, world.jia))
        _not_found(_handback(engine, world, conversation, world.jia))

    assert _written(world.url) == before


def test_transferring_assigning_and_to_a_group_are_not_there_unseen_and_not_assigning_seen(engine, world):
    unseen = _conversation(world, owner=YI_REF)
    seen = _conversation(world, owner=JIA_REF)
    common = {"tenant_id": world.tenant, "now": NOW}
    before = _written(world.url)

    for actor, conversation, expected in (
        (world.jia, unseen, operations.CONVERSATION_NOT_FOUND),
        (world.jia, seen, operations.NOT_ASSIGNING),
        (world.ding, unseen, operations.NOT_ASSIGNING),
    ):
        for result in (
            operations.transfer(engine, conversation_id=conversation, actor_id=actor, target_id=world.yi, **common),
            operations.assign(engine, conversation_id=conversation, actor_id=actor, target_id=world.yi, **common),
            operations.transfer_to_group(
                engine, conversation_id=conversation, actor_id=actor, group_id=world.sales, **common
            ),
        ):
            assert result.refused == expected
            if expected == operations.CONVERSATION_NOT_FOUND:
                _not_found(result)

    assert _written(world.url) == before


def test_a_supervisor_claims_replies_to_and_hands_back_any_of_them(engine, world):
    for owner in (YI_REF, None, STRAY_REF):
        conversation = _conversation(world, owner=owner)
        claimed = _claim(engine, world, conversation, world.ding)
        assert claimed.done and claimed.after["state"] == "human"

        recorded = _record(engine, world, conversation, world.ding, key=f"k-{conversation}")
        assert recorded.to_send
        assert _report(engine, world, recorded).status == replies.SENT

        handed = _handback(engine, world, conversation, world.ding)
        assert handed.done and handed.after["state"] == "ai"


def test_the_owner_acts_as_on_any_channel_that_does_not_assign(engine, world):
    conversation = _conversation(world, owner=JIA_REF)
    claimed = _claim(engine, world, conversation, world.jia)
    assert claimed.done and claimed.after["state"] == "human"
    template = outgoing.template(world.template, ["Aminah"])
    recorded = _record(engine, world, conversation, world.jia, body=None, prepare=template)
    assert recorded.to_send and recorded.send.name == "agent_followup"
    assert _handback(engine, world, conversation, world.jia).done


def test_a_channel_not_linked_is_acted_on_by_anyone_as_before(engine, world):
    conversation = _conversation(world, channel=world.plain, owner=YI_REF)
    claimed = _claim(engine, world, conversation, world.bing)
    assert claimed.done and claimed.after["state"] == "human"
    recorded = _record(engine, world, conversation, world.jia)
    assert recorded.to_send
    common = {"tenant_id": world.tenant, "conversation_id": conversation, "actor_id": world.bing, "now": NOW}
    assert operations.transfer(engine, target_id=world.yi, **common).refused == operations.NOT_ASSIGNING
    assert operations.transfer_to_group(engine, group_id=world.sales, **common).refused == operations.NOT_ASSIGNING
    assert _handback(engine, world, conversation, world.bing).done


def test_another_tenants_colleague_bound_to_the_same_crm_user_cannot_act_here(engine, world):
    here = _conversation(world, owner=JIA_REF)
    before = _written(world.url)
    _not_found(_claim(engine, world, here, world.wang, tenant=world.other_tenant))
    recorded = replies.record(
        engine,
        tenant_id=world.other_tenant,
        conversation_id=here,
        account_id=world.wang,
        idempotency_key="k-1",
        body=BODY,
        now=NOW,
    )
    assert recorded.refused == replies.CONVERSATION_NOT_FOUND
    assert _written(world.url) == before


def test_an_operator_who_is_no_account_of_the_tenants_is_still_actor_not_found(engine, world):
    conversation = _in_a_round(world, owner=JIA_REF)
    assert _claim(engine, world, conversation, world.wang).refused == operations.ACTOR_NOT_FOUND
    assert _record(engine, world, conversation, world.wang).refused == replies.ACTOR_NOT_FOUND


# -- a reply kept, then the owner changed ------------------------------------------------------


def test_a_reply_kept_before_the_owner_changed_is_reported_and_then_no_key_reaches_it(engine, world):
    conversation = _conversation(world, owner=JIA_REF)
    recorded = _record(engine, world, conversation, world.jia, key="k-1")
    assert recorded.to_send

    _set_owner(world, conversation, YI_REF)
    reported = _report(engine, world, recorded)
    assert reported.done and reported.status == replies.SENT and reported.message_id is not None
    [message] = _rows(world.url, "SELECT * FROM chat_messages WHERE id = %s", (reported.message_id,))
    assert (message["content"], message["agent_account_id"], message["source"]) == (BODY, world.jia, "workbench")
    [reply] = _rows(world.url, "SELECT status FROM agent_outbound WHERE id = %s", (recorded.outbound_id,))
    assert reply["status"] == replies.SENT

    before = _written(world.url)
    for key in ("k-1", "k-2"):
        again = _record(engine, world, conversation, world.jia, key=key)
        assert again.refused == replies.CONVERSATION_NOT_FOUND and again.outbound_id is None
    assert _written(world.url) == before
    # The new owner replies as before.
    assert _record(engine, world, conversation, world.yi, key="k-3").to_send


def test_a_reply_refused_by_meta_after_the_owner_changed_is_written_as_failed(engine, world):
    conversation = _conversation(world, owner=JIA_REF)
    recorded = _record(engine, world, conversation, world.jia)
    _set_owner(world, conversation, None)
    reported = _report(engine, world, recorded, outcome=replies.REJECTED)
    assert reported.done and reported.status == replies.FAILED and reported.changed
    # Sent again with the same key: no longer theirs.
    assert _record(engine, world, conversation, world.jia).refused == replies.CONVERSATION_NOT_FOUND


# -- what a refusal shows ----------------------------------------------------------------------


def test_a_refusal_and_the_log_name_neither_the_owner_nor_the_customer(engine, world, caplog):
    conversation = _in_a_round(world, owner=YI_REF)
    customer = _rows(world.url, "SELECT customer_ref FROM customer_conversation WHERE id = %s", (conversation,))[0][
        "customer_ref"
    ]
    with caplog.at_level(logging.DEBUG):
        results = [
            _claim(engine, world, conversation, world.jia),
            _handback(engine, world, conversation, world.jia),
            operations.transfer(
                engine, tenant_id=world.tenant, conversation_id=conversation, actor_id=world.jia, target_id=world.yi,
                now=NOW,
            ),
            _record(engine, world, conversation, world.jia),
        ]
    shown = caplog.text + "".join(repr(result) for result in results)
    for result in results:
        assert result.refused == operations.CONVERSATION_NOT_FOUND
    assert YI_REF not in shown and customer not in shown
