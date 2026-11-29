import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import instance
from app.config import settings
from app.services import crm_events

logging.basicConfig(level=logging.INFO)


def health() -> dict[str, str]:
    return {"status": "ok", "commit": settings.git_sha or "unknown"}


def create_app(env: str) -> FastAPI:
    """The app as instance `env` runs it (CHAT-TASK-005, `app/instance.py`).

    The route table is fixed here, once, from the value read at import; an
    unset or wrong value is refused by the lifespan rather than here, so that
    importing this module never fails on it.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        instance.check(env, settings)
        # Does nothing unless CRM_EVENTS_ENABLED is on (task 40.1).
        crm_events.start()
        yield

    app = FastAPI(title="AI Chatbot Demo", lifespan=lifespan)
    for router in instance.routers(env):
        app.include_router(router)
    app.get("/health")(health)
    return app


app = create_app(settings.chatbot_env)
