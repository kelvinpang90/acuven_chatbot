"""A CRM agent's reply, sent to WhatsApp at most once however often it is asked.

The inside of `POST /internal/crm/send` (`routers/internal_crm.py` is the door).
The contract is `docs/chatbot-replies.md` section 5 in acuven_crm_demo: the CRM
stores the agent's message first, then asks us to send it, and retries with the
same `request_id` whenever it cannot tell whether the first try went out.

Two promises, and every branch below keeps one of them:

1. However many times one `request_id` arrives, the visitor gets the message at
   most once. A Redis key per request remembers "sending" and then the id Meta
   gave the message; with no Redis to remember it in, nothing is sent at all.
2. The CRM can tell "it was not sent" from "nobody knows". Meta refusing (4xx)
   is the first: the key is freed so a retry really sends, and the CRM drops its
   copy. Meta failing on its own side (5xx), or no answer at all, is the second:
   the key is left to expire, so a retry inside two minutes cannot send twice,
   and the CRM keeps its copy as "not confirmed".

Not the console's path on purpose. `notify._send` swallows a refusal and the
console reports success, which is fine for a person watching the screen and
wrong for a caller that has to decide whether to keep a message (contract
section 13).

Once Meta has the message, contract section 5 step 4, in this order: the key
holds Meta's id, the CRM's `agent_reply` is queued, the takeover starts or is
renewed, and the reply goes into the history and the audit log. Each of the
last two is caught on its own: by then the visitor has the message, and nothing
that fails afterwards may make the answer anything but "sent".

`send_template` is `POST /internal/crm/send-template` (task 46.2, phase-three
contract section 7): a whitelisted template instead of text, through the same
key space and every step above; only the message and the body filed differ.

`hand_back` is the CRM's other request, `POST /internal/crm/handback` (task
42.1): the same takeover, ended.

The CRM names no channel, so all of them go out on the one channel of this
instance that hands over to the CRM inbox (`resolve.inbox_channel`,
CHAT-TASK-029), taken after the key and run as a turn on it. None, or more than
one, is answered as "not sent".

Moved to the workbench (CHAT-TASK-103, DESIGN_CRM_LINK section 7 and section
15 rule 6): while any channel of this instance is linked to the CRM
(`resolve.crm_linked`, disabled channels included), all three are refused with
a 422 `moved_to_workbench`, which the CRM reads as "not sent" -- a 409 it would
read as "not known". A send checks it once the key is taken, so a request sent
before is still a duplicate and one being sent still a 409; a new one frees the
key and sends nothing, queues nothing and takes nobody over. A hand-back is
refused before anything, and ends no round. Not knowing whether a channel is
linked is answered as having no channel to use. Unlinked again, all three are
as before.

`set_owner` is the CRM's notice that a visitor's owner changed (`POST
/internal/crm/owner`, CHAT-TASK-103, DESIGN_CRM_LINK 6.1 point 2 and section
7): written as `conversation_store.set_crm_owner` writes the owner from an
event's answer, which also leaves out any channel not linked.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from app.config import settings
import time

from app.console import events
from app.config import CrmTemplate
from app.conversations import store as conversation_store
from app.conversations.store import ConversationUnavailable
from app.services import audit, crm_events, crm_templates, handover, whatsapp
from app.services.user_store import user_store
from app.tenancy import resolve

logger = logging.getLogger(__name__)

KEY_PREFIX = "chat:crm_send:"
# How long "sending" holds the key. Long enough to outlast one send (Meta gets
# ten seconds) and the CRM's own 30-second limit; short enough that a send that
# died half-way can be retried the same afternoon. Contract section 5.
SENDING_SECONDS = 120
# How long the id is kept. The CRM only retries messages under 24 hours old.
SENT_SECONDS = 48 * 60 * 60
# What of Meta's error title the CRM gets; the CRM stores 300 too.
MAX_TITLE_CHARS = 300

SENDING = {"state": "sending"}

# The answer to the CRM's old requests while a channel is linked (DESIGN_CRM_LINK section 7).
MOVED_TO_WORKBENCH = {"result": "rejected", "error_code": "moved_to_workbench"}

# What the console and the audit log call a reply typed in the CRM. Beside
# `notify.HUMAN_TOOL` ("human.reply"), which is one typed at the console.
CRM_REPLY_TOOL = "crm.reply"

# Same reasoning as `user_store` and `crm_events`: Redis is one hop away, and a
# Redis that is down must cost the CRM a second, not a default timeout.
CONNECT_TIMEOUT_SECONDS = 1.0
OPERATION_TIMEOUT_SECONDS = 1.0


def _default_client(url: str):
    import redis

    return redis.Redis.from_url(
        url,
        socket_connect_timeout=CONNECT_TIMEOUT_SECONDS,
        socket_timeout=OPERATION_TIMEOUT_SECONDS,
        decode_responses=True,
    )


# Swapped out by tests, the way `crm_events` does it.
_client_factory = _default_client
_client = None


def _redis():
    global _client
    if not settings.redis_url:
        raise RuntimeError("REDIS_URL is empty")
    if _client is None:
        _client = _client_factory(settings.redis_url)
    return _client


def _now() -> float:
    # The hand-back's moment, read once here and handed to `handover.release`. Its
    # own clock so a test can tell this reading from any other.
    return time.time()


def reset() -> None:
    """Forget the connection. Tests."""
    global _client
    _client = None


def _tail(number: str) -> str:
    """Enough of a number to tell two visitors apart in a log, and no more."""
    return f"...{number[-4:]}"


def _known(raw: str | None) -> tuple[int, dict] | None:
    """The answer a key that is already taken decides, or None if it is gone."""
    if raw is None:
        return None
    try:
        sent = json.loads(raw).get("wa_message_id")
    except Exception:
        sent = None
    if sent:
        # Sent before. Not sent again, and no takeover in the answer: whatever
        # happened to the takeover since is not this request's to report, and
        # "now" would be passed off as the moment it changed. Contract section 5.
        return 200, {"result": "duplicate", "wa_message_id": sent, "handover": None}
    return 409, {"result": "in_progress"}


def _refusal(failure: whatsapp.WhatsAppSendError) -> dict:
    """Meta's code and title from a refused send, as far as they can be read."""
    try:
        error = failure.response.json().get("error")
    except Exception:
        error = None
    if not isinstance(error, dict):
        return {"result": "rejected", "error_code": None, "error_title": None}
    code = error.get("code")
    title = error.get("error_user_title") or error.get("title") or error.get("message")
    return {
        "result": "rejected",
        "error_code": code if isinstance(code, int) else None,
        "error_title": str(title)[:MAX_TITLE_CHARS] if title else None,
    }


