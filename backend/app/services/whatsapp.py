from __future__ import annotations

import hashlib
import hmac
import logging
import re
from collections.abc import Sequence

import httpx

from app.services import phone
from app.session_store import session_store
from app.tenancy import resolve
# Here too, so a caller of this module catches it as `whatsapp.ChannelUnavailable`.
from app.tenancy.resolve import ChannelUnavailable, ResolvedChannel

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.facebook.com/v20.0"
REQUEST_TIMEOUT_SECONDS = 10

# Meta's own caps on the text a message may carry. Going over is a 400, which is
# indistinguishable from every other 400 unless we keep inside them ourselves.
MAX_TEXT_BODY_CHARS = 4096
MAX_INTERACTIVE_BODY_CHARS = 1024

# And its caps on a selectable list: ten rows across every section, and these
# lengths per row. The same reasoning -- over any of them is a 400 that takes the
# whole message with it, so the customer gets nothing rather than a long list.
MAX_LIST_ROWS = 10
MAX_ROW_TITLE_CHARS = 24
MAX_ROW_DESCRIPTION_CHARS = 72
MAX_BUTTON_TITLE_CHARS = 20

# How much of Meta's rejection to quote back into the log. Their errors carry a
# message, a code and a trace id, and all three are worth having.
MAX_ERROR_CHARS = 500


def _recipient(to: str) -> dict:
    """Address one outgoing message.

    A phone number goes in `to`, the field this API has always had. A customer
    who has hidden their number behind a username reaches us as a BSUID, and
    Meta addresses those with `recipient` instead.

    NOT YET VERIFIED AGAINST A LIVE SEND. Meta's own send-message guide still
    documents `to` alone; `recipient` comes from their SDK reference. Left as a
    single decision in one place for exactly that reason -- and a wrong guess is
    now a loud `WhatsAppSendError` from `send_raw` on the first such message,
    rather than a customer nobody can answer.
    """
    return {"recipient": to} if phone.is_bsuid(to) else {"to": to}


class UnsendableMessage(ValueError):
    """We were asked to build a message WhatsApp would refuse.

    Always a bug on our side rather than a fact about the customer, so it is
    raised where the message is built: the alternative is Meta answering a bare
    400 several layers away, with nothing left to say which of our callers
    produced it.
    """


class WhatsAppSendError(RuntimeError):
    """Meta refused to deliver a message. Carries what they said about it.

    `status_code` and `response` are Meta's answer itself, for the one caller
    that has to tell a refusal (4xx: it was not sent) from a failure on Meta's
    side (5xx: it may have been) -- a colleague's reply from the workbench,
    `workbench/sending.py`.
    """

    def __init__(self, message: str, *, status_code: int | None = None, response: httpx.Response | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


def sending_channel(channel: ResolvedChannel | None) -> ResolvedChannel:
    """The channel to send on (DESIGN.md section 5.2 points 1 and 4).

    In this order: `channel` when one was given; else the channel the turn in
    progress serves (`resolve.turn_channel`, CHAT-TASK-013), which is how a
    reply, and a file a tool uploads, go out on the number the message came in
    on without every caller passing it along.

    Neither is ChannelUnavailable: the caller gave no channel and is not in a
    turn on one. There is no default number to fall back on any more
    (CHAT-TASK-029). So is a web chat channel, given or the turn's
    (CHAT-TASK-164): it has no number or token to send with. Resolved before
    any request is made, so that error always means nothing was sent.
    """
    if channel is None:
        channel = resolve.turn_channel()
    if channel is None:
        raise ChannelUnavailable(
            "no channel to send on: the caller gave none and is not in a turn on one"
        )
    kind = getattr(channel, "kind", resolve.WHATSAPP)
    if kind != resolve.WHATSAPP:
        raise ChannelUnavailable(
            f"no WhatsApp channel to send on: the channel {channel.id} is a {kind} channel"
        )
    return channel


def _headers(channel: ResolvedChannel) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {channel.business_token}",
        "Content-Type": "application/json",
    }


def _messages_url(channel: ResolvedChannel) -> str:
    return f"{GRAPH_API_BASE}/{channel.phone_number_id}/messages"


