import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import instance
from app.bots import registry as bots_registry
from app.config import settings
from app.integrations import refresh as business_systems
from app.routers.internal_crm import router as internal_crm_router
from app.routers.support_callbacks import router as support_callbacks_router
from app.routers.whatsapp_webhook import router as whatsapp_webhook_router
from app.routers.widget import actions_router as widget_actions_router
from app.routers.widget import router as widget_router
from app.routers.widget_page import router as widget_page_router
from app.routers.workbench import router as workbench_router
from app.routers.workbench_actions import router as workbench_actions_router
from app.routers.workbench_desk import router as workbench_desk_router
from app.routers.workbench_manage import router as workbench_manage_router
from app.services import ai_client, crm_events, handover, message_media, usage_report
from app.tenancy import db as tenancy_db
from app.tools import registry as tool_registry

logging.basicConfig(level=logging.INFO)


class BotsError(RuntimeError):
    """The database's bots cannot be served by this instance, and the message says why."""


def check_bots(env: str) -> None:
    """Nothing, if every tenant's active bots can run here; else BotsError.

    Read straight from the database, not the registry's cache: this is the one
    look the process takes before it serves. A bot declaring a tool this
    instance lacks is refused naming its tenant and itself, and so is a Demo
    with no industry demo tenant to show (CHAT-TASK-028).
    """
    found = bots_registry.all_tenant_bots(env)
    for slug, bots in found.items():
        for bot in bots:
            try:
                tool_registry.check_tools(bot, env)
            except ValueError as error:
                raise BotsError(f"tenant {slug!r}: {error} Refusing to start") from None
    if env == instance.DEMO:
        demo = bots_registry.demo_tenant()
        if not found.get(demo):
            raise BotsError(
                f"the industry demo tenant {demo!r} is missing or has no active bot; "
                "run the demo seed first (python -m app.tenancy.cli demo seed). Refusing to start"
            )


def create_app() -> FastAPI:
    """The app for whichever instance CHATBOT_ENV names, read once, here.

    Building it never fails, so importing app.main works without an instance
    or a database; serving it does: the lifespan refuses no instance, or
    production with demo-only settings (CHAT-TASK-005), or a database that is
    not recorded as this instance's (CHAT-007), or bots this instance cannot
    serve (CHAT-TASK-028), or the AI hub switched on and set wrongly
    (CHAT-TASK-175), or the business systems switched on without what they
    need (CHAT-TASK-191).
    """
    env = settings.chatbot_env

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # The deploy's check before every switch runs these same
        # five (app/switch_check.py); a sixth here belongs there too.
        # It also refuses a usage report configured wrongly, which here only
        # leaves the report off (DESIGN_BILLING_USAGE.md B-7).
        instance.check(env, settings)
        # MYSQL_URL's database has to carry this instance's record, which the
        # deploy's migrations wrote before this container was started.
        tenancy_db.check_database(settings.mysql_url, env)
        check_bots(env)
        # Unlike the usage report, refused here as well, before anything is
        # started: a switch written wrong reads as off, and the model would be
        # called directly, past the billing (DESIGN_AI_INTERFACE.md 3.2, K-2).
        ai_client.check_configuration(env)
        # Off, nothing; on, refused without WEB_CHAT_ENABLED, a well-formed
        # CHATBOT_SECRETS_KEY or REDIS_URL (DESIGN_INTEGRATION.md 15.11). A key
        # that does not open is the switch check's alone: one bad row must not
        # keep the whole service down after a restart.
        business_systems.check_configuration()
        # Does nothing unless CRM_EVENTS_ENABLED is on (task 40.1).
        crm_events.start()
        # Ends the takeovers that have lapsed, every 5 seconds (CHAT-TASK-034).
        handover.start_expiry_loop()
        # Does nothing unless BILLING_REPORT_ENABLED is on and AI_HUB_ENABLED
        # off, and never refuses to start: set wrongly, it says so in the log
        # and reports nothing.
        usage_report.start()
        try:
            # Does nothing unless MEDIA_STORE_ENABLED is on (CHAT-TASK-147):
            # fetches the originals registered as messages come and go.
            message_media.start()
            # Does nothing unless BUSINESS_SYSTEMS_ENABLED is on: fetches the
            # manifests due, every 5 minutes (CHAT-TASK-191).
            business_systems.start()
            yield
        finally:
            # Any one failing to stop still stops the others.
            try:
                usage_report.stop()
            finally:
                try:
                    message_media.stop()
                finally:
                    business_systems.stop()

    app = FastAPI(title="AI Chatbot Demo", lifespan=lifespan)
    # Both instances: the WhatsApp channel, and the CRM's notice that a
    # visitor's owner changed.
    app.include_router(whatsapp_webhook_router)
    app.include_router(internal_crm_router)
    # Both instances, only when WORKBENCH_ENABLED is on (CHAT-TASK-045, CHAT-TASK-078, CHAT-TASK-083, CHAT-TASK-086).
    if settings.workbench_enabled:
        app.include_router(workbench_router)
        app.include_router(workbench_desk_router)
        app.include_router(workbench_actions_router)
        app.include_router(workbench_manage_router)
    # Both instances, only when WEB_CHAT_ENABLED is on (CHAT-TASK-168, DESIGN_WEB_CHAT.md W-6),
    # and the window's page and files with them (CHAT-TASK-170).
    if settings.web_chat_enabled:
        app.include_router(widget_router)
        app.include_router(widget_page_router)
        # And the members' and the cards' paths only with BUSINESS_SYSTEMS_ENABLED on as well
        # (CHAT-TASK-217, DESIGN_INTEGRATION.md 15.18); off, the framework's own 404.
        if settings.business_systems_enabled:
            app.include_router(widget_actions_router)
    # Both instances, only when BUSINESS_SYSTEMS_ENABLED is on: the business systems' callback of a
    # staff decision (CHAT-TASK-218, DESIGN_INTEGRATION.md 15.19); off, the framework's own 404.
    if settings.business_systems_enabled:
        app.include_router(support_callbacks_router)
    if instance.mounts_demo_routes(env):
        for router in instance.DEMO_ONLY_ROUTERS:
            app.include_router(router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "commit": settings.git_sha or "unknown"}

    return app


app = create_app()
