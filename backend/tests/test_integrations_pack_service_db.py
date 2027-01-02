"""The packs an integration should have, its restricted categories and its packs' status, against a database
(CHAT-TASK-203); its link hosts (CHAT-TASK-211).

DESIGN_CAPABILITY_PACKS.md 13.3 and 13.5, DESIGN_MORE_PACKS.md 12.4. Every test here is marked
`integration` and starts, as test_integrations_capabilities_db.py's do, from
a database migrated to head as the demo instance with a tenant and its web
chat channel written straight in; the clock is held at `NOW`. A manifest is
stored by fetching it from the client tests' stand-in transport; an
acceptance run is written straight in, as storing one is CHAT-TASK-206's.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import json
from unittest.mock import patch

import pytest

from app.integrations import pack_service, packs
from app.integrations import service as integrations
from app.tenancy import service
from tests.test_capability_packs_migration import acceptance_row
from tests.test_integrations_capabilities_db import (
    BROWSE_NAME,
    CATALOG,
    SEARCH,
    _catalog,
    _connect,
    _open,
    _read,
    _run,
    _store,
    manifest,
)
from tests.test_integrations_service_db import ACTOR, NOW, SLUG, _execute, _insert, _records, _rows, _world, keys

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys():
        yield


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    yield made
    made.engine.dispose()


def _set_packs(world, packs_given, kind="shop") -> service.Outcome:
    return _run(world, pack_service.set_expected_packs, slug=SLUG, kind=kind, packs=packs_given)


def _set_restricted(world, categories, kind="shop") -> service.Outcome:
    return _run(world, pack_service.set_allowed_restricted, slug=SLUG, kind=kind, categories=categories)


def _stored(world, column):
    value = _rows(world.url, f"SELECT {column} FROM integration")[0][column]
    return None if value is None else json.loads(value)


def _ours(world) -> list[dict]:
    return [record for record in _records(world.url) if record["action"].startswith("integration.set_")]


def _everything(url) -> dict:
    return {table: _rows(url, f"SELECT * FROM {table} ORDER BY id") for table in ("integration", "config_change")}


def _status(world, **options) -> pack_service.Status:
    return _read(world, pack_service.pack_status, SLUG, "shop", **options)


# --- the writes


def test_the_packs_are_written_once_each_in_order_and_recorded(world):
    made = _connect(world, SEARCH)

    outcome = _set_packs(world, ["refunds", "catalog", "catalog"])

    assert outcome == service.Outcome(made.id, True)
    assert _stored(world, "expected_packs") == ["catalog", "refunds"]
    assert _rows(world.url, "SELECT updated_at FROM integration")[0]["updated_at"] == NOW
    record = _ours(world)[-1]
    assert (record["tenant_id"], record["actor"], record["action"], record["target_type"], record["target_id"]) == (
        world.tenant, ACTOR, "integration.set_expected_packs", "integration", made.id
    )
    assert record["changes"] == {"expected_packs": {"from": None, "to": ["catalog", "refunds"]}}


def test_the_same_packs_in_another_order_write_nothing(world):
    _connect(world, SEARCH)
    _set_packs(world, ["catalog", "refunds"])
    before = _everything(world.url)

    assert _set_packs(world, ["refunds", "catalog", "refunds"]).changed is False

    assert _everything(world.url) == before


def test_no_pack_is_written_and_told_apart_from_none_written(world):
    _connect(world, SEARCH)
    assert _stored(world, "expected_packs") is None

    assert _set_packs(world, []).changed is True
    assert _stored(world, "expected_packs") == []
    assert _ours(world)[-1]["changes"] == {"expected_packs": {"from": None, "to": []}}
    assert _status(world).expected_packs == ()
    before = _everything(world.url)

    assert _set_packs(world, []).changed is False
    assert _everything(world.url) == before

    assert _set_packs(world, ["orders"]).changed is True
    assert _ours(world)[-1]["changes"] == {"expected_packs": {"from": [], "to": ["orders"]}}


def test_the_delivery_and_ordering_packs_are_written_in_the_designs_order(world):
    _connect(world, SEARCH)

    assert _set_packs(world, ["ordering", "catalog", "delivery", "ordering"]).changed is True

    assert _stored(world, "expected_packs") == ["catalog", "delivery", "ordering"]
    assert _ours(world)[-1]["changes"] == {
        "expected_packs": {"from": None, "to": ["catalog", "delivery", "ordering"]}
    }
    assert _status(world).expected_packs == ("catalog", "delivery", "ordering")


def test_the_enquiry_quotes_and_service_packs_are_written_and_said_missing(world):
    """DESIGN_CONTACT_FORM.md 12.6 (CHAT-TASK-233): the three packs are known, in the design's order."""
    _connect(world, SEARCH)

    assert _set_packs(world, ["service", "catalog", "enquiry", "quotes", "service"]).changed is True

    assert _stored(world, "expected_packs") == ["catalog", "enquiry", "quotes", "service"]
    status = _status(world)
    assert status.expected_packs == ("catalog", "enquiry", "quotes", "service")
    found = {pack.pack: pack for pack in status.packs}
    for pack in ("enquiry", "quotes", "service"):
        assert (found[pack].expected, found[pack].in_manifest) == (True, False)
        assert found[pack].issues[0] == pack_service.Issue(pack_service.PACK_MISSING, {"pack": pack})


