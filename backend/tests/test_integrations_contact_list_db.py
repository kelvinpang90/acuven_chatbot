"""A form's card in the window's list, against a database (CHAT-TASK-237).

DESIGN_CONTACT_FORM.md 7's "for the window", 8's four fields of the card and
12.9's last paragraphs: a `form` is listed with the seconds it has left and
its `brief`; a form's card has its address rule, its details in full with
their version, and the business system's `ref`; details that cannot be read
leave that card alone without them and unable to be checked again, and
nothing is written; a card with no form is listed as before.

Every test here is marked `integration` and starts from
test_integrations_contact_actions_db.py's world: a database migrated to head
as the demo instance, the shop's enquiry (a contact role) and its refund (no
form) opened and listed by the bot.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
from datetime import timedelta
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import actions, contact_store, contacts
from app.integrations import service as integrations
from tests.test_integrations_actions_db import (
    CONVERSATION,
    MEMBER,
    OTHER_CONVERSATION,
    _cards,
    _list,
    _make,
    _put,
    anonymous,
    member,
)
from tests.test_integrations_capabilities_db import ENQUIRY_NAME, REFUND, REFUND_NAME, _bot, _contact_ready
from tests.test_integrations_contact_actions_db import (
    ANSWERED,
    FIRM,
    FORM_ENDS,
    SUMMARY,
    X,
    _asks,
    _drafted,
    _formed,
    _kept,
    _missing,
    _unreadable,
)
from tests.test_integrations_service_db import NOW, _world, keys

pytestmark = pytest.mark.integration

GIVEN = {
    "preferred_time": "Saturday morning", "area": "", "details": "Water under the kitchen sink", "topic": "A leak",
    "reference": "WX-100",
}
BRIEF = "A leak\nWater under the kitchen sink\nWX-100\nSaturday morning"
Z = contacts.Contact(
    name="陈小明", phone="+60123456789", email=None,
    address=contacts.Address(line1="12 Jalan Bunga", line2=None, postcode="47300", city="Petaling Jaya",
                             state="MY-10"),
)
THIRD_CONVERSATION = "c0ffee00-0000-4000-8000-000000000003"
SENT = NOW - timedelta(minutes=1)


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


@pytest.fixture
def shop(world):
    return _contact_ready(world, FIRM, REFUND)


def _handed_over(world, shop, *, ref="ENQ-1", conversation=CONVERSATION) -> str:
    """A form's card sent a minute ago and not yet answered, its details kept as sent, with `ref` if given."""
    invocation_id = _put(world, shop, "unknown", sent_at=SENT, capability=ENQUIRY_NAME, address_rule="none",
                         conversation=conversation)
    with world.engine.begin() as connection:
        contact_store.write_contact(
            connection, tenant_id=world.tenant, integration_id=shop.id, channel_id=world.channel,
            conversation_id=conversation, subject=MEMBER, capability=ENQUIRY_NAME, invocation_id=invocation_id,
            contact=X, now=SENT,
        )
        contact_store.record_sent(connection, invocation_id, SENT)
        if ref is not None:
            contact_store.record_ref(connection, invocation_id, ref)
    return invocation_id


def _by_id(shown) -> dict[str, actions.Shown]:
    return {card.invocation_id: card for card in shown}


# --- the form and the draft


def test_a_form_is_listed_with_its_seconds_left_its_brief_and_no_details(world, shop, caplog):
    form = _formed(world, member(world), input=GIVEN)
    caplog.set_level(logging.WARNING)
    caplog.clear()

    [listed] = _list(world, member(world), now=NOW + timedelta(seconds=1))

    assert listed == actions.Shown(
        form.invocation_id, "form", None, "", None, 1799, False, True, False, form="none", brief=BRIEF,
    )
    # No details kept yet: that is as it should be, and not logged.
    assert [record for record in caplog.records if record.name.startswith("app.")] == []


def test_a_form_at_its_expiry_is_listed_expired_for_30_minutes_with_no_brief(world, shop):
    form = _formed(world, anonymous(world), input=GIVEN)

    [expired] = _list(world, anonymous(world), now=FORM_ENDS)

    assert expired == actions.Shown(form.invocation_id, "expired", None, "", None, None, False, False, False,
                                    form="none")
    assert _list(world, anonymous(world), now=FORM_ENDS + timedelta(minutes=30)) == []


def test_a_draft_carries_each_of_the_details_in_full_with_their_version_and_no_brief(world):
    _contact_ready(world, _asks("optional"), REFUND)
    invocation_id, version = _drafted(world, member(world), contact=Z)

    [listed] = _list(world, member(world), now=ANSWERED + timedelta(seconds=1))

    assert listed == actions.Shown(
        invocation_id, "draft", None, SUMMARY, None, 599, False, True, False, form="optional", contact=Z,
        version=version,
    )
    # Every field as it was kept, the phone as it is stored; those not filled in are None.
    assert (listed.contact.name, listed.contact.phone, listed.contact.email) == ("陈小明", "+60123456789", None)
    assert listed.contact.address == Z.address and listed.contact.address.line2 is None


def test_a_card_handed_over_has_its_ref_and_can_be_checked_again(world, shop):
    invocation_id = _handed_over(world, shop)

    [listed] = _list(world, member(world))

    assert (listed.status, listed.form, listed.brief, listed.ref, listed.can_recheck) == (
        "unknown", "none", None, "ENQ-1", True
    )
    assert listed.contact == X and listed.version == _version(world, invocation_id)


