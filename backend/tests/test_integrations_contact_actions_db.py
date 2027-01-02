"""The contact form's card against a database (CHAT-TASK-236).

DESIGN_CONTACT_FORM.md 5.1, 7 and 12.9, and its examples 4, 5, 6, 10, 14 and
15: making a form, "next" in its three steps, "edit", and the contact details
deleted whenever a card never handed over is cancelled, expired, taken the
place of, sent back to its form or cleared. "Confirm" and what comes after it
are CHAT-TASK-238's, the window's list CHAT-TASK-237's.

Every test here is marked `integration` and starts, as
test_integrations_actions_db.py's do, from a database migrated to head as the
demo instance with a tenant, its web chat channel and bot; the shop's enquiry
(a contact role, confirmable so that it can be tightened) and its refund (no
form) are opened and listed by the bot. A form is made at `NOW`; "next" is
pressed at `STARTED` and answered at `ANSWERED`, unless a test says otherwise.
Nothing is sent: the answers are what the flow would pass on.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import logging
from datetime import timedelta
from unittest.mock import patch

import pytest

from app.integrations import actions, contact_store, contacts
from app.integrations import service as integrations
from app.tenancy import vault
from tests.test_integrations_actions_db import (
    CONVERSATION,
    CUSTOMER_REF,
    MEMBER,
    MS,
    OTHER_CONVERSATION,
    _cancel,
    _cards,
    _make,
    _put,
    _row,
    _seen,
    _sql,
    anonymous,
    member,
)
from tests.test_integrations_capabilities_db import (
    ENQUIRY,
    ENQUIRY_NAME,
    REFUND,
    REFUND_NAME,
    _bot,
    _close,
    _contact_ready,
    _one,
    _store,
    _tighten,
    manifest,
)
from tests.test_integrations_service_db import NOW, _execute, _rows, _world, keys

pytestmark = pytest.mark.integration

FIRM = {**ENQUIRY, "confirmable": True}
TOPIC = {"topic": "A leak", "details": "Water under the kitchen sink", "area": "Petaling Jaya"}
X = contacts.Contact(name="陈小明", phone="+60123456789", email="chen@example.com", address=None)
Y = contacts.Contact(name="陈小明", phone="+60198765432", email=None, address=None)
# What the other side wrote may carry the customer's details: stored as it is (DESIGN_CONTACT_FORM.md 7).
SUMMARY = "An enquiry about a leak; we call +60123456789 or write to chen@example.com"
REASON = "We do not go to Sabah; 陈小明 may call 012-345 6789"
TOKEN = "preview-token-pear"
STARTED = NOW + timedelta(minutes=1)
ANSWERED = STARTED + timedelta(seconds=2)
FORM_ENDS = NOW + timedelta(minutes=30)


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


def _asks(address) -> dict:
    return {**FIRM, "contact": {"address": address}}


@pytest.fixture
def shop(world):
    return _contact_ready(world, FIRM, REFUND)


def _in(world, work, **arguments):
    with world.engine.begin() as connection:
        return work(connection, **arguments)


def _form(world, who, *, usable=None, input=TOPIC, now=NOW) -> actions.Made:
    usable = _one(world, ENQUIRY_NAME).capability if usable is None else usable
    return _in(world, actions.make_form, tenant_id=world.tenant, bot_id=_bot(world), who=who,
               customer_ref=CUSTOMER_REF, usable=usable, input=input, now=now)


def _formed(world, who, **options) -> actions.Card:
    made = _form(world, who, **options)
    assert made.outcome == actions.MADE
    return made.card


def _start(world, invocation_id, who, now=STARTED) -> actions.Stepped | None:
    return _in(world, actions.start_next, invocation_id=invocation_id, who=who, bot_id=_bot(world), now=now)


def _asked(world, invocation_id, who, now=STARTED) -> actions.Ask:
    stepped = _start(world, invocation_id, who, now=now)
    assert stepped.ask is not None and stepped.not_through is None
    return stepped.ask


def _accept(world, ask, who, *, contact=X, summary=SUMMARY, token=TOKEN, now=ANSWERED) -> actions.Stepped | None:
    return _in(world, actions.next_accepted, ask=ask, who=who, bot_id=_bot(world), summary=summary,
               preview_token=token, contact=contact, now=now)


def _refuse(world, invocation_id, who, reason=REASON, now=ANSWERED) -> actions.Stepped | None:
    return _in(world, actions.next_refused, invocation_id=invocation_id, who=who, bot_id=_bot(world), reason=reason,
               now=now)


def _edit(world, invocation_id, who, version, now=ANSWERED + timedelta(minutes=1)) -> actions.Stepped | None:
    return _in(world, actions.edit, invocation_id=invocation_id, who=who, bot_id=_bot(world), version=version,
               now=now)


def _reading(world, invocation_id) -> contact_store.Reading:
    with world.engine.connect() as connection:
        return contact_store.read_contact(connection, invocation_id)


def _kept(world) -> list[dict]:
    return _rows(world.url, "SELECT * FROM action_contact ORDER BY id")


def _drafted(world, who, contact=X, started=STARTED, answered=ANSWERED) -> tuple[str, str]:
    """A form filled in with `contact` and previewed: the card's invocation id and the details' version."""
    card = _formed(world, who)
    ask = _asked(world, card.invocation_id, who, now=started)
    assert _accept(world, ask, who, contact=contact, now=answered).card.stored == "draft"
    return card.invocation_id, _reading(world, card.invocation_id).version


# --- making a form: 5.1's first row


def test_a_form_waits_30_minutes_with_no_summary_and_keeps_its_address_rule(world):
    made = _contact_ready(world, _asks("required"))

    card = _formed(world, member(world))

    row = _row(world, card.invocation_id)
    assert (row["status"], row["capability"], row["risk"], row["integration_id"], row["address_rule"]) == (
        "form", ENQUIRY_NAME, "write_low", made.id, "required"
    )
    assert (row["conversation_id"], row["customer_ref"], row["subject"]) == (CONVERSATION, CUSTOMER_REF, MEMBER)
    assert (row["summary"], row["preview_token"], row["input"]) == ("", None, actions.stored_input(TOPIC))
    assert (row["created_at"], row["updated_at"], row["expires_at"]) == (NOW, NOW, FORM_ENDS)
    assert (row["sent_at"], row["finished_at"], row["error_code"]) == (None, None, None)
    assert (card.stored, card.status, card.address_rule) == ("form", "form", "required")
    assert _kept(world) == []


def test_a_form_is_only_for_a_capability_with_an_address_rule(world, shop):
    with pytest.raises(ValueError, match="address rule"):
        _form(world, member(world), usable=_one(world, REFUND_NAME).capability)

    assert _cards(world) == []


def test_a_new_form_takes_the_place_of_the_conversations_cards_and_forms_and_their_details(world, shop):
    drafted, _ = _drafted(world, member(world))
    # A refund's card of the same conversation, written straight in beside it.
    refund = _put(world, shop, "draft", created_at=ANSWERED)
    elsewhere = _formed(world, member(world, OTHER_CONVERSATION))
    at = ANSWERED + timedelta(seconds=1)

    new = _formed(world, member(world), now=at)

    for old in (drafted, refund):
        row = _row(world, old)
        assert (row["status"], row["finished_at"], row["input"], row["preview_token"], row["seen_at"]) == (
            "cancelled", at, None, None, None
        )
    assert _kept(world) == []
    assert _row(world, elsewhere.invocation_id)["status"] == "form"
    assert _row(world, new.invocation_id)["status"] == "form"

    # A form in its turn.
    _formed(world, member(world), now=at + timedelta(seconds=1))
    assert _row(world, new.invocation_id)["status"] == "cancelled"


def test_a_new_form_expires_one_at_its_expiry_and_takes_it_as_seen(world, shop):
    old = _formed(world, anonymous(world))

    _formed(world, anonymous(world), now=FORM_ENDS)

    row = _row(world, old.invocation_id)
    assert (row["status"], row["finished_at"], row["seen_at"]) == ("expired", FORM_ENDS, FORM_ENDS)


def test_a_new_card_takes_the_place_of_a_form_and_its_details(world, shop):
    """12.9: `make_card` cancels a `form` of the conversation too."""
    form = _formed(world, member(world))
    drafted, _ = _drafted(world, member(world, OTHER_CONVERSATION))

    _make(world, member(world), name=REFUND_NAME, now=ANSWERED)
    _make(world, member(world, OTHER_CONVERSATION), name=REFUND_NAME, now=ANSWERED)

    assert _row(world, form.invocation_id)["status"] == "cancelled"
    assert _row(world, drafted)["status"] == "cancelled"
    assert _kept(world) == []


@pytest.mark.parametrize("status", ["sending", "unknown"])
def test_no_form_is_made_while_another_request_of_the_same_holds_it_back(world, shop, status):
    _put(world, shop, status, sent_at=NOW - timedelta(seconds=5), capability=ENQUIRY_NAME,
         conversation=OTHER_CONVERSATION, address_rule="none")
    before = _cards(world)

    assert _form(world, member(world)) == actions.Made(status)
    assert _cards(world) == before


def _closing(world, shop):
    _close(world, ENQUIRY_NAME)


def _tightening(world, shop):
    _tighten(world, ENQUIRY_NAME, True)


@pytest.mark.parametrize("change", [_closing, _tightening], ids=["closed", "tightened"])
def test_no_form_is_made_once_the_capability_is_not_what_the_model_was_given(world, shop, change):
    given = _one(world, ENQUIRY_NAME).capability
    change(world, shop)
    before = _cards(world)

    assert _form(world, member(world), usable=given) == actions.Made(actions.CHANGED)
    assert _form(world, member(world), usable=dataclasses.replace(given, address_rule="optional")) == (
        actions.Made(actions.CHANGED)
    )
    assert _cards(world) == before


# --- "next", before the other side is asked


def test_next_on_a_form_asks_and_writes_nothing(world, shop):
    card = _formed(world, member(world))
    before = _row(world, card.invocation_id)

    stepped = _start(world, card.invocation_id, member(world))

    ask = stepped.ask
    assert (ask.invocation_id, ask.risk, ask.address_rule, ask.input, ask.asked_at) == (
        card.invocation_id, "write_low", "none", TOPIC, STARTED
    )
    assert ask.ready.capability.name == ENQUIRY_NAME and ask.ready.endpoint.public_id == shop.public_id
    assert stepped.card.status == "form" and stepped.not_through is None
    # No answer from the other side: still the form, its expiry as it was (5.1).
    assert _row(world, card.invocation_id) == before


def test_next_on_a_draft_sends_it_back_and_deletes_the_old_details_before_asking(world, shop):
    """Committed before the other side is asked: an answer lost on the way leaves no old details to send."""
    invocation_id, _ = _drafted(world, member(world))
    again = ANSWERED + timedelta(minutes=2)

    stepped = _start(world, invocation_id, member(world), now=again)

    assert stepped.ask is not None and (stepped.before.status, stepped.card.status) == ("draft", "form")
    # Example 15: the connection broke here. Still the form, the old details gone, nothing to confirm.
    row = _row(world, invocation_id)
    assert (row["status"], row["summary"], row["preview_token"], row["expires_at"]) == (
        "form", "", None, again + timedelta(minutes=30)
    )
    assert (row["created_at"], row["error_code"], row["input"]) == (STARTED, None, actions.stored_input(TOPIC))
    assert _kept(world) == [] and _reading(world, invocation_id).outcome == contact_store.MISSING


@pytest.mark.parametrize("status", ["sending", "unknown"])
def test_next_held_back_by_another_request_leaves_the_form(world, shop, status):
    card = _formed(world, member(world))
    _put(world, shop, status, sent_at=STARTED - timedelta(seconds=5), capability=ENQUIRY_NAME,
         conversation=OTHER_CONVERSATION, address_rule="none")
    before = _row(world, card.invocation_id)

    stepped = _start(world, card.invocation_id, member(world))

    assert (stepped.ask, stepped.not_through, stepped.card.status) == (None, actions.HELD, "form")
    assert _row(world, card.invocation_id) == before


def test_next_on_a_form_or_draft_at_its_expiry_expires_it_with_its_details(world, shop):
    form = _formed(world, member(world, OTHER_CONVERSATION))
    drafted, _ = _drafted(world, member(world))

    _start(world, form.invocation_id, member(world, OTHER_CONVERSATION), now=FORM_ENDS)
    stepped = _start(world, drafted, member(world), now=ANSWERED + timedelta(minutes=10))

    assert _row(world, form.invocation_id)["status"] == "expired"
    assert stepped.ask is None and stepped.card.status == "expired"
    row = _row(world, drafted)
    assert (row["status"], row["finished_at"], row["input"]) == ("expired", ANSWERED + timedelta(minutes=10), None)
    assert _kept(world) == []


def _asking_optional(world, shop):
    _store(world, shop.id, manifest(_asks("optional"), REFUND))


CHANGES = [
    ("none", _closing, "CLOSED"),
    # More of an address asked is looser: suspended, so not usable.
    ("none", _asking_optional, "CLOSED"),
    ("none", _tightening, "RISK_CHANGED"),
    # Less is not: usable, but not the form the card was made with.
    ("required", _asking_optional, "RISK_CHANGED"),
]
CHANGE_IDS = ["closed", "more of an address", "tightened", "less of an address"]


@pytest.mark.parametrize(("opened", "change", "code"), CHANGES, ids=CHANGE_IDS)
def test_next_once_the_capability_closed_or_changed_cancels_the_form_or_draft(world, opened, change, code):
    shop = _contact_ready(world, _asks(opened), REFUND)
    form = _formed(world, member(world, OTHER_CONVERSATION))
    drafted, _ = _drafted(world, member(world))
    change(world, shop)

    for invocation_id, who in ((form.invocation_id, member(world, OTHER_CONVERSATION)), (drafted, member(world))):
        stepped = _start(world, invocation_id, who, now=ANSWERED + timedelta(minutes=1))

        assert stepped.ask is None and stepped.card.status == "cancelled"
        row = _row(world, invocation_id)
        assert (row["status"], row["error_code"], row["finished_at"], row["input"]) == (
            "cancelled", code, ANSWERED + timedelta(minutes=1), None
        )
    assert _kept(world) == []


def test_next_on_a_card_with_no_form_or_no_longer_waiting_changes_nothing(world, shop):
    refund = _make(world, member(world, OTHER_CONVERSATION), name=REFUND_NAME).card
    done = _put(world, shop, "done", sent_at=NOW - timedelta(minutes=5), capability=ENQUIRY_NAME,
                address_rule="none", finished_at=_sql(NOW - timedelta(minutes=4)))
    cancelled = _put(world, shop, "cancelled", capability=ENQUIRY_NAME, address_rule="none",
                     finished_at=_sql(NOW - timedelta(minutes=4)))
    before = _cards(world)

    for invocation_id, who in ((refund.invocation_id, member(world, OTHER_CONVERSATION)), (done, member(world)),
                               (cancelled, member(world))):
        stepped = _start(world, invocation_id, who)
        assert stepped.ask is None and stepped.not_through is None and stepped.card == stepped.before
        assert _refuse(world, invocation_id, who).card == stepped.before
    assert _cards(world) == before
    assert _start(world, refund.invocation_id, member(world)) is None


# --- "next", the other side said it can


def test_an_accepted_preview_keeps_the_details_and_makes_a_draft_for_10_minutes(world, shop):
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))

    stepped = _accept(world, ask, member(world))

    assert (stepped.before.status, stepped.card.status, stepped.not_through) == ("form", "draft", None)
    row = _row(world, card.invocation_id)
    # The summary as it was written, the customer's phone and email in it included.
    assert (row["status"], row["summary"], row["preview_token"], row["error_code"]) == (
        "draft", SUMMARY, TOKEN, None
    )
    # Created when the preview was asked for, as `confirm` judges what was sent since by it.
    assert (row["created_at"], row["updated_at"], row["expires_at"]) == (
        STARTED, ANSWERED, ANSWERED + timedelta(minutes=10)
    )
    reading = _reading(world, card.invocation_id)
    assert (reading.outcome, reading.contact, reading.created_at, reading.sent_at) == (
        contact_store.FOUND, X, ANSWERED, None
    )
    assert len(reading.version) == 32
    [kept] = _kept(world)
    assert (kept["conversation_id"], kept["subject"], kept["capability"], kept["channel_id"]) == (
        CONVERSATION, MEMBER, ENQUIRY_NAME, world.channel
    )


def test_a_summary_with_a_lone_surrogate_is_stored_cleaned_and_a_token_with_one_is_no_answer(world, shop):
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))
    before = _row(world, card.invocation_id)

    assert _accept(world, ask, member(world), token="token-\ud800").not_through == actions.NO_ANSWER
    assert _row(world, card.invocation_id) == before and _kept(world) == []

    _accept(world, ask, member(world), summary="Leak \udfff +60123456789")
    assert _row(world, card.invocation_id)["summary"] == "Leak � +60123456789"


def _moved(world, shop):
    _execute(world.url, "UPDATE integration SET base_url = 'https://new-shop.example.com' WHERE id = %s", (shop.id,))


def _renamed(world, shop):
    _execute(world.url, "UPDATE integration SET tenant_ref = 'tenant-pear' WHERE id = %s", (shop.id,))


def _sent_meanwhile(world, shop):
    # The same, sent from another tab since "next" was pressed, as it was pressed.
    _put(world, shop, "done", sent_at=STARTED, capability=ENQUIRY_NAME, conversation=OTHER_CONVERSATION,
         address_rule="none", finished_at=_sql(STARTED + MS))


@pytest.mark.parametrize("change", [_moved, _renamed, _sent_meanwhile], ids=["address", "tenant_ref", "sent since"])
def test_an_accepted_preview_judged_against_another_request_is_no_answer(world, shop, change):
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))
    change(world, shop)
    before = _row(world, card.invocation_id)

    stepped = _accept(world, ask, member(world))

    assert (stepped.not_through, stepped.card.status) == (actions.NO_ANSWER, "form")
    assert _row(world, card.invocation_id) == before and _kept(world) == []


def test_a_refused_preview_once_the_same_was_sent_since_next_is_refused_all_the_same(world, shop):
    """12.9: told plainly it will not, the reason is kept whatever was sent meanwhile."""
    card = _formed(world, member(world))
    _asked(world, card.invocation_id, member(world))
    _sent_meanwhile(world, shop)

    stepped = _refuse(world, card.invocation_id, member(world))

    assert (stepped.before.status, stepped.card.status, stepped.not_through) == ("form", "cancelled", None)
    row = _row(world, card.invocation_id)
    assert (row["status"], row["error_code"], row["result_text"], row["finished_at"]) == (
        "cancelled", "REFUSED", REASON, ANSWERED
    )
    assert (row["summary"], row["input"], row["preview_token"], row["sent_at"]) == ("", None, None, None)
    assert _kept(world) == []


def test_the_same_sent_before_next_was_pressed_or_failed_since_holds_nothing_back(world, shop):
    card = _formed(world, member(world))
    _put(world, shop, "done", sent_at=STARTED - MS, capability=ENQUIRY_NAME, conversation=OTHER_CONVERSATION,
         address_rule="none", finished_at=_sql(STARTED))
    _put(world, shop, "failed", sent_at=STARTED + MS, capability=ENQUIRY_NAME, conversation=OTHER_CONVERSATION,
         address_rule="none", finished_at=_sql(STARTED + MS))
    ask = _asked(world, card.invocation_id, member(world))

    assert _accept(world, ask, member(world)).card.status == "draft"


@pytest.mark.parametrize("status", ["sending", "unknown"])
def test_another_request_holding_it_back_once_the_other_side_was_asked_holds_the_form(world, shop, status):
    """C-3 judged again: one sent since is `NO_ANSWER` above, so this one was sent just before "next"."""
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))
    _put(world, shop, status, sent_at=STARTED - MS, capability=ENQUIRY_NAME, conversation=OTHER_CONVERSATION,
         address_rule="none")
    before = _row(world, card.invocation_id)

    held = _accept(world, ask, member(world))

    assert (held.not_through, held.card.status) == (actions.HELD, "form")
    assert _row(world, card.invocation_id) == before and _kept(world) == []
    # Told plainly it will not: it is refused all the same.
    assert _refuse(world, card.invocation_id, member(world)).card.error_code == "REFUSED"


@pytest.mark.parametrize(("opened", "change", "code"), CHANGES, ids=CHANGE_IDS)
def test_the_capability_closed_or_changed_while_the_other_side_was_asked(world, opened, change, code):
    """Accepted: cancelled with the code. Refused: `REFUSED` all the same, as the reason says more."""
    shop = _contact_ready(world, _asks(opened), REFUND)
    accepted = _formed(world, member(world))
    refused = _formed(world, member(world, OTHER_CONVERSATION))
    ask = _asked(world, accepted.invocation_id, member(world))
    _asked(world, refused.invocation_id, member(world, OTHER_CONVERSATION))
    change(world, shop)

    assert _accept(world, ask, member(world)).card.status == "cancelled"
    _refuse(world, refused.invocation_id, member(world, OTHER_CONVERSATION))

    row = _row(world, accepted.invocation_id)
    assert (row["status"], row["error_code"], row["summary"], row["result_text"]) == ("cancelled", code, "", None)
    row = _row(world, refused.invocation_id)
    assert (row["status"], row["error_code"], row["result_text"]) == ("cancelled", "REFUSED", REASON)
    assert _kept(world) == []


@pytest.mark.parametrize("answer", ["accepted", "refused"])
def test_a_form_cancelled_while_the_other_side_was_asked_keeps_nothing_of_the_answer(world, shop, answer):
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))
    _cancel(world, card.invocation_id, member(world), now=STARTED + MS)
    before = _row(world, card.invocation_id)

    if answer == "accepted":
        stepped = _accept(world, ask, member(world))
    else:
        stepped = _refuse(world, card.invocation_id, member(world))

    assert stepped.card.status == "cancelled" and stepped.not_through is None
    assert _row(world, card.invocation_id) == before
    assert (before["error_code"], before["result_text"], before["summary"]) == (None, None, "")
    assert _kept(world) == []


@pytest.mark.parametrize("cleaned", [False, True], ids=["not cleaned", "cleaned"])
@pytest.mark.parametrize("answer", ["accepted", "refused"])
def test_a_form_expiring_while_the_other_side_was_asked_is_expired_whether_cleaned_or_not(
    world, shop, answer, cleaned
):
    """12.9: expired, however long before its expiry "next" was pressed, and the same whether cleaned first."""
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world), now=FORM_ENDS - MS)
    answered = FORM_ENDS + timedelta(seconds=1)
    if cleaned:
        assert _in(world, actions.clear_card, action_id=card.id, now=answered)

    if answer == "accepted":
        stepped = _accept(world, ask, member(world), now=answered)
    else:
        stepped = _refuse(world, card.invocation_id, member(world), now=answered)

    assert stepped.card.status == "expired"
    row = _row(world, card.invocation_id)
    assert (row["status"], row["finished_at"], row["updated_at"], row["error_code"], row["result_text"]) == (
        "expired", FORM_ENDS, answered, None, None
    )
    assert (row["summary"], row["input"], row["preview_token"]) == ("", None, None)
    assert _kept(world) == []


def test_an_accepted_preview_whose_details_cannot_be_sealed_raises_and_the_caller_rolls_back(world, shop):
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))
    before = _row(world, card.invocation_id)

    with patch.object(contact_store.vault, "encrypt", side_effect=contact_store.vault.VaultError("no key")):
        with pytest.raises(contact_store.CannotSeal):
            _accept(world, ask, member(world))

    assert _row(world, card.invocation_id) == before and _kept(world) == []


# --- "next", the other side said it will not: example 4


def test_a_refused_preview_cancels_the_form_with_the_reason_and_no_details_were_ever_kept(world, shop):
    card = _formed(world, member(world))
    _asked(world, card.invocation_id, member(world))

    stepped = _refuse(world, card.invocation_id, member(world))

    assert (stepped.before.status, stepped.card.status, stepped.card.error_code) == ("form", "cancelled", "REFUSED")
    row = _row(world, card.invocation_id)
    # The reason as it was written, the customer's name and phone in it included.
    assert (row["status"], row["error_code"], row["result_text"], row["finished_at"]) == (
        "cancelled", "REFUSED", REASON, ANSWERED
    )
    assert (row["input"], row["preview_token"], row["sent_at"]) == (None, None, None)
    assert _kept(world) == []


def test_a_refused_preview_of_a_draft_sent_back_deletes_the_old_details_first(world, shop):
    invocation_id, _ = _drafted(world, member(world))
    _asked(world, invocation_id, member(world), now=ANSWERED + timedelta(minutes=1))

    _refuse(world, invocation_id, member(world), now=ANSWERED + timedelta(minutes=1, seconds=1))

    assert _row(world, invocation_id)["error_code"] == "REFUSED"
    assert _kept(world) == []


def test_a_reason_is_stored_with_its_lone_surrogates_alone_cleaned_and_none_as_none(world, shop):
    card = _formed(world, member(world))

    _refuse(world, card.invocation_id, member(world), reason="Later \ud800")
    other = _formed(world, member(world, OTHER_CONVERSATION))
    _refuse(world, other.invocation_id, member(world, OTHER_CONVERSATION), reason=None)

    assert _row(world, card.invocation_id)["result_text"] == "Later �"
    assert _row(world, other.invocation_id)["result_text"] is None


# --- "next" again, and "edit": examples 6, 10, 14 and 15


def test_example_14_next_again_after_the_answer_was_lost_keeps_only_the_new_details(world, shop):
    invocation_id, old = _drafted(world, member(world))
    again = ANSWERED + timedelta(minutes=1)

    ask = _asked(world, invocation_id, member(world), now=again)
    stepped = _accept(world, ask, member(world), contact=Y, now=again + timedelta(seconds=1))

    assert (stepped.before.status, stepped.card.status) == ("form", "draft")
    reading = _reading(world, invocation_id)
    assert reading.contact == Y and reading.version != old
    assert len(_kept(world)) == 1
    row = _row(world, invocation_id)
    assert (row["created_at"], row["expires_at"]) == (again, again + timedelta(minutes=10, seconds=1))


def test_example_15_next_again_with_no_answer_leaves_the_form_and_the_old_details_gone(world, shop):
    invocation_id, _ = _drafted(world, member(world))

    # The other side does not answer: nothing more is written.
    _asked(world, invocation_id, member(world), now=ANSWERED + timedelta(minutes=1))

    assert _row(world, invocation_id)["status"] == "form"
    assert _kept(world) == []


def test_example_6_edit_then_next_keeps_only_the_new_phone(world, shop):
    invocation_id, version = _drafted(world, member(world))
    edited_at = ANSWERED + timedelta(minutes=1)

    edited = _edit(world, invocation_id, member(world), version, now=edited_at)

    assert (edited.before.status, edited.card.status, edited.not_through) == ("draft", "form", None)
    row = _row(world, invocation_id)
    assert (row["status"], row["summary"], row["preview_token"], row["expires_at"]) == (
        "form", "", None, edited_at + timedelta(minutes=30)
    )
    assert _kept(world) == []
    ask = _asked(world, invocation_id, member(world), now=edited_at + timedelta(seconds=1))
    _accept(world, ask, member(world), contact=Y, now=edited_at + timedelta(seconds=2))
    [kept] = _kept(world)
    assert _reading(world, invocation_id).contact == Y and kept["version"] != version


def test_example_10_edit_after_a_refresh_is_an_empty_form(world, shop):
    invocation_id, version = _drafted(world, member(world))
    assert _reading(world, invocation_id).contact == X

    _edit(world, invocation_id, member(world), version)

    assert _row(world, invocation_id)["status"] == "form"
    assert _reading(world, invocation_id).outcome == contact_store.MISSING


@pytest.mark.parametrize("pressed", ["0" * 32, None, 7], ids=["another", "none", "not text"])
def test_edit_on_details_of_another_version_changes_nothing(world, shop, pressed):
    invocation_id, _ = _drafted(world, member(world))
    before, kept = _row(world, invocation_id), _kept(world)

    edited = _edit(world, invocation_id, member(world), pressed)

    assert (edited.not_through, edited.card.status) == (actions.CHANGED, "draft")
    assert _row(world, invocation_id) == before and _kept(world) == kept


def _missing(world, invocation_id):
    _execute(world.url, "DELETE FROM action_contact WHERE invocation_id = %s", (invocation_id,))


def _unreadable(world, invocation_id):
    # Sealed as the store seals, but not details it wrote.
    sealed = vault.encrypt("not a contact", table="action_contact", column="contact_enc")
    _execute(world.url, "UPDATE action_contact SET contact_enc = %s WHERE invocation_id = %s", (sealed, invocation_id))


@pytest.mark.parametrize("spoil", [_missing, _unreadable], ids=["missing", "unreadable"])
def test_edit_on_details_missing_or_unreadable_goes_back_to_the_form_whatever_the_version(world, shop, spoil):
    invocation_id, _ = _drafted(world, member(world))
    spoil(world, invocation_id)

    edited = _edit(world, invocation_id, member(world), "0" * 32)

    assert edited.not_through is None and edited.card.status == "form"
    assert _kept(world) == []


def test_edit_on_a_draft_at_its_expiry_expires_it_with_its_details(world, shop):
    invocation_id, version = _drafted(world, member(world))

    edited = _edit(world, invocation_id, member(world), version, now=ANSWERED + timedelta(minutes=10))

    assert edited.card.status == "expired" and _kept(world) == []


def test_edit_on_anything_but_a_forms_draft_changes_nothing(world, shop):
    refund = _make(world, member(world, OTHER_CONVERSATION), name=REFUND_NAME).card
    form = _formed(world, member(world))
    before = _cards(world)

    for invocation_id, who in ((refund.invocation_id, member(world, OTHER_CONVERSATION)),
                               (form.invocation_id, member(world))):
        edited = _edit(world, invocation_id, who, None)
        assert edited.card == edited.before and edited.not_through is None
    assert _cards(world) == before
    assert _edit(world, form.invocation_id, member(world, subject="member-red-rock"), None) is None


def test_an_accepted_preview_for_a_card_with_no_form_changes_nothing(world, shop):
    form = _formed(world, member(world))
    ask = _asked(world, form.invocation_id, member(world))
    refund = _make(world, member(world, OTHER_CONVERSATION), name=REFUND_NAME).card
    before = _cards(world)

    stepped = _accept(world, dataclasses.replace(ask, invocation_id=refund.invocation_id),
                      member(world, OTHER_CONVERSATION))

    assert stepped.card == stepped.before and stepped.card.status == "draft"
    assert _cards(world) == before and _kept(world) == []


# --- cancelling, expiring and clearing: example 5


def test_cancelling_a_form_or_a_draft_deletes_its_details_with_it(world, shop):
    form = _formed(world, member(world, OTHER_CONVERSATION))
    invocation_id, _ = _drafted(world, member(world))

    _cancel(world, form.invocation_id, member(world, OTHER_CONVERSATION), now=ANSWERED + timedelta(minutes=1))
    cancelled = _cancel(world, invocation_id, member(world), now=ANSWERED + timedelta(minutes=1))

    assert cancelled.card.status == "cancelled" and _row(world, form.invocation_id)["status"] == "cancelled"
    assert _kept(world) == []


def test_example_5_a_draft_left_10_minutes_is_expired_with_its_details_however_it_comes(world, shop):
    pressed, _ = _drafted(world, member(world))
    seen, _ = _drafted(world, member(world, OTHER_CONVERSATION))
    cleared, _ = _drafted(world, anonymous(world, "c0ffee00-0000-4000-8000-000000000003"))
    at = ANSWERED + timedelta(minutes=10)

    assert _cancel(world, pressed, member(world), now=at).card.status == "expired"
    assert _seen(world, seen, member(world, OTHER_CONVERSATION), now=at).card.status == "expired"
    with world.engine.connect() as connection:
        found = actions.cards_to_clear(connection, at)
    cleared_id = _row(world, cleared)["id"]
    assert found == [cleared_id]
    assert _in(world, actions.clear_card, action_id=cleared_id, now=at)

    for invocation_id in (pressed, seen, cleared):
        row = _row(world, invocation_id)
        assert (row["status"], row["finished_at"], row["input"], row["preview_token"]) == ("expired", at, None, None)
    assert _kept(world) == []


def test_a_form_left_30_minutes_is_cleared_and_a_minute_before_is_not(world, shop):
    card = _formed(world, member(world))

    with world.engine.connect() as connection:
        assert actions.cards_to_clear(connection, FORM_ENDS - MS) == []
        assert actions.cards_to_clear(connection, FORM_ENDS) == [card.id]
    assert _in(world, actions.clear_card, action_id=card.id, now=FORM_ENDS)

    row = _row(world, card.invocation_id)
    assert (row["status"], row["finished_at"], row["input"]) == ("expired", FORM_ENDS, None)


def test_clearing_a_late_unknown_keeps_the_details_handed_over(world, shop):
    invocation_id = _put(world, shop, "unknown", sent_at=NOW - timedelta(hours=23), capability=ENQUIRY_NAME,
                         address_rule="none")
    with world.engine.begin() as connection:
        contact_store.write_contact(
            connection, tenant_id=world.tenant, integration_id=shop.id, channel_id=world.channel,
            conversation_id=CONVERSATION, subject=MEMBER, capability=ENQUIRY_NAME, invocation_id=invocation_id,
            contact=X, now=NOW - timedelta(hours=23),
        )
        contact_store.record_sent(connection, invocation_id, NOW - timedelta(hours=23))

    assert _in(world, actions.clear_card, action_id=_row(world, invocation_id)["id"], now=NOW)

    assert _row(world, invocation_id)["status"] == "unknown"
    assert _reading(world, invocation_id).contact == X


def _cancelling(world, invocation_id):
    return _cancel(world, invocation_id, member(world), now=ANSWERED + timedelta(minutes=1))


def _seen_expired(world, invocation_id):
    return _seen(world, invocation_id, member(world), now=ANSWERED + timedelta(minutes=10))


def _clearing(world, invocation_id):
    return _in(world, actions.clear_card, action_id=_row(world, invocation_id)["id"],
               now=ANSWERED + timedelta(minutes=10))


def _editing(world, invocation_id):
    return _edit(world, invocation_id, member(world), _reading(world, invocation_id).version)


@pytest.mark.parametrize("press", [_cancelling, _seen_expired, _clearing, _editing],
                         ids=["cancel", "expiry", "cleaning", "edit"])
def test_details_that_cannot_be_deleted_leave_the_card_as_it_was(world, shop, press):
    invocation_id, _ = _drafted(world, member(world))
    before, kept = _row(world, invocation_id), _kept(world)

    with patch.object(contact_store, "delete_contact", side_effect=RuntimeError("the database went away")):
        with pytest.raises(RuntimeError):
            press(world, invocation_id)

    assert _row(world, invocation_id) == before and _kept(world) == kept


def test_cards_with_no_form_are_cancelled_and_cleared_without_touching_the_details(world, shop):
    refund = _make(world, member(world), name=REFUND_NAME).card
    late = _make(world, member(world, OTHER_CONVERSATION), name=REFUND_NAME).card

    with patch.object(contact_store, "delete_contact") as deleting:
        _cancel(world, refund.invocation_id, member(world))
        assert _in(world, actions.clear_card, action_id=late.id, now=NOW + timedelta(minutes=10))

    deleting.assert_not_called()
    assert _row(world, refund.invocation_id)["status"] == "cancelled"
    assert _row(world, late.invocation_id)["status"] == "expired"


# --- what is logged


def test_no_log_line_or_repr_carries_the_details(world, shop, caplog):
    caplog.set_level(logging.DEBUG)
    card = _formed(world, member(world))
    ask = _asked(world, card.invocation_id, member(world))
    accepted = _accept(world, ask, member(world))
    version = _reading(world, card.invocation_id).version
    edited = _edit(world, card.invocation_id, member(world), version)
    _accept(world, _asked(world, card.invocation_id, member(world), now=ANSWERED + timedelta(minutes=2)),
            member(world), contact=Y, now=ANSWERED + timedelta(minutes=3))
    refused = _refuse(world, _formed(world, member(world), now=ANSWERED + timedelta(minutes=4)).invocation_id,
                      member(world), now=ANSWERED + timedelta(minutes=5))

    said = [record.getMessage() for record in caplog.records if record.name.startswith("app.")]
    shown = [repr(value) for value in (ask, accepted, edited, refused)]
    for text in said + shown:
        for hidden in ("陈小明", "+60123456789", "+60198765432", "chen@example.com", MEMBER, version,
                       "kitchen sink", "012-345 6789"):
            assert hidden not in text
    assert any(card.invocation_id in line for line in said)
