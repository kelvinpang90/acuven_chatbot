"""What a customer's message is filed as on arrival (DESIGN_FULL_RECORD section 3, "写什么").

`message_lines.line_of` alone: what reaches the record through the webhook is
test_message_arrival.py's.
"""
import pytest

from app.routers import whatsapp_webhook
from app.services import audit, message_lines
from app.services.message_lines import line_of


def _message(kind, block) -> dict:
    return {"id": "wamid.lines.1", "from": "60123450143", "type": kind, kind: block}


@pytest.mark.parametrize(
    ("message", "line"),
    [
        (_message("text", {"body": "  ada stock?  "}), ("  ada stock?  ", "text")),
        (_message("image", {"id": "m", "caption": "this one"}), ("[photo] this one", "image")),
        (_message("image", {"id": "m"}), ("[photo]", "image")),
        (_message("video", {"id": "m", "caption": "the noise it makes"}), ("[video] the noise it makes", "video")),
        (_message("video", {"id": "m"}), ("[video]", "video")),
        (
            _message("document", {"id": "m", "filename": "quote.pdf", "caption": "please check"}),
            ("[document] quote.pdf please check", "document"),
        ),
        (_message("document", {"id": "m"}), ("[document]", "document")),
        (_message("audio", {"id": "m", "mime_type": "audio/ogg"}), ("[voice]", "voice")),
        (_message("sticker", {"id": "m"}), ("[sticker]", "sticker")),
        (
            _message(
                "location",
                {"name": "Pavilion KL", "address": "168 Jalan Bukit Bintang", "latitude": 3.149, "longitude": 101.713},
            ),
            ("[location] Pavilion KL | 168 Jalan Bukit Bintang | 3.149, 101.713", "location"),
        ),
        (_message("location", {"latitude": 3.149, "longitude": 101.713}), ("[location] 3.149, 101.713", "location")),
        (_message("location", {"address": "168 Jalan Bukit Bintang"}), ("[location] 168 Jalan Bukit Bintang", "location")),
        (_message("location", {}), ("[location]", "location")),
        (
            {
                "id": "wamid.lines.1",
                "type": "contacts",
                "contacts": [
                    {
                        "name": {"formatted_name": "Tan Mei Ling", "first_name": "Mei Ling"},
                        "phones": [{"phone": "+60 12-345 6789", "type": "CELL"}, {"phone": "+60 3-2141 0000"}],
                    }
                ],
            },
            ("[contact] Tan Mei Ling +60 12-345 6789, +60 3-2141 0000", "contacts"),
        ),
        (
            {
                "id": "wamid.lines.1",
                "type": "contacts",
                "contacts": [
                    {"name": {"first_name": "Ali", "last_name": "Hassan"}, "phones": [{"wa_id": "60198765432"}]},
                    {"name": {"formatted_name": "Siti"}},
                ],
            },
            ("[contact] Ali Hassan 60198765432; Siti", "contacts"),
        ),
        (
            _message("interactive", {"type": "button_reply", "button_reply": {"id": "yes", "title": "Yes please"}}),
            ("Yes please", "interactive"),
        ),
        (
            _message("interactive", {"type": "list_reply", "list_reply": {"id": "sku:12", "title": "TWS Earbuds Pro"}}),
            ("TWS Earbuds Pro", "interactive"),
        ),
        (
            _message("interactive", {"type": "list_reply", "list_reply": {"id": "sku:12"}}),
            ("[list_reply]", "interactive"),
        ),
        (_message("button", {"payload": "STOP", "text": "Stop promotions"}), ("Stop promotions", "interactive")),
        (_message("button", {"payload": "STOP"}), ("[button]", "interactive")),
        (
            _message("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}}),
            ("[form]", "interactive"),
        ),
        (_message("interactive", {"type": "call_permission_reply"}), ("[unsupported]", "interactive")),
        (
            _message("reaction", {"message_id": "wamid.ours", "emoji": "\N{THUMBS UP SIGN}"}),
            ("[reaction] \N{THUMBS UP SIGN}", "reaction"),
        ),
        (_message("order", {"catalog_id": "1"}), ("[unsupported]", "other")),
        (_message("unsupported", {}), ("[unsupported]", "other")),
        ({"id": "wamid.lines.1"}, ("[unsupported]", "other")),
    ],
    ids=[
        "text kept as sent",
        "photo",
        "photo without caption",
        "video",
        "video without caption",
        "document",
        "document without a name",
        "voice",
        "sticker",
        "location",
        "location without names",
        "location address only",
        "location empty",
        "one contact card",
        "two contact cards",
        "button",
        "list row",
        "list row without title",
        "template button",
        "template button without text",
        "form",
        "unknown interactive",
        "reaction",
        "unknown type",
        "meta's unsupported",
        "no type",
    ],
)
def test_each_kind_is_filed_as_the_design_says(message, line):
    assert line_of(message) == line


@pytest.mark.parametrize(
    "message",
    [
        _message("system", {"body": "The customer changed their number.", "type": "user_changed_number"}),
        _message("reaction", {"message_id": "wamid.ours", "emoji": ""}),
        _message("reaction", {"message_id": "wamid.ours"}),
    ],
    ids=["system", "reaction taken back", "reaction without emoji"],
)
def test_a_notice_of_metas_and_a_reaction_taken_back_are_not_filed(message):
    assert line_of(message) is None


@pytest.mark.parametrize(
    "message",
    [
        _message("text", None),
        _message("text", {"body": 12}),
        _message("image", "not a block"),
        _message("image", {"caption": ["a", "list"]}),
        _message("document", {"filename": 7, "caption": None}),
        _message("location", {"latitude": "x", "longitude": float("nan"), "name": {"a": 1}}),
        _message("location", {"latitude": True, "longitude": None}),
        {"type": "contacts", "contacts": "nobody"},
        {"type": "contacts", "contacts": [None, 3, {"name": "Ali", "phones": "0123"}, {"phones": [None, {"phone": 5}]}]},
        _message("interactive", None),
        _message("interactive", {"type": "button_reply", "button_reply": "yes"}),
        _message("interactive", {"type": ["list_reply"]}),
        _message("button", {"text": 3}),
        _message("reaction", {"emoji": 1}),
        {"type": ["text"], "text": {"body": "hi"}},
        "not a message",
        None,
    ],
)
def test_a_field_missing_or_of_the_wrong_type_never_raises(message):
    line = line_of(message)

    assert line is None or (isinstance(line[0], str) and isinstance(line[1], str))


def test_the_markers_of_a_photo_and_a_file_are_the_webhooks_own():
    """Moved here, and the webhook files the history with these same ones."""
    assert whatsapp_webhook.PHOTO_MARKER is message_lines.PHOTO_MARKER == "[photo]"
    assert whatsapp_webhook.DOCUMENT_MARKER is message_lines.DOCUMENT_MARKER == "[document]"
    assert whatsapp_webhook._photo_text("") == line_of(_message("image", {}))[0]


def test_each_new_source_is_its_kind_and_fits_the_column():
    assert (audit.VIDEO, audit.STICKER, audit.LOCATION, audit.CONTACTS, audit.REACTION, audit.OTHER) == (
        "video", "sticker", "location", "contacts", "reaction", "other"
    )
    for source in (audit.VIDEO, audit.STICKER, audit.LOCATION, audit.CONTACTS, audit.REACTION, audit.OTHER):
        assert len(source) <= 16


def test_the_crms_line_is_not_this_one():
    """`_customer_message_body` is the CRM's and unchanged: a photo is still `[image]` there."""
    photo = _message("image", {"caption": "this one"})

    assert whatsapp_webhook._customer_message_body(photo, "") == "[image] this one"
    assert line_of(photo)[0] == "[photo] this one"
