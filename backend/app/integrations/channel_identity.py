"""A web chat channel's identity token keys: generating and revoking them, and reading them now.

CHAT-TASK-188. DESIGN_INTEGRATION.md 3.2 (I-6, I-7) and 15.9. A website that
knows its members signs a token for one with the channel's key (section 5.1);
checking a token is app.services.webchat_identity's (CHAT-TASK-192). The
operator commands are CHAT-TASK-189's. Nothing but the tests calls this yet.

The keys move as the inbound keys of app.integrations.service do, without
versions: the channel's `identity_key_enc` is the current one and
`identity_key_previous_enc` the previous one, still taken while the website
moves to the current one (I-7).

- Generating: with none, the new one is current; with a current one, the new
  one is current and the old one previous; with both, refused.
- Revoking: the previous one any time; the current one, its previous one, if
  there is one, current again, or else both columns empty and the channel
  knows no members from then on. One that is not there is refused.

Only a web chat channel has these keys, found by its `site_key`; a WhatsApp
channel is not found. A ciphertext is bound to its column (app.tenancy.vault),
so a key moving between the two is opened and sealed again for the other.

As app.tenancy.service, whose refusals these are: a write runs on the
caller's Connection, in the caller's transaction, neither commits nor rolls
back, and locks the tenant's row, then the channel's. A key is
`secrets.token_urlsafe(32)`. Its plaintext is in the result of generating it
and nowhere else: config_change says only that a column changed, and no log
line, message or repr carries a plaintext or a ciphertext. A key the vault
cannot open is `KeyUnreadable`, this module's own, never taken for no key.
Rotating the vault's own key, and checking the credentials, take both
columns as they take every `_enc` column.

`has_identity_key` says only whether a current key is stored, opening none:
what the web chat's query (15.15) and window (15.18) need to know.
"""
from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.services.clock import sql_timestamp
from app.tenancy import service, vault

logger = logging.getLogger(__name__)

CHANNEL = service.CHANNEL
TENANT = service.TENANT
CURRENT_KEY = CHANNEL.c.identity_key_enc
PREVIOUS_KEY = CHANNEL.c.identity_key_previous_enc

# Which key is revoked.
CURRENT = "current"
PREVIOUS = "previous"
WHICH = (CURRENT, PREVIOUS)


class KeyUnreadable(Exception):
    """A key is there and the vault cannot open it; the message names the channel and the key, never a value."""


@dataclass(frozen=True)
class GeneratedIdentityKey:
    """A key just generated, current now, and its plaintext, shown once; the repr leaves the plaintext out.

    `previous` is whether the key current until now is still taken, as the previous one.
    """

    channel_id: int
    site_key: str
    previous: bool
    secret: str = field(repr=False)


@dataclass(frozen=True)
class IdentityKeys:
    """A web chat channel's identity token keys, the current one first; none: it knows no members.

    The repr leaves the keys out.
    """

    channel_id: int
    keys: tuple[str, ...] = field(repr=False)

    @property
    def knows_members(self) -> bool:
        return bool(self.keys)


def check_which(which: object) -> str:
    return service.check_choice(which, WHICH, "identity key to revoke")


def _seal(plaintext: str, column: sa.Column) -> bytes:
    return vault.encrypt(plaintext, table=column.table.name, column=column.name)


def _open(sealed: bytes, column: sa.Column, whose: str) -> str:
    try:
        return vault.decrypt(bytes(sealed), table=column.table.name, column=column.name).plaintext
    except vault.VaultError as error:
        which = CURRENT if column is CURRENT_KEY else PREVIOUS
        raise KeyUnreadable(
            f"the {which} identity key of {whose} cannot be opened ({type(error).__name__}): check the configured keys"
        ) from None


def _whose(site_key: str) -> str:
    return f"the web chat channel with the site_key {site_key!r}"


def _write(connection: Connection, actor: str, row: sa.Row, operation: str, values: dict[str, Any]) -> str:
    """The channel's key columns set to `values` and recorded as changed, never with a value; the moment."""
    at = sql_timestamp()
    try:
        connection.execute(CHANNEL.update().where(CHANNEL.c.id == row.id).values(**values, updated_at=at))
    except sa.exc.StatementError as error:
        # Its message would print the parameters, the ciphertexts among them.
        error.hide_parameters = True
        raise
    service._record(
        connection,
        actor=actor,
        action=f"{CHANNEL.name}.{operation}",
        target_type=CHANNEL.name,
        target_id=row.id,
        tenant_id=row.tenant_id,
        changes={column: service.CHANGED for column in values},
        at=at,
    )
    return at


