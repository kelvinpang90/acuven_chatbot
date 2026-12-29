"""Integrations, their keys and their manifest, against a database (CHAT-TASK-184, 185).

DESIGN_INTEGRATION.md 3.2 (I-1, I-4 to I-7) and 15.7, and the rules common to
15.7 to 15.14. Every test here is marked `integration` and starts from a
database migrated to head as the demo instance, unless it says otherwise, with
a tenant, its web chat channel and bot written straight in. The operations are
called in a transaction of the test's, as the commands will call them, and the
clock is held at `NOW`. Names, addresses and keys are plainly examples. The
manifest is fetched from the client tests' stand-in transport, which answers
from a list and touches no network.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import base64
import json
import logging
import re
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from unittest.mock import patch

import httpx
import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.integrations import service as integrations
from app.tenancy import db as tenancy_db
from app.tenancy import service, vault
from tests.test_business_systems_migration import action_row
from tests.test_integrations_client import MANIFEST, MANIFEST_AS_WRITTEN, MANIFEST_OK, Recorder, reply
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([2]) * 32).decode()
OTHER_KEY = base64.b64encode(bytes([3]) * 32).decode()
ACTOR = "kelvin"
SLUG = "acuven"
OTHER_SLUG = "second-shop"
NOW = datetime(2026, 12, 6, 12, 0, 0)
NOW_SQL = "2026-12-06 12:00:00.000"
# A day before NOW, exactly, and a millisecond after that.
A_DAY_AGO = "2026-12-05 12:00:00.000"
NOT_QUITE_A_DAY_AGO = "2026-12-05 12:00:00.001"
EARLIER = "2026-12-06 09:00:00.000"
# An hour before NOW, exactly, a millisecond after that, and a millisecond before.
AN_HOUR_AGO = "2026-12-06 11:00:00.000"
NOT_QUITE_AN_HOUR_AGO = "2026-12-06 11:00:00.001"
JUST_OVER_AN_HOUR_AGO = "2026-12-06 10:59:59.999"
SHOP = {
    "kind": "shop",
    "name": "Example shop",
    "base_url": "https://shop.example.com",
    "tenant_ref": "tenant-apple",
}
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0
OUT, IN = "outbound", "inbound"


@contextmanager
def keys(current: str = KEY):
    with patch.multiple(settings, chatbot_secrets_key=current, chatbot_secrets_key_previous=""):
        yield


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys():
        yield


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in ("integration", "integration_key", "config_change")
    }


def _keys(url, integration_id, direction=None) -> list[dict]:
    where, params = "integration_id = %s", [integration_id]
    if direction is not None:
        where += " AND direction = %s"
        params.append(direction)
    return _rows(url, f"SELECT * FROM integration_key WHERE {where} ORDER BY direction, key_version", params)


def _statuses(url, integration_id, direction) -> dict[int, str]:
    return {row["key_version"]: row["status"] for row in _keys(url, integration_id, direction)}


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    engine: object


def _world(url, monkeypatch, env) -> World:
    at_head(monkeypatch, url, env)
    monkeypatch.setenv("CHATBOT_ENV", env)
    tenant = _insert(url, "tenant", tenant_row(SLUG))
    _insert(url, "tenant", tenant_row(OTHER_SLUG))
    bot = _insert(url, "bot", bot_row(tenant, "web-bot"))
    channel = _insert(url, "channel", webchat_row(tenant, bot))
    return World(url, tenant, channel, tenancy_db.engine_from_url(url, feature="the integration service tests"))


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


def _run(world, operation, **arguments):
    """One operation in a transaction of its own, committed."""
    with world.engine.begin() as connection:
        return operation(connection, actor=ACTOR, **arguments)


def _read(world, read, *arguments, **options):
    with world.engine.begin() as connection:
        return read(connection, *arguments, **options)


def _create(world, slug=SLUG, **overrides) -> integrations.Created:
    return _run(world, integrations.create_integration, slug=slug, **{**SHOP, **overrides})


def _generate(world, direction, slug=SLUG, kind="shop") -> integrations.GeneratedKey:
    return _run(world, integrations.generate_key, slug=slug, kind=kind, direction=direction)


def _switch(world, direction=OUT):
    return _run(world, integrations.switch_key, slug=SLUG, kind="shop", direction=direction)


def _revoke(world, direction, version):
    return _run(world, integrations.revoke_key, slug=SLUG, kind="shop", direction=direction, key_version=version)


def _update(world, **arguments):
    return _run(world, integrations.update_integration, slug=SLUG, kind="shop", **arguments)


def _enable(world, integration_id) -> None:
    # Enabling is CHAT-TASK-185's; written straight in here.
    _execute(world.url, "UPDATE integration SET status = 'active' WHERE id = %s", (integration_id,))


_invocations = iter(range(1, 10**6))


def _action(world, integration_id, **overrides) -> int:
    return _insert(
        world.url,
        "business_action",
        action_row(world.tenant, integration_id, world.channel, f"invocation-{next(_invocations)}", **overrides),
    )


# --- making one


def test_a_new_integration_is_disabled_with_a_public_id_and_recorded(world):
    made = _create(world)

    [row] = _rows(world.url, "SELECT * FROM integration")
    assert re.fullmatch(r"ig_[0-9a-f]{24}", made.public_id)
    assert (row["id"], row["public_id"], row["status"]) == (made.id, made.public_id, "disabled")
    assert (row["kind"], row["name"], row["base_url"], row["tenant_ref"]) == (
        "shop", "Example shop", "https://shop.example.com", "tenant-apple"
    )
    assert row["manifest"] is None and row["checked_at"] is None and row["check_error"] is None
    assert row["created_at"] == row["updated_at"] == NOW
    assert _keys(world.url, made.id) == []
    [record] = _records(world.url)
    assert (record["tenant_id"], record["actor"], record["action"]) == (world.tenant, ACTOR, "integration.create")
    assert (record["target_type"], record["target_id"]) == ("integration", made.id)
    assert record["changes"] == {
        "tenant_id": {"from": None, "to": world.tenant},
        "public_id": {"from": None, "to": made.public_id},
        "kind": {"from": None, "to": "shop"},
        "name": {"from": None, "to": "Example shop"},
        "base_url": {"from": None, "to": "https://shop.example.com"},
        "tenant_ref": {"from": None, "to": "tenant-apple"},
        "status": {"from": None, "to": "disabled"},
    }


def test_the_address_is_stored_as_an_allowed_origin_is(world):
    _create(world, base_url="HTTPS://Shop.Example.COM:443", name="  Example shop \n")

    [row] = _rows(world.url, "SELECT base_url, name FROM integration")
    assert row == {"base_url": "https://shop.example.com", "name": "Example shop"}


def test_a_second_of_the_same_kind_in_a_tenant_is_refused_and_another_is_not(world):
    """I-1: one system of each kind in a tenant; another kind, or another tenant, is."""
    _create(world)
    before = _everything(world.url)

    with pytest.raises(service.AlreadyExists, match="already has a shop integration"):
        _create(world, base_url="https://other.example.com")

    assert _everything(world.url) == before
    _create(world, kind="crm", base_url="https://crm.example.com")
    _create(world, slug=OTHER_SLUG)
    assert len(_rows(world.url, "SELECT id FROM integration")) == 3


@pytest.mark.parametrize(
    ("overrides", "says"),
    [
        ({"kind": "my_shop"}, "kind"),
        ({"kind": "s"}, "kind"),
        ({"name": ""}, "integration name"),
        ({"base_url": "https://203.0.113.7"}, "address"),
        ({"base_url": "https://shop.example.com/api"}, "address"),
        ({"base_url": "https://shop.example.com?x=1"}, "address"),
        ({"base_url": "http://shop.example.com"}, "address"),
        ({"tenant_ref": ""}, "tenant_ref"),
        ({"tenant_ref": "tenant apple"}, "tenant_ref"),
    ],
)
def test_a_value_section_15_7_does_not_take_is_refused_and_nothing_is_written(world, overrides, says):
    before = _everything(world.url)

    with pytest.raises(service.Refused, match=says):
        _create(world, **overrides)

    assert _everything(world.url) == before


def test_a_tenant_not_there_is_not_found(world):
    with pytest.raises(service.NotFound, match="no tenant has the slug 'nobody'"):
        _create(world, slug="nobody")


def test_the_demo_instance_takes_a_local_address(world):
    _create(world, base_url="http://localhost:8080")

    assert _rows(world.url, "SELECT base_url FROM integration") == [{"base_url": "http://localhost:8080"}]


def test_the_production_instance_does_not(mysql_url, monkeypatch):
    production = _world(mysql_url, monkeypatch, "production")
    try:
        with pytest.raises(service.Refused, match="only the demo instance"):
            _create(production, base_url="http://localhost:8080")
        assert _rows(production.url, "SELECT id FROM integration") == []
    finally:
        production.engine.dispose()


# --- changing it


def test_the_name_changes_any_time_and_the_same_name_is_no_change(world):
    made = _create(world)
    _enable(world, made.id)

    assert _update(world, name="New name") == service.Outcome(made.id, True)
    assert _update(world, name=" New name ") == service.Outcome(made.id, False)

    [row] = _rows(world.url, "SELECT name, status FROM integration")
    assert row == {"name": "New name", "status": "active"}
    [_created, record] = _records(world.url)
    assert record["action"] == "integration.update"
    assert record["changes"] == {"name": {"from": "Example shop", "to": "New name"}}


def test_the_same_address_given_again_is_no_change_even_while_enabled(world):
    made = _create(world)
    _enable(world, made.id)

    assert _update(world, base_url="https://SHOP.example.com") == service.Outcome(made.id, False)
    assert len(_records(world.url)) == 1


@pytest.fixture(params=["base_url", "tenant_ref"])
def moving(request):
    """The two changes 15.7 judges, each with a value other than SHOP's."""
    return {"base_url": "https://new-shop.example.com", "tenant_ref": "tenant-pear"}[request.param], request.param


