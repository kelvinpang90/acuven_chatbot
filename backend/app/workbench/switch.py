"""Switching a channel's assignment on and off (CHAT-TASK-071).

DESIGN_WORKBENCH.md 0.4 section 9, D-17, D-23, R-9.1, R-9.5, R-9.32 and W-15's
switch part. Two operations, `enable` and `disable`, each on the channel with
a phone_number_id; the operator command is CHAT-TASK-072's.

Each opens its own transaction on the Engine it is given, through
CHAT-TASK-049's `operations.transaction`, and commits it: on a deadlock the
whole of it is run again. A change writes one config_change row in the same
transaction: the actor as given, target the channel, action
`channel.assignment_enable` or `channel.assignment_disable`, the columns as
`{"from": ..., "to": ...}` and `reason` the operator's words as given, as the
account services write theirs. A call that would change nothing -- switching
on a channel that assigns, off one that does not -- writes nothing and says so
in its result.

`enable`, in CHAT-TASK-049's order:

1. The tenant's assignment_settings row, exclusive; a plain read first says
   whether it is there, so a tenant without one has no gap locked. No
   settings row means no account (one is left by the tenant's first, section
   5.4), so no supervisor.
2. The tenant's row, shared: its default handover.
3. The channel's row, exclusive.
4. Every account row of the tenant, shared: whether a supervisor remains.
5. The default group's row, shared; when there is none, or it is deleted,
   the tenant's groups not deleted named `DEFAULT_GROUP_NAME`, shared.

Then judged, each refusal a fixed kind with nothing written: the channel must
not be linked to the CRM, whose channels are assigned in the CRM
(`CRM_LINKED`, DESIGN_CRM_LINK.md L-5, CHAT-TASK-094); the channel's
handover as it takes effect, its tenant's default included, must be the
workbench (`NOT_WORKBENCH`); the tenant must have a supervisor enabled, not
past their expiry and not Acuven staff's (`NO_SUPERVISOR`, R-9.5 as section 9
has it). A channel switched on already is answered before either is judged.
A disabled channel and a suspended tenant are not refused: as with the other
channel settings, it can be set up first and enabled after.

With no default group, or one deleted, a group named `DEFAULT_GROUP_NAME` is
made the default (D-17): the tenant's one not deleted with that name when
there is one, else a new empty one. Neither writes a config_change of its
own: the switch's carries `default_group_id` from and to, and
`default_group_created`. Then `assignment_enabled` is set. A round going on
is left as it is: one begun before the switch stays one that is not assigned
(D-23), and the next round is.

Two at once are one after the other on the settings row's lock, and so is
disabling the last supervisor (accounts.py takes the same lock first): the
switch never ends up on with no supervisor. Changing a channel's handover,
or its tenant's default, takes the tenant's row exclusive (app.tenancy.service);
this takes it shared, before the channel's, so either one waits for the other
and judges what it committed.

`disable` is CHAT-TASK-053's `bulk.switch_off`, its locks and rules, with the
record; the result counts the conversations it left with the colleagues and
those whose round it ended. Each one's `expires_at` is now plus 24 hours (6.3):
switching on and off again keeps moving it on, which is accepted, and not
guarded against here. Filling the queues the colleagues' room opened up is
left to the background loop's next pass.

A refusal raises `SwitchRefused`, one of app.tenancy.service's refusals, with
one of the kinds below for the command to word its hint by. No customer's
number goes into a refusal, a result or a record. The caller gives the moment;
no clock is read here. Moments are naive datetimes in the container's local
time, cut to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.tenancy import service
from app.tenancy.models import WORKBENCH_ROLES, ConfigChange
from app.workbench import bulk, operations

CONFIG_CHANGE = ConfigChange.__table__

_AGENT, SUPERVISOR = WORKBENCH_ROLES
# The name of the group made the default when a tenant has none (D-17).
DEFAULT_GROUP_NAME = "默认组"
ENABLE = "assignment_enable"
DISABLE = "assignment_disable"
# The key of `changes` the operator's reason goes under; channel has no such column.
REASON = "reason"

# What a SwitchRefused is about, for the command to word its hint by.
INVALID_ACTOR = "invalid_actor"
INVALID_REASON = "invalid_reason"
INVALID_CHANNEL = "invalid_channel"
CHANNEL_NOT_FOUND = "channel_not_found"
CRM_LINKED = "crm_linked"
NOT_WORKBENCH = "not_workbench"
NO_SUPERVISOR = "no_supervisor"
KINDS = (INVALID_ACTOR, INVALID_REASON, INVALID_CHANNEL, CHANNEL_NOT_FOUND, CRM_LINKED, NOT_WORKBENCH, NO_SUPERVISOR)

_CHANNEL_TENANT = sa.text("SELECT id, tenant_id FROM channel WHERE phone_number_id = :phone_number_id")
_HAS_SETTINGS = sa.text("SELECT COUNT(*) FROM assignment_settings WHERE tenant_id = :tenant_id")
_LOCK_SETTINGS = sa.text(
    "SELECT tenant_id, default_group_id FROM assignment_settings WHERE tenant_id = :tenant_id FOR UPDATE"
)
_SHARE_TENANT = sa.text("SELECT id, slug, default_handover FROM tenant WHERE id = :id FOR SHARE")
_LOCK_CHANNEL = sa.text(
    "SELECT id, tenant_id, kind, handover, assignment_enabled, coexistence, crm_linked FROM channel"
    " WHERE id = :id FOR UPDATE"
)
_SHARE_ACCOUNTS = sa.text(
    "SELECT id, role, platform_staff, expires_at, disabled_at FROM workbench_account"
    " WHERE tenant_id = :tenant_id FOR SHARE"
)
_SHARE_GROUP = sa.text("SELECT id, tenant_id, deleted_at FROM agent_group WHERE id = :id FOR SHARE")
_SHARE_NAMED_GROUP = sa.text(
    "SELECT id FROM agent_group WHERE tenant_id = :tenant_id AND name = :name AND deleted_at IS NULL"
    " ORDER BY id FOR SHARE"
)
_ADD_GROUP = sa.text("INSERT INTO agent_group (tenant_id, name, created_at) VALUES (:tenant_id, :name, :now)")
_SET_DEFAULT_GROUP = sa.text(
    "UPDATE assignment_settings SET default_group_id = :group_id, updated_at = :now WHERE tenant_id = :tenant_id"
)
_SWITCH_ON = sa.text("UPDATE channel SET assignment_enabled = 1, updated_at = :now WHERE id = :id")


class SwitchRefused(service.Refused):
    """The switch was refused and nothing was written: `kind` is one of `KINDS`, the message says what is wrong."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Enabled:
    """What `enable` did.

    `changed`: false when the channel assigned already, and nothing was
    written. `coexistence`: whether the channel is a coexistence number, for
    the command's hint (R-9.29). `default_group_id`: the tenant's default group
    after it (None only when nothing changed and it had none);
    `default_group_created`: whether that group was made here.
    """

    channel_id: int
    tenant_id: int
    changed: bool
    coexistence: bool
    default_group_id: int | None = None
    default_group_created: bool = False


