"""CHATBOT_ENV: demo or production, nothing else, and what production leaves out (CHAT-TASK-005).

conftest.py sets the suite to demo; every test here that wants another value
patches `settings.chatbot_env` and builds a fresh app with `create_app`, since
the module-level `app` was mounted once, at import, for demo.
"""
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import instance
from app.config import Settings, settings
from app.main import app, create_app
from app.services import crm_events

# A route from each demo-only feature, as the browser or the caller sees it.
WEB_CHAT = {"/api/bots", "/api/bots/{bot_id}", "/api/chat/identify", "/api/chat/{key}/message"}
CONSOLE = {"/console/stream", "/console/tools"}
WECOM = {"/webhook/wecom"}
BACK_OFFICES = {
    "/api/verticals/realestate/listings",
    "/api/verticals/realestate/viewings",
    "/api/verticals/food/orders",
    "/api/verticals/hotel/bookings",
    "/api/verticals/saas/tickets",
}
DEMO_ONLY = WEB_CHAT | CONSOLE | WECOM | BACK_OFFICES

# Mounted on both instances.
SHARED = {
    "/health",
    "/webhook/whatsapp",
    "/internal/crm/send",
    "/internal/crm/send-template",
    "/internal/crm/templates",
    "/internal/crm/handback",
}


def paths(application) -> set[str]:
    return {route.path for route in application.routes}


@contextmanager
def running_as(value: str, **overrides):
    """Settings as an instance named `value` would read them, demo-only ones at their defaults."""
    defaults = {name: Settings.model_fields[name].default for name in instance.DEMO_ONLY_SETTINGS}
    values = {"chatbot_env": value, **defaults, **overrides}
    with patch.multiple(settings, **values):
        yield


@contextmanager
def started(application):
    with patch.object(crm_events, "start"):
        with TestClient(application) as client:
            yield client


# --- the value ---------------------------------------------------------------


def test_there_is_no_default():
    assert Settings.model_fields["chatbot_env"].default == ""


def test_the_suite_runs_as_demo():
    assert settings.chatbot_env == "demo"
    assert app.state.mounted_for == "demo"


@pytest.mark.parametrize("value", ["demo", "production"])
def test_demo_and_production_are_the_two_instances(value):
    with running_as(value):
        assert instance.current() == value


@pytest.mark.parametrize("value", ["", " ", "Demo", "PRODUCTION", "prod", "staging", " demo"])
def test_anything_else_is_refused_naming_the_variable(value):
    with running_as(value):
        with pytest.raises(instance.InstanceError, match="CHATBOT_ENV"):
            instance.current()


@pytest.mark.parametrize("value", ["", "staging"])
def test_the_app_builds_without_a_valid_value_but_will_not_start(value):
    with running_as(value):
        application = create_app()
        assert not paths(application) & DEMO_ONLY
        with pytest.raises(instance.InstanceError, match="CHATBOT_ENV"):
            with started(application):
                pass


# --- the route tables --------------------------------------------------------


def test_demo_mounts_everything():
    with running_as("demo"):
        table = paths(create_app())
    assert DEMO_ONLY <= table
    assert SHARED <= table
    # The app the rest of the suite talks to is that same table.
    assert table == paths(app)


def test_production_mounts_none_of_the_demo_only_routes():
    with running_as("production"):
        table = paths(create_app())
    assert SHARED <= table
    assert not table & DEMO_ONLY
    assert not [path for path in table if path.startswith(("/api", "/console", "/webhook/wecom"))]


def test_every_demo_only_router_is_missing_from_production():
    with running_as("production"):
        table = paths(create_app())
    for router in instance.DEMO_ONLY_ROUTERS:
        assert not paths(router) & table


@pytest.mark.parametrize("value", ["demo", "production"])
def test_health_whatsapp_and_the_crm_answer_on_both(value):
    with running_as(value, crm_send_secret=""):
        with started(create_app()) as client:
            assert client.get("/health").json()["status"] == "ok"
            # Reached, not 404: a verification without hub.mode is refused.
            assert client.get("/webhook/whatsapp").status_code == 403
            # Reached, not 404: with no send secret the CRM's side is closed.
            assert client.post("/internal/crm/send", json={}).status_code == 503


def test_production_answers_404_where_the_demo_routes_were():
    with running_as("production"):
        with started(create_app()) as client:
            assert client.get("/api/bots").status_code == 404
            assert client.get("/console/tools").status_code == 404
            assert client.get("/webhook/wecom").status_code == 404
            assert client.get("/api/verticals/saas/tickets").status_code == 404


# --- demo-only settings on production ----------------------------------------


def test_the_demo_only_settings():
    assert set(instance.DEMO_ONLY_SETTINGS) == {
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
    }


def test_production_starts_with_every_demo_only_setting_at_its_default():
    with running_as("production"):
        with started(create_app()) as client:
            assert client.get("/health").status_code == 200


@pytest.mark.parametrize("name", instance.DEMO_ONLY_SETTINGS)
def test_production_refuses_to_start_with_a_demo_only_setting(name):
    with running_as("production", **{name: "set-on-production"}):
        application = create_app()
        with pytest.raises(instance.InstanceError, match=name.upper()):
            with started(application):
                pass


@pytest.mark.parametrize("name", instance.DEMO_ONLY_SETTINGS)
def test_demo_starts_with_a_demo_only_setting(name):
    with running_as("demo", **{name: "set-on-the-demo"}):
        with started(create_app()) as client:
            assert client.get("/health").status_code == 200


def test_production_names_every_demo_only_setting_it_found():
    with running_as("production", erp_email="a@b.test", console_token="t"):
        with pytest.raises(instance.InstanceError, match="ERP_EMAIL, CONSOLE_TOKEN"):
            instance.check("production")


# --- the value cannot change under a mounted app -----------------------------


def test_an_app_mounted_for_demo_will_not_start_as_production():
    with running_as("demo"):
        application = create_app()
    with running_as("production"):
        with pytest.raises(instance.InstanceError, match="mounted for 'demo'"):
            with started(application):
                pass
