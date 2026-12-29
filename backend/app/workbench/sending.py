"""A colleague's reply or template: kept, sent to the customer, and what came of it kept (CHAT-TASK-081).

DESIGN_WORKBENCH.md 0.5 section 6.3's reply in two steps, D-18, D-28 to D-30,
the end of 7.4 (自己发出的消息) and W-13's part of it. Two public functions,
`reply_text` and `send_template`, each given who is sending (`views.Viewer`),
the conversation, the idempotency key, the text or the template's id and its
parameters, and the moment. No endpoint here.

In one synchronous call:

1. The conversation is read as the viewer sees it (`views.one`); not seen and
   not there are one and the same `CONVERSATION_NOT_FOUND`.
2. A text is sent as the colleague typed it, its surrounding whitespace taken
   off and nothing else: not the bot's markdown conversion (a `failed` reply is
   sent again by handing back the text kept, and converting it twice would
   spoil the monospace). Empty once trimmed is `TEXT_EMPTY`, longer than
   `whatsapp.MAX_TEXT_BODY_CHARS` is `TEXT_TOO_LONG`; both before anything is
   kept, and nothing is cut short.
3. `replies.record`, with app.workbench.outgoing's `prepare`. Refused, or
   sent before with the same key, is answered as it is and nothing is sent.
4. After it committed, no transaction open: the channel by its id
   (`resolve.channel_by_id`), the message built -- a text by
   `whatsapp.build_text_message` with its body put back as kept, a template by
   `whatsapp.build_template_message` with the parameters `prepare` gave -- to
   the conversation row's customer, and sent in a turn on the channel with
   `whatsapp.send_raw`, given the channel, which remembers the message id on a
   coexistence number. The channel and the message only after the key is
   looked up: a reply sent before is not to be called unsent because its
   channel cannot be had now.
5. `replies.report`, with `record`'s moment and assignment given back, and a
   moment read again after sending (`_now`), so the reply is not put before a
   message of the customer's that came while it was on its way.

What came of sending it, told by Meta's answer: Meta answering 4xx, no channel to send on (ChannelUnavailable, no channel found, one that
cannot be read) or a message that cannot be built is a refusal, kept as
`failed`; Meta answering 5xx, a timeout, a broken connection, a success with
no message id and anything else unexpected is no answer, kept as `unknown`;
only a message id is `sent`. Nothing is tried twice. A report that fails is
answered `unknown` whatever Meta said, and logged: the reply is still
`pending`, and the loop marks it `unknown` after 60 seconds (D-28), so the
page sees one story.

The audit log's conversation id and the bot are the customer record's
(user_store, read in the turn on the channel). With no record one is made,
under the conversation row's customer; with no conversation id one is minted, as
`audit.begin_for` mints it; either is saved before sending, so the record read
again afterwards carries the same id. Once Meta took it, the record is read
again and the text written to its history as the bot's and saved, so the AI
knows what the colleague said when it takes the conversation back -- a report
that failed too, since the customer has it. A message of the customer's saved
at the same moment can lose one of the two, as it can today; accepted, on
purpose. A record that cannot be read or written changes neither the sending
nor the answer: one line in the log, and a fresh audit id.

On a channel linked to the CRM (DESIGN_CRM_LINK.md L-10, 6.4 and section 14,
CHAT-TASK-099), as the channel's row was locked by `record` and by `report`
(their results' `linked`), the CRM is told through app.workbench.crm_copy, in
this order:

- A round `record` began (the row's top half changed): `handover_changed`
  after it committed and before Meta is asked, at `record`'s moment -- even
  when the message then does not go, since the round was begun.
- Meta took it and gave a message id: `workbench_reply` at once, before the
  report, at the report's moment, with Meta's id, the text kept (a template's
  filled in, as `chat_messages` has it), a template's name and language, and
  the replier's bound CRM user, read then (`crm_copy.user_ref`; none is
  null). Meta's delivery statuses come back fast, and the CRM drops one whose
  id it does not know yet. A report that then fails does not take it back:
  the customer has it, as the bot's history has it. Refused, no answer, no
  message id, or the same key sent before: nothing.
- The report renewed the round (the top half changed): `handover_changed`
  after the report, at its moment.

On a channel not linked nothing is pushed and nothing is read for it. A push
that fails is a line in the log and changes nothing of the sending or the
answer; no workbench username goes with any of them.

Not here: the conversation's message written again (`report` wrote it), a
tool row, director events, the takeover's state.

A database error reading the conversation or keeping the reply is raised as
`views.ViewsUnavailable` and `replies.ReplyUnavailable`, as they are; nothing
was sent then. The answer carries the conversation's summary as it is after
(`views.one`, read again after `record`, its refusals included, for the
endpoint to say who has it now; a text refused before anything was kept has
the one read first); one that cannot be read is None and a line in the log,
and changes nothing else. A log line names the conversation, the channel, the reply's id,
the error's type and Meta's status code; never the customer, the text, a
parameter, the key or Meta's own words, none of which is in a result's repr
either.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.services import audit, whatsapp
from app.services.user_store import user_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import crm_copy, outgoing, replies, views

logger = logging.getLogger(__name__)

# Why nothing was kept, besides `replies.REASONS` and `outgoing.REASONS`.
CONVERSATION_NOT_FOUND = replies.CONVERSATION_NOT_FOUND
TEXT_EMPTY = "text_empty"
TEXT_TOO_LONG = "text_too_long"

# What came of it.
SENT = replies.SENT
FAILED = replies.FAILED
UNKNOWN = replies.UNKNOWN
STATUSES = (SENT, FAILED, UNKNOWN)

# The bot's side of the customer's history.
HISTORY_ROLE = "assistant"


@dataclass(frozen=True)
class Delivery:
    """What sending a reply or a template came to.

    `refused`: None when it was kept, else why not, and nothing was sent.
    `status`: `sent`, `failed` or `unknown`. `sent_before`: the same key was
    sent before, and nothing was sent now. `outbound_id`: the reply's.
    `claimed`: keeping it claimed the conversation. `summary`: the
    conversation as it is after; None when not seen, or not read.
    """

    conversation_id: int
    refused: str | None = None
    status: str | None = None
    outbound_id: int | None = None
    claimed: bool = False
    sent_before: bool = False
    summary: views.Summary | None = None

    @property
    def done(self) -> bool:
        return self.refused is None


@dataclass(frozen=True)
class _Sending:
    """What `record` hands back to send: the text kept, and a template's name, language and parameters."""

    body: str = field(repr=False)
    send: Any = field(default=None, repr=False)


