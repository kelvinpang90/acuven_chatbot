"""Running an acceptance through the contract's client, and reading standard input (CHAT-TASK-206, CHAT-TASK-213).

DESIGN_CAPABILITY_PACKS.md 13.6 and DESIGN_MORE_PACKS.md 12.5, without a
database: the plan is made here as `prepare` would make it, and the business
system is the fake shop behind fake_business_system's `Signed`, the client's
stand-in transport, which checks every signature and touches no network, and
serves the shop's cart links as its web site. Reading the plan from the
database and storing the results is test_integrations_acceptance_run_db.py's;
which packs a plan takes is read here from stand-ins for the database.
"""
import copy
import json
import logging
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.config import settings
from app.integrations import acceptance, acceptance_run, capabilities, client, signing
from app.integrations import manifest as manifests
from app.integrations import service as integrations
from app.tenancy import cli, db, service
from tests import fake_business_system as fake
from tests.test_integrations_cli import _cli
from tests.test_integrations_packs import READY, READY_1_4, READY_ALL, as_written, read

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


FIVE = ("catalog", "orders", "refunds", "delivery", "ordering")


def _plan(text: bytes | None = None, packs=("catalog", "orders", "refunds"), link_hosts=None) -> acceptance_run.Plan:
    manifest = manifests.read_manifest(text or fake.shop_manifest_text(), "shop")
    assert isinstance(manifest, manifests.Manifest)
    return acceptance_run.Plan(
        actor="kelvin", slug="acuven", kind="shop", integration_id=7, public_id=PUBLIC_ID,
        tenant_ref="tenant-apple", endpoint=client.Endpoint("https://shop.example.com", PUBLIC_ID, 1, SECRET),
        manifest=manifest, packs=tuple(packs), definitions={}, ran_at=NOW, link_hosts=link_hosts,
    )


def _signed(shop=None, secret=SECRET, text=None) -> fake.Signed:
    return fake.Signed(shop or fake.shop(), text or fake.shop_manifest_text(), PUBLIC_ID, secret)


def _links_plan(packs=FIVE, link_hosts=(fake.HOST,), **manifest) -> acceptance_run.Plan:
    return _plan(fake.links_manifest_text(**manifest), packs=packs, link_hosts=link_hosts)


def _ask_links(plan, signed, members=..., places=...):
    return acceptance_run.ask(
        plan, signed.shop.members() if members is ... else members,
        places=signed.shop.places() if places is ... else places, now=signed.shop.clock,
        transport_factory=signed, link_transport_factory=signed,
    )


# --- asking


def test_every_pack_of_a_shop_that_keeps_to_the_contract_passes_through_the_client():
    signed = _signed()

    runs = acceptance_run.ask(_plan(), signed.shop.members(), transport_factory=signed)

    assert [(run.pack, run.result) for run in runs] == [("catalog", "passed"), ("orders", "passed"),
                                                         ("refunds", "passed")]
    assert signed.refused == 0


def test_the_business_system_is_sent_version_1_4_the_acceptance_member_and_no_customers_conversation():
    signed = _signed()

    acceptance_run.ask(_plan(), signed.shop.members(), transport_factory=signed)

    bodies = signed.bodies
    assert bodies and {body["contract_version"] for body in bodies} == {"1.4"}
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


# --- the delivery and ordering packs (DESIGN_MORE_PACKS.md 12.5)


def test_all_five_packs_of_a_shop_that_keeps_to_the_contract_pass_through_the_client_and_its_web_site():
    signed = _signed(text=fake.links_manifest_text())

    runs = _ask_links(_links_plan(), signed)

    assert [(run.pack, run.result) for run in runs] == [(pack, "passed") for pack in FIVE]
    assert {body["contract_version"] for body in signed.bodies} == {"1.4"}
    # Three links opened on the shop's web site, each once.
    assert len(signed.opened_requests) == 3 and signed.refused == 0


def test_a_link_is_opened_with_nothing_of_the_contract_and_no_cookie():
    signed = _signed(text=fake.links_manifest_text())

    _ask_links(_links_plan(packs=("ordering",)), signed)

    assert signed.opened_requests
    for request in signed.opened_requests:
        assert request.method == "GET" and request.url.host == fake.HOST
        assert request.headers["user-agent"] == "AcuvenSupport-LinkCheck"
        for header in (signing.API_KEY_HEADER, signing.SIGNATURE_HEADER, signing.TIMESTAMP_HEADER,
                       signing.REQUEST_ID_HEADER, "authorization", "cookie"):
            assert header.lower() not in request.headers
        assert SECRET not in json.dumps(dict(request.headers)) and request.content == b""