def _forget(client, key: str, request_id: str) -> None:
    try:
        client.delete(key)
    except Exception:
        # The placeholder expires on its own; until then a retry is a 409.
        logger.exception("crm send %s: could not free the key after a failed send", request_id)


def send(
    *,
    request_id: str,
    phone: str,
    bsuid: str | None,
    text: str,
    agent_id: str,
    agent_name: str,
) -> tuple[int, dict]:
    """Send one agent's reply. Returns the status code and body for the CRM.

    `request_id` arrives canonical (the door parses it as a UUID) and `text`
    trimmed. `bsuid` only helps find the visitor's record.
    """
    return _deliver(
        request_id=request_id,
        phone=phone,
        bsuid=bsuid,
        build=lambda: whatsapp.build_text_message(phone, text),
        body=text,
        kind={"kind": "text"},
        agent_id=agent_id,
        agent_name=agent_name,
        reason=f"replied from the CRM by {agent_name}",
    )


def send_template(
    *,
    request_id: str,
    phone: str,
    bsuid: str | None,
    template: CrmTemplate,
    values: list[str],
    agent_id: str,
    agent_name: str,
) -> tuple[int, dict]:
    """Send one whitelisted template for an agent. Returns the status code and body.

    `template` and `values` arrive checked (the door ran them past
    `crm_templates`). Answers as `send` does, plus the rendered `body` when it
    went out -- only then: a duplicate's key holds Meta's id alone, and this
    request's values rendered again are not provably what was sent.
    """
    body = crm_templates.render(template, values)
    status, answer = _deliver(
        request_id=request_id,
        phone=phone,
        bsuid=bsuid,
        build=lambda: whatsapp.build_template_message(phone, template.name, template.language, values),
        body=body,
        kind={"kind": "template", "template_name": template.name},
        agent_id=agent_id,
        agent_name=agent_name,
        reason=f"sent a template from the CRM by {agent_name}",
        detail={"template": template.name, "language": template.language},
    )
    if answer.get("result") == "sent":
        answer = {**answer, "body": body}
    return status, answer


