"""The deploy's check before every switch (app/switch_check.py).

What it decides from the database's migration revision is tested with the
revision handed in, and again against a real MySQL (integration); how it
reports, and that it runs the app's own startup checks, without one.
"""
import base64
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from app import main, switch_check
from app.integrations import refresh as business_systems
from app.services import ai_client, message_media, person_notice, usage_report
from app.tenancy import db
from tests.test_migrations import HEAD, VERSION_TABLE, at_head, empty, migrate, raw
from tests.test_usage_report import API_KEY, SECRET, billing  # noqa: F401


def _set_revision(url, revision):
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"UPDATE {VERSION_TABLE} SET version_num = %s", (revision,))
    finally:
        conn.close()


def test_the_image_migrations_are_found_from_the_module():
    """As in the image, where alembic.ini sits beside the app package."""
    assert switch_check.image_migrations().get_heads() == [HEAD]


def _decided(current):
    """`check_revision` against the image's own migrations, the database saying `current`."""
    context = MagicMock()
    context.get_current_revision.return_value = current
    with patch.object(db, "engine_from_url", MagicMock()), \
            patch.object(switch_check.MigrationContext, "configure", return_value=context):
        return switch_check.check_revision("mysql://unused", switch_check.image_migrations())


@pytest.mark.parametrize("current", [HEAD, "9999_later"])
def test_the_head_and_a_revision_newer_than_the_image_pass(current):
    assert _decided(current) == current


@pytest.mark.parametrize("current, refusal", [("0006", "have not reached"), ("0001", "have not reached"), (None, "never run")])
def test_a_revision_behind_the_head_or_none_is_refused(current, refusal):
    with pytest.raises(db.InstanceError, match=refusal):
        _decided(current)


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


@pytest.mark.integration
def test_a_database_at_the_image_head_passes(migrated):
    assert switch_check.check_revision(migrated, switch_check.image_migrations()) == HEAD


@pytest.mark.integration
def test_a_database_newer_than_the_image_passes(migrated):
    """The rollback `migrate` off is for: a revision this image has never heard of."""
    _set_revision(migrated, "9999_later")

    assert switch_check.check_revision(migrated, switch_check.image_migrations()) == "9999_later"


@pytest.mark.integration
def test_a_database_the_migrations_have_not_reached_is_refused(mysql_url, monkeypatch):
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo", target="0006", real=True)

    with pytest.raises(db.InstanceError, match="migrate on") as refused:
        switch_check.check_revision(mysql_url, switch_check.image_migrations())

    assert f"at migration 0006 and this image's migrations go on to {HEAD}" in str(refused.value)
    assert mysql_url not in str(refused.value)


@pytest.mark.integration
def test_a_database_never_migrated_is_refused(mysql_url):
    empty(mysql_url)

    with pytest.raises(db.InstanceError, match="never run"):
        switch_check.check_revision(mysql_url, switch_check.image_migrations())


@pytest.mark.database_check
def test_an_unreachable_database_is_refused_without_its_password():
    with pytest.raises(db.InstanceError, match="MYSQL_URL") as refused:
        switch_check.check_revision("mysql://app:s3cret%21@127.0.0.1:1/chatbot", switch_check.image_migrations())

    for shown in (str(refused.value), str(refused.value.__cause__)):
        assert "s3cret" not in shown


def test_the_startup_checks_run_in_the_lifespan_order():
    calls = []
    with patch.object(switch_check.instance, "check", lambda env, settings: calls.append("instance")), \
            patch.object(db, "check_database", lambda url, env: calls.append("database")), \
            patch.object(switch_check, "check_revision", lambda url, script: calls.append("revision") or HEAD), \
            patch.object(main, "check_bots", lambda env: calls.append("bots")), \
            patch.object(person_notice, "check_configuration", lambda: None):
        assert switch_check.check("demo") == HEAD

    assert calls == ["instance", "revision", "database", "bots"]


@pytest.mark.parametrize("error", [db.InstanceError("behind; migrate on"), main.BotsError("no demo tenant")])
def test_a_refusal_exits_non_zero_and_says_why(capsys, error):
    def refuse(env):
        raise error

    with patch.object(switch_check, "check", refuse):
        assert switch_check.run() == 1

    assert f"the switch check refused: {error}" in capsys.readouterr().err


