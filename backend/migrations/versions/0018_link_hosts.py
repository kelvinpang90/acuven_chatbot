"""Ordering links' hosts, and every pack an acceptance result may be of.

DESIGN_MORE_PACKS.md section 12.3, and nothing more: one new column, one
CHECK let wider.

- `integration.link_hosts`, JSON, empty: no host registered, or cleared. A
  list of text when written; never an empty list.
- `ck_integration_acceptance_pack` takes all 15 packs of the design's section
  2 at once, so no later batch has to change the database again. Which packs
  the code takes is `app.integrations.packs.PACKS`'s alone, not this list's.

The code from before this migration names the columns it writes to
`integration` and writes only the three packs it knows, so it runs on as it did
while an upgrade goes on, and after.

The column is one ALTER, skipped once information_schema shows it. The CHECK is
dropped and added again in one ALTER, as 0014 does, so the table is never
without one; skipped once the CHECK names every pack. A CHECK not there at all
is not taken for one replaced: that step fails. Run again after failing part
way, it carries on. A failing step raises `LinkHostsMigrationError` naming the
step, the exception's type and MySQL's error number, and nothing else, as 0017
does: the deployment log is public.

Downgrading refuses, raising `LinkHostsDowngradeRefused` before any DDL, while
an integration has `link_hosts`, an acceptance result is of a pack beyond the
first three, or an integration's `expected_packs` names one: 0017 has no place
for the first two, and its code does not know the third. Nothing is deleted
for anyone. The refusal names each by its id in this database, and nothing
else. Otherwise it puts the CHECK back to the three and takes the column out,
each skipped once done, as safely run again; every table is then as 0017 made
it.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-31
"""
import re
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

INTEGRATION = "integration"
ACCEPTANCE = "integration_acceptance"
COLUMN = "link_hosts"
CHECK = f"ck_{ACCEPTANCE}_pack"

# 0017's, in its order.
OLD_PACKS = ("catalog", "orders", "refunds")
# The design's section 2, in its order; app/tenancy/models.py's `STORABLE_PACKS`.
PACKS = (
    *OLD_PACKS,
    "delivery",
    "outlets",
    "ordering",
    "ordering_direct",
    "enquiry",
    "quotes",
    "service",
    "documents",
    "billing",
    "membership",
    "booking",
    "stay",
)


class LinkHostsMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class LinkHostsDowngradeRefused(LinkHostsMigrationError):
    """Downgrading would leave values 0017 has no place for, or does not know; nothing was changed."""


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
        raise LinkHostsMigrationError(
            f"migration 0018 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _named(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _has_column() -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
            table=INTEGRATION,
            column=COLUMN,
        ).scalar()
    )


def _checked() -> set[str]:
    """The packs the CHECK names, as information_schema shows it; `CheckNotFound` if there is none."""
    clause = _execute(
        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS"
        " WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = :check",
        check=CHECK,
    ).scalar()
    if clause is None:
        raise CheckNotFound()
    # MySQL shows the literals with their quotes escaped: `_utf8mb4\'catalog\'`.
    return set(re.findall(r"'(\w+)'", clause.replace("\\'", "'")))


def _replace(packs: tuple[str, ...]) -> None:
    """The CHECK dropped and added again in one statement: the table is never without one."""
    _execute(
        f"ALTER TABLE {ACCEPTANCE} DROP CHECK {CHECK},"
        f" ADD CONSTRAINT {CHECK} CHECK (pack IN ({_named(packs)}))"
    )


def _ids(sql: str) -> list[int]:
    return [row[0] for row in _execute(sql)]


def upgrade() -> None:
    with _step(f"add {COLUMN} to {INTEGRATION}"):
        if not _has_column():
            _execute(f"ALTER TABLE {INTEGRATION} ADD COLUMN {COLUMN} JSON NULL")
    with _step(f"let {CHECK} take every pack"):
        if _checked() != set(PACKS):
            _replace(PACKS)


def downgrade() -> None:
    found = []
    with _step(f"look for {COLUMN} and packs beyond the first three"):
        if _has_column():
            rows = _ids(f"SELECT id FROM {INTEGRATION} WHERE {COLUMN} IS NOT NULL ORDER BY id")
            if rows:
                found.append(f"{INTEGRATION} id(s) {', '.join(map(str, rows))} still have {COLUMN}")
        rows = _ids(f"SELECT id FROM {ACCEPTANCE} WHERE pack NOT IN ({_named(OLD_PACKS)}) ORDER BY id")
        if rows:
            found.append(f"{ACCEPTANCE} id(s) {', '.join(map(str, rows))} are of a pack beyond the first three")
        # Contained in the three: every pack listed is one of them, an empty list too.
        rows = _ids(
            f"SELECT id FROM {INTEGRATION} WHERE expected_packs IS NOT NULL"
            f" AND NOT JSON_CONTAINS(JSON_ARRAY({_named(OLD_PACKS)}), expected_packs) ORDER BY id"
        )
        if rows:
            found.append(
                f"{INTEGRATION} id(s) {', '.join(map(str, rows))} expect a pack beyond the first three"
            )
    if found:
        raise LinkHostsDowngradeRefused(
            "migration 0018 will not downgrade, and changed nothing: "
            + "; ".join(found)
            + ", and 0017 has no place for them"
        )
    with _step(f"put {CHECK} back to the first three packs"):
        if _checked() != set(OLD_PACKS):
            _replace(OLD_PACKS)
    with _step(f"take {COLUMN} out of {INTEGRATION}"):
        if _has_column():
            _execute(f"ALTER TABLE {INTEGRATION} DROP COLUMN {COLUMN}")
