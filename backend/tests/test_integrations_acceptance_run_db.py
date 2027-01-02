"""Running an acceptance and storing its results, against a database (CHAT-TASK-206, CHAT-TASK-213).

DESIGN_CAPABILITY_PACKS.md 13.3, 13.5 and 13.6; DESIGN_MORE_PACKS.md 12.5 for
the delivery and ordering packs, whose links the same `Signed` serves as the
shop's web site. Every test here is marked
`integration` and starts, as test_integrations_pack_service_db.py's do, from a
database migrated to head as the demo instance with a tenant, its bot and its
web chat channel written straight in; the clock is held at `NOW`. The business
system is the fake shop behind fake_business_system's `Signed`, the client's
stand-in transport, which takes only requests signed with the integration's
current outbound key and touches no network; its manifest is fetched from it
as any other. The whole way is run through the operator commands, in-process;
the rest calls app.integrations.acceptance_run's steps.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import io
import json
import logging
import sys
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import event

from app.config import settings
from app.integrations import acceptance_run, client, link_check, pack_service, packs, signing
from app.integrations import service as integrations
from app.tenancy import cli, service
from tests import fake_business_system as fake
from tests.test_integrations_capabilities_db import SEARCH, _code, _lists, _names, _open, _run, _views, manifest
from tests.test_integrations_cli import Terminal
from tests.test_integrations_cli_db import _line
from tests.test_integrations_service_db import (
    ACTOR,
    NOW,
    SLUG,
    _enable,
    _execute,
    _records,
    _rows,
    _world,
    keys,
)
from tests.test_migrations import raw

pytestmark = pytest.mark.integration

SHOP_URL = "https://shop.example.com"
NAMED = ("--slug", SLUG, "--kind", "shop")
MEMBERS = json.dumps({
    "a": {"customer": fake.MEMBER_A, "order": fake.ORDER_A},
    "b": {"customer": fake.MEMBER_B, "order": fake.ORDER_B},
}) + "\n"
ACCEPT = (cli.INTEGRATION, "accept", "--actor", ACTOR, *NAMED)
PACKS = ("catalog", "orders", "refunds")
LATER = "2026-12-06 12:30:00.000"
BROWSE, SEARCH_NAME = "shop_browse", "shop_search"
FIVE = ("catalog", "orders", "refunds", "delivery", "ordering")
QUOTE_NAME, CART_NAME = "shop_delivery", "shop_cart"
PLACES = {"served": fake.SERVED_PLACE, "unserved": fake.UNSERVED_PLACE}


@pytest.fixture(autouse=True)
def held_clock():
    with patch.object(integrations, "_now", return_value=NOW), keys(), \
            patch.object(settings, "chatbot_env", "demo"):
        client.reset()
        yield
    client.reset()


@pytest.fixture
def world(mysql_url, monkeypatch):
    made = _world(mysql_url, monkeypatch, "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    yield made
    made.engine.dispose()


def _cli(monkeypatch, *argv, stdin=""):
    """`main` run in-process, standard output a terminal: its exit code, standard output and standard error."""
    out, err = Terminal(), io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def _connected(world, shop=None, text=None, *, key=True) -> tuple[integrations.Created, fake.Signed]:
    """An integration, disabled, its outbound key current, the shop's manifest fetched and its packs written."""
    made = _run(world, integrations.create_integration, slug=SLUG, kind="shop", name="Example shop",
                base_url=SHOP_URL, tenant_ref="tenant-apple")
    signed = fake.Signed(shop or fake.shop(), text or fake.shop_manifest_text())
    if key:
        generated = _run(world, integrations.generate_key, slug=SLUG, kind="shop", direction="outbound")
        signed.public_id, signed.secret = generated.public_id, generated.secret
        assert integrations.fetch_manifest(world.engine, made.id, transport_factory=signed).ok
    _run(world, pack_service.set_expected_packs, slug=SLUG, kind="shop", packs=list(PACKS))
    return made, signed


def _linked(world, shop=None) -> tuple[integrations.Created, fake.Signed]:
    """`_connected` with the five packs' manifest, and the shop's host registered for its links."""
    made, signed = _connected(world, shop, fake.links_manifest_text())
    _run(world, pack_service.set_link_hosts, slug=SLUG, kind="shop", hosts=[fake.HOST])
    return made, signed


