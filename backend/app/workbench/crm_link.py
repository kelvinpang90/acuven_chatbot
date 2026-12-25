"""Linking a channel to the CRM and unlinking it (CHAT-TASK-094).

DESIGN_CRM_LINK.md 0.3 section 5 (服务层校验), L-1, L-2, L-5 and section 15
rule 8. Two operations, `link` and `unlink`, each on the channel with a
phone_number_id; the operator command is CHAT-TASK-102's.

Each opens its own transaction on the Engine it is given, through
CHAT-TASK-049's `operations.transaction`, and commits it: on a deadlock the
whole of it is run again. A change writes one config_change row in the same
transaction: the actor as given, target the channel, action
`channel.crm_link_enable` or `channel.crm_link_disable`, the columns that
changed as `{"from": ..., "to": ...}` (a column left as it was is not listed)
and `reason` the operator's words as given. A call that would change nothing
-- linking a linked channel, unlinking one that is not -- writes nothing and
says so in its result.

`link` writes the channel's own handover as the workbench, not leaving it to
its tenant's default, and sets `crm_linked`, in one transaction (L-14). Its
locks, in this order:

1. The chatbot_instance row, exclusive: it is the one row, so locking it says
   whether this is the demo instance (L-2) and puts two tenants' links one
   after the other.
2. The tenant's assignment_settings row, exclusive; a plain read first says
   whether it is there, as switch.py has it. No settings row means no
   account, so no supervisor.
3. The tenant's row, shared.
4. The channel's row, exclusive; then every linked channel of the instance,
   shared. Read here and not earlier, so the channel's row is never locked
   before the settings row; and a locking read, since a plain one sees the
   transaction's first snapshot and would miss another tenant's link just
   committed.
5. The conversations on the channel with a CRM owner, exclusive, smallest id
   first.
6. Every account row of the tenant, shared.

Then judged, each refusal a fixed kind with nothing written: the instance
record must say demo (`NOT_DEMO`); the channel must be WhatsApp's
(`NOT_WHATSAPP`) and not assign (`ASSIGNING`, L-5); no channel of another
tenant may be linked (`OTHER_TENANT_LINKED`, L-2); the tenant must have a
supervisor switch.py counts (`NO_SUPERVISOR`, R-9.5 as section 9 has it). A
channel linked already is answered before the channel is judged. A disabled
channel and a suspended tenant are not refused, as with switch.py.

Linked, the conversations on the channel have their `crm_owner_ref` cleared,
`crm_owner_set_at` kept (section 15 rule 8): while it was not linked the CRM
may have changed the owner and this side was not told, and the old value would
show the owner from before a conversation no longer theirs. Cleared, only a
supervisor sees it, until the CRM's next answer or notice gives it one again.
Nothing else of a conversation is touched: the round going on, `crm_pushed`
and `updated_at` stay. They are cleared before the supervisor is judged, so a
refusal then rolls them back with the rest.

`unlink` clears `crm_linked` and writes the channel's own handover as the
caller gives it, phone_app or the workbench and never empty
(`service.SELECTABLE_HANDOVERS`, section 15 rule 15), in one transaction. One
not linked is answered with nothing changed, its handover left as it is, so
this is not another way of changing a handover. Neither the instance nor the
supervisor is judged, but the instance row is locked first all the same, so
two unlinks at once count the channels left linked right; then the tenant's
row, shared, the channel's, exclusive, and the linked channels, shared.

While a channel is linked, app.tenancy.service refuses a handover that would
take it off the workbench, switch.py refuses to switch its assignment on, and
accounts.py keeps the tenant's last supervisor (section 5).

A refusal raises `CrmLinkRefused`, one of app.tenancy.service's refusals,
with one of the kinds below for the command to word its hint by. No
customer's number goes into a refusal, a result or a record. The caller gives
the moment; no clock is read here. Moments are naive datetimes in the
container's local time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.tenancy import service
from app.tenancy.models import ConfigChange
from app.workbench import operations, switch

CONFIG_CHANGE = ConfigChange.__table__

LINK = "crm_link_enable"
UNLINK = "crm_link_disable"
# The key of `changes` the operator's reason goes under; channel has no such column.
REASON = "reason"

# What a CrmLinkRefused is about, for the command to word its hint by.
INVALID_ACTOR = "invalid_actor"
INVALID_REASON = "invalid_reason"
INVALID_CHANNEL = "invalid_channel"
INVALID_HANDOVER = "invalid_handover"
CHANNEL_NOT_FOUND = "channel_not_found"
NOT_DEMO = "not_demo"
NOT_WHATSAPP = "not_whatsapp"
ASSIGNING = "assigning"
OTHER_TENANT_LINKED = "other_tenant_linked"
NO_SUPERVISOR = "no_supervisor"
KINDS = (
    INVALID_ACTOR,
    INVALID_REASON,
    INVALID_CHANNEL,
    INVALID_HANDOVER,
    CHANNEL_NOT_FOUND,
    NOT_DEMO,
    NOT_WHATSAPP,
    ASSIGNING,
    OTHER_TENANT_LINKED,
    NO_SUPERVISOR,
)

_LOCK_INSTANCE = sa.text("SELECT env FROM chatbot_instance WHERE singleton = 1 FOR UPDATE")
_CHANNEL_TENANT = sa.text("SELECT id, tenant_id FROM channel WHERE phone_number_id = :phone_number_id")
_HAS_SETTINGS = sa.text("SELECT COUNT(*) FROM assignment_settings WHERE tenant_id = :tenant_id")
_LOCK_SETTINGS = sa.text("SELECT tenant_id FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE")
_SHARE_TENANT = sa.text("SELECT id, slug FROM tenant WHERE id = :id FOR SHARE")
_LOCK_CHANNEL = sa.text(
    "SELECT id, tenant_id, kind, handover, assignment_enabled, crm_linked FROM channel WHERE id = :id FOR UPDATE"
)
_SHARE_LINKED = sa.text("SELECT id, tenant_id FROM channel WHERE crm_linked = 1 ORDER BY id FOR SHARE")
_LOCK_OWNED = sa.text(
    "SELECT id FROM customer_conversation"
    " WHERE channel_id = :channel_id AND crm_owner_ref IS NOT NULL ORDER BY id FOR UPDATE"
)
_CLEAR_OWNERS = sa.text(
    "UPDATE customer_conversation SET crm_owner_ref = NULL"
    " WHERE channel_id = :channel_id AND crm_owner_ref IS NOT NULL"
)
_SHARE_ACCOUNTS = sa.text(
    "SELECT id, role, platform_staff, expires_at, disabled_at FROM workbench_account"
    " WHERE tenant_id = :tenant_id FOR SHARE"
)
_SET_LINK = sa.text(
    "UPDATE channel SET handover = :handover, crm_linked = :crm_linked, updated_at = :now WHERE id = :id"
)


class CrmLinkRefused(service.Refused):
    """The link was refused and nothing was written: `kind` is one of `KINDS`, the message says what is wrong."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class CrmLinkChange:
    """What `link` or `unlink` did.

    `changed`: false when the channel was linked already (`link`) or not
    linked (`unlink`), and nothing was written. `handover_before` and
    `handover_after`: the channel's own handover, None when it follows its
    tenant's default. `linked_channels`: how many channels of the instance
    are linked after it.
    """

    channel_id: int
    tenant_id: int
    changed: bool
    handover_before: str | None
    handover_after: str | None
    linked_channels: int


