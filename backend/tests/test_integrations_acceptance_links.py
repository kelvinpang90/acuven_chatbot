"""The acceptance run's rules for the delivery and ordering packs (CHAT-TASK-212).

DESIGN_MORE_PACKS.md 12.5, against tests.fake_business_system: shops that keep
to the contract pass both packs; a shop that gets one thing wrong fails that
check only, with a code of 12.5's table or DESIGN_CAPABILITY_PACKS.md 13.6's.
"""
import json
from datetime import timedelta

import pytest

from app.integrations import acceptance, pack_service
from tests import fake_business_system as fake
from tests.fake_business_system import DELIVERY, ITEM, LINK, links_manifest, shop, shop_manifest

BOTH = ("delivery", "ordering")


def run(business, to_check=BOTH, manifest=None, places="given", hosts=(fake.HOST,), now=None, open_link=None,
        members=None):
    """Each pack's result by name; the shop's own places, clock and opening unless given."""
    if places == "given":
        places = business.places()
    results = acceptance.accept(
        manifest or links_manifest(), to_check, business.read, business.preview, members, places=places,
        link_hosts=hosts, now=now or business.clock, open_link=open_link or business.open,
    )
    return {result.pack: result for result in results}


def checks(result) -> dict:
    return {check.check: check for check in result.checks}


def not_passed(result) -> list[tuple]:
    return [(check.check, check.result, check.code, check.params) for check in result.checks
            if check.result != "passed"]


# -- shops that keep to the contract -----------------------------------------------


PASSING = {
    "delivering everywhere": dict(unserved=()),
    "a state not delivered to": dict(),
    "products with variants": dict(variants=True),
    "alcohol and bookable ones among them": dict(alcohol=True, bookable=(4, 5)),
    "some sold only in the shop": dict(store_only=(1, 7)),
    "the variant chosen sold out on the way": dict(variants=True, fault=fake.SELL_VARIANT),
    "far too many said with an error": dict(many_error="INVALID_INPUT"),
    "far too many said out of stock": dict(many_reason="out_of_stock"),
    "a product no one has said invalid": dict(none_error="INVALID_INPUT"),
    "a product no one has said not found": dict(none_error="NOT_FOUND"),
}


@pytest.mark.parametrize("options", PASSING.values(), ids=PASSING.keys())
def test_a_shop_that_keeps_to_the_contract_passes_both_packs(options):
    business = shop(**options)
    results = run(business)
    assert [check.check for check in results["delivery"].checks] == list(acceptance.DELIVERY_CHECKS)
    assert [check.check for check in results["ordering"].checks] == list(acceptance.ORDERING_CHECKS)
    assert (results["delivery"].result, results["ordering"].result) == ("passed", "passed")
    assert checks(results["ordering"])["13"].params == {"of": 3}
    # Nothing is previewed, and nothing can be sent.
    assert business.previews == [] and business.sent == []


def test_delivering_everywhere_is_not_applicable_and_the_pack_passes():
    business = shop(unserved=())
    result = run(business, ("delivery",))["delivery"]
    assert checks(result)["11"].as_dict() == {"check": "11", "result": "not_applicable", "code": "not_applicable",
                                              "params": {}}
    assert not_passed(result) == [("11", "not_applicable", "not_applicable", {})]
    assert result.result == "passed"
    # Only the place delivered to, and no place at all.
    assert business.asked(DELIVERY) == [fake.SERVED_PLACE, {}]


def test_the_places_are_asked_as_given():
    business = shop()
    run(business, ("delivery",))
    assert business.asked(DELIVERY) == [fake.SERVED_PLACE, fake.UNSERVED_PLACE, {}]