def test_a_pass_exits_zero(capsys):
    with patch.object(switch_check, "check", lambda env: HEAD):
        assert switch_check.run() == 0

    assert f"database is at migration {HEAD}" in capsys.readouterr().out


# --- the usage report's configuration (CHAT-TASK-140) ---------------------------


@contextmanager
def _the_four_pass(calls: list):
    """The four checks before the usage report's, each passing and saying it ran; the last of all, passing."""
    with patch.object(switch_check.instance, "check", lambda env, read_from: calls.append("instance")), \
            patch.object(db, "check_database", lambda url, env: calls.append("database")), \
            patch.object(switch_check, "check_revision", lambda url, script: calls.append("revision") or HEAD), \
            patch.object(main, "check_bots", lambda env: calls.append("bots")), \
            patch.object(person_notice, "check_configuration", lambda: None):
        yield


def test_the_usage_report_is_checked_after_the_four():
    calls = []
    with _the_four_pass(calls), \
            patch.object(usage_report, "check_configuration", lambda env: calls.append(f"billing {env}")):
        assert switch_check.check("demo") == HEAD

    assert calls == ["instance", "revision", "database", "bots", "billing demo"]


@pytest.mark.parametrize("switch", ["", "false"])
def test_switched_off_the_check_passes_as_before(monkeypatch, capsys, switch):
    monkeypatch.setattr(switch_check.settings,"billing_report_enabled", switch)
    with _the_four_pass([]):
        assert switch_check.run() == 0

    assert f"the switch check passed: the database is at migration {HEAD}" in capsys.readouterr().out


def test_switched_on_and_configured_the_check_passes_and_makes_no_file(monkeypatch, capsys, billing):  # noqa: F811
    monkeypatch.setattr(switch_check.settings,"billing_report_enabled", "true")
    with _the_four_pass([]):
        assert switch_check.run() == 0

    assert "the switch check passed" in capsys.readouterr().out
    assert list(billing.folder.iterdir()) == []


def _mistyped_switch(monkeypatch, folder):
    monkeypatch.setattr(switch_check.settings,"billing_report_enabled", "ture")


def _unset_secret(monkeypatch, folder):
    monkeypatch.setattr(switch_check.settings,"billing_report_enabled", "true")
    monkeypatch.delenv("ACUVEN_BILLING_API_SECRET")


def _no_folder(monkeypatch, folder):
    monkeypatch.setattr(switch_check.settings,"billing_report_enabled", "true")
    monkeypatch.setenv("ACUVEN_BILLING_OUTBOX_PATH", str(folder / "missing" / "outbox.sqlite3"))


@pytest.mark.parametrize(
    "wrong, named",
    [
        (_mistyped_switch, "BILLING_REPORT_ENABLED"),
        (_unset_secret, "API_SECRET"),
        (_no_folder, "ACUVEN_BILLING_OUTBOX_PATH"),
    ],
)
def test_a_usage_report_set_wrongly_exits_non_zero_naming_the_variable(monkeypatch, capsys, billing, wrong, named):  # noqa: F811
    wrong(monkeypatch, billing.folder)
    with _the_four_pass([]):
        assert switch_check.run() == 1

    refused = capsys.readouterr().err
    assert refused.startswith("the switch check refused: ")
    assert named in refused
    for secret in (API_KEY, SECRET):
        assert secret not in refused
    assert list(billing.folder.iterdir()) == []


# --- the AI hub's configuration (CHAT-TASK-175) -----------------------------------


def test_the_ai_hub_is_checked_after_the_bots_and_before_the_usage_report():
    calls = []
    with _the_four_pass(calls), \
            patch.object(ai_client, "check_configuration", lambda env: calls.append(f"ai hub {env}")), \
            patch.object(usage_report, "check_configuration", lambda env: calls.append(f"billing {env}")):
        assert switch_check.check("demo") == HEAD

    assert calls == ["instance", "revision", "database", "bots", "ai hub demo", "billing demo"]


