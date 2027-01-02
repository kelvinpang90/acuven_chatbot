"""The business systems' switch, their manifests fetched every hour, and the checks before they run.

CHAT-TASK-191. DESIGN_INTEGRATION.md 3.2 (I-4, I-10) and 15.11. While
BUSINESS_SYSTEMS_ENABLED is off the checks read no other setting and no
table, and no manifest is fetched; the cards are cleared all the same
whenever the web chat window is on (CHAT-TASK-237, DESIGN_CONTACT_FORM.md 7
and 12.9): contact details already filled in are deleted with the switch off.

The checks: `check_configuration`, run by the lifespan and by the deploy's
switch check alike, refuses the switch on without WEB_CHAT_ENABLED, without a
CHATBOT_SECRETS_KEY that is set and well formed, or without REDIS_URL: a
member's token used once and a callback replayed are both told only by Redis.
`check_keys`, the switch check's alone, refuses a key that does not open --
any integration key not revoked, any channel's identity key -- naming its
table, column and row. The lifespan does not ask that: one bad row must not
keep the whole customer service down after a restart. Both refuse with
InstanceError, naming what is missing, never a value.

The thread: `start` runs it while WEB_CHAT_ENABLED is on, the switch or not;
with the web chat off there is none, and the cards wait until it is on again.
With the switch on, it looks every `INTERVAL_SECONDS`, the first time at once,
for the integrations due -- the tenant active, the integration enabled, and
never checked or last checked `DUE_AFTER` ago or more -- and fetches their
manifests one at a time with app.integrations.service's `fetch_manifest`,
which stores what came and logs it. One failing or raising does not keep the
next from being fetched. What is due is read off the database's check times,
so a restart does not fetch them all again at once, and the two containers of
a deploy only now and then fetch one twice. `stop` waits at most
`STOP_SECONDS`.

Each round first clears the cards no one looks at any more (CHAT-TASK-195,
15.13), the switch or not: `clean_cards` finds them with
app.integrations.actions' `cards_to_clear` and clears each by its primary key
in a transaction of its own, run again once on a deadlock: a `draft` or
`form` at its expiry becomes `expired`, a form's contact details deleted with
it, and an `unknown` 23 hours after it was first sent has its input and
preview token emptied. It needs no key and no other setting. One failing is
logged and the next is cleared; cleaning failing does not keep the manifests
from being fetched, nor the next round from cleaning.

Logged: an integration's or a card's id and an error's type, nothing else.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.config import settings
from app.integrations import actions
from app.integrations import service as integrations
from app.tenancy import db as tenancy_db
from app.tenancy import vault
from app.tenancy.models import IDENTITY_KEY_COLUMNS, REVOKED, Channel, Integration, IntegrationKey, Tenant

logger = logging.getLogger(__name__)

SWITCH_VAR = "BUSINESS_SYSTEMS_ENABLED"
TENANT = Tenant.__table__
INTEGRATION = Integration.__table__
KEY = IntegrationKey.__table__
CHANNEL = Channel.__table__
ACTIVE = "active"

INTERVAL_SECONDS = 5 * 60.0
DUE_AFTER = timedelta(hours=1)
STOP_SECONDS = 5.0

# Replaced by the tests: the moment a round looks from.
clock = datetime.now


# -- the checks -----------------------------------------------------------------------------


def check_configuration() -> None:
    """Off, nothing; on, InstanceError unless WEB_CHAT_ENABLED, CHATBOT_SECRETS_KEY and REDIS_URL are fit."""
    if not settings.business_systems_enabled:
        return
    missing = []
    if not settings.web_chat_enabled:
        missing.append("WEB_CHAT_ENABLED is off: a business system's cards are shown in the web chat window")
    try:
        vault.load_keys()
    except vault.KeyConfigError as error:
        missing.append(f"{error}: the integrations' keys are sealed with it")
    if not settings.redis_url.strip():
        missing.append("REDIS_URL is not set: a member's token used once and a callback replayed are told only by Redis")
    if missing:
        raise tenancy_db.InstanceError(f"{SWITCH_VAR} is on but " + "; ".join(missing))


def _opens(sealed: bytes, table: str, column: str) -> bool:
    try:
        vault.decrypt(bytes(sealed), table=table, column=column)
    except vault.VaultError:
        return False
    return True


def unreadable_keys(connection: Connection) -> list[str]:
    """Each key not revoked that the configured keys do not open, as `table.column of the row id=N`."""
    found = []
    column = KEY.c.secret_enc
    rows = connection.execute(
        sa.select(KEY.c.id, column).where(KEY.c.status != REVOKED, column.is_not(None)).order_by(KEY.c.id)
    )
    for row in rows:
        if not _opens(row.secret_enc, KEY.name, column.name):
            found.append(f"{KEY.name}.{column.name} of the row id={row.id}")
    columns = [CHANNEL.c[name] for name in IDENTITY_KEY_COLUMNS]
    rows = connection.execute(
        sa.select(CHANNEL.c.id, *columns).where(sa.or_(*(c.is_not(None) for c in columns))).order_by(CHANNEL.c.id)
    )
    for row in rows:
        for identity in columns:
            sealed = row._mapping[identity]
            if sealed is not None and not _opens(sealed, CHANNEL.name, identity.name):
                found.append(f"{CHANNEL.name}.{identity.name} of the row id={row.id}")
    return found


def check_keys() -> None:
    """Off, nothing; on, InstanceError naming each key not revoked that does not open. For the switch check only.

    Its own engine, closed after, as `check_database`'s.
    """
    if not settings.business_systems_enabled:
        return
    engine = tenancy_db.engine_from_url(
        settings.mysql_url, feature="the business systems' key check", read_timeout=tenancy_db.CHECK_READ_TIMEOUT_SECONDS
    )
    try:
        with engine.connect() as connection:
            unreadable = unreadable_keys(connection)
    except sa.exc.SQLAlchemyError as error:
        raise tenancy_db.InstanceError(
            f"cannot read the keys from the database {tenancy_db.URL_VAR} names ({type(error).__name__})"
        ) from error
    finally:
        engine.dispose()
    if unreadable:
        raise tenancy_db.InstanceError(
            f"{SWITCH_VAR} is on and these keys cannot be opened with the configured keys: "
            f"{'; '.join(unreadable)}. Check {vault.KEY_VAR} and {vault.PREVIOUS_KEY_VAR}, or revoke the key"
        )


# -- fetching what is due -------------------------------------------------------------------


def due(connection: Connection, now: datetime) -> list[int]:
    """The integrations whose manifest is due at `now`, never checked first, then the longest ago."""
    checked = INTEGRATION.c.checked_at
    return list(
        connection.execute(
            sa.select(INTEGRATION.c.id)
            .join(TENANT, TENANT.c.id == INTEGRATION.c.tenant_id)
            .where(
                TENANT.c.status == ACTIVE,
                INTEGRATION.c.status == ACTIVE,
                sa.or_(checked.is_(None), checked <= now - DUE_AFTER),
            )
            .order_by(checked, INTEGRATION.c.id)
        ).scalars()
    )


def refresh_due(engine: Engine, now: datetime, stopping: threading.Event | None = None) -> Sequence[int]:
    """Fetch each manifest due at `now`, one at a time; the integrations tried, in order.

    One raising is logged and the next is fetched all the same. Between two,
    `stopping` set ends the round. A database that cannot be read for what is
    due is raised.
    """
    with engine.connect() as connection:
        found = due(connection, now)
    tried = []
    for integration_id in found:
        if stopping is not None and stopping.is_set():
            break
        tried.append(integration_id)
        try:
            integrations.fetch_manifest(engine, integration_id)
        except Exception as error:  # the next one is fetched all the same
            logger.error("integration %s: fetching its manifest failed (%s)", integration_id, type(error).__name__)
    return tried


# -- clearing the cards no one looks at ----------------------------------------------------


def clean_cards(engine: Engine, now: datetime, stopping: threading.Event | None = None) -> Sequence[int]:
    """Clear each card `cards_to_clear` finds at `now`, one row per transaction; the cards cleared, in order.

    A card no longer what it was found as is left, and not counted. One
    raising is logged and the next is cleared all the same. Between two,
    `stopping` set ends it. A database that cannot be read for the cards is raised.
    """
    with engine.connect() as connection:
        found = actions.cards_to_clear(connection, now)
    cleared = []
    for action_id in found:
        if stopping is not None and stopping.is_set():
            break
        try:
            if integrations._transaction(engine, lambda connection: actions.clear_card(connection, action_id, now)):
                cleared.append(action_id)
        except Exception as error:  # the next one is cleared all the same
            logger.error("business action %s: clearing it failed (%s)", action_id, type(error).__name__)
    return cleared


# -- the thread -----------------------------------------------------------------------------

_thread_lock = threading.Lock()
_thread: threading.Thread | None = None
_stopping = threading.Event()


def _run(stopping: threading.Event, fetching: bool) -> None:
    while not stopping.is_set():
        now = clock()
        try:
            clean_cards(tenancy_db.runtime_engine(), now, stopping)
        except Exception as error:  # the manifests are fetched all the same, and the next round cleans again
            logger.error("Clearing the cards no one looks at failed (%s)", type(error).__name__)
        if fetching:
            try:
                refresh_due(tenancy_db.runtime_engine(), now, stopping)
            except Exception as error:  # the next round tries again
                logger.error("Looking for the manifests due failed (%s)", type(error).__name__)
        stopping.wait(INTERVAL_SECONDS)


def start() -> threading.Thread | None:
    """The thread, started when WEB_CHAT_ENABLED is on and none runs; None when it is off.

    It clears the cards every round; it fetches the manifests only when
    BUSINESS_SYSTEMS_ENABLED is on, as read now.
    """
    global _thread, _stopping
    if not settings.web_chat_enabled:
        return None
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        _stopping = threading.Event()
        _thread = threading.Thread(
            target=_run, args=(_stopping, settings.business_systems_enabled), name="business-systems", daemon=True
        )
        _thread.start()
        return _thread


def stop() -> None:
    """Stop the thread after the card it is clearing or the manifest it is fetching; waits at most STOP_SECONDS."""
    global _thread
    with _thread_lock:
        thread, _thread = _thread, None
        _stopping.set()
    if thread is not None:
        thread.join(STOP_SECONDS)
