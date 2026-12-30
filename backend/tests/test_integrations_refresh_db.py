"""Which manifests are due, and which keys do not open, against a database (CHAT-TASK-191).

DESIGN_INTEGRATION.md 15.11. Every test here is marked `integration` and
starts from a database migrated to head as the demo instance, its rows
written straight in. The fetch itself is CHAT-TASK-185's and tested there:
here it is replaced by one that records what it was asked for.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import base64
from datetime import datetime
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import refresh
from app.integrations import service as integrations
from app.tenancy import db as tenancy_db
from app.tenancy import vault
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([2]) * 32).decode()
OTHER_KEY = base64.b64encode(bytes([3]) * 32).decode()
NOW = datetime(2026, 12, 30, 12, 0, 0)
MOMENT = "2026-12-30 08:00:00.000"
AN_HOUR_AGO = "2026-12-30 11:00:00.000"
NOT_QUITE_AN_HOUR_AGO = "2026-12-30 11:00:00.001"
TWO_HOURS_AGO = "2026-12-30 10:00:00.000"


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _integration(url, tenant_id, number, *, status="active", checked_at=None) -> int:
    return _insert(
        url,
        "integration",
        {
            "tenant_id": tenant_id,
            "public_id": f"ig_{number:024x}",
            "kind": f"shop{number}",
            "name": f"Example shop {number}",
            "base_url": "https://shop.example.com",
            "tenant_ref": "tenant-apple",
            "status": status,
            "checked_at": checked_at,
            "created_at": MOMENT,
            "updated_at": MOMENT,
        },
    )


def _sealed(table, column, key=KEY) -> bytes:
    with patch.multiple(settings, chatbot_secrets_key=key, chatbot_secrets_key_previous=""):
        return vault.encrypt("a-key-of-plain-words", table=table, column=column)


def _key(url, integration_id, version, *, status="current", direction="outbound", sealed=None) -> int:
    if status != "revoked" and sealed is None:
        sealed = _sealed("integration_key", "secret_enc")
    return _insert(
        url,
        "integration_key",
        {
            "integration_id": integration_id,
            "direction": direction,
            "key_version": version,
            "secret_enc": None if status == "revoked" else sealed,
            "status": status,
            "created_at": MOMENT,
            "updated_at": MOMENT,
        },
    )


@pytest.fixture
def database(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setattr(settings, "mysql_url", mysql_url)
    monkeypatch.setattr(settings, "chatbot_secrets_key", KEY)
    monkeypatch.setattr(settings, "chatbot_secrets_key_previous", "")
    engine = tenancy_db.engine_from_url(mysql_url, feature="the refresh tests")
    yield mysql_url, engine
    engine.dispose()


# --- what is due


def test_only_the_enabled_integrations_of_active_tenants_never_checked_or_an_hour_ago_are_due(database):
    url, engine = database
    active = _insert(url, "tenant", tenant_row("acuven"))
    suspended = _insert(url, "tenant", tenant_row("second-shop", status="suspended"))
    never = _integration(url, active, 1)
    an_hour = _integration(url, active, 2, checked_at=AN_HOUR_AGO)
    two_hours = _integration(url, active, 3, checked_at=TWO_HOURS_AGO)
    _integration(url, active, 4, checked_at=NOT_QUITE_AN_HOUR_AGO)
    _integration(url, active, 5, status="disabled")
    _integration(url, suspended, 6)

    with engine.connect() as connection:
        found = refresh.due(connection, NOW)

    # Never checked first, then the longest ago.
    assert found == [never, two_hours, an_hour]


def test_each_due_is_fetched_and_one_raising_leaves_the_next_fetched(database):
    url, engine = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    first = _integration(url, tenant, 1)
    second = _integration(url, tenant, 2, checked_at=TWO_HOURS_AGO)
    _integration(url, tenant, 3, checked_at=NOT_QUITE_AN_HOUR_AGO)
    fetched = []

    def fetch(engine_, integration_id):
        assert engine_ is engine
        fetched.append(integration_id)
        if integration_id == first:
            raise integrations.service.Refused("no current outbound key")

    with patch.object(integrations, "fetch_manifest", fetch):
        assert refresh.refresh_due(engine, NOW) == [first, second]

    assert fetched == [first, second]


def test_nothing_due_fetches_nothing(database):
    url, engine = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    _integration(url, tenant, 1, status="disabled")

    with patch.object(integrations, "fetch_manifest", side_effect=AssertionError("fetched")):
        assert refresh.refresh_due(engine, NOW) == []


# --- the keys, before a deploy


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setattr(settings, "business_systems_enabled", True)
    monkeypatch.setattr(settings, "web_chat_enabled", True)
    monkeypatch.setattr(settings, "redis_url", "redis://cache.example:6379/0")


def _channel(url, tenant_id, **keys) -> int:
    bot = _insert(url, "bot", bot_row(tenant_id, "web-bot"))
    return _insert(url, "channel", webchat_row(tenant_id, bot, **keys))


def test_every_key_opening_passes_and_the_revoked_are_not_asked(database, switched_on):
    url, _engine = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    integration = _integration(url, tenant, 1)
    _key(url, integration, 1, status="revoked")
    _key(url, integration, 2)
    _key(url, integration, 1, direction="inbound")
    _channel(url, tenant, identity_key_enc=_sealed("channel", "identity_key_enc"))

    refresh.check_keys()


def test_a_key_that_does_not_open_is_refused_naming_its_table_and_row_and_the_startup_goes_on(database, switched_on):
    url, _engine = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    integration = _integration(url, tenant, 1)
    good = _key(url, integration, 1)
    wrong = _key(url, integration, 2, status="next", sealed=_sealed("integration_key", "secret_enc", OTHER_KEY))
    # Sealed for the current key's column: a ciphertext moved to another column does not open.
    channel = _channel(
        url,
        tenant,
        identity_key_enc=_sealed("channel", "identity_key_enc"),
        identity_key_previous_enc=_sealed("channel", "identity_key_enc"),
    )

    with pytest.raises(tenancy_db.InstanceError) as refused:
        refresh.check_keys()

    said = str(refused.value)
    assert said.startswith("BUSINESS_SYSTEMS_ENABLED is on and these keys cannot be opened")
    assert f"integration_key.secret_enc of the row id={wrong}" in said
    assert f"channel.identity_key_previous_enc of the row id={channel}" in said
    assert f"channel.identity_key_enc of the row id={channel}" not in said
    assert f"integration_key.secret_enc of the row id={good};" not in said
    for value in (KEY, OTHER_KEY, "a-key-of-plain-words"):
        assert value not in said
    # What the lifespan asks does not read them.
    refresh.check_configuration()


def test_switched_off_a_key_that_does_not_open_is_not_asked(database):
    url, _engine = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    integration = _integration(url, tenant, 1)
    _key(url, integration, 1, sealed=_sealed("integration_key", "secret_enc", OTHER_KEY))

    refresh.check_keys()
