"""A form's card confirmed, checked again and answered, against a database (CHAT-TASK-238).

DESIGN_CONTACT_FORM.md 5.1, 7, 12.9's last half and 12.10, and its examples 6,
7, 8, 14 and 16: "confirm" goes by the version of the details pressed on and
sends them; "check again" sends the same ones; the details are deleted as a
card never handed over is cancelled or fails unconnected, and kept once the
other side took it; what it wrote back is stored as it is, its `ref` kept.

Every test here is marked `integration` and starts, as
test_integrations_contact_actions_db.py's do, from a database migrated to head
as the demo instance, the shop's enquiry (a contact role) and refund (no form)
opened. A form is filled in with `X` and previewed at `ANSWERED`, and
"confirm" pressed at `CONFIRMED`, unless a test says otherwise. Nothing is
sent: the answers are the client's `Answer` as it would have given them.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import logging
from datetime import timedelta
from unittest.mock import patch

import pytest

from app.integrations import actions, client, contact_store
from app.integrations import service as integrations
from tests.test_integrations_actions_db import (
    NOT_SENT,
    OTHER_CONVERSATION,
    UNSURE,
    _callback,
    _make,
    _put,
    _row,
    member,
)
from tests.test_integrations_capabilities_db import (
    ENQUIRY_NAME,
    REFUND,
    REFUND_NAME,
    _bot,
    _close,
    _contact_ready,
)
from tests.test_integrations_contact_actions_db import (
    ANSWERED,
    CHANGE_IDS,
    CHANGES,
    FIRM,
    X,
    Y,
    _accept,
    _asked,
    _asks,
    _drafted,
    _edit,
    _in,
    _kept,
    _missing,
    _reading,
    _unreadable,
)
from tests.test_integrations_service_db import NOW, _execute, _world, keys

pytestmark = pytest.mark.integration

CONFIRMED = ANSWERED + timedelta(minutes=1)
REPLIED = CONFIRMED + timedelta(seconds=2)
AGAIN = CONFIRMED + timedelta(minutes=5)
# What the other side wrote may carry the customer's details: stored as it is (DESIGN_CONTACT_FORM.md 7).
DISPLAY = "We call 012-3456789 or write to chen@example.com within a day"
DONE = client.Answer(client.ANSWERED, status="ok", data={"ref": "ENQ-2027-0001"}, display=DISPLAY)
WAITING = client.Answer(client.ANSWERED, status="pending_confirmation", pending_id="ENQ-P-1",
                        summary="Staff will call +60123456789")
REFUSED = client.Answer(client.ANSWERED, status="error", error_code="NOT_ALLOWED",
                        message="Not for 陈小明 at +60123456789")
SIGNATURE_REFUSED = client.Answer(client.SIGNATURE_REFUSED)
NO_CAPABILITY = client.Answer(client.NO_CAPABILITY)
NOT_TAKEN = [NOT_SENT, SIGNATURE_REFUSED, NO_CAPABILITY]
NOT_TAKEN_IDS = ["not connected", "signature refused", "no capability"]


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


def _confirm(world, invocation_id, who, version=None, now=CONFIRMED) -> actions.Confirmed | None:
    return _in(world, actions.confirm, invocation_id=invocation_id, who=who, bot_id=_bot(world), now=now,
               version=version)


def _answer(world, invocation_id, answer, now=REPLIED) -> actions.Card | None:
    return _in(world, actions.record_answer, invocation_id=invocation_id, answer=answer, bot_id=_bot(world), now=now)


def _sent(world, who=None) -> str:
    """A form's card confirmed with its details' version: now `sending`."""
    who = member(world) if who is None else who
    invocation_id, version = _drafted(world, who)
    assert _confirm(world, invocation_id, who, version).send is not None
    return invocation_id


def _unsure(world, who=None) -> str:
    """A form's card sent, whose first answer was not sure: now `unknown`."""
    invocation_id = _sent(world, who)
    assert _answer(world, invocation_id, UNSURE).stored == "unknown"
    return invocation_id


