"""Opening, closing and tightening capabilities, stopping one that grew looser, and what a bot may use now,
against a database (CHAT-TASK-186, 187); packs, roles and acceptance on opening (CHAT-TASK-207).

DESIGN_INTEGRATION.md 3.2 (I-2, I-3, I-8) and 15.8, the rules common to 15.7
to 15.14, and DESIGN_CAPABILITY_PACKS.md 3.2 and 13.4. A pack's acceptance run
is written straight in, as storing one is CHAT-TASK-206's.

Every test here is marked `integration` and starts, as
test_integrations_service_db.py's do, from a database migrated to head as the
demo instance with a tenant and its web chat channel written straight in; the
clock is held at `NOW`. A manifest is stored by fetching it from the client
tests' stand-in transport, which touches no network, so it goes through the
same transaction a real one does.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import re
import threading
from contextlib import contextmanager
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.integrations import capabilities
from app.integrations import manifest as manifests
from app.integrations import pack_service, packs
from app.integrations import service as integrations
from app.tenancy import service
from tests.test_business_systems_migration import action_row, capability_row, integration_row
from tests.test_capability_packs_migration import acceptance_row
from tests.test_integrations_capabilities import OFF, ON_WHATSAPP, WHATSAPP, stored
from tests.test_integrations_client import Recorder, reply
from tests.test_integrations_service_db import (
    ACTOR,
    EARLIER,
    KEY,
    NOW,
    NOW_SQL,
    OTHER_KEY,
    OTHER_SLUG,
    SLUG,
    WAIT,
    _enable,
    _execute,
    _insert,
    _records,
    _rows,
    _world,
    keys,
)
from tests.test_migrations import bot_row, raw

pytestmark = pytest.mark.integration

EMPTY = {"type": "object", "properties": {}, "additionalProperties": False}
REFUND = {
    "name": "shop_request_refund",
    "title": {"en": "Request a refund", "zh": "申请退款"},
    "description": "Ask for a refund of one order.",
    "risk": "write_low",
    "confirmable": True,
    "requires_customer": False,
    "input_schema": {
        "type": "object",
        "properties": {"order_number": {"type": "string", "description": "The order's number", "maxLength": 32}},
        "required": ["order_number"],
        "additionalProperties": False,
    },
}
CANCEL = {**REFUND, "name": "shop_cancel_order", "confirmable": False}
SEARCH = {
    "name": "shop_search_products", "description": "Products matching a query.", "risk": "read",
    "requires_customer": False, "input_schema": EMPTY,
}
ORDERS = {
    "name": "shop_order_status", "description": "One of the customer's orders.", "risk": "read",
    "requires_customer": True, "input_schema": EMPTY,
}
ADDRESSES = {**ORDERS, "name": "shop_saved_addresses", "description": "The customer's saved addresses."}
VERIFY = {**SEARCH, "name": "shop_verify_member", "description": "Whether a member number is known."}
GONE = {**SEARCH, "name": "shop_gift_cards", "description": "Gift cards on sale."}
REFUND_NAME, CANCEL_NAME, SEARCH_NAME = REFUND["name"], CANCEL["name"], SEARCH["name"]
ORDERS_NAME, VERIFY_NAME, GONE_NAME = ORDERS["name"], VERIFY["name"], GONE["name"]
WRONG_CODE = "0123456789ab"


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


def _of_kind(capability: dict, kind: str) -> dict:
    return {**capability, "name": kind + capability["name"][len("shop"):]}


def manifest(*listed, kind="shop", webchat_token=True, verify=(), ascii_only=False) -> bytes:
    identity = {"webchat_token": webchat_token, "verify": list(verify)}
    data = {
        "contract_version": "1.1",
        "system": {"kind": kind, "name": f"Example {kind}"},
        "identity": identity,
        "capabilities": [_of_kind(capability, kind) for capability in listed],
    }
    return json.dumps(data, ensure_ascii=ascii_only).encode("utf-8")


def _run(world, operation, **arguments):
    with world.engine.begin() as connection:
        return operation(connection, actor=ACTOR, **arguments)


def _read(world, read, *arguments, **options):
    with world.engine.begin() as connection:
        return read(connection, *arguments, **options)


def _fetch(world, integration_id, *answers) -> integrations.Checked:
    return integrations.fetch_manifest(world.engine, integration_id, transport_factory=Recorder(*answers))


def _store(world, integration_id, raw_manifest) -> integrations.Checked:
    checked = _fetch(world, integration_id, reply(raw=raw_manifest))
    assert checked.ok
    return checked


def _connect(world, *listed, kind="shop", **options) -> integrations.Created:
    made = _run(world, integrations.create_integration, slug=SLUG, kind=kind, name=f"Example {kind}",
                base_url=f"https://{kind}.example.com", tenant_ref="tenant-apple")
    _run(world, integrations.generate_key, slug=SLUG, kind=kind, direction="outbound")
    _store(world, made.id, manifest(*listed, kind=kind, **options))
    return made


def _views(world, kind="shop", **options) -> dict[str, capabilities.CapabilityView]:
    return {view.name: view for view in _read(world, capabilities.list_capabilities, SLUG, kind, **options)}


def _code(world, name, kind="shop") -> str:
    return _views(world, kind)[name].review_code


def _open(world, name, kind="shop", code=None, outside_packs=True, **options) -> service.Outcome:
    """Opened with its review code; `outside_packs` said unless told not to, as these capabilities take no role."""
    code = _code(world, name, kind) if code is None else code
    return _run(
        world, capabilities.open_capability, slug=SLUG, kind=kind, name=name, review_code=code,
        outside_packs=outside_packs, **options,
    )


def _close(world, name, kind="shop") -> service.Outcome:
    return _run(world, capabilities.close_capability, slug=SLUG, kind=kind, name=name)


def _tighten(world, name, tightened, kind="shop") -> service.Outcome:
    return _run(world, capabilities.set_tightened, slug=SLUG, kind=kind, name=name, tightened=tightened)


def _capabilities(url) -> dict[str, dict]:
    return {row["name"]: row for row in _rows(url, "SELECT * FROM integration_capability ORDER BY id")}


def _ours(url) -> list[dict]:
    return [record for record in _records(url) if record["target_type"] == "integration_capability"]


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in ("integration", "integration_capability", "config_change")
    }


def _member_write(world, integration_id, subject="member-green-tree") -> None:
    _insert(world.url, "business_action", action_row(
        world.tenant, integration_id, world.channel, f"invocation-{subject}-{integration_id}",
        status="done", sent_at=EARLIER, subject=subject,
    ))


# --- opening, closing and tightening


def test_a_capability_new_in_a_manifest_is_off(world):
    """I-2: it has no row until it is opened, and the list says it is not open."""
    _connect(world, REFUND, SEARCH)

    assert _capabilities(world.url) == {}
    views = _views(world)
    assert list(views) == [REFUND_NAME, SEARCH_NAME]
    for view in views.values():
        assert (view.enabled, view.tightened, view.suspended_at) == (False, False, None)
        assert capabilities.NOT_OPEN in view.unusable


def test_opening_records_the_level_and_identity_in_effect_and_who_opened_it(world):
    made = _connect(world, REFUND, ORDERS)
    code = _code(world, REFUND_NAME)

    outcome = _open(world, REFUND_NAME, code=code)
    _open(world, ORDERS_NAME)

    rows = _capabilities(world.url)
    refund, orders = rows[REFUND_NAME], rows[ORDERS_NAME]
    assert outcome == service.Outcome(refund["id"], True)
    assert (refund["integration_id"], refund["enabled"], refund["tightened"], refund["opened_risk"],
            refund["opened_requires_customer"], refund["suspended_at"]) == (made.id, 1, 0, "write_low", 0, None)
    assert refund["created_at"] == refund["updated_at"] == NOW
    assert (orders["opened_risk"], orders["opened_requires_customer"]) == ("read", 1)
    record = _ours(world.url)[0]
    assert (record["tenant_id"], record["actor"], record["action"], record["target_id"]) == (
        world.tenant, ACTOR, "integration_capability.open", refund["id"]
    )
    assert record["changes"] == {
        "integration_id": {"from": None, "to": made.id},
        "name": {"from": None, "to": REFUND_NAME},
        "enabled": {"from": None, "to": True},
        "tightened": {"from": None, "to": False},
        "opened_risk": {"from": None, "to": "write_low"},
        "opened_requires_customer": {"from": None, "to": False},
        "review_code": code,
        "outside_packs": True,
    }


def test_open_again_tighten_let_go_and_close_each_record_only_a_change(world):
    _connect(world, REFUND)
    code = _code(world, REFUND_NAME)
    first = _open(world, REFUND_NAME)

    # The same again is no change.
    assert _open(world, REFUND_NAME) == service.Outcome(first.id, False)
    # Opened again tightened: what this opening says.
    assert _open(world, REFUND_NAME, tightened=True) == service.Outcome(first.id, True)
    assert _open(world, REFUND_NAME, tightened=True).changed is False
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["tightened"], row["opened_risk"]) == (1, "write_confirm")
    assert _ours(world.url)[-1]["changes"] == {
        "tightened": {"from": False, "to": True},
        "opened_risk": {"from": "write_low", "to": "write_confirm"},
        "review_code": code,
        "outside_packs": True,
    }

    # Let go, and tightened again: the recorded level follows.
    assert _tighten(world, REFUND_NAME, False).changed
    assert _tighten(world, REFUND_NAME, False).changed is False
    assert _capabilities(world.url)[REFUND_NAME]["opened_risk"] == "write_low"
    record = _ours(world.url)[-1]
    assert (record["action"], record["changes"]) == ("integration_capability.set_tightened", {
        "tightened": {"from": True, "to": False}, "opened_risk": {"from": "write_confirm", "to": "write_low"},
    })
    assert _tighten(world, REFUND_NAME, True).changed

    # Opened again without saying tightened: not kept from before.
    assert _open(world, REFUND_NAME).changed
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["tightened"], row["opened_risk"]) == (0, "write_low")

    assert _close(world, REFUND_NAME) == service.Outcome(first.id, True)
    assert _close(world, REFUND_NAME).changed is False
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["tightened"], row["opened_risk"], row["opened_requires_customer"]) == (
        0, 0, "write_low", 0
    )
    record = _ours(world.url)[-1]
    assert (record["action"], record["changes"]) == (
        "integration_capability.close", {"enabled": {"from": True, "to": False}}
    )
    assert [record["action"].split(".")[1] for record in _ours(world.url)] == [
        "open", "open", "set_tightened", "set_tightened", "open", "close"
    ]


def test_closing_one_never_opened_is_not_found(world):
    _connect(world, REFUND)

    with pytest.raises(service.NotFound, match="never been opened"):
        _close(world, REFUND_NAME)


@pytest.mark.parametrize(
    ("listed", "tightened", "says"),
    [
        ([REFUND], False, "is not open"),
        ([CANCEL], True, "cannot be tightened"),
        ([SEARCH], True, "cannot be tightened"),
    ],
    ids=["not open", "write_low not confirmable", "read"],
)
def test_tightening_is_refused_unless_open_and_confirmable(world, listed, tightened, says):
    _connect(world, *listed)
    name = listed[0]["name"]
    if says != "is not open":
        _open(world, name)
    before = _everything(world.url)

    with pytest.raises(service.Refused, match=says):
        _tighten(world, name, tightened)

    assert _everything(world.url) == before


def test_tightening_one_the_manifest_no_longer_lists_is_refused(world):
    made = _connect(world, REFUND)
    _open(world, REFUND_NAME)
    _store(world, made.id, manifest(SEARCH))
    before = _everything(world.url)

    with pytest.raises(service.Refused, match="does not list shop_request_refund now"):
        _tighten(world, REFUND_NAME, False)

    assert _everything(world.url) == before


# --- refusing to open, one by one as 15.8 lists them


def _refused(world, says, name=REFUND_NAME, kind="shop", code=WRONG_CODE, **options) -> str:
    before = _everything(world.url)
    with pytest.raises(service.Refused, match=says) as refused:
        _open(world, name, kind=kind, code=code, **options)
    assert _everything(world.url) == before
    return str(refused.value)


@pytest.mark.parametrize("stored", [None, {"text": "not a manifest"}], ids=["none", "unreadable"])
def test_opening_without_a_manifest_that_can_be_read_is_refused(world, stored):
    made = _run(world, integrations.create_integration, slug=SLUG, kind="shop", name="Example shop",
                base_url="https://shop.example.com", tenant_ref="tenant-apple")
    if stored is not None:
        _execute(world.url, "UPDATE integration SET manifest = %s, manifest_at = %s, checked_at = %s WHERE id = %s",
                 (json.dumps(stored), EARLIER, EARLIER, made.id))

    _refused(world, "no manifest that can be read")


def test_opening_after_a_check_that_failed_is_refused(world):
    made = _connect(world, REFUND)
    code = _code(world, REFUND_NAME)
    _fetch(world, made.id, reply(500))

    _refused(world, r"last check .* failed \(unsure\)", code=code)


def test_opening_after_the_address_changed_and_before_a_check_is_refused(world):
    _connect(world, REFUND)
    code = _code(world, REFUND_NAME)
    _run(world, integrations.update_integration, slug=SLUG, kind="shop", base_url="https://new-shop.example.com")

    _refused(world, "has not been checked", code=code)


def test_opening_one_the_manifest_does_not_list_is_refused(world):
    _connect(world, SEARCH)

    _refused(world, "does not list shop_request_refund")


def test_opening_one_that_verifies_is_refused(world):
    _connect(world, SEARCH, VERIFY, verify=[VERIFY_NAME])

    _refused(world, "identity.verify", name=VERIFY_NAME, code=_code(world, VERIFY_NAME))


def test_opening_one_named_as_a_local_tool_is_refused(world):
    # `food_order_status` is a demo tool's name; the food kind's prefix makes it a capability's too.
    _connect(world, {**SEARCH, "name": "shop_order_status"}, kind="food")

    _refused(world, "local tool", name="food_order_status", kind="food", code=_code(world, "food_order_status", "food"))


@pytest.mark.parametrize("listed", [CANCEL, SEARCH, {**REFUND, "risk": "write_confirm"}],
                         ids=["write_low not confirmable", "read", "write_confirm"])
def test_opening_tightened_one_that_cannot_be_is_refused(world, listed):
    _connect(world, listed)
    name = listed["name"]

    _refused(world, "cannot be tightened", name=name, code=_code(world, name), tightened=True)
    assert _open(world, name).changed


def test_opening_one_needing_a_member_without_a_web_chat_token_is_refused(world):
    _connect(world, ORDERS, webchat_token=False)

    _refused(world, r"needs a member.*identity\.webchat_token", name=ORDERS_NAME, code=_code(world, ORDERS_NAME))


@pytest.mark.parametrize(
    "changed",
    [
        {**REFUND, "title": {"en": "Refund one order"}},
        {**REFUND, "description": "Ask for a refund of one order, at once."},
        {**REFUND, "risk": "write_confirm"},
        {**REFUND, "requires_customer": True},
        {key: value for key, value in REFUND.items() if key != "confirmable"},
        {**REFUND, "input_schema": {**REFUND["input_schema"], "required": []}},
        {**REFUND, "input_schema": {**REFUND["input_schema"], "properties": {"order_number": {
            **REFUND["input_schema"]["properties"]["order_number"], "description": "The number on the receipt"}}}},
    ],
    ids=["title", "description", "risk", "requires_customer", "confirmable", "input_schema",
         "a property's description"],
)
def test_an_old_review_code_is_refused_once_a_reviewed_field_changed(world, changed):
    made = _connect(world, REFUND)
    old = _code(world, REFUND_NAME)
    _store(world, made.id, manifest(changed))

    _refused(world, f"review code {old} is not that of {REFUND_NAME}", code=old)
    assert _open(world, REFUND_NAME).changed


def test_a_field_not_reviewed_changed_keeps_the_code(world):
    made = _connect(world, REFUND)
    old = _code(world, REFUND_NAME)
    _store(world, made.id, manifest({**REFUND, "x_note": "built on Tuesday"}, SEARCH))

    assert _open(world, REFUND_NAME, code=old).changed


def test_a_review_code_is_found_for_a_description_with_a_lone_surrogate(world):
    lone = {**REFUND, "description": "Refund \ud800 one order"}
    _connect(world, lone, ascii_only=True)

    code = _code(world, REFUND_NAME)

    assert code == capabilities.code_of({**REFUND, "description": "Refund � one order"})
    assert _open(world, REFUND_NAME, code=code).changed


# --- stopping one that grew looser (I-3)


@pytest.mark.parametrize(
    ("opened", "tightened", "looser"),
    [
        (REFUND, False, {**REFUND, "risk": "read"}),
        (ORDERS, False, {**ORDERS, "requires_customer": False}),
        # Tightened, and no longer confirmable: the tightening means nothing now.
        (REFUND, True, {key: value for key, value in REFUND.items() if key != "confirmable"}),
        (REFUND, True, {**REFUND, "risk": "read"}),
    ],
    ids=["a lower level", "no member needed", "confirmable gone", "tightened and lower"],
)
def test_a_manifest_making_one_looser_suspends_it_in_the_same_transaction(world, opened, tightened, looser, caplog):
    made = _connect(world, opened, SEARCH)
    name = opened["name"]
    _open(world, name, tightened=tightened)
    _open(world, SEARCH_NAME)
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)
    caplog.clear()

    checked = _store(world, made.id, manifest(looser, SEARCH))

    assert checked.suspended == (name,)
    rows = _capabilities(world.url)
    assert (rows[name]["enabled"], rows[name]["suspended_at"], rows[name]["updated_at"]) == (0, NOW, NOW)
    assert (rows[SEARCH_NAME]["enabled"], rows[SEARCH_NAME]["suspended_at"]) == (1, None)
    record = _ours(world.url)[-1]
    assert (record["actor"], record["action"], record["target_id"], record["tenant_id"]) == (
        "system", "integration_capability.suspend", rows[name]["id"], world.tenant
    )
    assert record["changes"]["enabled"] == {"from": True, "to": False}
    assert record["changes"]["suspended_at"] == {"from": None, "to": NOW_SQL}
    errors = [r.getMessage() for r in caplog.records if r.name == integrations.logger.name and r.levelname == "ERROR"]
    assert errors == [f"integration {made.public_id}: the capability {name} is looser than when it was opened, and "
                      "is suspended until it is opened again"]
    # The others carry on; the suspended one is open again only by being opened.
    assert capabilities.SUSPENDED in _views(world)[name].unusable
    assert _open(world, name).changed
    assert _capabilities(world.url)[name]["suspended_at"] is None


@pytest.mark.parametrize(
    ("opened", "stricter"),
    [
        (REFUND, {**REFUND, "risk": "write_confirm"}),
        (SEARCH, {**SEARCH, "risk": "write_low"}),
        (SEARCH, {**SEARCH, "requires_customer": True}),
        (REFUND, {**REFUND, "description": "Ask for a refund; staff will look at it."}),
        (REFUND, {**REFUND, "title": {"en": "Refund"}}),
    ],
    ids=["write_confirm", "write_low", "member needed", "description", "title"],
)
def test_a_manifest_stricter_or_only_reworded_suspends_nothing(world, opened, stricter):
    made = _connect(world, opened)
    _open(world, opened["name"])
    records = len(_records(world.url))

    checked = _store(world, made.id, manifest(stricter))

    assert checked.suspended == ()
    assert _capabilities(world.url)[opened["name"]]["enabled"] == 1
    assert len(_records(world.url)) == records


def test_one_gone_from_the_manifest_is_kept_and_suspended_when_it_comes_back_looser(world):
    made = _connect(world, REFUND, SEARCH)
    _open(world, REFUND_NAME)

    gone = _store(world, made.id, manifest(SEARCH))
    assert gone.suspended == () and gone.removed == (REFUND_NAME,)
    assert _capabilities(world.url)[REFUND_NAME]["enabled"] == 1
    assert capabilities.NOT_IN_MANIFEST in _views(world)[REFUND_NAME].unusable

    back = _store(world, made.id, manifest({**REFUND, "risk": "read"}, SEARCH))
    assert back.suspended == (REFUND_NAME,)
    assert _capabilities(world.url)[REFUND_NAME]["enabled"] == 0


def test_a_tightened_one_suspended_for_losing_confirmable_opens_again_only_let_go(world):
    made = _connect(world, REFUND)
    _open(world, REFUND_NAME, tightened=True)
    unconfirmable = {key: value for key, value in REFUND.items() if key != "confirmable"}
    assert _store(world, made.id, manifest(unconfirmable)).suspended == (REFUND_NAME,)

    _refused(world, "cannot be tightened", code=_code(world, REFUND_NAME), tightened=True)
    assert _open(world, REFUND_NAME).changed
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["tightened"], row["opened_risk"], row["suspended_at"]) == (1, 0, "write_low", None)


def test_closing_a_suspended_one_clears_its_suspension(world):
    made = _connect(world, REFUND)
    _open(world, REFUND_NAME)
    _store(world, made.id, manifest({**REFUND, "risk": "read"}))

    assert _close(world, REFUND_NAME).changed
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["suspended_at"]) == (0, None)
    assert _ours(world.url)[-1]["changes"] == {"suspended_at": {"from": NOW_SQL, "to": None}}
    with pytest.raises(service.Refused, match="is not open"):
        _tighten(world, REFUND_NAME, False)


def test_suspending_is_undone_with_the_manifest_when_the_transaction_fails(world):
    made = _connect(world, REFUND)
    _open(world, REFUND_NAME)
    before = _everything(world.url)
    real = capabilities.suspend_loosened

    def failing(*arguments):
        assert real(*arguments) == (REFUND_NAME,)
        raise RuntimeError("the transaction fails after the suspension")

    with patch.object(capabilities, "suspend_loosened", failing), pytest.raises(RuntimeError):
        _fetch(world, made.id, reply(raw=manifest({**REFUND, "risk": "read"})))

    assert _everything(world.url) == before


# --- the integration that knows the tenant's members


def _member_systems(world):
    shop = _connect(world, ORDERS, ADDRESSES, SEARCH)
    crm = _connect(world, ORDERS, SEARCH, kind="crm")
    return shop, crm


@pytest.mark.parametrize("how", ["active", "disabled", "suspended"])
def test_another_integration_knowing_the_members_holds_a_member_capability_back(world, how):
    shop, crm = _member_systems(world)
    _open(world, ORDERS_NAME)
    if how == "active":
        _execute(world.url, "UPDATE integration SET status = 'active' WHERE id = %s", (shop.id,))
    if how == "suspended":
        _store(world, shop.id, manifest({**ORDERS, "requires_customer": False}, ADDRESSES, SEARCH))
        assert _capabilities(world.url)[ORDERS_NAME]["suspended_at"] is not None

    message = _refused(world, "knows the tenant's members already", name="crm_order_status", kind="crm",
                       code=_code(world, "crm_order_status", "crm"))

    assert f"the shop integration {shop.public_id} (shop_order_status)" in message
    assert "close those capabilities first" in message and capabilities.TOKEN_REMINDER in message
    # One needing no member is opened on it all the same.
    assert _open(world, "crm_search_products", kind="crm").changed
    # Once the other's are all closed, it is.
    _close(world, ORDERS_NAME)
    assert _open(world, "crm_order_status", kind="crm").changed


def test_the_integration_knowing_the_members_opens_another_without_being_asked(world):
    shop, _crm = _member_systems(world)
    _member_write(world, shop.id)
    _open(world, ORDERS_NAME, same_members=True)

    assert _open(world, ADDRESSES["name"]).changed
    assert "same_members" not in _ours(world.url)[-1]["changes"]


def test_two_connections_opening_on_two_integrations_at_once_open_only_one(world):
    _member_systems(world)
    codes = {kind: _code(world, f"{kind}_order_status", kind) for kind in ("shop", "crm")}
    results, errors = [], []

    def run(kind):
        try:
            results.append(_open(world, f"{kind}_order_status", kind=kind, code=codes[kind]))
        except Exception as error:  # judged by the test
            errors.append(error)

    with world.engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql(f"SELECT id FROM tenant WHERE id = {world.tenant} FOR UPDATE")
        threads = [threading.Thread(target=run, args=(kind,)) for kind in codes]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        assert all(thread.is_alive() for thread in threads) and not results and not errors
        transaction.commit()
        for thread in threads:
            thread.join(30)

    assert not any(thread.is_alive() for thread in threads)
    assert len(results) == 1 and results[0].changed
    [refused] = errors
    assert isinstance(refused, service.Refused) and "knows the tenant's members already" in str(refused)
    assert [row["enabled"] for row in _capabilities(world.url).values()] == [1]


def test_a_new_system_knowing_members_where_members_wrote_must_say_the_numbers_are_the_same(world):
    shop, crm = _member_systems(world)
    # A member wrote through the shop, which knows no members now.
    _member_write(world, shop.id)
    crm_code = _code(world, "crm_order_status", "crm")

    _refused(world, r"same set as before \(same_members\)", name="crm_order_status", kind="crm", code=crm_code)
    assert _open(world, "crm_order_status", kind="crm", same_members=True).changed
    assert _ours(world.url)[-1]["changes"]["same_members"] is True


def test_the_same_system_closed_and_opened_again_is_asked_again(world):
    shop, _crm = _member_systems(world)
    _member_write(world, shop.id)
    _open(world, ORDERS_NAME, same_members=True)
    _close(world, ORDERS_NAME)

    _refused(world, "same_members", name=ORDERS_NAME, code=_code(world, ORDERS_NAME))
    assert _open(world, ORDERS_NAME, same_members=True).changed


def test_anonymous_writes_alone_ask_nothing(world):
    shop, _crm = _member_systems(world)
    _member_write(world, shop.id, subject=None)

    assert _open(world, "crm_order_status", kind="crm").changed
    assert "same_members" not in _ours(world.url)[-1]["changes"]


# --- the operator's list


def test_the_list_gives_each_capability_its_levels_text_code_and_reasons(world):
    made = _connect(world, REFUND, CANCEL, SEARCH, VERIFY, ORDERS, GONE, verify=[VERIFY_NAME], webchat_token=False)
    _open(world, REFUND_NAME, tightened=True)
    _open(world, CANCEL_NAME)
    _open(world, SEARCH_NAME)
    _open(world, GONE_NAME)
    _store(world, made.id, manifest(REFUND, {**CANCEL, "risk": "read"}, SEARCH, VERIFY, ORDERS,
                                   verify=[VERIFY_NAME], webchat_token=False))
    _execute(world.url, "UPDATE integration SET status = 'active' WHERE id = %s", (made.id,))

    views = _views(world, lock=True)

    assert list(views) == [REFUND_NAME, CANCEL_NAME, SEARCH_NAME, VERIFY_NAME, ORDERS_NAME, GONE_NAME]
    refund = views[REFUND_NAME]
    assert (refund.enabled, refund.tightened, refund.risk, refund.effective_risk, refund.requires_customer) == (
        True, True, "write_low", "write_confirm", False
    )
    assert refund.title == manifests.Title(en="Request a refund", zh="申请退款")
    assert refund.description == REFUND["description"]
    assert json.loads(refund.input_schema) == REFUND["input_schema"] and "The order's number" in refund.input_schema
    assert refund.review_code == capabilities.code_of(REFUND)
    assert refund.unusable == ()
    cancel = views[CANCEL_NAME]
    assert (cancel.enabled, cancel.suspended_at, cancel.risk, cancel.opened_risk) == (False, NOW, "read", "write_low")
    assert cancel.unusable == (capabilities.SUSPENDED,)
    assert views[SEARCH_NAME].unusable == ()
    assert views[VERIFY_NAME].unusable == (capabilities.NOT_OPEN, capabilities.VERIFIES)
    assert views[ORDERS_NAME].unusable == (
        capabilities.NOT_OPEN, capabilities.NOT_MEMBER_SYSTEM, capabilities.NO_WEBCHAT_TOKEN
    )
    gone = views[GONE_NAME]
    assert (gone.enabled, gone.opened_risk, gone.risk, gone.effective_risk, gone.title, gone.description,
            gone.input_schema, gone.review_code) == (True, "read", None, None, None, None, None, None)
    assert gone.unusable == (capabilities.NOT_IN_MANIFEST,)


def test_the_list_says_the_tenant_the_integration_and_the_manifest(world):
    made = _connect(world, SEARCH)
    _open(world, SEARCH_NAME)
    _execute(world.url, "UPDATE integration SET manifest = NULL, manifest_at = NULL WHERE id = %s", (made.id,))
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.tenant,))

    [view] = _views(world).values()

    assert (view.name, view.enabled, view.risk) == (SEARCH_NAME, True, None)
    assert view.unusable == (capabilities.TENANT_INACTIVE, capabilities.INTEGRATION_DISABLED, capabilities.NO_MANIFEST)


def test_the_list_says_a_local_tools_name(world):
    _connect(world, {**SEARCH, "name": "shop_order_status"}, kind="food")

    assert capabilities.LOCAL_TOOL in _views(world, "food")["food_order_status"].unusable


def test_the_list_says_which_integration_knows_the_members(world):
    shop, crm = _member_systems(world)
    _open(world, ORDERS_NAME)
    for made in (shop, crm):
        _execute(world.url, "UPDATE integration SET status = 'active' WHERE id = %s", (made.id,))

    # The shop knows them: its other member capability is only not open.
    assert _views(world)[ORDERS_NAME].unusable == ()
    assert _views(world)[ADDRESSES["name"]].unusable == (capabilities.NOT_OPEN,)
    assert _views(world, "crm")["crm_order_status"].unusable == (
        capabilities.NOT_OPEN, capabilities.NOT_MEMBER_SYSTEM
    )


def test_the_review_tells_what_opening_one_needing_a_member_means(world):
    shop, _crm = _member_systems(world)

    assert _read(world, capabilities.review, SLUG, "shop", SEARCH_NAME).notes == ()
    first = _read(world, capabilities.review, SLUG, "shop", ORDERS_NAME)
    assert first.capability.review_code == _code(world, ORDERS_NAME)
    assert [capabilities.TOKEN_REMINDER in note for note in first.notes] == [True]
    _open(world, ORDERS_NAME)

    other = _read(world, capabilities.review, SLUG, "crm", "crm_order_status").notes
    assert capabilities.TOKEN_REMINDER in other[0]
    assert shop.public_id in other[1] and "close those capabilities first" in other[1]
    # Reviewing writes nothing.
    assert list(_capabilities(world.url)) == [ORDERS_NAME]


# --- storing a manifest and an operator's change at once


def _free(url, table, row_id) -> bool:
    """Whether no transaction holds a lock on the row: asked without waiting."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"SELECT id FROM {table} WHERE id = %s FOR UPDATE NOWAIT", (row_id,))
        return True
    except pymysql.err.OperationalError as error:
        if error.args[0] == 3572:
            return False
        raise
    finally:
        conn.close()


