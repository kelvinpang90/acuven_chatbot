"""One codebase, two instances: demo and production (CHAT-TASK-005).

DESIGN.md section 4. CHATBOT_ENV has no default; an unset or wrong value stops
the app at startup, production mounts none of the demo-only routes, and a
demo-only setting carried onto production stops it too. The suite itself runs
as demo, set once in conftest.py.
"""
import importlib
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import instance
from app.config import Settings, settings
from app.main import app, create_app
from app.services import crm_events

BACKEND = Path(__file__).resolve().parent.parent


def _paths(application) -> set[str]:
    return {route.path for route in application.routes}


def _router_paths(modules) -> set[str]:
    return {route.path for name in modules for route in importlib.import_module(name).router.routes}


DEMO_ONLY_PATHS = _router_paths(instance.DEMO_ONLY_ROUTERS)
SHARED_PATHS = _router_paths(instance.SHARED_ROUTERS) | {"/health"}


def _demo_only_settings_at_default():
    stack = ExitStack()
    for name in instance.DEMO_ONLY_SETTINGS:
        stack.enter_context(patch.object(settings, name, Settings.model_fields[name].default))
    return stack


# --- the value ---------------------------------------------------------------


def test_the_suite_runs_as_demo():
    assert settings.chatbot_env == "demo"


def test_there_is_no_default():
    assert Settings.model_fields["chatbot_env"].default == ""


@pytest.mark.parametrize("env", ["", "   ", "Demo", "prod", "staging"])
def test_startup_refuses_anything_but_demo_or_production(env):
    with patch.object(crm_events, "start") as start:
        with pytest.raises(instance.InstanceError, match="CHATBOT_ENV"):
            with TestClient(create_app(env)):
                pass
    start.assert_not_called()


@pytest.mark.parametrize("env", ["demo", "production"])
def test_startup_accepts_demo_and_production(env):
    with _demo_only_settings_at_default(), patch.object(crm_events, "start") as start:
        with TestClient(create_app(env)) as client:
            assert client.get("/health").status_code == 200
    start.assert_called_once()


@pytest.mark.parametrize("value", [None, ""])
def test_importing_app_main_does_not_fail_on_a_missing_value(tmp_path, value):
    # A fresh interpreter, run from an empty directory so no .env is read.
    env = {k: v for k, v in os.environ.items() if k != "CHATBOT_ENV"}
    if value is not None:
        env["CHATBOT_ENV"] = value
    env["PYTHONPATH"] = str(BACKEND)
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


# --- the routes --------------------------------------------------------------


def test_demo_mounts_every_route():
    paths = _paths(create_app("demo"))
    assert DEMO_ONLY_PATHS <= paths
    assert SHARED_PATHS <= paths


def test_the_running_app_is_the_demo_route_table():
    assert _paths(app) == _paths(create_app("demo"))


def test_production_mounts_none_of_the_demo_only_routes():
    paths = _paths(create_app("production"))
    assert not DEMO_ONLY_PATHS & paths
    for prefix in ("/api", "/console", "/webhook/wecom"):
        assert not [path for path in paths if path.startswith(prefix)], prefix


@pytest.mark.parametrize("env", ["demo", "production"])
def test_health_whatsapp_and_crm_are_on_both_instances(env):
    paths = _paths(create_app(env))
    assert SHARED_PATHS <= paths
    assert "/health" in paths
    assert any(path.startswith("/webhook/whatsapp") for path in paths)
    assert any(path.startswith("/internal/crm") for path in paths)


def test_production_answers_404_on_a_demo_only_route():
    with _demo_only_settings_at_default(), patch.object(crm_events, "start"):
        with TestClient(create_app("production")) as client:
            assert client.get("/console/tools").status_code == 404
            assert client.get("/health").status_code == 200


def test_each_demo_only_router_has_routes_and_none_is_also_shared():
    assert not set(instance.DEMO_ONLY_ROUTERS) & set(instance.SHARED_ROUTERS)
    for name in instance.DEMO_ONLY_ROUTERS:
        assert importlib.import_module(name).router.routes, name
    assert not DEMO_ONLY_PATHS & SHARED_PATHS


# --- demo-only settings ------------------------------------------------------


def test_every_demo_only_setting_is_a_real_setting():
    assert set(instance.DEMO_ONLY_SETTINGS) <= set(Settings.model_fields)


@pytest.mark.parametrize("name", instance.DEMO_ONLY_SETTINGS)
def test_production_refuses_a_demo_only_setting(name):
    with _demo_only_settings_at_default(), patch.object(settings, name, "set-by-mistake"):
        with patch.object(crm_events, "start") as start:
            with pytest.raises(instance.InstanceError, match=name.upper()):
                with TestClient(create_app("production")):
                    pass
    start.assert_not_called()


@pytest.mark.parametrize("name", instance.DEMO_ONLY_SETTINGS)
def test_demo_keeps_its_demo_only_settings(name):
    with patch.object(settings, name, "set-on-purpose"), patch.object(crm_events, "start"):
        with TestClient(create_app("demo")) as client:
            assert client.get("/health").status_code == 200