def _move(world, moving, **arguments):
    value, column = moving
    return _update(world, **{column: value}, **arguments)


def test_a_new_address_or_tenant_ref_is_refused_while_enabled(world, moving):
    made = _create(world)
    _enable(world, made.id)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="is active: its address and tenant_ref change only while it is disabled"):
        _move(world, moving)

    assert _everything(world.url) == before


@pytest.mark.parametrize(
    "overrides",
    [
        # A card not expired yet.
        {"status": "draft", "expires_at": "2026-12-06 12:00:00.001"},
        # Sent less than a day ago, and still being sent or not known.
        {"status": "sending", "sent_at": NOT_QUITE_A_DAY_AGO},
        {"status": "unknown", "sent_at": NOT_QUITE_A_DAY_AGO},
        {"status": "unknown", "sent_at": EARLIER},
    ],
    ids=["draft", "sending", "unknown", "unknown-recent"],
)
def test_a_write_not_finished_holds_a_new_address_back(world, moving, overrides):
    made = _create(world)
    _action(world, made.id, subject=None, **overrides)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="done twice"):
        _move(world, moving, same_system=True)

    assert _everything(world.url) == before


@pytest.mark.parametrize(
    "overrides",
    [
        # Expired at NOW exactly: "full is reached".
        {"status": "draft", "expires_at": NOW_SQL},
        {"status": "draft", "expires_at": EARLIER},
        # Sent a day ago exactly.
        {"status": "sending", "sent_at": A_DAY_AGO},
        {"status": "unknown", "sent_at": A_DAY_AGO},
        # Settled ones, however recent.
        {"status": "pending", "sent_at": EARLIER},
        {"status": "done", "sent_at": EARLIER},
        {"status": "failed", "sent_at": EARLIER},
        {"status": "cancelled"},
        {"status": "expired"},
    ],
    ids=["draft-expiring-now", "draft-expired", "sending-a-day", "unknown-a-day", "pending", "done", "failed",
         "cancelled", "expired"],
)
def test_a_write_finished_or_a_day_old_does_not(world, moving, overrides):
    made = _create(world)
    _action(world, made.id, subject=None, **overrides)

    assert _move(world, moving) == service.Outcome(made.id, True)


