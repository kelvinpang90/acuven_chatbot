"""Which instance this process is, and what only the demo one gets (CHAT-TASK-005).

The same code runs as two instances (docs/product/DESIGN.md section 4): `demo`,
the industry showcase at chatbot.acuventech.com, and `production`, Acuven's own
customer service. CHATBOT_ENV says which, and it has no default on purpose: a
production process that forgot to set it must not come up as the demo. So an
unset, empty or misspelt value stops the process at startup -- not at import,
because the test suite and any tooling import `app.main` without serving it.

This module is the one place that lists what is demo-only: the routes
production does not mount and the settings production refuses to start with.
Tool registration and the industry bots' menu are not here yet; they split by
instance once the tenant tasks read them per tenant from the database.
"""
from fastapi import APIRouter

from app.config import Settings, settings
from app.routers.chat import router as chat_router
from app.routers.console import router as console_router
from app.routers.wecom_webhook import router as wecom_webhook_router
from app.verticals.food.routes import router as food_router
from app.verticals.hotel.routes import router as hotel_router
from app.verticals.realestate.routes import router as realestate_router
from app.verticals.saas.routes import router as saas_router

ENV_VAR = "CHATBOT_ENV"
DEMO = "demo"
PRODUCTION = "production"
INSTANCES = (DEMO, PRODUCTION)

# Mounted on the demo instance only. Everything else -- /health, the WhatsApp
# callback, the CRM's /internal/crm/* -- is mounted on both, and lives in main.py.
DEMO_ONLY_ROUTERS: tuple[APIRouter, ...] = (
    # The operator's web chat, which lets whoever holds the console token speak
    # as any phone number.
    chat_router,
    # The director's console: live tool feed, tool switch, fault drill,
    # autoplay, demo summary, history.
    console_router,
    # 微信客服, kept as code but demo-only (Q-18).
    wecom_webhook_router,
    # The four industry back offices.
    realestate_router,
    food_router,
    hotel_router,
    saas_router,
)

# Settings that only mean something on the demo instance. Production refuses to
# start if any of them is set to anything but its default: a value here would be
# a demo credential or a demo database sitting in production's environment.
DEMO_ONLY_SETTINGS: tuple[str, ...] = (
    # The global ERP and CRM accounts the retail tools log in with.
    "erp_email",
    "erp_password",
    "crm_email",
    "crm_password",
    # The director's console and the operator's web chat behind it.
    "console_token",
    # 微信客服.
    "wecom_corpid",
    "wecom_secret",
    "wecom_token",
    "wecom_encoding_aes_key",
    # The industry demos' own back office.
    "verticals_mysql_url",
)


class InstanceError(RuntimeError):
    """The process is not configured as a valid instance and must not serve."""


def demo_only_routers(value: str) -> tuple[APIRouter, ...]:
    """The demo-only routers to mount for this CHATBOT_ENV value.

    Only an exact `demo` gets them. Anything else -- production, but also an
    unset or wrong value, which `check` will refuse at startup anyway -- gets
    none, so a misconfigured process never has the demo routes on it.
    """
    return DEMO_ONLY_ROUTERS if value == DEMO else ()


def current() -> str:
    """CHATBOT_ENV, or InstanceError naming the variable if it is not valid."""
    value = settings.chatbot_env
    if value not in INSTANCES:
        raise InstanceError(
            f"{ENV_VAR} must be set to one of {', '.join(INSTANCES)}; it is {value!r}"
        )
    return value


def demo_only_settings_in_use() -> list[str]:
    """The demo-only settings that hold something other than their default."""
    return [
        name
        for name in DEMO_ONLY_SETTINGS
        if getattr(settings, name) != Settings.model_fields[name].default
    ]


def check(mounted_for: str) -> str:
    """Refuse to serve unless this is a valid, consistent instance.

    `mounted_for` is the CHATBOT_ENV value the routes were mounted under; if it
    differs from the value now, the route table belongs to another instance.
    """
    value = current()
    if value != mounted_for:
        raise InstanceError(
            f"{ENV_VAR} is {value!r} but the routes were mounted for {mounted_for!r}; "
            "it cannot change while the process runs"
        )
    if value == PRODUCTION:
        in_use = demo_only_settings_in_use()
        if in_use:
            raise InstanceError(
                f"{ENV_VAR}=production but demo-only settings are set: "
                f"{', '.join(name.upper() for name in in_use)}; unset them"
            )
    return value
