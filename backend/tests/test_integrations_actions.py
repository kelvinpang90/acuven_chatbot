"""A write's card (CHAT-TASK-194, 195): the rules judged before the database is touched.

DESIGN_INTEGRATION.md 7.2, 8, 15.6 and 15.13: the actual status and its
bounds, the invocation id, how the input is stored, every cell of the table of
what an answer writes, a callback's outcome, and which cards the window's list
has and the seconds a draft has left; and a form's card in that list
(CHAT-TASK-237, DESIGN_CONTACT_FORM.md 8 and 12.9). Everything that reads or
writes rows is in test_integrations_actions_db.py and
test_integrations_contact_list_db.py, against the migrated database.
"""
import json
import uuid
from datetime import datetime, timedelta

import pytest

from app.integrations import actions, client, contacts

NOW = datetime(2026, 12, 6, 12, 0, 0)
MS = timedelta(milliseconds=1)
THIRTY_SECONDS = timedelta(seconds=30)
TWENTY_THREE_HOURS = timedelta(hours=23)
LATER = NOW + timedelta(minutes=10)


# --- the actual status


@pytest.mark.parametrize(
    ("status", "sent_at", "expires_at", "expected"),
    [
        ("draft", None, NOW + MS, actions.Actual("draft")),
        # Its expiry reached is expired.
        ("draft", None, NOW, actions.Actual("expired")),
        ("draft", None, NOW - MS, actions.Actual("expired")),
        ("sending", NOW - THIRTY_SECONDS + MS, LATER, actions.Actual("sending")),
        # Thirty seconds after sent_at, exactly, is unknown.
        ("sending", NOW - THIRTY_SECONDS, LATER, actions.Actual("unknown")),
        # Left by a deploy and pressed two days later: unknown, and late.
        ("sending", NOW - timedelta(days=2), LATER, actions.Actual("unknown", late=True)),
        ("unknown", NOW - TWENTY_THREE_HOURS + MS, LATER, actions.Actual("unknown")),
        # Twenty-three hours after sent_at, exactly, is late.
        ("unknown", NOW - TWENTY_THREE_HOURS, LATER, actions.Actual("unknown", late=True)),
        ("sending", NOW - TWENTY_THREE_HOURS, LATER, actions.Actual("unknown", late=True)),
        ("pending", NOW - timedelta(days=3), LATER, actions.Actual("pending")),
        ("done", NOW - timedelta(days=3), NOW - timedelta(days=3), actions.Actual("done")),
        ("cancelled", None, NOW - timedelta(days=1), actions.Actual("cancelled")),
        ("expired", None, NOW - timedelta(days=1), actions.Actual("expired")),
    ],
    ids=[
        "draft", "draft at its expiry", "draft after it", "sending", "sending 30 s", "sending two days",
        "unknown", "unknown 23 h", "sending 23 h", "pending", "done", "cancelled", "expired",
    ],
)
def test_the_actual_status_counts_each_bound_once_reached(status, sent_at, expires_at, expected):
    assert actions.actual(status, sent_at, expires_at, NOW) == expected


@pytest.mark.parametrize(
    ("expires_at", "expected"),
    [(NOW + MS, actions.Actual("form")), (NOW, actions.Actual("expired")), (NOW - MS, actions.Actual("expired"))],
    ids=["waiting", "at its expiry", "after it"],
)
def test_a_form_expires_as_a_draft_does(expires_at, expected):
    """DESIGN_CONTACT_FORM.md 12.9: a `form` at its expiry is `expired`, whether or not the cleaning thread came."""
    assert actions.actual("form", None, expires_at, NOW) == expected


@pytest.mark.parametrize(
    ("state", "holds"),
    [
        (actions.Actual("sending"), True),
        (actions.Actual("unknown"), True),
        (actions.Actual("unknown", late=True), False),
        (actions.Actual("pending"), False),
        (actions.Actual("draft"), False),
        (actions.Actual("failed"), False),
    ],
)
def test_only_sending_and_an_unknown_not_late_hold_a_new_card_back(state, holds):
    assert state.holds_back is holds


# --- the invocation id


def test_an_invocation_id_is_a_uuid7_of_the_moment_in_milliseconds():
    made = actions.new_invocation_id(NOW)
    value = uuid.UUID(made)

    assert str(value) == made and len(made) == 36
    assert value.version == 7 and value.variant == uuid.RFC_4122
    assert value.int >> 80 == int(NOW.timestamp() * 1000)
    assert actions.new_invocation_id(NOW) != made


