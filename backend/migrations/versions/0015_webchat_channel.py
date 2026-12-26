"""A web chat channel is a row of `channel`.

DESIGN_WEB_CHAT.md section 4.1, D-1 to D-3, its table of new columns, and
section 13, rule 1:

- The five Meta columns (`meta_app_id`, `phone_number_id`, `waba_id`,
  `display_number`, `business_token_enc`) may be empty; their types, foreign
  key and unique key stay as they were. MySQL's unique key takes any number of
  empty `phone_number_id`s.
- Five new columns, empty and without a database default: `site_key`, unique
  across the instance, `allowed_origins`, `contact_number`, `privacy_url` and
  `site_daily_limit`. The web chat's daily limit is written in the code, not
  here, or every WhatsApp channel would get it too.
- `ck_channel_kind` takes `webchat` too, and `ck_channel_handover`
  `whatsapp_link` too; each still only names the values.
- `ck_channel_whatsapp_fields` and `ck_channel_webchat_fields`, one for each
  kind, written "not this kind, or all of these": a WhatsApp channel has the
  five Meta columns and none of the new ones, and is not handed over to
  `whatsapp_link` (its own handover may still be empty); a web chat channel the
  other way round, handed over to `whatsapp_link` and saying so, answering with
  one fixed bot, and without coexistence, assignment or the CRM. A NULL makes a
  comparison neither true nor false, which a CHECK lets through, so every
  comparison of a column that may be empty says first that it is not.

`tenant.default_handover` keeps its CHECK: no tenant follows `whatsapp_link`.

The code from before this migration writes WhatsApp channels only, every one of
them with the five Meta columns, so it reads and writes the table as it did
while an upgrade goes on, and after.

MySQL commits each DDL statement on its own; one ALTER TABLE is all done or not
done at all. The channel table's change is one ALTER, so it is never half made.
Run again, it looks at the table: once information_schema shows `site_key`, the
ALTER is skipped. A failing step raises `WebchatMigrationError` naming the
step, the exception's type and MySQL's error number, and nothing else, as 0014
does: the deployment log is public.

Downgrading takes it all back in one ALTER, as safely run again, with foreign
key checks off for that ALTER only: MySQL will not make `meta_app_id`, the
column of a foreign key, NOT NULL otherwise. It refuses,
raising `WebchatDowngradeRefused` before any DDL, while a web chat channel is
in the table, a disabled one too: the table before has no place for it, and
nothing is deleted for anyone. The refusal names each by its id in this
database, with its tenant's, and nothing else.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-26
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

CHANNEL = "channel"
WHATSAPP = "whatsapp"
WEBCHAT = "webchat"
WHATSAPP_LINK = "whatsapp_link"
KIND_CHECK = f"ck_{CHANNEL}_kind"
HANDOVER_CHECK = f"ck_{CHANNEL}_handover"
WHATSAPP_CHECK = f"ck_{CHANNEL}_whatsapp_fields"
WEBCHAT_CHECK = f"ck_{CHANNEL}_webchat_fields"
SITE_KEY = "site_key"
SITE_KEY_UNIQUE = f"uq_{CHANNEL}_{SITE_KEY}"
# In 0014's order, and app/tenancy/models.py's.
HANDOVERS = ("phone_app", "workbench")

# The Meta columns as 0002 made them, but for NOT NULL.
META_COLUMNS = {
    "meta_app_id": "BIGINT UNSIGNED",
    "phone_number_id": "VARCHAR(32)",
    "waba_id": "VARCHAR(32)",
    "display_number": "VARCHAR(20)",
    "business_token_enc": "VARBINARY(2048)",
}
# After every column the table already has, in this order.
WEBCHAT_COLUMNS = {
    SITE_KEY: "VARCHAR(32)",
    "allowed_origins": "JSON",
    # The same as `display_number`.
    "contact_number": "VARCHAR(20)",
    "privacy_url": "VARCHAR(512)",
    # The same as `daily_limit`.
    "site_daily_limit": "INT UNSIGNED",
}


class WebchatMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


class WebchatDowngradeRefused(WebchatMigrationError):
    """Downgrading would leave rows the table before has no place for; nothing was changed."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise WebchatMigrationError(
            f"migration 0015 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _has_site_key() -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.COLUMNS"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table AND COLUMN_NAME = :column",
            table=CHANNEL,
            column=SITE_KEY,
        ).scalar()
    )


