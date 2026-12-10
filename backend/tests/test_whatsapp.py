import hashlib
import hmac
import logging
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest

from app.config import settings
from app.services import whatsapp
from app.tenancy import resolve


def _ok():
    """What Meta returns when it accepts a message."""
    return patch.object(whatsapp.httpx, "post", return_value=httpx.Response(200))

APP_SECRET = "test-app-secret"


def _sign(payload: bytes, secret: str = APP_SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_verify_signature_accepts_correct_signature():
    payload = b'{"hello": "world"}'
    signature = _sign(payload)
    assert whatsapp.verify_signature(payload, signature, APP_SECRET) is True


def test_verify_signature_rejects_wrong_secret():
    payload = b'{"hello": "world"}'
    signature = _sign(payload, secret="wrong-secret")
    assert whatsapp.verify_signature(payload, signature, APP_SECRET) is False


def test_verify_signature_rejects_tampered_payload():
    payload = b'{"hello": "world"}'
    signature = _sign(payload)
    tampered = b'{"hello": "mallory"}'
    assert whatsapp.verify_signature(tampered, signature, APP_SECRET) is False


def test_verify_signature_rejects_missing_or_malformed_header():
    payload = b'{"hello": "world"}'
    assert whatsapp.verify_signature(payload, None, APP_SECRET) is False
    assert whatsapp.verify_signature(payload, "not-a-valid-header", APP_SECRET) is False


def test_markdown_to_whatsapp_converts_bold_and_code():
    text = whatsapp.markdown_to_whatsapp("Your order **ORD-123** is `out for delivery`.")
    assert text == "Your order *ORD-123* is ```out for delivery```."


def test_markdown_to_whatsapp_leaves_plain_text_untouched():
    text = whatsapp.markdown_to_whatsapp("Hello, how can I help you today?")
    assert text == "Hello, how can I help you today?"


def test_send_text_message_posts_expected_body():
    with _ok() as mock_post:
        whatsapp.send_text_message("+60123456789", "Your order **ORD-1** is ready")

    args, kwargs = mock_post.call_args
    assert args[0] == f"{whatsapp.GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/messages"
    body = kwargs["json"]
    assert body["messaging_product"] == "whatsapp"
    assert body["to"] == "+60123456789"
    assert body["type"] == "text"
    assert body["text"]["body"] == "Your order *ORD-1* is ready"
    assert kwargs["headers"]["Authorization"].startswith("Bearer ")


def test_send_interactive_list_posts_expected_structure():
    sections = [{"title": "Bots", "rows": [{"id": "retail", "title": "Retail", "description": "Shop"}]}]

    with _ok() as mock_post:
        whatsapp.send_interactive_list(
            "+60123456789", "Pick a bot", "Choose", sections, header_text="Welcome"
        )

    body = mock_post.call_args.kwargs["json"]
    assert body["type"] == "interactive"
    assert body["interactive"]["type"] == "list"
    assert body["interactive"]["header"] == {"type": "text", "text": "Welcome"}
    assert body["interactive"]["action"]["button"] == "Choose"
    assert body["interactive"]["action"]["sections"] == sections


def test_send_quick_reply_buttons_caps_at_three():
    buttons = [{"id": f"q{i}", "title": f"Question {i}"} for i in range(5)]

    with _ok() as mock_post:
        whatsapp.send_quick_reply_buttons("+60123456789", "Quick questions", buttons)

    body = mock_post.call_args.kwargs["json"]
    reply_buttons = body["interactive"]["action"]["buttons"]
    assert len(reply_buttons) == 3
    assert reply_buttons[0] == {"type": "reply", "reply": {"id": "q0", "title": "Question 0"}}


# -- nothing leaves here unchecked, and nothing is refused in silence ----------
#
# A customer once sat looking at a chat where no reply ever arrived. Meta had
# answered 400 -- the reply text was empty -- and every layer of ours shrugged:
# `send_raw` returned the response, nobody read it, and the only trace was an
# httpx line at INFO that looks exactly like a success. These cover both halves
# of that: the payload never gets built, and a rejection is never swallowed.


def test_a_rejected_message_raises_instead_of_being_returned():
    refusal = httpx.Response(400, text='{"error":{"message":"(#100) Invalid parameter"}}')

    with patch.object(whatsapp.httpx, "post", return_value=refusal):
        with pytest.raises(whatsapp.WhatsAppSendError) as failure:
            whatsapp.send_text_message("60123456789", "hello")

    # Meta's own words have to survive into the log, or whoever reads it later
    # knows only that something was refused.
    assert "400" in str(failure.value)
    assert "Invalid parameter" in str(failure.value)
    assert "text" in str(failure.value)  # which kind of message it was


def test_an_empty_reply_never_becomes_a_payload_at_all():
    """The exact shape of the outage: Meta answers a bare 400 and explains
    nothing, so the refusal has to happen here where the caller is still known."""
    for blank in ("", "   ", "\n\n"):
        with pytest.raises(whatsapp.UnsendableMessage):
            whatsapp.build_text_message("60123456789", blank)


def test_an_over_long_reply_is_trimmed_to_what_meta_accepts():
    """Also a 400, and one no caller should have to remember to avoid."""
    body = whatsapp.build_text_message("60123456789", "a" * 9000)["text"]["body"]

    assert len(body) == whatsapp.MAX_TEXT_BODY_CHARS
    assert body.endswith("…")


def test_the_interactive_builders_hold_to_the_same_contract():
    """Every producer of text goes through one door, including the menus."""
    with pytest.raises(whatsapp.UnsendableMessage):
        whatsapp.build_interactive_list("60123456789", "", "Select", [])
    with pytest.raises(whatsapp.UnsendableMessage):
        whatsapp.build_quick_reply_buttons("60123456789", "", [])

    long_list = whatsapp.build_interactive_list("60123456789", "b" * 4000, "Select", [])
    assert len(long_list["interactive"]["body"]["text"]) == whatsapp.MAX_INTERACTIVE_BODY_CHARS


# -- and the same for the parts of a list that are not the body text ----------
#
# Every one of these is a 400 that takes the whole message with it, so the
# customer sees nothing at all -- the same failure shape as the empty reply
# above, arriving from a different direction now that products are rows too.


def test_a_row_is_cut_to_the_lengths_meta_accepts():
    row = whatsapp.list_row("sku:12", "T" * 40, "d" * 100)

    assert len(row["title"]) == whatsapp.MAX_ROW_TITLE_CHARS
    assert len(row["description"]) == whatsapp.MAX_ROW_DESCRIPTION_CHARS
    assert row["title"].endswith("…") and row["description"].endswith("…")
    # The id is the contract with whoever handles the tap; it is never trimmed.
    assert row["id"] == "sku:12"


def test_a_row_that_fits_is_left_alone_and_an_empty_description_is_left_out():
    """An empty string is not the same as no description: Meta renders it as a
    blank second line under the title."""
    assert whatsapp.list_row("retail", "Retail", "Shop assistant") == {
        "id": "retail",
        "title": "Retail",
        "description": "Shop assistant",
    }
    assert whatsapp.list_row("retail", "Retail") == {"id": "retail", "title": "Retail"}


def test_a_list_carries_no_more_rows_than_meta_will_take():
    """Ten across every section, not ten per section."""
    rows = [whatsapp.list_row(f"sku:{i}", f"Product {i}") for i in range(14)]
    sections = [{"title": "A", "rows": rows[:6]}, {"title": "B", "rows": rows[6:]}]

    built = whatsapp.build_interactive_list("60123456789", "Pick one", "Select", sections)
    sent = built["interactive"]["action"]["sections"]

    assert [row["id"] for section in sent for row in section["rows"]] == [
        f"sku:{i}" for i in range(whatsapp.MAX_LIST_ROWS)
    ]
    assert [len(section["rows"]) for section in sent] == [6, 4]


def test_a_section_with_nothing_left_to_show_is_dropped_rather_than_sent_empty():
    """Meta refuses a section with no rows, which would lose the nine above it."""
    rows = [whatsapp.list_row(f"sku:{i}", f"Product {i}") for i in range(12)]
    sections = [{"title": "A", "rows": rows}, {"title": "B", "rows": rows}]

    built = whatsapp.build_interactive_list("60123456789", "Pick one", "Select", sections)

    assert [s["title"] for s in built["interactive"]["action"]["sections"]] == ["A"]


def test_a_button_title_is_cut_to_what_meta_accepts():
    long_title = "Do you deliver to Johor Bahru on Sundays?"

    buttons = whatsapp.build_quick_reply_buttons(
        "60123456789", "Quick questions", [{"id": "qq:0", "title": long_title}]
    )["interactive"]["action"]["buttons"]

    assert len(buttons[0]["reply"]["title"]) == whatsapp.MAX_BUTTON_TITLE_CHARS


# -- "typing…" ----------------------------------------------------------------
#
# The one send in this module that is allowed to fail quietly, and the tests say
# why: it stands in front of the reply, so anything it raises is paid for by the
# customer, who gets silence instead of an answer.


def test_the_typing_indicator_is_addressed_by_the_message_it_answers():
    built = whatsapp.build_typing_indicator("wamid.abc")

    assert built == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.abc",
        "typing_indicator": {"type": "text"},
    }


