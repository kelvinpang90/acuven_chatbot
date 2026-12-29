"""The model's clients, direct to Anthropic or through ai_billing_hub's standard interface (DESIGN_AI_INTERFACE.md 3 and 4.1).

One switch, AI_HUB_ENABLED, text on purpose: a bool setting written wrong
stops the whole process at import. `enabled` reads it and never raises; a
switch written wrong reads as off there, and fails `check_configuration`,
which the lifespan and the switch check both run (K-2).

- `client` builds the SDK's client. Off, exactly as the callers build theirs
  today: Anthropic's key, and the timeout and retries only when given. On, the
  interface's address, its key in `api_key` (it reads X-Api-Key only, never
  Authorization), the client id on every request, and, unless given, a read
  timeout of 100 seconds and the SDK's own retries. It never raises: the
  clients are built when their modules are imported, before any check runs.
- `call_options` is what each call adds to the SDK's: nothing when off; on,
  the feature and the conversation's headers. On the production instance a
  turn not on a channel of AI_HUB_TENANT_SLUG's tenant is NoKeyForTenant, and
  the model is not called with this key.
- `FAILURES` is what a caller catches, and `blocked` says whether one of them
  is the interface saying the AI service is stopped.

No error and no line of log here carries a key, the address or the client id.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

import anthropic
import httpx
import sqlalchemy as sa

from app.config import settings
from app.services import audit
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tenancy.db import InstanceError
from app.tenancy.models import Tenant

SWITCH_VAR = "AI_HUB_ENABLED"
URL_VAR = "AI_HUB_BASE_URL"
CLIENT_ID_VAR = "AI_HUB_CLIENT_ID"
KEY_VAR = "AI_HUB_API_KEY"
SLUG_VAR = "AI_HUB_TENANT_SLUG"

# The instances, spelt here as usage_report spells them: app.instance imports
# the routers, which will import this.
DEMO = "demo"
PRODUCTION = "production"
# What a call is for, and the feature it is sent under: the prefix, a dot, the kind.
KINDS = ("reply", "classify")
FEATURES = {DEMO: "industry_demo", PRODUCTION: "customer_service"}

CLIENT_ID_HEADER = "X-Acuven-Client-Id"
FEATURE_HEADER = "X-Acuven-Feature"
CONVERSATION_HEADER = "X-Acuven-Conversation-Id"

# Switched on and given no timeout. Not to be shortened while the SDK retries:
# a read that gives up before the interface does sends the same call again,
# and it is charged again (4.1).
READ_TIMEOUT_SECONDS = 100.0
CONNECT_TIMEOUT_SECONDS = 5.0

# Where a switched-on client points when AI_HUB_BASE_URL is one the check
# refuses, empty included: `.invalid` never resolves, so nothing is sent
# anywhere, and building the client cannot fail on the address.
UNUSABLE_URL = "http://ai-hub-base-url-not-usable.invalid/anthropic"

# The one code the interface stops a project's AI with (4.2); not its 403.
BLOCKED_CODE = "AI_SERVICE_BLOCKED"


class NoKeyForTenant(Exception):
    """This turn's channel is not one of AI_HUB_TENANT_SLUG's tenant, or there is none: the key is not for it."""


# What a caller of the model catches: the SDK's errors, after its retries, and
# the key not being this turn's to use (4.2).
FAILURES = (anthropic.APIError, NoKeyForTenant)


def _switched_on() -> bool:
    """Whether AI_HUB_ENABLED says on; ValueError when it says neither."""
    value = settings.ai_hub_enabled.strip()
    if value == "true":
        return True
    if value in ("", "false"):
        return False
    raise ValueError(f"{SWITCH_VAR} must be true, false or empty")


def enabled() -> bool:
    """Whether the calls go through the interface. Written wrong is off. Never raises."""
    try:
        return _switched_on()
    except ValueError:
        return False


def client(
    timeout: float | httpx.Timeout | None = None,
    max_retries: int | None = None,
    http_client: httpx.Client | None = None,
) -> anthropic.Anthropic:
    """The SDK's client, switched on or off; None is not given. `http_client` is for tests. Never raises."""
    options: dict = {}
    if max_retries is not None:
        options["max_retries"] = max_retries
    if http_client is not None:
        options["http_client"] = http_client
    if not enabled():
        if timeout is not None:
            options["timeout"] = timeout
        return anthropic.Anthropic(api_key=settings.anthropic_api_key, **options)
    url = settings.ai_hub_base_url
    return anthropic.Anthropic(
        api_key=settings.ai_hub_api_key,
        base_url=url if _url_problem(url) is None else UNUSABLE_URL,
        default_headers={CLIENT_ID_HEADER: settings.ai_hub_client_id},
        timeout=timeout if timeout is not None else httpx.Timeout(READ_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        **options,
    )


def call_options(kind: str) -> dict:
    """What one call of `kind`, reply or classify, adds to the SDK's arguments; NoKeyForTenant on production off its tenant."""
    if kind not in KINDS:
        raise ValueError(f"no call is of the kind {kind!r}")
    if not enabled():
        return {}
    production = settings.chatbot_env == PRODUCTION
    if production:
        channel = resolve.turn_channel()
        if channel is None or channel.tenant_slug != settings.ai_hub_tenant_slug:
            raise NoKeyForTenant(f"this turn is not on a channel of the {SLUG_VAR} tenant; the model is not called")
    headers = {
        CLIENT_ID_HEADER: settings.ai_hub_client_id,
        FEATURE_HEADER: f"{FEATURES[PRODUCTION if production else DEMO]}.{kind}",
    }
    turn = audit.current()
    if turn is not None and turn.conversation_id:
        headers[CONVERSATION_HEADER] = turn.conversation_id
    return {"extra_headers": headers}


def blocked(error: BaseException) -> bool:
    """Whether `error`'s body says the AI service is stopped. A body missing or of another shape is no. Never raises."""
    try:
        body = getattr(error, "body", None)
        if not isinstance(body, dict):
            return False
        inner = body.get("error")
        return isinstance(inner, dict) and inner.get("code") == BLOCKED_CODE
    except Exception:
        return False


def _url_problem(url: str) -> str | None:
    """What is wrong with AI_HUB_BASE_URL, or None (3.2, rule 1). Never says the value."""
    if not url:
        return f"{URL_VAR} must be set when {SWITCH_VAR} is true"
    if any(char.isspace() or not char.isprintable() for char in url):
        return f"{URL_VAR} must have no blanks or control characters"
    if "?" in url or "#" in url:
        return f"{URL_VAR} must have no query or fragment"
    try:
        parts = urlsplit(url)
        host = parts.hostname
        # Read for its ValueError: a port that is not a number in range.
        parts.port
    except ValueError:
        return f"{URL_VAR} is not an address"
    if "@" in parts.netloc:
        return f"{URL_VAR} must have no user name or password"
    if not host:
        return f"{URL_VAR} must name a host"
    if parts.scheme == "http":
        if "." in host:
            return f"{URL_VAR} must be https, unless it is http to a host name with no dot (a service on this machine)"
    elif parts.scheme != "https":
        return f"{URL_VAR} must be https, or http to a host name with no dot"
    if parts.path not in ("/anthropic", "/anthropic/"):
        return f"{URL_VAR}'s path must be exactly /anthropic"
    try:
        httpx.URL(url)
    except Exception:
        return f"{URL_VAR} is not an address"
    return None


def _visible_ascii_problem(name: str, value: str) -> str | None:
    if not value:
        return f"{name} must be set when {SWITCH_VAR} is true"
    if not all("!" <= char <= "~" for char in value):
        return f"{name} must be visible ASCII characters only: no blanks, no other alphabets, no curly quotes"
    return None


def check_configuration(env: str) -> None:
    """Nothing, if instance `env` may run as configured; else InstanceError naming the variable (3.2).

    Off passes, whatever the rest says; written wrong does not. On, every
    rule of 3.2 in turn. On production the AI_HUB_TENANT_SLUG tenant must be
    in the database, disabled or not, compared letter for letter in Python:
    the column's collation ignores case and trailing spaces, and a slug that
    only SQL's `=` matches is one no channel's tenant ever equals.
    """
    try:
        if not _switched_on():
            return
    except ValueError as error:
        raise InstanceError(str(error)) from None
    problem = (
        _url_problem(settings.ai_hub_base_url)
        or _visible_ascii_problem(CLIENT_ID_VAR, settings.ai_hub_client_id)
        or _visible_ascii_problem(KEY_VAR, settings.ai_hub_api_key)
    )
    if problem:
        raise InstanceError(problem)
    if settings.anthropic_api_key:
        raise InstanceError(f"ANTHROPIC_API_KEY must not be set when {SWITCH_VAR} is true")
    if "ANTHROPIC_AUTH_TOKEN" in os.environ:
        raise InstanceError(f"ANTHROPIC_AUTH_TOKEN must not be in the environment when {SWITCH_VAR} is true")
    report = settings.billing_report_enabled.strip()
    if report == "true":
        raise InstanceError(
            f"BILLING_REPORT_ENABLED must be off when {SWITCH_VAR} is true: the interface records each call, "
            "and both on would bill it twice"
        )
    if report not in ("", "false"):
        raise InstanceError(f"BILLING_REPORT_ENABLED must be false or empty when {SWITCH_VAR} is true")
    if env == DEMO:
        return
    if settings.openai_api_key:
        raise InstanceError(f"OPENAI_API_KEY must not be set outside the demo instance when {SWITCH_VAR} is true")
    if not settings.ai_hub_tenant_slug.strip():
        raise InstanceError(f"{SLUG_VAR} must be set outside the demo instance when {SWITCH_VAR} is true")
    _check_tenant(settings.ai_hub_tenant_slug)


def _check_tenant(slug: str) -> None:
    """Nothing if a tenant's slug is exactly `slug`; else InstanceError. Its own engine, closed after, as `check_database`'s."""
    engine = tenancy_db.engine_from_url(
        settings.mysql_url, feature="the AI hub check", read_timeout=tenancy_db.CHECK_READ_TIMEOUT_SECONDS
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