def _accept(world, signed, members=..., named=None, places=None):
    plan = acceptance_run.prepare(world.engine, actor=ACTOR, slug=SLUG, kind="shop", packs=named)
    given = signed.shop.members() if members is ... else members
    runs = acceptance_run.ask(plan, given, places=places, now=signed.shop.clock, transport_factory=signed,
                              link_transport_factory=signed)
    return plan, runs, acceptance_run.store(world.engine, plan, runs)


def _runs(world) -> dict[str, dict]:
    return {row["pack"]: row for row in _rows(world.url, "SELECT * FROM integration_acceptance ORDER BY id")}


def _stored_records(world) -> list[dict]:
    return [record for record in _records(world.url) if record["action"] == "integration.store_acceptance"]


def _status(world) -> dict[str, pack_service.PackStatus]:
    with world.engine.begin() as connection:
        return {pack.pack: pack for pack in pack_service.pack_status(connection, SLUG, "shop").packs}


# --- the whole way, through the commands


def test_the_whole_way_from_connecting_to_opening_a_capability_with_a_role(world, monkeypatch, caplog):
    signed = fake.Signed(fake.shop(), fake.shop_manifest_text())
    monkeypatch.setattr(client, "_default_transport", signed)

    def run(*argv, stdin=""):
        code, out, err = _cli(monkeypatch, *argv, stdin=stdin)
        assert "Traceback" not in out + err
        return code, out, err

    assert run(cli.INTEGRATION, "create", "--actor", ACTOR, *NAMED, "--name", "Example shop", "--base-url",
               SHOP_URL, "--tenant-ref", "tenant-apple")[0] == cli.OK
    code, out, err = run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound")
    assert code == cli.OK, err
    signed.public_id, signed.secret = _line(out, "public id"), _line(out, "key")
    assert run(cli.INTEGRATION, "check", *NAMED)[0] == cli.OK
    assert run(cli.INTEGRATION, "set-packs", "--actor", ACTOR, *NAMED, *(f"--pack={pack}" for pack in PACKS))[0] \
        == cli.OK
    opening = (cli.CAPABILITY, "open", "--actor", ACTOR, *NAMED, "--name", BROWSE, "--review-code",
               _code(world, BROWSE))

    # Before the acceptance: refused.
    code, out, err = run(*opening)
    assert code == cli.FAILED and f"({packs.NOT_RUN})" in err

    with caplog.at_level(logging.DEBUG):
        accepted, said, said_err = run(*ACCEPT, stdin=MEMBERS)
    assert accepted == cli.OK, said + said_err
    for pack in PACKS:
        assert f"{pack}: passed; stored; recorded in config_change" in said.splitlines()

    code, out, err = run(cli.INTEGRATION, "packs", *NAMED)
    assert code == cli.OK and out.count("counts: yes") == 3

    code, out, err = run(*opening)
    assert code == cli.OK, err
    assert _views(world)[BROWSE].enabled

    # What the business system was sent.
    assert {body["contract_version"] for body in signed.bodies} == {"1.4"}
    assert {body["customer"]["verified_via"] for body in signed.bodies if body["customer"]} == {"acceptance"}
    assert {body["conversation"]["id"][:len("acceptance-")] for body in signed.bodies} == {"acceptance-"}
    assert signed.shop.sent == [] and signed.refused == 0

    # Neither the command's output, the log nor the records carry the key, a member, an order or a name.
    kept = said + said_err + caplog.text + json.dumps(_records(world.url), default=str) + json.dumps(
        list(_runs(world).values()), default=str)
    for private in (signed.secret, fake.MEMBER_A, fake.MEMBER_B, fake.ORDER_A, fake.ORDER_B, fake.REFUND_B,
                    "Widget", "SKU-"):
        assert private not in kept


