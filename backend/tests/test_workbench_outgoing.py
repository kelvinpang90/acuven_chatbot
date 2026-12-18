"""What a colleague's reply sends, checked, without a database (CHAT-TASK-080).

DESIGN_WORKBENCH.md 0.5 section 8 and D-30: the 24-hour window on the row it
is given, a template's checks and its body filled, and that neither a
parameter, the body nor the customer's number is in an error or a repr. The
same against a database, through `replies.record`, is in
test_workbench_outgoing_db.py.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.workbench import outgoing, replies, views

NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
CUSTOMER_REF = "60123456789"
BODY = "Your order 4471 ships tomorrow, Puan Aminah."
MS = timedelta(milliseconds=1)


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar(self):
        return self.value

    def mappings(self):
        return self

    def first(self):
        return self.value


class _Connection:
    """Answers the tenant's, the channel's and the template's reads; counts what it was asked."""

    def __init__(self, tenant="active", channel="active", template=None):
        self.tenant, self.channel, self.template = tenant, channel, template
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append((statement, params))
        if statement is outgoing._SHARE_TENANT:
            return _Result(self.tenant)
        if statement is outgoing._SHARE_CHANNEL:
            return _Result(self.channel)
        if statement is outgoing._SHARE_TEMPLATE:
            return _Result(self.template)
        raise AssertionError("not a statement of outgoing's")


def _conversation(last=None, **overrides) -> dict:
    return {"id": 2, "tenant_id": 1, "channel_id": 5, "customer_ref": CUSTOMER_REF,
            "last_customer_message_at": last, **overrides}


def _template(**overrides) -> dict:
    row = {
        "channel_id": 5,
        "purpose": "agent_reply",
        "name": "order_update",
        "language": "en",
        "body": "Hello {{1}}, your order {{2}} ships {{3}}.",
        "slot_count": 3,
        "status": "active",
    }
    return {**row, **overrides}


PARAMS = ["Puan Aminah", "4471", "tomorrow"]


# -- the 24-hour window (D-30) -------------------------------------------------------------------


@pytest.mark.parametrize(
    "last, open_",
    [
        (NOW_MS - views.WINDOW + MS, True),  # a millisecond before it closes
        (NOW_MS - views.WINDOW, False),  # closing now
        (NOW_MS - views.WINDOW - MS, False),
        (NOW_MS - timedelta(days=3), False),
        (None, False),  # no message from the customer yet
        (NOW_MS, True),
    ],
)
def test_the_window_is_open_until_a_day_after_the_customers_last_message(last, open_):
    assert outgoing.window_open(_conversation(last), NOW) is open_
    prepare = outgoing.text(BODY, now=NOW)
    answer = prepare(_Connection(), _conversation(last))
    assert answer == (replies.Prepared(BODY) if open_ else outgoing.WINDOW_CLOSED)


def test_the_window_is_judged_on_the_row_it_is_given_and_the_moment_cut_to_the_millisecond():
    prepare = outgoing.text(BODY, now=NOW)
    # The moment is NOW_MS as DATETIME(3) keeps it: open until then, and closed at it.
    assert prepare(_Connection(), _conversation(NOW_MS - views.WINDOW)) == outgoing.WINDOW_CLOSED
    assert prepare(_Connection(), _conversation(NOW_MS - views.WINDOW + MS)) == replies.Prepared(BODY)


@pytest.mark.parametrize(
    "tenant, channel, answer",
    [
        ("active", "active", None),
        ("suspended", "active", None),  # 4.2, D-21: the colleagues still reply
        ("closed", "active", outgoing.CHANNEL_NOT_ACTIVE),
        ("active", "disabled", outgoing.CHANNEL_NOT_ACTIVE),
        (None, None, outgoing.CHANNEL_NOT_ACTIVE),
    ],
)
def test_a_text_or_a_template_goes_only_on_an_active_channel_of_a_tenant_not_closed(tenant, channel, answer):
    connection = _Connection(tenant, channel, _template())
    text = outgoing.text(BODY, now=NOW)(connection, _conversation(NOW_MS))
    template = outgoing.template(9, PARAMS)(connection, _conversation(NOW_MS))
    if answer is None:
        assert isinstance(text, replies.Prepared) and isinstance(template, replies.Prepared)
    else:
        assert text == template == answer
    # Read under the lock, the tenant's row before the channel's.
    assert [statement for statement, _ in connection.statements[:2]] == [
        outgoing._SHARE_TENANT, outgoing._SHARE_CHANNEL,
    ]
    assert connection.statements[0][1] == {"id": 1} and connection.statements[1][1] == {"id": 5}


def test_the_shared_reads_are_locking_reads():
    for statement in (outgoing._SHARE_TENANT, outgoing._SHARE_CHANNEL, outgoing._SHARE_TEMPLATE):
        assert str(statement).endswith("FOR SHARE")


def test_a_text_is_checked_before_anything_is_begun():
    for body in ("", "  ", None, "长" * 30_000):
        with pytest.raises(ValueError) as raised:
            outgoing.text(body, now=NOW)
        assert "长" not in str(raised.value)
    with pytest.raises(ValueError):
        outgoing.text(BODY, now=NOW.replace(tzinfo=timezone.utc))


# -- a template ----------------------------------------------------------------------------------