def verify_signature(payload: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Verify Meta's X-Hub-Signature-256 header against the raw request body."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    received = signature_header.removeprefix("sha256=")
    return hmac.compare_digest(expected, received)


def markdown_to_whatsapp(text: str) -> str:
    """Convert the small subset of markdown Claude tends to output into WhatsApp's own syntax."""
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)  # **bold** -> *bold*
    text = re.sub(r"`(.+?)`", r"```\1```", text)  # `code` -> ```code```
    return text


def _clip(text: str, limit: int) -> str:
    """The text as far as it fits, with a mark where it was cut."""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _body(text: str, limit: int) -> str:
    """The text as WhatsApp will actually accept it.

    Every message we send ends up here, which is the point: the channel's rules
    belong at the one door out, not repeated at each of the growing number of
    places that produce text -- a model reply, a transcription, a proactive
    notification. A caller cannot forget a rule it never has to know.

    Empty is refused rather than repaired. Meta answers an empty body with a
    plain 400 and no explanation, and the only way to produce one is a bug
    upstream; sending filler in its place would hide that bug behind a message
    the customer cannot act on either.
    """
    text = markdown_to_whatsapp(text or "").strip()
    if not text:
        raise UnsendableMessage("refusing to send a message with no text in it")
    return _clip(text, limit)


def build_text_message(to: str, text: str) -> dict:
    return {
        "messaging_product": "whatsapp",
        **_recipient(to),
        "type": "text",
        "text": {"body": _body(text, MAX_TEXT_BODY_CHARS)},
    }


def build_template_message(to: str, name: str, language: str, params: Sequence[str]) -> dict:
    """One approved template, filled in. See docs/whatsapp-templates.md.

    The only kind of message WhatsApp will carry once the customer's 24-hour
    window has closed, which is why `notify` reaches for it rather than giving up.

    The slots are positional -- `{{1}}` is `params[0]` -- and Meta holds the
    wording, not us. That is what makes the order of the parameters in that
    document a contract rather than a description of it: swap two there and
    nothing here fails, the customer simply reads their order total where the
    order number should be.
    """
    template: dict = {"name": name, "language": {"code": language}}
    if params:
        template["components"] = [
            {
                "type": "body",
                "parameters": [{"type": "text", "text": str(value)} for value in params],
            }
        ]
    return {
        "messaging_product": "whatsapp",
        **_recipient(to),
        "type": "template",
        "template": template,
    }


def list_row(row_id: str, title: str, description: str = "") -> dict:
    """One selectable row, cut to the lengths Meta accepts.

    Callers pass whatever the row is really called -- a product name, a demo
    name -- and the channel's limits are applied at this one door rather than at
    each of the places that build a row. An empty description is left out
    entirely: sent as an empty string it becomes a blank second line.
    """
    row = {"id": row_id, "title": _clip(title, MAX_ROW_TITLE_CHARS)}
    if description:
        row["description"] = _clip(description, MAX_ROW_DESCRIPTION_CHARS)
    return row


def _within_row_cap(sections: list[dict]) -> list[dict]:
    """The sections, holding no more rows than one list message can carry.

    The tail is dropped rather than the message refused: an eleventh product
    that nobody can tap costs the customer nothing, while a 400 costs them the
    ten they could have. Whoever built the rows knows what was cut and is the
    one that should say so in the body text.
    """
    kept: list[dict] = []
    room = MAX_LIST_ROWS
    for section in sections:
        rows = section.get("rows", [])[:room]
        room -= len(rows)
        if rows:
            kept.append({**section, "rows": rows})
    dropped = sum(len(section.get("rows", [])) for section in sections) - MAX_LIST_ROWS
    if dropped > 0:
        logger.warning("dropping %d list rows over WhatsApp's cap of %d", dropped, MAX_LIST_ROWS)
    return kept