# -- checks, without a database ------------------------------------------------------


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def check_reason(reason: object) -> str:
    """The operator's reason, as given; it must say something."""
    if not isinstance(reason, str) or not reason.strip():
        raise CrmLinkRefused(INVALID_REASON, "the reason is required: say why this change is made")
    return reason


def check_handover(handover: object) -> str:
    """The handover an unlinked channel is to have: one of `service.SELECTABLE_HANDOVERS`, never empty."""
    if not isinstance(handover, str) or handover not in service.SELECTABLE_HANDOVERS:
        raise CrmLinkRefused(
            INVALID_HANDOVER,
            "the handover the channel is to have once unlinked is required, one of "
            f"{', '.join(service.SELECTABLE_HANDOVERS)}; "
            f"got {handover!r}",
        )
    return handover


def _translated(kind: str, check, *args) -> Any:
    """`check(*args)`, its refusal raised again as a CrmLinkRefused of `kind`, saying the same."""
    try:
        return check(*args)
    except service.Refused as error:
        raise CrmLinkRefused(kind, str(error)) from None


def _common(actor: object, reason: object, phone_number_id: object, now: object) -> tuple[str, str, str, datetime]:
    return (
        _translated(INVALID_ACTOR, service.check_actor, actor),
        check_reason(reason),
        _translated(INVALID_CHANNEL, service.check_meta_id, phone_number_id, "phone_number_id"),
        _moment(now),
    )


def _not_found(phone_number_id: str) -> CrmLinkRefused:
    return CrmLinkRefused(CHANNEL_NOT_FOUND, f"no channel has the phone_number_id {phone_number_id!r}")


def _record(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    operation: str,
    tenant_id: int,
    channel_id: int,
    changes: dict[str, Any],
    now: datetime,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=f"channel.{operation}",
            target_type="channel",
            target_id=channel_id,
            changes={**changes, REASON: reason},
            created_at=now,
        )
    )


# -- in a transaction of its own -----------------------------------------------------


def _find(connection: Connection, phone_number_id: str) -> Any:
    # A plain read: a channel's tenant never changes.
    found = connection.execute(_CHANNEL_TENANT, {"phone_number_id": phone_number_id}).first()
    if found is None:
        raise _not_found(phone_number_id)
    return found


def _set(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    operation: str,
    channel: Any,
    linked: bool,
    handover: str,
    now: datetime,
) -> None:
    """The channel's handover and `crm_linked` written, and the columns that changed recorded."""
    changes: dict[str, Any] = {}
    if channel.handover != handover:
        changes["handover"] = {"from": channel.handover, "to": handover}
    changes["crm_linked"] = {"from": not linked, "to": linked}
    connection.execute(_SET_LINK, {"id": channel.id, "handover": handover, "crm_linked": linked, "now": now})
    _record(
        connection,
        actor=actor,
        reason=reason,
        operation=operation,
        tenant_id=channel.tenant_id,
        channel_id=channel.id,
        changes=changes,
        now=now,
    )