def test_a_template_is_sent_window_or_not_filled_with_its_parameters_trimmed():
    connection = _Connection(template=_template())
    prepare = outgoing.template(9, ["  Puan Aminah ", "4471　", " tomorrow"])

    answer = prepare(connection, _conversation(None))

    assert answer == replies.Prepared(
        "Hello Puan Aminah, your order 4471 ships tomorrow.",
        outgoing.TemplateSend("order_update", "en", ("Puan Aminah", "4471", "tomorrow")),
    )
    assert connection.statements[-1][1] == {"id": 9}


@pytest.mark.parametrize(
    "overrides",
    [
        {"channel_id": 6},  # another channel's
        {"purpose": "queue_reminder"},
        {"purpose": "timeout_reminder"},
        {"status": "disabled"},
        None,  # not there
    ],
)
def test_a_template_not_the_channels_agent_reply_or_disabled_or_missing_is_one_refusal(overrides):
    template = None if overrides is None else _template(**overrides)
    answer = outgoing.template(9, PARAMS)(_Connection(template=template), _conversation(NOW_MS))
    assert answer == outgoing.TEMPLATE_NOT_AVAILABLE


@pytest.mark.parametrize(
    "params",
    [
        PARAMS[:2],  # too few
        PARAMS + ["more"],  # too many
        [],
        ["Puan Aminah", "   ", "tomorrow"],  # empty once trimmed
        ["Puan Aminah", "", "tomorrow"],
        ["Puan\nAminah", "4471", "tomorrow"],
        ["Puan\r\nAminah", "4471", "tomorrow"],
        ["Puan\tAminah", "4471", "tomorrow"],
        ["Puan    Aminah", "4471", "tomorrow"],  # four spaces in a row
        ["Puan      Aminah", "4471", "tomorrow"],
        ["x" * 1025, "4471", "tomorrow"],
    ],
)
def test_parameters_meta_would_refuse_are_refused(params):
    answer = outgoing.template(9, params)(_Connection(template=_template()), _conversation(NOW_MS))
    assert answer == outgoing.TEMPLATE_PARAMS_INVALID


def test_parameters_at_their_limits_are_taken():
    params = ["x" * 1024, "Puan   Aminah", " tomorrow\n"]
    answer = outgoing.template(9, params)(_Connection(template=_template()), _conversation(NOW_MS))
    assert isinstance(answer, replies.Prepared)
    assert answer.send.params == ("x" * 1024, "Puan   Aminah", "tomorrow")


def test_a_body_filled_past_metas_limit_is_refused_and_at_it_taken():
    template = _template(body="{{1}}{{2}}{{3}}{{4}}", slot_count=4)
    exactly = ["x" * 1024] * 4
    assert isinstance(outgoing.template(9, exactly)(_Connection(template=template), _conversation()), replies.Prepared)
    template = _template(body="{{1}}{{2}}{{3}}{{4}}!", slot_count=4)
    answer = outgoing.template(9, exactly)(_Connection(template=template), _conversation())
    assert answer == outgoing.TEMPLATE_PARAMS_INVALID


@pytest.mark.parametrize(
    "template_id, params",
    [
        (9, "Puan Aminah"),  # a text, not a sequence of them
        (9, b"Puan Aminah"),
        (9, None),
        (9, ["Puan Aminah", 4471]),
        (9, {"Puan Aminah"}),
        ("9", ["Puan Aminah"]),
        (True, ["Puan Aminah"]),
    ],
)
def test_parameters_that_are_not_texts_are_the_callers_mistake(template_id, params):
    with pytest.raises(ValueError) as raised:
        outgoing.template(template_id, params)
    assert "Aminah" not in str(raised.value)


# -- the body filled -----------------------------------------------------------------------------


def test_the_body_is_filled_once_and_a_parameter_that_looks_like_a_placeholder_stays_as_it_is():
    assert outgoing.fill("{{1}} and {{2}}", ["{{2}}", "{{1}}"]) == "{{2}} and {{1}}"


def test_a_placeholder_there_more_than_once_is_filled_each_time():
    assert outgoing.fill("{{1}}, {{2}}. Thank you, {{1}}!", ["Aminah", "4471"]) == "Aminah, 4471. Thank you, Aminah!"


def test_a_template_without_parameters_is_sent_as_it_is():
    template = _template(body="Your order has shipped. {single} braces are text.", slot_count=0)
    answer = outgoing.template(9, [])(_Connection(template=template), _conversation())
    assert answer == replies.Prepared(
        "Your order has shipped. {single} braces are text.", outgoing.TemplateSend("order_update", "en", ())
    )
    assert outgoing.fill("Your order has shipped.", []) == "Your order has shipped."


def test_placeholders_are_numbers_from_one_as_the_templates_have_them():
    assert outgoing.fill("{{10}} {{1}}", [str(n) for n in range(1, 11)]) == "10 1"


# -- what is shown -------------------------------------------------------------------------------


def test_neither_a_parameter_the_body_nor_the_customer_is_in_a_repr():
    answer = outgoing.template(9, PARAMS)(_Connection(template=_template()), _conversation(NOW_MS))
    recorded = replies.Recorded(2, status=replies.PENDING, outbound_id=4, send=answer.send, before=_conversation())
    for text in (repr(answer), repr(answer.send), repr(recorded)):
        assert "Aminah" not in text and "4471" not in text and CUSTOMER_REF not in text
    assert "order_update" in repr(answer.send)
