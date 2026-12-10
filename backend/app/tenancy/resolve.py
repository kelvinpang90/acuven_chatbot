"""A channel found by its phone_number_id, with the credentials it sends with (CHAT-TASK-012).

DESIGN.md section 5.2 point 4: a message goes out, and a file comes in, on the
channel's own phone_number_id and business token, not on the process's
WHATSAPP_* settings. `find_channel` reads the channel, its tenant and its Meta
App through the runtime engine of app.tenancy.db, opens the two credentials
with the vault, and keeps the answer -- "no such number" included -- for at
most `CACHE_SECONDS`, so a token changed through the tenant services is used
within that long without a restart.

The statuses are carried as they are and decide nothing here: how a disabled
channel or a suspended tenant takes effect is CHAT-TASK-013's.

A read that fails, or a credential that cannot be opened, raises
ChannelUnavailable and is not remembered: a database that cannot be read is not
a number nobody has. No message or repr here carries a credential or the
database's URL.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import sqlalchemy as sa

from app.tenancy import db as tenancy_db
from app.tenancy import vault
from app.tenancy.models import Channel, MetaApp, Tenant

# How long one number's channel, once read, is answered from memory.
CACHE_SECONDS = 5.0


class ChannelUnavailable(RuntimeError):
    """The channel could not be read or its credentials opened; nothing was sent.

    The cause is kept (`raise ... from`), and the message names neither a
    credential nor the database's URL.
    """


@dataclass(frozen=True)
class ResolvedChannel:
    """One channel as sending and fetching media need it.

    New fields go at the end. The credentials are left out of repr (and so of
    str), so a channel printed into a log or an error does not print them.
    """

    id: int
    phone_number_id: str
    status: str
    tenant_id: int
    tenant_slug: str
    tenant_status: str
    # The Meta App's own id at Meta, not the row's.
    app_id: str
    business_token: str = field(repr=False)
    app_secret: str = field(repr=False)


def _opened(data: bytes, table: str, column: str, phone_number_id: str) -> str:
    try:
        return vault.decrypt(data, table=table, column=column).plaintext
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"cannot open {table}.{column} of the channel {phone_number_id!r} ({type(error).__name__})"
        ) from error


def read_channel(phone_number_id: str) -> ResolvedChannel | None:
    """The channel with `phone_number_id`, read now; None when no channel has it."""
    query = (
        sa.select(
            Channel.id,
            Channel.phone_number_id,
            Channel.status,
            Tenant.id.label("tenant_id"),
            Tenant.slug,
            Tenant.status.label("tenant_status"),
            MetaApp.app_id,
            Channel.business_token_enc,
            MetaApp.app_secret_enc,
        )
        .join(Tenant, Channel.tenant_id == Tenant.id)
        .join(MetaApp, Channel.meta_app_id == MetaApp.id)
        .where(Channel.phone_number_id == phone_number_id)
    )
    try:
        with tenancy_db.runtime_engine().connect() as connection:
            row = connection.execute(query).first()
    except (tenancy_db.InstanceError, sa.exc.SQLAlchemyError) as error:
        raise ChannelUnavailable(
            f"cannot read the channel {phone_number_id!r} from the database ({type(error).__name__})"
        ) from error
    if row is None:
        return None
    return ResolvedChannel(
        id=row.id,
        phone_number_id=row.phone_number_id,
        status=row.status,
        tenant_id=row.tenant_id,
        tenant_slug=row.slug,
        tenant_status=row.tenant_status,
        app_id=row.app_id,
        business_token=_opened(row.business_token_enc, "channel", "business_token_enc", phone_number_id),
        app_secret=_opened(row.app_secret_enc, "meta_app", "app_secret_enc", phone_number_id),
    )


# A phone_number_id -> when its channel was read (time.monotonic) and what it was.
_cache: dict[str, tuple[float, ResolvedChannel | None]] = {}


def clear_cache() -> None:
    """Forget every channel, so the next lookup reads it again (for tests)."""
    _cache.clear()


def find_channel(phone_number_id: str) -> ResolvedChannel | None:
    """The channel with `phone_number_id`, read at most `CACHE_SECONDS` ago; None when none has it.

    An empty phone_number_id is no channel's, and is not looked up.
    """
    if not phone_number_id:
        return None
    now = time.monotonic()
    cached = _cache.get(phone_number_id)
    if cached is None or now - cached[0] >= CACHE_SECONDS:
        cached = (now, read_channel(phone_number_id))
        _cache[phone_number_id] = cached
    return cached[1]