def _listed(world, invocation_id, now=AGAIN) -> actions.Shown:
    with world.engine.connect() as connection:
        shown = actions.window_cards(connection, who=member(world), bot_id=_bot(world), now=now)
    [card] = [card for card in shown if card.invocation_id == invocation_id]
    return card


def _deleted_by_the_command(world, invocation_id):
    """As `contact delete` leaves it: the details gone, the card's two texts emptied."""
    _missing(world, invocation_id)
    _execute(world.url, "UPDATE business_action SET summary = '', result_text = NULL WHERE invocation_id = %s",
             (invocation_id,))


# --- "confirm" with the version pressed on


def test_confirm_with_the_version_sends_the_details_and_keeps_the_moment_sent(world, shop):
    invocation_id, version = _drafted(world, member(world))

    confirmed = _confirm(world, invocation_id, member(world), version)

    send = confirmed.send
    assert (send.invocation_id, send.again, send.contact, send.risk) == (invocation_id, False, X, "write_low")
    assert send.input == {"topic": "A leak", "details": "Water under the kitchen sink", "area": "Petaling Jaya"}
    assert (confirmed.before.status, confirmed.card.status, confirmed.not_through) == ("draft", "sending", None)
    row = _row(world, invocation_id)
    assert (row["status"], row["sent_at"], row["error_code"]) == ("sending", CONFIRMED, None)
    reading = _reading(world, invocation_id)
    assert (reading.outcome, reading.contact, reading.version, reading.sent_at) == (
        contact_store.FOUND, X, version, CONFIRMED
    )


@pytest.mark.parametrize("pressed", ["0" * 32, None, 7], ids=["another", "none", "not text"])
def test_confirm_with_another_version_or_none_sends_nothing_and_says_it_changed(world, shop, pressed):
    invocation_id, _ = _drafted(world, member(world))
    before, kept = _row(world, invocation_id), _kept(world)

    confirmed = _confirm(world, invocation_id, member(world), pressed)

    assert (confirmed.send, confirmed.not_through, confirmed.card.status) == (None, actions.CHANGED, "draft")
    assert _row(world, invocation_id) == before and _kept(world) == kept


def test_confirm_as_the_flow_presses_it_now_with_no_version_is_taken_as_another(world, shop):
    """The flow does not carry the version yet: a form's card is not sent, one with no form is."""
    invocation_id, _ = _drafted(world, member(world))
    before = _row(world, invocation_id)

    confirmed = _in(world, actions.confirm, invocation_id=invocation_id, who=member(world), bot_id=_bot(world),
                    now=CONFIRMED)

    assert (confirmed.send, confirmed.not_through) == (None, actions.CHANGED)
    assert _row(world, invocation_id) == before


def test_example_16_a_tab_confirming_the_details_another_tab_changed_sends_nothing(world, shop):
    invocation_id, seen = _drafted(world, member(world))
    # The other tab edits and fills in Y.
    edited_at = ANSWERED + timedelta(seconds=10)
    _edit(world, invocation_id, member(world), seen, now=edited_at)
    ask = _asked(world, invocation_id, member(world), now=edited_at + timedelta(seconds=1))
    _accept(world, ask, member(world), contact=Y, now=edited_at + timedelta(seconds=2))
    now_kept = _reading(world, invocation_id).version

    stale = _confirm(world, invocation_id, member(world), seen)

    assert (stale.send, stale.not_through, stale.card.status) == (None, actions.CHANGED, "draft")
    assert _reading(world, invocation_id).sent_at is None
    # The tab now shows Y, and its "confirm" sends Y.
    assert _listed(world, invocation_id, now=CONFIRMED).contact == Y
    assert _confirm(world, invocation_id, member(world), now_kept).send.contact == Y


def test_example_6_edit_then_next_and_confirm_sends_only_the_new_phone(world, shop):
    invocation_id, version = _drafted(world, member(world))
    edited_at = ANSWERED + timedelta(seconds=10)
    _edit(world, invocation_id, member(world), version, now=edited_at)
    ask = _asked(world, invocation_id, member(world), now=edited_at + timedelta(seconds=1))
    _accept(world, ask, member(world), contact=Y, now=edited_at + timedelta(seconds=2))

    confirmed = _confirm(world, invocation_id, member(world), _reading(world, invocation_id).version)

    assert confirmed.send.contact == Y
    [kept] = _kept(world)
    assert kept["sent_at"] == CONFIRMED and _reading(world, invocation_id).contact == Y