def test_a_refused_typing_indicator_never_reaches_the_caller():
    refusal = httpx.Response(400, text='{"error":{"message":"(#100) typing_indicator"}}')

    with patch.object(whatsapp.httpx, "post", return_value=refusal):
        assert whatsapp.send_typing_indicator("wamid.abc") is None


def test_a_typing_indicator_that_cannot_even_be_sent_never_reaches_the_caller():
    """A timeout on the decoration must not take the reply behind it with it."""
    with patch.object(whatsapp.httpx, "post", side_effect=httpx.ConnectTimeout("no route")):
        assert whatsapp.send_typing_indicator("wamid.abc") is None


def test_no_message_id_means_no_request_at_all():
    """There is nothing to address it to, and Meta would answer 400."""
    with _ok() as mock_post:
        whatsapp.send_typing_indicator("")

    mock_post.assert_not_called()


# -- templates (task 18/19) ----------------------------------------------------
#
# The only message WhatsApp carries once the customer's 24-hour window has shut.
# Meta holds the wording and we hold the slots, which is why the shape below is
# a contract with docs/whatsapp-templates.md rather than a detail.


def test_a_template_message_carries_its_parameters_in_order():
    payload = whatsapp.build_template_message(
        "60123456789", "order_confirmed", "en", ("Kelvin", "SO-2026-00001", "RM 657.80")
    )

    assert payload["to"] == "60123456789"
    assert payload["type"] == "template"
    assert payload["template"]["name"] == "order_confirmed"
    assert payload["template"]["language"] == {"code": "en"}
    body = payload["template"]["components"][0]
    assert body["type"] == "body"
    assert [p["text"] for p in body["parameters"]] == [
        "Kelvin",
        "SO-2026-00001",
        "RM 657.80",
    ]