def test_another_integrations_writes_do_not_hold_this_one_back(world, moving):
    made = _create(world)
    other = _create(world, kind="crm", base_url="https://crm.example.com")
    _action(world, other.id, status="unknown", sent_at=EARLIER)

    assert _move(world, moving) == service.Outcome(made.id, True)


def test_after_a_members_write_the_operator_must_say_it_is_the_same_system(world, moving):
    made = _create(world)
    _action(world, made.id, status="done", sent_at=A_DAY_AGO, subject="member-green-tree")
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="still the same system"):
        _move(world, moving)
    assert _everything(world.url) == before

    assert _move(world, moving, same_system=True) == service.Outcome(made.id, True)
    assert _records(world.url)[-1]["changes"]["same_system"] is True


def test_anonymous_writes_alone_ask_nothing(world, moving):
    made = _create(world)
    _action(world, made.id, status="done", sent_at=A_DAY_AGO, subject=None)

    assert _move(world, moving) == service.Outcome(made.id, True)
    assert "same_system" not in _records(world.url)[-1]["changes"]


def test_a_new_address_clears_the_last_check_and_keeps_the_manifest(world, moving):
    made = _create(world)
    manifest = json.dumps({"text": '{"contract_version": "1.1"}'})
    _execute(
        world.url,
        "UPDATE integration SET manifest = %s, manifest_at = %s, checked_at = %s, check_error = %s WHERE id = %s",
        (manifest, EARLIER, EARLIER, "unsure", made.id),
    )
    value, column = moving

    assert _move(world, moving) == service.Outcome(made.id, True)

    [row] = _rows(world.url, "SELECT * FROM integration")
    assert row[column] == value
    assert row["checked_at"] is None and row["check_error"] is None
    assert json.loads(row["manifest"]) == json.loads(manifest)
    assert row["manifest_at"] == datetime.fromisoformat(EARLIER)
    assert row["updated_at"] == NOW
    record = _records(world.url)[-1]
    assert record["changes"] == {
        column: {"from": SHOP[column], "to": value},
        "checked_at": {"from": EARLIER, "to": None},
        "check_error": {"from": "unsure", "to": None},
    }


def test_the_kind_names_which_integration_and_a_missing_one_is_not_found(world):
    _create(world)

    with pytest.raises(service.NotFound, match="no crm integration"):
        _run(world, integrations.update_integration, slug=SLUG, kind="crm", name="CRM")
    with pytest.raises(service.NotFound, match="no shop integration"):
        _run(world, integrations.generate_key, slug=OTHER_SLUG, kind="shop", direction=OUT)


# --- the keys, cell by cell of 15.7's table


def test_outbound_a_first_key_is_current_a_second_next_a_third_refused(world):
    made = _create(world)

    first = _generate(world, OUT)
    second = _generate(world, OUT)
    before = _everything(world.url)
    with pytest.raises(service.Refused, match="next outbound key already, version 2"):
        _generate(world, OUT)

    assert _everything(world.url) == before
    assert (first.key_version, first.status, second.key_version, second.status) == (1, "current", 2, "next")
    assert (first.public_id, first.direction, first.integration_id) == (made.public_id, OUT, made.id)
    assert _statuses(world.url, made.id, OUT) == {1: "current", 2: "next"}


def test_outbound_switching_makes_the_next_current_and_revokes_the_old_at_once(world):
    made = _create(world)
    _generate(world, OUT)
    _generate(world, OUT)

    assert _switch(world) == service.Outcome(made.id, True)

    rows = _keys(world.url, made.id, OUT)
    assert [(row["key_version"], row["status"]) for row in rows] == [(1, "revoked"), (2, "current")]
    assert rows[0]["secret_enc"] is None and rows[1]["secret_enc"] is not None
    assert rows[0]["updated_at"] == NOW
    assert _records(world.url)[-1]["changes"] == {
        "direction": OUT,
        "keys": {"1": {"from": "current", "to": "revoked"}, "2": {"from": "next", "to": "current"}},
        "secret_enc": "changed",
    }


def test_outbound_switching_without_a_next_key_is_refused(world):
    _create(world)
    _generate(world, OUT)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="no next outbound key to switch to"):
        _switch(world)

    assert _everything(world.url) == before


def test_outbound_only_the_next_key_is_revoked(world):
    made = _create(world)
    _generate(world, OUT)
    _generate(world, OUT)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="current one: only the next one can be revoked") as refused:
        _revoke(world, OUT, 1)
    assert "disable the integration" in str(refused.value)
    assert _everything(world.url) == before

    assert _revoke(world, OUT, 2) == service.Outcome(made.id, True)
    rows = _keys(world.url, made.id, OUT)
    assert [(row["key_version"], row["status"]) for row in rows] == [(1, "current"), (2, "revoked")]
    assert rows[1]["secret_enc"] is None


def test_inbound_a_first_key_is_current_a_second_current_with_the_first_previous_a_third_refused(world):
    made = _create(world)

    first = _generate(world, IN)
    second = _generate(world, IN)
    before = _everything(world.url)
    with pytest.raises(service.Refused, match="previous inbound key still, version 1"):
        _generate(world, IN)

    assert _everything(world.url) == before
    assert (first.status, second.status) == ("current", "current")
    assert _statuses(world.url, made.id, IN) == {1: "previous", 2: "current"}
    assert _records(world.url)[-1]["changes"]["keys"] == {
        "1": {"from": "current", "to": "previous"},
        "2": {"from": None, "to": "current"},
    }