def test_invocation_ids_sort_by_their_moment():
    earlier = actions.new_invocation_id(NOW)
    later = actions.new_invocation_id(NOW + MS)

    assert earlier < later


# --- the input


@pytest.mark.parametrize(
    "value",
    [
        {"order_number": "A-1"},
        {"z": 1, "a": 2, "m": {"y": [3, 2, 1], "b": None}},
        {"amount": 123456789012345678901234567890, "small": -98765432109876543210},
        {"reason": "颜色不对", "note": "lone \ud800 half", "ratio": 0.1},
        {},
    ],
    ids=["plain", "key order", "large whole numbers", "not ASCII and a lone surrogate", "empty"],
)
def test_the_input_comes_back_as_it_went_in(value):
    stored = actions.stored_input(value)

    assert list(stored) == ["text"]
    stored["text"].encode("ascii")
    back = actions.input_of(json.loads(json.dumps(stored)))
    assert back == value
    assert json.dumps(back, ensure_ascii=False) == json.dumps(value, ensure_ascii=False)


@pytest.mark.parametrize("value", [None, {"text": 7}, {"other": "{}"}, "{}"])
def test_a_stored_input_that_is_not_one_is_refused(value):
    with pytest.raises(ValueError):
        actions.input_of(value)


def test_an_input_that_is_not_an_object_or_not_finite_is_refused():
    with pytest.raises(ValueError):
        actions.stored_input(["order"])
    with pytest.raises(ValueError):
        actions.stored_input({"amount": float("nan")})


# --- the other side's text


def test_a_lone_surrogate_in_the_other_sides_text_becomes_a_replacement_character():
    assert actions.cleaned("Refund \ud800 one \udfff") == "Refund � one �"
    assert actions.cleaned("退 1 件 😀") == "退 1 件 😀"
    assert actions.cleaned(None) is None
    assert actions.has_lone_surrogate("token-\udc00") and not actions.has_lone_surrogate("token-😀")
    assert not actions.has_lone_surrogate(None)


# --- what an answer writes: 15.13's table, cell by cell

OK = client.Answer(client.ANSWERED, status="ok", display="Done: RM 59.00 back \ud800")
PENDING = client.Answer(client.ANSWERED, status="pending_confirmation", pending_id="RF-1", summary="Refund RM 59.00")
REFUSED = client.Answer(client.ANSWERED, status="error", error_code="NOT_ALLOWED", message="Not your order")
UNAVAILABLE = client.Answer(client.ANSWERED, status="error", error_code="UNAVAILABLE", message="Try later")
RETRYABLE = client.Answer(client.ANSWERED, status="error", error_code="BUSY", retryable=True, message="Busy")

DONE_WRITE = {"status": "done", "error_code": None, "result_text": "Done: RM 59.00 back �"}
PENDING_WRITE = {"status": "pending", "error_code": None, "pending_id": "RF-1", "result_text": "Refund RM 59.00"}
REFUSED_WRITE = {"status": "failed", "error_code": "NOT_ALLOWED", "result_text": "Not your order"}


@pytest.mark.parametrize(
    ("answer", "first", "again"),
    [
        (OK, DONE_WRITE, DONE_WRITE),
        (PENDING, PENDING_WRITE, PENDING_WRITE),
        (REFUSED, REFUSED_WRITE, REFUSED_WRITE),
        (UNAVAILABLE, {"status": "failed", "error_code": "UNAVAILABLE", "result_text": "Try later"}, None),
        (RETRYABLE, {"status": "failed", "error_code": "BUSY", "result_text": "Busy"}, None),
        (client.Answer(client.NOT_SENT), {"status": "failed", "error_code": None}, None),
        (client.Answer(client.SIGNATURE_REFUSED), {"status": "failed", "error_code": None}, None),
        (client.Answer(client.NO_CAPABILITY), {"status": "failed", "error_code": None}, None),
        (client.Answer(client.UNSURE), {"status": "unknown"}, None),
    ],
    ids=["ok", "pending_confirmation", "error", "error UNAVAILABLE", "error retryable", "not sent",
         "signature refused", "no such capability", "unsure"],
)
def test_what_an_answer_writes_by_what_the_database_has(answer, first, again):
    """`sending` is the first time, `unknown` checking again; None writes nothing, the code included."""
    assert actions.answered("sending", answer) == first
    assert actions.answered("unknown", answer) == again


def test_an_unsure_first_answer_leaves_the_code_as_it_was():
    assert "error_code" not in actions.answered("sending", client.Answer(client.UNSURE))


