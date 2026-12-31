"""Running an acceptance through the contract's client, and reading the test members (CHAT-TASK-206).

DESIGN_CAPABILITY_PACKS.md 13.6, without a database: the plan is made here as
`prepare` would make it, and the business system is the fake shop behind
fake_business_system's `Signed`, the client's stand-in transport, which checks
every signature and touches no network. Reading the plan from the database and
storing the results is test_integrations_acceptance_run_db.py's.
"""
import json
import logging
from datetime import datetime
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import acceptance, acceptance_run, client
from app.integrations import manifest as manifests
from app.tenancy import service
from tests import fake_business_system as fake

SECRET = "example-key-orange-river-paper-window"
PUBLIC_ID = "ig_" + "b" * 24
NOW = datetime(2026, 12, 6, 12, 0, 0)
MEMBERS = {
    "a": {"customer": fake.MEMBER_A, "order": fake.ORDER_A},
    "b": {"customer": fake.MEMBER_B, "order": fake.ORDER_B},
}
# What the shop holds that no output, log or result may carry.
PRIVATE = (SECRET, fake.MEMBER_A, fake.MEMBER_B, fake.ORDER_A, fake.ORDER_B, fake.REFUND_B, "Widget", "SKU-")


@pytest.fixture(autouse=True)
def _fresh_pool():
    client.reset()
    with patch.object(settings, "chatbot_env", "demo"):
        yield
    client.reset()


def _plan(text: bytes | None = None, packs=("catalog", "orders", "refunds")) -> acceptance_run.Plan:
    manifest = manifests.read_manifest(text or fake.shop_manifest_text(), "shop")
    assert isinstance(manifest, manifests.Manifest)
    return acceptance_run.Plan(
        actor="kelvin", slug="acuven", kind="shop", integration_id=7, public_id=PUBLIC_ID,
        tenant_ref="tenant-apple", endpoint=client.Endpoint("https://shop.example.com", PUBLIC_ID, 1, SECRET),
        manifest=manifest, packs=tuple(packs), definitions={}, ran_at=NOW,
    )


def _signed(shop=None, secret=SECRET) -> fake.Signed:
    return fake.Signed(shop or fake.shop(), fake.shop_manifest_text(), PUBLIC_ID, secret)


# --- asking


def test_every_pack_of_a_shop_that_keeps_to_the_contract_passes_through_the_client():
    signed = _signed()

    runs = acceptance_run.ask(_plan(), signed.shop.members(), transport_factory=signed)

    assert [(run.pack, run.result) for run in runs] == [("catalog", "passed"), ("orders", "passed"),
                                                         ("refunds", "passed")]
    assert signed.refused == 0


def test_the_business_system_is_sent_version_1_2_the_acceptance_member_and_no_customers_conversation():
    signed = _signed()

    acceptance_run.ask(_plan(), signed.shop.members(), transport_factory=signed)

    bodies = signed.bodies
    assert bodies and {body["contract_version"] for body in bodies} == {"1.2"}
    conversations = {json.dumps(body["conversation"], sort_keys=True) for body in bodies}
    assert len(conversations) == 1
    conversation = bodies[0]["conversation"]
    assert conversation["id"].startswith("acceptance-") and len(conversation["id"]) > len("acceptance-")
    assert (conversation["channel"], conversation["locale"]) == ("webchat", "en")
    customers = [body["customer"] for body in bodies if body["customer"] is not None]
    assert customers and {customer["verified_via"] for customer in customers} == {"acceptance"}
    assert {customer["subject"] for customer in customers} == {fake.MEMBER_A, fake.MEMBER_B}
    # Asked by no one too, and no member but the two.
    assert any(body["customer"] is None for body in bodies)
    # Only reads are invoked; a refund is only previewed, at the manifest's level, and nothing is sent.
    assert {body["risk"] for body in bodies if "invocation_id" in body} == {"read"}
    assert {body["risk"] for body in bodies if "invocation_id" not in body} == {"write_confirm"}
    assert signed.shop.previews and signed.shop.sent == []


def test_only_the_catalog_asks_as_no_member_at_all():
    signed = _signed()

    runs = acceptance_run.ask(_plan(packs=("catalog",)), None, transport_factory=signed)

    assert [run.result for run in runs] == ["passed"]
    assert all(body["customer"] is None for body in signed.bodies)
    assert signed.shop.previews == [] and signed.shop.sent == []


