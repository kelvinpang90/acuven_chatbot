"""The CRM's notice that a visitor's owner changed, written to the conversations.

The inside of `POST /internal/crm/owner` (`routers/internal_crm.py` is the
door; CHAT-TASK-103, DESIGN_CRM_LINK 6.1 point 2 and section 7): written as
`conversation_store.set_crm_owner` writes the owner from an event's answer,
which also leaves out any channel not linked.

Moved here from `services/crm_send.py` as it was when the CRM's replies,
templates and hand-backs went to the workbench (CHAT-TASK-153).
"""
from __future__ import annotations

import logging
from datetime import datetime

from app.conversations import store as conversation_store
from app.conversations.store import ConversationUnavailable

logger = logging.getLogger(__name__)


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