def test_storing_waits_on_the_tenant_an_operator_holds_and_holds_no_integration_meanwhile(world):
    made = _connect(world, REFUND)
    _open(world, REFUND_NAME)
    capability = _capabilities(world.url)[REFUND_NAME]["id"]
    results, errors = [], []

    def store():
        try:
            results.append(_fetch(world, made.id, reply(raw=manifest({**REFUND, "risk": "read"}))))
        except Exception as error:  # judged by the test
            errors.append(error)

    with world.engine.connect() as connection:
        transaction = connection.begin()
        # The first lock the operator's close takes.
        connection.exec_driver_sql(f"SELECT id FROM tenant WHERE id = {world.tenant} FOR UPDATE")
        thread = threading.Thread(target=store)
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results and not errors
        assert _free(world.url, "integration", made.id) and _free(world.url, "integration_capability", capability)
        capabilities.close_capability(connection, actor=ACTOR, slug=SLUG, kind="shop", name=REFUND_NAME)
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive() and errors == []
    # Closed first, it was no longer open to be suspended.
    [checked] = results
    assert checked.ok and checked.suspended == ()
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["suspended_at"]) == (0, None)


def test_an_operator_waits_on_the_tenant_storing_holds_and_holds_no_integration_meanwhile(world):
    made = _connect(world, REFUND)
    _open(world, REFUND_NAME)
    capability = _capabilities(world.url)[REFUND_NAME]["id"]
    looser = manifests.read_manifest(manifest({**REFUND, "risk": "read"}), "shop")
    results, errors = [], []

    def close():
        try:
            results.append(_close(world, REFUND_NAME))
        except Exception as error:  # judged by the test
            errors.append(error)

    with world.engine.connect() as connection:
        transaction = connection.begin()
        # The first lock storing a manifest takes.
        integrations._lock_tenant_shared(connection, world.tenant)
        thread = threading.Thread(target=close)
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not results and not errors
        assert _free(world.url, "integration", made.id) and _free(world.url, "integration_capability", capability)
        row = connection.execute(
            sa.select(integrations.INTEGRATION).where(integrations.INTEGRATION.c.id == made.id).with_for_update()
        ).one()
        suspended = capabilities.suspend_loosened(connection, row, looser, NOW_SQL)
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive() and errors == []
    assert suspended == (REFUND_NAME,)
    # Suspended first, then closed: the suspension cleared.
    [outcome] = results
    assert outcome.changed
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["suspended_at"]) == (0, None)
    assert [record["actor"] for record in _ours(world.url)][-2:] == ["system", ACTOR]


