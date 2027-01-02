"""Which manifests are due, which cards are cleared, and which keys do not open, against a database.

CHAT-TASK-191 and 195: DESIGN_INTEGRATION.md 15.11 and 15.13's cleaning;
237: the thread clearing the forms due with the switch off and the web chat on
(DESIGN_CONTACT_FORM.md 7 and 12.9), from test_integrations_contact_actions_db.py's world.
Every test here is marked `integration` and starts from a database migrated
to head as the demo instance, its rows written straight in; the cards' from
test_integrations_actions_db.py's world, a shop connected with its two writes
opened. The fetch itself is CHAT-TASK-185's and tested there: here it is
replaced by one that records what it was asked for.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import base64
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import actions, refresh
from app.integrations import service as integrations
from app.tenancy import db as tenancy_db
from app.tenancy import vault
from tests.test_integrations_actions_db import (
    CANCEL_NAME,
    MS,
    OTHER_CONVERSATION,
    TOKEN,
    _bot,
    _card,
    _confirm,
    _put,
    _row,
    anonymous,
    member,
)
from tests.test_integrations_actions_db import NOW as CARDS_NOW
from tests.test_integrations_capabilities_db import CANCEL, REFUND, _contact_ready, _ready
from tests.test_integrations_contact_actions_db import ANSWERED, FIRM, _drafted, _formed
from tests.test_integrations_service_db import NOW as FORMS_NOW
from tests.test_integrations_service_db import WAIT, _execute, _rows, _world, keys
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
THIRD_CONVERSATION = "c0ffee00-0000-4000-8000-000000000003"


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


# --- clearing the cards no one looks at (CHAT-TASK-195)


@pytest.fixture
def cards(mysql_url, monkeypatch):
    """The world of test_integrations_actions_db.py and its shop, the service's clock held at its NOW."""
    with patch.object(integrations, "_now", return_value=CARDS_NOW), keys():
        world = _world(mysql_url, monkeypatch, "demo")
        try:
            yield world, _ready(world, REFUND, CANCEL)
        finally:
            world.engine.dispose()


def _id(world, invocation_id) -> int:
    return _row(world, invocation_id)["id"]


def test_cleaning_expires_drafts_at_their_expiry_and_empties_what_can_no_longer_be_sent(cards):
    world, shop = cards
    ten_minutes, late = timedelta(minutes=10), timedelta(hours=23)
    expired = _card(world, member(world), now=CARDS_NOW - ten_minutes).invocation_id
    waiting = _card(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME,
                    now=CARDS_NOW - ten_minutes + MS).invocation_id
    unknown = _put(world, shop, "unknown", sent_at=CARDS_NOW - late, preview_token=TOKEN)
    # Left by a deploy two days ago: unknown, and its status left as it is.
    sending = _put(world, shop, "sending", sent_at=CARDS_NOW - timedelta(days=2), preview_token=TOKEN)
    not_yet = _put(world, shop, "unknown", sent_at=CARDS_NOW - late + MS, preview_token=TOKEN)
    pending = _put(world, shop, "pending", sent_at=CARDS_NOW - timedelta(days=2), preview_token=TOKEN)
    emptied = _put(world, shop, "unknown", sent_at=CARDS_NOW - timedelta(days=3))
    _execute(world.url, "UPDATE business_action SET input = NULL WHERE invocation_id = %s", (emptied,))
    left = {invocation_id: _row(world, invocation_id) for invocation_id in (waiting, not_yet, pending, emptied)}
    before = {invocation_id: _row(world, invocation_id) for invocation_id in (expired, unknown, sending)}

    cleared = refresh.clean_cards(world.engine, CARDS_NOW)

    assert cleared == [_id(world, expired), _id(world, unknown), _id(world, sending)]
    row = _row(world, expired)
    assert (row["status"], row["finished_at"], row["seen_at"], row["updated_at"]) == (
        "expired", CARDS_NOW, None, CARDS_NOW
    )
    for invocation_id in (expired, unknown, sending):
        row = _row(world, invocation_id)
        assert (row["input"], row["preview_token"]) == (None, None)
        if invocation_id != expired:
            assert {**row, "input": before[invocation_id]["input"], "preview_token": TOKEN,
                    "updated_at": before[invocation_id]["updated_at"]} == before[invocation_id]
    for invocation_id, row in left.items():
        assert _row(world, invocation_id) == row
    # Nothing is left to clear.
    assert refresh.clean_cards(world.engine, CARDS_NOW) == []


