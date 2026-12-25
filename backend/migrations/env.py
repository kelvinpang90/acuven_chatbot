"""Runs the migrations against MYSQL_URL, after SCHEMA_PHASE0.md section 4.1's checks.

Both checks come before the first statement that could change anything:

1. CHATBOT_ENV must name an instance, or not one migration runs -- not even
   0001, which would leave a database Alembic calls its own with nothing to
   say whose it is.
2. Once the database has a `chatbot_instance` table, its row has to name the
   same instance. A deployment pointed at the other instance's database by a
   wrong connection string stops here. A database without the table is one from
   before migration 0002, with nothing yet to check against.

Online only: the check needs the database, and a SQL script would skip it.
"""
import os
from logging.config import fileConfig

from alembic import context

from app.tenancy import db
from app.tenancy.models import Base

config = context.config

# Configured when run from the command line. A caller in the same process (the
# tests) sets `configure_logger` off, because fileConfig replaces the root
# logger's handlers and level; and in any case it must not switch off the
# loggers that already exist.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# The models describe the tenant tables; the audit tables are the migrations'
# (0001 and 0003), and so is 0012's `message_media`, whose foreign key to
# `chat_messages` no model can carry. None is modelled, so autogenerate must
# not offer to drop them.
target_metadata = Base.metadata
UNMODELLED_TABLES = frozenset({"chat_messages", "tool_calls", "model_usage", "message_media"})


def include_name(name, type_, parent_names) -> bool:
    return not (type_ == "table" and name in UNMODELLED_TABLES)


def run_migrations_online() -> None:
    env = db.require_env(os.environ.get(db.ENV_VAR))
    engine = db.engine_from_url(os.environ.get(db.URL_VAR), feature="the migrations")
    try:
        # A connection of its own, closed before the migrations start, so the
        # read leaves no transaction open for Alembic to mistake for the caller's.
        with engine.connect() as connection:
            if db.has_instance_table(connection):
                db.check_instance(db.recorded_env(connection), env)
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                include_name=include_name,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise db.InstanceError(
        "offline (--sql) migrations are not supported: the instance check needs the database"
    )
run_migrations_online()