def test_what_cannot_be_bought_online_is_passed_over():
    business = shop(alcohol=True, bookable=(4,), store_only=(7,))
    result = run(business, ("ordering",))["ordering"]
    assert result.result == "passed"
    # Alcohol (1 to 3) and the bookable one are never asked for; the one sold only in the shop is, and not counted.
    assert [line["item"] for line in business.linked()][:4] == ["SKU-00005", "SKU-00007", "SKU-00006", "SKU-00008"]
    assert {sent["item"] for sent in business.asked(ITEM)}.isdisjoint({"SKU-00001", "SKU-00002", "SKU-00004"})


def test_a_product_with_variants_is_asked_for_by_its_first_variant_in_stock():
    business = shop(variants=True)
    run(business, ("ordering",))
    assert business.linked()[0] == {"item": "SKU-00001", "quantity": 1, "variant": "SKU-00001-B"}
    # Check 14 asks for the same, far too many.
    assert business.linked()[3] == {"item": "SKU-00001", "quantity": acceptance.TOO_MANY, "variant": "SKU-00001-B"}


def test_the_variant_sold_out_on_the_way_is_read_again_and_passed_over():
    business = shop(variants=True, fault=fake.SELL_VARIANT)
    assert run(business, ("ordering",))["ordering"].result == "passed"
    # SKU-00001 twice (before and after), then three more one time each.
    assert [sent["item"] for sent in business.asked(ITEM)][:3] == ["SKU-00001", "SKU-00001", "SKU-00004"]
    assert business.linked()[4]["item"] == "SKU-00004"


# -- one thing wrong ---------------------------------------------------------------


WRONG = {
    "the place delivered to not": (dict(fault=fake.NOT_SERVED), "delivery", "10", "not_served", {}),
    "the place not delivered to is": (dict(fault=fake.SERVED), "delivery", "11", "served", {}),
    "no place quoted": (dict(fault=fake.QUOTE_ANYWAY), "delivery", "12", "wrong_error",
                        {"expected": "INVALID_INPUT", "found": "ok"}),
    "no place not found": (dict(fault=fake.QUOTE_NOT_FOUND), "delivery", "12", "wrong_error",
                           {"expected": "INVALID_INPUT", "found": "NOT_FOUND"}),
    "no link": (dict(fault=fake.NO_LINK), "ordering", "13", "no_link", {"count": 1, "of": 3}),
    "out of stock while in stock": (dict(fault=fake.STAYS_IN), "ordering", "13", "no_link", {"count": 1, "of": 3}),
    "on another host": (dict(fault=fake.OTHER_HOST), "ordering", "13", "link_host", {"count": 1, "of": 3}),
    "a link that does not open": (dict(fault=fake.DEAD_LINK), "ordering", "13", "link_not_opened",
                                  {"count": 1, "of": 3}),
    "a link that goes elsewhere": (dict(fault=fake.REDIRECTED), "ordering", "13", "link_not_opened",
                                   {"count": 1, "of": 3}),
    "links already past": (dict(link_lasts=-timedelta(minutes=1)), "ordering", "13", "link_expiry",
                           {"count": 3, "of": 3}),
    "links of eight days": (dict(link_lasts=timedelta(days=8)), "ordering", "13", "link_expiry",
                            {"count": 3, "of": 3}),
    "a link out of form": (dict(fault=fake.BAD_LINK), "ordering", "13", "bad_answer", {"where": "answer.url"}),
    "far too many given a link": (dict(fault=fake.MANY_LINK), "ordering", "14", "link_given", {}),
    "far too many another reason": (dict(fault=fake.MANY_OTHER), "ordering", "14", "wrong_error",
                                    {"expected": "too_many", "found": "wrong_variant"}),
    "far too many another error": (dict(fault=fake.MANY_NOT_FOUND), "ordering", "14", "wrong_error",
                                   {"expected": "too_many", "found": "NOT_FOUND"}),
    "no one's product given a link": (dict(fault=fake.NONE_LINK), "ordering", "15", "link_given", {}),
    "no one's product another reason": (dict(fault=fake.NONE_OTHER), "ordering", "15", "wrong_error",
                                        {"expected": "unknown_item", "found": "not_sold_here"}),
    "no one's product another error": (dict(fault=fake.NONE_ERROR), "ordering", "15", "wrong_error",
                                       {"expected": "unknown_item", "found": "UNAVAILABLE"}),
}