@pytest.mark.parametrize(("fault", "code"), [(fake.REDIRECTED, acceptance.LINK_NOT_OPENED),
                                             (fake.DEAD_LINK, acceptance.LINK_NOT_OPENED),
                                             (fake.OTHER_HOST, acceptance.LINK_HOST)])
def test_a_link_that_does_not_open_or_goes_elsewhere_fails_check_13(fault, code):
    signed = _signed(fake.shop(fault=fault), text=fake.links_manifest_text())

    (ordering,) = _ask_links(_links_plan(packs=("ordering",)), signed)

    first = ordering.checks[0]
    assert (first.check, first.result, first.code, first.params) == ("13", "failed", code, {"count": 1, "of": 3})
    # Never asked: the host the link went on to, nor one not registered.
    assert {request.url.host for request in signed.opened_requests} <= {fake.HOST}


def test_without_link_hosts_no_link_is_opened_and_check_13_says_the_host():
    signed = _signed(text=fake.links_manifest_text())

    (ordering,) = _ask_links(_links_plan(packs=("ordering",), link_hosts=None), signed)

    assert (ordering.checks[0].code, ordering.checks[0].params) == (acceptance.LINK_HOST, {"count": 3, "of": 3})
    assert signed.opened_requests == []


def test_only_the_delivery_pack_asks_as_no_member_with_the_places_given():
    signed = _signed(text=fake.links_manifest_text())

    (delivery,) = _ask_links(_links_plan(packs=("delivery",)), signed, members=None)

    assert delivery.result == "passed"
    assert [check.result for check in delivery.checks] == ["passed"] * 4
    assert all(body["customer"] is None for body in signed.bodies)
    assert [body["input"] for body in signed.bodies] == [fake.SERVED_PLACE, fake.UNSERVED_PLACE, {}]


def test_nothing_logged_or_kept_carries_a_link_a_place_or_a_product(caplog):
    signed = _signed(text=fake.links_manifest_text())

    with caplog.at_level(logging.DEBUG):
        runs = _ask_links(_links_plan(), signed)

    kept = caplog.text + json.dumps([run.as_list() for run in runs]) + repr(runs) + repr(_links_plan())
    for private in (*PRIVATE, "/cart", "c_0000", fake.HOST, "87000", "MY-07"):
        assert private not in kept


def test_without_a_clock_the_links_expiry_is_judged_by_utc_now():
    # The fake shop's links last 7 days from its own clock, set years before the real now.
    signed = _signed(fake.shop(time=datetime(2020, 1, 1, tzinfo=timezone.utc)), text=fake.links_manifest_text())

    (ordering,) = acceptance_run.ask(_links_plan(packs=("ordering",)), None, transport_factory=signed,
                                     link_transport_factory=signed)

    assert ordering.checks[0].code == acceptance.LINK_EXPIRY


# --- which packs a plan takes


class _Found:
    def __init__(self, row):
        self.row = row

    def first(self):
        return self.row


class _Connection:
    """Answers the tenant's and the integration's reads with one row; anything else is a mistake here."""

    def __init__(self, hosts=None):
        self.reads = 0
        self.hosts = hosts

    def execute(self, statement):
        self.reads += 1
        assert self.reads <= 2, "only the tenant and the integration are read"
        return _Found(SimpleNamespace(id=7, public_id=PUBLIC_ID, tenant_ref="tenant-apple", link_hosts=self.hosts))


class _Engine:
    def __init__(self, hosts=None):
        self.connection = _Connection(hosts)

    @contextmanager
    def begin(self):
        yield self.connection

    def dispose(self):
        pass


@pytest.fixture
def stored_manifest(monkeypatch):
    """The integration's key and manifest as `prepare` reads them; set `data` to the manifest's text as JSON."""
    held = SimpleNamespace(data=READY_ALL)
    endpoint = client.Endpoint("https://shop.example.com", PUBLIC_ID, 1, SECRET)
    monkeypatch.setattr(integrations, "outbound_key", lambda connection, integration_id: SimpleNamespace(
        endpoint=endpoint))
    monkeypatch.setattr(capabilities, "_listed", lambda row: (read(held.data), as_written(held.data)))
    return held