def _now() -> datetime:
    """The moment, as the conversation table keeps one: the container's local time, no timezone."""
    return datetime.now()


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _id(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int")
    return value


def _key(key: object) -> str:
    if not isinstance(key, str) or not 1 <= len(key) <= replies.KEY_CHARS:
        raise ValueError(f"the idempotency key must be text of 1 to {replies.KEY_CHARS} characters")
    return key


# -- the two ---------------------------------------------------------------------------------------


def reply_text(
    viewer: views.Viewer, conversation_id: int, *, idempotency_key: str, text: str, now: datetime
) -> Delivery:
    """Send the colleague's `text`, trimmed and otherwise as typed, while the 24-hour window is open."""
    if not isinstance(text, str):
        raise ValueError("the reply's text must be text")
    body = text.strip()
    if not body:
        early, prepare = TEXT_EMPTY, None
    elif len(body) > whatsapp.MAX_TEXT_BODY_CHARS:
        early, prepare = TEXT_TOO_LONG, None
    else:
        early, prepare = None, outgoing.text(body, now=_moment(now))
    return _deliver(viewer, conversation_id, idempotency_key, now, early=early, prepare=prepare, build=_text_message)


def send_template(
    viewer: views.Viewer,
    conversation_id: int,
    *,
    idempotency_key: str,
    template_id: int,
    params: Sequence[str],
    now: datetime,
) -> Delivery:
    """Send the channel's `agent_reply` template `template_id` filled with `params`, the window open or not."""
    prepare = outgoing.template(template_id, params)
    return _deliver(viewer, conversation_id, idempotency_key, now, early=None, prepare=prepare, build=_template_message)


def _text_message(to: str, sending: _Sending) -> dict:
    """The text message, its body the text as kept: not converted, as `build_text_message` would."""
    message = whatsapp.build_text_message(to, sending.body)
    message["text"]["body"] = sending.body
    return message


def _template_message(to: str, sending: _Sending) -> dict:
    template = sending.send
    if not isinstance(template, outgoing.TemplateSend):
        raise ValueError("no template to send")
    return whatsapp.build_template_message(to, template.name, template.language, template.params)


def _handing_back(prepare: replies.Prepare) -> replies.Prepare:
    """`prepare`, with the text it keeps handed back beside what sending takes."""

    def prepared(connection, conversation: Mapping[str, Any]) -> replies.Prepared | str:
        answer = prepare(connection, conversation)
        if isinstance(answer, replies.Prepared):
            return replies.Prepared(answer.body, _Sending(answer.body, answer.send))
        return answer

    return prepared


def _engine():
    try:
        return tenancy_db.runtime_engine()
    except tenancy_db.InstanceError:
        raise replies.ReplyUnavailable("cannot record the reply (InstanceError, MySQL error None)") from None


def _deliver(
    viewer: views.Viewer,
    conversation_id: int,
    idempotency_key: str,
    now: datetime,
    *,
    early: str | None,
    prepare: replies.Prepare | None,
    build: Callable[[str, _Sending], dict],
) -> Delivery:
    viewer = views.check_viewer(viewer)
    _id(conversation_id, "the conversation")
    key = _key(idempotency_key)
    now = _moment(now)

    seen = views.one(viewer, conversation_id, now=now)
    if seen is None:
        return Delivery(conversation_id, refused=CONVERSATION_NOT_FOUND)
    if early is not None:
        # Nothing done since it was read.
        return Delivery(conversation_id, refused=early, summary=seen)

    engine = _engine()
    recorded = replies.record(
        engine,
        tenant_id=viewer.tenant_id,
        conversation_id=conversation_id,
        account_id=viewer.account_id,
        idempotency_key=key,
        prepare=_handing_back(prepare),
        now=now,
    )
    if not recorded.done:
        return Delivery(conversation_id, refused=recorded.refused, summary=_summary(viewer, conversation_id, now))
    if not recorded.to_send:
        return Delivery(
            conversation_id,
            status=SENT,
            outbound_id=recorded.outbound_id,
            sent_before=True,
            summary=_summary(viewer, conversation_id, now),
        )

    status, reported_at = _send(engine, viewer, recorded, build, now)
    return Delivery(
        conversation_id,
        status=status,
        outbound_id=recorded.outbound_id,
        claimed=recorded.claimed,
        summary=_summary(viewer, conversation_id, reported_at),
    )


def _summary(viewer: views.Viewer, conversation_id: int, now: datetime) -> views.Summary | None:
    """The conversation as it is now; None, and a line in the log, when it cannot be read."""
    try:
        return views.one(viewer, conversation_id, now=now)
    except Exception as error:  # the answer is settled; only who has it now is missing
        logger.warning(
            "the summary of conversation %s cannot be read after a reply (%s)", conversation_id, type(error).__name__
        )
        return None


# -- sending ---------------------------------------------------------------------------------------


def _send(
    engine,
    viewer: views.Viewer,
    recorded: replies.Recorded,
    build: Callable[[str, _Sending], dict],
    recorded_at: datetime,
) -> tuple[str, datetime]:
    """Send what `record` kept at `recorded_at`, then report it; the reply's status as reported, and the report's moment."""
    conversation_id, outbound_id = recorded.conversation_id, recorded.outbound_id
    row = recorded.after
    channel_id, customer_ref = row["channel_id"], row["customer_ref"]
    sending: _Sending = recorded.send
    where = (outbound_id, conversation_id, channel_id)

    outcome = None
    channel = payload = None
    try:
        channel = resolve.channel_by_id(channel_id)
    except Exception as error:
        logger.warning(
            "reply %s of conversation %s: channel %s cannot be read (%s); not sent", *where, type(error).__name__
        )
        outcome = replies.REJECTED
    else:
        if channel is None:
            logger.warning("reply %s of conversation %s: no channel %s to send on; not sent", *where)
            outcome = replies.REJECTED
        else:
            try:
                payload = build(customer_ref, sending)
            except Exception as error:
                logger.error(
                    "reply %s of conversation %s on channel %s: the message cannot be built (%s); not sent",
                    *where,
                    type(error).__name__,
                )
                outcome = replies.REJECTED

    if recorded.linked:
        # A round the reply began: before Meta is asked, so before the reply's own event; sent or not, it was begun.
        crm_copy.handover_changed(channel, recorded.before, recorded.after, at=recorded_at)

    audit_id = bot_id = message_id = None
    if outcome is None:
        with resolve.serving(channel):
            audit_id, bot_id = _audit_ids(where, customer_ref)
            outcome, message_id = _to_meta(where, payload, channel)
    if audit_id is None:
        audit_id, bot_id = audit.new_conversation_id(), ""

    reported_at = _moment(_now())
    if outcome == replies.SENT and recorded.linked:
        # Before the report: Meta's statuses come back fast, and the CRM drops one whose id it does not know.
        _copy_reply(engine, viewer, channel, customer_ref, sending, message_id, reported_at)
    reported = None
    try:
        reported = replies.report(
            engine,
            tenant_id=viewer.tenant_id,
            outbound_id=outbound_id,
            created_at=recorded.created_at,
            assignee_id=recorded.assignee_id,
            assigned_at=recorded.assigned_at,
            outcome=outcome,
            now=reported_at,
            audit_conversation_id=audit_id,
            bot_id=bot_id,
        )
    except Exception as error:
        logger.error(
            "reply %s of conversation %s on channel %s: what came of sending it (%s) cannot be kept (%s);"
            " answered unknown",
            *where,
            outcome,
            type(error).__name__,
        )
        status = UNKNOWN
    else:
        status = reported.status if reported.done and reported.status in STATUSES else UNKNOWN
        if status != reported.status:
            logger.warning(
                "reply %s of conversation %s on channel %s: the report came to %s; answered unknown",
                *where,
                reported.refused or reported.status,
            )

    if reported is not None and reported.linked:
        # The round the reply renewed: after the report, so after the reply's own event.
        crm_copy.handover_changed(channel, reported.before, reported.after, at=reported_at)

    if outcome == replies.SENT:
        with resolve.serving(channel):
            _remember(where, customer_ref, sending.body)
    return status, reported_at


def _to_meta(where: tuple, payload: dict, channel: resolve.ResolvedChannel) -> tuple[str, str | None]:
    """Send once: `SENT` and Meta's message id, `REJECTED` when it surely did not go, else `NO_ANSWER`; no id but `SENT`'s."""
    try:
        response = whatsapp.send_raw(payload, channel=channel)
    except whatsapp.ChannelUnavailable:
        logger.warning("reply %s of conversation %s: no channel %s to send on; not sent", *where)
        return replies.REJECTED, None
    except whatsapp.WhatsAppSendError as failure:
        code = failure.status_code
        if code is not None and 400 <= code < 500:
            logger.warning("reply %s of conversation %s on channel %s: Meta refused it (HTTP %s)", *where, code)
            return replies.REJECTED, None
        logger.error(
            "reply %s of conversation %s on channel %s: Meta failed on its side (HTTP %s); not known whether sent",
            *where,
            code,
        )
        return replies.NO_ANSWER, None
    except Exception as error:
        logger.error(
            "reply %s of conversation %s on channel %s: no answer from Meta (%s); not known whether sent",
            *where,
            type(error).__name__,
        )
        return replies.NO_ANSWER, None
    try:
        message_id = response.json()["messages"][0]["id"]
        if not isinstance(message_id, str) or not message_id:
            raise ValueError("no message id")
    except Exception:
        logger.error(
            "reply %s of conversation %s on channel %s: Meta took it but gave no message id; not known whether sent",
            *where,
        )
        return replies.NO_ANSWER, None
    return replies.SENT, message_id


def _copy_reply(
    engine,
    viewer: views.Viewer,
    channel: resolve.ResolvedChannel,
    customer_ref: str,
    sending: _Sending,
    message_id: str,
    at: datetime,
) -> None:
    """The reply Meta took, pushed to the CRM the channel is linked to, with the replier's CRM user read now."""
    template = sending.send if isinstance(sending.send, outgoing.TemplateSend) else None
    crm_copy.workbench_reply(
        channel,
        customer_ref,
        at=at,
        wa_message_id=message_id,
        body=sending.body,
        template=None if template is None else (template.name, template.language),
        crm_user_ref=crm_copy.user_ref(engine, tenant_id=viewer.tenant_id, account_id=viewer.account_id),
    )


# -- the customer's record -------------------------------------------------------------------------


def _audit_ids(where: tuple, customer_ref: str) -> tuple[str, str]:
    """The audit log's conversation id and bot off the customer's record, made or filled in and saved first.

    In a turn on the channel. One that cannot be read or saved: a fresh id and no bot.
    """
    try:
        profile = user_store.get(customer_ref)
        changed = profile is None
        if profile is None:
            profile = user_store.get_or_create(customer_ref)
        if not profile.conversation_id:
            profile.conversation_id = audit.new_conversation_id()
            changed = True
        if changed:
            user_store.save(profile)
        audit_id, bot_id = profile.conversation_id, profile.bot_id or ""
    except Exception as error:
        logger.warning(
            "reply %s of conversation %s on channel %s: the customer's record cannot be had (%s); a fresh audit id",
            *where,
            type(error).__name__,
        )
        return audit.new_conversation_id(), ""
    if (
        not isinstance(audit_id, str)
        or len(audit_id) > replies.AUDIT_CONVERSATION_CHARS
        or not isinstance(bot_id, str)
        or len(bot_id) > replies.BOT_ID_CHARS
    ):
        logger.warning(
            "reply %s of conversation %s on channel %s: the customer's record has an audit id or bot that does not fit;"
            " a fresh audit id",
            *where,
        )
        return audit.new_conversation_id(), ""
    return audit_id, bot_id


def _remember(where: tuple, customer_ref: str, body: str) -> None:
    """The text in the customer's history as the bot's, the record read again first. In a turn on the channel."""
    try:
        profile = user_store.get(customer_ref)
        if profile is None:
            logger.warning(
                "reply %s of conversation %s on channel %s: sent, but the customer's record is gone; not in its history",
                *where,
            )
            return
        profile.add_message(HISTORY_ROLE, body)
        user_store.save(profile)
    except Exception as error:
        logger.warning(
            "reply %s of conversation %s on channel %s: sent, but not in the customer's history (%s)",
            *where,
            type(error).__name__,
        )