def test_an_answer_with_texts_missing_writes_them_empty():
    assert actions.answered("sending", client.Answer(client.ANSWERED, status="ok")) == {
        "status": "done", "error_code": None, "result_text": None,
    }
    assert actions.answered("unknown", client.Answer(client.ANSWERED, status="error", error_code="GONE")) == {
        "status": "failed", "error_code": "GONE", "result_text": None,
    }


@pytest.mark.parametrize("stored", ["draft", "pending", "done", "failed", "approved", "cancelled", "expired"])
def test_only_a_card_sending_or_unknown_takes_an_answer(stored):
    with pytest.raises(ValueError):
        actions.answered(stored, OK)


def test_a_previews_answer_is_not_a_writes():
    with pytest.raises(ValueError):
        actions.answered("sending", client.Answer(client.ANSWERED, status="ready", summary="Refund"))


# --- whose a card is, and what it shows


def test_the_reprs_show_nothing_the_customer_or_the_other_side_wrote():
    who = actions.Who(7, "c0ffee00-0000-4000-8000-000000000001", "member-green-tree")
    card = actions.Card(
        id=1, invocation_id="0190", tenant_id=1, integration_id=2, channel_id=7,
        conversation_id=who.conversation_id, customer_ref="visitor-blue-door", subject="member-green-tree",
        capability="shop_request_refund", risk="write_low", stored="draft", status="draft", late=False,
        can_recheck=False, error_code=None, summary="Refund RM 59.00", result_text="Waiting for staff",
        pending_id="RF-1", created_at=NOW, expires_at=LATER, sent_at=None, finished_at=None, seen_at=None,
    )
    send = actions.Send(None, "0190", "write_low", {"order_number": "A-secret-1"}, "token-secret", again=False)

    listed = actions.Shown(
        invocation_id="0190", status="pending", error_code=None, summary="Refund RM 59.00",
        result_text="Waiting for staff", expires_in=None, can_recheck=False, member=True, seen=False,
    )
    recent = actions.Recent("shop_request_refund", "pending", None, "Refund RM 59.00")

    for shown in (repr(who), repr(card), repr(send), repr(listed), repr(recent)):
        for hidden in ("member-green-tree", "visitor-blue-door", "RM 59.00", "Waiting", "RF-1", "A-secret-1",
                       "token-secret"):
            assert hidden not in shown
    assert "shop_request_refund" in repr(card) and "shop_request_refund" in repr(recent)


def test_the_contact_forms_reprs_show_neither_the_input_nor_what_the_other_side_wrote():
    """CHAT-TASK-236: what "next" asks and each step's card."""
    card = actions.Card(
        id=1, invocation_id="0190", tenant_id=1, integration_id=2, channel_id=7,
        conversation_id="c0ffee00-0000-4000-8000-000000000001", customer_ref="visitor-blue-door",
        subject="member-green-tree", capability="shop_enquiry", risk="write_low", stored="cancelled",
        status="cancelled", late=False, can_recheck=False, error_code="REFUSED",
        summary="We call +60123456789", result_text="Not in Sabah, 陈小明", pending_id=None, created_at=NOW,
        expires_at=LATER, sent_at=None, finished_at=NOW, seen_at=None, address_rule="required",
    )
    ask = actions.Ask(None, "0190", "write_low", "required", {"topic": "A leak", "details": "Under the sink"},
                      asked_at=NOW)
    stepped = actions.Stepped(card, card, actions.NO_ANSWER, ask)

    for shown in (repr(ask), repr(stepped)):
        for hidden in ("member-green-tree", "visitor-blue-door", "+60123456789", "陈小明", "A leak", "Under the sink"):
            assert hidden not in shown
    assert "required" in repr(card) and "no_answer" in repr(stepped)


def test_a_confirmed_forms_send_shows_none_of_its_details():
    """CHAT-TASK-238: the details sent with "confirm" and "check again"."""
    contact = contacts.Contact(name="陈小明", phone="+60123456789", email="chen@example.com", address=None)
    card = actions.Card(
        id=1, invocation_id="0190", tenant_id=1, integration_id=2, channel_id=7,
        conversation_id="c0ffee00-0000-4000-8000-000000000001", customer_ref="visitor-blue-door",
        subject="member-green-tree", capability="shop_enquiry", risk="write_low", stored="draft", status="draft",
        late=False, can_recheck=False, error_code=None, summary="We call +60123456789", result_text=None,
        pending_id=None, created_at=NOW, expires_at=LATER, sent_at=None, finished_at=None, seen_at=None,
        address_rule="none",
    )
    send = actions.Send(None, "0190", "write_low", {"topic": "A leak"}, "token-secret", again=True, contact=contact)
    confirmed = actions.Confirmed(card, card, send, actions.CHANGED)

    for shown in (repr(send), repr(confirmed)):
        for hidden in ("陈小明", "+60123456789", "chen@example.com", "A leak", "token-secret", "member-green-tree"):
            assert hidden not in shown
    assert "changed" in repr(confirmed)


