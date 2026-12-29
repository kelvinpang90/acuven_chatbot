"""The original of each message's photo, voice note or file: `message_media`.

DESIGN_FULL_RECORD.md section 4.1, `message_media` and the first point after
it, and section 8, task 5: one new table and nothing else. No table already
there is touched and no code reads or writes this one yet, so the container
from before this migration runs on as it did.

The table is written out as one CREATE TABLE, for 0006's reasons. It has no
SQLAlchemy model, as `chat_messages` and the other two audit tables have none:
a model with a foreign key to `chat_messages` would break the master key
rotation. migrations/env.py and tests/test_tenancy_db.py leave it out of the
autogenerate comparison.

A row belongs to one message: `chat_message_id` is unique, and its foreign key
cascades, so deleting a message deletes its row. The tenant's and the channel's
restrict, as every other foreign key does. `storage_name` is unique too, fixed
when the row is registered. It and `meta_media_id` are ascii and compared by
byte: two names apart only in case are two files. `status` has no default: the
writer says which. `attempts` starts at 0. The two indexes on `status` find the
rows due for another try and the rows past their time.

`created_at` and the other moments have no database default: the writer gives
them, by the rule in `services/clock.py`.

Run again after failing part way, it carries on: the table, once
information_schema shows it, is not built again. A failing step raises
`MessageMediaMigrationError` naming the step, the exception's type and MySQL's
error number, and nothing else, as 0006 does.

Downgrading drops this table and nothing else. The record of where each
original is goes with it, so it is for CI and development databases only.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-25
"""
from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
# Names the program makes and Meta's ids: compared by byte, case and all.
ASCII = "CHARACTER SET ascii COLLATE ascii_bin"

MEDIA = "message_media"

CREATE_TABLE = f"""
CREATE TABLE {MEDIA} (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tenant_id BIGINT UNSIGNED NOT NULL,
    channel_id BIGINT UNSIGNED NOT NULL,
    chat_message_id BIGINT UNSIGNED NOT NULL,
    kind VARCHAR(16) NOT NULL,
    mime_type VARCHAR(127) NOT NULL,
    filename VARCHAR(255) NULL,
    bytes BIGINT UNSIGNED NULL,
    storage_name VARCHAR(64) {ASCII} NOT NULL,
    meta_media_id VARCHAR(255) {ASCII} NOT NULL,
    status VARCHAR(16) NOT NULL,
    attempts INT UNSIGNED NOT NULL DEFAULT 0,
    next_try_at DATETIME(3) NULL,
    created_at DATETIME(3) NOT NULL,
    stored_at DATETIME(3) NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_{MEDIA}_chat_message_id UNIQUE (chat_message_id),
    CONSTRAINT uq_{MEDIA}_storage_name UNIQUE (storage_name),
    INDEX idx_{MEDIA}_status_next_try_at (status, next_try_at),
    INDEX idx_{MEDIA}_status_created_at (status, created_at),
    INDEX idx_{MEDIA}_tenant_id (tenant_id),
    INDEX idx_{MEDIA}_channel_id (channel_id),
    CONSTRAINT fk_{MEDIA}_tenant_id FOREIGN KEY (tenant_id)
        REFERENCES tenant (id) ON DELETE RESTRICT,
    CONSTRAINT fk_{MEDIA}_channel_id FOREIGN KEY (channel_id)
        REFERENCES channel (id) ON DELETE RESTRICT,
    CONSTRAINT fk_{MEDIA}_chat_message_id FOREIGN KEY (chat_message_id)
        REFERENCES chat_messages (id) ON DELETE CASCADE,
    CONSTRAINT ck_{MEDIA}_kind CHECK (kind IN ('image', 'video', 'audio', 'document', 'sticker')),
    CONSTRAINT ck_{MEDIA}_status CHECK (
        status IN ('pending', 'stored', 'failed', 'too_large', 'expired')
    )
) {TABLE_OPTIONS}
"""


class MessageMediaMigrationError(RuntimeError):
    """A step of this migration failed: which, the exception's type, MySQL's error number."""


@contextmanager
def _step(name: str) -> Iterator[None]:
    try:
        yield
    except Exception as error:
        cause = getattr(error, "orig", None) or error
        args = getattr(cause, "args", ())
        code = args[0] if args and isinstance(args[0], int) else None
        raise MessageMediaMigrationError(
            f"migration 0012 failed at {name}: {type(cause).__name__}, MySQL error {code}"
        ) from None


def _execute(sql: str, **params):
    return op.get_bind().execute(sa.text(sql), params)


def _has_table(table: str) -> bool:
    return bool(
        _execute(
            "SELECT COUNT(*) FROM information_schema.TABLES"
            " WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :table",
            table=table,
        ).scalar()
    )


def upgrade() -> None:
    with _step(f"create table {MEDIA}"):
        if not _has_table(MEDIA):
            _execute(CREATE_TABLE)


def downgrade() -> None:
    # For CI and development databases only: the record of the originals goes
    # with the table. Every table from before 0012 stays as it is.
    with _step(f"drop table {MEDIA}"):
        if _has_table(MEDIA):
            _execute(f"DROP TABLE {MEDIA}")