def test_inbound_there_is_no_switching(world):
    _create(world)
    _generate(world, IN)
    _generate(world, IN)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="inbound key is not switched"):
        _switch(world, IN)

    assert _everything(world.url) == before


def test_inbound_the_previous_key_is_revoked_any_time(world):
    made = _create(world)
    _generate(world, IN)
    _generate(world, IN)

    assert _revoke(world, IN, 1) == service.Outcome(made.id, True)

    rows = _keys(world.url, made.id, IN)
    assert [(row["key_version"], row["status"]) for row in rows] == [(1, "revoked"), (2, "current")]
    assert rows[0]["secret_enc"] is None


def test_inbound_revoking_the_current_one_makes_the_previous_current_again(world):
    """The new one was never put in place: start again from the old one."""
    made = _create(world)
    _generate(world, IN)
    _generate(world, IN)

    assert _revoke(world, IN, 2) == service.Outcome(made.id, True)

    assert _statuses(world.url, made.id, IN) == {1: "current", 2: "revoked"}
    assert _records(world.url)[-1]["changes"]["keys"] == {
        "1": {"from": "previous", "to": "current"},
        "2": {"from": "current", "to": "revoked"},
    }


def test_inbound_the_only_key_is_not_revoked(world):
    _create(world)
    _generate(world, IN)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="the only one") as refused:
        _revoke(world, IN, 1)

    assert "disable the integration" in str(refused.value)
    assert _everything(world.url) == before


def test_a_version_not_there_is_not_found_and_one_revoked_already_is_no_change(world):
    made = _create(world)
    _generate(world, IN)
    _generate(world, IN)
    _revoke(world, IN, 1)
    records = len(_records(world.url))

    with pytest.raises(service.NotFound, match="no inbound key with the version 3"):
        _revoke(world, IN, 3)
    # Version 1 of the other direction is not this one.
    with pytest.raises(service.NotFound, match="no outbound key with the version 1"):
        _revoke(world, OUT, 1)
    assert _revoke(world, IN, 1) == service.Outcome(made.id, False)
    assert len(_records(world.url)) == records


def test_versions_only_go_up_and_a_revoked_one_is_never_used_again(world):
    made = _create(world)
    _generate(world, OUT)
    _generate(world, OUT)
    _revoke(world, OUT, 2)
    third = _generate(world, OUT)
    _switch(world)
    fourth = _generate(world, OUT)
    # The other direction counts from 1 on its own.
    inbound = _generate(world, IN)

    assert (third.key_version, fourth.key_version, inbound.key_version) == (3, 4, 1)
    assert _statuses(world.url, made.id, OUT) == {1: "revoked", 2: "revoked", 3: "current", 4: "next"}


def test_each_direction_has_at_most_one_current_key_whatever_is_done(world):
    made = _create(world)
    steps = [
        (_generate, OUT), (_generate, OUT), (_switch, OUT), (_generate, OUT), (_revoke, (OUT, 3)),
        (_generate, IN), (_generate, IN), (_revoke, (IN, 2)), (_generate, IN), (_revoke, (IN, 1)),
        (_generate, IN),
    ]
    for step, argument in steps:
        if step is _revoke:
            _revoke(world, *argument)
        else:
            step(world, argument)
        for direction in (OUT, IN):
            statuses = list(_statuses(world.url, made.id, direction).values())
            assert statuses.count("current") <= 1
            assert statuses.count("next") <= 1 and statuses.count("previous") <= 1
    for row in _keys(world.url, made.id):
        assert (row["status"] == "revoked") == (row["secret_enc"] is None)


def test_a_key_is_32_random_bytes_url_safe_sealed_for_its_column(world):
    made = _create(world)

    first = _generate(world, OUT)
    second = _generate(world, IN)

    for key in (first, second):
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", key.secret)
    assert first.secret != second.secret
    for row, key in zip(_keys(world.url, made.id), (second, first)):
        opened = vault.decrypt(row["secret_enc"], table="integration_key", column="secret_enc")
        assert opened.plaintext == key.secret


# --- nothing of a key anywhere but the result


def test_no_record_log_message_or_repr_carries_a_key_or_its_ciphertext(world, caplog):
    made = _create(world)
    # This module's log. Not the root's: at DEBUG, SQLAlchemy would log the statements' parameters.
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)

    made_keys = [_generate(world, OUT), _generate(world, OUT), _generate(world, IN), _generate(world, IN)]
    _switch(world)
    _revoke(world, IN, 1)
    with pytest.raises(service.Refused) as refused:
        _revoke(world, IN, 2)
    sealed = [row["secret_enc"] for row in _keys(world.url, made.id) if row["secret_enc"] is not None]

    records = json.dumps(_rows(world.url, "SELECT changes FROM config_change"), default=str)
    shown = [records, caplog.text, str(refused.value), *map(repr, made_keys)]
    for text in shown:
        for key in made_keys:
            assert key.secret not in text
        for data in sealed:
            assert data.hex() not in text and repr(data) not in text and base64.b64encode(data).decode() not in text
    assert f"integration {made.public_id}: outbound key 2 is current" in caplog.text


