"""The workbench's replies and takeovers, pushed to the CRM a channel is linked to (CHAT-TASK-099).

DESIGN_CRM_LINK.md 0.3 L-10, section 6.4's new events and section 14's places
for their keys. app.workbench.sending and app.workbench.actions call here once
they know, from the channel's row as their transaction locked it, that the
conversation's channel is linked; a channel that is not is never asked about,
and nothing is read for it.

Each event is CHAT-TASK-098's `crm_events.enqueue`, in a turn on the
conversation's channel (`resolve.serving`): the scope, the conversation's
`conversation_ref` and its `crm_pushed` mark are its. The visitor is the
customer's record's (user_store, the number and the BSUID, whichever it has);
with no record, or one that cannot be read, the conversation's `customer_ref`.
A channel handed over as an id is found with `resolve.channel_by_id`; one that
cannot be had, now that the work is committed, is not pushed and is a line of
warning.

- `workbench_reply`: `message` with `wa_message_id` and `body`, `template` with
  `name` and `language` for a template only, and `crm_user_ref`, the replier's
  bound CRM user or None, all at the top level but the message's two. No
  workbench username, no account id.
- `handover_changed`: `handover` with `active` and `expires_at`, the keys
  app.services.handover pushes, from the row as committed: a round going on at
  the moment given is active with its expiry, anything else is not, and has
  none. Pushed only when the row's top half changed.

Nothing here raises: a push that fails is one line of log naming the event's
type, the channel and the error's type, never the customer or what was said.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from app.conversations import rules as handover_rules
from app.services import crm_events
from app.services.user_store import user_store
from app.tenancy import resolve

logger = logging.getLogger(__name__)

WORKBENCH_REPLY = "workbench_reply"
HANDOVER_CHANGED = "handover_changed"

# The top half of a `customer_conversation` row: its handover, as conversations/rules.py has it.
TOP_HALF = ("state", "via", "since", "last_human_at", "expires_at", "hold", "round_no")

_CRM_USER_REF = sa.text("SELECT crm_user_ref FROM workbench_account WHERE id = :id AND tenant_id = :tenant_id")


def changed(before: Mapping[str, Any] | None, after: Mapping[str, Any] | None) -> bool:
    """Whether the row's top half is not what it was; False when either row is missing."""
    if before is None or after is None:
        return False
    return any(before[column] != after[column] for column in TOP_HALF)


def handover_state(row: Mapping[str, Any], at: datetime) -> dict:
    """The row as the CRM is told it at `at`: a round going on, with its expiry, or none."""
    expires_at = row["expires_at"]
    if row["state"] != handover_rules.AI and expires_at is not None and expires_at > at:
        return {"active": True, "expires_at": crm_events.utc(expires_at.timestamp())}
    return {"active": False, "expires_at": None}


def user_ref(engine: Engine, *, tenant_id: int, account_id: int) -> str | None:
    """The CRM user the account is bound to, read now; None when it is bound to none or cannot be read."""
    try:
        with engine.connect() as connection:
            ref = connection.execute(_CRM_USER_REF, {"id": account_id, "tenant_id": tenant_id}).scalar()
    except Exception as error:
        logger.warning(
            "crm copy: the CRM user of account %s cannot be read (%s); pushed as none", account_id, type(error).__name__
        )
        return None
    return ref if isinstance(ref, str) and ref else None


def workbench_reply(
    channel: resolve.ResolvedChannel | int | None,
    customer_ref: str,
    *,
    at: datetime,
    wa_message_id: str,
    body: str,
    template: tuple[str, str] | None,
    crm_user_ref: str | None,
) -> None:
    """Push a reply Meta took: its id and text, a template's name and language, the replier's CRM user."""
    fields: dict[str, Any] = {"message": {"wa_message_id": wa_message_id, "body": body}}
    if template is not None:
        name, language = template
        fields["template"] = {"name": name, "language": language}
    fields["crm_user_ref"] = crm_user_ref
    push(channel, customer_ref, WORKBENCH_REPLY, at=at, **fields)


def handover_changed(
    channel: resolve.ResolvedChannel | int | None,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    *,
    at: datetime,
) -> None:
    """Push the row's takeover as committed, at `at`, when its top half changed; nothing when it did not. Never raises."""
    try:
        if not changed(before, after):
            return
        customer_ref, handover = after["customer_ref"], handover_state(after, at)
    except Exception as error:
        logger.warning(
            "crm copy: a %s event is not pushed, the conversation's row will not read (%s)",
            HANDOVER_CHANGED,
            type(error).__name__,
        )
        return
    push(channel, customer_ref, HANDOVER_CHANGED, at=at, handover=handover)


def push(
    channel: resolve.ResolvedChannel | int | None, customer_ref: str, event_type: str, *, at: datetime, **fields
) -> None:
    """Queue one event about the conversation of `customer_ref`, in a turn on its channel. Never raises."""
    channel_id = channel.id if isinstance(channel, resolve.ResolvedChannel) else channel
    try:
        found = _channel(channel, event_type)
        if found is None:
            return
        with resolve.serving(found):
            crm_events.enqueue(
                event_type, _visitor(customer_ref), occurred_at=at.timestamp(), key_id=customer_ref, **fields
            )
    except Exception as error:  # the reply or the operation stands; the CRM's copy is not worth more
        logger.warning(
            "crm copy: a %s event on channel %s was not queued (%s)", event_type, channel_id, type(error).__name__
        )


def _channel(channel: resolve.ResolvedChannel | int | None, event_type: str) -> resolve.ResolvedChannel | None:
    """The channel to push in a turn on; None, and a line of warning, when it cannot be had."""
    if isinstance(channel, resolve.ResolvedChannel):
        return channel
    found = None
    if channel is not None:
        try:
            found = resolve.channel_by_id(channel)
        except Exception as error:
            logger.warning(
                "crm copy: a %s event is not pushed, channel %s cannot be read (%s)",
                event_type,
                channel,
                type(error).__name__,
            )
            return None
    if found is None:
        logger.warning("crm copy: a %s event is not pushed, there is no channel %s to push in", event_type, channel)
    return found


def _visitor(customer_ref: str) -> dict:
    """The visitor off the customer's record, number and BSUID; the conversation's reference without one."""
    try:
        profile = user_store.get(customer_ref)
    except Exception:  # the reference names the customer as well, if less fully
        profile = None
    if profile is not None and (profile.phone or profile.user_id):
        return crm_events.visitor_for(profile)
    return crm_events.visitor(customer_ref, None, None)