def test_example_14_next_again_after_a_lost_answer_then_confirm_sends_the_new_details(world, shop):
    invocation_id, old = _drafted(world, member(world))
    again = ANSWERED + timedelta(seconds=10)
    ask = _asked(world, invocation_id, member(world), now=again)
    _accept(world, ask, member(world), contact=Y, now=again + timedelta(seconds=1))
    new = _reading(world, invocation_id).version

    assert _confirm(world, invocation_id, member(world), old).not_through == actions.CHANGED
    confirmed = _confirm(world, invocation_id, member(world), new)

    assert new != old and confirmed.send.contact == Y
    assert len(_kept(world)) == 1


def test_confirm_on_a_form_changes_nothing(world, shop):
    invocation_id, version = _drafted(world, member(world))
    _edit(world, invocation_id, member(world), version)
    before = _row(world, invocation_id)

    confirmed = _confirm(world, invocation_id, member(world), version)

    assert (confirmed.send, confirmed.not_through, confirmed.card.status) == (None, None, "form")
    assert _row(world, invocation_id) == before


# --- "confirm" that cancels, in 12.9's order, the details deleted with it


def test_confirm_at_the_drafts_expiry_expires_it_with_its_details(world, shop):
    invocation_id, version = _drafted(world, member(world))
    at = ANSWERED + timedelta(minutes=10)

    confirmed = _confirm(world, invocation_id, member(world), version, now=at)

    assert confirmed.send is None and confirmed.card.status == "expired"
    row = _row(world, invocation_id)
    assert (row["status"], row["finished_at"], row["input"], row["sent_at"]) == ("expired", at, None, None)
    assert _kept(world) == []


@pytest.mark.parametrize(("opened", "change", "code"), CHANGES, ids=CHANGE_IDS)
def test_confirm_once_the_capability_closed_or_changed_cancels_it_with_its_details(world, opened, change, code):
    shop = _contact_ready(world, _asks(opened), REFUND)
    invocation_id, version = _drafted(world, member(world))
    change(world, shop)

    confirmed = _confirm(world, invocation_id, member(world), version)

    assert confirmed.send is None and confirmed.card.status == "cancelled"
    row = _row(world, invocation_id)
    assert (row["status"], row["error_code"], row["finished_at"], row["sent_at"]) == (
        "cancelled", code, CONFIRMED, None
    )
    assert _kept(world) == []


@pytest.mark.parametrize("spoil", [_missing, _unreadable], ids=["missing", "unreadable"])
def test_confirm_on_details_missing_or_unreadable_cancels_it_with_no_code_whatever_the_version(
    world, shop, spoil
):
    """12.9: whether the details are there is judged before the version."""
    invocation_id, _ = _drafted(world, member(world))
    spoil(world, invocation_id)

    confirmed = _confirm(world, invocation_id, member(world), "0" * 32)

    assert (confirmed.send, confirmed.not_through, confirmed.card.status) == (None, None, "cancelled")
    row = _row(world, invocation_id)
    assert (row["status"], row["error_code"], row["sent_at"]) == ("cancelled", None, None)
    assert _kept(world) == []


def test_confirm_closed_with_another_version_is_closed(world, shop):
    invocation_id, _ = _drafted(world, member(world))
    _close(world, ENQUIRY_NAME)

    assert _confirm(world, invocation_id, member(world), "0" * 32).card.error_code == "CLOSED"
    assert _kept(world) == []