@dataclass(frozen=True)
class Disabled:
    """What `disable` did.

    `changed`: false when the channel did not assign, and nothing was written.
    `unassigned`: the conversations left with the colleagues; `ended`: those
    whose round was ended; each smallest id first. `freed_account_ids`: the
    colleagues who had one of them.
    """

    channel_id: int
    tenant_id: int
    changed: bool
    unassigned: tuple[int, ...] = ()
    ended: tuple[int, ...] = ()
    freed_account_ids: tuple[int, ...] = ()

    @property
    def handled(self) -> int:
        """How many conversations were handled."""
        return len(self.unassigned) + len(self.ended)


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
        raise SwitchRefused(INVALID_REASON, "the reason is required: say why this change is made")
    return reason


def _translated(kind: str, check, *args) -> Any:
    """`check(*args)`, its refusal raised again as a SwitchRefused of `kind`, saying the same."""
    try:
        return check(*args)
    except service.Refused as error:
        raise SwitchRefused(kind, str(error)) from None


def _common(actor: object, reason: object, phone_number_id: object, now: object) -> tuple[str, str, str, datetime]:
    return (
        _translated(INVALID_ACTOR, service.check_actor, actor),
        check_reason(reason),
        _translated(INVALID_CHANNEL, service.check_meta_id, phone_number_id, "phone_number_id"),
        _moment(now),
    )


def counted_supervisor(account: Any, now: datetime) -> bool:
    """A supervisor switching on counts: enabled, not past their expiry, and not Acuven staff's (section 9)."""
    expired = account.expires_at is not None and account.expires_at <= now
    return account.role == SUPERVISOR and account.disabled_at is None and not expired and not account.platform_staff


def _not_found(phone_number_id: str) -> SwitchRefused:
    return SwitchRefused(CHANNEL_NOT_FOUND, f"no channel has the phone_number_id {phone_number_id!r}")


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


def _default_group(connection: Connection, tenant_id: int, current: int | None, now: datetime) -> tuple[int, bool]:
    """Step 5: the tenant's default group as it is to be, and whether it was made here (D-17)."""
    if current is not None:
        group = connection.execute(_SHARE_GROUP, {"id": current}).first()
        if group is not None and group.tenant_id == tenant_id and group.deleted_at is None:
            return current, False
    named = connection.execute(_SHARE_NAMED_GROUP, {"tenant_id": tenant_id, "name": DEFAULT_GROUP_NAME}).first()
    if named is not None:
        return named.id, False
    made = connection.execute(_ADD_GROUP, {"tenant_id": tenant_id, "name": DEFAULT_GROUP_NAME, "now": now})
    return made.lastrowid, True


