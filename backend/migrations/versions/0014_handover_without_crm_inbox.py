"""`crm_inbox` is no longer a handover.

DESIGN_CRM_LINK.md section 5's last row and section 15, rules 21 and 22: the
CHECKs on `tenant.default_handover` and `channel.handover` take `phone_app` and
`workbench` only. A channel's own handover may still be empty: a NULL passes an
IN check, and it follows its tenant's default. `customer_conversation.via`
keeps `crm`, which rows from before still hold.

It refuses, raising `HandoverMigrationRefused` before changing anything, while
a tenant's default or a channel's own handover is still `crm_inbox`, a disabled
or closed one too: the CHECK holds for every row. Nothing is rewritten for
anyone. The refusal names each by its id in this database, a channel with its
tenant's, and nothing else -- no slug, name, number or phone_number_id: the
deployment log is public.

The code from before this migration writes `crm_inbox` nowhere since
CHAT-TASK-152, so it reads and writes both tables as it did while an upgrade
goes on.

MySQL commits each DDL statement on its own. Each table's CHECK is dropped and
added again in one ALTER, so the table is never without one. Run again after
failing part way, it carries on: a table whose CHECK, as information_schema
shows it, no longer names `crm_inbox` is skipped. A CHECK not there at all is
not taken for one replaced: that step fails. A failing step raises
`HandoverMigrationError` naming the step, the exception's type and MySQL's
error number, and nothing else, as 0013 does.

Downgrading puts the three values back in both CHECKs, the same way and as
safely run again. No row has to change for it, so it never refuses.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-26
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

TENANT = "tenant"
CHANNEL = "channel"
CRM_INBOX = "crm_inbox"
# (table, column, CHECK), in the order they are changed.
CHECKS = (
    (TENANT, "default_handover", f"ck_{TENANT}_default_handover"),
    (CHANNEL, "handover", f"ck_{CHANNEL}_handover"),
)
# In 0002's order, and app/tenancy/models.py's.
OLD_HANDOVERS = ("phone_app", CRM_INBOX, "workbench")
HANDOVERS = ("phone_app", "workbench")

CLI = "python -m app.tenancy.cli"


class HandoverMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class HandoverMigrationRefused(HandoverMigrationError):
    """A row still holds the value this migration takes away; nothing was changed."""


class CheckNotFound(LookupError):
    """The CHECK this step replaces is not in the database at all."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise HandoverMigrationError(
            f"migration 0014 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _takes_crm_inbox(check: str) -> bool:
    """Whether the CHECK still names `crm_inbox`; `CheckNotFound` if there is no such CHECK."""
    clause = _execute(
        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS"
        " WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = :check",
        check=check,
    ).scalar()
    if clause is None:
        raise CheckNotFound()
    return CRM_INBOX in clause


def _replace(table: str, column: str, check: str, handovers: tuple[str, ...]) -> None:
    """The CHECK dropped and added again in one statement: the table is never without one."""
    named = ", ".join(f"'{handover}'" for handover in handovers)
    _execute(
        f"ALTER TABLE {table} DROP CHECK {check},"
        f" ADD CONSTRAINT {check} CHECK ({column} IN ({named}))"
    )


def _ids(sql: str) -> list[tuple]:
    return [tuple(row) for row in _execute(sql, crm_inbox=CRM_INBOX)]


def _refusal(tenants: list[tuple], channels: list[tuple]) -> str:
    found = []
    if tenants:
        found.append(
            "the default handover of tenant id(s) " + ", ".join(str(tenant) for (tenant,) in tenants)
        )
    if channels:
        found.append(
            "the own handover of channel id(s) "
            + ", ".join(f"{channel} (tenant id {tenant})" for channel, tenant in channels)
        )
    return (
        f"migration 0014 will not upgrade, and changed nothing: {CRM_INBOX} is still "
        + "; and ".join(found)
        + f". Find each tenant's slug by its id with {CLI} tenant list, and its channels by id with"
        f" {CLI} tenant show --slug; then change them with {CLI} tenant set-default-handover and"
        f" {CLI} channel set-handover"
    )


def upgrade() -> None:
    with _step(f"look for {CRM_INBOX}"):
        tenants = _ids(f"SELECT id FROM {TENANT} WHERE default_handover = :crm_inbox ORDER BY id")
        channels = _ids(
            f"SELECT id, tenant_id FROM {CHANNEL} WHERE handover = :crm_inbox ORDER BY id"
        )
    if tenants or channels:
        raise HandoverMigrationRefused(_refusal(tenants, channels))
    for table, column, check in CHECKS:
        with _step(f"take {CRM_INBOX} out of {check}"):
            if _takes_crm_inbox(check):
                _replace(table, column, check, HANDOVERS)


def downgrade() -> None:
    for table, column, check in reversed(CHECKS):
        with _step(f"put {CRM_INBOX} back in {check}"):
            if not _takes_crm_inbox(check):
                _replace(table, column, check, OLD_HANDOVERS)