def link(engine: Engine, *, actor: str, reason: str, phone_number_id: str, now: datetime) -> CrmLinkChange:
    """Link the channel to the CRM, its own handover the workbench (section 5, L-1, L-2, L-5).

    Refused, as one of `KINDS`, with nothing written. One linked already is not changed.
    """
    actor, reason, phone_number_id, now = _common(actor, reason, phone_number_id, now)

    def work(connection: Connection) -> CrmLinkChange:
        instance = connection.execute(_LOCK_INSTANCE).first()
        found = _find(connection, phone_number_id)
        if instance is None or instance.env != service.DEMO:
            where = "it has no instance record" if instance is None else f"it is the {instance.env} instance's"
            raise CrmLinkRefused(
                NOT_DEMO, f"a channel is linked to the CRM only in the {service.DEMO} instance's database; {where}"
            )
        tenant_id = found.tenant_id
        settings = None
        if connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one():
            settings = connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).first()
        tenant = connection.execute(_SHARE_TENANT, {"id": tenant_id}).one()
        channel = connection.execute(_LOCK_CHANNEL, {"id": found.id}).one()
        others = [row for row in connection.execute(_SHARE_LINKED).all() if row.id != channel.id]
        if channel.crm_linked:
            return CrmLinkChange(channel.id, tenant_id, False, channel.handover, channel.handover, len(others) + 1)

        whose = f"the channel with the phone_number_id {phone_number_id!r}"
        if not service.workbench_allowed(channel.kind):
            raise CrmLinkRefused(
                NOT_WHATSAPP,
                f"{whose} is a {channel.kind} channel: only a {service.WHATSAPP} channel is linked to the CRM, "
                f"and handed over to the {service.WORKBENCH}",
            )
        if channel.assignment_enabled:
            raise CrmLinkRefused(
                ASSIGNING,
                f"{whose} assigns its conversations: a channel linked to the CRM has them assigned in the CRM; "
                "switch its assignment off first",
            )
        if any(row.tenant_id != tenant_id for row in others):
            raise CrmLinkRefused(
                OTHER_TENANT_LINKED,
                f"a channel of another tenant is linked to the CRM: until phase 3 every linked channel of the "
                f"instance is one tenant's, and {whose} is the tenant {tenant.slug!r}'s",
            )
        no_supervisor = CrmLinkRefused(
            NO_SUPERVISOR,
            f"the tenant {tenant.slug!r} has no enabled supervisor who is not Acuven staff's: open one before "
            "its channels are linked to the CRM, as only a supervisor sees a conversation with no owner",
        )
        if settings is None:
            raise no_supervisor

        connection.execute(_LOCK_OWNED, {"channel_id": channel.id}).all()
        connection.execute(_CLEAR_OWNERS, {"channel_id": channel.id})
        accounts = connection.execute(_SHARE_ACCOUNTS, {"tenant_id": tenant_id}).all()
        if not any(switch.counted_supervisor(account, now) for account in accounts):
            # The owners just cleared are rolled back with it.
            raise no_supervisor

        _set(
            connection,
            actor=actor,
            reason=reason,
            operation=LINK,
            channel=channel,
            linked=True,
            handover=service.WORKBENCH,
            now=now,
        )
        return CrmLinkChange(channel.id, tenant_id, True, channel.handover, service.WORKBENCH, len(others) + 1)

    return operations.transaction(engine, work)


def unlink(
    engine: Engine, *, actor: str, reason: str, phone_number_id: str, handover: str, now: datetime
) -> CrmLinkChange:
    """Unlink the channel from the CRM, its own handover set to `handover` (section 5, L-14).

    Refused as `CHANNEL_NOT_FOUND`, with nothing written. One not linked is
    not changed, its handover included.
    """
    actor, reason, phone_number_id, now = _common(actor, reason, phone_number_id, now)
    handover = check_handover(handover)

    def work(connection: Connection) -> CrmLinkChange:
        connection.execute(_LOCK_INSTANCE).first()
        found = _find(connection, phone_number_id)
        connection.execute(_SHARE_TENANT, {"id": found.tenant_id}).one()
        channel = connection.execute(_LOCK_CHANNEL, {"id": found.id}).one()
        others = [row for row in connection.execute(_SHARE_LINKED).all() if row.id != channel.id]
        if not channel.crm_linked:
            return CrmLinkChange(channel.id, channel.tenant_id, False, channel.handover, channel.handover, len(others))
        _set(
            connection,
            actor=actor,
            reason=reason,
            operation=UNLINK,
            channel=channel,
            linked=False,
            handover=handover,
            now=now,
        )
        return CrmLinkChange(channel.id, channel.tenant_id, True, channel.handover, handover, len(others))

    return operations.transaction(engine, work)