@pytest.mark.parametrize("given", [["catalog", "loyalty"], ["booking"], "catalog"])
def test_a_pack_not_known_is_refused_and_nothing_written(world, given):
    _connect(world, SEARCH)
    before = _everything(world.url)

    with pytest.raises(service.Refused):
        _set_packs(world, given)

    assert _everything(world.url) == before


def test_the_restricted_categories_are_written_once_each_in_order_and_recorded(world):
    made = _connect(world, SEARCH)

    assert _set_restricted(world, ["otc_medicine", "alcohol", "alcohol"]) == service.Outcome(made.id, True)
    assert _stored(world, "allowed_restricted") == ["alcohol", "otc_medicine"]
    record = _ours(world)[-1]
    assert (record["action"], record["changes"]) == (
        "integration.set_allowed_restricted",
        {"allowed_restricted": {"from": None, "to": ["alcohol", "otc_medicine"]}},
    )
    before = _everything(world.url)
    assert _set_restricted(world, ["alcohol", "otc_medicine"]).changed is False
    assert _everything(world.url) == before
    assert _set_restricted(world, []).changed is True
    assert _stored(world, "allowed_restricted") == []


@pytest.mark.parametrize("given", [["tobacco"], ["alcohol", "prescription"], ["weapons"]])
def test_tobacco_prescription_medicine_and_any_other_are_refused_and_nothing_written(world, given):
    _connect(world, SEARCH)
    _set_restricted(world, ["alcohol"])
    before = _everything(world.url)

    with pytest.raises(service.Refused):
        _set_restricted(world, given)

    assert _everything(world.url) == before


def _set_hosts(world, hosts=None, clear=False, kind="shop") -> service.Outcome:
    return _run(world, pack_service.set_link_hosts, slug=SLUG, kind=kind, hosts=hosts, clear=clear)


def _runs(url) -> list[tuple[str, str]]:
    return [(row["pack"], row["result"]) for row in _rows(url, "SELECT pack, result FROM integration_acceptance "
                                                          "ORDER BY pack")]


def _with_runs(world):
    made = _connect(world, SEARCH)
    for pack in ("catalog", "ordering", "delivery"):
        _insert(world.url, "integration_acceptance", acceptance_row(made.id, pack))
    return made