def generate_identity_key(connection: Connection, *, actor: str, site_key: str) -> GeneratedIdentityKey:
    """A new identity key for the web chat channel, current at once, its plaintext returned once (I-6, I-7).

    The current one, if there is one, becomes the previous one; refused while
    there is a previous one still.
    """
    actor = service.check_actor(actor)
    site_key = service.check_site_key(site_key)
    _tenant, row = service._lock_web_channel(connection, site_key)
    whose = _whose(site_key)
    if row.identity_key_previous_enc is not None:
        raise service.Refused(
            f"{whose} has a previous identity key still: revoke it once the website signs its tokens with the "
            "current one, before generating another"
        )
    plaintext = secrets.token_urlsafe(32)
    values = {CURRENT_KEY.name: _seal(plaintext, CURRENT_KEY)}
    previous = row.identity_key_enc is not None
    if previous:
        values[PREVIOUS_KEY.name] = _seal(_open(row.identity_key_enc, CURRENT_KEY, whose), PREVIOUS_KEY)
    _write(connection, actor, row, "generate_identity_key", values)
    logger.info(
        "web chat channel %s: a new identity key is current%s",
        site_key,
        ", the one before it previous" if previous else "",
    )
    return GeneratedIdentityKey(row.id, site_key, previous, plaintext)


def revoke_identity_key(connection: Connection, *, actor: str, site_key: str, which: str) -> service.Outcome:
    """The web chat channel's current or previous identity key revoked; refused when it has none such.

    Revoking the current one makes the previous one, if there is one, current
    again; without one, the channel knows no members from then on.
    """
    actor = service.check_actor(actor)
    site_key = service.check_site_key(site_key)
    which = check_which(which)
    _tenant, row = service._lock_web_channel(connection, site_key)
    whose = _whose(site_key)
    values: dict[str, Any]
    if which == PREVIOUS:
        if row.identity_key_previous_enc is None:
            raise service.Refused(f"{whose} has no previous identity key to revoke")
        values = {PREVIOUS_KEY.name: None}
        said = "its previous identity key is revoked"
    elif row.identity_key_enc is None:
        raise service.Refused(f"{whose} has no identity key to revoke: it knows no members")
    elif row.identity_key_previous_enc is not None:
        moved = _open(row.identity_key_previous_enc, PREVIOUS_KEY, whose)
        values = {CURRENT_KEY.name: _seal(moved, CURRENT_KEY), PREVIOUS_KEY.name: None}
        said = "its current identity key is revoked, the previous one current again"
    else:
        values = {CURRENT_KEY.name: None}
        said = "its identity key is revoked, and it knows no members"
    _write(connection, actor, row, "revoke_identity_key", values)
    logger.info("web chat channel %s: %s", site_key, said)
    return service.Outcome(row.id, True)


def has_identity_key(connection: Connection, channel_id: int) -> bool:
    """Whether the web chat channel has an identity key stored now, nothing opened; not found for any other channel.

    Only whether one is there (DESIGN_INTEGRATION.md 15.15, 15.18): a key the
    vault cannot open is a key all the same.
    """
    found = connection.execute(
        sa.select(CURRENT_KEY.is_not(None).label("stored")).where(
            CHANNEL.c.id == channel_id, CHANNEL.c.kind == service.WEBCHAT
        )
    ).first()
    if found is None:
        raise service.NotFound(f"no web chat channel has the id {channel_id!r}")
    return bool(found.stored)


def identity_keys(connection: Connection, channel_id: int, *, lock: bool = False) -> IdentityKeys:
    """The web chat channel's identity keys, read now, the current one first; not found for any other channel.

    With `lock`, the tenant and the channel are read under shared locks, in that order.
    """
    found = (CHANNEL.c.id == channel_id, CHANNEL.c.kind == service.WEBCHAT)
    # A plain read first, as app.tenancy.service's: a channel's tenant never changes.
    tenant_id = connection.execute(sa.select(CHANNEL.c.tenant_id).where(*found)).scalar()
    if tenant_id is None:
        raise service.NotFound(f"no web chat channel has the id {channel_id!r}")
    query = sa.select(CHANNEL.c.site_key, CURRENT_KEY, PREVIOUS_KEY).where(*found)
    if lock:
        connection.execute(sa.select(TENANT.c.id).where(TENANT.c.id == tenant_id).with_for_update(read=True)).one()
        query = query.with_for_update(read=True)
    row = connection.execute(query).one()
    whose = _whose(row.site_key)
    keys = tuple(
        _open(sealed, column, whose)
        for column, sealed in ((CURRENT_KEY, row.identity_key_enc), (PREVIOUS_KEY, row.identity_key_previous_enc))
        if sealed is not None
    )
    return IdentityKeys(channel_id, keys)