def test_a_template_with_no_slots_sends_no_components_at_all():
    """Meta refuses an empty `components` array, which is not the same as one it
    was never given."""
    payload = whatsapp.build_template_message("60123456789", "hello_world", "en", ())

    assert "components" not in payload["template"]


def test_a_number_that_is_a_value_still_arrives_as_text():
    """Meta's parameters are typed, and a total that reached here as a Decimal off
    the ERP would otherwise serialise as something their API refuses."""
    payload = whatsapp.build_template_message("60123456789", "order_confirmed", "en", (1, 2.5))

    assert [p["text"] for p in payload["template"]["components"][0]["parameters"]] == ["1", "2.5"]


def test_a_customer_with_no_phone_number_is_addressed_the_way_meta_wants():
    """The same seam `_recipient` draws for every other message type: a BSUID
    goes in `recipient`, never in `to`."""
    payload = whatsapp.build_template_message("US.1349120865", "order_confirmed", "en", ("x",))

    assert payload["recipient"] == "US.1349120865"
    assert "to" not in payload


# -- each channel on its own number and token (CHAT-TASK-012) -------------------
#
# DESIGN.md section 5.2 point 4: a message goes out on the channel's own
# phone_number_id and business token. The credentials are short example values.


def _channel(phone_number_id: str, token: str) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-2:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=1,
        tenant_slug="acme",
        tenant_status="active",
        app_id="1000000001",
        business_token=token,
        app_secret="demo-app-secret",
    )


ACME = _channel("3000000011", "demo-token-acme")
BETA = _channel("3000000022", "demo-token-beta")

SENDS = {
    "send_raw": lambda **channel: whatsapp.send_raw(whatsapp.build_text_message("60123456789", "hi"), **channel),
    "send_text_message": lambda **channel: whatsapp.send_text_message("60123456789", "hi", **channel),
    "send_interactive_list": lambda **channel: whatsapp.send_interactive_list(
        "60123456789", "Pick one", "Select", [{"title": "A", "rows": [whatsapp.list_row("a", "A")]}], **channel
    ),
    "send_quick_reply_buttons": lambda **channel: whatsapp.send_quick_reply_buttons(
        "60123456789", "Quick", [{"id": "q0", "title": "Q"}], **channel
    ),
}


