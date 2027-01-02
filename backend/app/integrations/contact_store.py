"""A card's contact details kept encrypted in `action_contact`: written, read, deleted (CHAT-TASK-235).

DESIGN_CONTACT_FORM.md 7 and 12.8. Every function runs on the caller's
Connection, in the caller's transaction, and neither commits nor rolls back;
every moment is the caller's. The caller has locked the card before it writes,
so two writes of one invocation at once are not guarded against here. Nothing
calls this yet.

- `write_contact`: one row per `invocation_id`. Written again before it is
  sent, the same row takes the new details, a new random version and the new
  moment; once sent, refused with ValueError and left as it is. Details the
  vault cannot seal raise `CannotSeal`, this module's own: the caller rolls
  back and takes it as no answer from the other side.
- `read_contact`: found, missing, or unreadable. A key unset, malformed or
  another, a ciphertext altered, text `contacts.loads` does not take: all
  unreadable, as the vault cannot tell a wrong key from a spoilt row.
- `delete_contact`, `record_sent`, `record_ref`: the moment it was sent and the
  business system's `ref` are kept the first time only; with no row, nothing
  is done and the answer is that there is none.

Only this module opens `contact_enc`. No log line, message or repr carries the
details, the version or the member's `subject`: the log says the invocation id
and the outcome, and an error from the database hides its parameters.
"""
from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.integrations import contacts
from app.integrations import service as integrations
from app.integrations.answers import valid_ref
from app.tenancy import vault
from app.tenancy.models import ActionContact

logger = logging.getLogger(__name__)

CONTACT = ActionContact.__table__
SEALED = CONTACT.c.contact_enc

# What `read_contact` found.
FOUND = "found"
MISSING = "missing"
UNREADABLE = "unreadable"

VERSION_BYTES = 16


class CannotSeal(Exception):
    """The details could not be encrypted; the message says only which invocation, never why in detail."""


@dataclass(frozen=True)
class Reading:
    """What `read_contact` found. `contact` and `version` only when FOUND; `ref` and the moments whenever the row is there.

    The repr shows the outcome and the moments alone.
    """

    outcome: str
    contact: contacts.Contact | None = field(default=None, repr=False)
    version: str | None = field(default=None, repr=False)
    ref: str | None = field(default=None, repr=False)
    created_at: datetime | None = None
    sent_at: datetime | None = None

    @property
    def found(self) -> bool:
        return self.outcome == FOUND


def _execute(connection: Connection, statement) -> sa.CursorResult:
    try:
        return connection.execute(statement)
    except sa.exc.StatementError as error:
        # Its message would print the parameters: the ciphertext, the version, the subject.
        error.hide_parameters = True
        raise


def _locked(connection: Connection, invocation_id: str) -> sa.Row | None:
    return _execute(
        connection,
        sa.select(CONTACT).where(CONTACT.c.invocation_id == invocation_id).with_for_update(),
    ).first()


def _seal(contact: contacts.Contact, invocation_id: str) -> bytes:
    try:
        return vault.encrypt(contacts.dumps(contact), table=CONTACT.name, column=SEALED.name)
    except vault.VaultError as error:
        raise CannotSeal(
            f"the contact of the invocation {invocation_id} cannot be encrypted ({type(error).__name__})"
        ) from None


def write_contact(
    connection: Connection,
    *,
    tenant_id: int,
    integration_id: int,
    channel_id: int,
    conversation_id: str,
    subject: str | None,
    capability: str,
    invocation_id: str,
    contact: contacts.Contact,
    now: datetime,
) -> str:
    """The details kept for the invocation, over any unsent ones it had; the new version.

    Raises ValueError, writing nothing, when the invocation's details were sent
    already, and `CannotSeal` when they cannot be encrypted.
    """
    if not isinstance(contact, contacts.Contact):
        raise TypeError("the contact is a contacts.Contact")
    row = _locked(connection, invocation_id)
    if row is not None and row.sent_at is not None:
        raise ValueError(f"the contact of the invocation {invocation_id} was sent already; it is not written again")
    version = secrets.token_hex(VERSION_BYTES)
    values = {
        "tenant_id": tenant_id,
        "integration_id": integration_id,
        "channel_id": channel_id,
        "conversation_id": conversation_id,
        "subject": subject,
        "capability": capability,
        "version": version,
        "contact_enc": _seal(contact, invocation_id),
        "created_at": integrations._sql(now),
    }
    if row is None:
        _execute(connection, CONTACT.insert().values(invocation_id=invocation_id, **values))
    else:
        _execute(connection, CONTACT.update().where(CONTACT.c.id == row.id).values(**values))
    logger.info("contact of the invocation %s: %s", invocation_id, "written" if row is None else "replaced")
    return version


def read_contact(connection: Connection, invocation_id: str, *, lock: bool = False) -> Reading:
    """The invocation's details: FOUND, MISSING or UNREADABLE. With `lock`, the row is read FOR UPDATE."""
    query = sa.select(CONTACT).where(CONTACT.c.invocation_id == invocation_id)
    row = _execute(connection, query.with_for_update() if lock else query).first()
    if row is None:
        logger.debug("contact of the invocation %s: %s", invocation_id, MISSING)
        return Reading(MISSING)
    kept = {"ref": row.ref, "created_at": row.created_at, "sent_at": row.sent_at}
    try:
        opened = vault.decrypt(bytes(row.contact_enc), table=CONTACT.name, column=SEALED.name)
        contact = contacts.loads(opened.plaintext)
    except (vault.VaultError, contacts.Unreadable):
        logger.warning("contact of the invocation %s: %s", invocation_id, UNREADABLE)
        return Reading(UNREADABLE, **kept)
    logger.debug("contact of the invocation %s: %s", invocation_id, FOUND)
    return Reading(FOUND, contact=contact, version=row.version, **kept)


def delete_contact(connection: Connection, invocation_id: str) -> bool:
    """The invocation's details deleted, readable or not; whether there were any."""
    deleted = _execute(connection, CONTACT.delete().where(CONTACT.c.invocation_id == invocation_id)).rowcount > 0
    logger.info("contact of the invocation %s: %s", invocation_id, "deleted" if deleted else MISSING)
    return deleted


def record_sent(connection: Connection, invocation_id: str, now: datetime) -> bool:
    """The moment the details were sent, kept the first time only; whether there are details."""
    row = _locked(connection, invocation_id)
    if row is None:
        logger.info("contact of the invocation %s: %s, no sending recorded", invocation_id, MISSING)
        return False
    if row.sent_at is None:
        _execute(connection, CONTACT.update().where(CONTACT.c.id == row.id).values(sent_at=integrations._sql(now)))
        logger.info("contact of the invocation %s: sent", invocation_id)
    return True


def record_ref(connection: Connection, invocation_id: str, ref: str) -> bool:
    """The business system's `ref`, kept the first time only; whether there are details.

    A `ref` not written as SUPPORT_CONTRACT_V1.md 12.4 says is ValueError: the
    caller takes it with `contacts.answer_ref`.
    """
    if not valid_ref(ref):
        raise ValueError("a ref is 1 to 100 letters, digits and ._:-")
    row = _locked(connection, invocation_id)
    if row is None:
        logger.info("contact of the invocation %s: %s, no ref recorded", invocation_id, MISSING)
        return False
    if row.ref is None:
        _execute(connection, CONTACT.update().where(CONTACT.c.id == row.id).values(ref=ref))
        logger.info("contact of the invocation %s: ref recorded", invocation_id)
    return True