def test_the_whole_way_with_the_delivery_and_ordering_packs_to_opening_both(world, monkeypatch, caplog):
    # Its links last from the real time now, which the command judges them by.
    signed = fake.Signed(fake.shop(time=datetime.now(timezone.utc)), fake.links_manifest_text())
    monkeypatch.setattr(client, "_default_transport", signed)
    monkeypatch.setattr(link_check, "_default_transport", signed)

    def run(*argv, stdin=""):
        code, out, err = _cli(monkeypatch, *argv, stdin=stdin)
        assert "Traceback" not in out + err
        return code, out, err

    assert run(cli.INTEGRATION, "create", "--actor", ACTOR, *NAMED, "--name", "Example shop", "--base-url",
               SHOP_URL, "--tenant-ref", "tenant-apple")[0] == cli.OK
    code, out, err = run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound")
    assert code == cli.OK, err
    signed.public_id, signed.secret = _line(out, "public id"), _line(out, "key")
    assert run(cli.INTEGRATION, "check", *NAMED)[0] == cli.OK
    assert run(cli.INTEGRATION, "set-packs", "--actor", ACTOR, *NAMED, *(f"--pack={pack}" for pack in FIVE))[0] \
        == cli.OK
    code, out, err = run(cli.INTEGRATION, "set-link-hosts", "--actor", ACTOR, *NAMED, "--host", fake.HOST)
    assert code == cli.OK, err

    def opening(name):
        return (cli.CAPABILITY, "open", "--actor", ACTOR, *NAMED, "--name", name, "--review-code", _code(world, name))

    # Before the acceptance: refused, both.
    for name in (QUOTE_NAME, CART_NAME):
        code, out, err = run(*opening(name))
        assert code == cli.FAILED, out
    assert not any(view.enabled for view in _views(world).values())

    stdin = json.dumps({**json.loads(MEMBERS), "delivery": PLACES}) + "\n"
    with caplog.at_level(logging.DEBUG):
        accepted, said, said_err = run(*ACCEPT, stdin=stdin)
    assert accepted == cli.OK, said + said_err
    for pack in FIVE:
        assert f"{pack}: passed; stored; recorded in config_change" in said.splitlines()
    assert "skipped" not in said

    code, out, err = run(cli.INTEGRATION, "packs", *NAMED)
    assert code == cli.OK and out.count("counts: yes") == 5

    for name in (QUOTE_NAME, CART_NAME):
        code, out, err = run(*opening(name))
        assert code == cli.OK, err
        assert _views(world)[name].enabled

    # What the business system was sent, and what its web site was asked: three links, nothing of the contract.
    assert {body["contract_version"] for body in signed.bodies} == {"1.4"}
    assert signed.shop.sent == [] and signed.refused == 0
    assert len(signed.opened_requests) == 3
    for request in signed.opened_requests:
        assert request.headers["user-agent"] == "AcuvenSupport-LinkCheck"
        assert signing.SIGNATURE_HEADER.lower() not in request.headers and "cookie" not in request.headers

    # Neither the output, the log, the records nor the runs carry a link, a place, a member or the key.
    kept = said + said_err + caplog.text + json.dumps(_records(world.url), default=str) + json.dumps(
        list(_runs(world).values()), default=str)
    for private in (signed.secret, fake.MEMBER_A, fake.ORDER_A, "Widget", "SKU-", "/cart", "c_0000",
                    fake.UNSERVED_PLACE["postcode"], fake.SERVED_PLACE["state"]):
        assert private not in kept


CONTACT = ("enquiry", "quotes", "service")
EIGHT = (*FIVE, *CONTACT)
CONTACT_NAMES = tuple(fake.CONTACT_NAMES.values())


def _flagged(flag, packs_given):
    return [argument for pack in packs_given for argument in (flag, pack)]


