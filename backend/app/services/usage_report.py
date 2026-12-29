"""Each model call's tokens, reported to ai_billing_hub (DESIGN_BILLING_USAGE.md sections 3 and 4).

Through the hub's own client, `acuven_billing_client` (B-1), which keeps what
is to be sent in a SQLite outbox, sends it, retries and signs. Three functions
for the service, none of which ever raises: `start`, `record_model_call` and
`stop`. A fourth, `check_configuration`, is for the switch check before a
deploy, and raises InstanceError.

Two promises:

1. Nothing here makes a customer wait (B-8). `record_model_call` puts one call
   on a queue in memory and returns; it never touches the disk. A full queue
   drops the call and says so.
2. One client, on one thread. The writer thread builds the client, writes every
   call, reads its health and closes it; nothing else touches it. The outbox
   is one process's at a time, and the client keeps a connection per thread
   that writes to it and never gives it back. A `start` while the last run's
   thread is still finishing starts nothing, so there are never two.

Switched off, or configured wrongly, nothing is built and nothing is sent, and
the service answers as before (B-6, B-7): `start` says why in one line of log.
So does AI_HUB_ENABLED being anything but off: the standard interface records
each call itself (DESIGN_AI_INTERFACE.md 3.2).
It does not read the database; whether BILLING_TENANT_SLUG's tenant exists is
the switch check's to say, before the deploy (4.3).

On the production instance only the BILLING_TENANT_SLUG tenant's calls are
reported, by the turn's channel -- not the audit turn, which two of the three
classify entries are outside of (4.1). A call on another tenant's channel, or
on none, is dropped and logged. The demo instance reports everything.

No line of log and no error here carries the API key, the signing secret, a
customer's number or what anyone wrote. The client's config object prints its
API key, so it is never logged; `from_env`'s ValueError names variables only.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import sqlalchemy as sa
from acuven_billing_client import BillingClient, BillingClientConfig

from app.config import settings
from app.services import audit
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tenancy.db import InstanceError
from app.tenancy.models import Tenant

logger = logging.getLogger(__name__)

SWITCH_VAR = "BILLING_REPORT_ENABLED"
SLUG_VAR = "BILLING_TENANT_SLUG"
OUTBOX_VAR = "ACUVEN_BILLING_OUTBOX_PATH"
AI_HUB_VAR = "AI_HUB_ENABLED"

# The instances, spelt here: app.instance imports the routers, which will import this.
DEMO = "demo"
PRODUCTION = "production"
# What a call was for, and the feature it is reported under: the prefix, a dot, the kind (Q-23).
KINDS = ("reply", "classify")
FEATURES = {DEMO: "industry_demo", PRODUCTION: "customer_service"}

QUEUE_SIZE = 1000
# `stop` waits this long in all for the queue to be written and the client
# closed, of which the client's own close has three.
STOP_SECONDS = 8.0
CLOSE_SECONDS = 3.0
# The client's health is read once the run is this old, then this often. Its
# first reconciliation is at once, so by then a healthy client is OK.
HEALTH_EVERY_SECONDS = 60.0
# A client that stays unhealthy is said again this often.
ALERT_EVERY_SECONDS = 600.0
# How long the writer waits on an empty queue before looking at the clock.
POLL_SECONDS = 1.0

OK = "OK"
P1 = "P1"

# Swapped out by tests: the network and the clock are the client's to be given.
_client_factory = BillingClient
_now = time.monotonic

# Put on the queue by `stop`, so a writer waiting on it looks up at once.
_WAKE = object()


@dataclass(eq=False)
class _Run:
    """One `start`: its queue, its writer and what its calls are filed under."""

    config: BillingClientConfig = field(repr=False)
    feature: str
    # The one tenant reported on production; None on the demo instance.
    tenant_slug: str | None
    started: float
    queue: queue.Queue = field(default_factory=lambda: queue.Queue(QUEUE_SIZE))
    stopping: threading.Event = field(default_factory=threading.Event)
    accepting: bool = True
    thread: threading.Thread | None = None


_run: _Run | None = None


def _switched_on() -> bool:
    """Whether BILLING_REPORT_ENABLED says on; ValueError when it says neither."""
    value = settings.billing_report_enabled.strip()
    if value == "true":
        return True
    if value in ("", "false"):
        return False
    raise ValueError(f"{SWITCH_VAR} must be true, false or empty")


def _config(env: str) -> BillingClientConfig:
    """The client's config, if everything a switched-on run needs is set; else InstanceError."""
    try:
        config = BillingClientConfig.from_env()
    except ValueError as error:
        # Its message names the variable, never the value.
        raise InstanceError(f"the billing client's settings are not valid: {error}") from None
    except Exception as error:
        raise InstanceError(f"the billing client's settings cannot be read ({type(error).__name__})") from None
    folder = os.path.dirname(os.environ.get(OUTBOX_VAR, "")) or "."
    if not os.path.isdir(folder):
        raise InstanceError(f"the folder {OUTBOX_VAR} is in does not exist")
    if env == PRODUCTION and not settings.billing_tenant_slug.strip():
        raise InstanceError(f"{SLUG_VAR} must be set on the production instance when {SWITCH_VAR} is true")
    return config