def _deliver(
    *,
    request_id: str,
    phone: str,
    bsuid: str | None,
    build,
    body: str,
    kind: dict,
    agent_id: str,
    agent_name: str,
    reason: str,
    detail: dict | None = None,
) -> tuple[int, dict]:
    """Everything `send` and `send_template` share, from the key to the history.

    `build` makes the message for Meta, called once the key is ours; `body` is
    what the visitor reads, for the event and the history. `kind` goes into the
    `agent_reply` message as is (phase-three contract section 6, item 2);
    `detail` onto the audit row and the console span beside who sent it.
    """
    key = f"{KEY_PREFIX}{request_id}"

    try:
        client = _redis()
        # Taking the key is the check: NX fails exactly when this request has
        # been seen before, and then what the key holds is the answer. One
        # atomic step, so two copies arriving together cannot both send.
        if not client.set(key, json.dumps(SENDING), nx=True, ex=SENDING_SECONDS):
            # Gone again by the time it is read (the placeholder expired in
            # between): still not ours to send. The next retry will be.
            return _known(client.get(key)) or (409, {"result": "in_progress"})
    except Exception:
        logger.exception("crm send %s: no Redis for the idempotency key, so not sending", request_id)
        return 503, {"result": "unavailable"}

    # After the key, so a request already answered is answered the same
    # whatever has happened to the channels since.
    linked = _linked("send", request_id)
    if linked is None or linked:
        # Nothing has left this process: free the key, and answer "not sent".
        _forget(client, key, request_id)
        return (503, {"result": "unavailable"}) if linked is None else (422, dict(MOVED_TO_WORKBENCH))

    inbox = _inbox_channel("send", request_id)
    if inbox is None:
        # Nothing has left this process: free the key, and answer "not sent".
        _forget(client, key, request_id)
        return 503, {"result": "unavailable"}

    with resolve.serving(inbox):
        return _send_and_file(
            client=client,
            key=key,
            request_id=request_id,
            phone=phone,
            bsuid=bsuid,
            build=build,
            body=body,
            kind=kind,
            agent_id=agent_id,
            agent_name=agent_name,
            reason=reason,
            detail=detail,
        )


def _linked(what: str, request_id: str) -> bool | None:
    """Whether a channel of this instance is linked to the CRM; None, said in the log, when it cannot be read."""
    try:
        linked = resolve.crm_linked()
    except resolve.ChannelUnavailable as error:
        logger.error("crm %s %s: cannot tell whether a channel is linked to the CRM (%s)", what, request_id, error)
        return None
    if linked:
        logger.warning("crm %s %s: refused, a channel is linked to the CRM and replies are in the workbench",
                       what, request_id)
    return linked


def _inbox_channel(what: str, request_id: str) -> resolve.ResolvedChannel | None:
    """The CRM inbox channel, or None, said in the log, when there is not exactly one.

    The CRM's requests name no channel: its replies and hand-backs use the one
    channel that hands over to the CRM inbox (CHAT-TASK-029).
    """
    try:
        channel = resolve.inbox_channel()
    except resolve.ChannelUnavailable as error:
        logger.error("crm %s %s: no CRM inbox channel to use (%s)", what, request_id, error)
        return None
    if channel is None:
        logger.error("crm %s %s: no active channel hands over to the CRM inbox", what, request_id)
    return channel


