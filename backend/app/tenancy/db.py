"""Connecting to the instance's MySQL, and checking it is this instance's.

`check_instance` is the rule of SCHEMA_PHASE0.md section 4.1 point 2, kept apart
from any connection so it can be tested without a database and shared: the
migrations call it before running anything, and the app's startup check,
`check_database`, calls the same function. The two callers differ only in what
a missing table means -- a database from before migration 0002 to the
migrations, a refusal to the app.

Every error here names what to fix and never the URL: it carries the password,
and these messages end up in CI and deploy logs.
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool

from app.services.mysql_url import dsn
from app.tenancy.models import INSTANCES, ChatbotInstance

ENV_VAR = "CHATBOT_ENV"
URL_VAR = "MYSQL_URL"
INSTANCE_TABLE = ChatbotInstance.__tablename__


class InstanceError(RuntimeError):
    """This process must not touch this database, and the message says why."""


def require_env(value: str | None) -> str:
    """`value` if it names an instance; otherwise InstanceError naming the variable."""
    if value not in INSTANCES:
        found = "not set" if value is None else f"{value!r}"
        raise InstanceError(f"{ENV_VAR} must be set to one of {', '.join(INSTANCES)}; it is {found}")
    return value


def check_instance(recorded: str | None, env: str) -> str:
    """`env`, if the database's instance record says the same; else InstanceError.

    `recorded` is the `env` of the database's `chatbot_instance` row, or None
    when the table has no row. Both a missing row and a different instance are
    refused: a table without its row was not written by migration 0002, and
    nothing can say which instance it belongs to.
    """
    if recorded is None:
        raise InstanceError(
            f"{INSTANCE_TABLE} has no row, so nothing says which instance this database "
            f"belongs to; refusing to use it as {ENV_VAR}={env}"
        )
    if recorded != env:
        raise InstanceError(
            f"this database belongs to the {recorded} instance but {ENV_VAR}={env}; "
            "refusing to use it (is the connection string the other instance's?)"
        )
    return env


def engine_from_url(url: str | None, *, feature: str) -> Engine:
    """An engine for a `mysql://` URL, parsed by the same `dsn` as the audit log.

    `dsn` is what decodes a percent-encoded password, so the URL never goes to
    SQLAlchemy's own parser. NullPool because the callers connect once or
    twice and exit.
    """
    if not url:
        raise InstanceError(f"{URL_VAR} must be set to the instance's database")
    kwargs = dsn(url, feature=feature)
    if kwargs is None:
        raise InstanceError(
            f"{URL_VAR} is not a usable mysql://user:password@host:port/database url"
        )
    # SQLAlchemy runs its own transactions; `dsn`'s autocommit suits the
    # hand-written stores, not this.
    kwargs["autocommit"] = False
    return sa.create_engine("mysql+pymysql://", connect_args=kwargs, poolclass=NullPool)


def has_instance_table(connection: Connection) -> bool:
    return sa.inspect(connection).has_table(INSTANCE_TABLE)


def recorded_env(connection: Connection) -> str | None:
    """The `env` of the instance record, or None when the table has no row."""
    return connection.execute(sa.select(ChatbotInstance.env)).scalars().first()


def check_database(url: str | None, env: str) -> str:
    """`env`, if the database at `url` is recorded as this instance's; else InstanceError.

    The app's startup check (CHAT-007): one read, before anything is served.
    The deploy migrates before it starts a container, so to the app a database
    without the table is one the migrations never ran against, and is refused.
    So is one that cannot be reached or read: nothing then says whose it is.
    """
    engine = engine_from_url(url, feature="the instance check")
    try:
        with engine.connect() as connection:
            if not has_instance_table(connection):
                raise InstanceError(
                    f"this database has no {INSTANCE_TABLE} table: the migrations have not run "
                    "against it (alembic upgrade head); refusing to start"
                )
            return check_instance(recorded_env(connection), env)
    except sa.exc.SQLAlchemyError as error:
        raise InstanceError(
            f"cannot read the instance record from the database {URL_VAR} names "
            f"({type(error).__name__}); refusing to start"
        ) from error
    finally:
        engine.dispose()
