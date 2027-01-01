"""The demo and production instances (CHAT-TASK-005, DESIGN.md section 4).

What is mounted is read off the app by asking it, not off `app.routes`: CI's
FastAPI wraps an included route in an object with no `path`, which is what the
first two runs of this task failed on. A TRACE to a mounted path is a 405 (the
path matches, the method does not), to an unmounted one a 404. The paths come
from the routers themselves -- an APIRouter still has `path` on its routes -- so
a route added to one of them later is probed without touching this file.
"""
import base64
import logging
import os
import re
import subprocess
import sys
from contextlib import nullcontext, suppress
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import instance
from app.config import Settings, settings
from app.integrations import refresh as business_systems
from app.main import BotsError, create_app
from app.routers.internal_crm import router as internal_crm_router
from app.routers.whatsapp_webhook import router as whatsapp_webhook_router
from app.routers.widget import actions_router as widget_actions_router
from app.routers.widget import router as widget_router
from app.services import ai_client, crm_events, handover, message_media, usage_report
from app.tenancy import db as tenancy_db
from app.tenancy import seed_demo
from tests.test_migrations import at_head, empty
from tests.test_seed_demo import ACTOR, APP_ID, APP_NAME, NUMBER, WABA_ID, _configured
from tests.test_usage_report import billing  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]


def _paths(*routers) -> list[str]:
    # Any value does for a path parameter; "1" also satisfies an int converter.
    return sorted({re.sub(r"\{[^}]*\}", "1", route.path) for router in routers for route in router.routes})


DEMO_ONLY_PATHS = _paths(*instance.DEMO_ONLY_ROUTERS)
SHARED_PATHS = _paths(whatsapp_webhook_router, internal_crm_router) + ["/health"]


def _app_for(env: str):
    with patch.object(settings, "chatbot_env", env):
        return create_app()


def _mounted(app, path: str) -> bool:
    status = TestClient(app).request("TRACE", path).status_code
    assert status in (404, 405), f"TRACE {path} answered {status}"
    return status == 405


@pytest.fixture
def no_demo_settings():
    """Every demo-only setting at its default, whatever the environment holds."""
    fields = Settings.model_fields
    with patch.multiple(settings, **{name: fields[name].default for name in instance.DEMO_ONLY_SETTINGS}):
        yield


# --- routes ------------------------------------------------------------------


def test_there_is_something_to_probe():
    # Web chat, console, WeCom and the four back offices, at least one path each.
    assert len(instance.DEMO_ONLY_ROUTERS) == 7
    assert all(router.routes for router in instance.DEMO_ONLY_ROUTERS)
    assert not set(DEMO_ONLY_PATHS) & set(SHARED_PATHS)


def test_production_mounts_none_of_the_demo_only_routes():
    app = _app_for(instance.PRODUCTION)
    assert [path for path in DEMO_ONLY_PATHS if _mounted(app, path)] == []


def test_demo_mounts_every_route():
    app = _app_for(instance.DEMO)
    assert [path for path in DEMO_ONLY_PATHS + SHARED_PATHS if not _mounted(app, path)] == []


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_health_whatsapp_and_the_crm_inbox_are_on_both_instances(env):
    app = _app_for(env)
    assert [path for path in SHARED_PATHS if not _mounted(app, path)] == []


WIDGET_PATHS = _paths(widget_router)


def test_the_web_chat_switch_is_off_by_default():
    assert Settings.model_fields["web_chat_enabled"].default is False
    assert len(WIDGET_PATHS) == 4


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_switched_off_no_web_chat_path_is_mounted(env):
    with patch.object(settings, "web_chat_enabled", False):
        app = _app_for(env)
    assert [path for path in WIDGET_PATHS if _mounted(app, path)] == []
    http = TestClient(app)
    assert http.get("/api/widget/v1/config", params={"site_key": "ws_" + "0" * 24}).status_code == 404
    assert http.post("/api/widget/v1/messages", json={}).status_code == 404


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_switched_on_every_web_chat_path_is_mounted_on_both_instances(env):
    with patch.object(settings, "web_chat_enabled", True):
        app = _app_for(env)
    assert [path for path in WIDGET_PATHS if not _mounted(app, path)] == []
    assert [path for path in SHARED_PATHS if not _mounted(app, path)] == []