def enable(engine: Engine, *, actor: str, reason: str, phone_number_id: str, now: datetime) -> Enabled:
    """Switch the channel's assignment on (section 9, D-17).

    Refused, as `CHANNEL_NOT_FOUND`, `CRM_LINKED`, `NOT_WORKBENCH` or
    `NO_SUPERVISOR`, with nothing written. One switched on already is not changed.
    """
    actor, reason, phone_number_id, now = _common(actor, reason, phone_number_id, now)

    def work(connection: Connection) -> Enabled:
        # A plain read: a channel's tenant never changes.
        found = connection.execute(_CHANNEL_TENANT, {"phone_number_id": phone_number_id}).first()
        if found is None:
            raise _not_found(phone_number_id)
        tenant_id = found.tenant_id
        settings = None
        if connection.execute(_HAS_SETTINGS, {"tenant_id": tenant_id}).scalar_one():
            settings = connection.execute(_LOCK_SETTINGS, {"tenant_id": tenant_id}).first()
        tenant = connection.execute(_SHARE_TENANT, {"id": tenant_id}).one()
        channel = connection.execute(_LOCK_CHANNEL, {"id": found.id}).one()
        coexistence = bool(channel.coexistence)
        if channel.assignment_enabled:
            current = None if settings is None else settings.default_group_id
            return Enabled(channel.id, tenant_id, False, coexistence, current)

        if channel.crm_linked:
            raise SwitchRefused(
                CRM_LINKED,
                f"the channel with the phone_number_id {phone_number_id!r} is linked to the CRM, which assigns "
                "its conversations: only a channel not linked assigns on the workbench",
            )
        handover = service.effective_handover(channel.handover, tenant.default_handover)
        if handover != service.WORKBENCH:
            source = "its own" if channel.handover is not None else f"the default of the tenant {tenant.slug!r}"
            raise SwitchRefused(
                NOT_WORKBENCH,
                f"the channel with the phone_number_id {phone_number_id!r} is handed over to {handover} "
                f"({source}): only a channel handed over to the {service.WORKBENCH} assigns",
            )
        accounts = [] if settings is None else connection.execute(_SHARE_ACCOUNTS, {"tenant_id": tenant_id}).all()
        if not any(counted_supervisor(account, now) for account in accounts):
            raise SwitchRefused(
                NO_SUPERVISOR,
                f"the tenant {tenant.slug!r} has no enabled supervisor who is not Acuven staff's: "
                "open one before its channels assign",
            )

        before = settings.default_group_id
        group_id, created = _default_group(connection, tenant_id, before, now)
        changes: dict[str, Any] = {"assignment_enabled": {"from": False, "to": True}}
        if group_id != before:
            connection.execute(_SET_DEFAULT_GROUP, {"tenant_id": tenant_id, "group_id": group_id, "now": now})
            changes["default_group_id"] = {"from": before, "to": group_id}
            changes["default_group_created"] = created
        connection.execute(_SWITCH_ON, {"id": channel.id, "now": now})
        _record(
            connection,
            actor=actor,
            reason=reason,
            operation=ENABLE,
            tenant_id=tenant_id,
            channel_id=channel.id,
            changes=changes,
            now=now,
        )
        return Enabled(channel.id, tenant_id, True, coexistence, group_id, created)

    return operations.transaction(engine, work)


def disable(engine: Engine, *, actor: str, reason: str, phone_number_id: str, now: datetime) -> Disabled:
    """Switch the channel's assignment off, each conversation on it left with the colleagues (6.3, R-9.32).

    Refused as `CHANNEL_NOT_FOUND`, with nothing written. One switched off
    already is not changed.
    """
    actor, reason, phone_number_id, now = _common(actor, reason, phone_number_id, now)

    def work(connection: Connection) -> Disabled:
        found = connection.execute(_CHANNEL_TENANT, {"phone_number_id": phone_number_id}).first()
        if found is None:
            raise _not_found(phone_number_id)
        switched = bulk.switch_off(connection, tenant_id=found.tenant_id, channel_id=found.id, now=now)
        if not switched.done:  # pragma: no cover - the channel's tenant was just read, and never changes
            raise _not_found(phone_number_id)
        if not switched.changed:
            return Disabled(found.id, found.tenant_id, False)
        _record(
            connection,
            actor=actor,
            reason=reason,
            operation=DISABLE,
            tenant_id=found.tenant_id,
            channel_id=found.id,
            changes={"assignment_enabled": {"from": True, "to": False}},
            now=now,
        )
        return Disabled(
            found.id,
            found.tenant_id,
            True,
            switched.unassigned,
            switched.ended,
            switched.freed_account_ids,
        )

    return operations.transaction(engine, work)
