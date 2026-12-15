"""Which instance this process is, and what only the demo one may have (CHAT-TASK-005).

The one place that says so: `main.py` mounts routes by it and the lifespan
refuses to start by it. DESIGN.md section 4 is the source. Tool registration,
the vertical bots' menu and the seed and cleanup tasks are also demo-only there,
but they are not cut here -- the tenant tasks split those once bots come from
the database.

There is no default on purpose. A production instance that forgot to set
CHATBOT_ENV must not come up as a demo, with the console and the operator chat
open; so unset, empty and anything else all stop the process at startup. Only
at startup: importing `app.main` still works, so tooling and the test suite can
load the app without an instance.
"""
from fastapi import APIRouter

from app.config import Settings
from app.routers.chat import router as chat_router
from app.routers.console import router as console_router
from app.routers.wecom_webhook import router as wecom_webhook_router
# One InstanceError for both startup refusals, this module's and the database
# check's; `instance.InstanceError` stays a name for it.
from app.tenancy.db import InstanceError
from app.verticals.food.routes import router as food_router
from app.verticals.hotel.routes import router as hotel_router
from app.verticals.realestate.routes import router as realestate_router
from app.verticals.saas.routes import router as saas_router

ENV_VAR = "CHATBOT_ENV"
DEMO = "demo"
PRODUCTION = "production"
INSTANCES = (DEMO, PRODUCTION)

# Not mounted on a production instance: the operator's web chat, the director's
# console, the WeCom callback and the four verticals' back offices.
DEMO_ONLY_ROUTERS: tuple[APIRouter, ...] = (
    chat_router,
    console_router,
    wecom_webhook_router,
    realestate_router,
    food_router,
    hotel_router,
    saas_router,
)

# Settings a production instance refuses to start with, if set to anything but
# their default: the ERP and CRM logins the direct tools use, the console's
# token, WeCom, and the verticals' database.
DEMO_ONLY_SETTINGS: tuple[str, ...] = (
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


def mounts_demo_routes(env: str) -> bool:
    """Whether the demo-only routers go on the app. Only for an exact `demo`."""
    return env == DEMO


def check(env: str, settings: Settings) -> str:
    """`env` if it is an instance `settings` may run as, else InstanceError saying what to fix."""
    if env not in INSTANCES:
        raise InstanceError(
            f"{ENV_VAR} must be set to one of {', '.join(INSTANCES)}; it is {env!r}"
        )
    if env == PRODUCTION:
        fields = type(settings).model_fields
        set_here = [name for name in DEMO_ONLY_SETTINGS if getattr(settings, name) != fields[name].default]
        if set_here:
            raise InstanceError(
                f"{ENV_VAR}=production but demo-only settings are set: "
                f"{', '.join(name.upper() for name in set_here)}"
            )
    return env
