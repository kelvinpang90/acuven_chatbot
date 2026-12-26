import dataclasses
import hashlib
import hmac
import logging
import time
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest

from app import session_store as ss
from app.config import Settings, settings
from app.services import whatsapp
from app.session_store import session_store
from app.tenancy import resolve
from tests import test_session_store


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


# -- without a channel and outside a turn on one: nothing (CHAT-TASK-029) --------
#
# The demo number is no longer what a send given no channel falls back on.


@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
def test_without_a_channel_or_a_turn_channel_nothing_is_sent_and_nothing_is_read(send):
    with resolve.serving(None), \
            patch.object(resolve, "read_channel") as read, \
            _ok() as mock_post:
        with pytest.raises(whatsapp.ChannelUnavailable) as refused:
            send()

    mock_post.assert_not_called()
    read.assert_not_called()
    assert not isinstance(refused.value, whatsapp.WhatsAppSendError)
    assert "gave none" in str(refused.value)


def test_the_demo_number_is_not_fallen_back_on():
    demo = _channel("3000000033", "demo-token-from-the-database")
    with resolve.serving(None), \
            patch.object(settings, "whatsapp_phone_number_id", demo.phone_number_id), \
            patch.object(resolve, "read_channel", Mock(return_value=demo)), \
            _ok() as mock_post:
        with pytest.raises(whatsapp.ChannelUnavailable):
            whatsapp.send_text_message("60123456789", "hi")

    mock_post.assert_not_called()


def test_a_typing_indicator_without_a_channel_to_send_on_is_logged_and_swallowed(caplog):
    with resolve.serving(None), _ok() as mock_post:
        assert whatsapp.send_typing_indicator("wamid.abc") is None

    mock_post.assert_not_called()
    assert any(record.levelno == logging.WARNING and "wamid.abc" in record.getMessage() for record in caplog.records)


def test_the_default_turn_channel_of_a_test_follows_settings_patched_in_it():
    """conftest's turn channel is built at the send, so a test's patched settings go out."""
    with patch.object(settings, "whatsapp_phone_number_id", "3000000044"), \
            patch.object(settings, "whatsapp_access_token", "example-token-44"), \
            _ok() as mock_post:
        whatsapp.send_text_message("60123456789", "hi")

    assert mock_post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/3000000044/messages"
    assert mock_post.call_args.kwargs["headers"]["Authorization"] == "Bearer example-token-44"


def test_the_settings_number_and_token_are_no_longer_read_here():
    source = Path(whatsapp.__file__).read_text(encoding="utf-8")

    assert "whatsapp_access_token" not in source
    assert "whatsapp_phone_number_id" not in source


# -- a web chat channel sends nothing to Meta (CHAT-TASK-164) ---------------------
#
# DESIGN_WEB_CHAT.md, "for the implementer": its Meta fields are empty, and an
# empty number and token are never handed to Meta.


WEB = resolve.ResolvedChannel(
    id=31,
    phone_number_id="",
    status="active",
    tenant_id=1,
    tenant_slug="acme",
    tenant_status="active",
    app_id="",
    business_token="",
    app_secret="",
    kind="webchat",
    site_key="ws_0123456789abcdef01234567",
)

@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
def test_a_web_chat_channel_given_is_refused_and_nothing_is_sent(send):
    with patch.object(resolve, "read_channel") as read, _ok() as mock_post:
        with pytest.raises(whatsapp.ChannelUnavailable) as refused:
            send(channel=WEB)

    mock_post.assert_not_called()
    read.assert_not_called()
    assert not isinstance(refused.value, whatsapp.WhatsAppSendError)
    assert "webchat" in str(refused.value)


@pytest.mark.parametrize("send", list(SENDS.values()), ids=list(SENDS))
def test_a_web_chat_turn_channel_is_refused_and_nothing_is_sent(send):
    with resolve.serving(WEB), _ok() as mock_post:
        with pytest.raises(whatsapp.ChannelUnavailable):
            send()

    mock_post.assert_not_called()


def test_a_whatsapp_channel_given_in_a_web_chat_turn_is_sent_on():
    with resolve.serving(WEB), _ok() as mock_post:
        whatsapp.send_text_message("60123456789", "hi", channel=ACME)

    assert mock_post.call_args.args[0] == f"{whatsapp.GRAPH_API_BASE}/{ACME.phone_number_id}/messages"


