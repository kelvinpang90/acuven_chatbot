"""Which instance this process is, and what only the demo one gets (CHAT-TASK-005).

The one place that says so (docs/product/DESIGN.md section 4): the accepted
values of CHATBOT_ENV, the routes only the demo instance mounts, and the
settings only the demo instance may have. `main.py` mounts what `routers()`
returns and calls `check()` from its lifespan.

The routers are named by module rather than imported here, so that whatever
later needs to ask "is this the demo?" -- the tool registry, the bot menu --
can import this module without pulling in every router.
"""
import importlib

from fastapi import APIRouter

from app.config import Settings

ENV_VAR = "CHATBOT_ENV"
DEMO = "demo"
PRODUCTION = "production"
INSTANCES = (DEMO, PRODUCTION)

# Mounted on both instances: the health check, WhatsApp, and the CRM inbox,
# which is one of the handover channels on either (DESIGN.md section 8).
SHARED_ROUTERS = (
    "app.routers.whatsapp_webhook",
    "app.routers.internal_crm",
)

# Mounted on the demo instance only: the operator's web chat, the director's
# console, the WeCom callback (Q-18), and the four industry back offices.
DEMO_ONLY_ROUTERS = (
    "app.routers.chat",
    "app.routers.wecom_webhook",
    "app.routers.console",
    "app.verticals.realestate.routes",
    "app.verticals.food.routes",
    "app.verticals.hotel.routes",
    "app.verticals.saas.routes",
)

# Settings that only mean something on the demo instance: the global ERP and
# CRM accounts the direct tools log in with, the console's token, WeCom, and
# the industry back offices' database. On production any of them set to
# something other than its default stops the process (R-7.3) -- a value there
# is a demo `.env` copied onto the wrong host.
DEMO_ONLY_SETTINGS = (
    "erp_email",
    "erp_password",
    "crm_email",
    "crm_password",
    "console_token",
    "wecom_corpid",
    "wecom_secret",
    "wecom_token",
    "wecom_encoding_aes_key",
    "verticals_mysql_url",
)


class InstanceError(RuntimeError):
    """The process is not configured as a valid instance and must not serve."""


def is_valid(env: str) -> bool:
    return env in INSTANCES


def routers(env: str) -> list[APIRouter]:
    """The routers to mount for `env`.

    An invalid value gets the shared ones only, so that importing `app.main`
    still works; `check()` then refuses to start it.
    """
    modules = SHARED_ROUTERS + (DEMO_ONLY_ROUTERS if env == DEMO else ())
    return [importlib.import_module(name).router for name in modules]


def check(env: str, settings: Settings) -> None:
    """Raise unless `env` is a valid instance and `settings` fit it."""
    if not is_valid(env):
        raise InstanceError(
            f"{ENV_VAR} must be set to one of {', '.join(INSTANCES)}; got {env!r}"
        )
    if env == PRODUCTION:
        fields = type(settings).model_fields
        set_here = [name for name in DEMO_ONLY_SETTINGS if getattr(settings, name) != fields[name].default]
        if set_here:
            raise InstanceError(
                f"{ENV_VAR}={PRODUCTION} but these demo-only settings are set: "
                f"{', '.join(name.upper() for name in set_here)}; unset them"
            )