def test_a_failed_insert_does_not_print_the_ciphertext(world):
    made = _create(world)
    values = {
        "integration_id": made.id, "direction": IN, "key_version": 1, "status": "current",
        "created_at": NOW_SQL, "updated_at": NOW_SQL,
    }
    _insert(world.url, "integration_key", {**values, "secret_enc": b"\x01stand-in"})
    sealed = vault.encrypt("stand-in-key", table="integration_key", column="secret_enc")

    # A key the operations here would never write: its version taken already.
    with pytest.raises(sa.exc.IntegrityError) as failed:
        with world.engine.begin() as connection:
            integrations._insert_key(connection, {**values, "secret_enc": sealed})

    assert "Duplicate entry" in str(failed.value)
    for text in (str(failed.value), repr(failed.value)):
        assert sealed.hex() not in text and repr(sealed) not in text


# --- reading


def test_the_list_gives_each_key_by_direction_version_and_status_only(world):
    made = _create(world)
    _create(world, kind="crm", base_url="https://crm.example.com")
    _generate(world, OUT)
    _generate(world, IN)
    _generate(world, IN)

    shop, crm = _read(world, integrations.list_integrations, SLUG)

    assert (shop.id, shop.public_id, shop.kind, shop.status, shop.base_url) == (
        made.id, made.public_id, "shop", "disabled", "https://shop.example.com"
    )
    assert shop.keys == (
        integrations.KeyView(IN, 1, "previous"),
        integrations.KeyView(IN, 2, "current"),
        integrations.KeyView(OUT, 1, "current"),
    )
    assert crm.keys == ()
    assert not any("secret" in name for name in integrations.KeyView.__dataclass_fields__)
    assert _read(world, integrations.list_integrations, OTHER_SLUG, lock=True) == []


def test_the_outbound_key_is_the_current_one_or_none(world):
    made = _create(world)

    assert _read(world, integrations.outbound_key, made.id) is None
    first = _generate(world, OUT)
    _generate(world, OUT)

    found = _read(world, integrations.outbound_key, made.id)
    assert (found.integration_id, found.tenant_id, found.kind, found.tenant_ref, found.status) == (
        made.id, world.tenant, "shop", "tenant-apple", "disabled"
    )
    endpoint = found.endpoint
    assert (endpoint.base_url, endpoint.public_id, endpoint.key_version, endpoint.secret) == (
        "https://shop.example.com", made.public_id, 1, first.secret
    )
    _switch(world)
    assert _read(world, integrations.outbound_key, made.id, lock=True).endpoint.key_version == 2


def test_an_integration_not_there_has_no_outbound_key_to_give(world):
    with pytest.raises(service.NotFound):
        _read(world, integrations.outbound_key, 999999)


def test_the_inbound_key_is_given_current_and_previous_and_nothing_else(world):
    made = _create(world)
    other = _create(world, slug=OTHER_SLUG)
    _generate(world, OUT)
    first = _generate(world, IN)
    second = _generate(world, IN)
    theirs = _generate(world, IN, slug=OTHER_SLUG)
    _enable(world, made.id)
    _enable(world, other.id)

    for version, key in [(1, first), (2, second)]:
        found = _read(world, integrations.inbound_key, made.public_id, version)
        assert (found.integration_id, found.tenant_id, found.key_version, found.secret) == (
            made.id, world.tenant, version, key.secret
        )
    # Each integration's own keys, though the versions are the same.
    assert _read(world, integrations.inbound_key, other.public_id, 1).secret == theirs.secret
    assert _read(world, integrations.inbound_key, other.public_id, 2) is None
    # A version no inbound key has, and an unknown public id.
    assert _read(world, integrations.inbound_key, made.public_id, 3) is None
    assert _read(world, integrations.inbound_key, "ig_" + "0" * 24, 1) is None

    _revoke(world, IN, 1)
    assert _read(world, integrations.inbound_key, made.public_id, 1) is None
    assert _read(world, integrations.inbound_key, made.public_id, 2, lock=True).secret == second.secret


def test_an_outbound_key_is_never_given_as_an_inbound_one(world):
    made = _create(world)
    _generate(world, OUT)
    _enable(world, made.id)

    assert _read(world, integrations.inbound_key, made.public_id, 1) is None


def test_no_inbound_key_is_given_while_the_integration_is_disabled(world):
    made = _create(world)
    _generate(world, IN)

    assert _read(world, integrations.inbound_key, made.public_id, 1) is None
    _enable(world, made.id)
    assert _read(world, integrations.inbound_key, made.public_id, 1) is not None


@pytest.mark.parametrize("lock", [False, True])
def test_a_key_the_vault_cannot_open_is_an_error_not_no_key(world, lock):
    made = _create(world)
    _generate(world, OUT)
    _generate(world, IN)
    _enable(world, made.id)

    with keys(OTHER_KEY):
        with pytest.raises(integrations.KeyUnreadable, match=f"outbound key 1 of the integration {made.public_id}"):
            _read(world, integrations.outbound_key, made.id, lock=lock)
        with pytest.raises(integrations.KeyUnreadable, match="inbound key 1"):
            _read(world, integrations.inbound_key, made.public_id, 1, lock=lock)
    _execute(world.url, "UPDATE integration_key SET secret_enc = %s", (b"\x01damaged",))
    with pytest.raises(integrations.KeyUnreadable) as unreadable:
        _read(world, integrations.outbound_key, made.id, lock=lock)
    assert "damaged" not in str(unreadable.value)


# --- two connections at once


@pytest.mark.parametrize("direction", [OUT, IN])
def test_two_generating_at_once_leave_one_current_key_and_neither_deadlocks(world, direction):
    made = _create(world)
    results, errors = [], []

    def run():
        try:
            results.append(_generate(world, direction))
        except Exception as error:  # judged by the test
            errors.append(error)

    with world.engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql(f"SELECT id FROM tenant WHERE id = {world.tenant} FOR UPDATE")
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        # Both wait on the tenant's row, the first lock every write here takes.
        assert all(thread.is_alive() for thread in threads) and not results and not errors
        transaction.commit()
        for thread in threads:
            thread.join(30)

    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert sorted(key.key_version for key in results) == [1, 2]
    expected = {1: "current", 2: "next"} if direction == OUT else {1: "previous", 2: "current"}
    assert _statuses(world.url, made.id, direction) == expected
    assert len(_records(world.url)) == 3