def _send_and_file(
    *,
    client,
    key: str,
    request_id: str,
    phone: str,
    bsuid: str | None,
    build,
    body: str,
    kind: dict,
    agent_id: str,
    agent_name: str,
    reason: str,
    detail: dict | None,
) -> tuple[int, dict]:
    """`_deliver` once the key is this request's, in a turn on the CRM inbox channel."""
    try:
        payload = build()
    except Exception:
        # Nothing has left this process. Free the key: a retry should send.
        logger.exception("crm send %s: could not build the message", request_id)
        _forget(client, key, request_id)
        return 500, {"result": "error"}

    try:
        response = whatsapp.send_raw(payload)
    except whatsapp.ChannelUnavailable:
        # Raised before any request, so nothing went out: free the key and
        # answer as for a store that is offline, which the CRM reads as "not sent".
        logger.exception("crm send %s: no channel to send on, so nothing was sent", request_id)
        _forget(client, key, request_id)
        return 503, {"result": "unavailable"}
    except whatsapp.WhatsAppSendError as failure:
        if failure.status_code is not None and 400 <= failure.status_code < 500:
            refused = _refusal(failure)
            logger.warning(
                "crm send %s: Meta refused the reply to %s (HTTP %s, code %s)",
                request_id, _tail(phone), failure.status_code, refused["error_code"],
            )
            _forget(client, key, request_id)
            return 502, refused
        logger.error(
            "crm send %s: Meta failed on its side (HTTP %s); not known whether %s got it",
            request_id, failure.status_code, _tail(phone),
        )
        return 504, {"result": "unknown"}
    except Exception as failure:
        # A timeout, a dropped connection, a refused one: the contract counts
        # all of them as "cannot prove Meta did not take it".
        logger.error(
            "crm send %s: no answer from Meta (%s); not known whether %s got it",
            request_id, type(failure).__name__, _tail(phone),
        )
        return 504, {"result": "unknown"}

    try:
        wa_message_id = response.json()["messages"][0]["id"]
        if not isinstance(wa_message_id, str) or not wa_message_id:
            raise ValueError(wa_message_id)
    except Exception:
        # Meta said yes and did not say to what. Most likely sent; not provably.
        logger.error("crm send %s: Meta accepted the reply but gave no message id", request_id)
        return 504, {"result": "unknown"}

    try:
        client.set(key, json.dumps({"wa_message_id": wa_message_id}), ex=SENT_SECONDS)
    except Exception:
        # It went out, so it is "sent" whatever happens here. The placeholder
        # expires in two minutes, after which a retry would send it again.
        logger.exception("crm send %s: sent as %s but could not record it", request_id, wa_message_id)

    logger.info("crm send %s: sent to %s as %s", request_id, _tail(phone), wa_message_id)

    # First, before anything that reads a record: the event is what fills in
    # the CRM's copy if this answer never reaches it. Its `visitor` is required
    # by the contract and unused by the CRM, so the request's own is enough.
    crm_events.enqueue(
        "agent_reply",
        crm_events.visitor(phone, bsuid, None),
        message={"wa_message_id": wa_message_id, "body": body, **kind},
        crm_message_id=request_id,
    )

    try:
        profile = _record_for(phone, bsuid)
    except Exception:
        logger.exception("crm send %s: sent, but could not read the visitor's record", request_id)
        return 200, {"result": "sent", "wa_message_id": wa_message_id, "handover": None}

    taken = _take_over(profile, reason, request_id)
    _file(profile, body, wa_message_id, request_id, agent_id, agent_name, detail or {})
    return 200, {"result": "sent", "wa_message_id": wa_message_id, "handover": taken}