@pytest.mark.parametrize(("options", "pack", "number", "code", "params"), WRONG.values(), ids=WRONG.keys())
def test_a_shop_with_one_thing_wrong_fails_that_check_only(options, pack, number, code, params):
    results = run(shop(**options))
    assert not_passed(results[pack]) == [(number, "failed", code, params)]
    assert results[pack].result == "failed"
    other = "ordering" if pack == "delivery" else "delivery"
    assert results[other].result == "passed"
    assert code in acceptance.CODES and code in pack_service.ACCEPTANCE_PARAMS
    assert set(params) == set(pack_service.ACCEPTANCE_PARAMS[code])


def test_no_hosts_registered_runs_check_13_and_says_the_host():
    business = shop()
    result = run(business, ("ordering",), hosts=None)["ordering"]
    assert not_passed(result) == [("13", "failed", "link_host", {"count": 3, "of": 3})]
    # A host not registered is never opened.
    assert business.opened == []


def test_a_product_says_its_first_wrong_and_the_check_the_first_of_all():
    # The first link on another host, and every link past its time: 3 past, but the host comes first.
    result = run(shop(fault=fake.OTHER_HOST, link_lasts=-timedelta(minutes=1)), ("ordering",))["ordering"]
    assert not_passed(result) == [("13", "failed", "link_host", {"count": 1, "of": 3})]
    # Out of form comes before all of them.
    result = run(shop(fault=fake.BAD_LINK, link_lasts=timedelta(days=8)), ("ordering",))["ordering"]
    assert not_passed(result) == [("13", "failed", "bad_answer", {"where": "answer.url"})]


def test_the_first_product_given_a_link_is_asked_for_far_too_many():
    business = shop(fault=fake.NO_LINK)
    run(business, ("ordering",))
    assert [line["item"] for line in business.linked()] == [
        "SKU-00001", "SKU-00004", "SKU-00007", "SKU-00004", acceptance.NO_ITEM]


# -- the time a link lasts ---------------------------------------------------------


def test_exactly_seven_days_after_a_long_run_passes():
    # Every call takes an hour: each link lasts 7 days from when it is given, long after the start.
    business = shop(step=timedelta(hours=1))
    assert not_passed(run(business, ("ordering",))["ordering"]) == []


def test_the_time_is_taken_as_each_link_comes_back_not_once_at_the_start():
    business = shop(step=timedelta(hours=1))
    result = run(business, ("ordering",), now=lambda: fake.START)["ordering"]
    assert not_passed(result) == [("13", "failed", "link_expiry", {"count": 3, "of": 3})]


@pytest.mark.parametrize(("lasts", "passes"), [
    (timedelta(days=7, minutes=5), True),
    (timedelta(days=7, minutes=5, seconds=1), False),
    (timedelta(seconds=1), True),
    (timedelta(0), False),
])
def test_a_link_lasts_from_now_to_seven_days_and_five_minutes(lasts, passes):
    result = run(shop(link_lasts=lasts), ("ordering",))["ordering"]
    assert (checks(result)["13"].result == "passed") is passes


# -- not verified ------------------------------------------------------------------


def test_no_places_is_not_verified_and_check_12_runs():
    business = shop()
    result = run(business, ("delivery",), places=None)["delivery"]
    assert not_passed(result) == [("10", "unverified", "no_places", {}), ("11", "unverified", "no_places", {})]
    assert result.result == "unverified"
    assert business.asked(DELIVERY) == [{}]


def test_only_the_place_delivered_to_leaves_check_11_not_verified():
    result = run(shop(), ("delivery",), places=acceptance.Places(served=dict(fake.SERVED_PLACE)))["delivery"]
    assert not_passed(result) == [("11", "unverified", "no_places", {})]