def _named(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _all(condition: str, columns) -> str:
    return " AND ".join(f"{column} {condition}" for column in columns)


# Each `handover` comparison says first whether it is empty: see the top.
WHATSAPP_FIELDS = (
    f"kind <> '{WHATSAPP}' OR ({_all('IS NOT NULL', META_COLUMNS)} AND {_all('IS NULL', WEBCHAT_COLUMNS)}"
    f" AND (handover IS NULL OR handover <> '{WHATSAPP_LINK}'))"
)
WEBCHAT_FIELDS = (
    f"kind <> '{WEBCHAT}' OR ({_all('IS NULL', META_COLUMNS)} AND {_all('IS NOT NULL', WEBCHAT_COLUMNS)}"
    f" AND handover IS NOT NULL AND handover = '{WHATSAPP_LINK}'"
    " AND bot_selection = 'single' AND bot_id IS NOT NULL"
    " AND coexistence = 0 AND assignment_enabled = 0 AND crm_linked = 0)"
)


def _replace_check(check: str, body: str) -> str:
    return f"DROP CHECK {check}, ADD CONSTRAINT {check} CHECK ({body})"


def _webchat_channels() -> list[tuple]:
    return [
        tuple(row)
        for row in _execute(
            f"SELECT id, tenant_id FROM {CHANNEL} WHERE kind = :kind ORDER BY id", kind=WEBCHAT
        )
    ]


def upgrade() -> None:
    with _step(f"make {CHANNEL} take {WEBCHAT} channels"):
        if _has_site_key():
            return
        clauses = [
            *(f"MODIFY COLUMN {column} {type_} NULL" for column, type_ in META_COLUMNS.items()),
            *(f"ADD COLUMN {column} {type_} NULL" for column, type_ in WEBCHAT_COLUMNS.items()),
            f"ADD CONSTRAINT {SITE_KEY_UNIQUE} UNIQUE ({SITE_KEY})",
            _replace_check(KIND_CHECK, f"kind IN ({_named((WHATSAPP, WEBCHAT))})"),
            _replace_check(HANDOVER_CHECK, f"handover IN ({_named((*HANDOVERS, WHATSAPP_LINK))})"),
            f"ADD CONSTRAINT {WHATSAPP_CHECK} CHECK ({WHATSAPP_FIELDS})",
            f"ADD CONSTRAINT {WEBCHAT_CHECK} CHECK ({WEBCHAT_FIELDS})",
        ]
        _execute(f"ALTER TABLE {CHANNEL} " + ", ".join(clauses))


def downgrade() -> None:
    with _step(f"look for {WEBCHAT} channels"):
        channels = _webchat_channels()
    if channels:
        raise WebchatDowngradeRefused(
            f"migration 0015 will not downgrade, and changed nothing: {WEBCHAT} channel id(s) "
            + ", ".join(f"{channel} (tenant id {tenant})" for channel, tenant in channels)
            + " are still there, and the table before has no place for them"
        )
    with _step(f"take {WEBCHAT} channels out of {CHANNEL}"):
        if not _has_site_key():
            return
        # The CHECKs naming the new columns go before the columns, in the same statement.
        clauses = [
            f"DROP CHECK {WEBCHAT_CHECK}",
            f"DROP CHECK {WHATSAPP_CHECK}",
            _replace_check(KIND_CHECK, f"kind IN ({_named((WHATSAPP,))})"),
            _replace_check(HANDOVER_CHECK, f"handover IN ({_named(HANDOVERS)})"),
            f"DROP INDEX {SITE_KEY_UNIQUE}",
            *(f"DROP COLUMN {column}" for column in WEBCHAT_COLUMNS),
            *(f"MODIFY COLUMN {column} {type_} NOT NULL" for column, type_ in META_COLUMNS.items()),
        ]
        # MySQL refuses NULL to NOT NULL on `meta_app_id`, the column of a foreign
        # key, while it checks foreign keys (error 1832). Every row left is a
        # WhatsApp channel, which ck_channel_whatsapp_fields gives a `meta_app_id`,
        # so the checks are turned off for this session's one ALTER, and back after.
        checks = _execute("SELECT @@SESSION.foreign_key_checks").scalar()
        _execute("SET SESSION foreign_key_checks = 0")
        try:
            _execute(f"ALTER TABLE {CHANNEL} " + ", ".join(clauses))
        finally:
            _execute("SET SESSION foreign_key_checks = :checks", checks=int(checks))
