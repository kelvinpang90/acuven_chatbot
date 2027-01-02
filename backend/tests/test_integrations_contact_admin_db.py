"""The contact commands' rules (CHAT-TASK-239) against the migrated database.

DESIGN_CONTACT_FORM.md 7 and 12.11. Each test has two tenants, each with its
web chat channel and shop; details are handed over through the contact store,
their cards written as rows, and what is left is read back with the migration
tests' own connection. The names, numbers and addresses are plainly examples.
"""
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa

from app.integrations import contact_admin, contact_store, contacts
from app.tenancy import db, service
from tests.test_business_systems_migration import action_row, integration_row
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_tenancy_vault import NEW, OLD, keys
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

NOW = datetime(2027, 1, 2, 12, 0)
SENT = datetime(2026, 12, 20, 10, 0)
SLUG = "acuven"
OTHER_SLUG = "other-shop"
ACTOR = "kelvin"
REASON = "Customer asked on 2026-12-31 to delete it, ticket 42"
CONVERSATION_ID = "c0000000-0000-4000-8000-000000000001"
SUBJECT = "member-green-tree"
CAPABILITY = "crm_enquiry"
SUMMARY = "We call 012-3456789 within a day"
RESULT = "Logged, we call 012-3456789"
CHEN = contacts.Contact(
    name="陈小明",
    phone="+60123456789",
    email=None,
    address=contacts.Address(line1="12 Jalan Demo", line2="Taman Contoh", postcode="50450", city="Kuala Lumpur", state="MY-14"),
)
TAN = contacts.Contact(name="Demo Tan", phone=None, email="Tan.Demo@Example.com", address=None)
LIM = contacts.Contact(name="Lim Demo", phone="+6591234567", email="lim@example.com", address=None)


def invocation(number: int) -> str:
    return f"0a1b2c3d-0000-4000-8000-{number:012d}"


@dataclass
class World:
    url: str
    engine: sa.Engine
    # The tenant, integration and channel details are kept under: this tenant's, and another's.
    mine: dict
    other: dict


@pytest.fixture
def world(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    conn = raw(mysql_url)
    try:
        where = []
        for slug, site_key, public_id in (
            (SLUG, "ws_" + "a" * 24, "ig_" + "a" * 24),
            (OTHER_SLUG, "ws_" + "b" * 24, "ig_" + "b" * 24),
        ):
            tenant = insert(conn, "tenant", tenant_row(slug))
            bot = insert(conn, "bot", bot_row(tenant))
            channel = insert(conn, "channel", webchat_row(tenant, bot, site_key))
            integration = insert(conn, "integration", integration_row(tenant, public_id))
            where.append({"tenant_id": tenant, "integration_id": integration, "channel_id": channel})
    finally:
        conn.close()
    engine = db.engine_from_url(mysql_url, feature="the contact command tests")
    try:
        yield World(mysql_url, engine, *where)
    finally:
        engine.dispose()


def hand_over(
    world, contact, number, *, where=None, sent=SENT, ref=None, card="done", key=NEW, subject=SUBJECT,
) -> str:
    """Details written and, unless `sent` is None, handed over; with their card unless `card` is None."""
    where = world.mine if where is None else where
    invocation_id = invocation(number)
    with keys(key), world.engine.begin() as connection:
        contact_store.write_contact(
            connection, **where, conversation_id=CONVERSATION_ID, subject=subject, capability=CAPABILITY,
            invocation_id=invocation_id, contact=contact, now=(sent or NOW) - timedelta(minutes=1),
        )
        if sent is not None:
            contact_store.record_sent(connection, invocation_id, sent)
        if ref is not None:
            contact_store.record_ref(connection, invocation_id, ref)
    if card is not None:
        conn = raw(world.url)
        try:
            insert(conn, "business_action", action_row(
                where["tenant_id"], where["integration_id"], where["channel_id"], invocation_id,
                conversation_id=CONVERSATION_ID, subject=subject, capability=CAPABILITY, risk="write_low",
                status=card, sent_at=None if card == "draft" else sent, address_rule="none",
                summary=SUMMARY, result_text=RESULT, pending_id="P-7",
            ))
        finally:
            conn.close()
    return invocation_id


def _rows(url, query) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(query)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]
    finally:
        conn.close()


