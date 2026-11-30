import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import instance
from app.config import settings
from app.routers.internal_crm import router as internal_crm_router
from app.routers.whatsapp_webhook import router as whatsapp_webhook_router
from app.services import crm_events

logging.basicConfig(level=logging.INFO)


def create_app() -> FastAPI:
    """The app for whichever instance CHATBOT_ENV names, read once, here.

    Building it never fails, so importing app.main works without an instance;
    serving it does: the lifespan refuses no instance, or production with
    demo-only settings (CHAT-TASK-005).
    """
    env = settings.chatbot_env

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        instance.check(env, settings)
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