# --- what a bot may use now


def _bot(world) -> int:
    return _rows(world.url, "SELECT id FROM bot WHERE tenant_id = %s", (world.tenant,))[0]["id"]


def _lists(world, *names, config=None) -> None:
    """The bot's stored configuration, written straight in: giving it capabilities is CHAT-TASK-188's."""
    config = {"id": "web-bot", "capabilities": list(names)} if config is None else config
    _execute(world.url, "UPDATE bot SET config = %s WHERE tenant_id = %s", (json.dumps(config), world.tenant))


def _usable(world) -> list[capabilities.Usable]:
    return _read(world, capabilities.usable_capabilities, tenant_id=world.tenant, bot_id=_bot(world))


def _names(world) -> list[str]:
    return [usable.name for usable in _usable(world)]


def _one(world, name, **options) -> capabilities.Ready | None:
    return _read(world, capabilities.usable_capability, tenant_id=world.tenant, bot_id=_bot(world), name=name,
                 **options)


def _ready(world, *listed, kind="shop", **options) -> integrations.Created:
    """An integration enabled, every capability of `listed` opened, and the bot listing them all."""
    made = _connect(world, *listed, kind=kind, **options)
    names = [_of_kind(capability, kind)["name"] for capability in listed]
    for name in names:
        _open(world, name, kind=kind)
    _enable(world, made.id)
    _lists(world, *names)
    return made


