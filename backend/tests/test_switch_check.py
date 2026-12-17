"""The deploy's check before a switch without migrating (app/switch_check.py).

What it decides from the database's migration revision is tested with the
revision handed in, and again against a real MySQL (integration); how it
reports, and that it runs the app's own startup checks, without one.
"""
from unittest.mock import MagicMock, patch

import pytest

from app import main, switch_check
from app.tenancy import db
from tests.test_migrations import HEAD, VERSION_TABLE, empty, migrate, raw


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
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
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
            patch.object(main, "check_bots", lambda env: calls.append("bots")):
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