def test_a_send_and_a_press_with_no_form_have_no_details_and_nothing_left_as_it_was():
    assert actions.Send.__dataclass_fields__["contact"].default is None
    assert actions.Confirmed.__dataclass_fields__["not_through"].default is None


def test_a_card_made_before_the_form_has_no_address_rule():
    assert actions.Card.__dataclass_fields__["address_rule"].default is None


def test_what_the_model_is_told_has_no_result_text_number_or_subject():
    assert [name for name in actions.Recent.__dataclass_fields__] == ["capability", "status", "error_code", "summary"]


# --- a callback's outcome


@pytest.mark.parametrize(("outcome", "status"), [("approved", "approved"), ("rejected", "rejected"),
                                                 ("expired", "lapsed")])
def test_a_callbacks_outcome_writes_its_status_and_the_contracts_expired_is_lapsed(outcome, status):
    assert actions.callback_status(outcome) == status


@pytest.mark.parametrize("outcome", ["lapsed", "done", "APPROVED", "", None, 1])
def test_any_other_callback_outcome_is_refused(outcome):
    with pytest.raises(ValueError):
        actions.callback_status(outcome)


# --- the window's list: which cards, by their actual status


def _listed(status, *, sent_at=None, expires_at=LATER, finished_at=None, seen_at=None):
    return actions.listed(status, sent_at=sent_at, expires_at=expires_at, finished_at=finished_at, seen_at=seen_at,
                          now=NOW)


THIRTY_MINUTES = timedelta(minutes=30)
THIRTY_DAYS = timedelta(days=30)


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (dict(status="draft", expires_at=NOW + MS), True),
        # A draft at its expiry is expired then, and listed for 30 minutes from it.
        (dict(status="draft", expires_at=NOW), True),
        (dict(status="draft", expires_at=NOW - THIRTY_MINUTES + MS), True),
        (dict(status="draft", expires_at=NOW - THIRTY_MINUTES), False),
        (dict(status="cancelled", finished_at=NOW - THIRTY_MINUTES + MS), True),
        (dict(status="cancelled", finished_at=NOW - THIRTY_MINUTES), False),
        # Told or not, it makes no difference to a card cancelled or expired.
        (dict(status="expired", finished_at=NOW - timedelta(minutes=1), seen_at=NOW - timedelta(minutes=1)), True),
        (dict(status="expired", finished_at=NOW - THIRTY_MINUTES, seen_at=NOW - MS), False),
        (dict(status="sending", sent_at=NOW - MS), True),
        (dict(status="unknown", sent_at=NOW - THIRTY_DAYS + MS), True),
        (dict(status="unknown", sent_at=NOW - THIRTY_DAYS), False),
        (dict(status="pending", sent_at=NOW - THIRTY_DAYS + MS), True),
        (dict(status="pending", sent_at=NOW - THIRTY_DAYS), False),
        (dict(status="done", sent_at=NOW - THIRTY_DAYS, finished_at=NOW - THIRTY_DAYS + MS), True),
        (dict(status="approved", sent_at=NOW - THIRTY_DAYS, finished_at=NOW - THIRTY_DAYS), False),
        (dict(status="failed", sent_at=NOW - MS, finished_at=NOW - MS, seen_at=NOW - THIRTY_MINUTES + MS), True),
        (dict(status="rejected", sent_at=NOW - MS, finished_at=NOW - MS, seen_at=NOW - THIRTY_MINUTES), False),
        # Done long ago and only just told: listed, so another tab open at once is updated.
        (dict(status="lapsed", sent_at=NOW - timedelta(days=90), finished_at=NOW - timedelta(days=60),
              seen_at=NOW - timedelta(minutes=1)), True),
    ],
    ids=[
        "draft", "draft at its expiry", "draft expired 30 min less", "draft expired 30 min", "cancelled",
        "cancelled 30 min", "expired told", "expired 30 min told just now", "sending", "unknown", "unknown 30 days",
        "pending", "pending 30 days", "done not told", "approved not told 30 days", "failed told", "rejected told 30 min",
        "lapsed long ago told just now",
    ],
)
def test_the_window_lists_each_card_for_as_long_as_15_13_says_every_bound_once_reached(arguments, expected):
    assert _listed(**arguments) is expected


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (dict(status="form", expires_at=NOW + MS), True),
        # A form at its expiry is expired then, and listed for 30 minutes from it, as a draft is.
        (dict(status="form", expires_at=NOW), True),
        (dict(status="form", expires_at=NOW - THIRTY_MINUTES + MS), True),
        (dict(status="form", expires_at=NOW - THIRTY_MINUTES), False),
    ],
    ids=["form", "form at its expiry", "form expired 30 min less", "form expired 30 min"],
)
def test_the_window_lists_a_form_as_a_draft(arguments, expected):
    """CHAT-TASK-237, DESIGN_CONTACT_FORM.md 5.1: the form is in the list too."""
    assert _listed(**arguments) is expected