def test_one_usable_carries_what_15_8_lists_in_the_bots_order(world):
    made = _connect(world, REFUND, SEARCH, ORDERS)
    _open(world, REFUND_NAME, tightened=True)
    _open(world, SEARCH_NAME)
    _open(world, ORDERS_NAME)
    _enable(world, made.id)
    _lists(world, ORDERS_NAME, REFUND_NAME, SEARCH_NAME)

    orders, refund, search = _usable(world)

    assert [orders.name, refund.name, search.name] == [ORDERS_NAME, REFUND_NAME, SEARCH_NAME]
    assert (refund.integration_id, refund.public_id, refund.kind, refund.base_url, refund.tenant_ref) == (
        made.id, made.public_id, "shop", "https://shop.example.com", "tenant-apple"
    )
    assert (refund.capability.name, refund.capability.risk, refund.capability.description) == (
        REFUND_NAME, "write_low", REFUND["description"]
    )
    assert refund.capability.title == manifests.Title(en="Request a refund", zh="申请退款")
    assert (refund.effective_risk, refund.requires_customer, refund.sends_customer) == ("write_confirm", False, True)
    assert (orders.effective_risk, orders.requires_customer, orders.sends_customer) == ("read", True, True)
    assert (search.effective_risk, search.requires_customer, search.sends_customer) == ("read", False, True)


@pytest.mark.parametrize(("stored", "allowed"), [
    (None, ()), ([], ()), (["otc_medicine", "alcohol"], ("otc_medicine", "alcohol")),
], ids=["never written", "none opened", "two opened"])
def test_one_usable_carries_its_schema_as_written_and_the_kinds_opened(world, stored, allowed):
    """15.15: the parsed schema has lost its properties' descriptions, which the model reads."""
    made = _ready(world, REFUND, SEARCH)
    if stored is not None:
        _execute(world.url, "UPDATE integration SET allowed_restricted = %s WHERE id = %s",
                 (json.dumps(stored), made.id))

    refund, search = _usable(world)
    ready = _one(world, REFUND_NAME)

    for usable in (refund, ready.capability):
        assert json.loads(usable.input_schema) == REFUND["input_schema"]
        assert usable.allowed_restricted == allowed
    assert json.loads(search.input_schema) == EMPTY
    assert "The order's number" in refund.input_schema and "The order's number" not in repr(refund)


def _suspend_tenant(world, made):
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.tenant,))


def _disable_bot(world, made):
    _execute(world.url, "UPDATE bot SET status = 'disabled' WHERE tenant_id = %s", (world.tenant,))


def _disable_integration(world, made):
    _execute(world.url, "UPDATE integration SET status = 'disabled' WHERE id = %s", (made.id,))


def _close_search(world, made):
    _close(world, SEARCH_NAME)


def _unlist_search(world, made):
    _store(world, made.id, manifest(ORDERS))


def _search_verifies(world, made):
    _store(world, made.id, manifest(SEARCH, ORDERS, verify=[SEARCH_NAME]))


def _search_looser_unsuspended(world, made):
    # Looser by the manifest now than recorded, without a storing that suspended it.
    _execute(world.url, "UPDATE integration_capability SET opened_risk = 'write_low' WHERE name = %s", (SEARCH_NAME,))


def _bot_without_search(world, made):
    _lists(world, ORDERS_NAME)


def _not_the_member_system(world, made):
    _execute(world.url, "UPDATE integration_capability SET opened_requires_customer = 0 WHERE name = %s",
             (ORDERS_NAME,))


def _no_webchat_token(world, made):
    _store(world, made.id, manifest(SEARCH, ORDERS, webchat_token=False))


@pytest.mark.parametrize(
    ("change", "left"),
    [
        (_suspend_tenant, {}),
        (_disable_bot, {}),
        (_disable_integration, {}),
        (_close_search, {ORDERS_NAME: True}),
        (_unlist_search, {ORDERS_NAME: True}),
        (_search_verifies, {ORDERS_NAME: True}),
        (_search_looser_unsuspended, {ORDERS_NAME: True}),
        (_bot_without_search, {ORDERS_NAME: True}),
        (_not_the_member_system, {SEARCH_NAME: False}),
        (_no_webchat_token, {SEARCH_NAME: False}),
    ],
    ids=["tenant not active", "bot not active", "integration disabled", "capability closed", "not listed",
         "verifies", "looser now", "not in the bot's list", "not the member system", "no web chat token"],
)
def test_each_condition_failing_alone_drops_that_one(world, change, left):
    made = _ready(world, SEARCH, ORDERS)
    assert {usable.name: usable.sends_customer for usable in _usable(world)} == {SEARCH_NAME: True, ORDERS_NAME: True}

    change(world, made)

    assert {usable.name: usable.sends_customer for usable in _usable(world)} == left
    for name in (SEARCH_NAME, ORDERS_NAME):
        assert (_one(world, name) is not None) == (name in left)


def test_one_named_as_a_local_tool_is_never_usable(world):
    made = _connect(world, SEARCH, {**SEARCH, "name": "shop_order_status"}, kind="food")
    _open(world, "food_search_products", kind="food")
    _enable(world, made.id)
    # Opening refuses it; a row written straight in stands for one that got there anyway.
    _insert(world.url, "integration_capability", {
        "integration_id": made.id, "name": "food_order_status", "enabled": 1, "tightened": 0, "opened_risk": "read",
        "opened_requires_customer": 0, "created_at": NOW_SQL, "updated_at": NOW_SQL,
    })
    _lists(world, "food_order_status", "food_search_products")

    assert _names(world) == ["food_search_products"]
    assert _one(world, "food_order_status") is None


@pytest.mark.parametrize(
    ("config", "names"),
    [
        ({"id": "web-bot"}, []),
        ({"id": "web-bot", "capabilities": SEARCH_NAME}, []),
        ({"id": "web-bot", "capabilities": [7, None, ORDERS_NAME, SEARCH_NAME, ORDERS_NAME]},
         [ORDERS_NAME, SEARCH_NAME]),
        ({"id": "web-bot", "capabilities": [f"shop_unknown_{n:02}" for n in range(20)] + [SEARCH_NAME]}, []),
        ([SEARCH_NAME], []),
    ],
    ids=["no list", "not a list", "not text, and twice", "past the 20th", "not an object"],
)
def test_a_bots_stored_list_is_guarded(world, config, names):
    _ready(world, SEARCH, ORDERS)
    _lists(world, config=config)

    assert _names(world) == names


def test_a_change_committed_elsewhere_is_seen_by_the_next_read_at_once(world):
    """I-8: no cache of a few seconds between; each read in a transaction of its own on one connection."""
    made = _ready(world, REFUND, SEARCH)
    bot = _bot(world)

    with world.engine.connect() as reader:
        def now():
            with reader.begin():
                listed = {usable.name: usable.effective_risk
                          for usable in capabilities.usable_capabilities(reader, tenant_id=world.tenant, bot_id=bot)}
                one = capabilities.usable_capability(reader, tenant_id=world.tenant, bot_id=bot, name=REFUND_NAME)
            assert (one is not None) == (REFUND_NAME in listed)
            return listed

        assert now() == {REFUND_NAME: "write_low", SEARCH_NAME: "read"}
        _tighten(world, REFUND_NAME, True)
        assert now() == {REFUND_NAME: "write_confirm", SEARCH_NAME: "read"}
        _close(world, SEARCH_NAME)
        assert now() == {REFUND_NAME: "write_confirm"}
        _run(world, integrations.set_integration_status, slug=SLUG, kind="shop", status="disabled")
        assert now() == {}
        _enable(world, made.id)
        assert now() == {REFUND_NAME: "write_confirm"}
        _disable_bot(world, made)
        assert now() == {}


@pytest.mark.parametrize("how", [_disable_integration, _no_webchat_token], ids=["disabled", "no web chat token"])
def test_another_integration_saying_it_issues_tokens_is_still_not_sent_the_customer(world, how):
    shop = _connect(world, SEARCH, ORDERS)
    crm = _connect(world, SEARCH, ORDERS, kind="crm")
    for name, kind in [(SEARCH_NAME, "shop"), (ORDERS_NAME, "shop"), ("crm_search_products", "crm")]:
        _open(world, name, kind=kind)
    _enable(world, shop.id)
    _enable(world, crm.id)
    _lists(world, SEARCH_NAME, ORDERS_NAME, "crm_search_products", "crm_order_status")
    assert {usable.name: usable.sends_customer for usable in _usable(world)} == {
        SEARCH_NAME: True, ORDERS_NAME: True, "crm_search_products": False
    }

    how(world, shop)

    left = {usable.name: usable.sends_customer for usable in _usable(world)}
    assert left["crm_search_products"] is False and "crm_order_status" not in left
    assert not any(left.values())
    assert _one(world, "crm_search_products").capability.sends_customer is False
    assert _one(world, "crm_order_status") is None


