import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import instance
from app.config import settings
from app.routers.internal_crm import router as internal_crm_router
from app.routers.whatsapp_webhook import router as whatsapp_webhook_router
from app.services import crm_events

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Before anything starts: an unset or wrong CHATBOT_ENV, or a demo-only
    # setting on production, stops the process here (CHAT-TASK-005).
    instance.check(app.state.mounted_for)
    # Does nothing unless CRM_EVENTS_ENABLED is on (task 40.1).
    crm_events.start()
    yield


def health() -> dict[str, str]:
    return {"status": "ok", "commit": settings.git_sha or "unknown"}


def create_app() -> FastAPI:
    """The app for whatever CHATBOT_ENV holds now; `instance.py` decides what is demo-only."""
    app = FastAPI(title="AI Chatbot Demo", lifespan=lifespan)
    app.state.mounted_for = settings.chatbot_env
    app.include_router(whatsapp_webhook_router)
    app.include_router(internal_crm_router)
    for router in instance.demo_only_routers(settings.chatbot_env):
        app.include_router(router)
    app.get("/health")(health)
    return app


app = create_app()