def build_interactive_list(
    to: str,
    body_text: str,
    button_text: str,
    sections: list[dict],
    header_text: str | None = None,
) -> dict:
    """sections follows Meta's format: [{"title": str, "rows": [{"id": str, "title": str, "description": str}]}]."""
    interactive: dict = {
        "type": "list",
        "body": {"text": _body(body_text, MAX_INTERACTIVE_BODY_CHARS)},
        "action": {"button": button_text, "sections": _within_row_cap(sections)},
    }
    if header_text:
        interactive["header"] = {"type": "text", "text": header_text}

    return {
        "messaging_product": "whatsapp",
        **_recipient(to),
        "type": "interactive",
        "interactive": interactive,
    }


def build_document_message(to: str, media_id: str, filename: str, caption: str = "") -> dict:
    """Send a file already uploaded to Meta, by reference.

    `filename` is what the customer sees in the chat and what their phone saves,
    so it carries the document number rather than a temporary name. The caption
    is optional at Meta's end and omitted rather than sent empty.
    """
    document: dict = {"id": media_id, "filename": filename}
    if caption:
        document["caption"] = caption
    return {
        "messaging_product": "whatsapp",
        **_recipient(to),
        "type": "document",
        "document": document,
    }


def build_quick_reply_buttons(to: str, body_text: str, buttons: list[dict]) -> dict:
    """buttons: [{"id": str, "title": str}, ...]. Meta allows at most 3 reply buttons per message."""
    return {
        "messaging_product": "whatsapp",
        **_recipient(to),
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": _body(body_text, MAX_INTERACTIVE_BODY_CHARS)},
            "action": {
                "buttons": [
                    {
                        "type": "reply",
                        "reply": {"id": b["id"], "title": _clip(b["title"], MAX_BUTTON_TITLE_CHARS)},
                    }
                    for b in buttons[:3]
                ]
            },
        },
    }


def build_flow_message(
    to: str,
    body_text: str,
    flow_id: str,
    flow_token: str,
    cta: str,
    screen: str,
    data: dict | None = None,
    header_text: str | None = None,
    mode: str = "published",
) -> dict:
    """A native form, opened and filled in without leaving WhatsApp (task 24).

    `flow_action` is "navigate" rather than "data_exchange", and that is the
    decision this whole feature rests on. data_exchange makes Meta call a public
    endpoint of ours for every screen, over a key exchange we would have to set
    up and keep -- days of work for a form with four fields. navigate hands the
    screen its data up front, right here in `flow_action_payload`, and the filled
    form comes back as one inbound `nfm_reply` message through the webhook we
    already have.

    `flow_token` is echoed back untouched with that reply, so it is how a
    submission is tied to the conversation it came from. It travels through
    Meta's systems: put a correlation id in it, never a phone number.

    `mode` is "draft" only while trying an unpublished Flow -- Meta rejects it
    once the Flow is live. See `settings.whatsapp_flow_mode`.
    """
    parameters: dict = {
        "flow_message_version": "3",
        "flow_token": flow_token,
        "flow_id": flow_id,
        "flow_cta": _clip(cta, MAX_BUTTON_TITLE_CHARS),
        "flow_action": "navigate",
        "flow_action_payload": {"screen": screen, "data": data or {}},
    }
    if mode == "draft":
        parameters["mode"] = "draft"

    interactive: dict = {
        "type": "flow",
        "body": {"text": _body(body_text, MAX_INTERACTIVE_BODY_CHARS)},
        "action": {"name": "flow", "parameters": parameters},
    }
    if header_text:
        interactive["header"] = {"type": "text", "text": header_text}

    return {
        "messaging_product": "whatsapp",
        **_recipient(to),
        "type": "interactive",
        "interactive": interactive,
    }


def _sent(payload: dict, channel: ResolvedChannel | None) -> httpx.Response:
    """`send_raw(payload)`, with `channel` only when there is one.

    Without one the call keeps its old single-argument shape, which stand-ins
    for `send_raw` elsewhere still take.
    """
    if channel is None:
        return send_raw(payload)
    return send_raw(payload, channel=channel)