def test_one_that_came_to_need_a_member_is_used_on_the_member_system_only(world):
    shop = _connect(world, SEARCH, ORDERS)
    crm = _connect(world, SEARCH, kind="crm")
    for name, kind in [(SEARCH_NAME, "shop"), (ORDERS_NAME, "shop"), ("crm_search_products", "crm")]:
        _open(world, name, kind=kind)
    _enable(world, shop.id)
    _enable(world, crm.id)
    _lists(world, SEARCH_NAME, "crm_search_products")
    stricter = {**SEARCH, "requires_customer": True}

    assert _store(world, shop.id, manifest(stricter, ORDERS)).suspended == ()
    assert _store(world, crm.id, manifest(stricter, kind="crm")).suspended == ()

    [search] = _usable(world)
    assert (search.name, search.requires_customer, search.sends_customer) == (SEARCH_NAME, True, True)
    assert _one(world, SEARCH_NAME).capability.requires_customer is True
    assert _one(world, "crm_search_products") is None


def test_a_tenant_or_a_bot_not_there_is_not_found(world):
    other_tenant = _rows(world.url, "SELECT id FROM tenant WHERE slug = %s", (OTHER_SLUG,))[0]["id"]
    theirs = _insert(world.url, "bot", bot_row(other_tenant, "their-bot"))

    with pytest.raises(service.NotFound):
        _read(world, capabilities.usable_capabilities, tenant_id=999999, bot_id=_bot(world))
    with pytest.raises(service.NotFound):
        _read(world, capabilities.usable_capabilities, tenant_id=world.tenant, bot_id=theirs)
    with pytest.raises(service.NotFound):
        _read(world, capabilities.usable_capability, tenant_id=world.tenant, bot_id=theirs, name=SEARCH_NAME,
              lock=True)


# --- the one read before a request


def _logged(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records
            if record.name in (capabilities.logger.name, integrations.logger.name)]


@pytest.mark.parametrize("lock", [False, True])
def test_the_one_read_gives_the_address_and_key_and_its_repr_shows_neither(world, lock, caplog):
    made = _ready(world, REFUND, SEARCH)
    secret = _read(world, integrations.outbound_key, made.id).endpoint.secret
    caplog.set_level(logging.DEBUG)

    ready = _one(world, REFUND_NAME, lock=lock)

    assert (ready.capability.name, ready.capability.integration_id, ready.capability.effective_risk) == (
        REFUND_NAME, made.id, "write_low"
    )
    endpoint = ready.endpoint
    assert (endpoint.base_url, endpoint.public_id, endpoint.key_version, endpoint.secret) == (
        "https://shop.example.com", made.public_id, 1, secret
    )
    for shown in (repr(ready), str(ready)):
        assert REFUND_NAME in shown
        for hidden in (secret, "shop.example.com", REFUND["description"]):
            assert hidden not in shown
    assert _logged(caplog) == []


@pytest.mark.parametrize("lock", [False, True])
def test_one_not_usable_now_is_none_and_not_an_error(world, lock, caplog):
    _ready(world, REFUND, SEARCH)
    _lists(world, REFUND_NAME, "crm_search_products")
    _close(world, REFUND_NAME)
    caplog.set_level(logging.DEBUG)

    assert _one(world, REFUND_NAME, lock=lock) is None
    # Not in the bot's list, and of a kind the tenant has no integration of.
    assert _one(world, SEARCH_NAME, lock=lock) is None
    assert _one(world, "crm_search_products", lock=lock) is None
    assert [record for record in _logged(caplog) if record.levelno >= logging.ERROR] == []


def _no_current_key(world, made):
    _execute(world.url, "UPDATE integration_key SET status = 'revoked', secret_enc = NULL WHERE integration_id = %s",
             (made.id,))


@pytest.mark.parametrize("lock", [False, True])
@pytest.mark.parametrize("why", ["no current key", "cannot be opened"])
def test_no_current_key_or_one_that_cannot_be_opened_is_none_logged_without_text_or_key(world, why, lock, caplog):
    made = _ready(world, REFUND)
    secret = _read(world, integrations.outbound_key, made.id).endpoint.secret
    if why == "no current key":
        _no_current_key(world, made)
    caplog.set_level(logging.DEBUG)

    with keys(OTHER_KEY if why == "cannot be opened" else KEY):
        assert _one(world, REFUND_NAME, lock=lock) is None
        # The list has no key to give, and still gives it.
        assert _names(world) == [REFUND_NAME]

    errors = [record for record in _logged(caplog) if record.levelno >= logging.ERROR]
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert made.public_id in message and REFUND_NAME in message
    for record in _logged(caplog):
        for hidden in (secret, REFUND["description"], "shop.example.com"):
            assert hidden not in record.getMessage()


@pytest.mark.parametrize("change", ["close", "disable", "no longer the member system"])
def test_a_locking_read_after_a_plain_one_sees_what_was_committed_since(world, change):
    made = _ready(world, SEARCH, ORDERS)
    bot = _bot(world)
    asked = {"tenant_id": world.tenant, "bot_id": bot, "name": SEARCH_NAME}

    with world.engine.connect() as connection, connection.begin():
        # The plain read fixes the transaction's snapshot.
        before = capabilities.usable_capabilities(connection, tenant_id=world.tenant, bot_id=bot)
        assert [(usable.name, usable.sends_customer) for usable in before] == [
            (SEARCH_NAME, True), (ORDERS_NAME, True)
        ]
        if change == "close":
            _close(world, SEARCH_NAME)
        elif change == "disable":
            _disable_integration(world, made)
        else:
            _close(world, ORDERS_NAME)

        # Read as usual, the snapshot is what it was.
        plain = capabilities.usable_capability(connection, **asked)
        assert plain is not None and plain.capability.sends_customer is True
        locked = capabilities.usable_capability(connection, **asked, lock=True)

    if change == "no longer the member system":
        assert locked is not None and locked.capability.sends_customer is False
    else:
        assert locked is None


# --- packs, roles and acceptance on opening (CHAT-TASK-207)


TEXT = {"type": "string", "maxLength": 100}
PAGE = {"type": "integer", "minimum": 1}