def _version(world, invocation_id) -> str:
    with world.engine.connect() as connection:
        return contact_store.read_contact(connection, invocation_id).version


def test_the_flows_card_has_the_details_only_when_given_the_connection(world, shop):
    invocation_id, version = _drafted(world, member(world))
    at = ANSWERED + timedelta(seconds=1)

    with world.engine.connect() as connection:
        card = actions.read_card(connection, invocation_id=invocation_id, who=member(world), bot_id=_bot(world),
                                 now=at)
        read = actions.shown(card, at, connection)
    alone = actions.shown(card, at)

    assert (read.contact, read.version, read.form) == (X, version, "none")
    assert (alone.contact, alone.version, alone.form) == (None, None, "none")
    assert read == _by_id(_list(world, member(world), now=at))[invocation_id]


# --- details that cannot be read


def test_one_card_whose_details_cannot_be_read_has_none_and_leaves_the_others_as_they_are(world, shop, caplog):
    good = _handed_over(world, shop, ref="ENQ-1")
    spoilt = _handed_over(world, shop, ref="ENQ-2", conversation=OTHER_CONVERSATION)
    gone = _handed_over(world, shop, ref=None, conversation=THIRD_CONVERSATION)
    _unreadable(world, spoilt)
    _missing(world, gone)
    refund = _make(world, member(world), name=REFUND_NAME).card
    before, kept = _cards(world), _kept(world)
    caplog.set_level(logging.WARNING)
    caplog.clear()

    shown = _by_id(_list(world, member(world)))

    assert (shown[good].contact, shown[good].ref, shown[good].can_recheck) == (X, "ENQ-1", True)
    # Unreadable: no details and no checking again, but its ref, which needs no key.
    assert (shown[spoilt].contact, shown[spoilt].version, shown[spoilt].ref, shown[spoilt].can_recheck) == (
        None, None, "ENQ-2", False
    )
    assert (shown[gone].contact, shown[gone].version, shown[gone].ref, shown[gone].can_recheck) == (
        None, None, None, False
    )
    for invocation_id in (spoilt, gone):
        assert (shown[invocation_id].status, shown[invocation_id].form) == ("unknown", "none")
    assert shown[refund.invocation_id].status == "draft" and shown[refund.invocation_id].form is None
    assert _cards(world) == before and _kept(world) == kept
    said = [record.getMessage() for record in caplog.records if record.name.startswith("app.")]
    assert said == [
        f"contact of the invocation {spoilt}: unreadable",
        f"business action {gone}: unknown, its contact details are missing",
    ]


def test_with_the_key_setting_gone_the_list_answers_and_no_status_changes(world, shop):
    drafted, _ = _drafted(world, member(world))
    sent = _handed_over(world, shop, conversation=OTHER_CONVERSATION)
    before, kept = _cards(world), _kept(world)
    at = ANSWERED + timedelta(seconds=1)

    with patch.multiple(settings, chatbot_secrets_key="", chatbot_secrets_key_previous=""):
        shown = _by_id(_list(world, member(world), now=at))

    assert (shown[drafted].status, shown[drafted].contact, shown[drafted].version) == ("draft", None, None)
    assert (shown[drafted].expires_in, shown[drafted].form) == (599, "none")
    assert (shown[sent].status, shown[sent].contact, shown[sent].ref, shown[sent].can_recheck) == (
        "unknown", None, "ENQ-1", False
    )
    assert _cards(world) == before and _kept(world) == kept


# --- cards with no form


def test_cards_with_no_form_are_listed_as_before_and_no_details_are_read(world, shop):
    refund = _make(world, member(world), name=REFUND_NAME).card
    pending = _put(world, shop, "pending", sent_at=NOW - timedelta(hours=1), conversation=OTHER_CONVERSATION,
                   pending_id="RF-1")

    with patch.object(contact_store, "read_contact", side_effect=AssertionError("read the details")):
        shown = _by_id(_list(world, member(world)))

    assert shown[refund.invocation_id] == actions.Shown(
        refund.invocation_id, "draft", None, refund.summary, None, 600, False, True, False
    )
    assert (shown[pending].status, shown[pending].expires_in, shown[pending].can_recheck) == ("pending", None, False)
    for card in shown.values():
        assert (card.form, card.brief, card.contact, card.version, card.ref) == (None,) * 5


# --- what is logged


def test_no_log_line_or_repr_of_the_list_carries_the_details(world, shop, caplog):
    caplog.set_level(logging.DEBUG)
    drafted, version = _drafted(world, member(world))
    _formed(world, member(world, OTHER_CONVERSATION), input=GIVEN)
    spoilt = _handed_over(world, shop, conversation=THIRD_CONVERSATION)
    _unreadable(world, spoilt)

    listed = _list(world, member(world), now=ANSWERED + timedelta(seconds=1))
    elsewhere = _list(world, member(world, OTHER_CONVERSATION), now=ANSWERED + timedelta(seconds=1))

    assert {card.invocation_id for card in listed} == {drafted, spoilt}
    said = [record.getMessage() for record in caplog.records if record.name.startswith("app.")]
    for text in said + [repr(card) for card in listed + elsewhere]:
        for hidden in ("陈小明", "+60123456789", "60123456789", "chen@example.com", MEMBER, version,
                       "kitchen sink", "ENQ-1"):
            assert hidden not in text
