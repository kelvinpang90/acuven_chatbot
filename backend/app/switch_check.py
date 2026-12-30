"""The deploy's check before it switches containers.

Run by deploy/check.sh as `python -m app.switch_check`, in a one-off container
of the image about to be started, on every deploy: after the migrations, or in
their place when the Deploy workflow is run by hand with its `migrate` input
off. It exits non-zero, and the deploy stops before `up -d`, unless this image
would start on the database as it is:

- the app's own startup checks, as the lifespan runs them (`app.main`): the
  instance, the database's instance record, the bots, and with AI_HUB_ENABLED
  on, the standard interface's configuration (DESIGN_AI_INTERFACE.md 3.2,
  K-2), which the lifespan refuses too, and with BUSINESS_SYSTEMS_ENABLED on,
  WEB_CHAT_ENABLED, CHATBOT_SECRETS_KEY and REDIS_URL
  (DESIGN_INTEGRATION.md 15.11), refused there as well;
- with BUSINESS_SYSTEMS_ENABLED on, right after those, that every integration
  key not revoked and every channel's identity key opens, which the lifespan
  does not ask: one bad row must not keep the service down after a restart,
  but it does stop the deploy, naming the table and the row;
- before the database's own two, where the migrations have taken it. A
  revision this image does not know is what `migrate` is turned off for: a
  rollback to a commit older than the schema. Its head is a database with
  nothing left to migrate. Any other revision of its own is a database the
  migrations have not reached, which the switch would run unmigrated: refused,
  and the deploy is to be run again with `migrate` on;
- and, after those, the usage report's configuration, which the lifespan
  does not refuse: there one set wrongly only leaves the report off and says so
  in the log (DESIGN_BILLING_USAGE.md B-7). Here it stops the deploy, naming
  what to fix, and the running container goes on serving;
- with MEDIA_STORE_ENABLED on, that MEDIA_DIR is there and a file can be
  written in it (CHAT-TASK-147): a volume not mounted stops the deploy;
- last, that a channel answered from the phone app, and answering everyone, has
  a number and a template to tell a colleague that a customer waits
  (DESIGN_WAITING_NOTICE.md). The lifespan does not refuse it either.

Nothing is written but that one trial file under MEDIA_DIR, deleted at once,
and nothing is started beyond the reads: no billing client, no outbox opened
or made, no thread fetching originals or manifests.
"""
from __future__ import annotations

import sys
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from app import instance, main
from app.config import settings
from app.integrations import refresh as business_systems
from app.services import ai_client, message_media, person_notice, usage_report
from app.tenancy import db

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def image_migrations() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))


def check_revision(url: str | None, script: ScriptDirectory) -> str:
    """The database's revision, if this image may run on it unmigrated; else InstanceError."""
    engine = db.engine_from_url(
        url, feature="the switch check", read_timeout=db.CHECK_READ_TIMEOUT_SECONDS
    )
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
    except sa.exc.SQLAlchemyError as error:
        raise db.InstanceError(
            f"cannot read the migrations' revision from the database {db.URL_VAR} names "
            f"({type(error).__name__}); not switching"
        ) from error
    finally:
        engine.dispose()
    if current is None:
        raise db.InstanceError(
            "this database has no migration revision recorded: the migrations have never run "
            "against it; run the deploy again with migrate on"
        )
    # By membership: `get_revision` takes a prefix of a known one as that one,
    # and reports one it lacks as a CommandError like any other.
    if current not in {revision.revision for revision in script.walk_revisions()}:
        # Newer than this image: the rollback `migrate` off is for.
        return current
    heads = script.get_heads()
    if current not in heads:
        raise db.InstanceError(
            f"this database is at migration {current} and this image's migrations go on to "
            f"{', '.join(heads)}: switching without migrating would run it on a database the "
            "migrations have not reached; run the deploy again with migrate on"
        )
    return current


def check(env: str) -> str:
    """The database's revision, if this image would start on it as it is; else the refusal."""
    instance.check(env, settings)
    # The revision first: a database never migrated is told to migrate, not
    # only that it has no instance record.
    revision = check_revision(settings.mysql_url, image_migrations())
    db.check_database(settings.mysql_url, env)
    main.check_bots(env)
    # Switched off, nothing; on, every rule of DESIGN_AI_INTERFACE.md 3.2,
    # the AI_HUB_TENANT_SLUG tenant read from the database included.
    ai_client.check_configuration(env)
    # Off, nothing; on, what the lifespan refuses, and then that every key not
    # revoked opens (DESIGN_INTEGRATION.md 15.11). No thread is started.
    business_systems.check_configuration()
    business_systems.check_keys()
    # The configuration only: no client, and no outbox opened or made, since
    # the running container still holds them.
    usage_report.check_configuration(env)
    # Off, nothing; on, MEDIA_DIR has to be a directory a file can be written
    # in (CHAT-TASK-147). The trial file is deleted at once.
    message_media.check_configuration()
    # A customer who asks for a person on a channel answered from the phone app
    # has to be told of to somebody (DESIGN_WAITING_NOTICE.md).
    person_notice.check_configuration()
    return revision


def run() -> int:
    try:
        revision = check(settings.chatbot_env)
    except (instance.InstanceError, main.BotsError) as error:
        print(f"the switch check refused: {error}", file=sys.stderr)
        return 1
    print(f"the switch check passed: the database is at migration {revision}")
    return 0


if __name__ == "__main__":
    sys.exit(run())