# Plain words, not the shape of a real key.
HUB_KEY = "plain-words-standing-in-for-the-ai-hub-key"


def _hub_mistyped(monkeypatch):
    monkeypatch.setattr(switch_check.settings, "ai_hub_enabled", "ture")


def _hub_without_an_address(monkeypatch):
    monkeypatch.setattr(switch_check.settings, "ai_hub_enabled", "true")
    monkeypatch.setattr(switch_check.settings, "ai_hub_base_url", "")
    monkeypatch.setattr(switch_check.settings, "ai_hub_api_key", HUB_KEY)


def _hub_with_the_usage_report(monkeypatch):
    monkeypatch.setattr(switch_check.settings, "ai_hub_enabled", "true")
    monkeypatch.setattr(switch_check.settings, "ai_hub_base_url", "http://ai-billing-hub:8000/anthropic")
    monkeypatch.setattr(switch_check.settings, "ai_hub_client_id", "chatbot-client-words")
    monkeypatch.setattr(switch_check.settings, "ai_hub_api_key", HUB_KEY)
    monkeypatch.setattr(switch_check.settings, "anthropic_api_key", "")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(switch_check.settings, "billing_report_enabled", "true")


@pytest.mark.parametrize(
    "wrong, named",
    [
        (_hub_mistyped, "AI_HUB_ENABLED"),
        (_hub_without_an_address, "AI_HUB_BASE_URL"),
        (_hub_with_the_usage_report, "BILLING_REPORT_ENABLED"),
    ],
)
def test_an_ai_hub_set_wrongly_exits_non_zero_naming_the_variable(monkeypatch, capsys, wrong, named):
    wrong(monkeypatch)
    with _the_four_pass([]), \
            patch.object(usage_report, "check_configuration", lambda env: pytest.fail("checked past the refusal")):
        assert switch_check.run() == 1

    refused = capsys.readouterr().err
    assert refused.startswith("the switch check refused: ")
    assert named in refused
    assert HUB_KEY not in refused
    assert "ai-billing-hub" not in refused


# --- the business systems (CHAT-TASK-191) -----------------------------------------


def test_the_business_systems_are_checked_after_the_ai_hub_and_before_the_usage_report():
    calls = []
    with _the_four_pass(calls), \
            patch.object(ai_client, "check_configuration", lambda env: calls.append("ai hub")), \
            patch.object(business_systems, "check_configuration", lambda: calls.append("business")), \
            patch.object(business_systems, "check_keys", lambda: calls.append("keys")), \
            patch.object(usage_report, "check_configuration", lambda env: calls.append("billing")):
        assert switch_check.check("demo") == HEAD

    assert calls == ["instance", "revision", "database", "bots", "ai hub", "business", "keys", "billing"]


def test_switched_off_the_business_systems_read_nothing(capsys):
    with _the_four_pass([]), \
            patch.object(business_systems.vault, "load_keys", side_effect=AssertionError("read a key")), \
            patch.object(business_systems, "unreadable_keys", side_effect=AssertionError("read the keys")):
        assert switch_check.run() == 0

    assert capsys.readouterr().out == f"the switch check passed: the database is at migration {HEAD}\n"


def _business_on(monkeypatch):
    monkeypatch.setattr(switch_check.settings, "business_systems_enabled", True)
    monkeypatch.setattr(switch_check.settings, "web_chat_enabled", True)
    monkeypatch.setattr(switch_check.settings, "chatbot_secrets_key", base64.b64encode(bytes([2]) * 32).decode())
    monkeypatch.setattr(switch_check.settings, "chatbot_secrets_key_previous", "")
    monkeypatch.setattr(switch_check.settings, "redis_url", "redis://cache.example:6379/0")