def test_the_whole_way_with_the_contact_packs_opening_each_only_once_its_previews_are_said_tested(
        world, monkeypatch, caplog):
    """DESIGN_CONTACT_FORM.md 12.11 (CHAT-TASK-240): checks 16 to 18, and check 18 said by the operator."""
    signed = fake.Signed(fake.shop(), fake.contact_manifest_text())
    monkeypatch.setattr(client, "_default_transport", signed)

    def run(*argv, stdin=""):
        code, out, err = _cli(monkeypatch, *argv, stdin=stdin)
        assert "Traceback" not in out + err
        return code, out, err

    assert run(cli.INTEGRATION, "create", "--actor", ACTOR, *NAMED, "--name", "Example shop", "--base-url",
               SHOP_URL, "--tenant-ref", "tenant-apple")[0] == cli.OK
    code, out, err = run(cli.INTEGRATION, "generate-key", "--actor", ACTOR, *NAMED, "--direction", "outbound")
    assert code == cli.OK, err
    signed.public_id, signed.secret = _line(out, "public id"), _line(out, "key")
    assert run(cli.INTEGRATION, "check", *NAMED)[0] == cli.OK
    assert run(cli.INTEGRATION, "set-packs", "--actor", ACTOR, *NAMED, *_flagged("--pack", EIGHT))[0] == cli.OK

    def opening(name):
        return (cli.CAPABILITY, "open", "--actor", ACTOR, *NAMED, "--name", name, "--review-code", _code(world, name))

    # Before the acceptance: refused, each.
    for name in CONTACT_NAMES:
        code, out, err = run(*opening(name))
        assert code == cli.FAILED and f"({packs.NOT_RUN})" in err, err

    # Run without saying the previews tested: each stored, unverified by check 18 alone, and still not opened.
    with caplog.at_level(logging.DEBUG):
        code, said, said_err = run(*ACCEPT, *_flagged("--pack", CONTACT))
    assert code == cli.FAILED, said + said_err
    for pack in CONTACT:
        assert f"{pack}: unverified; stored; recorded in config_change" in said.splitlines()
    assert said.count("    check 18: unverified") == 3 and said.count("! preview_untested") == 3
    for name in CONTACT_NAMES:
        code, out, err = run(*opening(name))
        assert code == cli.FAILED and f"({packs.ACCEPTANCE_UNVERIFIED})" in err, err
    assert not any(view.enabled for view in _views(world).values())

    # Said tested: each passes, counts, and opens.
    code, said, said_err = run(*ACCEPT, *_flagged("--pack", CONTACT), *_flagged("--preview-tested", CONTACT))
    assert code == cli.OK, said + said_err
    for pack in CONTACT:
        assert f"{pack}: passed; stored; recorded in config_change" in said.splitlines()
    assert {_runs(world)[pack]["result"] for pack in CONTACT} == {"passed"}
    code, out, err = run(cli.INTEGRATION, "packs", *NAMED)
    assert code == cli.OK and out.count("counts: yes") == 3
    for name in CONTACT_NAMES:
        code, out, err = run(*opening(name))
        assert code == cli.OK, err
        assert _views(world)[name].enabled
    assert [row["opened_address"] for row in _rows(
        world.url, "SELECT opened_address FROM integration_capability ORDER BY name")] == [
        fake.ADDRESSES[role] for role in sorted(fake.CONTACT_ROLES, key=lambda role: fake.CONTACT_NAMES[role])]

    # Only ever previewed, by no one, with no contact details; nothing read, nothing sent.
    bodies = signed.bodies
    assert len(bodies) == 16 and {body["contract_version"] for body in bodies} == {"1.4"}
    for body in bodies:
        assert "invocation_id" not in body and body["customer"] is None and body["risk"] == "write_low"
        assert set(body) - {"contact_given", "address_given"} == {
            "contract_version", "tenant_ref", "source", "conversation", "customer", "risk", "input"}
        assert set(body["input"]) == {"topic", "details"}
    assert signed.shop.sent == [] and signed.shop.calls == [] and signed.shop.previews == []
    assert signed.refused == 0

    # Neither the output, the log, the records nor the runs carry the key or what the business system wrote.
    kept = said + said_err + caplog.text + json.dumps(_records(world.url), default=str) + json.dumps(
        list(_runs(world).values()), default=str)
    for private in (signed.secret, "passed on to the shop"):
        assert private not in kept


def test_previews_said_tested_for_a_pack_not_run_send_nothing_and_exit_1(world, monkeypatch):
    _made, signed = _connected(world, text=fake.contact_manifest_text())
    asked = _counting(signed)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, "--pack", "enquiry", "--preview-tested", "quotes")

    assert code == cli.FAILED and "this run checks: quotes;" in err and "nothing was sent" in err
    assert asked == [] and _runs(world) == {}


def test_only_the_delivery_pack_needs_no_test_members(world, monkeypatch):
    _made, signed = _linked(world)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, "--pack", "delivery", stdin=json.dumps({"delivery": PLACES}) + "\n")

    assert code == cli.OK, out + err
    assert "delivery: passed; stored; recorded in config_change" in out.splitlines()
    assert signed.bodies and all(body["customer"] is None for body in signed.bodies)
    assert sorted(_runs(world)) == ["delivery"]