def hand_back(
    *,
    request_id: str,
    phone: str | None,
    bsuid: str | None,
    agent_id: str,
    agent_name: str,
) -> tuple[int, dict]:
    """End this visitor's takeover for the CRM. Returns the status code and body.

    Both keys are tried and every record held under either is ended (contract
    section 13): a visitor filed under their BSUID before their number was known
    is two records, and the one under the number having no takeover says nothing
    about the other. One moment for all of them, so the answer carries the same
    `occurred_at` as each `handover_changed` it queues.

    "Held" is the conversation not being with the AI, lapsed or not
    (`handover.held`) -- the contract's own test, and it puts the CRM's stored
    state right either way. Nothing is sent to the visitor and nobody is filed:
    a visitor we do not know is simply not held. Naturally idempotent; a second
    call finds nothing held. A conversation that cannot be read is the offline
    store's answer too.

    In a turn on the CRM inbox channel, as a send is: nothing goes to the
    visitor, but the `handover_changed` events do. Without exactly one such
    channel nothing is handed back, and the answer is the offline store's.

    With a channel linked to the CRM nothing is read or ended: a 422.
    """
    linked = _linked("handback", request_id)
    if linked is None:
        return 503, {"result": "unavailable"}
    if linked:
        return 422, dict(MOVED_TO_WORKBENCH)
    inbox = _inbox_channel("handback", request_id)
    if inbox is None:
        return 503, {"result": "unavailable"}
    with resolve.serving(inbox):
        return _hand_back(
            request_id=request_id, phone=phone, bsuid=bsuid, agent_id=agent_id, agent_name=agent_name
        )


def _hand_back(
    *,
    request_id: str,
    phone: str | None,
    bsuid: str | None,
    agent_id: str,
    agent_name: str,
) -> tuple[int, dict]:
    """`hand_back`, in a turn on the CRM inbox channel."""
    on_file = [
        profile
        for profile in (user_store.get(identifier) for identifier in (phone, bsuid) if identifier)
        if profile is not None
    ]
    who = _tail(phone) if phone else bsuid
    # Read while Redis is being skipped, "nothing held" only means "nothing in
    # memory": answering not_active would be a definite "nobody holds them" the
    # CRM believes, and the bot would stay silent on someone still held. Say we
    # cannot tell instead -- the CRM shows the agent a failure to retry, the way
    # `send` answers without its key. Found by the cold review of task 42.1.
    if user_store.offline():
        logger.error("crm handback %s: the visitor store is offline, so not answering for %s", request_id, who)
        return 503, {"result": "unavailable"}
    # The same for a conversation that cannot be read: not knowing is not "not held".
    try:
        held = [profile for profile in on_file if handover.held(profile)]
    except ConversationUnavailable as error:
        logger.error("crm handback %s: cannot read the conversation of %s, so not answering (%s)", request_id, who, error)
        return 503, {"result": "unavailable"}
    if not held:
        logger.info(
            "crm handback %s: %s was not held; asked by %s (%s)", request_id, who, agent_name, agent_id
        )
        return 200, {"result": "not_active", "handover": None}

    at = _now()
    # A list, not a generator in `all()`: every held record is released even
    # if an earlier one was not written.
    released = [handover.release(profile, at) for profile in held]
    # One that was not written is still held. Not ended, as far as anybody
    # should be told -- and `handover` has not told the CRM either. A retry is
    # harmless.
    if any(state is None for state in released):
        logger.error("crm handback %s: the hand-back of %s was not written", request_id, who)
        return 503, {"result": "unavailable"}
    logger.info("crm handback %s: %s handed back to the bot by %s (%s)", request_id, who, agent_name, agent_id)
    # The state as the release committed it, not read again after the events went out.
    return 200, {
        "result": "ended",
        "handover": {**released[0], "occurred_at": crm_events.utc(at)},
    }