def _schema(properties, required=()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


BROWSE = {
    "name": "shop_browse_catalog", "role": "catalog.browse", "description": "The categories, or one's products.",
    "risk": "read", "requires_customer": False, "input_schema": _schema({"category": TEXT, "page": PAGE}),
}
FIND = {
    "name": "shop_find_products", "role": "catalog.search", "description": "Products matching some words.",
    "risk": "read", "requires_customer": False, "input_schema": _schema({"query": TEXT, "page": PAGE}, ["query"]),
}
ITEM = {
    "name": "shop_product_detail", "role": "catalog.item", "description": "One product.",
    "risk": "read", "requires_customer": False, "input_schema": _schema({"item": TEXT}, ["item"]),
}
CATALOG = (BROWSE, FIND, ITEM)
BROWSE_NAME, FIND_NAME = BROWSE["name"], FIND["name"]
NO_ROLE = {key: value for key, value in BROWSE.items() if key != "role"}


def _definition(raw_manifest: bytes) -> str | None:
    read = manifests.read_manifest(raw_manifest, "shop")
    return packs.definition(read, capabilities.as_written(raw_manifest.decode("utf-8")), "catalog")


def _catalog(world, *more, **run) -> integrations.Created:
    """The catalog pack ready, with `more`, and its last run, against the manifest as it is, passed unless `run` says."""
    made = _connect(world, *CATALOG, *more)
    _insert(world.url, "integration_acceptance", acceptance_row(
        made.id, definition=_definition(manifest(*CATALOG, *more)), **run
    ))
    return made


def _open_role(world, name=BROWSE_NAME, **options) -> service.Outcome:
    return _open(world, name, outside_packs=False, **options)


def _run_set(world, made, sql, params=()) -> None:
    _execute(world.url, f"UPDATE integration_acceptance SET {sql} WHERE integration_id = %s", (*params, made.id))


def test_one_with_a_role_opens_once_its_pack_passed_an_acceptance_that_counts(world):
    made = _catalog(world)
    view = _views(world)[BROWSE_NAME]
    assert (view.role, view.pack, view.unopenable) == ("catalog.browse", "catalog", ())

    outcome = _open_role(world, code=view.review_code)

    row = _capabilities(world.url)[BROWSE_NAME]
    assert outcome == service.Outcome(row["id"], True)
    assert (row["enabled"], row["opened_risk"], row["opened_role"]) == (1, "read", "catalog.browse")
    record = _ours(world.url)[-1]
    assert (record["actor"], record["action"]) == (ACTOR, "integration_capability.open")
    assert record["changes"] == {
        "integration_id": {"from": None, "to": made.id},
        "name": {"from": None, "to": BROWSE_NAME},
        "enabled": {"from": None, "to": True},
        "tightened": {"from": None, "to": False},
        "opened_risk": {"from": None, "to": "read"},
        "opened_requires_customer": {"from": None, "to": False},
        "opened_role": {"from": None, "to": "catalog.browse"},
        "review_code": view.review_code,
    }
    # The same again writes nothing.
    assert _open_role(world).changed is False


def _pack_not_ready(world, made):
    _store(world, made.id, manifest(BROWSE, FIND))


def _not_run(world, made):
    _execute(world.url, "DELETE FROM integration_acceptance WHERE integration_id = %s", (made.id,))


def _failed(world, made):
    _run_set(world, made, "result = 'failed'")


def _unverified(world, made):
    _run_set(world, made, "result = 'unverified'")


def _another_address(world, made):
    _run_set(world, made, "base_url = %s", ("https://old-shop.example.com",))


def _another_tenant_ref(world, made):
    _run_set(world, made, "tenant_ref = %s", ("tenant-pear",))


def _definition_changed(world, made):
    _store(world, made.id, manifest(BROWSE, FIND, {**ITEM, "input_schema": _schema({"item": TEXT, "store": TEXT},
                                                                                     ["item"])}))


@pytest.mark.parametrize(
    ("change", "reason", "says"),
    [
        (_pack_not_ready, capabilities.PACK_NOT_READY, "catalog pack is not ready"),
        (_not_run, capabilities.NOT_RUN, "has not been through acceptance"),
        (_failed, capabilities.ACCEPTANCE_FAILED, "failed its acceptance"),
        (_unverified, capabilities.ACCEPTANCE_UNVERIFIED, "could not be verified"),
        (_another_address, capabilities.ADDRESS_CHANGED, "another address"),
        (_another_tenant_ref, capabilities.TENANT_REF_CHANGED, "another tenant_ref"),
        (_definition_changed, capabilities.DEFINITION_CHANGED, "roles in the manifest have changed"),
    ],
    ids=["pack not ready", "not run", "failed", "unverified", "address", "tenant_ref", "definition"],
)
def test_one_with_a_role_is_refused_saying_which_condition_fails(world, change, reason, says):
    made = _catalog(world)
    change(world, made)
    view = _views(world)[BROWSE_NAME]
    assert view.unopenable[0] == reason

    message = _refused(world, rf"cannot be opened now \({reason}\): .*{says}", name=BROWSE_NAME,
                       code=view.review_code, outside_packs=False)

    # Nothing the business system wrote.
    assert BROWSE["description"] not in message and "old-shop" not in message and "tenant-pear" not in message
    assert BROWSE_NAME not in _capabilities(world.url)


def test_a_pack_not_ready_says_why_its_run_does_not_count_too(world):
    made = _catalog(world)
    _not_run(world, made)
    _pack_not_ready(world, made)

    assert _views(world)[BROWSE_NAME].unopenable == (capabilities.PACK_NOT_READY, capabilities.NOT_RUN)


def test_one_with_no_role_is_opened_only_with_outside_packs_said_and_its_record_says_so(world):
    _connect(world, SEARCH)
    code = _code(world, SEARCH_NAME)
    assert _views(world)[SEARCH_NAME].unopenable == (capabilities.NEEDS_OUTSIDE_PACKS,)
    before = _everything(world.url)

    with pytest.raises(capabilities.OutsidePacksUnsaid, match=r"takes no role in a pack.*\(outside_packs\)") as asked:
        _open(world, SEARCH_NAME, code=code, outside_packs=False)

    assert "records who said so and when" in str(asked.value)
    assert _everything(world.url) == before
    assert _open(world, SEARCH_NAME, code=code).changed
    row = _capabilities(world.url)[SEARCH_NAME]
    assert (row["enabled"], row["opened_role"]) == (1, None)
    record = _ours(world.url)[-1]
    assert (record["actor"], record["created_at"], record["changes"]["outside_packs"]) == (ACTOR, NOW, True)
    assert "opened_role" not in record["changes"]


def test_outside_packs_said_of_one_with_a_role_is_refused(world):
    _catalog(world)

    _refused(world, "takes the role catalog.browse of the catalog pack: outside_packs is said only of",
             name=BROWSE_NAME, code=_code(world, BROWSE_NAME), outside_packs=True)


def test_only_the_role_changed_the_old_review_code_is_refused(world):
    made = _connect(world, NO_ROLE)
    old = _code(world, BROWSE_NAME)
    # An unknown role is no role: opened as before, outside the packs, but its code is another.
    _store(world, made.id, manifest({**NO_ROLE, "role": "catalog.list"}))

    _refused(world, f"review code {old} is not that of {BROWSE_NAME}", name=BROWSE_NAME, code=old)
    assert _code(world, BROWSE_NAME) != old
    assert _open(world, BROWSE_NAME).changed


@pytest.mark.parametrize(
    ("now", "to"),
    [(NO_ROLE, None), ({**BROWSE, "role": "catalog.item"}, "catalog.item")],
    ids=["role gone", "another role"],
)
def test_a_role_gone_or_another_suspends_it_and_records_why(world, now, to):
    made = _catalog(world, SEARCH)
    _open_role(world)
    _open(world, SEARCH_NAME)

    checked = _store(world, made.id, manifest(now, FIND, ITEM, SEARCH))

    assert checked.suspended == (BROWSE_NAME,)
    rows = _capabilities(world.url)
    assert (rows[BROWSE_NAME]["enabled"], rows[BROWSE_NAME]["suspended_at"]) == (0, NOW)
    assert rows[SEARCH_NAME]["enabled"] == 1
    record = _ours(world.url)[-1]
    assert (record["actor"], record["action"]) == ("system", "integration_capability.suspend")
    assert record["changes"]["loosened"]["role"] == {"from": "catalog.browse", "to": to}
    assert capabilities.SUSPENDED in _views(world)[BROWSE_NAME].unusable


def test_a_role_other_than_recorded_is_not_used_before_a_manifest_is_stored(world):
    made = _catalog(world)
    _open_role(world)
    _enable(world, made.id)
    _lists(world, BROWSE_NAME)
    assert _names(world) == [BROWSE_NAME]

    # Recorded as another, without a storing that suspended it.
    _execute(world.url, "UPDATE integration_capability SET opened_role = 'catalog.item' WHERE name = %s",
             (BROWSE_NAME,))

    assert _names(world) == []
    assert _one(world, BROWSE_NAME) is None and _one(world, BROWSE_NAME, lock=True) is None


def test_a_role_taken_since_or_none_recorded_suspends_nothing(world):
    made = _catalog(world, SEARCH)
    _open(world, SEARCH_NAME)
    _open_role(world)
    _enable(world, made.id)
    _lists(world, SEARCH_NAME, BROWSE_NAME)
    # Stands for one opened before roles were recorded.
    _execute(world.url, "UPDATE integration_capability SET opened_role = NULL WHERE name = %s", (BROWSE_NAME,))
    records = len(_records(world.url))

    # The one opened without a role takes one; the one with none recorded loses its own.
    checked = _store(world, made.id, manifest(NO_ROLE, FIND, ITEM, {**SEARCH, "role": "catalog.browse"}))

    assert checked.suspended == ()
    assert len(_records(world.url)) == records
    assert _names(world) == [SEARCH_NAME, BROWSE_NAME]


def test_an_open_one_carries_on_once_its_pack_is_not_ready_or_its_run_no_longer_counts(world):
    made = _catalog(world)
    _open_role(world)
    _enable(world, made.id)
    _lists(world, BROWSE_NAME)

    _not_run(world, made)
    assert _names(world) == [BROWSE_NAME]
    checked = _store(world, made.id, manifest(BROWSE, FIND))
    assert checked.suspended == ()
    assert _names(world) == [BROWSE_NAME] and _one(world, BROWSE_NAME, lock=True) is not None

    view = _views(world)[BROWSE_NAME]
    assert view.unusable == ()
    assert view.unopenable == (capabilities.PACK_NOT_READY, capabilities.NOT_RUN)
    # Letting it go, and closing it, look at neither.
    assert _tighten(world, BROWSE_NAME, False).changed is False
    assert _names(world) == [BROWSE_NAME]
    # Opening one anew is what they stop.
    with pytest.raises(service.Refused, match=r"\(pack_not_ready\)"):
        _open_role(world, FIND_NAME)


def test_tightening_and_letting_go_look_at_no_pack_nor_acceptance(world):
    refund = {**REFUND, "role": "refunds.request"}
    made = _connect(world, refund)
    # Opened before roles were recorded, as written straight in; its pack is not ready and never ran.
    _insert(world.url, "integration_capability", {
        "integration_id": made.id, "name": REFUND_NAME, "enabled": 1, "tightened": 0, "opened_risk": "write_low",
        "opened_requires_customer": 0, "created_at": NOW_SQL, "updated_at": NOW_SQL,
    })
    assert _views(world)[REFUND_NAME].unopenable[0] == capabilities.PACK_NOT_READY

    assert _tighten(world, REFUND_NAME, True).changed
    assert _tighten(world, REFUND_NAME, False).changed
    row = _capabilities(world.url)[REFUND_NAME]
    assert (row["enabled"], row["tightened"], row["opened_risk"], row["opened_role"]) == (1, 0, "write_low", None)


def test_the_list_gives_the_role_its_pack_and_why_it_cannot_be_opened_apart_from_why_unusable(world):
    made = _catalog(world, SEARCH, GONE, result="failed")
    _open(world, SEARCH_NAME)
    _open(world, GONE_NAME)
    _store(world, made.id, manifest(*CATALOG, SEARCH))

    views = _views(world, lock=True)

    browse = views[BROWSE_NAME]
    assert (browse.role, browse.pack, browse.opened_role) == ("catalog.browse", "catalog", None)
    assert browse.unopenable == (capabilities.ACCEPTANCE_FAILED,)
    assert browse.unusable == (capabilities.INTEGRATION_DISABLED, capabilities.NOT_OPEN)
    search = views[SEARCH_NAME]
    assert (search.role, search.pack, search.enabled) == (None, None, True)
    assert search.unopenable == (capabilities.NEEDS_OUTSIDE_PACKS,)
    assert search.unusable == (capabilities.INTEGRATION_DISABLED,)
    assert views[GONE_NAME].unopenable == ()
    reviewed = _read(world, capabilities.review, SLUG, "shop", BROWSE_NAME).capability
    assert (reviewed.role, reviewed.pack, reviewed.unopenable) == ("catalog.browse", "catalog",
                                                                   (capabilities.ACCEPTANCE_FAILED,))


# --- the ordering pack's link and its two needs (CHAT-TASK-211, DESIGN_MORE_PACKS.md 12.4)


ITEMS = {
    "type": "array", "minItems": 1, "maxItems": 20,
    "items": _schema({"item": TEXT, "quantity": {"type": "integer", "minimum": 1, "maximum": 9999}, "variant": TEXT},
                     ["item", "quantity"]),
}
CART = {
    "name": "shop_cart_link", "role": "ordering.link", "description": "A link to a cart with these products.",
    "risk": "read", "requires_customer": False, "input_schema": _schema({"lines": ITEMS}, ["lines"]),
}
CART_NAME = CART["name"]
HOST = "shop.example.com"


def _pack_definition(raw_manifest: bytes, pack: str, kind="shop") -> str | None:
    read = manifests.read_manifest(raw_manifest, kind)
    return packs.definition(read, capabilities.as_written(raw_manifest.decode("utf-8")), pack)


def _set_hosts(world, hosts=None, clear=False) -> service.Outcome:
    return _run(world, pack_service.set_link_hosts, slug=SLUG, kind="shop", hosts=hosts, clear=clear)


def _ordering(world, *listed, catalog="passed", hosts=(HOST,), ordering="passed") -> integrations.Created:
    """`listed` (the catalog pack and the link, unless given), the hosts registered first, and then each pack's run
    against the manifest as it is: `catalog` and `ordering` its result, None for none."""
    listed = listed or (*CATALOG, CART)
    made = _connect(world, *listed)
    if hosts:
        _set_hosts(world, list(hosts))
    raw_manifest = manifest(*listed)
    for pack, result in (("catalog", catalog), ("ordering", ordering)):
        if result is not None:
            _insert(world.url, "integration_acceptance", acceptance_row(
                made.id, pack, result=result, definition=_pack_definition(raw_manifest, pack) or "ab" * 32,
            ))
    return made


def test_the_order_link_opens_once_the_catalog_passed_and_a_host_is_registered(world):
    _ordering(world)
    view = _views(world)[CART_NAME]
    assert (view.role, view.pack, view.unopenable) == ("ordering.link", "ordering", ())

    assert _open_role(world, CART_NAME, code=view.review_code).changed
    row = _capabilities(world.url)[CART_NAME]
    assert (row["enabled"], row["opened_role"]) == (1, "ordering.link")


@pytest.mark.parametrize(
    ("setup", "reasons", "says"),
    [
        ({"hosts": ()}, (capabilities.NEEDS_LINK_HOSTS,), "set-link-hosts"),
        ({"catalog": None}, (capabilities.NEEDS_CATALOG,), "catalog pack ready"),
        ({"catalog": "failed"}, (capabilities.NEEDS_CATALOG,), "catalog pack ready"),
        ({"catalog": "unverified"}, (capabilities.NEEDS_CATALOG,), "catalog pack ready"),
        ({"ordering": None}, (capabilities.NOT_RUN,), "has not been through acceptance"),
        ({"ordering": "failed"}, (capabilities.ACCEPTANCE_FAILED,), "failed its acceptance"),
        ({"catalog": None, "hosts": (), "ordering": None},
         (capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS, capabilities.NOT_RUN), "catalog pack ready"),
    ],
    ids=["no hosts", "catalog not run", "catalog failed", "catalog unverified", "link not run", "link failed",
         "all three"],
)
def test_the_order_link_is_refused_saying_which_it_needs(world, setup, reasons, says):
    _ordering(world, **setup)
    view = _views(world)[CART_NAME]
    assert view.unopenable == reasons

    message = _refused(world, rf"cannot be opened now \({reasons[0]}\): .*{says}", name=CART_NAME,
                       code=view.review_code, outside_packs=False)

    assert "ordering pack" in message and HOST not in message
    assert CART_NAME not in _capabilities(world.url)
    # The catalog's own opening is as it was.
    if setup.get("catalog", "passed") == "passed":
        assert _views(world)[BROWSE_NAME].unopenable == ()


def test_the_catalog_pack_not_ready_is_a_need_and_the_links_own_pack_not_ready_comes_first(world):
    _ordering(world, BROWSE, FIND, {**CART, "input_schema": _schema({})}, catalog="passed", hosts=(),
              ordering=None)

    view = _views(world)[CART_NAME]

    assert view.unopenable == (
        capabilities.PACK_NOT_READY, capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS, capabilities.NOT_RUN,
    )
    _refused(world, r"\(pack_not_ready\)", name=CART_NAME, code=view.review_code, outside_packs=False)


def test_another_integrations_catalog_counts_for_nothing(world):
    _ordering(world, catalog=None)
    crm = _connect(world, *CATALOG, kind="crm")
    _insert(world.url, "integration_acceptance", acceptance_row(
        crm.id, "catalog", base_url="https://crm.example.com",
        definition=_pack_definition(manifest(*CATALOG, kind="crm"), "catalog", "crm"),
    ))
    assert _views(world, "crm")["crm_browse_catalog"].unopenable == ()

    assert _views(world)[CART_NAME].unopenable == (capabilities.NEEDS_CATALOG,)


def test_the_delivery_pack_and_the_first_three_need_no_host(world):
    quote = {
        "name": "shop_delivery_quote", "role": "delivery.quote", "description": "What delivery to a place costs.",
        "risk": "read", "requires_customer": False,
        "input_schema": _schema({"state": TEXT, "postcode": TEXT}),
    }
    made = _ordering(world, *CATALOG, quote, hosts=(), ordering=None)
    _insert(world.url, "integration_acceptance", acceptance_row(
        made.id, "delivery", definition=_pack_definition(manifest(*CATALOG, quote), "delivery"),
    ))

    views = _views(world)

    assert views[quote["name"]].unopenable == () and views[BROWSE_NAME].unopenable == ()
    assert _open_role(world, quote["name"]).changed and _open_role(world).changed


def test_changing_the_hosts_voids_the_links_acceptance_only(world):
    _ordering(world)

    assert _set_hosts(world, ["pay.example.com"]).changed

    assert _views(world)[CART_NAME].unopenable == (capabilities.NOT_RUN,)
    assert _views(world)[BROWSE_NAME].unopenable == ()
    assert [row["pack"] for row in _rows(world.url, "SELECT pack FROM integration_acceptance")] == ["catalog"]


def test_the_same_hosts_again_void_nothing(world):
    _ordering(world)

    assert _set_hosts(world, [HOST, HOST]).changed is False

    assert _views(world)[CART_NAME].unopenable == ()


def test_an_open_link_is_not_stopped_by_hosts_cleared_or_the_catalog_gone_and_both_are_said(world):
    made = _ordering(world)
    _open_role(world, CART_NAME)
    _enable(world, made.id)
    _lists(world, CART_NAME)
    assert _names(world) == [CART_NAME]

    assert _set_hosts(world, clear=True).changed
    assert _names(world) == [CART_NAME]
    checked = _store(world, made.id, manifest(BROWSE, FIND, CART))
    assert checked.suspended == ()

    assert _names(world) == [CART_NAME] and _one(world, CART_NAME, lock=True) is not None
    view = _views(world)[CART_NAME]
    assert (view.enabled, view.unusable) == (True, ())
    assert view.unopenable == (capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS, capabilities.NOT_RUN)
    ordering = next(pack for pack in _read(world, pack_service.pack_status, SLUG, "shop").packs
                    if pack.pack == "ordering")
    assert [issue.code for issue in ordering.issues][:2] == [capabilities.NEEDS_CATALOG, capabilities.NEEDS_LINK_HOSTS]
    assert ordering.open == (CART_NAME,)


# --- what keeps a bot off WhatsApp (DESIGN_CAPABILITY_PACKS.md 14.5, CHAT-TASK-245)


def _whatsapp_integration(url, tenant_id, public_id="ig_" + "a" * 24, **overrides) -> int:
    """The tenant's shop, disabled and never opened, its stored manifest WHATSAPP's, written straight in."""
    # The manifest and when it came go in together (ck_integration_manifest).
    return _insert(url, "integration", integration_row(
        tenant_id, public_id, **{"manifest": stored(WHATSAPP), "manifest_at": EARLIER, "checked_at": EARLIER,
                                 **overrides}
    ))


def _off(world, names, tenant_id=None, lock=False) -> dict[str, str]:
    with world.engine.begin() as connection:
        found = capabilities.off_whatsapp(
            connection, tenant_id=world.tenant if tenant_id is None else tenant_id, names=names, lock=lock
        )
    return {off.name: off.reason for off in found}


def test_off_whatsapp_judges_the_tenants_integration_disabled_and_never_opened(world):
    _whatsapp_integration(world.url, world.tenant)

    assert _off(world, ON_WHATSAPP) == {}
    assert _off(world, [*ON_WHATSAPP, *OFF, "shop_gone", "erp_browse"]) == {
        **OFF, "shop_gone": capabilities.NOT_IN_MANIFEST, "erp_browse": capabilities.NOT_CONNECTED,
    }
    assert _rows(world.url, "SELECT * FROM integration_capability") == []


def test_off_whatsapp_keeps_the_names_order_and_each_once(world):
    _whatsapp_integration(world.url, world.tenant)

    with world.engine.begin() as connection:
        found = capabilities.off_whatsapp(
            connection, tenant_id=world.tenant, names=["shop_cart", "shop_browse", "shop_verify", "shop_cart"],
            lock=False,
        )

    assert found == (
        capabilities.OffWhatsApp("shop_cart", packs.NOT_CATALOG),
        capabilities.OffWhatsApp("shop_verify", capabilities.VERIFIES),
    )


def test_another_tenants_integration_of_the_kind_is_not_this_tenants(world):
    [other] = _rows(world.url, "SELECT id FROM tenant WHERE slug = %s", (OTHER_SLUG,))
    _whatsapp_integration(world.url, other["id"])

    assert _off(world, ON_WHATSAPP) == dict.fromkeys(ON_WHATSAPP, capabilities.NOT_CONNECTED)
    assert _off(world, ON_WHATSAPP, tenant_id=other["id"]) == {}


def test_a_manifest_that_cannot_be_read_or_none_keeps_a_bot_off(world):
    made = _whatsapp_integration(world.url, world.tenant)
    for value in (None, json.dumps(integrations.stored_value("{not json"))):
        _execute(world.url, "UPDATE integration SET manifest = %s, manifest_at = %s WHERE id = %s",
                 (value, None if value is None else EARLIER, made))
        assert _off(world, ["shop_browse"]) == {"shop_browse": capabilities.NO_MANIFEST}


def test_the_rows_tightening_is_the_level_in_effect(world):
    made = _whatsapp_integration(world.url, world.tenant)
    _insert(world.url, "integration_capability", capability_row(made, "shop_browse_writing", tightened=True))
    _insert(world.url, "integration_capability", capability_row(made, "shop_browse", tightened=True))

    assert _off(world, ["shop_browse_writing", "shop_browse"]) == {"shop_browse_writing": packs.WRITES}


@contextmanager
def _sent(engine):
    sent = []

    def capture(conn, cursor, statement, *rest):
        sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)