def _prepare(packs=None, engine=None, preview_tested=None) -> acceptance_run.Plan:
    return acceptance_run.prepare(engine or _Engine(), actor="kelvin", slug="acuven", kind="shop", packs=packs,
                                  preview_tested=preview_tested)


def test_every_ready_pack_is_run_the_delivery_and_ordering_packs_too(stored_manifest):
    plan = _prepare()

    assert plan.packs == FIVE
    assert set(plan.definitions) == set(FIVE)
    assert (plan.needs_members, plan.needs_places, plan.needs_input) == (True, True, True)


@pytest.mark.parametrize("named", [["delivery"], ["ordering"], ["catalog", "ordering"], ["delivery", "ordering"]])
def test_a_run_may_name_the_delivery_and_ordering_packs(stored_manifest, named):
    plan = _prepare(named)

    assert list(plan.packs) == [pack for pack in FIVE if pack in named]
    assert plan.needs_members is False
    assert plan.needs_input is ("delivery" in named)


def test_the_plan_keeps_the_link_hosts_of_the_start_and_does_not_show_them(stored_manifest):
    plan = _prepare(engine=_Engine([fake.HOST, "pay.example.com"]))

    assert plan.link_hosts == (fake.HOST, "pay.example.com")
    assert fake.HOST not in repr(plan)
    assert _prepare().link_hosts is None and _prepare(engine=_Engine([])).link_hosts is None


def test_a_pack_named_not_ready_is_refused(stored_manifest):
    stored_manifest.data = READY

    with pytest.raises(service.Refused) as refused:
        _prepare(["ordering"])

    assert "has no ready ordering pack" in str(refused.value) and "nothing was sent" in str(refused.value)


CONTACT_PACKS = ("enquiry", "quotes", "service")
EIGHT = (*FIVE, *CONTACT_PACKS)


def test_the_contact_packs_are_run_as_any_other(stored_manifest):
    """DESIGN_CONTACT_FORM.md 12.11 (CHAT-TASK-240): nothing is left out any more."""
    stored_manifest.data = READY_1_4

    plan = _prepare()

    assert plan.packs == EIGHT and set(plan.definitions) == set(EIGHT)
    assert plan.preview_tested == ()
    assert not hasattr(acceptance_run, "NOT_CHECKED_YET") and not hasattr(plan, "skipped")
    assert acceptance_run.CONTACT_PACKS == CONTACT_PACKS


@pytest.mark.parametrize("named", [["enquiry"], ["quotes"], ["service"], ["catalog", "service"]])
def test_a_contact_pack_may_be_named(stored_manifest, named):
    stored_manifest.data = READY_1_4

    plan = _prepare(named)

    assert list(plan.packs) == [pack for pack in EIGHT if pack in named]
    assert plan.needs_input is False


def test_the_previews_said_tested_are_kept_in_the_packs_order(stored_manifest):
    stored_manifest.data = READY_1_4

    plan = _prepare(preview_tested=["service", "enquiry", "service"])

    assert plan.preview_tested == ("enquiry", "service")


@pytest.mark.parametrize(("named", "tested", "stray"), [
    (["enquiry"], ["quotes"], "quotes"),
    (None, ["catalog"], "catalog"),
    (["catalog", "quotes"], ["catalog", "quotes"], "catalog"),
])
def test_previews_said_tested_of_a_pack_this_run_does_not_check_are_refused(stored_manifest, named, tested, stray):
    stored_manifest.data = READY_1_4

    with pytest.raises(service.Refused) as refused:
        _prepare(named, preview_tested=tested)

    said = str(refused.value)
    assert f"this run checks: {stray};" in said and "nothing was sent" in said


def test_previews_said_tested_of_a_contact_pack_not_ready_are_refused(stored_manifest):
    # READY_ALL has none of the contact packs.
    with pytest.raises(service.Refused) as refused:
        _prepare(preview_tested=["enquiry"])

    assert "this run checks: enquiry;" in str(refused.value)
    with pytest.raises(service.Refused, match="not a pack known"):
        _prepare(preview_tested=["booking"])


def test_a_contact_pack_named_and_not_ready_is_refused(stored_manifest):
    with pytest.raises(service.Refused) as refused:
        _prepare(["enquiry"])

    assert "has no ready enquiry pack" in str(refused.value)