def set_owner(
    *, phone: str | None, bsuid: str | None, owner_ref: str | None, set_at: datetime, now: datetime
) -> tuple[int, dict]:
    """Write the owner the CRM says a visitor now has. Returns the status code and body.

    `owner_ref` and `set_at` arrive checked by `conversation_store.crm_owner`;
    `now` is the container's local time. A row written is `stored`; none --
    no conversation on a linked channel, a newer moment on every one, no
    channel linked -- is `ignored`, so the CRM stops retrying. A database that
    cannot be written is 503, which the CRM retries. The log names neither the
    visitor nor the owner.
    """
    try:
        written = conversation_store.set_crm_owner((phone, bsuid), owner_ref, set_at, now)
    except ConversationUnavailable as error:
        logger.error("crm owner: the owner the CRM sent was not written (%s)", error)
        return 503, {"result": "unavailable"}
    return 200, {"result": "stored" if written else "ignored"}


def _record_for(phone: str, bsuid: str | None):
    """The visitor's record: by number, then by BSUID, else a new one by number.

    Filed under one key only (the number where there is one), so a visitor who
    first wrote with their number hidden is under the BSUID -- and should stay
    one record rather than become two.
    """
    return (
        user_store.get(phone)
        or (user_store.get(bsuid) if bsuid else None)
        or user_store.get_or_create(phone)
    )


def _take_over(profile, reason: str, request_id: str) -> dict | None:
    """Start or renew the takeover; what changed, for the response. None if it failed.

    `hold`'s own answer, which is the value `handover_changed` was queued with,
    so the CRM gets one value from both (contract R3). None when the database
    did not take the change: `handover` did not queue an event for it, and the
    answer must not tell the CRM what the event does not -- one value from both,
    or none (round 3 of task 42.1's cold review). The contract's own word for
    this step failing is a null handover.
    """
    try:
        taken = handover.hold(profile, reason=reason)
    except Exception:
        logger.exception("crm send %s: sent, but the takeover did not change", request_id)
        return None
    if taken is None:
        logger.error("crm send %s: sent, but the takeover was not written; not reporting it", request_id)
    return taken


def _file(
    profile, text: str, wa_message_id: str, request_id: str, agent_id: str, agent_name: str, detail: dict
) -> None:
    """Put the reply in the history, the audit log and on the console.

    The same object the takeover was written on, never a fresh read: two copies
    of one record saved one after the other is how a takeover silently vanishes
    (see `handover.begin`).

    The history gets the text alone, as the assistant's -- that is what the
    model reads when the bot is back, and an agent's name in it would be
    something for the model to copy. Who wrote it goes on the audit log's tool
    row and on the console span, where a person reads it.
    """
    started = time.monotonic()
    try:
        profile.add_message("assistant", text)
        # Before the save, so a conversation id minted for a record that had
        # none is kept rather than filed once and forgotten.
        audit.begin_for(profile, audit.WHATSAPP)
        user_store.save(profile)
        # Still `crm.reply` for a template: the console labels a CRM agent's
        # line by that row's `agent_name` (task 44).
        who = {"agent_id": agent_id, "agent_name": agent_name, "request_id": request_id, **detail}
        audit.record_message("assistant", text, audit.CRM_AGENT)
        audit.record_tool_call(tool=CRM_REPLY_TOOL, tool_use_id=request_id, input=who, output=wa_message_id)
        events.emit(
            type=events.TOOL_START,
            tool=CRM_REPLY_TOOL,
            tool_use_id=request_id,
            input={"to": profile.key_id, "agent": agent_name, **detail},
            key_id=profile.key_id,
        )
        events.emit(
            type=events.TOOL_END,
            tool=CRM_REPLY_TOOL,
            tool_use_id=request_id,
            output=text,
            duration_ms=int((time.monotonic() - started) * 1000),
            status="ok",
            key_id=profile.key_id,
        )
    except Exception:
        logger.exception("crm send %s: sent, but could not file it in the history or the audit log", request_id)
    finally:
        audit.close()
