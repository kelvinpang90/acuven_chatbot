"""The business system's callback of a staff decision (CHAT-TASK-218), against a database.

DESIGN_INTEGRATION.md 8 and 15.19. Every test here is marked `integration` and
starts, as test_integrations_service_db.py's do, from a database migrated to
head as the demo instance with a tenant, its web chat channel and bot; a shop
is connected with an inbound key and enabled, and so is another tenant's. The
cards are written straight in, sent and waiting for staff. The app is the demo
instance's with BUSINESS_SYSTEMS_ENABLED on, its lifespan not run, reading this
database; Redis is test_integrations_signing.py's stand-in and the clock is held
at the signature's timestamp.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import itertools
import json
import logging
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.integrations import service as integrations
from app.integrations import signing
from app.main import create_app
from app.routers import support_callbacks as callbacks
from tests.test_business_systems_migration import action_row
from tests.test_integrations_service_db import (
    IN,
    NOW,
    OTHER_KEY,
    OTHER_SLUG,
    _create,
    _enable,
    _execute,
    _generate,
    _insert,
    _rows,
    _world,
    keys,
)
from tests.test_integrations_signing import FakeRedis

pytestmark = pytest.mark.integration

TS = 1790325000
AT = datetime.fromtimestamp(TS)
PATH = f"{callbacks.PREFIX}{callbacks.CONFIRMATION}"

_numbers = itertools.count(1)


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


@pytest.fixture
def shops(world):
    """Ours and another tenant's, each enabled with an inbound key: (integration, its key) twice."""
    ours = _create(world)
    our_key = _generate(world, IN)
    theirs = _create(world, slug=OTHER_SLUG)
    their_key = _generate(world, IN, slug=OTHER_SLUG)
    _enable(world, ours.id)
    _enable(world, theirs.id)
    return (ours, our_key), (theirs, their_key)


@pytest.fixture
def http(world, monkeypatch):
    fake = FakeRedis()
    signing.reset()
    monkeypatch.setattr(signing, "_client_factory", lambda url: fake)
    with patch.multiple(settings, business_systems_enabled=True, redis_url="redis://stand-in:6379/16"), \
            patch.object(callbacks, "_engine", return_value=world.engine), \
            patch.object(callbacks, "_clock", return_value=float(TS)):
        yield TestClient(create_app())
    signing.reset()


def _sql(moment):
    return integrations._sql(moment)


def _card(world, integration, status="pending", *, pending_id=None) -> str:
    """A card sent an hour before AT, in `status`."""
    invocation_id = f"01890a5d-ac96-774b-bcce-{next(_numbers):012x}"
    created = AT - timedelta(hours=1, seconds=10)
    _insert(world.url, "business_action", action_row(
        world.tenant, integration.id, world.channel, invocation_id, status=status, pending_id=pending_id,
        created_at=_sql(created), updated_at=_sql(created), expires_at=_sql(created + timedelta(minutes=10)),
        sent_at=None if status == "draft" else _sql(AT - timedelta(hours=1)),
    ))
    return invocation_id


def _row(world, invocation_id) -> dict:
    [row] = _rows(world.url, "SELECT * FROM business_action WHERE invocation_id = %s", (invocation_id,))
    return row


def _send(http, key, invocation_id, outcome="approved", *, callback_id="cb-1", message="Approved by staff.",
          request_id=None, secret=None, version=None, timestamp=TS, target=PATH):
    body = json.dumps({
        "callback_id": callback_id, "invocation_id": invocation_id, "pending_id": "RF-9", "outcome": outcome,
        "message": message,
    }).encode("utf-8")
    headers = signing.sign_headers(
        api_key=key.public_id, key_version=key.key_version if version is None else version,
        secret=key.secret if secret is None else secret, method="POST", target=target, body=body,
        timestamp=timestamp, request_id=request_id or f"req-{next(_numbers)}",
    )
    return http.post(target, content=body, headers=headers)


def _ok(response):
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


# --- taken


@pytest.mark.parametrize("outcome, status", [("approved", "approved"), ("rejected", "rejected"),
                                             ("expired", "lapsed")])