def test_places_not_in_their_form_send_nothing_and_exit_1(world, monkeypatch):
    _made, signed = _linked(world)
    asked = _counting(signed)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, "--pack", "delivery",
                          stdin='{"delivery": {"served": {"state": "MY-07"}}, "extra": 1}\n')

    assert code == cli.FAILED and "one line of JSON" in err
    assert asked == [] and _runs(world) == {}


# --- what is stored


def test_link_hosts_changed_while_asking_store_no_ordering_run_and_the_others_all_the_same(world):
    _made, signed = _linked(world)
    signed.watch = _once(lambda: _run(world, pack_service.set_link_hosts, slug=SLUG, kind="shop",
                                      hosts=["pay.example.com"]))

    _plan, runs, stored = _accept(world, signed, places=signed.shop.places())

    # Judged against the hosts of the start, it passed; it is not stored, and is to be run again.
    assert [(run.pack, run.result) for run in runs] == [(pack, "passed") for pack in FIVE]
    assert [(done.pack, done.why) for done in stored] == [
        *((pack, None) for pack in FIVE[:-1]), ("ordering", pack_service.LINK_HOSTS_CHANGED)]
    assert sorted(_runs(world)) == sorted(FIVE[:-1])
    assert _status(world)["ordering"].void == packs.NOT_RUN


def test_the_same_link_hosts_store_the_ordering_run(world):
    _made, signed = _linked(world)

    _plan, _runs_made, stored = _accept(world, signed, named=["ordering"])

    assert [(done.pack, done.why) for done in stored] == [("ordering", None)]
    assert _runs(world)["ordering"]["result"] == "passed"


def test_no_connection_is_held_while_the_business_system_is_asked_or_a_link_opened(world):
    _made, signed = _linked(world)
    out = {"connections": 0}
    event.listen(world.engine, "checkout", lambda *args: out.__setitem__("connections", out["connections"] + 1))
    event.listen(world.engine, "checkin", lambda *args: out.__setitem__("connections", out["connections"] - 1))
    held = []
    signed.watch = lambda request: held.append((request.url.path.startswith(fake.PREFIX), out["connections"]))

    _plan, runs, stored = _accept(world, signed, places=signed.shop.places())

    assert {contract for contract, _ in held} == {True, False}
    assert {connections for _, connections in held} == {0}
    assert all(done.stored for done in stored)


def test_each_pack_keeps_one_row_written_over_and_one_record_each_time(world):
    made, signed = _connected(world)

    _first_plan, _first_runs, first = _accept(world, signed)
    plan, runs, stored = _accept(world, signed)

    # The rows are the second run's, which wrote over the first's.
    assert [(done.pack, done.stored) for done in first] == [(pack, True) for pack in PACKS]
    assert [(done.pack, done.stored) for done in stored] == [(pack, True) for pack in PACKS]
    rows = _runs(world)
    assert len(_rows(world.url, "SELECT id FROM integration_acceptance")) == 3
    for run in runs:
        row = rows[run.pack]
        assert (row["integration_id"], row["result"], row["base_url"], row["tenant_ref"], row["ran_by"],
                row["ran_at"]) == (made.id, "passed", SHOP_URL, "tenant-apple", ACTOR, NOW)
        assert row["definition"] == plan.definitions[run.pack]
        assert json.loads(row["checks"]) == run.as_list()
    records = _stored_records(world)
    assert [record["changes"] for record in records] == [{"pack": pack, "result": "passed"} for pack in PACKS] * 2
    assert {(record["actor"], record["target_type"], record["target_id"]) for record in records} == {
        (ACTOR, "integration", made.id)}


def test_a_disabled_integration_with_nothing_open_is_run_all_the_same(world):
    made, signed = _connected(world)
    assert _rows(world.url, "SELECT status FROM integration")[0]["status"] == "disabled"

    _plan, runs, stored = _accept(world, signed)

    assert all(done.stored for done in stored)
    assert _rows(world.url, "SELECT COUNT(*) AS n FROM integration_capability")[0]["n"] == 0