@pytest.mark.parametrize("given", [True, False], ids=["given", "the turn's"])
def test_a_typing_indicator_on_a_web_chat_channel_requests_nothing(given):
    with resolve.serving(WEB), _ok() as mock_post:
        assert whatsapp.send_typing_indicator("wamid.abc", **({"channel": WEB} if given else {})) is None

    mock_post.assert_not_called()


def test_sending_channel_refuses_a_web_chat_channel_given_or_the_turns():
    with pytest.raises(whatsapp.ChannelUnavailable):
        whatsapp.sending_channel(WEB)
    with resolve.serving(WEB):
        with pytest.raises(whatsapp.ChannelUnavailable):
            whatsapp.sending_channel(None)
    assert whatsapp.sending_channel(ACME) is ACME


# -- a coexistence number remembers what it sent (CHAT-TASK-037) ------------------
#
# DESIGN.md sections 3 and 8.3: the echo of a message we sent must not be taken
# for a colleague's reply. The numbers and message ids are example values.

CUSTOMER = "60123456789"
COEX = dataclasses.replace(ACME, coexistence=True)


def _accepted(*message_ids: str) -> httpx.Response:
    """Meta's answer to a message it accepted, with the ids it gave."""
    return httpx.Response(
        200,
        json={
            "messaging_product": "whatsapp",
            "contacts": [{"input": CUSTOMER, "wa_id": CUSTOMER}],
            "messages": [{"id": message_id} for message_id in message_ids],
        },
    )


COEX_SENDS = {
    "text": lambda: whatsapp.send_text_message(CUSTOMER, "hi", channel=COEX),
    "template": lambda: whatsapp.send_raw(
        whatsapp.build_template_message(CUSTOMER, "order_confirmed", "en", ("x",)), channel=COEX
    ),
    "interactive_list": lambda: whatsapp.send_interactive_list(
        CUSTOMER, "Pick one", "Select", [{"title": "A", "rows": [whatsapp.list_row("a", "A")]}], channel=COEX
    ),
    "quick_reply_buttons": lambda: whatsapp.send_quick_reply_buttons(
        CUSTOMER, "Quick", [{"id": "q0", "title": "Q"}], channel=COEX
    ),
}


@pytest.mark.parametrize("kind", list(COEX_SENDS))
def test_a_coexistence_channel_remembers_the_id_of_each_message_it_sent(kind):
    message_id = f"wamid.EXAMPLE-{kind}"
    answer = _accepted(message_id)

    with patch.object(whatsapp.httpx, "post", return_value=answer):
        assert COEX_SENDS[kind]() is answer

    assert session_store.was_sent(COEX, message_id) is True
    assert session_store.was_sent(BETA, message_id) is False


def test_every_id_in_the_answer_is_remembered():
    with patch.object(whatsapp.httpx, "post", return_value=_accepted("wamid.EXAMPLE-1", "wamid.EXAMPLE-2")):
        whatsapp.send_text_message(CUSTOMER, "hi", channel=COEX)

    assert session_store.was_sent(COEX, "wamid.EXAMPLE-1") is True
    assert session_store.was_sent(COEX, "wamid.EXAMPLE-2") is True


def test_a_channel_not_in_coexistence_neither_reads_the_answer_nor_remembers_anything():
    answer = Mock(spec=httpx.Response, is_error=False)

    with patch.object(whatsapp.httpx, "post", return_value=answer), \
            patch.object(session_store, "mark_sent") as mark:
        assert whatsapp.send_text_message(CUSTOMER, "hi", channel=ACME) is answer

    answer.json.assert_not_called()
    mark.assert_not_called()


def test_a_channel_without_the_coexistence_field_counts_as_not_in_it():
    bare = Mock(spec=["id", "phone_number_id", "business_token"], id=11, phone_number_id="3000000011",
                business_token="demo-token-acme")

    with patch.object(whatsapp.httpx, "post", return_value=_accepted("wamid.EXAMPLE-1")), \
            patch.object(session_store, "mark_sent") as mark:
        whatsapp.send_raw(whatsapp.build_text_message(CUSTOMER, "hi"), channel=bare)

    mark.assert_not_called()