def send_raw(payload: dict, channel: ResolvedChannel | None = None) -> httpx.Response:
    """Hand one built payload to Meta, and refuse to shrug off a rejection.

    Returning the response and letting callers ignore it is how a customer came
    to sit in silence while the log showed nothing but a routine httpx line at
    INFO: Meta had answered 400 and no code anywhere looked. A raise here lands
    in the caller's handler as a logged traceback carrying Meta's own words.

    Sent on `channel`'s number with its token; see `sending_channel` for none.
    ChannelUnavailable is raised as it is, not as a WhatsAppSendError: that one
    is Meta's answer, and this means Meta was never asked.

    On a coexistence channel the ids Meta gives what it accepted are
    remembered (`_remember_sent`).
    """
    channel = sending_channel(channel)
    response = httpx.post(
        _messages_url(channel), headers=_headers(channel), json=payload, timeout=REQUEST_TIMEOUT_SECONDS
    )
    if response.is_error:
        raise WhatsAppSendError(
            f"WhatsApp refused a {payload.get('type', '?')} message "
            f"(HTTP {response.status_code}): {response.text[:MAX_ERROR_CHARS]}",
            status_code=response.status_code,
            response=response,
        )
    if getattr(channel, "coexistence", False):
        _remember_sent(response, channel)
    return response


def _remember_sent(response: httpx.Response, channel: ResolvedChannel) -> None:
    """Mark each message id in Meta's answer as ours (CHAT-TASK-037).

    DESIGN.md sections 3 and 8.3: a colleague's message on a coexistence number
    arrives as an echo and silences the bot. Meta says what we send through the
    API makes no echo; if it ever does, these ids are how the echo is told from
    a colleague's.

    Never raises: the message has gone out, and the caller must hear so. An
    answer without `messages` -- the typing indicator's -- is ordinary and
    passes in silence. The warning names the channel only: the ids carry the
    customer's number.
    """
    try:
        answer = response.json()
    except ValueError:
        logger.warning(
            "Meta's answer to a send on channel %s is not JSON; its message ids are not remembered", channel.id
        )
        return
    messages = answer.get("messages") if isinstance(answer, dict) else None
    if not messages:
        return
    try:
        for message in messages:
            session_store.mark_sent(channel, message["id"])
    except Exception as error:
        logger.warning(
            "could not remember the message ids of a send on channel %s (%s)", channel.id, type(error).__name__
        )


def send_text_message(to: str, text: str, channel: ResolvedChannel | None = None) -> httpx.Response:
    return _sent(build_text_message(to, text), channel)


def send_interactive_list(
    to: str,
    body_text: str,
    button_text: str,
    sections: list[dict],
    header_text: str | None = None,
    channel: ResolvedChannel | None = None,
) -> httpx.Response:
    return _sent(build_interactive_list(to, body_text, button_text, sections, header_text), channel)


def send_quick_reply_buttons(
    to: str, body_text: str, buttons: list[dict], channel: ResolvedChannel | None = None
) -> httpx.Response:
    return _sent(build_quick_reply_buttons(to, body_text, buttons), channel)


def build_typing_indicator(message_id: str) -> dict:
    """Show "typing…" under our name, in answer to the message just received.

    Addressed by the incoming message id rather than by recipient: Meta folds
    this into the mark-as-read call, so the one request both turns the
    customer's ticks blue and starts the indicator. There is deliberately no
    matching "stop" -- Meta dismisses it the moment our reply arrives, and
    otherwise after about 25 seconds.
    """
    return {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": message_id,
        "typing_indicator": {"type": "text"},
    }


def send_typing_indicator(message_id: str, channel: ResolvedChannel | None = None) -> None:
    """Start the indicator if we can, and never let it cost the customer a reply.

    The only send in this module that swallows its failure, because it is the
    only one the customer is not waiting for: a reply that never arrives because
    the decoration in front of it raised would be strictly worse than no
    decoration at all. Meta's refusal is logged with its own words -- which is
    also how we would find out that this Graph API version lacks the field. A
    channel that cannot be resolved is swallowed the same way.
    """
    if not message_id:
        return
    try:
        _sent(build_typing_indicator(message_id), channel)
    except (WhatsAppSendError, ChannelUnavailable, httpx.HTTPError) as failure:
        logger.warning("Could not show a typing indicator for %s: %s", message_id, failure)