@pytest.mark.parametrize("status", ["sending", "unknown"])
def test_confirm_held_back_by_another_request_cancels_it_with_its_details(world, shop, status):
    invocation_id, version = _drafted(world, member(world))
    _put(world, shop, status, sent_at=CONFIRMED - timedelta(seconds=5), capability=ENQUIRY_NAME,
         conversation=OTHER_CONVERSATION, address_rule="none")

    # The version is judged first: another leaves it as it is.
    assert _confirm(world, invocation_id, member(world), "0" * 32).not_through == actions.CHANGED
    confirmed = _confirm(world, invocation_id, member(world), version)

    assert confirmed.send is None
    row = _row(world, invocation_id)
    assert (row["status"], row["error_code"], row["sent_at"]) == ("cancelled", None, None)
    assert _kept(world) == []


def test_confirm_once_the_same_was_sent_since_the_preview_cancels_it_with_its_details(world, shop):
    invocation_id, version = _drafted(world, member(world))
    _put(world, shop, "done", sent_at=ANSWERED, capability=ENQUIRY_NAME, conversation=OTHER_CONVERSATION,
         address_rule="none", finished_at=integrations._sql(ANSWERED + timedelta(seconds=1)))

    confirmed = _confirm(world, invocation_id, member(world), version)

    assert confirmed.send is None and _row(world, invocation_id)["status"] == "cancelled"
    assert _kept(world) == []


# --- what the first answer does to the details: examples 7 and 8


@pytest.mark.parametrize("answer", NOT_TAKEN, ids=NOT_TAKEN_IDS)
def test_example_8_a_first_sending_the_other_side_never_took_on_fails_with_its_details(world, shop, answer):
    invocation_id = _sent(world)

    card = _answer(world, invocation_id, answer)

    assert card.status == "failed"
    row = _row(world, invocation_id)
    assert (row["status"], row["error_code"], row["finished_at"], row["input"]) == ("failed", None, REPLIED, None)
    assert _kept(world) == []


def test_example_7_a_first_sending_not_sure_keeps_the_details_and_checks_again_with_them(world, shop):
    invocation_id = _unsure(world)

    rechecked = _confirm(world, invocation_id, member(world), now=AGAIN)

    send = rechecked.send
    assert (send.invocation_id, send.again, send.contact) == (invocation_id, True, X)
    assert rechecked.card.status == "unknown"
    reading = _reading(world, invocation_id)
    assert (reading.contact, reading.sent_at) == (X, CONFIRMED)


def test_checking_again_goes_by_no_version(world, shop):
    invocation_id = _unsure(world)

    for pressed in ("0" * 32, None, _reading(world, invocation_id).version):
        rechecked = _confirm(world, invocation_id, member(world), pressed, now=AGAIN)
        assert rechecked.send.contact == X and rechecked.not_through is None


@pytest.mark.parametrize("answer", NOT_TAKEN, ids=NOT_TAKEN_IDS)
def test_checking_again_never_taken_on_leaves_it_unknown_with_its_details(world, shop, answer):
    invocation_id = _unsure(world)
    _confirm(world, invocation_id, member(world), now=AGAIN)

    card = _answer(world, invocation_id, answer, now=AGAIN + timedelta(seconds=1))

    assert card.status == "unknown" and card.can_recheck
    assert _reading(world, invocation_id).contact == X


def test_a_plain_refusal_keeps_the_details_handed_over(world, shop):
    invocation_id = _sent(world)

    card = _answer(world, invocation_id, REFUSED)

    assert (card.status, card.error_code) == ("failed", "NOT_ALLOWED")
    assert _reading(world, invocation_id).contact == X


def test_a_first_answer_coming_late_once_checking_again_began_keeps_the_details(world, shop):
    """The database has it `unknown`: not connected then says nothing of the check going now."""
    invocation_id = _unsure(world)
    _confirm(world, invocation_id, member(world), now=AGAIN)

    assert _answer(world, invocation_id, NOT_SENT, now=AGAIN).status == "unknown"
    assert _reading(world, invocation_id).contact == X


@pytest.mark.parametrize("spoil", [_missing, _unreadable], ids=["missing", "unreadable"])
def test_checking_again_with_no_details_to_read_sends_nothing_and_cannot_be_checked_again(world, shop, spoil):
    invocation_id = _unsure(world)
    spoil(world, invocation_id)
    before = _row(world, invocation_id)

    rechecked = _confirm(world, invocation_id, member(world), now=AGAIN)

    assert rechecked.send is None and rechecked.card.status == "unknown"
    row = _row(world, invocation_id)
    assert (row["status"], row["error_code"], row["sent_at"]) == ("unknown", before["error_code"], CONFIRMED)
    assert _listed(world, invocation_id).can_recheck is False
    # Unreadable ones are not deleted: they were handed over.
    assert len(_kept(world)) == (0 if spoil is _missing else 1)