def test_an_answer_without_messages_is_returned_and_not_logged(caplog):
    caplog.set_level(logging.DEBUG, logger=whatsapp.__name__)
    answer = httpx.Response(200, json={"success": True})

    with patch.object(whatsapp.httpx, "post", return_value=answer), \
            patch.object(session_store, "mark_sent") as mark:
        assert whatsapp.send_typing_indicator("wamid.EXAMPLE-IN", channel=COEX) is None
        assert whatsapp.send_raw(whatsapp.build_typing_indicator("wamid.EXAMPLE-IN"), channel=COEX) is answer

    mark.assert_not_called()
    assert not [record for record in caplog.records if record.name == whatsapp.__name__]


def test_an_answer_that_is_not_json_is_returned_with_one_warning(caplog):
    caplog.set_level(logging.DEBUG, logger=whatsapp.__name__)
    answer = httpx.Response(200, text="not json from the example")

    with patch.object(whatsapp.httpx, "post", return_value=answer):
        assert whatsapp.send_text_message(CUSTOMER, "hi", channel=COEX) is answer

    [record] = [record for record in caplog.records if record.name == whatsapp.__name__]
    assert record.levelno == logging.WARNING
    assert CUSTOMER not in record.getMessage()
    assert "not json from the example" not in record.getMessage()


def test_a_failure_to_remember_is_returned_with_one_warning(caplog):
    caplog.set_level(logging.DEBUG, logger=whatsapp.__name__)
    answer = _accepted("wamid.EXAMPLE-1")

    with patch.object(whatsapp.httpx, "post", return_value=answer), \
            patch.object(session_store, "mark_sent", side_effect=RuntimeError("wamid.EXAMPLE-1")):
        assert whatsapp.send_text_message(CUSTOMER, "hi", channel=COEX) is answer

    [record] = [record for record in caplog.records if record.name == whatsapp.__name__]
    assert record.levelno == logging.WARNING
    assert record.exc_info is None
    for secret in (CUSTOMER, "wamid.EXAMPLE-1", answer.text):
        assert secret not in record.getMessage()


def test_an_id_remembered_in_memory_while_redis_was_down_is_still_known_once_it_is_back():
    fake = test_session_store.FakeRedis()
    store = test_session_store._on(fake)
    fake.fail = True

    with patch.object(whatsapp, "session_store", store), \
            patch.object(whatsapp.httpx, "post", return_value=_accepted("wamid.EXAMPLE-1")):
        whatsapp.send_text_message(CUSTOMER, "hi", channel=COEX)

    fake.fail = False
    with patch.object(ss.time, "time", return_value=time.time() + ss.RETRY_AFTER_SECONDS + 1):
        assert store.was_sent(COEX, "wamid.EXAMPLE-1") is True
    assert fake.calls > 1


def test_a_refused_message_is_not_remembered_and_still_raises():
    refusal = httpx.Response(400, json={"messages": [{"id": "wamid.EXAMPLE-1"}], "error": {"message": "(#100)"}})

    with patch.object(whatsapp.httpx, "post", return_value=refusal), \
            patch.object(session_store, "mark_sent") as mark:
        with pytest.raises(whatsapp.WhatsAppSendError) as failure:
            whatsapp.send_text_message(CUSTOMER, "hi", channel=COEX)

    mark.assert_not_called()
    assert failure.value.status_code == 400
    assert failure.value.response is refusal


# -- CRM_TEMPLATES left in the environment (CHAT-TASK-154) ------------------------
#
# The CRM's template sends are gone, and the setting with them (DESIGN_CRM_LINK
# section 15 rule 19): a container still given the line starts as before.

LEFTOVER_TEMPLATES = {
    "as it was set": (
        '[{"name": "order_update", "language": "en", "category": "UTILITY",'
        ' "params": [{"label": "Order", "max_len": 20}], "body": "Your order {{1}} is ready."}]'
    ),
    # What the old checks stopped the process on: a slot with no param, listed twice.
    "as the old checks refused": (
        '[{"name": "a", "language": "en", "category": "UTILITY", "params": [], "body": "{{2}}"},'
        ' {"name": "a", "language": "en", "category": "UTILITY", "params": [], "body": "{{2}}"}]'
    ),
    "not json": "not json at all",
}


@pytest.mark.parametrize("value", list(LEFTOVER_TEMPLATES.values()), ids=list(LEFTOVER_TEMPLATES))
def test_crm_templates_left_in_the_environment_do_not_stop_the_settings(monkeypatch, value):
    monkeypatch.setenv("CRM_TEMPLATES", value)

    built = Settings(_env_file=None)

    assert not hasattr(built, "crm_templates")
    assert "crm_templates" not in Settings.model_fields