def test_a_forms_brief_is_each_field_filled_in_a_line_each_in_its_order_with_no_names():
    given = {
        "preferred_time": "星期六早上", "area": "  ", "details": "Water under\nthe sink", "topic": "A leak",
        "reference": "WX-100", "colour": "blue", "order_number": None,
    }

    assert actions.brief(given) == "A leak\nWater under\nthe sink\nWX-100\n星期六早上"
    assert actions.brief({"topic": "A leak", "details": "Under the sink", "area": ""}) == "A leak\nUnder the sink"


def _form_card(stored, status, **more) -> actions.Card:
    values = dict(
        id=1, invocation_id="0190", tenant_id=1, integration_id=2, channel_id=7,
        conversation_id="c0ffee00-0000-4000-8000-000000000001", customer_ref="visitor-blue-door", subject=None,
        capability="shop_enquiry", risk="write_low", stored=stored, status=status, late=False, can_recheck=False,
        error_code=None, summary="", result_text=None, pending_id=None, created_at=NOW, expires_at=LATER,
        sent_at=None, finished_at=None, seen_at=None, address_rule="none",
    )
    return actions.Card(**{**values, **more})


def test_a_form_has_its_seconds_left_and_a_form_card_not_read_has_no_details_nor_check_again():
    form = actions.shown(_form_card("form", "form", brief="A leak\nUnder the sink"), NOW)
    unknown = actions.shown(_form_card("unknown", "unknown", sent_at=NOW - THIRTY_SECONDS, can_recheck=True), NOW)

    assert (form.expires_in, form.form, form.brief, form.contact, form.version, form.ref) == (
        600, "none", "A leak\nUnder the sink", None, None, None
    )
    assert (unknown.expires_in, unknown.can_recheck, unknown.contact) == (None, False, None)


def test_the_windows_card_of_a_form_shows_neither_its_details_its_brief_nor_its_ref_in_its_repr():
    contact = contacts.Contact(name="陈小明", phone="+60123456789", email="chen@example.com", address=None)
    listed = actions.Shown(
        invocation_id="0190", status="draft", error_code=None, summary="We call +60123456789", result_text=None,
        expires_in=600, can_recheck=False, member=False, seen=False, form="none", brief="A leak under the sink",
        contact=contact, version="a" * 32, ref="ENQ-60123456789",
    )

    for hidden in ("陈小明", "+60123456789", "60123456789", "chen@example.com", "a" * 32, "leak"):
        assert hidden not in repr(listed)
    assert "form='none'" in repr(listed)


def test_a_card_with_no_form_has_none_of_the_forms_fields():
    """What the window had before CHAT-TASK-237 stays as it was: the nine fields first, the rest None."""
    names = [name for name in actions.Shown.__dataclass_fields__]
    assert names[:9] == [
        "invocation_id", "status", "error_code", "summary", "result_text", "expires_in", "can_recheck", "member",
        "seen",
    ]
    assert all(actions.Shown.__dataclass_fields__[name].default is None for name in names[9:])
    assert names[9:] == ["form", "brief", "contact", "version", "ref"]


def test_a_draft_has_its_seconds_left_rounded_up():
    assert actions.seconds_left(NOW + timedelta(minutes=10), NOW) == 600
    assert actions.seconds_left(NOW + MS, NOW) == 1
    assert actions.seconds_left(NOW + timedelta(seconds=59, milliseconds=1), NOW) == 60
    assert actions.seconds_left(NOW, NOW) == 0