# --- what the other side wrote back, and its `ref` (12.10)


def test_an_ok_answer_keeps_its_ref_and_its_text_as_written(world, shop):
    invocation_id = _sent(world)

    card = _answer(world, invocation_id, DONE)

    assert (card.status, card.result_text) == ("done", DISPLAY)
    assert _reading(world, invocation_id).ref == "ENQ-2027-0001"
    assert _listed(world, invocation_id).ref == "ENQ-2027-0001"


@pytest.mark.parametrize("data", [{"ref": "ENQ 1 +60123456789"}, {"ref": ""}, {"ref": 7}, {}, None],
                         ids=["not as 12.4", "empty", "not text", "none", "no data"])
def test_an_ok_answer_with_no_ref_or_a_malformed_one_is_done_with_none_kept(world, shop, data):
    invocation_id = _sent(world)

    card = _answer(world, invocation_id, client.Answer(client.ANSWERED, status="ok", data=data, display=DISPLAY))

    assert card.status == "done"
    assert _reading(world, invocation_id).ref is None


def test_a_ref_is_kept_the_first_time_only(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, DONE)

    _answer(world, invocation_id, client.Answer(client.ANSWERED, status="ok", data={"ref": "ENQ-OTHER"}))

    assert _reading(world, invocation_id).ref == "ENQ-2027-0001"


def test_an_ok_answer_after_checking_again_keeps_its_ref(world, shop):
    invocation_id = _unsure(world)
    _confirm(world, invocation_id, member(world), now=AGAIN)

    assert _answer(world, invocation_id, DONE, now=AGAIN).status == "done"
    assert _reading(world, invocation_id).ref == "ENQ-2027-0001"


def test_a_callback_first_and_the_answer_after_still_keeps_the_ref(world, shop):
    invocation_id = _sent(world)
    _callback(world, shop, invocation_id, "approved", message="Approved; we call +60123456789", now=REPLIED)

    card = _answer(world, invocation_id, DONE, now=REPLIED + timedelta(seconds=1))

    assert (card.status, card.result_text) == ("approved", "Approved; we call +60123456789")
    assert _reading(world, invocation_id).ref == "ENQ-2027-0001"


@pytest.mark.parametrize(("answer", "status", "text"), [
    (DONE, "done", DISPLAY),
    (WAITING, "pending", "Staff will call +60123456789"),
    (REFUSED, "failed", "Not for 陈小明 at +60123456789"),
], ids=["ok", "pending", "refused"])
def test_every_answers_text_is_stored_as_written_the_details_in_it_included(world, shop, answer, status, text):
    invocation_id = _sent(world)

    _answer(world, invocation_id, answer)

    row = _row(world, invocation_id)
    assert (row["status"], row["result_text"]) == (status, text)


def test_a_callbacks_message_is_stored_as_written(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, WAITING)

    called = _callback(world, shop, invocation_id, "rejected", message="陈小明 +60123456789: not in our area",
                       now=AGAIN)

    assert called.outcome == actions.WRITTEN
    assert _row(world, invocation_id)["result_text"] == "陈小明 +60123456789: not in our area"
    assert _reading(world, invocation_id).contact == X


def test_details_unreadable_still_have_the_text_and_the_ref_stored(world, shop):
    invocation_id = _sent(world)
    _unreadable(world, invocation_id)

    card = _answer(world, invocation_id, DONE)

    assert (card.status, card.result_text) == ("done", DISPLAY)
    assert _reading(world, invocation_id).ref == "ENQ-2027-0001"


def test_details_unreadable_still_have_a_callbacks_message_stored(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, WAITING)
    _unreadable(world, invocation_id)

    _callback(world, shop, invocation_id, "approved", message="Approved for +60123456789", now=AGAIN)

    assert _row(world, invocation_id)["result_text"] == "Approved for +60123456789"