def test_no_transaction_or_connection_is_held_while_the_business_system_is_asked(world):
    made, signed = _connected(world)
    # The engine's connections out of its pool, counted by the pool's own events, whatever the pool.
    out = {"connections": 0}

    def checked_out(*args):
        out["connections"] += 1

    def checked_in(*args):
        out["connections"] -= 1

    event.listen(world.engine, "checkout", checked_out)
    event.listen(world.engine, "checkin", checked_in)
    seen, held = [], []

    def watching(request):
        # Another connection takes the tenant's and the integration's rows for update, waiting at most a
        # second: it gets them only if no transaction holds them. Any error is kept, not left to the client.
        if len(seen) < 3:
            held.append(out["connections"])
            try:
                other = raw(world.url)
                try:
                    with other.cursor() as cursor:
                        cursor.execute("SET SESSION innodb_lock_wait_timeout = 1")
                        cursor.execute("SELECT id FROM tenant WHERE id = %s FOR UPDATE", (world.tenant,))
                        tenant = cursor.fetchall()
                        cursor.execute("SELECT id FROM integration WHERE id = %s FOR UPDATE", (made.id,))
                        integration = cursor.fetchall()
                    other.rollback()
                finally:
                    other.close()
                seen.append((len(tenant), len(integration)))
            except Exception as error:  # noqa: BLE001 - shown in the assertion below
                seen.append(repr(error))

    signed.watch = watching
    _plan, runs, stored = _accept(world, signed)

    assert seen == [(1, 1)] * 3
    assert held == [0] * 3
    assert [(run.pack, run.result) for run in runs] == [(pack, "passed") for pack in PACKS]
    assert all(done.stored for done in stored)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("UPDATE integration SET base_url = 'https://other.example.com'", packs.ADDRESS_CHANGED),
        ("UPDATE integration SET tenant_ref = 'tenant-pear'", packs.TENANT_REF_CHANGED),
    ],
)
def test_an_address_or_tenant_ref_changed_while_asking_stores_nothing(world, change, why):
    _made, signed = _connected(world)
    signed.watch = _once(lambda: _execute(world.url, change))

    _plan, _runs_made, stored = _accept(world, signed)

    assert [(done.pack, done.why) for done in stored] == [(pack, why) for pack in PACKS]
    assert _runs(world) == {} and _stored_records(world) == []


def test_a_pack_whose_roles_changed_while_asking_is_not_stored_and_the_others_are(world):
    made, signed = _connected(world)
    changed = fake.shop_manifest_text(query_chars=99).decode("utf-8")
    signed.watch = _once(lambda: _execute(
        world.url, "UPDATE integration SET manifest = %s WHERE id = %s",
        (json.dumps(integrations.stored_value(changed)), made.id),
    ))

    _plan, _runs_made, stored = _accept(world, signed)

    assert [(done.pack, done.why) for done in stored] == [
        ("catalog", packs.DEFINITION_CHANGED), ("orders", None), ("refunds", None)]
    assert sorted(_runs(world)) == ["orders", "refunds"]
    assert _status(world)["catalog"].void == packs.NOT_RUN


def test_a_manifest_that_cannot_be_read_by_the_time_it_is_stored_stores_nothing(world):
    made, signed = _connected(world)
    signed.watch = _once(lambda: _execute(
        world.url, "UPDATE integration SET manifest = %s WHERE id = %s", (json.dumps({"text": "{"}), made.id)))

    _plan, _runs_made, stored = _accept(world, signed)

    assert {done.why for done in stored} == {packs.DEFINITION_CHANGED}
    assert _runs(world) == {}


def test_the_same_manifest_fetched_again_while_asking_is_still_stored(world):
    made, signed = _connected(world)
    signed.watch = _once(lambda: _execute(
        world.url, "UPDATE integration SET manifest_at = %s, checked_at = %s WHERE id = %s", (LATER, LATER, made.id)))

    _plan, _runs_made, stored = _accept(world, signed)

    assert all(done.stored for done in stored)
    assert sorted(_runs(world)) == sorted(PACKS)


def test_a_run_that_started_before_the_one_stored_does_not_write_over_it(world):
    made, signed = _connected(world)
    _plan, _runs_made, _stored = _accept(world, signed, named=["catalog"])
    _execute(world.url, "UPDATE integration_acceptance SET ran_at = %s, ran_by = 'operator-stone'", (LATER,))
    before = _runs(world)

    _plan, _runs_made, stored = _accept(world, signed, named=["catalog"])

    assert [(done.pack, done.why) for done in stored] == [("catalog", pack_service.NEWER_RUN)]
    assert _runs(world) == before and len(_stored_records(world)) == 1


def _once(change):
    """A watch that makes `change` at the first call to a capability, and never again."""
    done = []

    def watching(request):
        if not done and "/manifest" not in request.url.path:
            done.append(True)
            change()

    return watching