def test_a_result_signed_right_settles_the_card(world, shops, http, outcome, status):
    (shop, key), _ = shops
    invocation_id = _card(world, shop)

    _ok(_send(http, key, invocation_id, outcome))

    row = _row(world, invocation_id)
    assert (row["status"], row["callback_id"], row["pending_id"], row["result_text"]) == (
        status, "cb-1", "RF-9", "Approved by staff."
    )
    assert (row["finished_at"], row["input"], row["error_code"]) == (AT, None, None)


def test_the_same_result_again_is_ok_and_another_keeps_the_first(world, shops, http, caplog):
    (shop, key), _ = shops
    invocation_id = _card(world, shop, pending_id="RF-1")
    _ok(_send(http, key, invocation_id, "approved"))
    first = _row(world, invocation_id)

    _ok(_send(http, key, invocation_id, "approved", callback_id="cb-2", message="Again"))
    assert _row(world, invocation_id) == first
    with caplog.at_level(logging.ERROR):
        _ok(_send(http, key, invocation_id, "rejected", callback_id="cb-3", message="No"))
    assert _row(world, invocation_id) == first
    assert (first["status"], first["callback_id"], first["pending_id"]) == ("approved", "cb-1", "RF-1")
    assert "the first is kept" in caplog.text


def test_a_message_past_500_characters_is_stored_cut(world, shops, http):
    (shop, key), _ = shops
    invocation_id = _card(world, shop)

    _ok(_send(http, key, invocation_id, message="批" * 700))
    assert _row(world, invocation_id)["result_text"] == "批" * 500


def test_a_card_never_sent_is_no_such_card(world, shops, http):
    (shop, key), _ = shops
    invocation_id = _card(world, shop, "draft")
    before = _row(world, invocation_id)

    response = _send(http, key, invocation_id)
    assert (response.status_code, response.json()) == (404, {"detail": "no_such_action"})
    assert _row(world, invocation_id) == before


# --- refused, the card as it was


def test_each_refusal_is_the_same_401_and_the_card_is_not_touched(world, shops, http):
    (shop, key), _ = shops
    invocation_id = _card(world, shop)
    before = _row(world, invocation_id)

    answers = [
        _send(http, key, invocation_id, secret="another-secret"),
        _send(http, key, invocation_id, version=2),
        _send(http, key, invocation_id, timestamp=TS - 301),
        _send(http, key, invocation_id, timestamp=TS + 301),
    ]
    _execute(world.url, "UPDATE integration SET status = 'disabled' WHERE id = %s", (shop.id,))
    answers.append(_send(http, key, invocation_id))

    assert [(response.status_code, response.json()) for response in answers] == [
        (401, {"detail": "unauthorized"})
    ] * 5
    assert _row(world, invocation_id) == before


def test_a_request_replayed_is_401_and_changes_nothing(world, shops, http):
    (shop, key), _ = shops
    invocation_id, other = _card(world, shop), _card(world, shop)
    _ok(_send(http, key, invocation_id, request_id="req-once"))
    before = [_row(world, invocation_id), _row(world, other)]

    response = _send(http, key, other, "rejected", request_id="req-once")
    assert (response.status_code, response.json()) == (401, {"detail": "unauthorized"})
    assert [_row(world, invocation_id), _row(world, other)] == before


def test_another_integrations_card_is_404_and_not_touched(world, shops, http):
    (shop, _), (_, their_key) = shops
    invocation_id = _card(world, shop)
    before = _row(world, invocation_id)

    response = _send(http, their_key, invocation_id)
    assert (response.status_code, response.json()) == (404, {"detail": "no_such_action"})
    assert _row(world, invocation_id) == before


# --- 503, then taken


def test_a_stored_key_that_cannot_be_opened_is_503_then_taken_with_another_request_id(world, shops, http):
    (shop, key), _ = shops
    invocation_id = _card(world, shop)
    before = _row(world, invocation_id)

    with keys(OTHER_KEY):
        response = _send(http, key, invocation_id)
    assert (response.status_code, response.json()) == (503, {"detail": "unavailable"})
    assert _row(world, invocation_id) == before

    _ok(_send(http, key, invocation_id))
    assert _row(world, invocation_id)["status"] == "approved"