@pytest.mark.parametrize(
    "name, value, named",
    [
        ("web_chat_enabled", False, "WEB_CHAT_ENABLED"),
        ("chatbot_secrets_key", "", "CHATBOT_SECRETS_KEY"),
        ("chatbot_secrets_key", "plain-words-not-a-key", "CHATBOT_SECRETS_KEY"),
        ("redis_url", "", "REDIS_URL"),
    ],
)
def test_business_systems_on_without_what_they_need_exit_non_zero_naming_it(monkeypatch, capsys, name, value, named):
    _business_on(monkeypatch)
    monkeypatch.setattr(switch_check.settings, name, value)
    with _the_four_pass([]), \
            patch.object(business_systems, "check_keys", side_effect=AssertionError("checked past the refusal")):
        assert switch_check.run() == 1

    refused = capsys.readouterr().err
    assert refused.startswith("the switch check refused: BUSINESS_SYSTEMS_ENABLED is on but ")
    assert named in refused
    assert "plain-words-not-a-key" not in refused
    assert "cache.example" not in refused


def test_a_key_that_does_not_open_exits_non_zero_naming_its_row(monkeypatch, capsys):
    _business_on(monkeypatch)
    with _the_four_pass([]), \
            patch.object(db, "engine_from_url", MagicMock()), \
            patch.object(business_systems, "unreadable_keys", return_value=["integration_key.secret_enc of the row id=4"]):
        assert switch_check.run() == 1

    refused = capsys.readouterr().err
    assert refused.startswith("the switch check refused: ")
    assert "integration_key.secret_enc of the row id=4" in refused


def test_business_systems_on_and_every_key_opening_pass(monkeypatch, capsys):
    _business_on(monkeypatch)
    with _the_four_pass([]), \
            patch.object(db, "engine_from_url", MagicMock()), \
            patch.object(business_systems, "unreadable_keys", return_value=[]):
        assert switch_check.run() == 0

    assert "the switch check passed" in capsys.readouterr().out


# --- the originals' directory (CHAT-TASK-147) -------------------------------------


def test_the_originals_directory_is_checked_after_the_usage_report():
    calls = []
    with _the_four_pass(calls), \
            patch.object(usage_report, "check_configuration", lambda env: calls.append("billing")), \
            patch.object(message_media, "check_configuration", lambda: calls.append("media")):
        assert switch_check.check("demo") == HEAD

    assert calls == ["instance", "revision", "database", "bots", "billing", "media"]


def test_switched_on_without_the_directory_exits_non_zero_saying_why(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(switch_check.settings, "media_store_enabled", True)
    monkeypatch.setattr(switch_check.settings, "media_dir", str(tmp_path / "not-mounted"))
    with _the_four_pass([]):
        assert switch_check.run() == 1

    refused = capsys.readouterr().err
    assert refused.startswith("the switch check refused: ")
    assert "MEDIA_DIR" in refused and "mounted" in refused
    assert not (tmp_path / "not-mounted").exists()


def test_switched_on_with_the_directory_passes_and_leaves_nothing_in_it(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(switch_check.settings, "media_store_enabled", True)
    monkeypatch.setattr(switch_check.settings, "media_dir", str(tmp_path))
    with _the_four_pass([]):
        assert switch_check.run() == 0

    assert f"the switch check passed: the database is at migration {HEAD}" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_switched_off_without_the_directory_the_check_passes_as_before(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(switch_check.settings, "media_dir", str(tmp_path / "not-mounted"))
    with _the_four_pass([]):
        assert switch_check.run() == 0

    assert capsys.readouterr().out == f"the switch check passed: the database is at migration {HEAD}\n"


# --- telling a colleague that a customer waits (DESIGN_WAITING_NOTICE.md) -----------


def test_the_waiting_customers_are_checked_last():
    calls = []
    with _the_four_pass(calls), \
            patch.object(message_media, "check_configuration", lambda: calls.append("media")), \
            patch.object(person_notice, "check_configuration", lambda: calls.append("waiting")):
        assert switch_check.check("demo") == HEAD

    assert calls == ["instance", "revision", "database", "bots", "media", "waiting"]


def test_a_channel_with_nobody_to_tell_exits_non_zero_saying_why(capsys):
    def refuse():
        raise db.InstanceError("channel 3 has no admin numbers")

    with _the_four_pass([]), patch.object(person_notice, "check_configuration", refuse):
        assert switch_check.run() == 1

    assert "the switch check refused: channel 3 has no admin numbers" in capsys.readouterr().err