@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
def test_each_channel_sends_on_its_own_number_with_its_own_token(send):
    for channel, other in ((ACME, BETA), (BETA, ACME)):
        with _ok() as mock_post:
            send(channel=channel)

        url, = mock_post.call_args.args
        assert url == f"{whatsapp.GRAPH_API_BASE}/{channel.phone_number_id}/messages"
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {channel.business_token}"
        assert other.business_token not in str(mock_post.call_args)
        assert other.phone_number_id not in str(mock_post.call_args)


def test_the_typing_indicator_goes_out_on_its_channel():
    with _ok() as mock_post:
        whatsapp.send_typing_indicator("wamid.abc", channel=BETA)

    assert mock_post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{BETA.phone_number_id}/messages"
    assert mock_post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {BETA.business_token}"
    assert ACME.business_token not in str(mock_post.call_args)


def test_a_given_channel_is_used_without_resolving_anything():
    with patch.object(resolve, "read_channel") as read, _ok():
        whatsapp.send_text_message("60123456789", "hi", channel=ACME)

    read.assert_not_called()


WRAPPERS = {
    "send_text_message": lambda **channel: whatsapp.send_text_message("60123456789", "hi", **channel),
    "send_interactive_list": SENDS["send_interactive_list"],
    "send_quick_reply_buttons": SENDS["send_quick_reply_buttons"],
    "send_typing_indicator": lambda **channel: whatsapp.send_typing_indicator("wamid.abc", **channel),
}


@pytest.mark.parametrize("send", list(WRAPPERS.values()), ids=list(WRAPPERS))
def test_a_wrapper_passes_a_channel_on_only_when_it_has_one(send):
    """Stand-ins for `send_raw` elsewhere take the payload alone."""
    with patch.object(whatsapp, "send_raw") as send_raw:
        send()
        send(channel=ACME)

    without, with_ = send_raw.call_args_list
    assert len(without.args) == 1 and without.kwargs == {}
    assert len(with_.args) == 1 and with_.kwargs == {"channel": ACME}


# -- without a channel: the demo number's, from the database (until CHAT-TASK-029)


def test_without_a_channel_the_demo_numbers_is_read_and_its_token_used():
    demo = _channel("3000000033", "demo-token-from-the-database")
    with patch.object(settings, "whatsapp_phone_number_id", demo.phone_number_id), \
            patch.object(settings, "whatsapp_access_token", "demo-token-in-the-settings"), \
            patch.object(resolve, "read_channel", Mock(return_value=demo)) as read, \
            _ok() as mock_post:
        whatsapp.send_text_message("60123456789", "hi")

    read.assert_called_once_with(demo.phone_number_id)
    assert mock_post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{demo.phone_number_id}/messages"
    assert mock_post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {demo.business_token}"
    assert "demo-token-in-the-settings" not in str(mock_post.call_args)


@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
def test_without_a_channel_and_no_demo_channel_nothing_is_sent_and_the_seed_is_named(send):
    with patch.object(resolve, "read_channel", Mock(return_value=None)), _ok() as mock_post:
        with pytest.raises(whatsapp.ChannelUnavailable) as refused:
            send()

    mock_post.assert_not_called()
    assert not isinstance(refused.value, whatsapp.WhatsAppSendError)
    assert "demo seed" in str(refused.value)
    assert "WHATSAPP_PHONE_NUMBER_ID" in str(refused.value)


def test_without_a_channel_a_database_that_cannot_be_read_is_raised_as_it_is():
    failure = resolve.ChannelUnavailable("cannot read the channel")
    with patch.object(resolve, "read_channel", Mock(side_effect=failure)), _ok() as mock_post:
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            whatsapp.send_text_message("60123456789", "hi")

    assert refused.value is failure
    mock_post.assert_not_called()


def test_a_typing_indicator_without_a_channel_to_send_on_is_logged_and_swallowed(caplog):
    with patch.object(resolve, "read_channel", Mock(return_value=None)), _ok() as mock_post:
        assert whatsapp.send_typing_indicator("wamid.abc") is None

    mock_post.assert_not_called()
    assert any(record.levelno == logging.WARNING and "wamid.abc" in record.getMessage() for record in caplog.records)


def test_the_settings_token_is_no_longer_read_here():
    source = Path(whatsapp.__file__).read_text(encoding="utf-8")

    assert "whatsapp_access_token" not in source
    # Only to find the demo number's channel without one.
    assert source.count("settings.whatsapp_phone_number_id") == 1