def test_only_the_contact_packs_ready_are_run(stored_manifest):
    data = copy.deepcopy(READY_1_4)
    data["capabilities"] = [written for written in data["capabilities"] if written.get("role") in (
        "enquiry.submit", "quotes.request", "service.report")]
    data["identity"] = {"webchat_token": True}
    stored_manifest.data = data

    plan = _prepare()

    assert plan.packs == CONTACT_PACKS
    assert (plan.needs_members, plan.needs_places, plan.needs_input) == (False, False, False)


@pytest.fixture
def cli_engine(monkeypatch, stored_manifest):
    """`accept` as the operator runs it, reaching the database only through `_Engine`."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", "mysql://ops:demo-password@db:3306/acuven_chatbot")
    stored_manifest.data = READY_1_4
    made = _Engine()
    with patch.object(db, "engine_from_url", return_value=made), patch.object(cli, "_check_instance"):
        yield made


ACCEPT = (cli.INTEGRATION, "accept", "--actor", "kelvin", "--slug", "acuven", "--kind", "shop")


@pytest.mark.parametrize("pack", CONTACT_PACKS)
def test_the_command_naming_a_contact_pack_runs_it_with_the_previews_said_tested(monkeypatch, cli_engine, pack):
    runs = (acceptance.PackRun(pack, "passed", ()),)
    stored = (SimpleNamespace(pack=pack, stored=True, why=None),)
    with patch.object(acceptance_run, "ask", return_value=runs) as ask, \
            patch.object(acceptance_run, "store", return_value=stored):
        code, out, err = _cli(monkeypatch, *ACCEPT, "--pack", pack, "--preview-tested", pack)

    assert (code, err) == (cli.OK, "")
    assert out.splitlines()[0].endswith(f": {pack}")
    assert f"{pack}: passed; stored; recorded in config_change" in out.splitlines()
    assert (ask.call_args.args[0].packs, ask.call_args.args[0].preview_tested) == ((pack,), (pack,))


def test_the_command_runs_every_ready_pack_and_skips_none(monkeypatch, cli_engine):
    runs = tuple(acceptance.PackRun(pack, "passed", ()) for pack in EIGHT)
    stored = tuple(SimpleNamespace(pack=pack, stored=True, why=None) for pack in EIGHT)
    with patch.object(acceptance_run, "ask", return_value=runs) as ask, \
            patch.object(acceptance_run, "store", return_value=stored):
        code, out, err = _cli(monkeypatch, *ACCEPT)

    assert (code, err) == (cli.OK, "")
    assert out.splitlines()[0].endswith(": catalog, orders, refunds, delivery, ordering, enquiry, quotes, service")
    assert "skipped" not in out
    assert ask.call_args.args[0].packs == EIGHT


def test_the_command_with_previews_said_tested_for_a_pack_not_run_sends_nothing_and_exits_1(monkeypatch,
                                                                                           cli_engine):
    with patch.object(acceptance_run, "ask") as ask, patch.object(acceptance_run, "store") as store:
        code, out, err = _cli(monkeypatch, *ACCEPT, "--pack", "enquiry", "--preview-tested", "quotes")

    assert code == cli.FAILED
    assert "this run checks: quotes;" in err and "nothing was sent" in err
    assert (ask.called, store.called) == (False, False)


def test_the_commands_help_names_the_new_packs(monkeypatch):
    for name in ("accept", "set-packs"):
        code, out, err = _cli(monkeypatch, cli.INTEGRATION, name, "--help")
        said = " ".join(out.split())
        assert code == cli.OK
        assert "catalog, orders, refunds, delivery, ordering" in said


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


# --- the places (DESIGN_MORE_PACKS.md 12.5)

SERVED = {"state": "MY-07", "postcode": "10050"}
UNSERVED = {"postcode": "98765"}
ABROAD = {"country": "SG"}


def _line(**given) -> str:
    return json.dumps(given) + "\n"


def test_the_places_are_read_with_the_members_or_without_them():
    both = acceptance_run.read_input(_line(**MEMBERS, delivery={"served": SERVED, "unserved": UNSERVED}))
    alone = acceptance_run.read_input(_line(delivery={"served": SERVED, "unserved": ABROAD}))

    assert both.members == fake.shop().members()
    assert (both.places.served, both.places.unserved, both.places.everywhere) == (SERVED, UNSERVED, False)
    assert alone.members is None
    assert (alone.places.served, alone.places.unserved) == (SERVED, ABROAD)
    assert "98765" not in repr(both) and "MY-07" not in repr(both.places)


@pytest.mark.parametrize(
    ("given", "served", "unserved", "everywhere"),
    [
        # unserved null is "delivered everywhere"; left out, not given.
        ({"served": SERVED, "unserved": None}, SERVED, None, True),
        ({"served": SERVED}, SERVED, None, False),
        ({"unserved": UNSERVED}, None, UNSERVED, False),
        ({"unserved": None}, None, None, True),
        ({}, None, None, False),
        ({"served": {"country": "MY", "postcode": "x"}}, {"country": "MY", "postcode": "x"}, None, False),
    ],
)
def test_left_out_null_and_given_are_told_apart(given, served, unserved, everywhere):
    places = acceptance_run.read_input(_line(delivery=given)).places

    assert (places.served, places.unserved, places.everywhere) == (served, unserved, everywhere)


@pytest.mark.parametrize("line", ["", "\n", _line(), _line(delivery=None), json.dumps(MEMBERS)])
def test_no_delivery_or_delivery_null_is_no_places(line):
    assert acceptance_run.read_input(line).places is None


@pytest.mark.parametrize(
    "given",
    [
        {"delivery": {"served": SERVED}, "pickup": True},
        {"delivery": {"served": SERVED, "unserved": UNSERVED, "everywhere": False}},
        {"delivery": [SERVED]},
        {"delivery": "98765"},
        {"delivery": {"served": None}},
        {"delivery": {"served": {**SERVED, "city": "98765"}}},
        {"delivery": {"served": {"postcode": 98765}}},
        {"delivery": {"served": {"postcode": ""}}},
        {"delivery": {"served": {"state": "MY-17"}}},
        {"delivery": {"served": {"state": "Penang"}}},
        {"delivery": {"served": {"state": "my-07"}}},
        {"delivery": {"unserved": {"country": "sg"}}},
        {"delivery": {"unserved": {"country": "SGP"}}},
        {"delivery": {"unserved": {}}},
        {"delivery": {"unserved": {"country": "MY"}}},
        {"delivery": {"unserved": "98765"}},
        {"a": MEMBERS["a"], "delivery": {"served": SERVED}},
    ],
)
def test_places_not_in_their_form_or_a_field_more_are_refused_without_quoting_them(given):
    with pytest.raises(service.Refused) as refused:
        acceptance_run.read_input(json.dumps(given))

    said = str(refused.value)
    assert "one line of JSON" in said
    for private in ("98765", "Penang", "MY-17", fake.MEMBER_A):
        assert private not in said


def test_the_places_are_for_a_run_with_the_delivery_pack_only():
    given = acceptance_run.read_input(_line(delivery={"served": SERVED, "unserved": ABROAD}))

    assert acceptance_run.places_for(_links_plan(packs=("delivery",)), given) is given.places
    # Not looked at without the delivery pack, a country the manifest does not take included.
    assert acceptance_run.places_for(_links_plan(packs=("catalog", "ordering"), country=False), given) is None
    assert acceptance_run.places_for(_links_plan(packs=("delivery",)), acceptance_run.Given()) is None


def test_a_country_the_manifests_delivery_quote_does_not_take_is_refused():
    given = acceptance_run.read_input(_line(delivery={"served": SERVED, "unserved": ABROAD}))
    without = acceptance_run.read_input(_line(delivery={"served": SERVED, "unserved": UNSERVED}))
    plan = _links_plan(packs=("delivery",), country=False)

    with pytest.raises(service.Refused) as refused:
        acceptance_run.places_for(plan, given)

    assert "takes no country" in str(refused.value) and "nothing was sent" in str(refused.value)
    assert "SG" not in str(refused.value)
    assert acceptance_run.places_for(plan, without) is without.places


# --- the enquiry, quotes and service packs through the client (DESIGN_CONTACT_FORM.md 12.11)

# What a request body may hold: 4.0's fields, and 12.9's two flags of a preview.
BODY_FIELDS = {"contract_version", "tenant_ref", "source", "conversation", "customer", "risk", "input",
               "contact_given", "address_given"}


def _contact_plan(packs=None, tested=None, **manifest) -> acceptance_run.Plan:
    packs = CONTACT_PACKS if packs is None else packs
    plan = _plan(fake.contact_manifest_text(**manifest), packs=packs)
    return replace(plan, preview_tested=tuple(packs if tested is None else tested))


def test_the_contact_packs_of_a_system_that_keeps_to_12_9_pass_through_the_client():
    signed = _signed(text=fake.contact_manifest_text())

    runs = acceptance_run.ask(_contact_plan(), None, transport_factory=signed)

    assert [(run.pack, run.result) for run in runs] == [(pack, "passed") for pack in CONTACT_PACKS]
    assert [[check.check for check in run.checks] for run in runs] == [list(acceptance.CONTACT_CHECKS)] * 3
    assert signed.refused == 0


def test_a_contact_role_is_only_previewed_by_no_one_saying_only_what_was_filled_in():
    signed = _signed(text=fake.contact_manifest_text())

    acceptance_run.ask(_contact_plan(), None, transport_factory=signed)

    bodies = signed.bodies
    assert bodies and {body["contract_version"] for body in bodies} == {"1.4"}
    for body in bodies:
        # A preview, never an invoke; by no one; and no contact details, nor anything but the two flags.
        assert set(body) <= BODY_FIELDS and "invocation_id" not in body
        assert (body["risk"], body["customer"]) == ("write_low", None)
        assert set(body["input"]) == {"topic", "details"}
        assert all(body.get(flag, True) is True for flag in ("contact_given", "address_given"))
    flags = [(body.get("contact_given", False), body.get("address_given", False)) for body in bodies]
    assert flags == [
        # enquiry, no address: check 16, then 17.
        (True, False), (False, False),
        # quotes, an address if they like: without and with one, then none given.
        (True, False), (True, True), (False, False),
        # service, an address required: with one, then none given, then no address.
        (True, True), (False, False), (True, False),
    ]
    assert signed.shop.sent == [] and signed.shop.previews == [] and signed.shop.calls == []


def test_the_input_sent_is_fixed_english_cut_to_the_manifests_most():
    signed = _signed(text=fake.contact_manifest_text(topic_chars=12))

    acceptance_run.ask(_contact_plan(topic_chars=12), None, transport_factory=signed)

    (_, topic_text), (_, details_text) = acceptance.CONTACT_INPUT
    assert {body["input"]["topic"] for body in signed.bodies} == {topic_text[:12]}
    assert {body["input"]["details"] for body in signed.bodies} == {details_text}
    assert "test" in details_text and len(details_text) <= 1000


@pytest.mark.parametrize(("fault", "number", "code", "params"), [
    (fake.CONTACT_REFUSED, "16", acceptance.ERROR_ANSWER, {"error": "NOT_ALLOWED"}),
    (fake.CONTACT_CONFLICT, "16", acceptance.ERROR_ANSWER, {"error": "CONFLICT"}),
    (fake.CONTACT_IGNORED, "17", acceptance.WRONG_ERROR, {"expected": "INVALID_INPUT", "found": "ready"}),
    (fake.CONTACT_NOT_FOUND, "17", acceptance.WRONG_ERROR, {"expected": "INVALID_INPUT", "found": "NOT_FOUND"}),
])
def test_a_contact_role_answered_wrong_through_the_client_fails_that_check_only(fault, number, code, params):
    signed = _signed(fake.shop(fault=fault), text=fake.contact_manifest_text())

    (enquiry,) = acceptance_run.ask(_contact_plan(("enquiry",)), None, transport_factory=signed)

    assert enquiry.result == "failed"
    assert [(check.check, check.result, check.code, check.params) for check in enquiry.checks
            if check.result != "passed"] == [(number, "failed", code, params)]
    assert signed.shop.sent == []


def test_a_contact_pack_not_said_tested_is_unverified_and_asked_all_the_same():
    signed = _signed(text=fake.contact_manifest_text())

    runs = acceptance_run.ask(_contact_plan(tested=("quotes",)), None, transport_factory=signed)

    assert [(run.pack, run.result) for run in runs] == [
        ("enquiry", "unverified"), ("quotes", "passed"), ("service", "unverified")]
    for run in (runs[0], runs[2]):
        assert [(check.check, check.result, check.code) for check in run.checks if check.result != "passed"] == [
            ("18", "unverified", acceptance.PREVIEW_UNTESTED)]
    assert len(signed.bodies) == 8