def test_the_link_hosts_are_written_once_each_in_order_and_recorded(world):
    made = _connect(world, SEARCH)

    outcome = _set_hosts(world, ["shop.example.com", "pay.example.com", "shop.example.com"])

    assert outcome == service.Outcome(made.id, True)
    assert _stored(world, "link_hosts") == ["pay.example.com", "shop.example.com"]
    assert _rows(world.url, "SELECT updated_at FROM integration")[0]["updated_at"] == NOW
    record = _ours(world)[-1]
    assert (record["tenant_id"], record["actor"], record["action"], record["target_type"], record["target_id"]) == (
        world.tenant, ACTOR, "integration.set_link_hosts", "integration", made.id
    )
    assert record["changes"] == {"link_hosts": {"from": None, "to": ["pay.example.com", "shop.example.com"]}}
    assert _status(world).link_hosts == ("pay.example.com", "shop.example.com")


def test_the_same_hosts_in_another_order_write_nothing_and_void_nothing(world):
    _with_runs(world)
    _set_hosts(world, ["shop.example.com", "pay.example.com"])
    _insert(world.url, "integration_acceptance", acceptance_row(_status(world).integration_id, "ordering"))
    before = {**_everything(world.url), "runs": _runs(world.url)}

    assert _set_hosts(world, ["pay.example.com", "shop.example.com", "pay.example.com"]).changed is False

    assert {**_everything(world.url), "runs": _runs(world.url)} == before


def test_clearing_is_stored_as_never_registered_and_clearing_again_writes_nothing(world):
    _connect(world, SEARCH)
    before = _everything(world.url)
    # Never registered, cleared: no change.
    assert _set_hosts(world, clear=True).changed is False
    assert _everything(world.url) == before

    _set_hosts(world, ["shop.example.com"])
    assert _set_hosts(world, clear=True).changed is True
    assert _rows(world.url, "SELECT link_hosts IS NULL AS cleared FROM integration")[0]["cleared"] == 1
    assert _ours(world)[-1]["changes"] == {"link_hosts": {"from": ["shop.example.com"], "to": None}}
    assert _status(world).link_hosts is None
    before = _everything(world.url)
    assert _set_hosts(world, clear=True).changed is False
    assert _everything(world.url) == before


def test_a_change_voids_the_ordering_packs_acceptance_alone_in_the_same_write(world):
    _with_runs(world)

    assert _set_hosts(world, ["shop.example.com"]).changed is True

    assert _runs(world.url) == [("catalog", "passed"), ("delivery", "passed")]
    assert _ours(world)[-1]["changes"] == {
        "link_hosts": {"from": None, "to": ["shop.example.com"]}, "acceptance_voided": ["ordering"],
    }
    # Changed again with no ordering run left: nothing more to void, and the others kept.
    assert _set_hosts(world, ["pay.example.com"]).changed is True
    assert "acceptance_voided" not in _ours(world)[-1]["changes"]
    assert _runs(world.url) == [("catalog", "passed"), ("delivery", "passed")]
    # Cleared, a change too.
    _insert(world.url, "integration_acceptance", acceptance_row(_status(world).integration_id, "ordering"))
    assert _set_hosts(world, clear=True).changed is True
    assert _ours(world)[-1]["changes"]["acceptance_voided"] == ["ordering"]
    assert _runs(world.url) == [("catalog", "passed"), ("delivery", "passed")]


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ({"hosts": ["https://shop.example.com"]}, "a web address"),
        ({"hosts": ["shop.example.com:8443"]}, "a port"),
        ({"hosts": ["192.0.2.10"]}, "an IP address"),
        ({"hosts": ["*.example.com"]}, "a wildcard"),
        ({"hosts": ["shop"]}, "no dot"),
        ({"hosts": ["Shop.example.com"]}, "not lowercase"),
        ({"hosts": [f"shop{n}.example.com" for n in range(6)]}, "at most 5"),
        ({}, "give 1 to 5 link hosts"),
        ({"hosts": ["shop.example.com"], "clear": True}, "not both"),
    ],
    ids=["web address", "port", "ip", "wildcard", "no dot", "uppercase", "six", "nothing", "both"],
)
def test_hosts_refused_write_nothing_and_void_nothing(world, arguments, says):
    _with_runs(world)
    _set_hosts(world, ["shop.example.com"])
    _insert(world.url, "integration_acceptance", acceptance_row(_status(world).integration_id, "ordering"))
    before = {**_everything(world.url), "runs": _runs(world.url)}

    with pytest.raises(service.Refused, match=says):
        _run(world, pack_service.set_link_hosts, slug=SLUG, kind="shop", **arguments)

    assert {**_everything(world.url), "runs": _runs(world.url)} == before