@pytest.mark.parametrize("answer", [DONE, WAITING, REFUSED], ids=["ok", "pending", "refused"])
def test_details_deleted_by_the_command_have_an_answer_write_its_status_only(world, shop, answer):
    invocation_id = _sent(world)
    _deleted_by_the_command(world, invocation_id)

    card = _answer(world, invocation_id, answer)

    row = _row(world, invocation_id)
    assert row["status"] == card.stored != "sending"
    assert (row["summary"], row["result_text"]) == ("", None)
    assert _kept(world) == []


def test_details_deleted_by_the_command_have_a_callback_write_its_status_only(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, WAITING)
    _deleted_by_the_command(world, invocation_id)

    called = _callback(world, shop, invocation_id, "approved", message="Approved for +60123456789", now=AGAIN)

    assert called.outcome == actions.WRITTEN
    row = _row(world, invocation_id)
    assert (row["status"], row["callback_id"], row["result_text"], row["summary"]) == ("approved", "cb-1", None, "")
    assert _kept(world) == []


def test_details_deleted_by_the_command_then_checked_again_send_nothing(world, shop):
    invocation_id = _unsure(world)
    _deleted_by_the_command(world, invocation_id)

    rechecked = _confirm(world, invocation_id, member(world), now=AGAIN)
    late = _answer(world, invocation_id, DONE, now=AGAIN)

    assert rechecked.send is None
    assert (late.status, late.result_text) == ("done", None)
    assert _kept(world) == []


# --- a card with no form, as before


def test_a_card_with_no_form_is_pressed_and_answered_as_before_its_details_never_touched(world, shop):
    first = _make(world, member(world), name=REFUND_NAME).card
    with patch.object(contact_store, "read_contact") as reading, patch.object(
        contact_store, "delete_contact"
    ) as deleting, patch.object(contact_store, "record_sent") as sending, patch.object(
        contact_store, "record_ref"
    ) as refs:
        confirmed = _confirm(world, first.invocation_id, member(world), "0" * 32, now=NOW)
        assert confirmed.send is not None and confirmed.send.contact is None and confirmed.not_through is None
        assert _answer(world, first.invocation_id, NOT_SENT, now=NOW).status == "failed"

        second = _make(world, member(world), name=REFUND_NAME, now=NOW + timedelta(minutes=1)).card
        assert _confirm(world, second.invocation_id, member(world), now=NOW + timedelta(minutes=1)).send
        _answer(world, second.invocation_id, WAITING, now=NOW + timedelta(minutes=1))
        _callback(world, shop, second.invocation_id, "approved", message="Fine", now=NOW + timedelta(minutes=2))
        _answer(world, second.invocation_id, DONE, now=NOW + timedelta(minutes=2))

    for mock in (reading, deleting, sending, refs):
        mock.assert_not_called()
    assert _row(world, second.invocation_id)["result_text"] == "Fine"


# --- what is logged


def test_no_log_line_or_repr_carries_the_details(world, shop, caplog):
    caplog.set_level(logging.DEBUG)
    # Failed first, so that it holds nothing back.
    failed = _sent(world, member(world, OTHER_CONVERSATION))
    _answer(world, failed, NOT_SENT)
    invocation_id, version = _drafted(world, member(world))
    stale = _confirm(world, invocation_id, member(world), "0" * 32)
    confirmed = _confirm(world, invocation_id, member(world), version)
    _answer(world, invocation_id, UNSURE)
    rechecked = _confirm(world, invocation_id, member(world), now=AGAIN)
    _answer(world, invocation_id, DONE, now=AGAIN)

    said = [record.getMessage() for record in caplog.records if record.name.startswith("app.")]
    shown = [repr(value) for value in (stale, confirmed, confirmed.send, rechecked, rechecked.send)]
    for text in said + shown:
        for hidden in ("陈小明", "+60123456789", "chen@example.com", "012-3456789", version, "ENQ-2027-0001"):
            assert hidden not in text
    assert any(invocation_id in line for line in said)