WIDGET_ACTIONS_PATHS = _paths(widget_actions_router)


def test_the_members_and_cards_paths_are_a_router_of_their_own():
    # /identity, /actions and the three buttons (CHAT-TASK-217); the first router's four are counted above.
    assert len(WIDGET_ACTIONS_PATHS) == 5
    assert not set(WIDGET_ACTIONS_PATHS) & set(WIDGET_PATHS)


@pytest.mark.parametrize("env", instance.INSTANCES)
@pytest.mark.parametrize("web_chat", [True, False])
def test_the_business_systems_off_no_members_or_cards_path_is_mounted(env, web_chat):
    with patch.multiple(settings, web_chat_enabled=web_chat, business_systems_enabled=False):
        app = _app_for(env)
    assert [path for path in WIDGET_ACTIONS_PATHS if _mounted(app, path)] == []
    http = TestClient(app)
    response = http.post("/api/widget/v1/identity", json={"token": None}, headers={"Sec-Fetch-Site": "same-origin"})
    assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_the_business_systems_on_every_members_and_cards_path_is_mounted_on_both_instances(env):
    with patch.multiple(settings, web_chat_enabled=True, business_systems_enabled=True):
        app = _app_for(env)
    assert [path for path in WIDGET_ACTIONS_PATHS + WIDGET_PATHS if not _mounted(app, path)] == []


def test_the_business_systems_on_without_the_web_chat_mount_none_of_its_paths():
    with patch.multiple(settings, web_chat_enabled=False, business_systems_enabled=True):
        app = _app_for(instance.DEMO)
    assert [path for path in WIDGET_ACTIONS_PATHS + WIDGET_PATHS if _mounted(app, path)] == []


def test_the_suite_runs_as_the_demo_instance():
    from app.main import app

    assert settings.chatbot_env == instance.DEMO
    assert all(_mounted(app, path) for path in DEMO_ONLY_PATHS)


# --- which instance ----------------------------------------------------------


def test_unset_reads_as_empty(monkeypatch):
    monkeypatch.delenv("CHATBOT_ENV", raising=False)
    assert Settings(_env_file=None).chatbot_env == ""


@pytest.mark.parametrize("env", ["", "Demo", "prod", "staging", " demo"])
def test_anything_but_demo_or_production_refuses_to_start(env):
    with patch.object(crm_events, "start") as start:
        with pytest.raises(instance.InstanceError, match="CHATBOT_ENV"):
            with TestClient(_app_for(env)):
                pass
    start.assert_not_called()