def test_hosts_are_registered_on_a_disabled_integration_without_the_ordering_pack(world):
    made = _connect(world, SEARCH)
    assert _rows(world.url, "SELECT status FROM integration")[0]["status"] == "disabled"
    _set_packs(world, ["catalog"])

    assert _set_hosts(world, ["shop.example.com"]) == service.Outcome(made.id, True)
    assert _stored(world, "link_hosts") == ["shop.example.com"]


def test_an_integration_not_there_is_not_found(world):
    _connect(world, SEARCH)

    with pytest.raises(service.NotFound):
        _set_packs(world, ["catalog"], kind="crm")
    with pytest.raises(service.NotFound):
        _set_hosts(world, ["shop.example.com"], kind="crm")
    with pytest.raises(service.NotFound):
        _read(world, pack_service.pack_status, SLUG, "crm")


# --- the status


def test_the_status_says_what_is_missing_what_counts_and_what_is_open(world):
    made = _catalog(world)
    _set_packs(world, ["catalog", "orders"])
    _open(world, BROWSE_NAME, outside_packs=False)

    status = _status(world, lock=True)

    assert (status.integration_id, status.kind, status.manifest_read) == (made.id, "shop", True)
    assert (status.expected_packs, status.allowed_restricted, status.issues) == (("catalog", "orders"), None, ())
    catalog, orders = status.packs
    assert (catalog.pack, catalog.expected, catalog.in_manifest, catalog.ready) == ("catalog", True, True, True)
    assert (catalog.result, catalog.void, catalog.counts, catalog.open, catalog.issues) == (
        "passed", None, True, (BROWSE_NAME,), ()
    )
    assert (orders.pack, orders.expected, orders.in_manifest, orders.result, orders.void) == (
        "orders", True, False, None, packs.NOT_RUN
    )
    assert [issue.code for issue in orders.issues] == [pack_service.PACK_MISSING, packs.NOT_RUN]


def test_a_run_against_another_address_no_longer_counts(world):
    made = _catalog(world)
    _execute(world.url, "UPDATE integration_acceptance SET base_url = 'https://old.example.com' WHERE integration_id = %s",
             (made.id,))

    catalog = _status(world).packs[0]

    assert (catalog.void, catalog.counts) == (packs.ADDRESS_CHANGED, False)


def test_the_packs_never_written_are_flagged(world):
    _connect(world, *CATALOG)

    status = _status(world)

    assert (status.expected_packs, [issue.code for issue in status.issues]) == (None, [pack_service.EXPECTED_UNSET])
    assert [pack.pack for pack in status.packs] == ["catalog"]


def test_a_manifest_that_cannot_be_read_is_said_and_nothing_raised(world):
    made = _connect(world, *CATALOG)
    _set_packs(world, ["catalog"])
    _insert(world.url, "integration_acceptance", acceptance_row(made.id, "orders", result="failed"))
    _execute(world.url, "UPDATE integration SET manifest = %s WHERE id = %s", (json.dumps({"text": "{"}), made.id))

    status = _status(world)

    assert (status.manifest_read, [issue.code for issue in status.issues]) == (False, [pack_service.NO_MANIFEST])
    assert [(pack.pack, pack.expected, pack.result, pack.counts) for pack in status.packs] == [
        ("catalog", True, None, None), ("orders", False, "failed", None),
    ]


def test_a_manifest_with_another_pack_lists_it_too(world):
    made = _connect(world, SEARCH)
    _set_packs(world, ["orders"])
    _store(world, made.id, manifest(*CATALOG))

    status = _status(world)

    assert [pack.pack for pack in status.packs] == ["catalog", "orders"]
    assert status.packs[0].issues[0].code == pack_service.PACK_UNEXPECTED