# --- enabling and disabling (CHAT-TASK-185)


READABLE = json.dumps({"text": MANIFEST_AS_WRITTEN.decode("utf-8")})


def _set_status(world, status):
    return _run(world, integrations.set_integration_status, slug=SLUG, kind="shop", status=status)


def _ready(world, directions=(OUT, IN), **overrides) -> integrations.Created:
    """An integration that may be enabled, but for what `directions` and `overrides` take away."""
    made = _create(world)
    for direction in directions:
        _generate(world, direction)
    values = {
        "manifest": READABLE,
        "manifest_at": EARLIER,
        "checked_at": NOT_QUITE_AN_HOUR_AGO,
        "check_error": None,
        **overrides,
    }
    _execute(
        world.url,
        "UPDATE integration SET manifest = %s, manifest_at = %s, checked_at = %s, check_error = %s WHERE id = %s",
        (values["manifest"], values["manifest_at"], values["checked_at"], values["check_error"], made.id),
    )
    return made


def test_an_integration_ready_is_enabled_and_recorded(world):
    """A check a millisecond short of an hour old is within the hour."""
    made = _ready(world)

    assert _set_status(world, "active") == service.Outcome(made.id, True)

    [row] = _rows(world.url, "SELECT status, updated_at FROM integration")
    assert row == {"status": "active", "updated_at": NOW}
    record = _records(world.url)[-1]
    assert (record["action"], record["actor"], record["target_id"]) == ("integration.set_status", ACTOR, made.id)
    assert record["changes"] == {"status": {"from": "disabled", "to": "active"}}


# What each refusal says, so a test can tell that it says only its own.
MISSING = {
    "manifest": "no manifest that can be read",
    "checked": "has not been checked",
    "failed": "last check failed (unsure)",
    "old": "1 hour(s) ago or more",
    OUT: "no current outbound key",
    IN: "no current inbound key",
}


@pytest.mark.parametrize(
    ("directions", "overrides", "missing"),
    [
        ((OUT, IN), {"manifest": None, "manifest_at": None}, "manifest"),
        ((OUT, IN), {"manifest": json.dumps({"text": '{"contract_version": "1.1"}'})}, "manifest"),
        ((OUT, IN), {"checked_at": None}, "checked"),
        ((OUT, IN), {"check_error": "unsure"}, "failed"),
        # An hour ago exactly: "full is reached".
        ((OUT, IN), {"checked_at": AN_HOUR_AGO}, "old"),
        ((OUT, IN), {"checked_at": JUST_OVER_AN_HOUR_AGO}, "old"),
        ((OUT, IN), {"checked_at": EARLIER}, "old"),
        ((IN,), {}, OUT),
        ((OUT,), {}, IN),
    ],
    ids=["no manifest", "a manifest that cannot be read", "never checked", "check failed", "an hour ago",
         "just over an hour ago", "hours ago", "no outbound key", "no inbound key"],
)
def test_enabling_is_refused_saying_what_is_missing_and_nothing_is_written(world, directions, overrides, missing):
    _ready(world, directions, **overrides)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="cannot be enabled") as refused:
        _set_status(world, "active")

    message = str(refused.value)
    assert MISSING[missing] in message
    assert [fragment for fragment in MISSING.values() if fragment in message] == [MISSING[missing]]
    assert _everything(world.url) == before


def test_every_thing_missing_is_said_at_once(world):
    _create(world)

    with pytest.raises(service.Refused) as refused:
        _set_status(world, "active")

    for fragment in ("manifest", "checked", OUT, IN):
        assert MISSING[fragment] in str(refused.value)


def test_a_revoked_key_is_no_current_key(world):
    made = _ready(world, (OUT, IN, IN))
    _revoke(world, IN, 2)

    assert _set_status(world, "active") == service.Outcome(made.id, True)
    assert _statuses(world.url, made.id, IN) == {1: "current", 2: "revoked"}


def test_disabling_is_never_refused_and_the_same_status_is_no_change(world):
    made = _create(world)
    _enable(world, made.id)
    records = len(_records(world.url))

    assert _set_status(world, "disabled") == service.Outcome(made.id, True)
    assert _set_status(world, "disabled") == service.Outcome(made.id, False)

    assert _rows(world.url, "SELECT status FROM integration") == [{"status": "disabled"}]
    assert len(_records(world.url)) == records + 1
    assert _records(world.url)[-1]["changes"] == {"status": {"from": "active", "to": "disabled"}}


def test_enabling_one_enabled_already_is_no_change_and_asks_nothing(world):
    made = _create(world)
    _enable(world, made.id)
    before = _everything(world.url)

    assert _set_status(world, "active") == service.Outcome(made.id, False)
    assert _everything(world.url) == before


# --- the manifest stored and read back (CHAT-TASK-185)


def _fetch(world, integration_id, *answers):
    recorder = Recorder(*answers)
    return integrations.fetch_manifest(world.engine, integration_id, transport_factory=recorder), recorder


def _manifest_of(*names) -> bytes:
    capability = MANIFEST["capabilities"][0]
    return json.dumps({**MANIFEST, "capabilities": [{**capability, "name": name} for name in names]}).encode()


def _ours(caplog) -> list[tuple[str, str]]:
    found = [(record.levelname, record.getMessage()) for record in caplog.records
             if record.name == integrations.logger.name]
    caplog.clear()
    return found