def _locking(statement: str) -> bool:
    return statement.rstrip().upper().endswith(("FOR UPDATE", "FOR SHARE", "LOCK IN SHARE MODE"))


@pytest.mark.parametrize("lock", [True, False])
def test_off_whatsapp_reads_the_integrations_and_capabilities_locked_only_when_told(world, lock):
    made = _whatsapp_integration(world.url, world.tenant)
    _insert(world.url, "integration_capability", capability_row(made, "shop_browse"))

    with _sent(world.engine) as sent:
        assert _off(world, ["shop_browse", "shop_cart"], lock=lock) == {"shop_cart": packs.NOT_CATALOG}

    reads = [s for s in sent if re.match(r"^\s*SELECT\b.*\bFROM\s+`?(integration|integration_capability)\b", s,
                                         re.IGNORECASE | re.DOTALL)]
    assert any("FROM integration_capability" in s for s in reads)
    assert [_locking(s) for s in reads] == [lock] * len(reads) and len(reads) == 2


# --- the contact form's address rule on opening, loosening and using (CHAT-TASK-234, DESIGN_CONTACT_FORM.md 12.7)


DETAILS = {"type": "string", "maxLength": 1000}
ENQUIRY = {
    "name": "shop_enquiry", "role": "enquiry.submit", "description": "Pass a customer's enquiry to the shop.",
    "risk": "write_low", "requires_customer": False, "contact": {"address": "none"},
    "input_schema": _schema({"topic": TEXT, "details": DETAILS, "area": TEXT}, ["topic", "details"]),
}
ENQUIRY_NAME = ENQUIRY["name"]
# The same capability before it took the role: opened outside the packs.
NO_CONTACT_ROLE = {key: value for key, value in ENQUIRY.items() if key not in ("role", "contact")}


def _asking(address, **more) -> dict:
    """ENQUIRY asking for `address`."""
    return {**ENQUIRY, "contact": {"address": address}, **more}