def test_without_the_test_members_the_orders_and_refunds_are_unverified():
    signed = _signed()

    runs = acceptance_run.ask(_plan(packs=("orders", "refunds")), None, transport_factory=signed)

    assert [run.result for run in runs] == ["unverified", "unverified"]
    assert signed.bodies == []


def test_a_key_the_system_does_not_take_reaches_nothing_and_fails_each_pack():
    signed = _signed(secret="another-key-entirely")

    runs = acceptance_run.ask(_plan(), signed.shop.members(), transport_factory=signed)

    assert [run.result for run in runs] == ["failed", "failed", "failed"]
    first = runs[0].checks[0]
    assert (first.check, first.code, first.params) == ("2", acceptance.UNREACHABLE, {"kind": "signature_refused"})
    assert {check.code for check in runs[0].checks[1:]} == {acceptance.NOT_REACHED}
    # The first call of each pack, and nothing after it.
    assert signed.refused == 3 and signed.bodies == []


def test_a_role_no_ready_pack_takes_is_never_asked():
    signed = _signed()

    runs = acceptance_run.ask(
        _plan(fake.shop_manifest_text(orders_ready=False), packs=("refunds",)), signed.shop.members(),
        transport_factory=signed,
    )

    refunds = runs[0]
    assert [(check.check, check.code) for check in refunds.checks if check.code] == [
        ("7", acceptance.NEEDS_ORDERS), ("8", acceptance.NEEDS_ORDERS)]
    assert {body["input"].get("refund") or body["input"].get("order") for body in signed.bodies} <= {
        acceptance.NO_REFUND, fake.ORDER_A}
    assert signed.shop.sent == []


def test_nothing_logged_or_kept_in_the_results_carries_a_key_a_member_an_order_or_a_name(caplog):
    signed = _signed()

    with caplog.at_level(logging.DEBUG):
        runs = acceptance_run.ask(_plan(), signed.shop.members(), transport_factory=signed)

    kept = caplog.text + json.dumps([run.as_list() for run in runs]) + repr(runs) + repr(_plan())
    for private in PRIVATE:
        assert private not in kept


# --- the test members


def test_the_test_members_are_read_from_one_line():
    members = acceptance_run.read_members(json.dumps(MEMBERS) + "\n")

    assert (members.a_customer, members.a_order, members.b_customer, members.b_order) == (
        fake.MEMBER_A, fake.ORDER_A, fake.MEMBER_B, fake.ORDER_B)
    assert fake.MEMBER_A not in repr(members) and fake.ORDER_A not in repr(members)


@pytest.mark.parametrize("line", ["", "\n", "   \r\n"])
def test_an_empty_line_is_no_test_members(line):
    assert acceptance_run.read_members(line) is None


def _without(who, key=None):
    given = json.loads(json.dumps(MEMBERS))
    if key is None:
        del given[who]
    else:
        del given[who][key]
    return given


@pytest.mark.parametrize(
    "given",
    [
        f"{fake.MEMBER_A} {fake.ORDER_A}",
        json.dumps([MEMBERS]),
        json.dumps(_without("b")),
        json.dumps({**MEMBERS, "c": MEMBERS["a"]}),
        json.dumps(_without("a", "order")),
        json.dumps({**MEMBERS, "a": {**MEMBERS["a"], "note": "x"}}),
        json.dumps({**MEMBERS, "a": {**MEMBERS["a"], "customer": f"{fake.MEMBER_A} two"}}),
        json.dumps({**MEMBERS, "a": {**MEMBERS["a"], "order": 1001}}),
        json.dumps({**MEMBERS, "b": {**MEMBERS["b"], "order": f"{fake.ORDER_B}/x"}}),
        json.dumps({**MEMBERS, "b": {**MEMBERS["b"], "customer": fake.MEMBER_A}}),
        json.dumps({**MEMBERS, "b": {**MEMBERS["b"], "order": fake.ORDER_A}}),
    ],
)
def test_test_members_not_in_that_form_are_refused_without_quoting_them(given):
    with pytest.raises(service.Refused) as refused:
        acceptance_run.read_members(given)

    for private in (fake.MEMBER_A, fake.MEMBER_B, fake.ORDER_A, fake.ORDER_B):
        assert private not in str(refused.value)
