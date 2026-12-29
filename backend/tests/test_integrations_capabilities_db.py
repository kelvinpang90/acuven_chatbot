"""Opening, closing and tightening capabilities, and stopping one that grew looser, against a database (CHAT-TASK-186).

DESIGN_INTEGRATION.md 3.2 (I-2, I-3) and 15.8, and the rules common to 15.7
to 15.14. Every test here is marked `integration` and starts, as
test_integrations_service_db.py's do, from a database migrated to head as the
demo instance with a tenant and its web chat channel written straight in; the
clock is held at `NOW`. A manifest is stored by fetching it from the client
tests' stand-in transport, which touches no network, so it goes through the
same transaction a real one does.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.integrations import capabilities
from app.integrations import manifest as manifests
from app.integrations import service as integrations
from app.tenancy import service
from tests.test_business_systems_migration import action_row
from tests.test_integrations_client import Recorder, reply
from tests.test_integrations_service_db import (
    ACTOR,
    EARLIER,
    NOW,
    NOW_SQL,
    SLUG,
    WAIT,
    _execute,
    _insert,
    _records,
    _rows,
    _world,
    keys,
)
from tests.test_migrations import raw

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


def _open(world, name, kind="shop", code=None, **options) -> service.Outcome:
    code = _code(world, name, kind) if code is None else code
    return _run(world, capabilities.open_capability, slug=SLUG, kind=kind, name=name, review_code=code, **options)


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
