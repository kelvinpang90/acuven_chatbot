import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import instance
from app.config import settings
from app.routers.internal_crm import router as internal_crm_router
from app.routers.whatsapp_webhook import router as whatsapp_webhook_router
from app.services import crm_events
from app.tenancy import db as tenancy_db

logging.basicConfig(level=logging.INFO)


def create_app() -> FastAPI:
    """The app for whichever instance CHATBOT_ENV names, read once, here.

    Building it never fails, so importing app.main works without an instance;
    serving it does: the lifespan refuses no instance, or production with
    demo-only settings (CHAT-TASK-005), or a database that is not recorded as
    this instance's (CHAT-007).
    """
    env = settings.chatbot_env

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        instance.check(env, settings)
        # MYSQL_URL's database has to carry this instance's record, which the
        # deploy's migrations wrote before this container was started.
        tenancy_db.check_database(settings.mysql_url, env)
        # Does nothing unless CRM_EVENTS_ENABLED is on (task 40.1).
        crm_events.start()
        yield

    app = FastAPI(title="AI Chatbot Demo", lifespan=lifespan)
    # Both instances: the WhatsApp channel, and the CRM inbox's way back in.
    app.include_router(whatsapp_webhook_router)
    app.include_router(internal_crm_router)
    if instance.mounts_demo_routes(env):
        for router in instance.DEMO_ONLY_ROUTERS:
            app.include_router(router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "commit": settings.git_sha or "unknown"}

    return app


app = create_app()