# --- after the acceptance


def _accepted_and_open(world) -> tuple[integrations.Created, fake.Signed]:
    made, signed = _connected(world)
    _accept(world, signed)
    _open(world, BROWSE, outside_packs=False)
    return made, signed


def _new_address(world, made, signed):
    _run(world, integrations.update_integration, slug=SLUG, kind="shop", base_url="https://other.example.com")
    assert integrations.fetch_manifest(world.engine, made.id, transport_factory=signed).ok


def _new_inputs(world, made, signed):
    signed.manifest = fake.shop_manifest_text(query_chars=99)
    assert integrations.fetch_manifest(world.engine, made.id, transport_factory=signed).ok


@pytest.mark.parametrize(
    ("change", "why"), [(_new_address, packs.ADDRESS_CHANGED), (_new_inputs, packs.DEFINITION_CHANGED)]
)
def test_a_new_address_or_new_inputs_ask_for_another_run_and_stop_only_new_openings(world, change, why):
    made, signed = _accepted_and_open(world)

    change(world, made, signed)

    catalog = _status(world)["catalog"]
    assert (catalog.result, catalog.void, catalog.counts) == ("passed", why, False)
    assert why in [issue.code for issue in catalog.issues]
    with pytest.raises(service.Refused, match=rf"\({why}\)"):
        _open(world, SEARCH_NAME, outside_packs=False)
    # The one open already is not stopped, and a bot listing it uses it.
    view = _views(world)[BROWSE]
    assert view.enabled and view.suspended_at is None and why in view.unopenable
    _enable(world, made.id)
    _lists(world, BROWSE)
    assert _names(world) == [BROWSE]


# --- refused before anything is sent


def _counting(signed) -> list[str]:
    asked = []
    signed.watch = lambda request: asked.append(request.url.path)
    return asked


def test_without_a_current_key_nothing_is_sent_and_it_exits_1(world, monkeypatch):
    _made, signed = _connected(world, key=False)
    asked = _counting(signed)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, stdin=MEMBERS)

    assert code == cli.FAILED and "no current outbound key" in err and "nothing was sent" in err
    assert asked == [] and _runs(world) == {}


def test_a_manifest_that_cannot_be_read_sends_nothing_and_exits_1(world, monkeypatch):
    made, signed = _connected(world)
    _execute(world.url, "UPDATE integration SET manifest = %s WHERE id = %s", (json.dumps({"text": "{"}), made.id))
    asked = _counting(signed)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, stdin=MEMBERS)

    assert code == cli.FAILED and "no manifest that can be read" in err and "nothing was sent" in err
    assert asked == [] and _runs(world) == {}


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (manifest(SEARCH), ()),
        (fake.shop_manifest_text(orders_ready=False), ("--pack", "orders")),
        (fake.shop_manifest_text(), ("--pack", "ordering")),
    ],
)
def test_no_ready_pack_to_run_sends_nothing_and_exits_1(world, monkeypatch, text, named):
    _made, signed = _connected(world, text=text)
    asked = _counting(signed)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, *named, stdin=MEMBERS)

    assert code == cli.FAILED
    assert "integration packs" in err or "not a pack known" in err
    assert asked == [] and _runs(world) == {}


@pytest.mark.parametrize(("shop", "stdin"), [(fake.shop(), ""), (fake.shop(fault=fake.TOBACCO), MEMBERS)])
def test_a_pack_that_did_not_pass_is_stored_and_exits_1(world, monkeypatch, shop, stdin):
    _made, signed = _connected(world, shop)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, stdin=stdin)

    assert code == cli.FAILED, err
    assert {row["result"] for row in _runs(world).values()} - {"passed"}
    assert len(_runs(world)) == 3


def test_test_members_not_in_their_form_send_nothing_and_exit_1(world, monkeypatch):
    _made, signed = _connected(world)
    asked = _counting(signed)
    monkeypatch.setattr(client, "_default_transport", signed)

    code, out, err = _cli(monkeypatch, *ACCEPT, stdin=f"{fake.MEMBER_A} {fake.ORDER_A}\n")

    assert code == cli.FAILED and "one line of JSON" in err
    assert fake.MEMBER_A not in err + out and fake.ORDER_A not in err + out
    assert asked == [] and _runs(world) == {}