def test_cleaning_while_the_card_is_pressed_never_expires_it_once_sent(cards):
    world, _shop = cards
    card = _card(world, member(world))
    expiry = card.expires_at
    results, errors = [], []

    def clean():
        try:
            results.append(refresh.clean_cards(world.engine, expiry))
        except Exception as error:  # judged by the test
            errors.append(error)

    with world.engine.connect() as connection:
        transaction = connection.begin()
        # Pressed a millisecond before its expiry, not yet committed.
        pressed = actions.confirm(connection, invocation_id=card.invocation_id, who=member(world),
                                  bot_id=_bot(world), now=expiry - MS)
        assert pressed.send is not None
        thread = threading.Thread(target=clean)
        thread.start()
        thread.join(WAIT)
        # It found the draft and waits on the row the press holds.
        assert thread.is_alive() and not results and not errors
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive() and errors == []
    assert results == [[]]
    row = _row(world, card.invocation_id)
    assert (row["status"], row["sent_at"], row["finished_at"], row["preview_token"]) == (
        "sending", expiry - MS, None, TOKEN
    )
    # Expired first, pressing sends nothing.
    late = _card(world, member(world, OTHER_CONVERSATION), name=CANCEL_NAME)
    assert refresh.clean_cards(world.engine, late.expires_at) == [_id(world, late.invocation_id)]
    assert _confirm(world, late.invocation_id, member(world, OTHER_CONVERSATION), now=late.expires_at - MS).send is None


def test_the_thread_clears_the_cards_each_round_before_fetching(cards, monkeypatch):
    world, _shop = cards
    card = _card(world, member(world), now=CARDS_NOW - timedelta(minutes=10))
    fetching = threading.Event()
    seen_when_fetching = []

    def fetch_round(engine, now, stopping=None):
        seen_when_fetching.append((engine, now, _row(world, card.invocation_id)))
        fetching.set()
        return []

    monkeypatch.setattr(settings, "business_systems_enabled", True)
    monkeypatch.setattr(settings, "web_chat_enabled", True)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: world.engine)
    monkeypatch.setattr(refresh, "clock", lambda: CARDS_NOW)
    monkeypatch.setattr(refresh, "refresh_due", fetch_round)
    try:
        refresh.start()
        assert fetching.wait(10)
    finally:
        refresh.stop()

    [(engine, now, row)] = seen_when_fetching
    assert (engine, now) == (world.engine, CARDS_NOW)
    assert (row["status"], row["finished_at"], row["input"], row["preview_token"]) == (
        "expired", CARDS_NOW, None, None
    )


# --- the switch off and the web chat on (CHAT-TASK-237, DESIGN_CONTACT_FORM.md 7 and 12.9)


@pytest.fixture
def forms(mysql_url, monkeypatch):
    """test_integrations_contact_actions_db.py's world: the shop's enquiry, a contact role, and its refund opened."""
    with patch.object(integrations, "_now", return_value=FORMS_NOW), keys():
        world = _world(mysql_url, monkeypatch, "demo")
        try:
            yield world, _contact_ready(world, FIRM, REFUND)
        finally:
            world.engine.dispose()


def _no_key_read():
    raise AssertionError("read a key")


def test_switched_off_the_thread_clears_the_forms_due_and_their_details_and_fetches_nothing(forms, monkeypatch):
    world, _shop = forms
    expired, _ = _drafted(world, member(world))
    form = _formed(world, member(world, OTHER_CONVERSATION)).invocation_id
    waiting, _ = _drafted(world, anonymous(world, THIRD_CONVERSATION), started=ANSWERED,
                          answered=ANSWERED + timedelta(seconds=1))
    # The first draft is due 10 minutes after ANSWERED; the form and the other draft are not yet.
    at = ANSWERED + timedelta(minutes=10)
    cleaned = threading.Event()
    real_clean = refresh.clean_cards
    tried = []

    def clean(engine, now, stopping=None):
        try:
            return real_clean(engine, now, stopping)
        finally:
            cleaned.set()

    monkeypatch.setattr(settings, "business_systems_enabled", False)
    monkeypatch.setattr(settings, "web_chat_enabled", True)
    monkeypatch.setattr(settings, "redis_url", "")
    monkeypatch.setattr(vault, "load_keys", _no_key_read)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: world.engine)
    monkeypatch.setattr(refresh, "clock", lambda: at)
    monkeypatch.setattr(refresh, "clean_cards", clean)
    monkeypatch.setattr(refresh, "refresh_due", lambda engine, now, stopping=None: tried.append(now))
    monkeypatch.setattr(refresh, "due", lambda connection, now: tried.append(now) or [])
    monkeypatch.setattr(integrations, "fetch_manifest", lambda engine, integration_id: tried.append(integration_id))
    # No key set: clearing asks for none. Not monkeypatch's, which would undo the fixture's keys() afterwards.
    with patch.multiple(settings, chatbot_secrets_key="", chatbot_secrets_key_previous=""):
        try:
            assert refresh.start() is not None
            assert cleaned.wait(10)
        finally:
            refresh.stop()

    assert tried == []
    row = _row(world, expired)
    assert (row["status"], row["finished_at"], row["input"], row["preview_token"]) == ("expired", at, None, None)
    assert _row(world, form)["status"] == "form" and _row(world, waiting)["status"] == "draft"
    assert [kept["invocation_id"] for kept in _rows(world.url, "SELECT * FROM action_contact")] == [waiting]
