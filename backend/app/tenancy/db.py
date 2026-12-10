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
# How long the startup check waits for each answer: two small reads on the same
# docker network.
CHECK_READ_TIMEOUT_SECONDS = 5.0
# The same bound for the app's own reads while it serves (CHAT-TASK-028): a bot
# looked up for a customer's message, never anything that may rightly take long.
RUNTIME_READ_TIMEOUT_SECONDS = 5.0

# The running app's engine, built on first use; see `runtime_engine`.
_runtime_engine: Engine | None = None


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


def engine_from_url(
    url: str | None, *, feature: str, read_timeout: float | None = None
) -> Engine:
    """An engine for a `mysql://` URL, parsed by the same `dsn` as the audit log.

    `dsn` is what decodes a percent-encoded password, so the URL never goes to
    SQLAlchemy's own parser. NullPool because the callers connect once or
    twice and exit. `read_timeout` bounds every answer from the server; the
    migrations leave it off, because a migration may rightly take long.
    """
    unusable = f"{URL_VAR} is not a usable mysql://user:password@host:port/database url"
    if not url:
        raise InstanceError(f"{URL_VAR} must be set to the instance's database")
    try:
        kwargs = dsn(url, feature=feature)
    except ValueError:
        # A password with a raw `/` in it puts its first half where the port
        # belongs, and the parser's error quotes it. `from None`: the cause
        # would be printed with this one.
        raise InstanceError(f"{unusable} (is the password percent-encoded?)") from None
    if kwargs is None:
        raise InstanceError(unusable)
    # SQLAlchemy runs its own transactions; `dsn`'s autocommit suits the
    # hand-written stores, not this.
    kwargs["autocommit"] = False
    if read_timeout is not None:
        kwargs["read_timeout"] = read_timeout
    # hide_parameters: SQLAlchemy reports a failed statement without the values
    # bound to it. A later data migration binds customers' numbers, and the
    # deploy's log is public. It does not cover MySQL's own message, which can
    # quote a value ("Duplicate entry '...'"): a migration that moves personal
    # data has to catch and reword its own errors.
    return sa.create_engine(
        "mysql+pymysql://", connect_args=kwargs, poolclass=NullPool, hide_parameters=True
    )


def runtime_engine() -> Engine:
    """The engine the running app reads its tenants' rows through, built once.

    Built from MYSQL_URL on the first call and kept; a build that fails (no URL,
    an unusable one) is not kept, so the next call tries again. Settings are
    read here rather than at import: the migrations import this module, and
    have no app settings to give it.
    """
    global _runtime_engine
    if _runtime_engine is None:
        from app.config import settings

        _runtime_engine = engine_from_url(
            settings.mysql_url, feature="the tenants' bots", read_timeout=RUNTIME_READ_TIMEOUT_SECONDS
        )
    return _runtime_engine


def drop_runtime_engine() -> None:
    """Forget the runtime engine, so the next `runtime_engine` builds it anew (for tests)."""
    global _runtime_engine
    if _runtime_engine is not None:
        _runtime_engine.dispose()
    _runtime_engine = None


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
    That includes a server that takes the connection and then says nothing --
    without a read timeout the process would wait on it for ever, up but not
    serving, where a refusal lets the container's restart policy try again.
    """
    engine = engine_from_url(
        url, feature="the instance check", read_timeout=CHECK_READ_TIMEOUT_SECONDS
    )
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