def test_places_given_when_delivery_is_not_checked_are_not_looked_at():
    business = shop()
    run(business, ("ordering",))
    assert business.asked(DELIVERY) == []


def test_a_place_not_delivered_to_beside_everywhere_is_refused_before_asking():
    business = shop()
    places = acceptance.Places(served=dict(fake.SERVED_PLACE), unserved=dict(fake.UNSERVED_PLACE), everywhere=True)
    with pytest.raises(ValueError):
        run(business, places=places)
    assert business.calls == []


@pytest.mark.parametrize("missing", ["now", "open_link"])
def test_the_ordering_pack_without_the_time_or_a_way_to_open_is_a_mistake_and_raises(missing):
    business = shop()
    given = {"now": business.clock, "open_link": business.open, missing: None}
    with pytest.raises(ValueError):
        acceptance.accept(links_manifest(), ["ordering"], business.read, business.preview, **given)
    assert business.calls == []
    # The delivery pack needs neither.
    (result,) = acceptance.accept(links_manifest(), ["delivery"], business.read, business.preview,
                                  places=business.places())
    assert result.result == "passed"


NOT_VERIFIED = {
    "nothing in stock": (dict(items=0), "no_stock", "no_stock"),
    "nothing to buy online": (dict(categories=1, alcohol=True), "no_stock", "no_stock"),
    "all sold out on the way": (dict(fault=fake.SELL_LINKS), "no_stock", "no_stock"),
    "all sold only in the shop": (dict(categories=1, store_only=(1, 2, 3)), "no_stock", "no_stock"),
    "catalog.item always failing": (dict(fault=fake.ITEM_DOWN), "incomplete", "no_stock"),
}


@pytest.mark.parametrize(("options", "code_13", "code_14"), NOT_VERIFIED.values(), ids=NOT_VERIFIED.keys())
def test_nothing_to_judge_is_not_verified_and_check_15_runs(options, code_13, code_14):
    result = run(shop(**options), ("ordering",))["ordering"]
    assert not_passed(result) == [("13", "unverified", code_13, {}), ("14", "unverified", code_14, {})]
    assert result.result == "unverified"


def test_the_catalog_pack_not_ready_leaves_13_and_14_not_verified_and_reads_nothing():
    business = shop()
    result = run(business, ("ordering",), manifest=links_manifest(catalog_ready=False))["ordering"]
    assert not_passed(result) == [("13", "unverified", "needs_catalog", {}),
                                  ("14", "unverified", "needs_catalog", {})]
    assert [role for role, _, _ in business.calls] == [LINK]


def test_the_products_not_read_leave_13_and_14_incomplete_and_check_15_runs():
    business = shop()
    business.categories[0].name = {"en": " "}
    result = run(business, ("ordering",))["ordering"]
    assert not_passed(result) == [("13", "unverified", "incomplete", {}), ("14", "unverified", "incomplete", {})]
    assert business.linked() == [{"item": acceptance.NO_ITEM, "quantity": 1}]


# -- calls -------------------------------------------------------------------------


def test_the_same_shop_gives_the_same_three():
    first, second = shop(categories=5, items=10), shop(categories=5, items=10)
    run(first, ("ordering",))
    run(second, ("ordering",))
    assert first.linked() == second.linked()
    assert [line["item"] for line in first.linked()[:3]] == ["SKU-00001", "SKU-00011", "SKU-00021"]


def test_reading_the_products_is_counted_and_at_2000_calls_the_rest_fails():
    business = shop(categories=2100, items=1)
    result = run(business, ("ordering",))["ordering"]
    assert len(business.calls) == acceptance.MAX_CALLS
    found = checks(result)
    for number in ("13", "14", "15"):
        assert (found[number].result, found[number].code) == ("failed", "too_many_calls"), number
    assert found["9"].result == "passed"