def start() -> None:
    """Start the writer if the switch is on and everything it needs is set. Never raises."""
    global _run
    try:
        run = _run
        if run is not None and run.thread.is_alive():
            if not run.accepting:
                logger.error(
                    "usage report: the last run has not finished stopping; this one stays off, "
                    "so that there is only ever one client"
                )
            return
        try:
            if not _switched_on():
                logger.info("usage report off")
                return
        except ValueError as error:
            logger.error("usage report: %s; it stays off", error)
            return
        # The standard interface records each call itself: both on would bill
        # it twice (DESIGN_AI_INTERFACE.md 3.2). Written wrong counts as on here.
        if settings.ai_hub_enabled.strip() not in ("", "false"):
            logger.error(
                "usage report: %s is not off, and the AI hub's interface records each call itself; it stays off",
                AI_HUB_VAR,
            )
            return
        env = settings.chatbot_env
        if env not in FEATURES:
            logger.error("usage report: CHATBOT_ENV names no instance; it stays off")
            return
        run = _Run(
            config=_config(env),
            feature=FEATURES[env],
            tenant_slug=settings.billing_tenant_slug if env == PRODUCTION else None,
            started=_now(),
        )
        run.thread = threading.Thread(target=_write_all, args=(run,), name="usage-report", daemon=True)
        _run = run
        try:
            run.thread.start()
        except Exception:
            run.accepting = False
            raise
        logger.info("usage report on, filed under %s", run.feature)
    except InstanceError as error:
        logger.error("usage report: %s; it stays off", error)
    except Exception as error:
        logger.error("usage report: could not start (%s); it stays off", type(error).__name__)


def record_model_call(*, kind: str, model: str, request_id: str, tokens: dict[str, int]) -> None:
    """Queue one model call: `kind` is reply or classify, `tokens` `cost.usage_tokens`'s four. Never raises.

    Does nothing when not started. The moment is now, as it is queued; the
    conversation is the audit turn's, and left out outside one.
    """
    run = _run
    if run is None or not run.accepting:
        return
    try:
        if kind not in KINDS:
            logger.error("usage report: dropped a call of no known kind")
            return
        if run.tenant_slug is not None:
            channel = resolve.turn_channel()
            if channel is None or channel.tenant_slug != run.tenant_slug:
                logger.error("usage report: dropped a %s call not on a channel of the %s tenant", kind, SLUG_VAR)
                return
        call = {
            "provider": "anthropic",
            "usage_type": "LLM_TOKEN",
            "model": model,
            "input_tokens": tokens["input"],
            "output_tokens": tokens["output"],
            "cache_creation_input_tokens": tokens["cache_write"],
            "cache_read_input_tokens": tokens["cache_read"],
            "request_id": request_id,
            "feature": f"{run.feature}.{kind}",
            "occurred_at": datetime.now(timezone.utc),
        }
        turn = audit.current()
        if turn is not None and turn.conversation_id:
            call["conversation_id"] = turn.conversation_id
        run.queue.put_nowait(call)
    except queue.Full:
        logger.error("usage report: %d calls are waiting to be written already; dropped this %s call", QUEUE_SIZE, kind)
    except Exception as error:
        logger.error("usage report: could not queue a %s call (%s)", kind, type(error).__name__)


def stop() -> None:
    """Take no more calls, write those queued and close the client, waiting at most `STOP_SECONDS`. Never raises.

    Does nothing when not started. What the client has written stays in the
    outbox, and the next start sends it.
    """
    run = _run
    if run is None or run.stopping.is_set():
        return
    try:
        run.accepting = False
        run.stopping.set()
        # Only a live writer takes the wake-up; one whose client could not be
        # built has ended, and the wake-up would stay queued as if a call.
        if run.thread.is_alive():
            try:
                run.queue.put_nowait(_WAKE)
            except queue.Full:
                pass
        run.thread.join(STOP_SECONDS)
        if run.thread.is_alive():
            logger.error(
                "usage report: the writer did not finish within %.0f seconds; not waiting for it, "
                "and the calls still queued may be lost",
                STOP_SECONDS,
            )
    except Exception as error:
        logger.error("usage report: could not stop cleanly (%s)", type(error).__name__)