def test_a_manifest_fetched_is_stored_as_written_and_read_back_to_the_byte(world):
    """A whole number no float holds, Chinese, escapes, odd spacing and key order all come back the same."""
    made = _create(world)
    _generate(world, OUT)
    records = len(_records(world.url))

    checked, recorder = _fetch(world, made.id, reply(raw=MANIFEST_AS_WRITTEN))

    assert checked == integrations.Checked(
        integration_id=made.id, public_id=made.public_id, ok=True, error_code=None, where=None, capabilities=1,
        added=("shop_order_status",), removed=(), suspended=(), discarded=False,
    )
    assert len(recorder.requests) == 1
    [row] = _rows(world.url, "SELECT * FROM integration")
    assert json.loads(row["manifest"])["text"].encode("utf-8") == MANIFEST_AS_WRITTEN
    assert (row["manifest_at"], row["checked_at"], row["check_error"]) == (NOW, NOW, None)
    for lock in (False, True):
        stored = _read(world, integrations.stored_manifest, made.id, lock=lock)
        assert stored.text.encode("utf-8") == MANIFEST_AS_WRITTEN
        assert stored.at == NOW
        assert stored.manifest.capabilities[0].title.zh == "订单状态"
        assert "123456789012345678901234567890123456789" in stored.text
    # Fetching is not the operator's change.
    assert len(_records(world.url)) == records


def test_once_fetched_and_with_both_keys_it_is_enabled(world):
    made = _create(world)
    _generate(world, OUT)
    _generate(world, IN)
    _fetch(world, made.id, reply(raw=MANIFEST_AS_WRITTEN))

    assert _set_status(world, "active") == service.Outcome(made.id, True)


@pytest.mark.parametrize(
    "stored",
    [{"text": "orange-river"}, {"text": 7}, {"capabilities": ["orange-river"]}, json.loads(MANIFEST_AS_WRITTEN)],
    ids=["not json", "not text", "no text", "the manifest itself"],
)
def test_a_stored_manifest_that_cannot_be_read_is_none_and_logged_by_its_public_id(world, stored, caplog):
    made = _create(world)
    _execute(world.url, "UPDATE integration SET manifest = %s, manifest_at = %s", (json.dumps(stored), EARLIER))
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)
    caplog.clear()

    assert _read(world, integrations.stored_manifest, made.id) is None

    [(level, message)] = _ours(caplog)
    assert level == "WARNING" and made.public_id in message
    assert "orange-river" not in message and "shop_order_status" not in message


def test_no_manifest_stored_is_none_and_no_integration_is_not_found(world):
    made = _create(world)

    assert _read(world, integrations.stored_manifest, made.id) is None
    with pytest.raises(service.NotFound):
        _read(world, integrations.stored_manifest, 999999)


# --- fetching it (CHAT-TASK-185)


def test_no_transaction_is_open_while_the_request_is_out(world):
    made = _create(world)
    _generate(world, OUT)
    events, connections, seen = [], [], []
    for name in ("begin", "commit", "rollback"):
        sa.event.listen(world.engine, name, lambda *args, name=name: events.append(name))
    sa.event.listen(world.engine, "checkout", lambda *args: connections.append(1))
    sa.event.listen(world.engine, "checkin", lambda *args: connections.append(-1))

    def watching(request):
        seen.append({
            "begun": events.count("begin"),
            "open": events.count("begin") - events.count("commit") - events.count("rollback"),
            "connections": sum(connections),
        })
        return MANIFEST_OK(request)

    checked, _ = _fetch(world, made.id, watching)

    assert checked.ok
    # The first transaction had come and gone; no connection was held.
    assert seen == [{"begun": 1, "open": 0, "connections": 0}]
    assert events == ["begin", "commit", "begin", "commit"]


FAILURES = [
    (httpx.ConnectError("refused"), "not_sent", None),
    (reply(401), "signature_refused", None),
    (reply(404), "no_manifest", None),
    (reply(500), "unsure", None),
    (reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}), "manifest_kind", "system.kind"),
    (reply(raw=b" " * (300 * 1024)), "manifest_too_large", ""),
]


@pytest.mark.parametrize(("answer", "code", "where"), FAILURES,
                         ids=["not sent", "401", "404", "500", "refused", "too large"])
def test_a_check_that_fails_writes_its_code_and_time_and_keeps_the_manifest(world, answer, code, where):
    made = _create(world)
    _generate(world, OUT)
    with patch.object(integrations, "_now", return_value=datetime.fromisoformat(EARLIER)):
        _fetch(world, made.id, reply(raw=MANIFEST_AS_WRITTEN))
    [before] = _rows(world.url, "SELECT manifest, manifest_at FROM integration")

    checked, recorder = _fetch(world, made.id, answer)

    assert checked == integrations.Checked(
        integration_id=made.id, public_id=made.public_id, ok=False, error_code=code, where=where,
        capabilities=None, added=None, removed=None, suspended=(), discarded=False,
    )
    assert len(recorder.requests) == 1
    [row] = _rows(world.url, "SELECT manifest, manifest_at, checked_at, check_error FROM integration")
    assert (row["manifest"], row["manifest_at"]) == (before["manifest"], before["manifest_at"])
    assert row["manifest_at"] == datetime.fromisoformat(EARLIER)
    assert (row["checked_at"], row["check_error"]) == (NOW, code)
    assert _read(world, integrations.stored_manifest, made.id).text.encode("utf-8") == MANIFEST_AS_WRITTEN


def test_a_check_that_fails_with_no_manifest_before_stores_none(world):
    made = _create(world)
    _generate(world, OUT)

    checked, _ = _fetch(world, made.id, reply(500))

    assert (checked.ok, checked.error_code) == (False, "unsure")
    [row] = _rows(world.url, "SELECT manifest, manifest_at, checked_at, check_error FROM integration")
    assert row == {"manifest": None, "manifest_at": None, "checked_at": NOW, "check_error": "unsure"}


