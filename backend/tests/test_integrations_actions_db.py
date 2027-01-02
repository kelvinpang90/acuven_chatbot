"""A write's card against a database (CHAT-TASK-194, 195).

Making it, pressing "confirm" and what an answer writes (194); cancelling, a
callback's result, the window's list, "seen" and the last five the model is
told of (195). Clearing the cards no one looks at is in
test_integrations_refresh_db.py, with the thread it runs in.

DESIGN_INTEGRATION.md 7, 8, 15.6 and 15.13, and the rules common to 15.7 to 15.14.
Every test here is marked `integration` and starts, as
test_integrations_capabilities_db.py's do, from a database migrated to head as
the demo instance with a tenant, its web chat channel and bot; a shop is
connected, enabled and its two writes opened and listed by the bot. A card is
made at `NOW` from a preview asked for at `ASKED`, unless a test says
otherwise; each call is given its moment. Cards in other states are written
straight in. Nothing is sent: the answers are the client's `Answer` as it would
have given them.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import dataclasses
import itertools
import json
import logging
import threading
from datetime import timedelta
from unittest.mock import patch

import pytest

from app.integrations import actions, capabilities, client
from app.integrations import service as integrations
from tests.test_business_systems_migration import action_row
from tests.test_integrations_capabilities_db import (
    CANCEL,
    CANCEL_NAME,
    ENQUIRY_NAME,
    REFUND,
    REFUND_NAME,
    _bot,
    _close,
    _contact_ready,
    _free,
    _one,
    _open,
    _ready,
    _tighten,
)
from tests.test_integrations_service_db import (
    ACTOR,
    NOW,
    SLUG,
    WAIT,
    _execute,
    _insert,
    _rows,
    _world,
    keys,
)

pytestmark = pytest.mark.integration

ASKED = NOW - timedelta(seconds=3)
MS = timedelta(milliseconds=1)
CONVERSATION = "c0ffee00-0000-4000-8000-000000000001"
OTHER_CONVERSATION = "c0ffee00-0000-4000-8000-000000000002"
MEMBER = "member-green-tree"
OTHER_MEMBER = "member-red-rock"
CUSTOMER_REF = "visitor-blue-door"
INPUT = {"order_number": "A-1", "reason": "颜色不对"}
SUMMARY = "Return one blue T-shirt (M), refund RM 59.00"
TOKEN = "preview-token-apple"

OK = client.Answer(client.ANSWERED, status="ok", display="Refunded RM 59.00 \ud800")
PENDING = client.Answer(client.ANSWERED, status="pending_confirmation", pending_id="RF-1", summary="Refund RM 59")
REFUSED = client.Answer(client.ANSWERED, status="error", error_code="NOT_ALLOWED", message="Not yours \udfff")
UNAVAILABLE = client.Answer(client.ANSWERED, status="error", error_code="UNAVAILABLE", message="Later")
UNSURE = client.Answer(client.UNSURE)
NOT_SENT = client.Answer(client.NOT_SENT)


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
    return _ready(world, REFUND, CANCEL)


def member(world, conversation=CONVERSATION, subject=MEMBER) -> actions.Who:
    return actions.Who(world.channel, conversation, subject)


def anonymous(world, conversation=CONVERSATION) -> actions.Who:
    return actions.Who(world.channel, conversation, None)


def _sql(moment):
    return integrations._sql(moment)


def _in(world, work, **arguments):
    with world.engine.begin() as connection:
        return work(connection, **arguments)


def _usable(world, name=REFUND_NAME) -> capabilities.Usable:
    return _one(world, name).capability


def _make(world, who, *, name=REFUND_NAME, usable=None, input=INPUT, summary=SUMMARY, token=TOKEN, asked_at=None,
          now=NOW) -> actions.Made:
    usable = _usable(world, name) if usable is None else usable
    return _in(
        world, actions.make_card, tenant_id=world.tenant, bot_id=_bot(world), who=who, customer_ref=CUSTOMER_REF,
        usable=usable, input=input, summary=summary, preview_token=token,
        asked_at=now - timedelta(seconds=3) if asked_at is None else asked_at, now=now,
    )


def _card(world, who, **options) -> actions.Card:
    made = _make(world, who, **options)
    assert made.outcome == actions.MADE
    return made.card


def _confirm(world, invocation_id, who, now=NOW) -> actions.Confirmed | None:
    return _in(world, actions.confirm, invocation_id=invocation_id, who=who, bot_id=_bot(world), now=now)


def _answer(world, invocation_id, answer, now=NOW) -> actions.Card | None:
    return _in(world, actions.record_answer, invocation_id=invocation_id, answer=answer, bot_id=_bot(world), now=now)


def _read(world, invocation_id, who, now=NOW) -> actions.Card | None:
    return _in(world, actions.read_card, invocation_id=invocation_id, who=who, bot_id=_bot(world), now=now)


def _holding(world, who, name=REFUND_NAME, now=NOW) -> str | None:
    return _in(world, actions.holding_back, who=who, capability=name, now=now)


def _row(world, invocation_id) -> dict:
    [row] = _rows(world.url, "SELECT * FROM business_action WHERE invocation_id = %s", (invocation_id,))
    if row["input"] is not None:
        row["input"] = json.loads(row["input"])
    return row


def _cards(world) -> list[dict]:
    return _rows(world.url, "SELECT * FROM business_action ORDER BY id")


_numbers = itertools.count(1)


def _put(world, shop, status, *, sent_at=None, conversation=CONVERSATION, subject=MEMBER, capability=REFUND_NAME,
         created_at=None, **overrides) -> str:
    """A card written straight in; it was asked for an hour before NOW, or as it was sent, unless said."""
    invocation_id = f"put-{next(_numbers)}"
    created = created_at or (sent_at - timedelta(seconds=10) if sent_at else NOW - timedelta(hours=1))
    _insert(world.url, "business_action", action_row(
        world.tenant, shop.id, world.channel, invocation_id,
        conversation_id=conversation, subject=subject, capability=capability, risk="write_low", status=status,
        input=json.dumps(actions.stored_input(INPUT)), created_at=_sql(created), updated_at=_sql(created),
        expires_at=_sql(created + timedelta(minutes=10)), sent_at=_sql(sent_at), **overrides,
    ))
    return invocation_id


# --- making a card


def test_a_card_is_a_draft_of_what_was_previewed(world, shop):
    card = _card(world, member(world), asked_at=ASKED)

    row = _row(world, card.invocation_id)
    assert (row["status"], row["capability"], row["risk"], row["integration_id"], row["channel_id"]) == (
        "draft", REFUND_NAME, "write_low", shop.id, world.channel
    )
    assert (row["conversation_id"], row["customer_ref"], row["subject"]) == (CONVERSATION, CUSTOMER_REF, MEMBER)
    assert (row["summary"], row["preview_token"], row["input"]) == (SUMMARY, TOKEN, actions.stored_input(INPUT))
    # Created when the preview was asked for; it waits ten minutes from when it is written.
    assert (row["created_at"], row["updated_at"], row["expires_at"]) == (ASKED, NOW, NOW + timedelta(minutes=10))
    assert (row["sent_at"], row["finished_at"], row["seen_at"], row["error_code"]) == (None, None, None, None)
    assert card.invocation_id[14] == "7" and (card.stored, card.status, card.can_recheck) == ("draft", "draft", False)


def test_a_card_tightened_is_made_at_the_level_in_effect(world, shop):
    _tighten(world, REFUND_NAME, True)

    assert _card(world, member(world)).risk == "write_confirm"


def test_a_contact_role_makes_no_card_before_its_form_is_filled_in(world):
    """DESIGN_CONTACT_FORM.md 12.1: a capability with an address rule is refused, and nothing is written."""
    _contact_ready(world)
    usable = _usable(world, ENQUIRY_NAME)
    assert usable.address_rule == "none"

    with pytest.raises(ValueError, match="address rule"):
        _make(world, anonymous(world), name=ENQUIRY_NAME, input={"topic": "A leak", "details": "Under the sink"})

    assert _cards(world) == []


@pytest.mark.parametrize("address", ["none", "optional", "required"])
def test_any_capability_carrying_an_address_rule_makes_no_card_and_leaves_the_drafts(world, shop, address):
    draft = _card(world, member(world))
    before = _cards(world)

    with pytest.raises(ValueError, match="address rule"):
        _make(world, member(world), usable=dataclasses.replace(_usable(world), address_rule=address))

    assert _cards(world) == before
    assert _row(world, draft.invocation_id)["status"] == "draft"


def test_a_new_card_cancels_the_conversations_draft_still_waiting(world, shop):
    old = _card(world, member(world), now=NOW - timedelta(minutes=9))
    elsewhere = _card(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME, now=NOW - timedelta(minutes=9))

    new = _card(world, member(world), name=CANCEL_NAME)

    row = _row(world, old.invocation_id)
    assert (row["status"], row["error_code"], row["finished_at"], row["seen_at"]) == ("cancelled", None, NOW, None)
    assert (row["input"], row["preview_token"], row["updated_at"]) == (None, None, NOW)
    assert _row(world, elsewhere.invocation_id)["status"] == "draft"
    assert _row(world, new.invocation_id)["status"] == "draft"


def test_a_new_card_expires_the_conversations_draft_at_its_expiry_and_takes_it_as_seen(world, shop):
    old = _card(world, anonymous(world), now=NOW - timedelta(minutes=10))

    _card(world, anonymous(world))

    row = _row(world, old.invocation_id)
    assert (row["status"], row["finished_at"], row["seen_at"]) == ("expired", NOW, NOW)
    assert (row["input"], row["preview_token"]) == (None, None)


@pytest.mark.parametrize(
    ("status", "sent_ago", "held"),
    [
        ("sending", timedelta(seconds=30) - MS, "sending"),
        ("sending", timedelta(seconds=30), "unknown"),
        ("unknown", timedelta(hours=23) - MS, "unknown"),
        ("unknown", timedelta(hours=23), None),
        ("sending", timedelta(days=2), None),
        ("pending", timedelta(minutes=5), None),
        ("failed", timedelta(minutes=5), None),
    ],
    ids=["sending", "sending 30 s", "unknown", "unknown 23 h", "sending two days", "pending", "failed"],
)
def test_a_member_sending_or_unsure_of_the_same_capability_holds_a_new_card_back(world, shop, status, sent_ago, held):
    """C-3: from another conversation of theirs too; 30 seconds and 23 hours count once reached."""
    _put(world, shop, status, sent_at=NOW - sent_ago, conversation=OTHER_CONVERSATION)
    before = _cards(world)

    assert _holding(world, member(world)) == held
    made = _make(world, member(world))

    if held is None:
        assert made.outcome == actions.MADE
    else:
        assert made == actions.Made(held)
        assert _cards(world) == before
    # Another capability, another member: never held back.
    assert _holding(world, member(world), CANCEL_NAME) is None
    assert _holding(world, member(world, subject=OTHER_MEMBER)) is None


def test_an_anonymous_visitor_is_held_back_by_their_own_conversation_only(world, shop):
    _put(world, shop, "sending", sent_at=NOW - timedelta(seconds=5), subject=None, conversation=OTHER_CONVERSATION)

    assert _holding(world, anonymous(world)) is None
    assert _make(world, anonymous(world)).outcome == actions.MADE
    assert _holding(world, anonymous(world, OTHER_CONVERSATION)) == "sending"
    assert _make(world, anonymous(world, OTHER_CONVERSATION)) == actions.Made("sending")


def _tightened(world, shop):
    _tighten(world, REFUND_NAME, True)


def _closed(world, shop):
    _close(world, REFUND_NAME)


def _moved(world, shop):
    _execute(world.url, "UPDATE integration SET base_url = 'https://new-shop.example.com' WHERE id = %s", (shop.id,))


def _renamed(world, shop):
    _execute(world.url, "UPDATE integration SET tenant_ref = 'tenant-pear' WHERE id = %s", (shop.id,))


@pytest.mark.parametrize("change", [_tightened, _closed, _moved, _renamed],
                         ids=["level", "closed", "address", "tenant_ref"])
def test_no_card_is_made_once_the_capability_is_not_what_was_previewed(world, shop, change):
    previewed = _usable(world)
    change(world, shop)
    before = _cards(world)

    assert _make(world, member(world), usable=previewed) == actions.Made(actions.CHANGED)
    assert _cards(world) == before


@pytest.mark.parametrize(
    ("status", "sent_at", "made"),
    [
        ("done", ASKED, False),
        ("pending", ASKED + timedelta(seconds=1), False),
        ("failed", ASKED, True),
        ("done", ASKED - MS, True),
    ],
    ids=["done as it was asked for", "pending since", "failed since", "done before"],
)
def test_no_card_is_made_once_the_same_request_was_sent_while_it_was_previewed(world, shop, status, sent_at, made):
    _put(world, shop, status, sent_at=sent_at, conversation=OTHER_CONVERSATION)
    before = _cards(world)

    outcome = _make(world, member(world), asked_at=ASKED).outcome

    assert outcome == (actions.MADE if made else actions.SENT_MEANWHILE)
    if not made:
        assert _cards(world) == before


def test_a_preview_token_with_a_lone_surrogate_makes_no_card_and_the_summary_is_cleaned(world, shop):
    before = _cards(world)

    assert _make(world, member(world), token="token-\ud800") == actions.Made(actions.BAD_TOKEN)
    assert _cards(world) == before

    card = _card(world, member(world), summary="Refund \udfff RM 59.00", token="令牌-😀")
    row = _row(world, card.invocation_id)
    assert (row["summary"], row["preview_token"]) == ("Refund � RM 59.00", "令牌-😀")


# --- pressing "confirm": 15.13's table, row by row


def test_pressing_a_draft_sends_it_and_pressing_again_does_not(world, shop):
    """The last row of the drafts, and `sending` (C-4)."""
    card = _card(world, member(world))

    pressed = _confirm(world, card.invocation_id, member(world), now=NOW + timedelta(seconds=1))

    assert (pressed.before.status, pressed.card.status, pressed.card.stored) == ("draft", "sending", "sending")
    send = pressed.send
    assert (send.invocation_id, send.risk, send.input, send.preview_token, send.again) == (
        card.invocation_id, "write_low", INPUT, TOKEN, False
    )
    assert send.ready.capability.name == REFUND_NAME and send.ready.endpoint.public_id == shop.public_id
    row = _row(world, card.invocation_id)
    assert (row["status"], row["sent_at"], row["finished_at"]) == ("sending", NOW + timedelta(seconds=1), None)
    assert row["input"] == actions.stored_input(INPUT)

    again = _confirm(world, card.invocation_id, member(world), now=NOW + timedelta(seconds=2))

    assert again.send is None and again.card.status == "sending"
    assert _row(world, card.invocation_id) == row


def test_pressing_a_draft_at_its_expiry_expires_it(world, shop):
    """A card left for 10 minutes, exactly; a millisecond before, it is sent."""
    card = _card(world, member(world))
    kept = _card(world, member(world, OTHER_CONVERSATION))

    pressed = _confirm(world, card.invocation_id, member(world), now=NOW + timedelta(minutes=10))

    assert pressed.send is None and (pressed.before.status, pressed.card.status) == ("expired", "expired")
    row = _row(world, card.invocation_id)
    assert (row["status"], row["finished_at"], row["seen_at"], row["sent_at"]) == (
        "expired", NOW + timedelta(minutes=10), None, None
    )
    assert (row["input"], row["preview_token"]) == (None, None)
    later = _confirm(world, kept.invocation_id, member(world, OTHER_CONVERSATION), now=NOW + timedelta(minutes=10) - MS)
    assert later.send is not None


@pytest.mark.parametrize(("change", "code"), [(_closed, "CLOSED"), (_tightened, "RISK_CHANGED")],
                         ids=["closed", "level changed"])
def test_pressing_a_draft_whose_capability_closed_or_level_changed_cancels_it(world, shop, change, code):
    card = _card(world, member(world))
    change(world, shop)

    pressed = _confirm(world, card.invocation_id, member(world))

    assert pressed.send is None and pressed.card.status == "cancelled"
    row = _row(world, card.invocation_id)
    assert (row["status"], row["error_code"], row["finished_at"], row["input"], row["preview_token"]) == (
        "cancelled", code, NOW, None, None
    )


@pytest.mark.parametrize(
    ("status", "sent_at", "cancelled"),
    [
        ("sending", NOW - timedelta(seconds=10), True),
        ("unknown", NOW - timedelta(hours=23) + MS, True),
        ("unknown", NOW - timedelta(hours=23), False),
        # Sent after this card was asked for: two tabs pressing two cards one after the other.
        ("done", ASKED, True),
        ("pending", ASKED + MS, True),
        ("failed", ASKED, False),
        ("done", ASKED - MS, False),
    ],
    ids=["sending", "unknown", "unknown 23 h", "done since", "pending since", "failed since", "done before"],
)
def test_pressing_a_draft_another_request_of_the_same_holds_back_cancels_it_without_a_code(
    world, shop, status, sent_at, cancelled
):
    card = _card(world, member(world), asked_at=ASKED)
    _put(world, shop, status, sent_at=sent_at, conversation=OTHER_CONVERSATION)

    pressed = _confirm(world, card.invocation_id, member(world))

    row = _row(world, card.invocation_id)
    if cancelled:
        assert pressed.send is None
        assert (row["status"], row["error_code"], row["finished_at"], row["input"]) == ("cancelled", None, NOW, None)
    else:
        assert pressed.send is not None and row["status"] == "sending"


def _sent(world, who=None, now=NOW, name=REFUND_NAME) -> str:
    who = member(world) if who is None else who
    card = _card(world, who, now=now, name=name)
    assert _confirm(world, card.invocation_id, who, now=now).send is not None
    return card.invocation_id


def test_sending_is_left_alone_for_30_seconds_and_checked_again_once_they_have_passed(world, shop):
    invocation_id = _sent(world)

    early = _confirm(world, invocation_id, member(world), now=NOW + timedelta(seconds=30) - MS)
    assert early.send is None and _row(world, invocation_id)["status"] == "sending"

    pressed = _confirm(world, invocation_id, member(world), now=NOW + timedelta(seconds=30))

    assert (pressed.before.stored, pressed.before.status, pressed.before.can_recheck) == ("sending", "unknown", True)
    assert pressed.send.again is True and pressed.send.input == INPUT and pressed.send.preview_token == TOKEN
    row = _row(world, invocation_id)
    # First sent stays when it was first sent.
    assert (row["status"], row["sent_at"], row["updated_at"]) == ("unknown", NOW, NOW + timedelta(seconds=30))


def test_a_sending_left_by_a_deploy_and_pressed_two_days_later_is_only_written_unknown(world, shop):
    invocation_id = _sent(world)

    pressed = _confirm(world, invocation_id, member(world), now=NOW + timedelta(days=2))

    assert pressed.send is None
    assert (pressed.card.status, pressed.card.late, pressed.card.can_recheck) == ("unknown", True, False)
    row = _row(world, invocation_id)
    # Only the cleaning thread empties these.
    assert (row["status"], row["finished_at"], row["input"], row["preview_token"]) == (
        "unknown", None, actions.stored_input(INPUT), TOKEN
    )


def test_checking_again_goes_under_the_cards_own_level_and_clears_its_code(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, UNSURE)
    _close(world, REFUND_NAME)

    shut = _confirm(world, invocation_id, member(world), now=NOW + timedelta(minutes=1))

    assert shut.send is None and (shut.card.status, shut.card.error_code, shut.card.can_recheck) == (
        "unknown", "CLOSED", False
    )
    assert _read(world, invocation_id, member(world)).can_recheck is False
    # Open again, tightened: it can be checked again, under the level it was sent at.
    _open(world, REFUND_NAME, tightened=True)
    assert _read(world, invocation_id, member(world)).can_recheck is True

    pressed = _confirm(world, invocation_id, member(world), now=NOW + timedelta(minutes=2))

    assert (pressed.send.again, pressed.send.risk, pressed.send.ready.capability.effective_risk) == (
        True, "write_low", "write_confirm"
    )
    assert (pressed.card.status, pressed.card.error_code) == ("unknown", None)


def test_an_unknown_is_checked_again_until_23_hours_and_only_written_unknown_from_then(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, UNSURE)

    assert _confirm(world, invocation_id, member(world), now=NOW + timedelta(hours=23) - MS).send is not None
    late = _confirm(world, invocation_id, member(world), now=NOW + timedelta(hours=23))

    assert late.send is None and (late.before.late, late.card.status, late.card.can_recheck) == (True, "unknown", False)
    assert _row(world, invocation_id)["status"] == "unknown"


@pytest.mark.parametrize("status", ["pending", "done", "failed", "approved", "rejected", "lapsed", "cancelled",
                                    "expired"])
def test_pressing_any_other_card_changes_nothing(world, shop, status):
    sent_at = None if status in ("cancelled", "expired") else NOW - timedelta(minutes=5)
    invocation_id = _put(world, shop, status, sent_at=sent_at)
    before = _row(world, invocation_id)

    pressed = _confirm(world, invocation_id, member(world))

    assert pressed.send is None and pressed.card.status == status
    assert _row(world, invocation_id) == before


# --- whose a card is


def test_a_card_not_the_askers_is_no_card_to_read_or_press(world, shop):
    members = _card(world, member(world))
    anonymous_card = _card(world, anonymous(world, OTHER_CONVERSATION))
    before = _cards(world)

    for invocation_id, who in [
        (members.invocation_id, member(world, subject=OTHER_MEMBER)),
        (members.invocation_id, anonymous(world)),
        # Never sent: only the conversation it was made in.
        (members.invocation_id, member(world, OTHER_CONVERSATION)),
        (anonymous_card.invocation_id, anonymous(world)),
        (anonymous_card.invocation_id, member(world, OTHER_CONVERSATION)),
        ("no-such-invocation", member(world)),
    ]:
        assert _read(world, invocation_id, who) is None
        assert _confirm(world, invocation_id, who) is None
    assert _cards(world) == before


def test_a_member_reads_and_checks_again_a_card_sent_from_another_conversation(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, UNSURE)
    elsewhere = member(world, OTHER_CONVERSATION)

    card = _read(world, invocation_id, elsewhere, now=NOW + timedelta(minutes=1))

    assert (card.status, card.can_recheck, card.conversation_id) == ("unknown", True, CONVERSATION)
    assert _confirm(world, invocation_id, elsewhere, now=NOW + timedelta(minutes=1)).send.again is True
    # An anonymous visitor's, never.
    assert _read(world, invocation_id, anonymous(world)) is None


# --- what an answer writes


def test_an_answer_with_a_result_settles_the_card_and_empties_its_input(world, shop):
    done = _sent(world)
    # Another capability: the first, sending, would hold a card of its own back.
    failed = _sent(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME)

    card = _answer(world, done, OK, now=NOW + timedelta(seconds=2))
    _answer(world, failed, REFUSED, now=NOW + timedelta(seconds=2))

    assert (card.status, card.result_text) == ("done", "Refunded RM 59.00 �")
    row = _row(world, done)
    assert (row["status"], row["result_text"], row["error_code"], row["finished_at"]) == (
        "done", "Refunded RM 59.00 �", None, NOW + timedelta(seconds=2)
    )
    assert (row["input"], row["preview_token"]) == (None, None)
    row = _row(world, failed)
    assert (row["status"], row["error_code"], row["result_text"], row["input"], row["preview_token"]) == (
        "failed", "NOT_ALLOWED", "Not yours �", None, None
    )


def test_an_answer_waiting_for_staff_keeps_the_input_until_the_result(world, shop):
    invocation_id = _sent(world)

    _answer(world, invocation_id, PENDING)

    row = _row(world, invocation_id)
    assert (row["status"], row["pending_id"], row["result_text"], row["finished_at"]) == (
        "pending", "RF-1", "Refund RM 59", None
    )
    assert row["input"] == actions.stored_input(INPUT)


def test_a_first_answer_coming_late_once_checking_again_began_is_not_written_as_not_done(world, shop):
    invocation_id = _sent(world)
    assert _confirm(world, invocation_id, member(world), now=NOW + timedelta(seconds=30)).send.again

    # The first request's answer comes now: it never got there.
    card = _answer(world, invocation_id, NOT_SENT, now=NOW + timedelta(seconds=31))

    assert card.status == "unknown" and _row(world, invocation_id)["status"] == "unknown"
    assert _answer(world, invocation_id, PENDING, now=NOW + timedelta(seconds=32)).status == "pending"


def test_a_first_answer_not_sent_is_not_done(world, shop):
    invocation_id = _sent(world)

    assert _answer(world, invocation_id, NOT_SENT).status == "failed"
    assert _row(world, invocation_id)["error_code"] is None


def test_checking_again_while_it_cannot_look_stores_nothing_and_an_answer_clears_the_code(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, UNSURE)
    _execute(world.url, "UPDATE business_action SET error_code = 'CLOSED' WHERE invocation_id = %s", (invocation_id,))
    before = _row(world, invocation_id)

    _answer(world, invocation_id, UNAVAILABLE, now=NOW + timedelta(minutes=1))
    _answer(world, invocation_id, UNSURE, now=NOW + timedelta(minutes=1))

    assert _row(world, invocation_id) == before
    _answer(world, invocation_id, OK, now=NOW + timedelta(minutes=2))
    assert (_row(world, invocation_id)["status"], _row(world, invocation_id)["error_code"]) == ("done", None)


def test_a_callback_that_came_first_is_kept_and_its_pending_id_filled_in(world, shop):
    invocation_id = _sent(world)
    _execute(world.url, "UPDATE business_action SET status = 'approved', result_text = 'Approved', "
                        "callback_id = 'cb-1', finished_at = %s, input = NULL, preview_token = NULL "
                        "WHERE invocation_id = %s", (_sql(NOW + timedelta(seconds=1)), invocation_id))

    card = _answer(world, invocation_id, PENDING, now=NOW + timedelta(seconds=2))

    assert (card.status, card.result_text, card.pending_id) == ("approved", "Approved", "RF-1")
    row = _row(world, invocation_id)
    assert (row["status"], row["result_text"], row["callback_id"], row["finished_at"]) == (
        "approved", "Approved", "cb-1", NOW + timedelta(seconds=1)
    )
    # A number there already is kept, and any other answer writes nothing.
    before = row
    _answer(world, invocation_id, client.Answer(client.ANSWERED, status="pending_confirmation", pending_id="RF-2"))
    _answer(world, invocation_id, REFUSED)
    assert _row(world, invocation_id) == before


def test_an_answer_for_no_card_is_none(world, shop):
    assert _answer(world, "no-such-invocation", OK) is None


# --- the input, to the letter


def test_the_input_sent_is_the_one_previewed_to_the_letter(world, shop):
    value = {"z_last": 1, "amount": 123456789012345678901234567890123, "a_first": {"y": [3, 2, 1], "b": None},
             "reason": "颜色不对 \ud800"}
    card = _card(world, member(world), input=value)

    stored = _row(world, card.invocation_id)["input"]
    pressed = _confirm(world, card.invocation_id, member(world))

    assert stored == actions.stored_input(value)
    assert json.dumps(pressed.send.input) == json.dumps(value)
    assert list(pressed.send.input) == ["z_last", "amount", "a_first", "reason"]
    assert pressed.send.input["amount"] == 123456789012345678901234567890123


# --- two connections at once


def _press_together(world, shop, pressed):
    """Each (invocation id, who) pressed on its own connection after a plain read, while the integration is held."""
    bot = _bot(world)
    results, errors = {}, []
    read = threading.Barrier(len(pressed) + 1)

    def press(index, invocation_id, who):
        try:
            with world.engine.connect() as connection, connection.begin():
                # The plain read fixes the transaction's snapshot: the card is a draft in it.
                seen = actions.read_card(connection, invocation_id=invocation_id, who=who, bot_id=bot, now=NOW)
                assert seen.status == "draft"
                read.wait(30)
                results[index] = actions.confirm(
                    connection, invocation_id=invocation_id, who=who, bot_id=bot, now=NOW + timedelta(seconds=1)
                )
        except Exception as error:  # judged by the test
            errors.append(error)
            read.abort()

    with world.engine.connect() as blocker:
        transaction = blocker.begin()
        blocker.exec_driver_sql(f"SELECT id FROM integration WHERE id = {shop.id} FOR UPDATE")
        threads = [threading.Thread(target=press, args=(index, *each)) for index, each in enumerate(pressed)]
        for thread in threads:
            thread.start()
        read.wait(30)
        threads[0].join(WAIT)
        assert all(thread.is_alive() for thread in threads) and not results and not errors
        transaction.commit()
        for thread in threads:
            thread.join(30)

    assert not any(thread.is_alive() for thread in threads) and errors == []
    return [results[index] for index in range(len(pressed))]


def test_two_connections_pressing_one_card_at_once_send_it_once(world, shop):
    card = _card(world, member(world))

    pressed = _press_together(world, shop, [(card.invocation_id, member(world))] * 2)

    assert sorted(result.send is not None for result in pressed) == [False, True]
    assert [result.card.status for result in pressed] == ["sending", "sending"]


def test_two_cards_of_one_member_pressed_at_once_send_one(world, shop):
    first = _card(world, member(world))
    second = _card(world, member(world, OTHER_CONVERSATION))

    pressed = _press_together(
        world, shop, [(first.invocation_id, member(world)), (second.invocation_id, member(world, OTHER_CONVERSATION))]
    )

    assert sorted(result.send is not None for result in pressed) == [False, True]
    assert sorted(result.card.status for result in pressed) == ["cancelled", "sending"]


def test_two_cards_of_one_member_pressed_one_after_the_other_send_one(world, shop):
    first = _card(world, member(world))
    second = _card(world, member(world, OTHER_CONVERSATION))

    assert _confirm(world, first.invocation_id, member(world), now=NOW + timedelta(seconds=1)).send is not None
    _answer(world, first.invocation_id, OK, now=NOW + timedelta(seconds=2))
    later = _confirm(world, second.invocation_id, member(world, OTHER_CONVERSATION), now=NOW + timedelta(seconds=5))

    assert later.send is None and later.card.status == "cancelled" and later.card.error_code is None


def test_making_a_card_waits_on_the_tenant_an_operator_holds_and_holds_no_integration_meanwhile(world, shop):
    previewed = _usable(world)
    bot = _bot(world)
    capability = _rows(world.url, "SELECT id FROM integration_capability WHERE name = %s", (REFUND_NAME,))[0]["id"]
    results, errors = [], []

    def make():
        try:
            with world.engine.begin() as connection:
                results.append(actions.make_card(
                    connection, tenant_id=world.tenant, bot_id=bot, who=member(world), customer_ref=CUSTOMER_REF,
                    usable=previewed, input=INPUT, summary=SUMMARY, preview_token=TOKEN, asked_at=ASKED, now=NOW,
                ))
        except Exception as error:  # judged by the test
            errors.append(error)

    with world.engine.connect() as connection:
        transaction = connection.begin()
        # The first lock the operator's close takes.
        connection.exec_driver_sql(f"SELECT id FROM tenant WHERE id = {world.tenant} FOR UPDATE")
        thread = threading.Thread(target=make)
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results and not errors
        assert _free(world.url, "integration", shop.id) and _free(world.url, "integration_capability", capability)
        capabilities.close_capability(connection, actor=ACTOR, slug=SLUG, kind="shop", name=REFUND_NAME)
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive() and errors == []
    # Closed first: no card.
    assert results == [actions.Made(actions.CHANGED)]
    assert _cards(world) == []


# --- cancelling (CHAT-TASK-195)


def _cancel(world, invocation_id, who, now=NOW) -> actions.Cancelled | None:
    return _in(world, actions.cancel, invocation_id=invocation_id, who=who, bot_id=_bot(world), now=now)


def test_cancelling_a_draft_cancels_it_and_one_at_its_expiry_expires_it(world, shop):
    card = _card(world, member(world))
    late = _card(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME)

    cancelled = _cancel(world, card.invocation_id, member(world), now=NOW + timedelta(minutes=10) - MS)
    expired = _cancel(world, late.invocation_id, member(world, OTHER_CONVERSATION), now=NOW + timedelta(minutes=10))

    assert (cancelled.before.status, cancelled.card.status) == ("draft", "cancelled")
    row = _row(world, card.invocation_id)
    assert (row["status"], row["error_code"], row["finished_at"], row["seen_at"], row["input"], row["preview_token"]) == (
        "cancelled", None, NOW + timedelta(minutes=10) - MS, None, None, None
    )
    assert (expired.before.status, expired.card.status) == ("expired", "expired")
    row = _row(world, late.invocation_id)
    assert (row["status"], row["finished_at"], row["input"], row["preview_token"]) == (
        "expired", NOW + timedelta(minutes=10), None, None
    )
    # Pressing "confirm" afterwards sends nothing.
    assert _confirm(world, card.invocation_id, member(world)).send is None


@pytest.mark.parametrize("status", ["sending", "unknown", "pending", "done", "failed", "approved", "cancelled",
                                    "expired"])
def test_cancelling_a_card_no_longer_a_draft_changes_nothing(world, shop, status):
    sent_at = None if status in ("cancelled", "expired") else NOW - timedelta(seconds=5)
    invocation_id = _put(world, shop, status, sent_at=sent_at)
    before = _row(world, invocation_id)

    cancelled = _cancel(world, invocation_id, member(world))

    assert cancelled.before.status == cancelled.card.status == status
    assert _row(world, invocation_id) == before


def test_a_card_not_the_askers_is_no_card_to_cancel(world, shop):
    card = _card(world, member(world))
    before = _cards(world)

    for who in (member(world, OTHER_CONVERSATION), member(world, subject=OTHER_MEMBER), anonymous(world)):
        assert _cancel(world, card.invocation_id, who) is None
    assert _cancel(world, "no-such-invocation", member(world)) is None
    assert _cards(world) == before


# --- a callback's result (CHAT-TASK-195)


def _callback(world, shop, invocation_id, outcome="approved", *, callback_id="cb-1", pending_id=None, message=None,
              integration_id=None, now=NOW) -> actions.Called | None:
    return _in(
        world, actions.record_callback, integration_id=shop.id if integration_id is None else integration_id,
        invocation_id=invocation_id, outcome=outcome, callback_id=callback_id, pending_id=pending_id,
        message=message, now=now,
    )


def test_a_callback_settles_a_card_waiting_for_staff(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, PENDING)

    called = _callback(world, shop, invocation_id, message="Approved \ud800", pending_id="RF-2",
                       now=NOW + timedelta(hours=1))

    assert (called.outcome, called.card.status) == (actions.WRITTEN, "approved")
    row = _row(world, invocation_id)
    assert (row["status"], row["callback_id"], row["result_text"], row["error_code"]) == (
        "approved", "cb-1", "Approved �", None
    )
    # The number there already is kept.
    assert (row["pending_id"], row["finished_at"], row["updated_at"]) == (
        "RF-1", NOW + timedelta(hours=1), NOW + timedelta(hours=1)
    )
    assert (row["input"], row["preview_token"]) == (None, None)


def test_a_callback_without_a_message_empties_the_result_text(world, shop):
    """So that "approved" does not stand over "waiting for staff"."""
    invocation_id = _sent(world)
    _answer(world, invocation_id, PENDING)

    _callback(world, shop, invocation_id, "rejected")

    row = _row(world, invocation_id)
    assert (row["status"], row["result_text"]) == ("rejected", None)


def test_a_callback_before_the_answer_is_taken_and_fills_in_the_number(world, shop):
    """Callback first (8.4): the row was there before the request went out; the answer then writes nothing back."""
    invocation_id = _sent(world)

    called = _callback(world, shop, invocation_id, "expired", pending_id="RF-1 \udfff", message="Lapsed")

    assert called.card.status == "lapsed"
    row = _row(world, invocation_id)
    assert (row["status"], row["pending_id"], row["result_text"]) == ("lapsed", "RF-1 �", "Lapsed")
    _answer(world, invocation_id, PENDING, now=NOW + timedelta(seconds=1))
    assert _row(world, invocation_id) == row


def test_a_callback_for_an_unknown_clears_its_code(world, shop):
    invocation_id = _put(world, shop, "unknown", sent_at=NOW - timedelta(days=2), error_code="CLOSED")

    _callback(world, shop, invocation_id, "approved")

    row = _row(world, invocation_id)
    assert (row["status"], row["error_code"], row["callback_id"]) == ("approved", None, "cb-1")


def test_a_callback_for_the_same_result_again_changes_nothing(world, shop):
    invocation_id = _sent(world)
    _callback(world, shop, invocation_id, "approved", message="Approved")
    before = _row(world, invocation_id)

    called = _callback(world, shop, invocation_id, "approved", callback_id="cb-2", message="Approved again",
                       now=NOW + timedelta(minutes=1))

    assert (called.outcome, called.card.status) == (actions.SAME, "approved")
    assert _row(world, invocation_id) == before


@pytest.mark.parametrize("stored", ["approved", "done", "failed"])
def test_a_callback_with_another_result_keeps_the_first_and_is_logged(world, shop, caplog, stored):
    invocation_id = _put(world, shop, stored, sent_at=NOW - timedelta(minutes=5), result_text="First words",
                         finished_at=_sql(NOW - timedelta(minutes=1)))
    before = _row(world, invocation_id)

    with caplog.at_level(logging.ERROR, logger=actions.logger.name):
        called = _callback(world, shop, invocation_id, "rejected", message="Second words")

    assert (called.outcome, called.card.status) == (actions.KEPT, stored)
    assert _row(world, invocation_id) == before
    said = [record.getMessage() for record in caplog.records if record.name == actions.logger.name]
    assert said == [f"business action {invocation_id}: a callback said rejected, it is {stored} already; "
                    "the first is kept"]
    assert "Second words" not in said[0] and "cb-1" not in said[0]


@pytest.mark.parametrize("status", ["draft", "cancelled", "expired"])
def test_a_callback_for_a_card_never_sent_is_as_for_none(world, shop, status):
    invocation_id = _put(world, shop, status, created_at=NOW - timedelta(minutes=1))
    before = _cards(world)

    assert _callback(world, shop, invocation_id) is None
    assert _cards(world) == before


def test_a_callback_from_another_integration_or_for_no_card_is_as_for_none(world, shop):
    invocation_id = _sent(world)
    before = _cards(world)

    assert _callback(world, shop, invocation_id, integration_id=shop.id + 1000) is None
    assert _callback(world, shop, "no-such-invocation") is None
    assert _callback(world, shop, None) is None
    assert _cards(world) == before


def test_a_callbacks_outcome_out_of_the_contract_is_refused(world, shop):
    invocation_id = _sent(world)

    with pytest.raises(ValueError):
        _callback(world, shop, invocation_id, "lapsed")


# --- the window's list (CHAT-TASK-195)


def _list(world, who, now=NOW) -> list[actions.Shown]:
    return _in(world, actions.window_cards, who=who, bot_id=_bot(world), now=now)


def _ids(shown) -> list[str]:
    return [card.invocation_id for card in shown]


def test_a_member_sees_cards_sent_from_any_conversation_but_those_never_sent_only_in_their_own(world, shop):
    here = _card(world, member(world))
    there = _card(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME)
    sent_there = _put(world, shop, "pending", sent_at=NOW - timedelta(days=1), conversation=OTHER_CONVERSATION)
    cancelled_there = _put(world, shop, "cancelled", conversation=OTHER_CONVERSATION,
                           finished_at=_sql(NOW - timedelta(minutes=1)))
    _put(world, shop, "pending", sent_at=NOW - timedelta(days=1), subject=OTHER_MEMBER)
    anonymous_here = _put(world, shop, "pending", sent_at=NOW - timedelta(days=1), subject=None)

    assert _ids(_list(world, member(world))) == [here.invocation_id, sent_there]
    assert _ids(_list(world, member(world, OTHER_CONVERSATION))) == [there.invocation_id, sent_there, cancelled_there]
    # An anonymous visitor's, only in their own conversation.
    assert _ids(_list(world, anonymous(world))) == [anonymous_here]
    assert _list(world, anonymous(world, OTHER_CONVERSATION)) == []


def test_the_window_lists_each_card_for_30_minutes_or_30_days_and_not_once_they_have_passed(world, shop):
    minutes, days = timedelta(minutes=30), timedelta(days=30)
    expected = {
        # A draft still in the database at its expiry is expired then.
        _put(world, shop, "draft", created_at=NOW - timedelta(minutes=40) + MS): True,
        _put(world, shop, "draft", created_at=NOW - timedelta(minutes=40)): False,
        _put(world, shop, "cancelled", finished_at=_sql(NOW - minutes + MS)): True,
        _put(world, shop, "expired", finished_at=_sql(NOW - minutes), seen_at=_sql(NOW - MS)): False,
        _put(world, shop, "pending", sent_at=NOW - days + MS): True,
        _put(world, shop, "unknown", sent_at=NOW - days): False,
        _put(world, shop, "done", sent_at=NOW - days - MS, finished_at=_sql(NOW - days + MS)): True,
        _put(world, shop, "failed", sent_at=NOW - days - MS, finished_at=_sql(NOW - days)): False,
        _put(world, shop, "approved", sent_at=NOW - timedelta(days=1), finished_at=_sql(NOW - timedelta(days=1)),
             seen_at=_sql(NOW - minutes + MS)): True,
        _put(world, shop, "rejected", sent_at=NOW - timedelta(days=1), finished_at=_sql(NOW - timedelta(hours=1)),
             seen_at=_sql(NOW - minutes)): False,
        # Done long ago and only just told, in another conversation: another tab open at once is updated.
        _put(world, shop, "done", sent_at=NOW - timedelta(days=90), finished_at=_sql(NOW - timedelta(days=90)),
             seen_at=_sql(NOW - timedelta(minutes=1)), conversation=OTHER_CONVERSATION): True,
    }

    assert _ids(_list(world, member(world))) == [invocation_id for invocation_id, kept in expected.items() if kept]


def test_each_card_carries_what_15_6_lists_worked_out_here(world, shop):
    shown_at = NOW + timedelta(seconds=1)
    draft = _card(world, member(world), name=CANCEL_NAME)
    same = _put(world, shop, "pending", sent_at=NOW - timedelta(hours=1), conversation=OTHER_CONVERSATION,
                pending_id="RF-1", result_text=SUMMARY)
    differs = _put(world, shop, "pending", sent_at=NOW - timedelta(hours=1), pending_id="RF-2",
                   result_text="Refund RM 59.00, waiting for staff")
    told = _put(world, shop, "failed", sent_at=NOW - timedelta(hours=1), finished_at=_sql(NOW - timedelta(hours=1)),
                error_code="NOT_ALLOWED", result_text="Not yours", seen_at=_sql(NOW - timedelta(minutes=1)))
    # Sending 30 seconds, exactly: unsure, and it can be checked again.
    sending = _put(world, shop, "sending", sent_at=shown_at - timedelta(seconds=30))

    shown = {card.invocation_id: card for card in _list(world, member(world), now=shown_at)}

    assert shown == {
        draft.invocation_id: actions.Shown(draft.invocation_id, "draft", None, SUMMARY, None, 599, False, True, False),
        same: actions.Shown(same, "pending", None, SUMMARY, None, None, False, True, False),
        differs: actions.Shown(differs, "pending", None, SUMMARY, "Refund RM 59.00, waiting for staff", None, False,
                               True, False),
        told: actions.Shown(told, "failed", "NOT_ALLOWED", SUMMARY, "Not yours", None, False, True, True),
        sending: actions.Shown(sending, "unknown", None, SUMMARY, None, None, True, True, False),
    }
    anonymous_draft = _card(world, anonymous(world, OTHER_CONVERSATION))
    assert _list(world, anonymous(world, OTHER_CONVERSATION)) == [
        actions.Shown(anonymous_draft.invocation_id, "draft", None, SUMMARY, None, 600, False, False, False)
    ]


def test_a_card_checked_again_while_closed_can_be_checked_again_once_open_again(world, shop):
    invocation_id = _sent(world)
    _answer(world, invocation_id, UNSURE)
    _close(world, REFUND_NAME)
    assert _confirm(world, invocation_id, member(world), now=NOW + timedelta(minutes=1)).card.error_code == "CLOSED"

    [shut] = _list(world, member(world), now=NOW + timedelta(minutes=2))
    _open(world, REFUND_NAME)
    [opened] = _list(world, member(world), now=NOW + timedelta(minutes=3))
    [late] = _list(world, member(world), now=NOW + timedelta(hours=23))

    assert (shut.status, shut.error_code, shut.can_recheck) == ("unknown", "CLOSED", False)
    assert (opened.status, opened.error_code, opened.can_recheck) == ("unknown", "CLOSED", True)
    assert (late.status, late.can_recheck) == ("unknown", False)


# --- "seen" (CHAT-TASK-195)


def _seen(world, invocation_id, who, now=NOW) -> actions.Seen | None:
    return _in(world, actions.report_seen, invocation_id=invocation_id, who=who, bot_id=_bot(world), now=now)


@pytest.mark.parametrize(
    ("status", "wrote"),
    [("approved", True), ("rejected", True), ("lapsed", True), ("done", True), ("failed", True), ("expired", True),
     ("pending", False), ("unknown", False), ("sending", False), ("cancelled", False)],
)
def test_seen_is_written_the_first_time_and_only_for_a_result(world, shop, status, wrote):
    sent_at = None if status in ("cancelled", "expired") else NOW - timedelta(seconds=5)
    finished_at = _sql(NOW - timedelta(seconds=1)) if status not in ("pending", "unknown", "sending") else None
    invocation_id = _put(world, shop, status, sent_at=sent_at, finished_at=finished_at,
                         created_at=NOW - timedelta(minutes=1))
    before = _row(world, invocation_id)

    seen = _seen(world, invocation_id, member(world))

    assert seen.wrote is wrote
    row = _row(world, invocation_id)
    if wrote:
        assert (row["seen_at"], row["updated_at"], seen.card.seen_at) == (NOW, NOW, NOW)
        assert {**row, "seen_at": None, "updated_at": before["updated_at"]} == before
        again = _seen(world, invocation_id, member(world), now=NOW + timedelta(minutes=1))
        assert again.wrote is False and _row(world, invocation_id) == row
    else:
        assert row == before


def test_seen_on_a_draft_still_in_the_database_at_its_expiry_expires_it_in_the_same_step(world, shop):
    card = _card(world, member(world))
    before = _row(world, card.invocation_id)

    early = _seen(world, card.invocation_id, member(world), now=NOW + timedelta(minutes=10) - MS)
    assert early.wrote is False and _row(world, card.invocation_id) == before

    seen = _seen(world, card.invocation_id, member(world), now=NOW + timedelta(minutes=11))

    assert (seen.wrote, seen.card.status, seen.card.stored) == (True, "expired", "expired")
    row = _row(world, card.invocation_id)
    assert (row["status"], row["finished_at"], row["seen_at"], row["input"], row["preview_token"]) == (
        "expired", NOW + timedelta(minutes=10), NOW + timedelta(minutes=11), None, None
    )


def test_a_member_reports_seen_from_another_conversation_but_not_for_another_persons_card(world, shop):
    invocation_id = _put(world, shop, "approved", sent_at=NOW - timedelta(hours=1),
                         finished_at=_sql(NOW - timedelta(minutes=1)), conversation=OTHER_CONVERSATION)
    draft = _card(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME)
    before = _cards(world)

    assert _seen(world, invocation_id, member(world, subject=OTHER_MEMBER)) is None
    assert _seen(world, invocation_id, anonymous(world, OTHER_CONVERSATION)) is None
    assert _seen(world, draft.invocation_id, member(world), now=NOW + timedelta(minutes=11)) is None
    assert _cards(world) == before
    assert _seen(world, invocation_id, member(world)).wrote is True


# --- the last five the model is told of (CHAT-TASK-195)


def _recent(world, who, now=NOW) -> list[actions.Recent]:
    return _in(world, actions.recent, who=who, now=now)


def test_the_model_is_told_of_the_last_five_newest_first_by_when_they_were_asked_for(world, shop):
    _put(world, shop, "done", sent_at=NOW - timedelta(hours=6))
    _put(world, shop, "failed", sent_at=NOW - timedelta(hours=5), error_code="NOT_ALLOWED", result_text="Not yours")
    # Sent from another conversation of theirs: counted.
    _put(world, shop, "pending", sent_at=NOW - timedelta(hours=4), conversation=OTHER_CONVERSATION, pending_id="RF-1",
         result_text="Waiting for staff")
    # Never sent, in another conversation, or another member's: not.
    _put(world, shop, "draft", conversation=OTHER_CONVERSATION, created_at=NOW - timedelta(hours=3))
    _put(world, shop, "done", sent_at=NOW - timedelta(hours=2), subject=OTHER_MEMBER)
    # Taken the place of by a new card: counted.
    _put(world, shop, "cancelled", created_at=NOW - timedelta(hours=2))
    _put(world, shop, "sending", sent_at=NOW - timedelta(minutes=1))
    _card(world, member(world), name=CANCEL_NAME)

    assert _recent(world, member(world)) == [
        actions.Recent(CANCEL_NAME, "draft", None, SUMMARY),
        # Sending a minute: unsure, as everywhere else.
        actions.Recent(REFUND_NAME, "unknown", None, SUMMARY),
        actions.Recent(REFUND_NAME, "cancelled", None, SUMMARY),
        actions.Recent(REFUND_NAME, "pending", None, SUMMARY),
        actions.Recent(REFUND_NAME, "failed", "NOT_ALLOWED", SUMMARY),
    ]


def test_an_anonymous_visitors_model_is_told_of_their_own_conversation_only(world, shop):
    _put(world, shop, "done", sent_at=NOW - timedelta(hours=1), subject=None, conversation=OTHER_CONVERSATION)
    _put(world, shop, "done", sent_at=NOW - timedelta(hours=1))
    before = _cards(world)

    assert _recent(world, anonymous(world)) == []
    assert _recent(world, anonymous(world, OTHER_CONVERSATION)) == [actions.Recent(REFUND_NAME, "done", None, SUMMARY)]
    # Telling the model writes nothing.
    assert len(before) == 2 and _cards(world) == before
