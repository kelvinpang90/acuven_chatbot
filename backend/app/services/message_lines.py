"""What a customer's message is filed as the moment it arrives (DESIGN_FULL_RECORD F-1, F-6).

Every message on a WhatsApp channel is written down before anything decides
who answers it, so this has to say something for every kind Meta sends --
including the ones nothing downstream reads: a sticker, a location, a contact
card, a video. A colleague who has the conversation needs the address and the
phone number, not "they sent something".

Not the CRM's line. That is `_customer_message_body` in the webhook, and it
stays as it is: the CRM is pushed what it has always been pushed.

Nothing here raises. Meta's payloads change shape under us, and a field that is
missing or of the wrong type costs its own part of the line, never the line.
"""
from __future__ import annotations

import math

from app.services import audit

# What a photo leaves behind in the history the model is replayed next turn. The
# picture itself is gone by then -- see llm.Image -- and without this the turn
# reads as if the customer had sent the caption on its own, or, where there was
# no caption, as if they had sent nothing at all.
PHOTO_MARKER = "[photo]"
# The document's stand-in in the history -- and, unlike the photo's, also the
# address the file is filed under: `llm` finds this exact line again on every
# later turn and hangs the PDF back on it. Which is why the filename is in it.
DOCUMENT_MARKER = "[document]"
VIDEO_MARKER = "[video]"
# Until it is heard: the transcript takes the row's place once there is one.
VOICE_MARKER = "[voice]"
STICKER_MARKER = "[sticker]"
LOCATION_MARKER = "[location]"
CONTACT_MARKER = "[contact]"
# Until the booking is written: the sentence it comes to takes the row's place.
FORM_MARKER = "[form]"
REACTION_MARKER = "[reaction]"
UNSUPPORTED_MARKER = "[unsupported]"
# What an edited message is filed under, ahead of its new words, a colleague's
# from the phone (channels/echo.py) and a customer's alike.
EDITED_MARKER = "[edited]"
# The two kinds Meta sends only on a number also in the WhatsApp Business app.
EDIT = "edit"
REVOKE = "revoke"


def line_of(message) -> tuple[str, str] | None:
    """The words and the source a customer's message is filed under; None for one that is not filed.

    Not filed: Meta's own `system` notices, which are not the customer's
    words, a reaction taken back (one with no emoji), and a message taken
    back, whose own line stays (DESIGN_FULL_RECORD section 1). A text is its
    body as sent, spaces and all; everything else is a marker and whatever
    came with it.
    """
    if not isinstance(message, dict):
        return UNSUPPORTED_MARKER, audit.OTHER
    kind = message.get("type")
    block = message.get(kind) if isinstance(kind, str) else None
    block = block if isinstance(block, dict) else {}
    if kind in ("system", REVOKE):
        return None
    if kind == "text":
        body = block.get("body")
        return (body if isinstance(body, str) else ""), audit.TEXT
    if kind == "image":
        return _marked(PHOTO_MARKER, _words(block.get("caption"))), audit.IMAGE
    if kind == "video":
        return _marked(VIDEO_MARKER, _words(block.get("caption"))), audit.VIDEO
    if kind == "document":
        return _marked(DOCUMENT_MARKER, _words(block.get("filename")), _words(block.get("caption"))), audit.DOCUMENT
    if kind == "audio":
        return VOICE_MARKER, audit.VOICE
    if kind == "sticker":
        return STICKER_MARKER, audit.STICKER
    if kind == "location":
        return _location(block), audit.LOCATION
    if kind == "contacts":
        # The one kind whose block is a list: every card the customer shared.
        return _contacts(message.get("contacts")), audit.CONTACTS
    if kind == "interactive":
        return _interactive(block), audit.INTERACTIVE
    if kind == "button":
        # A button on one of our templates: what it says on it.
        return _words(block.get("text")) or "[button]", audit.INTERACTIVE
    if kind == "reaction":
        emoji = _words(block.get("emoji"))
        return (_marked(REACTION_MARKER, emoji), audit.REACTION) if emoji else None
    if kind == EDIT:
        return _marked(EDITED_MARKER, edited_words(message)), audit.TEXT
    return UNSUPPORTED_MARKER, audit.OTHER


def edited_words(message: dict) -> str:
    """The new words of an edit, a text's or a caption's, trimmed; "" when it has none that read."""
    edit = message.get(EDIT)
    edited = edit.get("message") if isinstance(edit, dict) else None
    kind = edited.get("type") if isinstance(edited, dict) else None
    block = edited.get(kind) if isinstance(kind, str) else None
    if not isinstance(block, dict):
        return ""
    return _words(block.get("body" if kind == "text" else "caption"))


def _interactive(block: dict) -> str:
    """A tapped button or list row as the customer saw it, a form as its marker; anything else unsupported."""
    reply_type = block.get("type")
    if reply_type == "nfm_reply":
        return FORM_MARKER
    if reply_type in ("button_reply", "list_reply"):
        selected = block.get(reply_type)
        title = _words(selected.get("title")) if isinstance(selected, dict) else ""
        return title or f"[{reply_type}]"
    return UNSUPPORTED_MARKER


def _location(block: dict) -> str:
    """`[location] name | address | latitude, longitude`, each part there only when it is."""
    coordinates = ", ".join(
        part for part in (_number(block.get("latitude")), _number(block.get("longitude"))) if part
    )
    place = " | ".join(
        part for part in (_words(block.get("name")), _words(block.get("address")), coordinates) if part
    )
    return _marked(LOCATION_MARKER, place)


def _contacts(cards) -> str:
    """`[contact]` and each card's name and every number on it, the cards apart by semicolons."""
    if not isinstance(cards, list):
        return CONTACT_MARKER
    shown = [_card(card) for card in cards if isinstance(card, dict)]
    return _marked(CONTACT_MARKER, "; ".join(each for each in shown if each))


def _card(card: dict) -> str:
    name = card.get("name")
    name = name if isinstance(name, dict) else {}
    called = _words(name.get("formatted_name")) or " ".join(
        part for part in (_words(name.get("first_name")), _words(name.get("last_name"))) if part
    )
    phones = card.get("phones")
    numbers = [
        _words(each.get("phone")) or _words(each.get("wa_id"))
        for each in (phones if isinstance(phones, list) else [])
        if isinstance(each, dict)
    ]
    return " ".join(part for part in (called, ", ".join(number for number in numbers if number)) if part)


def _marked(marker: str, *parts: str) -> str:
    return " ".join((marker, *(part for part in parts if part)))


def _words(value) -> str:
    """A string field, trimmed; anything that is not a string is nothing."""
    return value.strip() if isinstance(value, str) else ""


def _number(value) -> str:
    """A coordinate as Meta sends it, a number, or as a string; anything else is nothing."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(value) if math.isfinite(value) else ""
    return _words(value)