def _contacts(world) -> list[str]:
    return [row["invocation_id"] for row in _rows(world.url, "SELECT invocation_id FROM action_contact ORDER BY id")]


def _cards(world) -> dict[str, dict]:
    return {row["invocation_id"]: row for row in _rows(world.url, "SELECT * FROM business_action")}


def _records(world) -> list[dict]:
    rows = _rows(world.url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _find(world, line, slug=SLUG) -> contact_admin.Found:
    with keys(NEW), world.engine.begin() as connection:
        return contact_admin.find(connection, slug=slug, query=contact_admin.read_query(line))


def _show(world, invocation_id, slug=SLUG) -> contact_admin.Shown:
    with keys(NEW), world.engine.begin() as connection:
        return contact_admin.show(
            connection, actor=ACTOR, slug=slug, invocation_id=invocation_id, reason=REASON, now=NOW
        )


def _delete(world, *invocation_ids, slug=SLUG, now=NOW) -> contact_admin.Deleted:
    with keys(NEW), world.engine.begin() as connection:
        return contact_admin.delete(
            connection, actor=ACTOR, slug=slug, invocation_ids=list(invocation_ids), reason=REASON, now=now
        )


# --- find


@pytest.mark.parametrize("written", ["012-345 6789", "+60 12 345 6789", "60123456789", "０１２-３４５ ６７８９"])
def test_find_by_phone_however_it_is_written_lists_it_partly_hidden(world, written):
    found_id = hand_over(world, CHEN, 1)
    hand_over(world, TAN, 2)
    hand_over(world, LIM, 3)

    found = _find(world, f'{{"phone": "{written}"}}')

    [entry] = found.listed
    assert (found.more, found.unreadable) == (0, 0)
    assert (entry.invocation_id, entry.capability, entry.sent_at) == (found_id, CAPABILITY, SENT)
    assert entry.masked == {
        "name": "陈小明",
        "phone": "+60 12 *** 6789",
        "email": None,
        "address": {"postcode": "50450", "city": "Kuala Lumpur", "state": "MY-14"},
    }
    assert "+60123456789" not in repr(found) and "12 Jalan Demo" not in repr(found)


@pytest.mark.parametrize("written", ["tan.demo@example.com", "TAN.DEMO@EXAMPLE.COM", "Tan.Demo@Example.com"])
def test_find_by_email_in_any_case(world, written):
    hand_over(world, CHEN, 1)
    found_id = hand_over(world, TAN, 2)

    [entry] = _find(world, f'{{"email": "{written}"}}').listed

    assert entry.invocation_id == found_id
    assert entry.masked["email"] == "T***@Example.com"


def test_find_by_member_ref_or_invocation_id(world):
    first = hand_over(world, CHEN, 1, ref="ENQ-2027-0001")
    second = hand_over(world, TAN, 2, sent=SENT + timedelta(hours=1), subject="member-blue-sky")
    hand_over(world, LIM, 3, sent=SENT + timedelta(hours=2))

    by_subject = _find(world, '{"subject": "member-green-tree"}').listed
    [by_ref] = _find(world, '{"ref": "ENQ-2027-0001"}').listed
    [by_id] = _find(world, f'{{"invocation_id": "{second}"}}').listed

    assert [entry.invocation_id for entry in by_subject] == [invocation(3), first]
    assert (by_ref.invocation_id, by_ref.ref, by_ref.ref_hidden) == (first, "ENQ-2027-0001", False)
    assert by_id.invocation_id == second
    assert _find(world, '{"ref": "enq-2027-0001"}').listed == ()


def test_find_lists_only_the_tenants_details_handed_over(world):
    hand_over(world, CHEN, 1, sent=None, card="draft")
    hand_over(world, CHEN, 2, where=world.other)
    mine = hand_over(world, CHEN, 3)

    assert [entry.invocation_id for entry in _find(world, '{"phone": "0123456789"}').listed] == [mine]
    assert _find(world, f'{{"invocation_id": "{invocation(1)}"}}').listed == ()
    assert _find(world, f'{{"invocation_id": "{invocation(2)}"}}').listed == ()
    assert [entry.invocation_id for entry in _find(world, '{"phone": "0123456789"}', OTHER_SLUG).listed] == [
        invocation(2)
    ]


def test_find_leaves_out_a_ref_that_holds_the_phone(world):
    hand_over(world, CHEN, 1, ref="CALL-012-345-6789")
    hand_over(world, CHEN, 2, ref="ENQ-2027-0001", sent=SENT + timedelta(hours=1))

    newer, older = _find(world, '{"phone": "0123456789"}').listed

    assert (newer.ref, newer.ref_hidden) == ("ENQ-2027-0001", False)
    assert (older.ref, older.ref_hidden) == (None, True)
    # Found by the very ref, it is still left out.
    [by_ref] = _find(world, '{"ref": "CALL-012-345-6789"}').listed
    assert (by_ref.ref, by_ref.ref_hidden) == (None, True)


@pytest.mark.parametrize("line", ['{"phone": "0123456789"}', '{"subject": "member-green-tree"}'])
def test_find_lists_the_newest_fifty_and_counts_the_rest(world, monkeypatch, line):
    # Opened a few at a time, so that the batches are gone through.
    monkeypatch.setattr(contact_admin, "BATCH", 7)
    for number in range(1, 54):
        hand_over(world, CHEN, number, sent=SENT + timedelta(minutes=number), card=None)

    found = _find(world, line)

    assert len(found.listed) == contact_admin.MAX_LISTED and found.more == 3
    assert [entry.invocation_id for entry in found.listed] == [invocation(number) for number in range(53, 3, -1)]


def test_find_by_phone_skips_and_counts_what_cannot_be_read_and_by_member_lists_it_as_such(world):
    hand_over(world, CHEN, 1, key=OLD, ref="ENQ-2027-0001")
    readable = hand_over(world, CHEN, 2, sent=SENT + timedelta(hours=1))

    by_phone = _find(world, '{"phone": "0123456789"}')
    by_subject = _find(world, '{"subject": "member-green-tree"}')

    assert [entry.invocation_id for entry in by_phone.listed] == [readable]
    assert by_phone.unreadable == 1
    unreadable = by_subject.listed[1]
    assert (unreadable.invocation_id, unreadable.readable, unreadable.masked) == (invocation(1), False, None)
    # Nothing to compare it with: its ref is left out too.
    assert (unreadable.ref, unreadable.ref_hidden) == (None, True)
    assert by_subject.unreadable is None


def test_find_of_a_tenant_not_there_is_refused(world):
    with pytest.raises(service.NotFound, match="no tenant"):
        _find(world, '{"phone": "0123456789"}', "nobody-here")


def test_find_writes_nothing_and_logs_neither_the_phone_nor_the_email_looked_for(world, caplog):
    hand_over(world, CHEN, 1, key=OLD)
    hand_over(world, TAN, 2)
    caplog.set_level(logging.DEBUG, logger="app")
    before = _records(world)

    _find(world, '{"phone": "012-345 6789"}')
    _find(world, '{"email": "tan.demo@example.com"}')

    assert _records(world) == before
    for looked_for in ("6789", "tan.demo", "Tan.Demo"):
        assert looked_for not in caplog.text


# --- show


def test_show_gives_everything_and_records_who_when_which_and_why_alone(world):
    shown_id = hand_over(world, CHEN, 1, ref="ENQ-2027-0001")
    [row_id] = [row["id"] for row in _rows(world.url, "SELECT id FROM action_contact")]

    shown = _show(world, shown_id)

    assert shown.contact == CHEN
    assert (shown.invocation_id, shown.ref, shown.subject, shown.sent_at) == (shown_id, "ENQ-2027-0001", SUBJECT, SENT)
    assert "+60123456789" not in repr(shown)
    [record] = _records(world)
    assert {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id")} == {
        "tenant_id": world.mine["tenant_id"],
        "actor": ACTOR,
        "action": "action_contact.show",
        "target_type": "action_contact",
        "target_id": row_id,
    }
    assert record["created_at"] == NOW
    assert record["changes"] == {"invocation_id": shown_id, "reason": REASON}
    for detail in ("+60123456789", "陈小明", "12 Jalan Demo"):
        assert detail not in str(record)


@pytest.mark.parametrize("which", ["never handed over", "another tenant's", "never made"])
def test_show_of_one_not_handed_over_or_not_the_tenants_says_the_same_and_records_nothing(world, which):
    hand_over(world, CHEN, 1, sent=None, card="draft")
    hand_over(world, CHEN, 2, where=world.other)
    invocation_id = {"never handed over": invocation(1), "another tenant's": invocation(2), "never made": invocation(9)}[
        which
    ]

    with pytest.raises(service.NotFound) as refused:
        _show(world, invocation_id)

    assert str(refused.value) == (
        f"the tenant {SLUG!r} has no contact handed over with the invocation id {invocation_id!r}"
    )
    assert _records(world) == []


def test_show_of_one_that_cannot_be_read_says_so_and_records_nothing(world):
    unreadable = hand_over(world, CHEN, 1, key=OLD)

    with pytest.raises(service.Refused, match="cannot be read"):
        _show(world, unreadable)

    assert _records(world) == []


def test_show_refuses_a_reason_that_could_carry_a_phone_before_reading_anything(world):
    shown_id = hand_over(world, CHEN, 1)

    with keys(NEW), world.engine.begin() as connection:
        with pytest.raises(service.Refused, match="7 digits"):
            contact_admin.show(
                connection, actor=ACTOR, slug=SLUG, invocation_id=shown_id, reason="call 012 345 6789", now=NOW
            )

    assert _records(world) == []


# --- delete


def test_listing_what_delete_would_delete_changes_nothing(world):
    done = hand_over(world, CHEN, 1, ref="CALL-0123456789")
    unknown = hand_over(world, TAN, 2, card="unknown", sent=NOW - timedelta(hours=1))
    before = (_contacts(world), _cards(world), _records(world))

    with keys(NEW), world.engine.begin() as connection:
        planned = contact_admin.plan_delete(connection, slug=SLUG, invocation_ids=[unknown, done], now=NOW)

    assert [(plan.listed.invocation_id, plan.card_status, plan.not_before) for plan in planned] == [
        (unknown, "unknown", NOW + timedelta(hours=22)),
        (done, "done", None),
    ]
    assert planned[1].listed.ref_hidden
    assert (_contacts(world), _cards(world), _records(world)) == before


def test_delete_deletes_each_with_its_cards_texts_alone_and_records_each(world):
    first = hand_over(world, CHEN, 1)
    second = hand_over(world, TAN, 2, card="pending")
    kept = hand_over(world, LIM, 3)
    rows = {row["invocation_id"]: row["id"] for row in _rows(world.url, "SELECT id, invocation_id FROM action_contact")}
    cards_before = _cards(world)

    deleted = _delete(world, second, first, second)

    assert deleted == contact_admin.Deleted((first, second), 2)
    assert _contacts(world) == [kept]
    cards = _cards(world)
    for cleared in (first, second):
        assert (cards[cleared]["summary"], cards[cleared]["result_text"]) == ("", None)
        # Nothing else of the card changes.
        assert {**cards[cleared], "summary": SUMMARY, "result_text": RESULT} == cards_before[cleared]
    assert cards[kept] == cards_before[kept]
    records = _records(world)
    assert [(record["action"], record["target_type"], record["target_id"]) for record in records] == [
        ("action_contact.delete", "action_contact", rows[first]),
        ("action_contact.delete", "action_contact", rows[second]),
    ]
    for record in records:
        assert record["actor"] == ACTOR and record["tenant_id"] == world.mine["tenant_id"]
        for detail in ("+60123456789", "Tan.Demo", "陈小明"):
            assert detail not in str(record)


@pytest.mark.parametrize("status", ["sending", "unknown"])
def test_delete_of_one_that_may_still_be_sent_deletes_none_of_the_run_and_says_when(world, status):
    held = hand_over(world, CHEN, 1, card=status, sent=NOW - timedelta(hours=2))
    free = hand_over(world, TAN, 2)
    before = (_contacts(world), _cards(world))

    with pytest.raises(service.Refused) as refused:
        _delete(world, free, held)

    message = str(refused.value)
    assert message.startswith("nothing was deleted")
    assert f"{held!r} cannot be deleted before {NOW + timedelta(hours=21)}" in message
    assert free not in message
    assert (_contacts(world), _cards(world), _records(world)) == (*before, [])


def test_delete_of_one_unsettled_for_23_hours_or_more_goes_ahead(world):
    late = hand_over(world, CHEN, 1, card="unknown", sent=NOW - timedelta(hours=23))

    assert _delete(world, late).invocation_ids == (late,)
    assert _contacts(world) == []


def test_delete_of_one_whose_card_is_gone_or_that_cannot_be_read_goes_ahead(world):
    gone = hand_over(world, CHEN, 1, card=None)
    unreadable = hand_over(world, TAN, 2, key=OLD)

    deleted = _delete(world, gone, unreadable)

    assert deleted == contact_admin.Deleted((gone, unreadable), 1)
    assert _contacts(world) == []
    assert len(_records(world)) == 2


@pytest.mark.parametrize("which", ["never handed over", "another tenant's"])
def test_delete_of_one_not_handed_over_or_not_the_tenants_deletes_nothing_and_says_no_more(world, which):
    mine = hand_over(world, CHEN, 1)
    hand_over(world, CHEN, 2, sent=None, card="draft")
    hand_over(world, CHEN, 3, where=world.other)
    other = invocation(2) if which == "never handed over" else invocation(3)
    before = (_contacts(world), _cards(world))

    with pytest.raises(service.NotFound) as refused:
        _delete(world, mine, other)

    assert str(refused.value) == f"the tenant {SLUG!r} has no contact handed over with the invocation id {other!r}"
    assert (_contacts(world), _cards(world), _records(world)) == (*before, [])


def test_delete_waits_for_a_card_being_sent_and_then_leaves_it(world):
    # "Confirm" holds the card while it writes it sending and the details sent; delete judges only after.
    being_sent = hand_over(world, CHEN, 1, sent=None, card="draft")
    outcome = {}

    def deleting():
        try:
            _delete(world, being_sent)
        except service.Refused as error:
            outcome["refused"] = str(error)

    with keys(NEW), world.engine.connect() as pressing:
        transaction = pressing.begin()
        pressing.execute(sa.text(
            "SELECT id FROM business_action WHERE invocation_id = :id FOR UPDATE"
        ), {"id": being_sent})
        pressing.execute(sa.text(
            "UPDATE business_action SET status = 'sending', sent_at = :now WHERE invocation_id = :id"
        ), {"id": being_sent, "now": NOW})
        contact_store.record_sent(pressing, being_sent, NOW)
        thread = threading.Thread(target=deleting)
        thread.start()
        time.sleep(1)
        waited = thread.is_alive()
        transaction.commit()
        # Inside the keys: they are the process's, not the thread's.
        thread.join(timeout=30)

    assert waited
    assert "cannot be deleted before" in outcome["refused"]
    assert _contacts(world) == [being_sent]
    assert _cards(world)[being_sent]["summary"] == SUMMARY