def _enquiry(world, *listed, accepted=True) -> integrations.Created:
    """`listed` (ENQUIRY, unless given) connected, and the enquiry pack's run against it passed unless not `accepted`."""
    listed = listed or (ENQUIRY,)
    made = _connect(world, *listed)
    if accepted:
        _insert(world.url, "integration_acceptance", acceptance_row(
            made.id, "enquiry", definition=_pack_definition(manifest(*listed), "enquiry"),
        ))
    return made


def _contact_ready(world, *listed) -> integrations.Created:
    """`_enquiry`, the contact role and every other of `listed` opened, the integration enabled and the bot listing
    them all, the contact role first."""
    listed = listed or (ENQUIRY,)
    made = _enquiry(world, *listed)
    names = [capability["name"] for capability in listed]
    for capability in listed:
        _open(world, capability["name"], outside_packs=capability.get("role") is None)
    _enable(world, made.id)
    _lists(world, *names)
    return made


@pytest.mark.parametrize("address", packs.ADDRESS_RULES)
def test_opening_a_contact_role_records_its_address_rule_and_any_other_none(world, address):
    made = _enquiry(world, _asking(address), REFUND)
    code = _code(world, ENQUIRY_NAME)

    _open_role(world, ENQUIRY_NAME, code=code)
    _open(world, REFUND_NAME)

    rows = _capabilities(world.url)
    enquiry = rows[ENQUIRY_NAME]
    assert (enquiry["enabled"], enquiry["opened_role"], enquiry["opened_address"]) == (1, "enquiry.submit", address)
    assert rows[REFUND_NAME]["opened_address"] is None
    opened, other = _ours(world.url)
    assert opened["changes"] == {
        "integration_id": {"from": None, "to": made.id},
        "name": {"from": None, "to": ENQUIRY_NAME},
        "enabled": {"from": None, "to": True},
        "tightened": {"from": None, "to": False},
        "opened_risk": {"from": None, "to": "write_low"},
        "opened_requires_customer": {"from": None, "to": False},
        "opened_role": {"from": None, "to": "enquiry.submit"},
        "opened_address": {"from": None, "to": address},
        "review_code": code,
    }
    assert "opened_address" not in other["changes"]
    # The same again writes nothing.
    assert _open_role(world, ENQUIRY_NAME).changed is False
    views = _views(world)
    assert (views[ENQUIRY_NAME].address_rule, views[ENQUIRY_NAME].opened_address) == (address, address)
    assert (views[REFUND_NAME].address_rule, views[REFUND_NAME].opened_address) == (None, None)


def test_a_contact_role_whose_pack_never_passed_is_still_not_opened(world):
    _enquiry(world, accepted=False)
    view = _views(world)[ENQUIRY_NAME]
    assert view.unopenable == (capabilities.NOT_RUN,)

    _refused(world, r"cannot be opened now \(not_run\)", name=ENQUIRY_NAME, code=view.review_code,
             outside_packs=False)
    assert ENQUIRY_NAME not in _capabilities(world.url)


def test_only_the_contact_changed_the_old_review_code_is_refused(world):
    made = _enquiry(world)
    old = _code(world, ENQUIRY_NAME)
    now = manifest(_asking("optional"))
    _store(world, made.id, now)
    # Accepted again as it is now: only the review code stands in the way.
    _run_set(world, made, "definition = %s", (_pack_definition(now, "enquiry"),))

    _refused(world, f"review code {old} is not that of {ENQUIRY_NAME}", name=ENQUIRY_NAME, code=old,
             outside_packs=False)
    assert _code(world, ENQUIRY_NAME) != old
    assert _open_role(world, ENQUIRY_NAME).changed


def test_the_review_shows_the_address_rule_before_opening(world):
    _enquiry(world, _asking("required"))

    reviewed = _read(world, capabilities.review, SLUG, "shop", ENQUIRY_NAME).capability

    assert (reviewed.role, reviewed.address_rule, reviewed.opened_address) == ("enquiry.submit", "required", None)
    assert reviewed.unusable == (capabilities.INTEGRATION_DISABLED, capabilities.NOT_OPEN)


@pytest.mark.parametrize(
    ("opened", "now"),
    [("none", "optional"), ("optional", "required"), ("none", "required")],
    ids=["none to optional", "optional to required", "none to required"],
)
def test_more_of_an_address_asked_suspends_it_and_records_the_address(world, opened, now):
    made = _enquiry(world, _asking(opened), SEARCH)
    _open_role(world, ENQUIRY_NAME)
    _open(world, SEARCH_NAME)

    checked = _store(world, made.id, manifest(_asking(now), SEARCH))

    assert checked.suspended == (ENQUIRY_NAME,)
    rows = _capabilities(world.url)
    enquiry = rows[ENQUIRY_NAME]
    assert (enquiry["enabled"], enquiry["suspended_at"], enquiry["opened_address"]) == (0, NOW, opened)
    assert rows[SEARCH_NAME]["enabled"] == 1
    record = _ours(world.url)[-1]
    assert (record["actor"], record["action"], record["target_id"]) == (
        "system", "integration_capability.suspend", enquiry["id"]
    )
    assert record["changes"] == {
        "enabled": {"from": True, "to": False},
        "suspended_at": {"from": None, "to": NOW_SQL},
        "loosened": {
            "risk": {"from": "write_low", "to": "write_low"},
            "requires_customer": {"from": False, "to": False},
            "address": {"from": opened, "to": now},
        },
    }
    assert capabilities.SUSPENDED in _views(world)[ENQUIRY_NAME].unusable
    # Opened again, it records what is asked now.
    _run_set(world, made, "definition = %s", (_pack_definition(manifest(_asking(now), SEARCH), "enquiry"),))
    assert _open_role(world, ENQUIRY_NAME).changed
    assert _capabilities(world.url)[ENQUIRY_NAME]["opened_address"] == now


@pytest.mark.parametrize(
    ("opened", "now"),
    [("optional", "none"), ("required", "optional"), ("required", "none"), ("optional", "optional")],
    ids=["optional to none", "required to optional", "required to none", "the same"],
)
def test_less_of_an_address_asked_suspends_nothing_and_is_used_as_asked_now(world, opened, now):
    made = _contact_ready(world, _asking(opened))
    records = len(_records(world.url))

    checked = _store(world, made.id, manifest(_asking(now)))

    assert checked.suspended == ()
    assert len(_records(world.url)) == records
    assert _capabilities(world.url)[ENQUIRY_NAME]["opened_address"] == opened
    [usable] = _usable(world)
    assert (usable.name, usable.address_rule) == (ENQUIRY_NAME, now)
    assert _one(world, ENQUIRY_NAME, lock=True).capability.address_rule == now


def _opened_outside_the_packs(world):
    """Opened with no role, and so no address rule; it takes the role since."""
    made = _connect(world, NO_CONTACT_ROLE)
    _open(world, ENQUIRY_NAME)
    return made, None


def _opened_before_the_column(world):
    """Opened with the role, the address rule not recorded: as it would be written before this column was."""
    made = _enquiry(world)
    _open_role(world, ENQUIRY_NAME)
    _execute(world.url, "UPDATE integration_capability SET opened_address = NULL WHERE name = %s", (ENQUIRY_NAME,))
    return made, "enquiry.submit"


@pytest.mark.parametrize("opening", [_opened_outside_the_packs, _opened_before_the_column],
                         ids=["outside the packs", "not recorded"])
def test_one_opened_with_no_address_rule_that_asks_for_one_now_is_looser(world, opening):
    made, role = opening(world)
    _enable(world, made.id)
    _lists(world, ENQUIRY_NAME)
    if role is None:
        # No role yet: used as before.
        assert _names(world) == [ENQUIRY_NAME]
    else:
        # Judged looser before any manifest is stored: not used.
        assert _names(world) == [] and _one(world, ENQUIRY_NAME, lock=True) is None

    checked = _store(world, made.id, manifest(ENQUIRY))

    assert checked.suspended == (ENQUIRY_NAME,)
    loosened = _ours(world.url)[-1]["changes"]["loosened"]
    assert loosened["address"] == {"from": None, "to": "none"}
    # A role taken since is no looser by itself.
    assert "role" not in loosened
    assert _names(world) == []


@pytest.mark.parametrize(
    "broken",
    [
        NO_CONTACT_ROLE | {"role": "enquiry.submit"},
        _asking("always"),
        {**ENQUIRY, "contact": "none"},
        {**ENQUIRY, "input_schema": _schema({"topic": TEXT, "details": DETAILS, "phone": TEXT}, ["topic", "details"])},
        {**ENQUIRY, "input_schema": _schema({"topic": TEXT, "details": DETAILS, "Contact_Given": {"type": "boolean"}},
                                            ["topic", "details"])},
    ],
    ids=["no contact", "a rule not known", "not an object", "a reserved input", "another case"],
)
def test_a_contact_gone_wrong_or_a_reserved_input_stops_it_unsuspended_until_put_right(world, broken):
    made = _contact_ready(world, ENQUIRY, SEARCH)
    assert _names(world) == [ENQUIRY_NAME, SEARCH_NAME]
    records = len(_records(world.url))

    checked = _store(world, made.id, manifest(broken, SEARCH))

    assert checked.suspended == ()
    assert len(_records(world.url)) == records
    row = _capabilities(world.url)[ENQUIRY_NAME]
    assert (row["enabled"], row["suspended_at"], row["opened_address"]) == (1, None, "none")
    assert _names(world) == [SEARCH_NAME]
    assert _one(world, ENQUIRY_NAME) is None and _one(world, ENQUIRY_NAME, lock=True) is None
    assert _views(world)[ENQUIRY_NAME].unusable == (capabilities.CONTACT_UNREADY,)

    # Put right, it is used again without being opened again.
    _store(world, made.id, manifest(ENQUIRY, SEARCH))
    assert _names(world) == [ENQUIRY_NAME, SEARCH_NAME]
    assert _one(world, ENQUIRY_NAME, lock=True).capability.address_rule == "none"
    assert _views(world)[ENQUIRY_NAME].unusable == ()
    assert len(_records(world.url)) == records


def test_the_reserved_names_stop_no_capability_but_a_contact_roles(world):
    """DESIGN_CONTACT_FORM.md 6: another capability taking `phone` as before is used as before."""
    phone = {**SEARCH, "input_schema": _schema({"phone": TEXT, "email": TEXT})}
    browse = {**BROWSE, "contact": "anything"}
    made = _catalog(world)
    _open_role(world)
    _store(world, made.id, manifest(browse, FIND, ITEM, phone))
    _open(world, SEARCH_NAME)
    _enable(world, made.id)
    _lists(world, BROWSE_NAME, SEARCH_NAME)

    assert _names(world) == [BROWSE_NAME, SEARCH_NAME]
    for usable in _usable(world):
        assert usable.address_rule is None
    views = _views(world)
    assert views[BROWSE_NAME].unusable == views[SEARCH_NAME].unusable == ()
    assert _capabilities(world.url)[BROWSE_NAME]["opened_address"] is None