def _write_all(run: _Run) -> None:
    """The writer: the only thread that touches the client, from building it to closing it."""
    client = None
    try:
        client = _client_factory(run.config)
        client.start()
    except Exception as error:
        run.accepting = False
        logger.error(
            "usage report: the billing client could not be started (%s); nothing is reported until the next start",
            type(error).__name__,
        )
        if client is not None:
            _close(client)
        return
    health = _Health()
    next_check = run.started + HEALTH_EVERY_SECONDS
    while True:
        try:
            call = run.queue.get_nowait() if run.stopping.is_set() else run.queue.get(timeout=POLL_SECONDS)
        except queue.Empty:
            if run.stopping.is_set():
                break
            call = None
        if call is not None and call is not _WAKE:
            _write(client, call)
        # Every round, so a queue that never empties does not keep the health unread.
        if _now() >= next_check:
            health.check(client)
            next_check = _now() + HEALTH_EVERY_SECONDS
    _close(client)


def _write(client: BillingClient, call: dict) -> None:
    try:
        client.record_llm_usage(**call)
    except ValueError as error:
        # The values are the call's own: a model, an id, counts, a moment.
        logger.error("usage report: the billing client refused a %s call: %s", call["feature"], error)
    except Exception as error:
        logger.error("usage report: a %s call was not written (%s)", call["feature"], type(error).__name__)


def _close(client: BillingClient) -> None:
    try:
        client.close(CLOSE_SECONDS)
    except Exception as error:
        logger.error("usage report: the billing client did not close cleanly (%s)", type(error).__name__)


class _Health:
    """Says the client is unhealthy: at once, then every ten minutes, then once when it is OK again.

    At once again when it gets worse, P2 to P1. Logs only, as the CRM push's
    alarm does (4.5). The health is counts, seconds and flags: nobody's words.
    """

    def __init__(self) -> None:
        self.level = OK
        self.said_at: float | None = None

    def check(self, client: BillingClient) -> None:
        try:
            report = client.health()
            level = report.get("level")
        except Exception as error:
            report, level = {"unreadable": type(error).__name__}, P1
        now = _now()
        if level == OK:
            if self.level != OK:
                logger.info("usage report: the billing client is healthy again")
            self.level, self.said_at = OK, None
            return
        worse = self.level == OK or (level == P1 and self.level != P1)
        if worse or now - self.said_at >= ALERT_EVERY_SECONDS:
            logger.error("usage report: the billing client's health is %s: %s", level, report)
            self.said_at = now
        self.level = level


def check_configuration(env: str) -> None:
    """Nothing, if a run of instance `env` would start as configured; else InstanceError saying what to fix.

    For the switch check before a deploy. Switched off passes. It builds no
    client and opens or makes no outbox or lock file: the running container
    still holds them. On production the BILLING_TENANT_SLUG tenant must be in
    the database, disabled or not, compared letter for letter in Python: the
    column's collation ignores case and trailing spaces, and a slug that only
    SQL's `=` matches is one no channel's tenant ever equals.
    """
    try:
        if not _switched_on():
            return
    except ValueError as error:
        raise InstanceError(str(error)) from None
    _config(env)
    if env == PRODUCTION:
        _check_tenant(settings.billing_tenant_slug)


def _check_tenant(slug: str) -> None:
    """Nothing if a tenant's slug is exactly `slug`; else InstanceError. Its own engine, closed after, as `check_database`'s."""
    engine = tenancy_db.engine_from_url(
        settings.mysql_url, feature="the billing check", read_timeout=tenancy_db.CHECK_READ_TIMEOUT_SECONDS
    )
    try:
        with engine.connect() as connection:
            slugs = connection.execute(sa.select(Tenant.slug)).scalars().all()
    except sa.exc.SQLAlchemyError as error:
        raise InstanceError(
            f"cannot read the tenants from the database {tenancy_db.URL_VAR} names ({type(error).__name__})"
        ) from None
    finally:
        engine.dispose()
    if not any(found == slug for found in slugs):
        raise InstanceError(f"{SLUG_VAR} names no tenant in this instance's database, compared letter for letter")


def reset() -> None:
    """Forget the last run. Tests."""
    global _run
    _run = None