def test_importing_the_app_does_not_need_an_instance():
    env = {key: value for key, value in os.environ.items() if key != "CHATBOT_ENV"}
    result = subprocess.run(
        [sys.executable, "-c", "import app.main"], cwd=BACKEND, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("env", instance.INSTANCES)
def test_both_instances_start(env, no_demo_settings):
    with TestClient(_app_for(env)) as http:
        assert http.get("/health").status_code == 200


# --- demo-only settings ------------------------------------------------------


def test_every_demo_only_setting_is_a_setting_with_an_empty_default():
    for name in instance.DEMO_ONLY_SETTINGS:
        assert Settings.model_fields[name].default == "", name


@pytest.mark.parametrize("name", instance.DEMO_ONLY_SETTINGS)
def test_production_refuses_to_start_with_a_demo_only_setting(name, no_demo_settings):
    with patch.object(settings, name, "set-on-production"):
        with pytest.raises(instance.InstanceError, match=name.upper()):
            with TestClient(_app_for(instance.PRODUCTION)):
                pass


@pytest.mark.parametrize("name", instance.DEMO_ONLY_SETTINGS)
def test_demo_starts_with_a_demo_only_setting(name, no_demo_settings):
    with patch.object(settings, name, "set-on-demo"):
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200


# --- the database's instance record (CHAT-007) -------------------------------


def test_the_lifespan_checks_the_database_named_by_mysql_url():
    with patch.object(settings, "mysql_url", "mysql://app:pw@db.test:3306/chatbot"):
        with patch.object(tenancy_db, "check_database") as check:
            with TestClient(_app_for(instance.DEMO)):
                pass
    check.assert_called_once_with("mysql://app:pw@db.test:3306/chatbot", instance.DEMO)


def test_both_startup_refusals_are_one_error():
    # So a caller catching either name catches the refusals of both checks.
    assert instance.InstanceError is tenancy_db.InstanceError


def test_a_refused_database_starts_nothing():
    refusal = tenancy_db.InstanceError("this database belongs to the production instance")
    with patch.object(tenancy_db, "check_database", side_effect=refusal):
        with patch.object(crm_events, "start") as start:
            with pytest.raises(tenancy_db.InstanceError, match="production instance"):
                with TestClient(_app_for(instance.DEMO)):
                    pass
    start.assert_not_called()


def test_an_instance_that_is_not_one_is_refused_before_the_database_is_asked():
    with patch.object(tenancy_db, "check_database") as check:
        with pytest.raises(instance.InstanceError, match="CHATBOT_ENV"):
            with TestClient(_app_for("staging")):
                pass
    check.assert_not_called()


# --- the usage report (CHAT-TASK-140) ----------------------------------------


@pytest.fixture
def no_usage_run():
    """No usage report run before the test, and none left after it."""
    usage_report.reset()
    yield
    usage_report.stop()
    usage_report.reset()


def test_the_usage_report_starts_once_after_the_rest_and_stops_once_on_the_way_out():
    calls = []
    with patch.object(crm_events, "start", lambda: calls.append("crm events")), \
            patch.object(handover, "start_expiry_loop", lambda: calls.append("expiry loop")), \
            patch.object(usage_report, "start", lambda: calls.append("usage start")), \
            patch.object(usage_report, "stop", lambda: calls.append("usage stop")):
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200
            assert calls == ["crm events", "expiry loop", "usage start"]

    assert calls == ["crm events", "expiry loop", "usage start", "usage stop"]


def _refused_database():
    return patch.object(tenancy_db, "check_database", side_effect=tenancy_db.InstanceError("not this instance's"))


def _refused_bots():
    return patch("app.main.check_bots", side_effect=BotsError("no demo tenant"))


@pytest.mark.parametrize(
    "env, refusal, error",
    [
        ("staging", nullcontext, instance.InstanceError),
        (instance.DEMO, _refused_database, tenancy_db.InstanceError),
        (instance.DEMO, _refused_bots, BotsError),
    ],
)
def test_a_refused_start_starts_no_usage_report(env, refusal, error):
    with patch.object(usage_report, "start") as start, patch.object(usage_report, "stop") as stop:
        with refusal():
            with pytest.raises(error):
                with TestClient(_app_for(env)):
                    pass

    start.assert_not_called()
    stop.assert_not_called()


def _mistyped_switch(monkeypatch):
    monkeypatch.setattr(settings, "billing_report_enabled", "ture")


def _unset_secret(monkeypatch):
    monkeypatch.setattr(settings, "billing_report_enabled", "true")
    monkeypatch.delenv("ACUVEN_BILLING_API_SECRET")


@pytest.mark.parametrize("wrong, named", [(_mistyped_switch, "BILLING_REPORT_ENABLED"), (_unset_secret, "API_SECRET")])
def test_a_usage_report_set_wrongly_still_starts_and_logs_why(monkeypatch, caplog, no_usage_run, billing, wrong, named):  # noqa: F811
    wrong(monkeypatch)

    with caplog.at_level(logging.ERROR, logger=usage_report.logger.name):
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200

    assert usage_report._run is None
    assert list(billing.folder.iterdir()) == []
    assert any(
        entry.name == usage_report.logger.name and entry.levelno == logging.ERROR and named in entry.getMessage()
        for entry in caplog.records
    )


# --- the AI hub's configuration (CHAT-TASK-175) --------------------------------


def test_the_ai_hub_is_checked_after_the_bots_and_before_anything_starts():
    calls = []
    with patch("app.main.check_bots", lambda env: calls.append("bots")), \
            patch.object(ai_client, "check_configuration", lambda env: calls.append(f"ai hub {env}")), \
            patch.object(crm_events, "start", lambda: calls.append("crm events")), \
            patch.object(handover, "start_expiry_loop", lambda: calls.append("expiry loop")), \
            patch.object(usage_report, "start", lambda: calls.append("usage start")), \
            patch.object(usage_report, "stop", lambda: None), \
            patch.object(message_media, "start", lambda: calls.append("media start")), \
            patch.object(message_media, "stop", lambda: None):
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200

    assert calls == ["bots", "ai hub demo", "crm events", "expiry loop", "usage start", "media start"]


def _hub_refused(monkeypatch):
    return patch.object(ai_client, "check_configuration", side_effect=tenancy_db.InstanceError("AI_HUB_API_KEY"))


def _hub_mistyped(monkeypatch):
    monkeypatch.setattr(settings, "ai_hub_enabled", "ture")
    return nullcontext()


def _hub_on_and_empty(monkeypatch):
    monkeypatch.setattr(settings, "ai_hub_enabled", "true")
    for name in ("ai_hub_base_url", "ai_hub_client_id", "ai_hub_api_key", "ai_hub_tenant_slug"):
        monkeypatch.setattr(settings, name, "")
    return nullcontext()


@pytest.mark.parametrize(
    "wrong, named",
    [
        (_hub_refused, "AI_HUB_API_KEY"),
        (_hub_mistyped, "AI_HUB_ENABLED"),
        (_hub_on_and_empty, "AI_HUB_BASE_URL"),
    ],
)
def test_an_ai_hub_set_wrongly_refuses_to_start_and_starts_nothing(monkeypatch, wrong, named):
    with patch.object(crm_events, "start") as crm, \
            patch.object(handover, "start_expiry_loop") as expiry, \
            patch.object(usage_report, "start") as usage, \
            patch.object(message_media, "start") as media, \
            wrong(monkeypatch):
        with pytest.raises(instance.InstanceError, match=named):
            with TestClient(_app_for(instance.DEMO)):
                pass

    for started in (crm, expiry, usage, media):
        started.assert_not_called()


def test_switched_off_the_ai_hub_does_not_stop_the_start(monkeypatch):
    monkeypatch.setattr(settings, "ai_hub_enabled", " false ")
    monkeypatch.setattr(settings, "ai_hub_base_url", "not a url")

    with TestClient(_app_for(instance.DEMO)) as http:
        assert http.get("/health").status_code == 200


# --- the originals' thread (CHAT-TASK-147) -----------------------------------


def _calls_of_both(calls: list, fail: str | None = None):
    """The usage report's start and stop and the originals', each saying it ran; `fail` raises after saying so."""

    def said(name):
        def call():
            calls.append(name)
            if name == fail:
                raise RuntimeError(f"{name} failed")

        return call

    return (
        patch.object(usage_report, "start", said("usage start")),
        patch.object(usage_report, "stop", said("usage stop")),
        patch.object(message_media, "start", said("media start")),
        patch.object(message_media, "stop", said("media stop")),
    )


def test_the_originals_thread_starts_once_after_the_rest_and_stops_once_on_the_way_out():
    calls = []
    first, second, third, fourth = _calls_of_both(calls)
    with patch.object(crm_events, "start", lambda: calls.append("crm events")), \
            patch.object(handover, "start_expiry_loop", lambda: calls.append("expiry loop")), \
            first, second, third, fourth:
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200
            assert calls == ["crm events", "expiry loop", "usage start", "media start"]

    assert calls == ["crm events", "expiry loop", "usage start", "media start", "usage stop", "media stop"]


@pytest.mark.parametrize(
    "env, refusal, error",
    [
        ("staging", nullcontext, instance.InstanceError),
        (instance.DEMO, _refused_database, tenancy_db.InstanceError),
        (instance.DEMO, _refused_bots, BotsError),
    ],
)
def test_a_refused_start_starts_no_originals_thread(env, refusal, error):
    with patch.object(message_media, "start") as start, patch.object(message_media, "stop") as stop:
        with refusal():
            with pytest.raises(error):
                with TestClient(_app_for(env)):
                    pass

    start.assert_not_called()
    stop.assert_not_called()


@pytest.mark.parametrize(
    "fail, expected",
    [
        ("usage stop", ["usage start", "media start", "usage stop", "media stop"]),
        ("media stop", ["usage start", "media start", "usage stop", "media stop"]),
        ("media start", ["usage start", "media start", "usage stop", "media stop"]),
    ],
)
def test_one_failing_leaves_the_other_stopped(fail, expected):
    calls = []
    first, second, third, fourth = _calls_of_both(calls, fail)
    with first, second, third, fourth, suppress(Exception):
        with TestClient(_app_for(instance.DEMO)):
            pass

    assert calls == expected


def test_switched_off_the_lifespan_starts_no_originals_thread():
    started = []
    real = message_media.start
    with patch.object(message_media, "start", lambda: started.append(real())):
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200

    assert started == [None]


# --- the business systems (CHAT-TASK-191) -------------------------------------


def _business_systems_on(monkeypatch):
    monkeypatch.setattr(settings, "business_systems_enabled", True)
    monkeypatch.setattr(settings, "web_chat_enabled", True)
    monkeypatch.setattr(settings, "chatbot_secrets_key", base64.b64encode(bytes([2]) * 32).decode())
    monkeypatch.setattr(settings, "chatbot_secrets_key_previous", "")
    monkeypatch.setattr(settings, "redis_url", "redis://cache.example:6379/0")


def test_switched_off_the_lifespan_starts_no_manifest_thread_and_checks_nothing_more():
    started = []
    real = business_systems.start
    with patch.object(business_systems, "start", lambda: started.append(real())), \
            patch.object(business_systems.vault, "load_keys", side_effect=AssertionError("read a key")):
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200

    assert started == [None]


def test_the_business_systems_are_checked_after_the_ai_hub_and_their_thread_started_last(monkeypatch):
    _business_systems_on(monkeypatch)
    calls = []
    first, second, third, fourth = _calls_of_both(calls)
    real = business_systems.check_configuration
    with patch.object(ai_client, "check_configuration", lambda env: calls.append("ai hub")), \
            patch.object(business_systems, "check_configuration", lambda: calls.append("business check") or real()), \
            patch.object(business_systems, "check_keys", side_effect=AssertionError("the switch check's alone")), \
            patch.object(business_systems, "start", lambda: calls.append("business start")), \
            patch.object(business_systems, "stop", lambda: calls.append("business stop")), \
            patch.object(crm_events, "start", lambda: None), \
            first, second, third, fourth:
        with TestClient(_app_for(instance.DEMO)) as http:
            assert http.get("/health").status_code == 200
            assert calls == ["ai hub", "business check", "usage start", "media start", "business start"]

    assert calls[-3:] == ["usage stop", "media stop", "business stop"]


def _web_chat_off(monkeypatch):
    monkeypatch.setattr(settings, "web_chat_enabled", False)


def _no_secrets_key(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_secrets_key", "")


def _malformed_secrets_key(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_secrets_key", "plain-words-not-a-key")


def _no_redis(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "")


@pytest.mark.parametrize(
    "wrong, named",
    [
        (_web_chat_off, "WEB_CHAT_ENABLED"),
        (_no_secrets_key, "CHATBOT_SECRETS_KEY"),
        (_malformed_secrets_key, "CHATBOT_SECRETS_KEY"),
        (_no_redis, "REDIS_URL"),
    ],
)
def test_business_systems_on_without_what_they_need_refuse_to_start_and_start_nothing(monkeypatch, wrong, named):
    _business_systems_on(monkeypatch)
    wrong(monkeypatch)
    with patch.object(crm_events, "start") as crm, \
            patch.object(usage_report, "start") as usage, \
            patch.object(message_media, "start") as media, \
            patch.object(business_systems, "start") as started:
        with pytest.raises(instance.InstanceError, match=named) as refused:
            with TestClient(_app_for(instance.DEMO)):
                pass

    assert "plain-words-not-a-key" not in str(refused.value)
    assert "cache.example" not in str(refused.value)
    for start in (crm, usage, media, started):
        start.assert_not_called()


@pytest.mark.parametrize("fail", ["usage stop", "media stop", "business stop"])
def test_any_one_failing_to_stop_leaves_the_others_stopped(fail):
    calls = []
    first, second, third, fourth = _calls_of_both(calls, fail)

    def stop():
        calls.append("business stop")
        if fail == "business stop":
            raise RuntimeError("business stop failed")

    with first, second, third, fourth, \
            patch.object(business_systems, "start", lambda: calls.append("business start")), \
            patch.object(business_systems, "stop", stop), \
            suppress(Exception):
        with TestClient(_app_for(instance.DEMO)):
            pass

    assert calls == ["usage start", "media start", "business start", "usage stop", "media stop", "business stop"]


@pytest.mark.database_check
def test_without_mysql_url_the_app_refuses_to_start():
    with patch.object(settings, "mysql_url", ""):
        with pytest.raises(tenancy_db.InstanceError, match="MYSQL_URL must be set"):
            with TestClient(_app_for(instance.DEMO)):
                pass


@pytest.fixture
def migrated_as_demo(mysql_url, monkeypatch):
    """A database the deploy's migrations ran against as the demo instance."""
    at_head(monkeypatch, mysql_url, instance.DEMO)
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url


@pytest.fixture
def seeded_as_demo(migrated_as_demo):
    """That database with the industry demo tenant in it, as the deploy's demo seed writes it."""
    engine = tenancy_db.engine_from_url(migrated_as_demo, feature="the instance tests")
    try:
        with _configured(), engine.begin() as connection:
            seed_demo.seed(
                connection, actor=ACTOR, app_id=APP_ID, app_name=APP_NAME, waba_id=WABA_ID, display_number=NUMBER
            )
    finally:
        engine.dispose()
    yield migrated_as_demo


@pytest.mark.integration
def test_the_app_starts_on_the_database_its_migrations_wrote(seeded_as_demo):
    with TestClient(_app_for(instance.DEMO)) as http:
        assert http.get("/health").status_code == 200


@pytest.mark.integration
def test_the_demo_refuses_to_start_before_the_demo_seed(migrated_as_demo):
    with patch.object(crm_events, "start") as start:
        with pytest.raises(BotsError, match="demo seed"):
            with TestClient(_app_for(instance.DEMO)):
                pass
    start.assert_not_called()


@pytest.mark.integration
def test_the_app_refuses_the_other_instances_database(migrated_as_demo, no_demo_settings):
    with pytest.raises(tenancy_db.InstanceError) as refused:
        with TestClient(_app_for(instance.PRODUCTION)):
            pass

    assert "demo instance" in str(refused.value)
    assert "CHATBOT_ENV=production" in str(refused.value)


@pytest.mark.integration
def test_the_app_refuses_a_database_nobody_migrated(mysql_url):
    empty(mysql_url)
    with patch.object(settings, "mysql_url", mysql_url):
        with pytest.raises(tenancy_db.InstanceError, match="migrations have not run"):
            with TestClient(_app_for(instance.DEMO)):
                pass