def test_at_2000_calls_the_delivery_checks_still_to_ask_fail():
    business = shop(categories=2100, items=1)
    results = acceptance.accept(links_manifest(), ["catalog", "delivery"], business.read, business.preview,
                                places=business.places())
    found = checks(results[1])
    for number in ("10", "11", "12"):
        assert (found[number].result, found[number].code) == ("failed", "too_many_calls"), number


def test_not_reached_at_the_first_call_asks_nothing_more_of_either_pack():
    business = shop(unreached="not_sent")
    results = run(business)
    assert len(business.calls) == 2
    assert business.opened == []
    for pack, numbers in (("delivery", ("11", "12")), ("ordering", ("14", "15"))):
        dicts = [check.as_dict() for check in results[pack].checks]
        assert dicts[0]["code"] == "unreachable" and dicts[0]["params"] == {"kind": "not_sent"}
        assert dicts[1:] == [
            *({"check": number, "result": "failed", "code": "not_reached", "params": {}} for number in numbers),
            {"check": "9", "result": "unverified", "code": "not_reached", "params": {}},
        ]


def test_a_cart_link_not_reached_is_said_with_its_kind():
    result = run(shop(unreached="unsure", unreached_role=LINK), ("ordering",))["ordering"]
    found = checks(result)
    assert (found["13"].code, found["13"].params) == ("unreachable", {"kind": "unsure"})
    assert (found["14"].result, found["14"].code) == ("unverified", "no_stock")
    assert (found["15"].code, found["15"].params) == ("unreachable", {"kind": "unsure"})


def test_opening_a_link_is_not_a_call():
    business = shop()
    assert run(business, ("ordering",))["ordering"].result == "passed"
    assert len(business.opened) == 3
    # The categories and their products, one catalog.item each, three links, then checks 14 and 15.
    assert len(business.calls) == len(business.asked(fake.BROWSE)) + len(business.asked(ITEM)) + 5 == 4 + 3 + 5


# -- what the results hold ---------------------------------------------------------


def test_the_first_three_packs_are_said_as_before():
    alone, together = shop(), shop()
    before = acceptance.accept(shop_manifest(), ["catalog", "orders", "refunds"], alone.read, alone.preview,
                               alone.members())
    after = run(together, ("catalog", "orders", "refunds", "delivery", "ordering"), members=together.members())
    assert [result.pack for result in after.values()] == ["catalog", "orders", "refunds", "delivery", "ordering"]
    assert [(result.pack, result.result, result.as_list()) for result in before] == [
        (pack, after[pack].result, after[pack].as_list()) for pack in ("catalog", "orders", "refunds")]


PARAMS = {"where", "error", "kind", "count", "expected", "found", "of", "seconds", "categories"}


def test_results_hold_only_numbers_codes_and_places_never_a_link_host_product_or_place():
    shops = [shop(**options) for options, *_ in WRONG.values()]
    shops += [shop(**options) for options in PASSING.values()]
    shops += [shop(**options) for options, *_ in NOT_VERIFIED.values()]
    for business in shops:
        for result in run(business).values():
            written = json.dumps(result.as_list(), ensure_ascii=False)
            for word in ("http", fake.HOST, fake.OTHER, "example", "cart", "c_0", "SKU", "Widget", "MY-", "87000",
                         "MYR", acceptance.NO_ITEM):
                assert word not in written, word
            for check in result.checks:
                assert check.result in ("passed", "failed", "unverified", "slow", "not_applicable")
                assert (check.code is None) == (check.result == "passed")
                assert check.code is None or check.code in pack_service.ACCEPTANCE_PARAMS
                assert set(check.params) <= PARAMS
                for key, value in check.params.items():
                    if key in ("count", "of", "seconds", "categories"):
                        assert isinstance(value, (int, float)) and not isinstance(value, bool)


def test_places_are_not_in_a_repr():
    places = shop().places()
    assert "MY-" not in repr(places) and "87000" not in repr(places)