@pytest.mark.parametrize("directions", [(), (IN,)], ids=["no key", "inbound only"])
def test_without_a_current_outbound_key_it_is_refused_and_nothing_is_sent_or_written(world, directions):
    made = _create(world)
    for direction in directions:
        _generate(world, direction)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="no current outbound key"):
        _fetch(world, made.id, MANIFEST_OK)

    assert _everything(world.url) == before
    recorder = Recorder(MANIFEST_OK)
    with pytest.raises(service.Refused):
        integrations.fetch_manifest(world.engine, made.id, transport_factory=recorder)
    assert recorder.made == 0


def test_an_integration_not_there_is_not_found(world):
    with pytest.raises(service.NotFound):
        _fetch(world, 999999, MANIFEST_OK)


def test_a_disabled_or_enabled_integration_is_fetched_alike(world):
    made = _create(world)
    _generate(world, OUT)

    assert _fetch(world, made.id, MANIFEST_OK)[0].ok
    _enable(world, made.id)
    assert _fetch(world, made.id, MANIFEST_OK)[0].ok


def test_the_same_error_again_is_not_logged_as_one_and_a_change_or_recovery_is(world, caplog):
    made = _create(world)
    _generate(world, OUT)
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)
    caplog.clear()
    failed = f"integration {made.public_id}: the manifest check failed: "

    _fetch(world, made.id, reply(500))
    assert _ours(caplog) == [("ERROR", failed + "unsure")]
    _fetch(world, made.id, reply(500))
    assert _ours(caplog) == []
    _fetch(world, made.id, reply(401))
    assert _ours(caplog) == [("ERROR", failed + "signature_refused")]
    _fetch(world, made.id, MANIFEST_OK)
    assert _ours(caplog) == [("INFO", f"integration {made.public_id}: the manifest check succeeded again")]
    _fetch(world, made.id, MANIFEST_OK)
    assert _ours(caplog) == []
    _fetch(world, made.id, reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}))
    assert _ours(caplog) == [("ERROR", failed + "manifest_kind at system.kind")]
    _fetch(world, made.id, reply(body={**MANIFEST, "system": {"kind": "crm", "name": "CRM"}}))
    assert _ours(caplog) == []


def test_the_result_says_which_capabilities_came_and_went(world):
    made = _create(world)
    _generate(world, OUT)

    first, _ = _fetch(world, made.id, reply(raw=_manifest_of("shop_alpha", "shop_beta")))
    second, _ = _fetch(world, made.id, reply(raw=_manifest_of("shop_gamma", "shop_beta")))
    failed, _ = _fetch(world, made.id, reply(500))
    third, _ = _fetch(world, made.id, reply(raw=_manifest_of()))

    assert (first.capabilities, first.added, first.removed) == (2, ("shop_alpha", "shop_beta"), ())
    assert (second.capabilities, second.added, second.removed) == (2, ("shop_gamma",), ("shop_alpha",))
    # A failed check is no manifest: the next is compared with the last good one.
    assert (failed.capabilities, failed.added, failed.removed) == (None, None, None)
    assert (third.capabilities, third.added, third.removed) == (0, (), ("shop_gamma", "shop_beta"))
    assert all(checked.suspended == () for checked in (first, second, failed, third))


@pytest.mark.parametrize(("column", "value"), [("base_url", "https://new-shop.example.com"),
                                               ("tenant_ref", "tenant-pear")])
@pytest.mark.parametrize("answer", [MANIFEST_OK, reply(500)], ids=["answered", "failed"])
def test_a_manifest_fetched_while_the_address_or_tenant_ref_changed_is_dropped(world, column, value, answer, caplog):
    made = _create(world)
    _generate(world, OUT)
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)
    caplog.clear()

    def moving(request):
        # Nothing holds the row while the request is out, so this does not wait.
        _execute(world.url, f"UPDATE integration SET {column} = %s WHERE id = %s", (value, made.id))
        return answer(request)

    checked, _ = _fetch(world, made.id, moving)

    assert checked.discarded and not checked.ok
    assert (checked.capabilities, checked.added, checked.removed, checked.suspended) == (None, None, None, ())
    [row] = _rows(world.url, f"SELECT {column}, manifest, manifest_at, checked_at, check_error FROM integration")
    assert row == {column: value, "manifest": None, "manifest_at": None, "checked_at": None, "check_error": None}
    [(level, message)] = _ours(caplog)
    assert level == "WARNING" and made.public_id in message and "dropped" in message
    assert "new-shop" not in message and "tenant-pear" not in message


def _deadlock() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("UPDATE integration", {}, pymysql.err.OperationalError(1213, "Deadlock found"))


def _deadlocking(times):
    """`_store_check` doing its work and then deadlocking, `times` times, as MySQL rolls one back."""
    real = integrations._store_check
    calls = []

    def store(connection, sent, answer):
        calls.append(1)
        result = real(connection, sent, answer)
        if len(calls) <= times:
            raise _deadlock()
        return result

    return store, calls


def test_storing_that_deadlocks_is_run_once_more_without_sending_again(world):
    made = _create(world)
    _generate(world, OUT)
    store, calls = _deadlocking(1)

    with patch.object(integrations, "_store_check", store):
        checked, recorder = _fetch(world, made.id, reply(raw=MANIFEST_AS_WRITTEN))

    assert checked.ok and checked.added == ("shop_order_status",)
    assert (len(calls), len(recorder.requests)) == (2, 1)
    assert _read(world, integrations.stored_manifest, made.id).text.encode("utf-8") == MANIFEST_AS_WRITTEN


def test_storing_that_deadlocks_twice_is_raised_with_nothing_written(world):
    made = _create(world)
    _generate(world, OUT)
    before = _everything(world.url)
    store, calls = _deadlocking(2)

    with patch.object(integrations, "_store_check", store), pytest.raises(sa.exc.OperationalError):
        _fetch(world, made.id, MANIFEST_OK)

    assert len(calls) == 2
    assert _everything(world.url) == before
